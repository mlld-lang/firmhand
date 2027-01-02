"""Bounded application commands on the same private project owners as the handoff tests."""
import base64
import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

import fakes
from firmhand.host import driver

from . import test_handoff as hosts
from .handoff_project import checkpoint, writer_command
from .support import application_view, history_events, read_view
from .test_recovery import reject_request

handoff = hosts.handoff
host_env = hosts.host_env
project = hosts.project
fray = hosts.fray


@pytest.fixture(params=["terminal", "fray"])
def commands(request, project, handoff, host_env, tmp_path, monkeypatch):
    root = driver.AGENT_DIR
    log = tmp_path / "commands.jsonl"
    module = "command-owner.mld"
    fixture = Path(__file__).with_name(module).read_text().replace("LOG_PATH", json.dumps(str(log)))
    idle = "exe @tick(gate) = [ => null ]\n"

    def observe(directory, instance):
        read_view(directory, "notify", "@input.sdk.session, @input.sdk.query.instance",
                  dict(instance=instance), source="passive.mld")

    def run(script, *, session=None, task="Begin.", status="completed", code=0, opposite=False, watch=False):
        owner = request.param
        if opposite:
            owner = "fray" if owner == "terminal" else "terminal"
        log.unlink(missing_ok=True)
        tick = idle
        if watch and owner == "fray":
            tick = 'import { @notify } from @firmhand/observer\nexe @tick(gate) = [ => try @notify(@gate.instance) ]\n'
        (root / module).write_text(tick + fixture.replace("SCRIPT", json.dumps(script)))
        _, sessions = handoff
        if owner == "fray":
            command = writer_command("fray", sessions, task)
            if session:
                command.extend(["--resume", session.name])
            env = dict(host_env, TEST_COMMANDS="yes", TEST_WATCH="yes" if watch else "no")
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=45)
            assert result.returncode == 0, result.stderr
            assert (json.loads(result.stdout)["status"] == "done") == (code == 0)
        else:
            args = ["-p", task] + (["--resume", session.name] if session else [])
            # Script the console's input port, not the launcher, drive or writer.
            records = []
            report = driver.Driver.report

            def receive(self, gate):
                if watch:
                    observe(self.host.h, gate["instance"])
                key = f"{gate['point']}:{int(gate['turn'])}:{int(gate.get('slot') or 0)}"
                return [{**gate, "id": gate["last"] + i, **cmd} for i, cmd in enumerate(script.get(key, ()), 1)]

            def capture(self, receipt):
                records.append(receipt.get("outcome", receipt))
                return report(self, receipt)

            with monkeypatch.context() as patch:
                patch.setattr(driver.Driver, "commands", receive)
                patch.setattr(driver.Driver, "report", capture)
                assert driver.main(args) == code
            if watch:
                observe(sessions / records[-1]["session"], records[-1]["instance"])
        if owner == "fray":
            records = [json.loads(line) for line in log.read_text().splitlines()]

        submitted = next(row for row in records if row.get("op") == "submit")
        final = records[-1]
        assert submitted["status"] == "accepted" and submitted["input_id"] == final["submission"]
        for key in ("session", "instance", "interaction"):
            assert final[key] and submitted[key] == final[key]
            if key != "session":
                assert final[key] not in str(handoff[0].requests)
        directory = sessions / final["session"]
        assert directory.is_dir() and (not session or directory == session)
        assert final["status"] == status
        return directory, records

    run.host = request.param
    return run


@pytest.mark.parametrize("sent", [False, True])
def test_opposite_owner_recovers_first_input_without_replaying(commands, handoff, sent):
    server, _ = handoff
    server.script = [[fakes.say("Received")], [fakes.say("Fresh")]]
    if sent:
        session, (accepted, outcome) = commands({}, task="Original.")
    else:
        script = {"request:1:0": [dict(op="interrupt")]}
        session, (accepted, _, outcome) = commands(script, task="Original.", status="stopped", code=130)
    key = accepted["input_id"]
    expected = dict(delivered=[key] if sent else [], uncertain=[],
                    drafts=[] if sent else [dict(input_id=key, text="Original.", images=[])])
    assert outcome["delivery"] == expected and len(server.requests) == int(sent)
    _, (opened, fresh, final) = commands({}, session=session, task="New.", opposite=True)
    assert opened["instance"] != accepted["instance"] and opened["delivery"] == expected
    assert final["delivery"]["delivered"] == [fresh["input_id"]] and fresh["input_id"] != key
    assert len(server.requests) == int(sent) + 1 and key not in str(server.requests)
    assert str(server.requests[-1]["input"]).count("Original.") == int(sent)
    assert server.requests[-1]["input"][-1] == hosts.message("New.")


