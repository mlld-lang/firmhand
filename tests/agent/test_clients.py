"""Private terminal, minimal Fray and JSON consumers. No production launcher switch."""
import json
import os
import subprocess
from pathlib import Path

import pytest

import fakes
from firmhand.host import driver

from . import test_interaction as owners
from . import test_projection as projection
from .support import application_view, history_events, read_view
from .test_history import pending_tape
from .test_workspace_questions import CHOICE

commands = owners.commands
handoff = owners.handoff
host_env = owners.host_env
project = owners.project
fray = owners.fray
writer = projection.writer
pending_session = projection.pending_session


def snapshot(session, **grant):
    return read_view(session, "clientSnapshot", "@input.sdk.session", {}, source="app/clients.mld", **grant)


def stream(session, client="json", *, role="owner", attempts=(), instance=None, after=None, error=None):
    # Only mlld runs in the reader and renderer. The test harness supplies the private SDK binding.
    binary = os.environ["FIRMHAND_MLLD_BIN"]
    env = dict(HOME=os.environ["HOME"], PATH=os.defpath)
    cache = json.loads((session / ".state/meta.json").read_text())["session_id"]
    grant = dict(session=session.name, role=role, attempts=attempts, cache=cache)
    payload = dict(session=session.name, recipient=grant, client=client, options=dict(instance=instance, after=after))
    module = json.dumps(str(driver.AGENT_DIR / "app/clients.mld"))
    script = (f'import {{ @clientUpdates }} from {module}\n'
              '=> @clientUpdates(@input.sdk.session, @input.sdk.client, @input.sdk.options)')
    params = dict(filePath=str(session / "reader.mld"), script=script, payload=payload, tape=False)
    request = json.dumps(dict(method="process", id=1, params=params)) + "\n"
    reader = subprocess.run([binary, "serve", "live", "--stdio"], input=request, cwd=session, env=env,
                            capture_output=True, text=True, timeout=15, check=True)
    reply = reader.stdout.splitlines()[-1]
    output = subprocess.run([binary, "--no-checkpoint", driver.AGENT_DIR / "client-output.mld"],
                            input=reply, cwd=session, env=env, capture_output=True, text=True, timeout=15)
    if error:
        assert output.returncode != 0 and not output.stdout and error in output.stderr, output
        return
    assert output.returncode == 0, output.stderr
    lines = output.stdout.splitlines()
    if client == "terminal":
        trace = json.loads(json.loads(reply)["result"]["output"])["frames"]
        assert lines == [frame["text"] for frame in trace]
        return trace
    return [json.loads(line) for line in lines]


def compare(session, instance, after=None):
    options = dict(instance=instance, after=after)
    rows = stream(session, **options)
    terminal = stream(session, "terminal", **options)
    fray = stream(session, "fray", **options)
    assert [frame["event"] for frame in terminal] == [frame["event"] for frame in fray] == rows
    assert all(frame["text"] for frame in terminal)
    assert all(frame["topic"] == "firmhand." + frame["event"]["kind"] for frame in fray)
    tape = [f"{event['session_id']}/{event['id']}" for event in history_events(session)]
    positions = [tape.index(row["ref"]["event"]) for row in rows]
    assert positions == sorted(set(positions)) and all(row["ref"]["session"] == session.name for row in rows)
    return rows


