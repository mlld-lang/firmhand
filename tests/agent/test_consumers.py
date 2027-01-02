"""A fourth consumer on the private, bounded application. No plugin configuration."""
import json
import re
from copy import deepcopy
from pathlib import Path

import pytest

import fakes
from firmhand.host import driver

from . import test_clients as clients
from . import test_handoff as hosts
from .support import application_view, history_events, read_history, read_view

commands = clients.commands
handoff = clients.handoff
host_env = clients.host_env
project = clients.project
fray = clients.fray


@pytest.fixture
def observer(commands, tmp_path):
    root = driver.AGENT_DIR
    trace = tmp_path / "callback.jsonl"
    passive = Path(__file__).with_name("passive.mld").read_text()
    limited = tmp_path / "limited.jsonl"
    passive = passive.replace("CURSOR_ROOT", str(tmp_path))
    (root / "passive.mld").write_text(passive.replace("TRACE_PATH", json.dumps(str(trace))))
    (root / "limited.mld").write_text(passive.replace("TRACE_PATH", json.dumps(str(limited))))

    def read(narrow=False):
        path = limited if narrow else trace
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    return read


def quiet_history(session, observer, server, expected):
    def state():
        return (observer(), observer(True), len(server.requests), hosts.snapshot(session),
                hosts.snapshot(Path.cwd().parent / ".llm/tapes"), hosts.snapshot(Path.cwd()))

    before = state()
    calls = read_history(session)["calls"]
    assert [row["status"] for row in calls] == expected
    assert read_history(session, role=None) == {"status": "denied"}
    for call in calls:
        query = dict(op="exchange", ref=call["ref"])
        assert read_history(session, query, role="progress") == {"status": "denied"}
        detail = read_history(session, query)["exchange"]
        assert detail["ref"] == call["ref"]
        if call["withheld"]:
            assert detail["source"] is None and detail["result"] is None
    assert state() == before
    return calls


def input_items(request):
    # Only the clocks in the tool footer and harness status vary between otherwise identical runs.
    items = deepcopy(request["input"])
    for item in items:
        if item.get("type") == "function_call_output":
            item["output"] = re.sub(r"(\n\[exit -?\d+, )\d+\.\ds(?=[,\]][^\n]*$)", r"\1<duration>", item["output"])
        elif item.get("role") == "developer":
            for part in item["content"]:
                if part.get("text", "").startswith("[harness]"):
                    part["text"] = re.sub(r"\d+\.\d min elapsed$", "<elapsed>", part["text"])
    return items


def test_comparison_preserves_tool_body_and_exit_code():
    def result(duration, code=1, body="policy denied"):
        output = f"{body}\n[exit {code}, {duration}s]"
        return input_items(dict(input=[dict(type="function_call_output", output=output)]))

    assert result("0.0") == result("0.1")
    assert result("0.0") != result("0.1", code=0)
    assert result("0.0") != result("0.1", body="different refusal")


def durable_order(session):
    # Compare the meaning and order of the commits, not random references from independent sessions.
    keys = ("kind", "phase", "op", "turn", "slot", "status", "reason")
    order = []
    for row in history_events(session):
        data = row["payload"].get("data") or {}
        order.append((row["type"], *(data.get(key) for key in keys)))
    return order