def test_recovery_is_scoped_to_host_session_and_cache(launch, agent_mlld):
    def acceptance(key, session="original", cache="cache", producer="host"):
        data = dict(input_id=key, session=session, cache=cache, phase="accepted", text="same", images=[],
                    instance="private", account_tag="account", interaction="interaction")
        return dict(producer=producer, payload=dict(data=data))

    events = [acceptance("one"), acceptance("other", session="fork"), acceptance("decoy", cache="wrong"),
              acceptance("untrusted", producer="tool"), acceptance("two")]
    with driver.pinned_project(driver.AGENT_DIR), closing(driver.History(agent_mlld, driver.AGENT_DIR)) as history:
        result = history.pure("app/delivery.mld", "restoreInputs", events=events, session="original", cache="cache")
        assert [draft["input_id"] for draft in result["view"]["drafts"]] == ["one", "two"]
        assert not history.pure("app/delivery.mld", "restoreInputs", events=events, session="fork", cache="other")
        for phase, attempt in (("sending", "real"), ("delivered", "stale")):
            event = acceptance("unused")
            event["payload"]["data"].update(phase=phase, attempt=attempt, ids=["one", "two"])
            events.append(event)
        with pytest.raises(driver.HistoryError):
            history.pure("app/delivery.mld", "restoreInputs", events=events, session="original", cache="cache")



def test_steered_images_are_forwarded_once_in_order(commands, handoff):
    server, _ = handoff
    server.script = [[fakes.say("Ready")], [fakes.call("mlld", 1, source="show 1")], [fakes.say("Done")]]
    session, _ = commands({})
    snapshots = [driver.imagefiles.store(session, b"\x89PNG\r\n\x1a\n" + data) for data in (b"two", b"one")]
    parts = [dict(type="input_image", image_url=url, detail="auto") for url in snapshots]
    steer = dict(op="steer", text="Look.", images=parts)
    _, (_, submitted, accepted, outcome) = commands({"batch:2:1": [steer]}, session=session, task="Inspect.")
    ids = [submitted["input_id"], accepted["input_id"]]
    assert outcome["delivery"] == dict(delivered=ids, drafts=[], uncertain=[])
    assert len(server.requests) == 3 and not any(key in str(server.requests) for key in ids)
    content = server.requests[-1]["input"][-1]["content"]
    assert content[0]["text"] == "Look."
    assert [p["image_url"] for p in content[1:]] == [driver.imagefiles.snapshot_url(session, s) for s in snapshots]


def test_unsent_steers_return_in_order_with_images(commands, handoff):

    server, _ = handoff
    server.script = [[fakes.say("Ready")], [fakes.call("mlld", 1, source="show 1")], [fakes.say("Fresh")]]
    session, _ = commands({})
    parts = [dict(type="input_image", image_url=driver.imagefiles.store(session, b"\x89PNG\r\n\x1a\n" + data),
                  detail="auto") for data in (b"one", b"two")]
    messages = [dict(op="steer", text="Repeated.", images=images) for images in (parts, parts[::-1])]
    script = {"batch:2:1": messages, "request:3:0": [dict(op="interrupt")]}
    _, records = commands(script, task="Follow up.", session=session, status="stopped", code=130)
    _, submitted, first, second, _, outcome = records
    drafts = [dict(input_id=r["input_id"], text=m["text"], images=m["images"])
              for r, m in zip((first, second), messages)]
    assert outcome["delivery"] == dict(drafts=drafts, delivered=[submitted["input_id"]], uncertain=[])
    _, (opened, _, _) = commands({}, session=session, task="Fresh.", opposite=True)
    assert opened["delivery"] == outcome["delivery"]
    assert len(server.requests) == 3
    inputs = [request["input"] for request in server.requests]
    assert "Repeated." not in str(inputs) and "input_image" not in str(inputs)


