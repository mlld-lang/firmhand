"""The outcome of one submission is read from its own interaction, and a reader that does not answer is not an error."""
import json
from unittest.mock import Mock

import pytest

import fakes
from firmhand.host import driver as run
from firmhand.host.history import HistoryUnavailable
from .support import application_view, chat, read_view


def scripted(monkeypatch, script):
    def receive(self, gate):
        key = f"{gate['point']}:{int(gate['turn'])}:{int(gate.get('slot') or 0)}"
        return [{**gate, "id": gate["last"] + n, **command} for n, command in enumerate(script.get(key, ()), 1)]

    monkeypatch.setattr(run.Driver, "commands", receive)


def final(directory, receipt, **grant):
    return read_view(directory, "clientFinal", '@input.sdk.session, "json", @input.sdk.query', receipt,
                     source="app/clients.mld", **grant)


def bounded(directory, row):
    return read_view(directory, "interactionView", "@input.sdk.session, @input.sdk.query.instance, "
                     "@input.sdk.query.interaction", dict(instance=row["instance"], interaction=row["interaction"]))


@pytest.fixture
def varied(launch, tmp_path, monkeypatch):
    """Three prompts in one chat (a secret result and a transcript edit), then a steered, an interrupted and a
    plain prompt, each resumed by a new instance."""
    server, _ = launch

    def edit(self, args, number):
        if not (self.host.h / "edited").exists():
            self.tool_security = {"secret": True}
            (self.host.h / "edited").write_text("once")
            (self.host.h / "transcript.json").write_text('[{"role":"user","content":"replacement"}]')
        return "tool output"

    monkeypatch.setattr(run.Driver, "tool_mlld", edit)
    call = fakes.call("mlld", 1, source="show 1")
    server.script = [[call], [fakes.say("One.")], [fakes.say("Two.")], [fakes.say("Three.")],
                     [call], [fakes.say("Four.")], [fakes.say("Never.")], [fakes.say("Six.")]]
    assert chat(monkeypatch, "First.\nSecond.\nThird.\n") == 0
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    resume = ["--resume", directory.name, "-p"]
    scripted(monkeypatch, {"batch:5:1": [dict(op="steer", text="Also this.", images=[])]})
    assert run.main([*resume, "Fourth."]) == 0
    scripted(monkeypatch, {"request:7:0": [dict(op="interrupt")]})
    assert run.main([*resume, "Fifth."]) == 130
    scripted(monkeypatch, {})
    assert run.main([*resume, "Sixth."]) == 0
    return directory


def test_bounded_final_matches_the_whole_view(varied):
    rows = application_view(varied)["events"]
    submits = [row for row in rows if row["kind"] == "input_accepted" and row["op"] == "submit"]
    kinds = {row["kind"] for row in rows}
    assert len(submits) == 6 and len({row["instance"] for row in submits}) == 4
    assert {"tool_result", "interrupt_requested", "final"} <= kinds
    assert any(row["kind"] == "input_accepted" and row["op"] == "steer" for row in rows)
    assert any(row.get("status") == "withheld" for row in rows)
    assert sorted(row["status"] for row in rows if row["kind"] == "final") == ["completed"] * 5 + ["stopped"]
    for submit in submits:
        receipt = dict(session=varied.name, instance=submit["instance"], interaction=submit["interaction"],
                       input_id=submit["input_id"])
        # What the whole view, filtered to this instance and interaction, used to give.
        own = [row for row in rows if row.get("instance") == submit["instance"]
               and row.get("interaction") == submit["interaction"]]
        expected, = (row for row in own if row["kind"] == "final")
        assert own[0] == submit and expected["submission"] == submit["input_id"]
        assert final(varied, receipt) == {"status": "ok", "frame": expected}
        # The bounded read builds the view from this interaction's first record on, and nothing before it.
        part = bounded(varied, submit)
        assert part == {"status": "ok", "events": rows[rows.index(submit):]}
    assert len(bounded(varied, submits[-1])["events"]) < len(rows) / 3