def test_four_consumers(commands, handoff, observer):
    server, sessions = handoff
    Path("../rules.mld").write_text('''guard @restrict = match [
  @input[0].includes("forbidden") => deny "no"
  * => allow
]
policy @rules = { .op:tool:w { before: @restrict } }
export { @rules }
''')
    secret = '''append "one" to "effects"
const .secret @choice = true
if @choice [ show "hidden result" ]'''
    calls = [fakes.call("mlld", 1, source=secret), fakes.call("mlld", 2, source='append "no" to "forbidden"'),
             fakes.call("mlld", 3, source='append "no" to "skipped"')]
    again = [fakes.call("mlld", 2, source='append "two" to "effects"\nshow "public result"')]
    script = {"batch:1:2": [dict(op="steer", text="Redirect.")],
              "batch:2:1": [dict(op="steer", text="Unsent.")], "request:3:0": [dict(op="interrupt")]}
    live = {}

    def second_request(request):
        # Observe while the writer still owns the session, before the next reply can exist.
        current, = set(sessions.iterdir()) - {control}
        live["prefix"] = observer()
        attempts = [row["attempt"] for row in live["prefix"] if row["kind"] == "tool_attempt"]
        live["limited"] = read_view(current, "notify", "@input.sdk.session, null", {}, role="progress",
                                    attempts=attempts, source="limited.mld")
        return again

    server.script = [calls, again]
    control, _ = commands(script, status="stopped", code=130)
    # Restart the fake response index so its encrypted reasoning and usage are identical in both sessions.
    baseline_requests = server.requests[:]
    server.requests.clear()
    server.script = [calls, second_request, [fakes.say("Resumed.")]]
    baseline = Path("effects").read_bytes()
    assert not observer() and not observer(True) and baseline == b"one\ntwo\n"
    Path("effects").unlink()
    session, records = commands(script, watch=True, status="stopped", code=130)
    assert Path("effects").read_bytes() == baseline
    assert not Path("forbidden").exists() and not Path("skipped").exists()
    assert len(baseline_requests) == len(server.requests) == 2
    assert baseline_requests[0]["prompt_cache_key"] != server.requests[0]["prompt_cache_key"]
    submit, steer, draft, stop, final = records
    rows = clients.compare(session, submit["instance"])
    assert observer() == rows == application_view(session)["events"]
    assert live["prefix"] and live["prefix"] == rows[:len(live["prefix"])]
    assert live["prefix"][-1]["kind"] == "tool_result" and live["prefix"][-1]["status"] == "not_started"
    assert live["limited"] == {"status": "ok"}
    results = [row for row in rows if row["kind"] == "tool_result"]
    # The native parent retains the earlier protected decision across turns in this request.
    final_view = "withheld" if commands.host == "fray" else "completed"
    expected = ["withheld", "failed", "not_started", final_view]
    assert [row["status"] for row in results] == expected
    assert "attempt" not in results[2] and results[1]["attempt"] != results[3]["attempt"]
    assert observer(True) == [dict(kind="tool_attempt", attempt=results[1]["attempt"]),
                              dict(kind="tool_result", attempt=results[1]["attempt"], status="failed")]
    assert [row["input_id"] for row in rows if row["kind"] == "input_accepted"] == [
        r["input_id"] for r in (submit, steer, draft)
    ]
    assert final["delivery"] == dict(delivered=[submit["input_id"], steer["input_id"]], uncertain=[],
                                     drafts=[dict(input_id=draft["input_id"], text="Unsent.", images=[])])
    assert stop["status"] == "requested" and rows[-3]["kind"] == "interrupt_requested"
    assert rows[-2]["kind"] == "final" and rows[-2]["status"] == "stopped" and rows[-2]["reason"] == "interrupted"
    assert "Unsent." not in str(server.requests) and "project policy denied" in str(server.requests[-1])
    assert "Redirect." not in str(server.requests[0]) and str(server.requests[1]).count("Redirect.") == 1
    private = ("hidden result", "public result", "Begin.", "Redirect.", "Unsent.", fakes.meta(session)["session_id"])
    assert not any(value in json.dumps(rows) for value in private)
    assert durable_order(control) == durable_order(session)
    for earlier, watched in zip(baseline_requests, server.requests):
        assert input_items(earlier) == input_items(watched)
    offline = quiet_history(session, observer, server, expected)
    assert [row["call"] for row in results] == [call["ref"] for call in offline]
    assert [row["ref"] for row in results if "attempt" in row] == [c["receipt"] for c in offline if "receipt" in c]
    _, (opened, _, end) = commands({}, watch=True, session=session, task="Fresh.", opposite=True)
    assert opened["delivery"] == final["delivery"] and end["status"] == "completed"
    resumed = clients.compare(session, opened["instance"])
    assert resumed[0]["kind"] == "session_resumed" and observer() == rows + resumed
    assert "Unsent." not in str(server.requests[-1]) and len(server.requests) == 3
    assert Path("effects").read_bytes() == baseline