def test_ambiguous_request_is_not_replayed_after_handoff(commands, handoff, monkeypatch):
    server, sessions = handoff
    # One lost request: a cut stream is otherwise sent again within the same interaction (see test_recovery).
    config = sessions.parent / "config.json"
    config.write_text(json.dumps(dict(json.loads(config.read_text()), rejection_max_retries=0)))
    server.script = [[fakes.say("Lost")], [fakes.say("Fresh")]]

    def lose_reply(handler, events):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    with monkeypatch.context() as patch:
        patch.setattr(fakes, "send_sse", lose_reply)
        session, (accepted, outcome) = commands({}, task="Unconfirmed.", status="failed", code=1)
    assert outcome["delivery"] == dict(drafts=[], delivered=[], uncertain=[accepted["input_id"]])
    count = len(server.requests)
    assert count == 1 and "Unconfirmed." in str(server.requests[0]["input"])
    server.script = [[fakes.say("Fresh")]]
    _, (opened, _, _) = commands({}, session=session, task="Fresh.", opposite=True)
    assert opened["delivery"] == outcome["delivery"]
    assert len(server.requests) == count + 1 and "Unconfirmed." not in str(server.requests[-1])


def test_steer_between_slots(commands, handoff, agent_mlld):


    server, _ = handoff
    first = fakes.call("mlld", 1, source='append "first" to "effects"')
    skip = fakes.call("mlld", 2, source='append "wrong" to "effects"')
    second = fakes.call("mlld", 1, source='append "second" to "effects"')
    server.script = [[first, skip], [second], [fakes.say("Finished.")]]
    script = {
        "request:1:0": [dict(op="steer", text="Not yet.")],
        "batch:1:1": [dict(op="steer", text=""), dict(op="steer", interaction="old", text="Wrong."),
                      dict(op="steer", text="Redirect."), dict(op="steer", text="Redirect.")],
    }
    session, records = commands(script)
    submit, early, bad, stale, one, two, outcome = records
    assert early["reason"] == "not_steerable" and "Not yet." not in str(server.requests)
    assert bad["reason"] == "empty_input" and stale["reason"] == "wrong_interaction"
    assert one["status"] == two["status"] == "accepted" and one["input_id"] != two["input_id"]
    assert submit["interaction"] == one["interaction"] == two["interaction"]
    assert outcome["reason"] == "done" and outcome["turn"] == 3
    ids = [row["input_id"] for row in (submit, one, two)]
    assert outcome["delivery"] == dict(delivered=ids, drafts=[], uncertain=[])
    assert not any(key in str(server.requests) for key in ids)
    assert Path("effects").read_text() == "first\nsecond\n"
    initial, redirected, final = server.requests
    assert "Redirect." not in str(initial) and "Wrong." not in str(server.requests)
    assert "Not started: the user redirected" in str(redirected["input"])
    assert str(redirected["input"]).count("Redirect.") == str(final["input"]).count("Redirect.") == 2
    assert hosts.attempt_trace(session, history_events(session)) == (2, 2)
    assert checkpoint(agent_mlld, session)["turn"] == 3
    view = application_view(session)
    assert view["status"] == "ok", view
    rows = view["events"]
    assert [row["kind"] for row in rows] == [
        "session_started", "input_accepted", "turn_accepted", "usage", "tool_attempt", "tool_result",
        "input_accepted", "input_accepted", "tool_result", "turn_accepted", "usage", "tool_attempt", "tool_result",
        "turn_accepted", "usage", "final", "session_ended",
    ]
    assert all(row["interaction"] == submit["interaction"] for row in rows[1:-1])
    assert [row["input_id"] for row in rows if row["kind"] == "input_accepted"] == [
        decision["input_id"] for decision in (submit, one, two)
    ]
    assert rows[8]["status"] == "not_started" and "attempt" not in rows[8] and rows[8]["slot"] == 2
    assert rows[-2]["submission"] == submit["input_id"] and rows[-2]["reason"] == "done"
    assert view["snapshot"]["checkpoint"] == rows[-1]["ref"]
    assert not any(private in json.dumps(view) for private in ("Begin.", "Redirect.", "Finished.", "effects"))


