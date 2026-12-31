"""Recipient filtering and pull-based reconnect against real, disposable conversation tapes."""
import json
from contextlib import closing

import pytest

from firmhand.host import driver

from . import test_history
from .support import application_view, history_events, read_history, read_view, replay_screen

pending_session = test_history.pending_session
CACHE = "a" * 32


def record(name, **data):
    return dict(kind="event", type=f"firmhand.{name}", data=data)


def batch(writer, turn, ids, visible):
    args = dict(source='output "never" to "effect"')
    calls = [dict(type="function_call", name="mlld", call_id=key, arguments=json.dumps(args)) for key in ids]
    reply = dict(kind="assistant", conversation="main", model="local", message=json.dumps(calls), toolUseIds=ids)
    mark = dict(turn=turn, notes=[], usage=dict(tokens=dict(input_tokens=99)), account_tag="private")
    writer.record([reply, record("batch", **mark, ids=ids, output_count=len(ids), attempts=True)])
    for index, key in enumerate(ids, 1):
        tool = dict(tool=driver.mlldlive.HostSession.TOOL, toolUseId=key)
        binding = dict(session=CACHE, turn=turn, number=index, call_id=key, id=f"attempt-{key}")
        writer.record([dict(kind="tool_call", args=args, **tool), record("attempt", **binding)])
        fields = dict(value="private output") if key in visible else dict(labels=[".secret"])
        writer.record([dict(kind="tool_result", **tool, **fields), record("receipt", **binding)])
    writer.record([record("context", **mark)])


@pytest.fixture
def writer(pending_session, agent_mlld):
    (pending_session / "mlld-config.json").write_text("{}")
    (pending_session / ".state").mkdir()
    (pending_session / ".state/meta.json").write_text(json.dumps(dict(session_id=CACHE)))
    with closing(driver.History(agent_mlld, pending_session)) as history:
        history.open()
        history.record([dict(kind="user", text="private prompt", conversation="main")])
        yield history


@pytest.mark.parametrize("ids", [["a", "b"], ["before", "a", "between", "other", "b", "after"]])
def test_hidden_slots_do_not_change_the_progress_view(writer, pending_session, ids):
    batch(writer, 1, ids, ["a", "b", "other"])
    grant = dict(role="progress", attempts=["attempt-b", "attempt-a", "attempt-between"])
    allowed = application_view(pending_session, **grant)
    calls = [dict(attempt=f"attempt-{key}", status="completed") for key in "ab"]
    events = [event for call in calls for event in (
        dict(kind="tool_attempt", attempt=call["attempt"]), dict(kind="tool_result", **call),
    )]
    assert allowed == dict(status="ok", snapshot=dict(calls=calls), events=events)
    assert read_history(pending_session, **grant)["calls"] == calls
    assert application_view(pending_session, role="progress") == dict(status="ok", snapshot=dict(calls=[]), events=[])
    for options in (dict(role=None), dict(role="viewer"), dict(session="decoy"), dict(role="progress", attempts=[1])):
        assert application_view(pending_session, **options) == dict(status="denied")
    owner = application_view(pending_session)
    assert not any(text in json.dumps(owner) for text in ("private", "effect", CACHE))
    assert [row["slot"] for row in owner["snapshot"]["calls"]] == list(range(1, len(ids) + 1))
    assert [row["status"] for row in owner["snapshot"]["calls"]] == [
        "completed" if key in ("a", "b", "other") else "withheld" for key in ids
    ]


def test_slow_reader_reconnects_without_replay(writer, pending_session, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    owner = dict(session=pending_session.name, instance="live", cache=CACHE, interaction="one", phase="running")
    writer.record([record("lifecycle", kind="input_accepted", instance="live", interaction="one",
                          op="submit", input_id="input")])
    initial = application_view(pending_session)

    def transient(ready, role="owner"):
        args = '@input.sdk.query.owner, 1, "writing", @input.sdk.query.ready'
        return read_view(pending_session, "transientProgress", args,
                         dict(owner=owner, ready=ready), source="event-view.mld", role=role)

    assert transient(True) == dict(kind="progress", transient=True, session=pending_session.name,
                                   instance="live", interaction="one", turn=1, phase="writing")
    assert transient(False) is None and transient(True, "progress") is None and transient(True, None) is None
    # The writer continues without any consumer or acknowledgement from the stalled reader.
    batch(writer, 1, ["a"], ["a"])
    mid = application_view(pending_session)
    batch(writer, 2, ["b"], ["b"])
    before = history_events(pending_session)
    view = application_view(pending_session)
    assert initial["events"] == mid["events"][:1] == view["events"][:1]
    assert view["events"][:len(mid["events"])] == mid["events"]
    assert view["snapshot"]["turn"] == 2 and "final" not in view["snapshot"]
    assert [row["kind"] for row in view["events"]] == ["input_accepted"] + [
        "turn_accepted", "usage", "tool_attempt", "tool_result",
    ] * 2
    assert [row["ref"] for row in view["events"] if row["kind"] == "tool_result"] == [
        call["receipt"] for call in view["snapshot"]["calls"]
    ]
    cursors = [f"{event['session_id']}/{event['id']}" for event in before]
    positions = [cursors.index(row["ref"]["event"]) for row in view["events"]]
    assert positions == sorted(set(positions))
    assert all(row["ref"]["session"] == pending_session.name for row in view["events"])
    assert history_events(pending_session) == before and not (tmp_path / "effect").exists()



def test_interrupted_gate_is_not_a_receipt_or_a_final(pending_session, agent_mlld):
    test_history.pending_tape(pending_session, agent_mlld, fault="interrupt before skip")
    view = application_view(pending_session)
    assert view["events"][-1]["kind"] == "interrupt_requested" and "final" not in view["snapshot"]
    assert all(row["status"] == "not_started" for row in view["snapshot"]["calls"][-3:])
    tail = replay_screen(pending_session)["items"][-3:]
    assert all(item["output"].startswith("Not started:") for item in tail)


def test_conflicting_evidence_never_becomes_progress(pending_session, agent_mlld):
    test_history.pending_tape(pending_session, agent_mlld, fault="stale receipt")
    for options in ({}, dict(role="progress", attempts=["first"])):
        with pytest.raises(driver.HistoryError):
            application_view(pending_session, **options)
    assert application_view(pending_session, role=None) == dict(status="denied")