def test_clients_follow_batch_and_resume(commands, handoff):
    server, sessions = handoff
    live = {}

    def observe(request):
        session, = sessions.iterdir()
        cut = snapshot(session)["snapshot"]
        instance = cut["submission"]["instance"]
        live.update(cut=cut, rows=compare(session, instance))
        return [fakes.call("mlld", 1, source='append "twice" to "effects"')]

    first = fakes.call("mlld", 1, source='append "once" to "effects"')
    skip = fakes.call("mlld", 2, source='append "skipped" to "effects"')
    server.script = [[first, skip], observe, [fakes.say("Finished.")], [fakes.say("Resumed.")]]
    session, records = commands({"batch:1:1": [dict(op="steer", text="Redirect.")]})
    instance = records[0]["instance"]
    cut = live["cut"]
    assert "final" not in cut and live["rows"][-1]["ref"] == cut["checkpoint"]
    assert [call["status"] for call in cut["calls"]] == ["completed", "not_started"]
    rest = compare(session, instance, cut["checkpoint"])
    rows = live["rows"] + rest
    assert rows == application_view(session)["events"]
    assert rows[-2]["kind"] == "final" and rows[-2]["status"] == "completed"
    assert rows[-2]["submission"] == records[0]["input_id"]
    a, b = [row for row in rows if row["kind"] == "tool_attempt"]
    assert a["call"]["call_id"] == b["call"]["call_id"] and a["call"] != b["call"]
    assert a["attempt"] != b["attempt"]
    assert stream(session, after=rows[-1]["ref"]) == []
    _, resumed = commands({}, session=session, task="Continue.")
    new = compare(session, resumed[0]["instance"])
    assert [row["kind"] for row in new] == [
        "session_resumed", "input_accepted", "turn_accepted", "usage", "final", "session_ended",
    ]
    assert new[-2]["interaction"] == resumed[-1]["interaction"] != rows[-2]["interaction"]
    stream(session, instance=resumed[0]["instance"], after=rows[-1]["ref"], error="unavailable")
    assert stream(session, instance="missing") == []
    assert stream(session, instance=instance) == rows
    assert snapshot(session)["snapshot"]["final"] == new[-2]
    assert len(server.requests) == 4 and Path("effects").read_text() == "once\ntwice\n"


@pytest.mark.parametrize("ids", [["public"], ["secret", "public", "other"]])
def test_filter_before_every_renderer(pending_session, writer, ids):
    projection.batch(writer, 1, ids, ["public", "other"])
    grant = dict(role="progress", attempts=["attempt-public", "attempt-secret"])
    start = dict(kind="tool_attempt", attempt="attempt-public")
    end = dict(kind="tool_result", attempt="attempt-public", status="completed")
    assert stream(pending_session, **grant) == [start, end]
    assert stream(pending_session, "terminal", **grant) == [
        dict(event=start, text="Tool attempted"), dict(event=end, text="Tool: completed"),
    ]
    assert stream(pending_session, "fray", **grant) == [
        dict(topic="firmhand.tool_attempt", event=start), dict(topic="firmhand.tool_result", event=end),
    ]
    assert snapshot(pending_session, **grant) == dict(
        status="ok", snapshot=dict(calls=[dict(attempt="attempt-public", status="completed")]),
    )
    before = history_events(pending_session)
    assert stream(pending_session, role="progress") == []
    stream(pending_session, role=None, error="denied")
    mark = snapshot(pending_session)["snapshot"]["checkpoint"]
    stream(pending_session, after=mark, error="denied", **grant)
    stream(pending_session, after=dict(mark, session="wrong"), error="unavailable")
    assert history_events(pending_session) == before


def test_denied_and_unanswered_calls(commands, handoff):
    server, _ = handoff
    Path("../rules.mld").write_text('''guard @restrict = match [
  @input[0].includes("forbidden") => deny "no"
  * => allow
]
policy @rules = { .op:tool:w { before: @restrict } }
export { @rules }
''')
    calls = [fakes.call("mlld", 1, source='append "no" to "forbidden"'), fakes.call("mlld", 2, source=CHOICE)]
    server.script = [calls, [fakes.say("Could not choose.")]]
    session, records = commands({})
    rows = compare(session, records[0]["instance"])
    assert "project policy denied" in str(server.requests[-1]["input"])
    assert [row["status"] for row in rows if row["kind"] == "tool_result"] == ["failed", "withheld"]
    assert rows[-2]["status"] == "completed"
    assert not any(word in json.dumps(rows) for word in ("Which color", "forbidden", "Red", "Could not choose"))
    assert not Path("forbidden").exists() and not Path("colors").exists()
    assert Path("starts").read_text() == "start\n" and len(server.requests) == 2