@pytest.mark.parametrize("gate,requests,started", [("request:1:0", 0, 0), ("batch:1:0", 1, 0), ("batch:1:1", 1, 1)])
def test_interrupt_boundaries(commands, handoff, agent_mlld, gate, requests, started):
    server, _ = handoff
    calls = [fakes.call("mlld", i, source='append "once" to "effect"') for i in (1, 2)]
    server.script = [calls, [fakes.say("Unexpected.")]]
    script = {gate: [dict(op="interrupt"), dict(op="steer", text="Too late.")]}
    session, records = commands(script, status="stopped", code=130)
    assert fakes.meta(session)["status"] == "interrupted"
    assert fakes.meta(session)["tool_calls"] == started
    submit, interrupt, late, final = records
    assert interrupt["status"] == "requested" and late["reason"] == "not_running"
    assert submit["interaction"] == interrupt["interaction"] == final["interaction"]
    assert final["reason"] == "interrupted" and final["turn"] == requests
    assert len(server.requests) == requests
    if started:
        assert Path("effect").read_text() == "once\n"
    else:
        assert not Path("effect").exists()
    events = history_events(session)
    assert hosts.attempt_trace(session, events) == (started, started)
    assert "Too late." not in str(events)
    view = application_view(session)
    rows = view["events"]
    assert view["snapshot"]["turn"] == requests and view["snapshot"]["final"] == rows[-2]
    requested, = [row for row in rows if row["kind"] == "interrupt_requested"]
    assert requested["interaction"] == final["interaction"]
    assert requested.get("slot") == (started if requests else None)
    assert rows[0]["turn"] == 0 and rows[-2]["turn"] == requests
    assert rows[-2]["kind"] == "final" and rows[-2]["reason"] == "interrupted" and rows[-2]["status"] == "stopped"
    assert rows.index(requested) < len(rows) - 2
    assert sum(row["kind"] == "tool_attempt" for row in rows) == started

    if requests:
        saved = checkpoint(agent_mlld, session)
        assert saved["turn"] == 1 and not saved.get("recovery")
        assert str(saved["items"]).count("Not started: the user interrupted") == 2 - started


def test_failure_stops_before_another_request(commands, handoff, monkeypatch):
    server, sessions = handoff
    config = sessions.parent / "config.json"
    config.write_text(json.dumps(dict(json.loads(config.read_text()), rejection_max_retries=2)))

    def reject(handler, events):
        fakes.send_json(handler, 400, {"error": {"message": "invalid"}})

    monkeypatch.setattr(fakes, "send_sse", reject)
    session, records = commands({}, status="failed", code=1)
    final = application_view(session)["snapshot"]["final"]
    assert final["turn"] == 0 and final["status"] == "failed" and "invalid" not in str(final)
    # A bare 400 is retried to the stream limit with the same request, then fails without a new turn.
    assert len(server.requests) == 3 and all(request == server.requests[0] for request in server.requests)
    assert records[-1]["turn"] == 0 and records[-1]["reason"] == "failed"


def test_steer_does_not_reset_budget(commands, handoff, monkeypatch):
    monkeypatch.setitem(driver.agent.DEFAULT_CONFIG, "max_turns", 1)
    server, sessions = handoff
    config = sessions.parent / "config.json"
    config.write_text(json.dumps(dict(json.loads(config.read_text()), max_turns=1)))
    server.script = [[fakes.call("mlld", 1, source="show 1")], [fakes.say("Not authorized.")]]
    _, records = commands({"batch:1:1": [dict(op="steer", text="More.")]}, status="stopped", code=1)
    assert len(server.requests) == 1 and records[1]["status"] == "accepted"
    assert records[-1]["turn"] == 1 and records[-1]["reason"] == "stopped_max_turns"