@pytest.mark.parametrize("project", [".op:cmd"], indirect=True)
def test_no_catch_up_after_lost_reply(commands, observer, project, handoff, host_env, tmp_path):
    server, _ = handoff
    writer = "fray" if commands.host == "terminal" else "terminal"
    Path("ledger.txt").write_text("initial\n")
    Path("private").write_text("hidden fixture")
    Path("reply").write_text("lost reply")
    server.script = [hosts.PROJECT_BATCH, [fakes.say("Recovered.")]]
    session = hosts.stop_project_writer(project, handoff, host_env, writer, commands.host, tmp_path)
    expected = ["completed", "unknown", "not_started"]
    done, unknown, skipped = quiet_history(session, observer, server, expected)
    missed = clients.compare(session, None)
    assert done["receipt"] == missed[-2]["ref"] and missed[-1]["kind"] == "tool_attempt"
    assert unknown["attempt"] == missed[-1]["attempt"] and "receipt" not in unknown
    assert "attempt" not in skipped and "receipt" not in skipped and not observer()
    assert len(server.requests) == 1 and "final" not in clients.snapshot(session)["snapshot"]

    _, (opened, accepted, final) = commands({}, session=session, task="New input.", watch=True)
    assert opened["status"] == "resumed" and final["delivery"]["delivered"] == [accepted["input_id"]]
    fresh = clients.compare(session, opened["instance"])
    assert observer() == fresh and application_view(session)["events"] == missed + fresh
    assert [row["kind"] for row in fresh] == [
        "session_resumed", "input_accepted", "turn_accepted", "usage", "final", "session_ended",
    ]
    assert quiet_history(session, observer, server, expected) == [done, unknown, skipped]
    assert len(server.requests) == 2 and "Outcome unknown" in str(server.requests[-1]["input"])
    assert Path("ledger.txt").read_bytes() == b"initial\nentry\n" and not Path("third.txt").exists()


def test_shipped_json_presents_owner_events_without_private_ids(launch, tmp_path, capsys):
    server, _ = launch
    source = 'show "ordered result"'
    server.script = [[fakes.call("mlld", 1, source=source)], [fakes.say("Finished.")], [fakes.say("Replied.")]]
    assert driver.main(["-p", "Inspect.", "--json"]) == 0
    session, = (tmp_path / ".firmhand/sessions").iterdir()
    stdout = capsys.readouterr().out
    frames = [json.loads(line) for line in stdout.splitlines()]
    events = application_view(session)["events"]
    assert all("kind" not in row for row in frames)
    assert [row["turn"] for row in frames if row["type"] == "model_call"] == [
        row["turn"] for row in events if row["kind"] == "usage"] == [1, 2]
    start, end = [row for row in frames if row["type"].startswith("tool_")]
    assert start["args"]["source"] == source and end["type"] == "tool_end"
    output, = [item for item in server.requests[1]["input"] if item["type"] == "function_call_output"]
    assert end["result"] == output["output"] and not end["failed"]
    attempt, result = [row for row in events if row["kind"].startswith("tool_")]
    assert attempt["attempt"] == result["attempt"] and result["status"] == "completed"
    assert result["attempt"] not in stdout and result["instance"] not in stdout
    assert driver.main(["--resume", session.name, "-p", "Continue.", "--json"]) == 0
    resumed = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert resumed[-1]["type"] == "result" and resumed[-1]["status"] == "replied"
    assert resumed[-1]["summary"] == "Replied." and len(server.requests) == 3