def test_final_outcome_is_denied_or_unavailable_as_before(varied, agent_mlld):
    rows = application_view(varied)["events"]
    submit = [row for row in rows if row["kind"] == "input_accepted" and row["op"] == "submit"][-1]
    receipt = dict(session=varied.name, instance=submit["instance"], interaction=submit["interaction"],
                   input_id=submit["input_id"])
    assert final(varied, receipt)["status"] == "ok"
    denied, unavailable = {"status": "denied"}, {"status": "unavailable"}
    assert final(varied, dict(receipt, session="another")) == denied
    for key in ("instance", "interaction", "input_id"):
        assert final(varied, {k: v for k, v in receipt.items() if k != key}) == denied
    assert final(varied, receipt, role="progress") == final(varied, receipt, role=None) == denied
    assert final(varied, dict(receipt, input_id="another")) == unavailable
    assert final(varied, dict(receipt, interaction="another")) == unavailable
    assert final(varied, dict(receipt, instance="another")) == unavailable
    interrupted = next(row for row in rows if row["kind"] == "interrupt_requested")
    # A steer or an interrupt is not the submission of its interaction.
    assert final(varied, dict(receipt, instance=interrupted["instance"], interaction=interrupted["interaction"],
                              input_id="another")) == unavailable
    # A second durable final for the same submission makes the outcome ambiguous.
    data = next(event["payload"]["data"] for event in events(varied, agent_mlld)
                if event["type"] == "firmhand.lifecycle" and event["payload"]["data"]["kind"] == "final"
                and event["payload"]["data"]["interaction"] == submit["interaction"])
    with run.conversation(agent_mlld, varied) as history:
        history.open()
        history.record([dict(kind="event", type="firmhand.lifecycle", data=data)])
    assert final(varied, receipt) == unavailable


def events(directory, binary):
    with run.conversation(binary, directory) as history:
        result = history.request("tape:read", name="history", host="firmhand", session=history.session,
                                 base_path=str(directory))
    return [row["event"] for row in result["events"]]


def test_no_final_is_unavailable(launch, monkeypatch):
    server, _ = launch
    server.script = [[fakes.say("Done.")]]
    seen = []

    def at_gate(self, gate):
        # The owner has accepted the submission but recorded no outcome for it yet.
        seen.append(final(self.host.h, self.entry["receipt"]))
        return []

    monkeypatch.setattr(run.Driver, "commands", at_gate)
    assert run.main() == 0
    assert seen and seen[0] == {"status": "unavailable"}


@pytest.mark.parametrize("fault", ["timeout", "lost"])
def test_unanswered_confirmation_keeps_the_answer(launch, tmp_path, monkeypatch, capsys, fault):
    server, _ = launch
    server.script = [[fakes.say("The answer.")], [fakes.say("And again.")]]
    error = HistoryUnavailable("Session history request timed out after 300s (process)" if fault == "timeout"
                               else "Lost connection to mlld while accessing session history (process)")
    reader = Mock(side_effect=error)
    with monkeypatch.context() as patch:
        patch.setattr(run.History, "client_final", reader)
        assert run.main() == 0
    out, err = capsys.readouterr()
    assert out.strip() == "The answer." and reader.call_count == 1
    assert "Could not confirm this prompt's recorded outcome in time." in err and "timed out" not in err
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    meta = fakes.meta(directory)
    assert meta["status"] == "done" and meta["turn"] == 1
    # The outcome was recorded all along: an independent reader confirms it, and the session resumes.
    rows = application_view(directory)["events"]
    assert [row["status"] for row in rows if row["kind"] == "final"] == ["completed"]
    assert run.main(["--resume", directory.name, "-p", "Once more."]) == 0
    assert capsys.readouterr().out.strip() == "And again." and len(server.requests) == 2


def test_machine_output_still_requires_the_confirmed_outcome(launch, tmp_path, monkeypatch, capsys):
    server, _ = launch
    server.script = [[fakes.say("The answer.")]]
    monkeypatch.setattr(run.History, "client_final", Mock(side_effect=HistoryUnavailable("timed out")))
    assert run.main(["-p", "Compute a number.", "--json"]) == 1
    result = [json.loads(line) for line in capsys.readouterr().out.splitlines()][-1]
    assert result["type"] == "result" and result["status"] == "error"


@pytest.mark.parametrize("change", [{"reason": "failed", "status": "failed"}, {"turn": 7}, {"submission": "other"}])
def test_inconsistent_outcome_still_stops(launch, tmp_path, monkeypatch, capsys, change):
    server, _ = launch
    server.script = [[fakes.say("The answer.")]]
    confirm = run.History.client_final

    def altered(self, cache, client, receipt):
        return dict(confirm(self, cache, client, receipt), **change)

    monkeypatch.setattr(run.History, "client_final", altered)
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert "Inconsistent console outcome." in fakes.meta(directory)["finish_summary"]
    assert "The answer." not in capsys.readouterr().out