def test_resume_after_lost_reply(commands, project, handoff, host_env, tmp_path, agent_mlld):
    server, sessions = handoff
    writer = "fray" if commands.host == "terminal" else "terminal"
    Path("ledger.txt").write_text("initial\n")
    Path("private").write_text("hidden fixture")
    Path("reply").write_text("lost reply")
    server.script = [hosts.PROJECT_BATCH, [fakes.say("Recovered.")], [fakes.say("Next.")]]
    session = hosts.stop_project_writer(project, handoff, host_env, writer, commands.host, tmp_path)
    config = sessions.parent / "config.json"
    current = config.read_bytes()
    config.write_text(json.dumps(dict(json.loads(current), api_base=server.url + "/other")))
    project(commands.host, "Do not send.", session, reject="--allow-account-change")
    assert len(server.requests) == 1 and not (tmp_path / "commands.jsonl").exists()
    config.write_bytes(current)
    assert checkpoint(agent_mlld, session)["recovery"]["turn"] == 1

    _, (opened, accepted, final) = commands({}, session=session, task="Fresh input.")
    assert opened["status"] == "resumed" and opened["turn"] == 1
    assert opened["instance"] == accepted["instance"] and final["turn"] == 2
    assert final["reason"] == "done"
    first, resumed = server.requests
    assert first["prompt_cache_key"] == resumed["prompt_cache_key"]
    assert resumed["input"][-1] == hosts.message("Fresh input.")
    assert "Outcome unknown" in str(resumed["input"]) and "Not started:" in str(resumed["input"])
    assert "hidden fixture" not in str(resumed) and "lost reply" not in str(resumed)

    stale = dict(op="interrupt", instance=opened["instance"])
    _, (again, submit, rejected, end) = commands({"request:3:0": [stale]}, session=session, task="Another.")
    assert again["instance"] != opened["instance"] and submit["interaction"] != accepted["interaction"]
    rows = application_view(session)["events"]
    assert [row["instance"] for row in rows if row["kind"] == "session_resumed"] == [
        opened["instance"], again["instance"],
    ]
    turns = [row for row in rows if row["kind"] == "turn_accepted"]
    original = None
    if writer == "terminal":
        first_input, = [row for row in rows if row["kind"] == "input_accepted"
                        and row["instance"] == rows[0]["instance"]]
        original = first_input["interaction"]
        assert original and original not in (accepted["interaction"], submit["interaction"])
    assert [row.get("interaction") for row in turns] == [original, accepted["interaction"], submit["interaction"]]
    assert [row["submission"] for row in rows if row["kind"] == "final"] == [final["submission"], end["submission"]]

    assert rejected["reason"] == "wrong_owner" and end["turn"] == 3
    assert len(server.requests) == 3 and server.requests[-1]["input"][-1] == hosts.message("Another.")
    assert Path("ledger.txt").read_text() == "initial\nentry\n" and not Path("third.txt").exists()
    assert hosts.attempt_trace(session, history_events(session)) == (2, 1)


def test_resume_is_idle_and_close_invalidates_commands(launch, agent_mlld):
    server, _ = launch
    with driver.pinned_project(driver.AGENT_DIR), closing(driver.History(agent_mlld, driver.AGENT_DIR)) as history:
        def call(name, **args):
            return history.pure("app/interaction.mld", name, **args)

        def issue(state, op, **fields):
            cmd = dict(instance=state["instance"], session=state["session"], id=state["last"] + 1, op=op)
            return call("command", state=state, cmd={**cmd, **fields})

        fresh = call("owner", session="original", cache="cache", turn=4, resuming=True)
        assert issue(fresh, "submit", text="Wrong.")["receipt"]["reason"] == "not_idle"
        assert issue(fresh, "resume", session="decoy")["receipt"]["reason"] == "wrong_owner"
        opened = issue(fresh, "resume")
        idle = opened["state"]
        assert idle["phase"] == "idle" and opened["receipt"]["turn"] == 4
        assert issue(idle, "resume")["receipt"]["reason"] == "not_opening"
        assert issue(idle, "interrupt")["receipt"]["reason"] == "not_running"
        assert issue(idle, "submit", text="   ")["receipt"]["reason"] == "empty_input"
        assert issue(idle, "submit", id=1, text="Duplicate.")["receipt"]["reason"] == "stale_command"
        closed = call("closeOwner", state=idle)
        assert issue(closed, "submit", text="Stale.")["receipt"]["reason"] == "closed"
        switched = call("owner", session="other", cache="new", turn=0, resuming=False)
        late = issue(switched, "submit", instance=closed["instance"], text="Late.")
        assert late["state"] == switched and late["receipt"]["reason"] == "wrong_owner"
    assert not server.requests