def test_interrupted_stream(commands, handoff):
    server, _ = handoff
    server.script = [[fakes.call("mlld", i, source='append "once" to "effects"') for i in (1, 2)]]
    session, records = commands({"batch:1:1": [dict(op="interrupt")]}, status="stopped", code=130)
    rows = compare(session, records[0]["instance"])
    assert [row["kind"] for row in rows[-5:]] == [
        "tool_result", "interrupt_requested", "tool_result", "final", "session_ended",
    ]
    assert rows[-5]["status"] == "completed" and rows[-3]["status"] == "not_started"
    assert rows[-2]["status"] == "stopped" and rows[-2]["reason"] == "interrupted"
    assert len(server.requests) == 1 and Path("effects").read_text() == "once\n"


def test_failed_stream(commands, handoff, monkeypatch):
    config = handoff[1].parent / "config.json"
    config.write_text(json.dumps(dict(json.loads(config.read_text()), rejection_max_retries=2)))

    def reject(handler, events):
        fakes.send_json(handler, 400, {"error": {"message": "private diagnostic"}})

    monkeypatch.setattr(fakes, "send_sse", reject)
    session, records = commands({}, status="failed", code=1)
    rows = compare(session, records[0]["instance"])
    assert [row["kind"] for row in rows] == ["session_started", "input_accepted", "final", "session_ended"]
    assert rows[-2]["status"] == "failed" and rows[-2]["reason"] == "failed"
    # A bare 400 and its retries up to the stream limit. None of them adds a row or a turn.
    assert len(handoff[0].requests) == 3 and "private diagnostic" not in str(rows)


def test_missing_receipt_cannot_become_success(pending_session, agent_mlld):
    pending_tape(pending_session, agent_mlld, fault="unknown")
    before = history_events(pending_session)
    rows = compare(pending_session, None)
    assert rows[-1]["kind"] == "tool_attempt" and not any(row["kind"] == "final" for row in rows)
    cut = snapshot(pending_session)["snapshot"]
    assert "final" not in cut and cut["calls"][1]["status"] == "unknown"
    assert stream(pending_session, after=cut["checkpoint"]) == []
    assert history_events(pending_session) == before


def test_progress_does_not_advance_a_reader(writer, pending_session):
    session = pending_session.name
    owner = dict(session=session, cache=projection.CACHE, instance="live", interaction="one", phase="running")

    def hint(client, ready=True, role="owner"):
        args = '@input.sdk.query.client, @input.sdk.query.owner, 1, "thinking", @input.sdk.query.ready'
        return read_view(pending_session, "clientProgress", args, dict(client=client, owner=owner, ready=ready),
                         role=role, source="app/clients.mld")

    progress = hint("json")
    assert progress == dict(kind="progress", transient=True, phase="thinking", session=session,
                            instance="live", interaction="one", turn=1)
    assert hint("terminal") == dict(text="thinking", event=progress)
    assert hint("fray") == dict(topic="firmhand.progress", event=progress)
    assert hint("terminal", False) is None and hint("json", role="progress") is None
    assert stream(pending_session) == []


def test_shipped_json_never_borrows_an_earlier_final(launch, tmp_path, monkeypatch, capsys):
    server, _ = launch
    server.script = [[fakes.say("Earlier.")], [fakes.say("No confirmation.")]]
    assert driver.main(["-p", "Start.", "--json"]) == 0
    session, = (tmp_path / ".firmhand/sessions").iterdir()
    first = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert first["type"] == "result" and first["status"] == "done"
    record = driver.History.record

    def lose_final(self, records):
        if not any(row.get("type") == "firmhand.lifecycle" and row["data"]["kind"] == "final" for row in records):
            record(self, records)

    monkeypatch.setattr(driver.History, "record", lose_final)
    assert driver.main(["--resume", session.name, "-p", "Next.", "--json"]) == 1
    frames = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    result, = [row for row in frames if row["type"] == "result"]
    assert result["status"] == "error" and "No confirmed final" in result["summary"]
    assert all("kind" not in row for row in frames)
    snapshot = application_view(session)["snapshot"]
    assert not snapshot.get("final") and len(server.requests) == 2