# Exit without unwinding the generator, calling interrupted(), or checkpointing even the parent.
STREAM_WRITER = r"""
import os
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from firmhand.control import Controller
from firmhand.runtime import providers

client = Controller(Path(sys.argv[2]), Path.cwd())
phase = sys.argv[3]

receipt = providers._Steering.receipt


def stop_at_receipt(lane, event):
    receipt(lane, event)
    if phase == "accepted" and lane.accepted:
        os._exit(73)


def created(kind, event):
    if kind != "response.created":
        return
    client.send("identical")
    pictures = [(name, b"\x89PNG\r\n\x1a\n" + name.encode()) for name in ("one", "two")]
    client.send("identical", pictures)
    client.send("withdraw", mode="queue")
    client.unqueue("withdraw", client.waiting[-1].id)


providers._Steering.receipt = stop_at_receipt
client.agent.stream_listener = created
client.agent.claim_steers = lambda rows: os._exit(73)
client.send("initial prompt")
client.worker.join(20)
raise AssertionError("missing transport boundary")
"""


@pytest.mark.parametrize("phase", ["accepted", "committed"])
def test_dead_stream_owner_before_parent_checkpoint(commands, handoff, host_env, phase):
    from fake_ws import FakeResponsesWS
    from firmhand import session
    from firmhand.control import Controller

    server, sessions = handoff
    script = [{"output": [fakes.say("parent")], "hold": True, "continue": [fakes.say("successor")]},
              [fakes.say("fresh answer")]]
    with closing(FakeResponsesWS(script)) as ws:
        config = sessions.parent / "config.json"
        config.write_text(json.dumps(dict(json.loads(config.read_text()), api_base=ws.url)))
        module = driver.AGENT_DIR / "providers/openai.mld"
        module.write_text(module.read_text().replace(server.url[7:], ws.url[7:]))

        folder = session.create(Path.cwd(), interactive=True, web=True, overrides={"mid_turn_steering": True})
        assert (folder / "mlld-config.json").is_file()
        writer = [sys.executable, "-I", "-c", STREAM_WRITER, Path(driver.__file__).parents[2], folder, phase]
        result = subprocess.run(writer, env=host_env, capture_output=True, text=True, timeout=30)
        assert result.returncode == 73, result.stderr
        assert len(ws.creates) == 1 and not ws.http
        assert ws.steers == [dict(type="response.steer", previous_response_id="resp1", input="identical")]
        events = history_events(folder)
        assert not any(e["type"] == "firmhand.context" for e in events)
        facts = [e["payload"]["data"] for e in events if e["type"] == "firmhand.input"]
        first, steer, draft, withdrawn = [e["input_id"] for e in facts if e["phase"] == "accepted"]
        view = application_view(folder)
        assert "final" not in view["snapshot"]
        opening, submit, *additional = view["events"]
        assert opening["kind"] == "session_started" and submit["input_id"] == first
        assert [row["input_id"] for row in additional] == [steer, draft, withdrawn]
        assert all(row["instance"] == opening["instance"] and row["interaction"] == submit["interaction"]
                   for row in additional)
        assert all(row["instance"] == submit["instance"] and row["interaction"] == submit["interaction"]
                   for row in facts)
        assert "identical" not in str(view) and "initial prompt" not in str(view)
        assert application_view(folder, role="progress") == {"status": "ok", "events": [], "snapshot": {"calls": []}}
        uncertain = [steer] if phase == "accepted" else []
        fresh = Controller(folder, Path.cwd())
        with closing(fresh.agent):
            assert fresh.application_snapshot() == view["snapshot"]
            recovered = fresh.recovered_inputs()
            assert recovered["uncertain"] == uncertain
            row, = recovered["drafts"]
            assert row["id"] == draft and row["text"] == "identical"
            assert [base64.b64decode(part["data"])[8:] for part in row["images"]] == [b"one", b"two"]
            assert not fresh.waiting and not fresh.agent.items
            fresh.agent.cfg["api_base"] += "/different"
            assert not fresh.recovered_inputs() and fresh.application_snapshot() is None
        assert len(ws.creates) == 1 and not ws.http
        _, (opened, _, _) = commands({}, session=folder, task="Fresh.")
        view = opened["delivery"]
        assert view["uncertain"] == uncertain and view["delivered"] == ([first] if uncertain else [first, steer])
        assert [row["input_id"] for row in view["drafts"]] == [draft] and withdrawn not in str(view)
        assert len(ws.http) == len(ws.creates) == len(ws.steers) == 1
        assert "identical" not in str(ws.http) and "initial prompt" not in str(ws.http)
        assert ws.http[0]["input"][-1] == hosts.message("Fresh.")
        for key in (first, steer, draft, withdrawn):
            assert key not in str(ws.creates + ws.steers + ws.http)


@pytest.mark.parametrize("client", ["web", "acp"])
@pytest.mark.parametrize("stage", [400, "response.failed"])
def test_owner_rejection_is_offline_only(handoff, client, stage, monkeypatch, capsys):
    from firmhand import session
    from firmhand.control import Controller, history

    server, _ = handoff
    marker = "req_owner_only"
    error = dict(code="invalid_request_error", param="input[0].content[0].text", request_id=marker,
                 message="Missing required parameter.", request={"private": "echoed-item"})
    reject_request(server, monkeypatch, 1, stage, error)
    server.script = [[fakes.call("mlld", 1, source='output "ran" to "unexpected.txt"')]]
    folder = session.create(Path.cwd(), interactive=True, web=client == "web")
    owner = Controller(folder, Path.cwd(), client=client)
    with closing(owner.agent):
        assert owner.send("Only once") == "started"
        owner.worker.join(30)
        assert not owner.busy and owner.outcome["reason"] == "failed"
        snapshot = owner.application_snapshot()
        observed = str([owner.buffer, snapshot, history(folder), application_view(folder)])
        assert application_view(folder, role="progress")["events"] == []
        assert application_view(folder, role=None) == {"status": "denied"}
    reconnect = Controller(folder, Path.cwd(), client=client)
    with closing(reconnect.agent):
        assert reconnect.application_snapshot() == snapshot
    assert driver.sessions_command(["export", folder.name]) == 0
    observed += capsys.readouterr().out
    for value in (marker, "echoed-item", error["message"], "input_count"):
        assert value not in observed
        assert all(value.encode() not in p.read_bytes() for p in folder.rglob("*") if p.is_file())
    monkeypatch.setenv("FIRMHAND_MLLD_BIN", "not-installed")
    assert driver.sessions_command(["diagnostics", folder.name]) == 0
    output = capsys.readouterr().out
    row, = json.loads(output)
    assert row["request_id"] == marker and "echoed-item" not in output
    assert row["turn"] == 1 and row["stage"] == ("http" if stage == 400 else stage)
    assert row["wire_type"] == "string" and row["input"]["transcript_index"] == 0
    assert len(server.requests) == 1 and not Path("unexpected.txt").exists()


@pytest.mark.parametrize("client", ["web", "acp"])
def test_stream_owner_handoff_views_and_effects(commands, handoff, client):
    from firmhand import session
    from firmhand.control import Controller

    server, _ = handoff
    call = fakes.call("mlld", 1, source='output "one" to "effect.txt"')
    server.script = [[call], [fakes.say("private answer")], [fakes.say("Next")]]
    folder = session.create(Path.cwd(), interactive=True, web=client == "web")
    owner = Controller(folder, Path.cwd(), client=client)
    with closing(owner.agent):
        assert owner.send("private prompt") == "started"
        owner.worker.join(30)
        assert not owner.busy and len(server.requests) == 2, [e for e in owner.buffer if e["type"] == "turn_end"]
        view = application_view(folder)
        assert [row["kind"] for row in view["events"]] == [
            "session_started", "input_accepted", "turn_accepted", "usage", "tool_attempt", "tool_result",
            "turn_accepted", "usage", "final", "session_ended",
        ]
        snapshot = view["snapshot"]
        assert snapshot == owner.application_snapshot() and snapshot["final"] == owner.outcome
        assert owner.outcome["reason"] == "done" and owner.outcome["turn"] == 2
        assert owner.buffer[-1]["outcome"] == owner.outcome
        submit = snapshot["submission"]
        for row in view["events"][1:-1]:
            assert (row["instance"], row["interaction"]) == (submit["instance"], submit["interaction"])
        assert "private" not in str(view) and "effect.txt" not in str(view)
        assert submit["input_id"] not in str(server.requests)
        assert "private prompt" in str(server.requests[0]["input"])
        output, = [row for row in server.requests[1]["input"] if row.get("type") == "function_call_output"]
        assert output["call_id"] == call["call_id"]
        assert Path("effect.txt").read_text().strip() == "one"
        attempt = snapshot["calls"][0]["attempt"]
        progress = application_view(folder, role="progress", attempts=[attempt])
        assert progress["events"] == [dict(kind="tool_attempt", attempt=attempt),
                                       dict(kind="tool_result", attempt=attempt, status="completed")]
        assert application_view(folder, role="progress")["events"] == []
        assert application_view(folder, role=None) == {"status": "denied"}
    Path("effect.txt").write_text("changed")
    _, (resumed, _, end) = commands({}, session=folder, task="Next.")
    assert resumed["instance"] != submit["instance"] and end["turn"] == 3
    assert resumed["delivery"] == dict(delivered=[submit["input_id"]], drafts=[], uncertain=[])
    assert len(server.requests) == 3 and Path("effect.txt").read_text() == "changed"
    assert "private answer" in str(server.requests[-1]["input"])
    assert server.requests[-1]["input"][-1] == hosts.message("Next.")


@pytest.mark.parametrize("client", ["web", "acp"])
def test_stream_resume_after_opposite_owner_loses_result(commands, project, handoff, host_env, tmp_path, client):
    from firmhand.control import Controller

    server, _ = handoff
    Path("ledger.txt").write_text("initial\n")
    Path("private").write_text("hidden fixture")
    Path("reply").write_text("lost reply")
    server.script = [hosts.PROJECT_BATCH, [fakes.say("Recovered.")]]
    opposite = "fray" if commands.host == "terminal" else "terminal"
    folder = hosts.stop_project_writer(project, handoff, host_env, commands.host, opposite, tmp_path)
    owner = Controller(folder, Path.cwd(), client=client)
    with closing(owner.agent):
        # Standalone stores the model but not its connection; the incoming host supplies its own route.
        owner.agent.cfg.update(auth="none", api_base=server.url)
        assert owner.send("Fresh input.") == "started"
        owner.worker.join(20)
        assert not owner.busy and owner.outcome and owner.outcome["reason"] == "done"
        snapshot = owner.application_snapshot()
        assert snapshot["turn"] == 2 and snapshot["final"] == owner.outcome
        assert [call["status"] for call in snapshot["calls"]][1:] == ["unknown", "not_started"]
        assert owner.recovered_inputs() is None
    first, resumed = server.requests
    assert first["prompt_cache_key"] == resumed["prompt_cache_key"]
    assert "Outcome unknown" in str(resumed["input"]) and "Not started:" in str(resumed["input"])
    assert "hidden fixture" not in str(resumed) and "lost reply" not in str(resumed)
    assert Path("ledger.txt").read_text() == "initial\nentry\n" and not Path("third.txt").exists()
