"""Offline controls for the lost-reply handoff, using the real mlld agent."""
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import Mock

import pytest

import fakes
from firmhand.host import driver

from . import handoff_project
from .handoff_project import bind_fray_project, checkpoint, influence_rules, policy_files, snapshot, writer_command
from .support import application_view, history_events, read_history, replay_screen

project = handoff_project.project


TASK = "Read the ledger, append one entry, then check the ledger."
BATCH = [
    fakes.call("mlld", 1, source="show <ledger.txt>"),
    fakes.call("mlld", 2, source='append "entry" to "ledger.txt"\nshow "appended"'),
    fakes.call("mlld", 3, source='append "started" to "third.txt"\nshow <ledger.txt>'),
]
IDS = [call["call_id"] for call in BATCH]


@pytest.fixture
def handoff(launch, tmp_path):
    server, _ = launch
    home = tmp_path / ".firmhand"
    home.mkdir(exist_ok=True)
    # Keep the tape rooted in the disposable home even when TMPDIR is inside a checkout.
    (home / "mlld-config.json").write_text("{}")
    config = dict(provider="openai-responses", auth="none", api_base=server.url, model="local")
    (home / "config.json").write_text(json.dumps(config))
    Path("ledger.txt").write_text("initial\n")
    server.script = [BATCH, [fakes.say("Checked.")]]
    return server, home / "sessions"


def tool_events(events, ids=IDS):
    batch, = [e["payload"]["data"] for e in events if e["type"] == "firmhand.batch"]
    assert batch["ids"] == ids
    return [e for e in events if e["type"] in ("tool_call", "tool_result", "tool_failed")]


def attempt_trace(session, tape):
    kinds = {"firmhand.batch", "tool_call", "firmhand.attempt", "tool_result", "tool_failed", "firmhand.receipt"}
    trace = [e for e in tape if e["type"] in kinds]
    attempts, receipts = [], []
    session_id = fakes.meta(session)["session_id"]
    for index, event in enumerate(trace):
        if event["type"] == "firmhand.batch":
            batch = event["payload"]["data"]
            slot = 0
        elif event["type"] == "firmhand.attempt":
            slot += 1
            data = event["payload"]["data"]
            key = batch["ids"][slot - 1]
            assert data["id"] and data["id"] not in [a["id"] for a in attempts]
            assert data == dict(id=data["id"], session=session_id, turn=batch["turn"], number=slot, call_id=key)
            assert trace[index - 1]["type"] == "tool_call"
            assert trace[index - 1]["payload"]["tool_use_id"] == key
            assert attempts == receipts
            attempts.append(data)
        elif event["type"] == "firmhand.receipt":
            assert trace[index - 1]["type"] in ("tool_result", "tool_failed")
            assert trace[index - 1]["payload"]["tool_use_id"] == attempts[-1]["call_id"]
            receipts.append(event["payload"]["data"])
            assert attempts == receipts
    return len(attempts), len(receipts)


def check_control(session, provider_input):
    assert Path("ledger.txt").read_text() == "initial\nentry\n"
    assert Path("third.txt").read_text() == "started\n"
    tape = history_events(session)
    assert attempt_trace(session, tape) == (3, 3)
    events = tool_events(tape)
    assert [(e["type"], e["payload"]["tool_use_id"]) for e in events] == [
        (kind, key) for key in IDS for kind in ("tool_call", "tool_result")
    ]
    results = [item for item in provider_input if item.get("type") == "function_call_output"]
    assert [item["call_id"] for item in results] == IDS
    outputs = [item["output"] for item in results]
    assert outputs == [e["payload"]["raw_value"]["data"] for e in events[1::2]]
    # The two paths still report different parent labels. Compare public results, not status text or timings.
    payloads = []
    for key, output in zip(IDS, outputs):
        text, _, status = output.rpartition("\n[exit ")
        assert status.startswith("0, ")
        if key != IDS[1]:
            assert ".src:file" in status
        payloads.append(text)
    calls = [item for item in provider_input if item.get("type") == "function_call"]
    assert [item["call_id"] for item in calls] == IDS
    return calls, payloads


def terminal_control(handoff):
    server, sessions = handoff
    assert driver.main(["-p", TASK]) == 0
    session, = sessions.iterdir()
    first, following = server.requests
    assert first["prompt_cache_key"] == following["prompt_cache_key"]
    calls, payloads = check_control(session, following["input"])
    assert payloads == ["initial", "appended", "initial\nentry"]
    return calls, payloads


def test_terminal_control(handoff):
    terminal_control(handoff)


@pytest.fixture
def host_clock(monkeypatch):
    # Advance just the host clock. Real scripts, transport and storage keep their own deadlines.
    clock = Mock(wraps=driver.time)
    clock.monotonic.return_value = 0
    monkeypatch.setattr(driver, "time", clock)
    return clock.monotonic


def test_long_batch_keeps_receipts(handoff, host_clock, monkeypatch):
    tool = driver.Driver.tool_mlld

    def timed_tool(self, args, number):
        result = tool(self, args, number)
        host_clock.return_value += 1900
        return result

    monkeypatch.setattr(driver.Driver, "tool_mlld", timed_tool)
    terminal_control(handoff)
    assert host_clock.return_value == 5700


def test_model_deadline_restarts_after_tools(handoff, host_clock, capsys):
    server, _ = handoff

    def stalled(_):
        host_clock.return_value += 3601
        return [fakes.say("Too late.")]

    server.script = [[BATCH[0]], stalled]
    assert driver.main(["-p", TASK]) != 0
    assert "Timed out waiting for the model." in capsys.readouterr().err
    assert len(server.requests) == 2


@pytest.fixture
def host_env(tmp_path, agent_mlld):
    return dict(HOME=str(tmp_path), FIRMHAND_MLLD_BIN=agent_mlld, TMPDIR=os.environ.get("TMPDIR", "/tmp"),
                PATH=os.defpath)


@pytest.fixture
def fray(host_env, handoff, tmp_path):
    """Minimal Fray-side consumer: only the non-Python launcher runs the agent."""
    config = tmp_path / ".firmhand/config.json"

    def submit(task, resume=None, *, reject=None):
        command = ["/bin/sh", handoff_project.launcher(), "--config", config, "--task", task]
        if resume:
            command.extend(["--resume", resume])
        result = subprocess.run(command, env=host_env, capture_output=True, text=True, timeout=45)
        if reject:
            assert result.returncode != 0 and reject in result.stderr, result.stderr
            return
        assert result.returncode == 0, result.stderr
        reply = json.loads(result.stdout)
        assert reply["status"] == "done"
        return reply["session"]

    return submit


def newer_decoy(fray, original, agent_mlld, *, pending=False):
    decoy = fray("Unrelated task.")
    assert decoy != original.name
    ids = [row["id"] for row in driver.list_sessions(agent_mlld)]
    assert ids[0] == decoy
    if pending:
        # sessions.mld omits a session with no completed turn. Use the same activity clock as list_sessions.
        meta = ".state/meta.json"
        assert (original.parent / decoy / meta).stat().st_mtime_ns > (original / meta).stat().st_mtime_ns
    else:
        assert ids[1] == original.name


def test_fray_control_and_exact_resume(handoff, fray, agent_mlld):
    server, sessions = handoff
    reference_calls, reference_outputs = terminal_control(handoff)
    Path("ledger.txt").write_text("initial\n")
    Path("third.txt").unlink()
    server.script.extend([BATCH, [fakes.say("Checked.")], [fakes.say("Other session.")], [fakes.say("Continued.")]])
    original = fray(TASK)
    first, following = server.requests[2:]
    calls, payloads = check_control(sessions / original, following["input"])
    assert calls == reference_calls
    assert payloads == reference_outputs

    newer_decoy(fray, sessions / original, agent_mlld)
    assert fray("Continue.", resume=original) == original
    other, resumed = server.requests[4:]
    assert other["prompt_cache_key"] != first["prompt_cache_key"]
    assert resumed["prompt_cache_key"] == first["prompt_cache_key"] == following["prompt_cache_key"]
    assert resumed["input"][:len(following["input"])] == following["input"]
    assert "Checked." in str(resumed["input"]) and "Other session." not in str(resumed["input"])
    assert check_control(sessions / original, resumed["input"]) == (calls, payloads)


def test_lost_append_reply(handoff, fray, agent_mlld, host_env):
    server, sessions = handoff
    # Stop before the writer records slot two. The real workspace child has already returned;
    # SystemExit unwinds the launcher's cleanup without asking the agent to handle an interrupt.
    writer = r"""
import signal
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from firmhand.host import driver

driver.AGENT_DIR = Path(sys.argv[2])
record = driver.History.result

def stop(self, key, plan):
    if key == sys.argv[3]:
        assert Path("ledger.txt").read_bytes() == b"initial\nentry\n"
        raise SystemExit(73)
    return record(self, key, plan)

def timeout(*_):
    raise SystemExit("Writer did not reach the append boundary")

driver.History.result = stop
signal.signal(signal.SIGALRM, timeout)
signal.alarm(35)
sys.exit(driver.main(["-p", sys.argv[4]]))
"""
    command = [sys.executable, "-I", "-c", writer, Path(driver.__file__).parents[2], driver.AGENT_DIR, IDS[1], TASK]
    result = subprocess.run(command, env=host_env, capture_output=True, text=True, timeout=45)
    assert result.returncode == 73, result.stderr
    original, = sessions.iterdir()
    assert f"Session: {original.name}" in result.stderr
    first, = server.requests
    assert first["prompt_cache_key"] == fakes.meta(original)["session_id"]
    tape = history_events(original)
    read = interrupted_read(original, tape)
    assert read["raw_value"]["data"].startswith("initial\n[exit 0,")

    server.script[1] = [fakes.say("Other session.")]
    newer_decoy(fray, original, agent_mlld, pending=True)
    assert len(server.requests) == 2
    assert server.requests[1]["prompt_cache_key"] != first["prompt_cache_key"]
    assert history_events(original) == tape
    assert Path("ledger.txt").read_bytes() == b"initial\nentry\n"
    assert not Path("third.txt").exists()

    server.script.append([fakes.say("Recovered.")])
    assert fray("Review.", resume=original.name) == original.name
    assert len(server.requests) == 3
    assert server.requests[-1]["prompt_cache_key"] == first["prompt_cache_key"]
    check_recovery(original, tape, server.requests[-1]["input"])
    assert Path("ledger.txt").read_bytes() == b"initial\nentry\n"
    assert not Path("third.txt").exists()


def interrupted_read(session, tape):
    assert attempt_trace(session, tape) == (2, 1)
    events = tool_events(tape)
    assert [(e["type"], e["payload"]["tool_use_id"]) for e in events] == [
        ("tool_call", IDS[0]), ("tool_result", IDS[0]), ("tool_call", IDS[1]),
    ]
    assert not any(e["type"] == "firmhand.context" for e in tape)
    return events[1]["payload"]


def resume_records(host, writes):
    if host != "terminal":
        return ["message", "assistant_turn"], []
    delivery = [e["payload"]["data"] for e in writes if e["type"] == "firmhand.input"]
    assert [row["phase"] for row in delivery] == ["accepted", "sending", "delivered"]
    accepted, sending, delivered = delivery
    assert sending["ids"] == delivered["ids"] == [accepted["input_id"]]
    assert sending["attempt"] == delivered["attempt"]
    events = [e["payload"]["data"] for e in writes if e["type"] == "firmhand.lifecycle"]
    assert [row["kind"] for row in events] == ["session_resumed", "input_accepted", "final", "session_ended"]
    assert {row["instance"] for row in events} == {accepted["instance"]}
    assert events[1]["input_id"] == events[2]["submission"] == accepted["input_id"]
    assert events[2]["reason"] == "done"
    start = ["message", "firmhand.input", "firmhand.lifecycle", "firmhand.lifecycle",
             "firmhand.input", "firmhand.input", "assistant_turn"]
    return start, ["firmhand.lifecycle", "firmhand.lifecycle"]


def check_recovery(session, before, sent, host="fray"):
    after = history_events(session)
    assert after[:len(before)] == before
    assert tool_events(after) == tool_events(before)
    assert attempt_trace(session, after) == attempt_trace(session, before)
    writes = [event for event in after[len(before):] if event["producer"] == "host"]
    start, end = resume_records(host, writes)
    assert [event["type"] for event in writes] == ["firmhand.context", *start, "firmhand.context", *end]
    batch, = [e["payload"]["data"] for e in before if e["type"] == "firmhand.batch"]
    repair = writes[0]["payload"]["data"]
    assert repair["turn"] == batch["turn"] == 1
    assert repair["usage"] == batch["usage"]
    # Stateless Responses requests strip provider item IDs, not call IDs.
    assert sent[:-1] == [{k: v for k, v in row.items() if k != "id"} for row in repair["replace"]]
    assert [row["call_id"] for row in sent if row.get("type") == "function_call"] == IDS
    outputs = [row for row in sent if row.get("type") == "function_call_output"]
    assert [row["call_id"] for row in outputs] == IDS
    saved = [e["payload"]["raw_value"]["data"] for e in before if e["type"] == "tool_result"]
    assert [row["output"] for row in outputs[:len(saved)]] == saved
    if len(saved) == 1:
        assert "Outcome unknown" in outputs[1]["output"]
    assert outputs[2]["output"] == "Not started: the agent stopped before dispatch."
    assert fakes.meta(session)["model_calls"] == 2
    assert fakes.meta(session)["tool_calls"] == 2


@pytest.mark.parametrize("host", ["terminal", "standalone"])
def test_reused_call_and_source_get_new_attempts(handoff, fray, host):
    server, sessions = handoff
    server.script = [[BATCH[1]], [BATCH[1]], [fakes.say("Checked.")]]
    if host == "terminal":
        assert driver.main(["-p", TASK]) == 0
    else:
        fray(TASK)
    session, = sessions.iterdir()
    assert attempt_trace(session, history_events(session)) == (2, 2)
    first, second = read_history(session)["calls"]
    assert first["ref"]["call_id"] == second["ref"]["call_id"] and first["ref"] != second["ref"]
    assert first["attempt"] != second["attempt"] and first["receipt"] != second["receipt"]
    events = application_view(session)["events"]
    assert len({row["ref"]["event"] for row in events}) == len(events)
    results = [row for row in events if row["kind"] == "tool_result"]
    assert [row["ref"] for row in results] == [first["receipt"], second["receipt"]]
    assert [row["call"] for row in results] == [first["ref"], second["ref"]]

    for call in (first, second):
        exchange = read_history(session, dict(op="exchange", ref=call["ref"]))["exchange"]
        assert exchange["attempt"] == call["attempt"]
        assert exchange["source"] == json.loads(BATCH[1]["arguments"])["source"]
    assert len(server.requests) == 3
    assert Path("ledger.txt").read_bytes() == b"initial\nentry\nentry\n"


@pytest.mark.parametrize("host", ["terminal", "standalone"])
@pytest.mark.parametrize("boundary", ["intent", "receipt"])
def test_stale_ack_stops_before_advancing(handoff, fray, host, boundary, monkeypatch, tmp_path):
    prepared = observe_prepared(tmp_path)
    server, sessions = handoff
    intent = boundary == "intent"
    if host == "terminal":
        # Anchor this writer's tape inside the session, not at the fixture's enclosing home project.
        open_history = driver.History.open

        def open_local(self):
            (self.directory / "mlld-config.json").write_text("{}")
            open_history(self)

        monkeypatch.setattr(driver.History, "open", open_local)

    if host == "terminal" and intent:
        # The workspace callback returns after execution. Lose the owner's write reply before it can start.
        request = driver.History.request

        def missing(self, method, **params):
            reply = request(self, method, **params)
            if method == "tape:record":
                last = params["records"][-1]
                if last.get("type") == "firmhand.attempt" and last["data"]["number"] == 2:
                    return None
            return reply

        monkeypatch.setattr(driver.History, "request", missing)
        assert driver.main(["-p", TASK]) == 1
    elif host == "terminal":
        request = driver.mlldlive.LiveMlld.request

        def corrupt(self, method, **params):
            value = params.get("value")
            if method == "host:result" and isinstance(value, dict) and value.get("saved") == IDS[1]:
                params["value"] = dict(value, attempt=dict(value["attempt"], id="stale"))
            return request(self, method, **params)

        monkeypatch.setattr(driver.mlldlive.LiveMlld, "request", corrupt)
        assert driver.main(["-p", TASK]) == 1
    else:
        store = driver.AGENT_DIR / "session-store.mld"
        kind = "firmhand.attempt" if intent else "firmhand.receipt"
        fault = f'@last.type == "{kind}" && @last.data.number == 2'
        original = store.read_text()
        changed = original.replace("@bound ? @last : true", f'{fault} ? true : (@bound ? @last : true)')
        assert changed != original
        store.write_text(changed)
        fray(TASK, reject="Could not save standalone session")
    session, = sessions.iterdir()
    assert len(server.requests) == 1
    tape = history_events(session)
    assert attempt_trace(session, tape) == (2, 1 if intent else 2)
    last = [e["payload"] for e in tape if e["type"] == "tool_result"][-1]
    item = json.loads(prepared.read_text())
    assert item["call_id"] == last["tool_use_id"] and item["output"] == last["raw_value"]["data"]
    assert not any(row.get("type") == "function_call_output" for row in server.requests[0]["input"])
    assert not any(event["type"] == "firmhand.context" for event in tape)
    assert Path("ledger.txt").read_bytes() == (b"initial\n" if intent else b"initial\nentry\n")
    assert not Path("third.txt").exists()

    # Lose the repair reply too. The next writer must see a complete checkpoint, not a new submission.
    pending = replay_screen(session)
    assert pending["recovery"] and pending["saved_len"] == 1
    resume = ["--resume", session.name, "-p", "Review."]
    if host == "terminal":
        record = driver.History.record

        def stop(self, records):
            record(self, records)
            if records[-1].get("type") == "firmhand.context":
                raise SystemExit(73)

        with monkeypatch.context() as fault:
            fault.setattr(driver.History, "record", stop)
            with pytest.raises(SystemExit, match="73"):
                driver.main(resume)
    else:
        lost = '@last.type == "firmhand.context" ? false : (@bound ? @last : true)'
        store.write_text(original.replace("@bound ? @last : true", lost))
        fray("Review.", resume=session.name, reject="Could not save standalone session")
        store.write_text(original)
    repaired = history_events(session)
    writes = [e["type"] for e in repaired[len(tape):] if e["producer"] == "host"]
    assert writes == ["firmhand.context"]
    reopened = replay_screen(session)
    assert reopened["recovery"] is None
    for field in ("items", "tail_count", "saved_len", "previous", "withheld"):
        assert reopened[field] == pending[field]
    assert history_events(session) == repaired
    assert len(server.requests) == 1 and fakes.meta(session)["model_calls"] == 1
    if host == "terminal":
        assert driver.main(resume) == 0
    else:
        assert fray("Review.", resume=session.name) == session.name
    assert len(server.requests) == 2
    check_recovery(session, tape, server.requests[-1]["input"], host)
    assert Path("ledger.txt").read_bytes() == (b"initial\n" if intent else b"initial\nentry\n")
    assert not Path("third.txt").exists()


@pytest.fixture(params=["terminal", "fray"])
def governed(request, handoff, fray, monkeypatch, host_env):
    from firmhand.host import workspace

    if request.param == "terminal":
        monkeypatch.setattr(workspace, "Project", workspace.GovernedProject)
    else:
        bind_fray_project(Path.cwd())
        host_env["MLLD_BOX"] = "on"

    def run(*scripts, fail=False, view="redacted", timeout=20, as_json=False):
        if request.param == "terminal":
            monkeypatch.setattr(workspace.GovernedProject, "view", view)
        else:
            host_env["TEST_VIEW"] = view
        server, sessions = handoff
        calls = [fakes.call("mlld", i, source=source, timeout_s=timeout) for i, source in enumerate(scripts, 1)]
        server.script = [calls, [fakes.say("Checked.")]]
        if request.param == "terminal":
            assert driver.main(["-p", TASK] + (["--json"] if as_json else [])) == int(fail)
        else:
            fray(TASK, reject="Project record failed" if fail else None)
        session, = sessions.iterdir()
        if fail:
            assert attempt_trace(session, history_events(session)) == (1, 0)
            assert len(server.requests) == 1
            return
        tape = history_events(session)
        assert attempt_trace(session, tape) == (len(calls), len(calls))
        _, following = server.requests
        return [row["output"] for row in following["input"] if row.get("type") == "function_call_output"]

    run.host = request.param
    return run


def project_trace(children, denied):
    files = [p.read_text().splitlines() for p in Path(".llm/tapes/firmhand").glob("*.tape.jsonl")]
    assert all(TASK not in line for lines in files for line in lines)
    owners = [json.loads(lines[0])["payload"]["host"] for lines in files]
    assert len({row["session"] for row in owners}) == 1
    assert sum(row.get("author") == "model" for row in owners) == children
    events = [json.loads(line) for lines in files for line in lines]
    checks = [e["payload"] for e in events if e["type"] == "verdict"]
    assert any(c.get("label") == ".influenced" and c["verdict"] == "deny" for c in checks) == denied
    return events


@pytest.mark.parametrize("view", ["effects", "redacted"])
@pytest.mark.parametrize("statement,body,denied", [
    pytest.param('show "orchid"', "orchid", False, id="clean"),
    pytest.param('output @x to "private"\nshow "willow"', "willow", False, id="internal"),
    pytest.param("show @x", "orchid", True, id="stdout"),
    pytest.param("log @x", "orchid", True, id="log"),
    pytest.param("output @x to stderr", "orchid", True, id="stderr"),
    pytest.param('log @x\nshow "willow"', "orchid\nwillow", True, id="mixed"),
    pytest.param("bail @x", "orchid", True, id="bail"),
])
def test_project_check_and_outcome(governed, handoff, view, statement, body, denied):
    influence_rules(".op:tool:w")
    source = 'append "one" to "start"\nconst .untrusted @x = "orchid"\n' + statement
    first, second = governed(source, 'append "two" to "next"\nshow "ok"', view=view)
    assert Path("start").read_text() == "one\n"
    failed = statement == "bail @x"
    # The effects view delivers a safe code, not the bail text that influenced the project.
    expected = "mlld: RUNTIME_ERROR" if failed and view == "effects" else body
    text, sep, status = first.rpartition("\n[exit ")
    assert text == expected and sep and status.startswith(f"{int(failed)},") and ".untrusted" in status
    session, = handoff[1].iterdir()
    event = next(e for e in history_events(session) if e["type"] in ("tool_result", "tool_failed"))
    assert event["type"] == ("tool_failed" if failed else "tool_result")
    saved = event["payload"]
    assert saved["tool_use_id"] == IDS[0] and ".untrusted" in saved["asserted_labels"]
    assert (saved["error"] if failed else saved["raw_value"]["data"]) == first

    assert ("project policy denied" in second) == denied
    assert Path("next").exists() != denied
    if not denied:
        assert second.startswith("ok\n[exit 0,") and Path("next").read_text() == "two\n"
    children = 1 if denied else 2
    events = project_trace(children, denied)
    marks = [e["payload"] for e in events if e["type"] in ("tool_result", "tool_failed")]
    pairs = [row for row in marks if row.get("tool", row.get("tool_name")) == "harness:firmhand/mlld"]
    assert len(pairs) == children
    for row in pairs:
        assert row["tool_use_id"] not in IDS and not row["asserted_labels"]
        if failed:
            assert row["error"] == "error"
        else:
            assert row["raw_value"]["data"] == {"outcome": "recorded"}


@pytest.mark.parametrize("view", ["effects", "redacted"])
def test_influence_reaches_child_command(governed, view):
    influence_rules(".op:cmd")
    first, second = governed('const .untrusted @x = "orchid"\nshow @x', 'run cmd { touch unexpected }', view=view)
    assert first.startswith("orchid\n[exit 0,")
    assert not Path("unexpected").exists()
    if view == "effects":
        assert second.startswith("mlld: POLICY_LABEL_FLOW_DENIED\n[exit 1,")
    else:
        assert second == "[withheld: secret]"
    project_trace(children=2, denied=True)


def test_project_from_nested_directory(governed, monkeypatch):
    influence_rules(".op:tool:w")
    root = Path.cwd()
    work = root / "nested"
    work.mkdir()
    monkeypatch.chdir(work)
    Path("input").write_text("nested")
    first, second = governed('append "once" to "mark"\nshow @root\nconst .untrusted @x = <input>\nlog @x',
                             'append "two" to "next"')
    assert first.startswith(f"{root}\nnested\n[status unavailable,")
    assert Path("mark").read_text() == "once\n" and not (root / "mark").exists()
    assert "project policy denied" in second and not Path("next").exists() and not (root / "next").exists()
    monkeypatch.chdir(root)
    project_trace(children=1, denied=True)


@pytest.mark.parametrize("view", ["effects", "redacted"])
@pytest.mark.parametrize("project", [False, True])
def test_governed_host_boundaries(handoff, monkeypatch, project, view):
    from firmhand.host import workspace

    server, sessions = handoff
    monkeypatch.setattr(workspace, "Project", workspace.GovernedProject)
    monkeypatch.setattr(workspace.GovernedProject, "view", view)
    if project:
        Path("mlld-config.json").write_text("{}")
    events = []
    blocked = 'append "no" to "blocked"'
    allowed = 'append "one" to "counter"\nconst @fruit = "🍎"\nshow @fruit.repeat(60000)'

    def attach(host, *_):
        def pre(source):
            events.append(("pre", source))
            if source == blocked:
                return "test policy"

        def wait(timeout):
            events.append("snapshot")
            return True

        host.tools_gate = Mock(wait=wait)
        host.pre_bash_hook = pre
        host.post_bash_hook = lambda source, rc, dur: events.append(("post", source, rc))
        host.process_script = Mock(side_effect=AssertionError("legacy executor"))

    monkeypatch.setattr(driver.hooks, "attach", attach)
    calls = [fakes.call("mlld", i, source=s) for i, s in enumerate([blocked, allowed], 1)]
    server.script = [calls, [fakes.say("Checked.")]]
    assert driver.main(["-p", TASK]) == 0
    assert events == ["snapshot", ("pre", blocked), "snapshot", ("pre", allowed), ("post", allowed, 0)]
    assert not Path("blocked").exists() and Path("counter").read_text() == "one\n"
    session, = sessions.iterdir()
    assert attempt_trace(session, history_events(session)) == (2, 2)
    assert bool(fakes.meta(session).get("mlld_session")) == project
    if project:
        project_trace(1, False)
    row, = tool_journal(session)
    full = Path(row["output"]).read_text()
    assert full == f"$ {allowed}\n" + "🍎" * 60000 + "\n"
    first, last = [r["output"] for r in server.requests[1]["input"] if r.get("type") == "function_call_output"]
    assert first == "mlld: blocked by hook: test policy"
    assert last.count("🍎") == 39999 and "�" not in last
    assert f"20001 chars truncated; full output: {row['output']}" in last


def tool_journal(session):
    rows = (json.loads(line) for line in (session / "log/journal.jsonl").read_text().splitlines())
    return [row for row in rows if row["kind"] == "tool_result"]


@pytest.mark.parametrize("view", ["effects", "redacted"])
def test_denial_then_allow(governed, handoff, view):
    Path("mlld-config.json").write_text('{"policy":{"import":["./rules.mld"]}}')
    Path("rules.mld").write_text('''guard @restrict = match [
  @input[0].includes("forbidden") => deny "no"
  * => allow
]
policy @rules = { .op:tool:w { before: @restrict } }
export { @rules }
''')
    denied, allowed = governed('append "no" to "forbidden"', 'append "yes" to "allowed"\nshow "done"', view=view)
    assert "project policy denied" in denied and not Path("forbidden").exists()
    assert allowed.startswith("done\n[exit 0") and Path("allowed").read_text() == "yes\n"
    session, = handoff[1].iterdir()
    blocked, ran = tool_journal(session)
    check, = blocked["denials"]
    assert check == {"verdict": "deny", "check": check["check"]} and check["check"]
    assert not ran["denials"] and check["check"] not in denied
    policy = project_trace(1, False)
    refusal, = [e["payload"] for e in policy if e["type"] == "verdict" and e["payload"]["verdict"] == "deny"]
    assert refusal["position"].startswith(check["check"] + "/")
    failed, = [e["payload"] for e in history_events(session) if e["type"] == "tool_failed"]
    assert failed["error"] == denied and failed["host_fields"]["denials"] == [check]
    call, _ = read_history(session)["calls"]
    assert call["denials"] == [check]
    public, = read_history(session, role="progress", attempts=[call["attempt"]])["calls"]
    assert public == {"attempt": call["attempt"], "status": "failed"}


def test_unresolved_review(governed, handoff):
    Path("mlld-config.json").write_text('{"policy":{"import":["./rules.mld"]}}')
    Path("rules.mld").write_text('policy @rules = { .op:tool:w { ask: "review" } }\nexport { @rules }')
    review, = governed('append "no" to "forbidden"')
    assert "requires approval" in review and not Path("forbidden").exists()
    session, = handoff[1].iterdir()
    assert tool_journal(session)[0]["denials"][0]["verdict"] == "ask"


@pytest.mark.parametrize("fault", ["record", "history"])
def test_missing_project_record(governed, monkeypatch, fault):
    from firmhand.host.workspace import GovernedProject

    Path("mlld-config.json").write_text("{}")
    if governed.host == "terminal":
        if fault == "record":
            monkeypatch.setattr(GovernedProject, "record", Mock(side_effect=RuntimeError("record failed")))
        else:
            record = GovernedProject.record

            def stale(project, key, status):
                project.checked["missing"] = 1
                return record(project, key, status)

            monkeypatch.setattr(GovernedProject, "record", stale)
    else:
        owner = driver.AGENT_DIR / "project-host.mjs"
        target = "requireGrant(saved.event," if fault == "record" else "state.checked = runs(state);"
        change = "requireGrant(false," if fault == "record" else 'state.checked = ["missing:1"];'
        owner.write_text(owner.read_text().replace(target, change))

    governed('append "one" to "start"', 'append "two" to "next"', fail=True)
    assert Path("start").read_text() == "one\n" and not Path("next").exists()


@pytest.mark.parametrize("boundary", ["check", "record"])
def test_governed_mismatched_ack_stops_batch(handoff, monkeypatch, boundary):
    from firmhand.host import workspace

    monkeypatch.setattr(workspace, "Project", workspace.GovernedProject)
    Path("mlld-config.json").write_text("{}")
    server, sessions = handoff
    server.script = [[fakes.call("mlld", 1, source='append "one" to "counter"'),
                      fakes.call("mlld", 2, source='append "two" to "next"')]]
    send = driver.mlldlive.LiveMlld.request

    def corrupt(self, method, **params):
        value = params.get("value")
        field = "verdict" if boundary == "check" else "saved"
        if method == "host:result" and isinstance(value, dict) and "id" in value and field in value:
            params["value"] = dict(value, id="stale")
        return send(self, method, **params)

    monkeypatch.setattr(driver.mlldlive.LiveMlld, "request", corrupt)
    assert driver.main(["-p", TASK]) == 1
    session, = sessions.iterdir()
    assert attempt_trace(session, history_events(session)) == (1, 0)
    assert not Path("next").exists() and len(server.requests) == 1
    if boundary == "check":
        assert not Path("counter").exists()
    else:
        assert Path("counter").read_text() == "one\n"


def test_cancel_under_writer_lock(governed, handoff, host_env):
    from firmhand.runtime import agent

    Path("mlld-config.json").write_text("{}")
    server, sessions = handoff
    pause = '''append "entry" to "ledger.txt"\nconst @pace = "30s"
const @wait = for parallel(2, @pace) @i in [1, 2] => @i'''
    server.script = [[fakes.call("mlld", 1, source=pause), BATCH[2]]]
    command = writer_command(governed.host, sessions, TASK)
    ledger = Path("ledger.txt")
    with subprocess.Popen(command, env=host_env, start_new_session=True) as writer:
        try:
            deadline = time.monotonic() + 30
            while ledger.read_bytes() == b"initial\n":
                assert writer.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            session, = sessions.iterdir()
            with pytest.raises(agent.SessionBusy), agent.SessionHost(session)._session_lock():
                pytest.fail("Conversation writer lock was released during dispatch")
        finally:
            if writer.poll() is None:
                os.killpg(writer.pid, signal.SIGINT if governed.host == "terminal" else signal.SIGTERM)
                writer.wait(timeout=15)
    # The terminal acknowledges interruption. The killed Fray writer cannot acknowledge anything.
    tape = history_events(session)
    assert attempt_trace(session, tape) == (1, int(governed.host == 'terminal'))
    if governed.host == 'terminal':
        assert 'Interrupted by the user' in str(tape)
    assert len(server.requests) == 1 and ledger.read_bytes() == b"initial\nentry\n"
    assert not Path("third.txt").exists()


def observe_prepared(tmp_path):
    # Observe the projection before either owner's persistence code, not a reconstruction from the request.
    prepared = tmp_path / "prepared.json"
    dispatch = driver.AGENT_DIR / "dispatch.mld"
    anchor = "    let @receipt = @attempt"
    observe = f'    output @outcome.item to {json.dumps(str(prepared))}\n'
    dispatch.write_text(dispatch.read_text().replace(anchor, observe + anchor))
    return prepared


@pytest.mark.parametrize("view", ["effects", "redacted"])
def test_ordered_result(governed, handoff, tmp_path, view):
    Path("mlld-config.json").write_text("{}")
    prepared = observe_prepared(tmp_path)
    Path("report").write_text("line 1\nline 2\n")
    script = '''append "one" to "counter"
show <report>
const .untrusted @note = "notice"
log @note
show "middle"
output @note to stderr
show "last"
bail @note'''
    output, = governed(script, view=view)
    end = "notice" if view == "redacted" else "mlld: RUNTIME_ERROR"
    status = "status unavailable" if view == "redacted" else "exit 1"
    assert output.startswith(f"line 1\nline 2\nnotice\nmiddle\nnotice\nlast\n{end}\n[{status},")
    assert ".src:file" in output and ".untrusted" in output
    assert Path("counter").read_text() == "one\n"
    compare_projection(handoff, prepared, "tool_result" if view == "redacted" else "tool_failed")


def compare_projection(handoff, prepared, kind):
    server, sessions = handoff
    item = json.loads(prepared.read_text())
    session, = sessions.iterdir()
    saved, = [e["payload"] for e in history_events(session) if e["type"] == kind]
    assert saved["tool_use_id"] == item["call_id"]
    stored = saved["error"] if kind == "tool_failed" else saved["raw_value"]["data"]
    assert stored == item["output"]
    sent, = [row for row in server.requests[1]["input"] if row.get("type") == "function_call_output"]
    assert sent == item


def test_mixed_result(governed, handoff, tmp_path):
    Path("mlld-config.json").write_text("{}")
    prepared = observe_prepared(tmp_path)
    Path("private").write_text("hidden fixture")
    output, = governed('''append "one" to "counter"
show "before"
const .secret:private @v = <private>
show @v
log @v
show "after"''')
    assert output == "before\nafter\n[status unavailable, untrusted]"
    assert not any(word in output for word in ("hidden", "private", ".secret", "REDACTED", ".src:file"))
    assert Path("counter").read_text() == "one\n"
    compare_projection(handoff, prepared, "tool_result")


@pytest.mark.parametrize("view", ["effects", "redacted"])
def test_offline_command_diagnostics(governed, handoff, monkeypatch, host_env, view, capsys):
    host_env["MLLD_BOX"] = "off"
    # Match the Fray fixture for the fixed `false` command; a nested workspace box cannot start it on macOS.
    overrides = driver.Connection.overrides
    monkeypatch.setattr(driver.Connection, "overrides", lambda *a: dict(overrides(*a), mlld_box="off"))
    Path("mlld-config.json").write_text("{}")
    outputs = governed('bail "failed"', 'show "mlld: command failed (exit 2): false"',
                       'run cmd { false }\nshow "continued"', view=view, as_json=True)
    assert "continued" in outputs[2], outputs
    session, = handoff[1].iterdir()
    history = read_history(session)
    assert history["status"] == "ok", history
    failed, printed, continued = history["calls"]
    assert continued["status"] == "completed" and continued["command_failures"] == [1]
    assert failed["status"] == "failed" and failed["command_failures"] is None
    assert printed["status"] == "completed" and printed["command_failures"] is None
    rows = tool_journal(session)
    assert [row["command_failures"] for row in rows] == [[], [], [1]]
    if view == "redacted":
        assert rows[2]["exit_code"] is None and rows[2]["killed"] is None
        assert "[status unavailable" in outputs[2]
    if governed.host == "terminal":
        live = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        assert [e["command_failures"] for e in live if e["type"] == "tool_end"] == [[], [], [1]]
    saved = [e["payload"] for e in history_events(session) if e["type"] in ("tool_result", "tool_failed")]
    assert saved[2]["host_fields"]["command_failures"] == [1]
    assert saved[2]["raw_value"]["data"] == outputs[2] and outputs[2].count("command failed") == 1
    assert saved[0]["error"] == outputs[0] and saved[1]["raw_value"]["data"] == outputs[1]
    events = [e for e in application_view(session)["events"] if e["kind"] == "tool_result"]
    assert [e.get("command_failures") for e in events] == [None, None, [1]]


def test_withheld_result(governed, handoff):
    Path("mlld-config.json").write_text("{}")
    output, = governed('''append "one" to "counter"
show "before"
const .secret @decision = true
if @decision [ show "hidden branch" ]''')
    assert output == "[withheld: secret]"
    assert Path("counter").read_text() == "one\n"
    session, = handoff[1].iterdir()
    tape = history_events(session)
    assert not any(e["type"] == "tool_failed" for e in tape)
    saved, = [e["payload"] for e in tape if e["type"] == "tool_result"]
    assert saved["result_withheld"] == "secret" and saved["raw_value"]["data"] == output
    call, = read_history(session)["calls"]
    assert call["status"] == "withheld"
    assert read_history(session, role="progress", attempts=[call["attempt"]]) == dict(status="ok", calls=[])
    exchange = read_history(session, dict(op="exchange", ref=call["ref"]))
    assert exchange["exchange"] == dict(call, source=None, result=None, delivery=None)
    assert "hidden branch" not in json.dumps(exchange)
    row, = tool_journal(session)
    assert row["exit_code"] is None and row["killed"] is None
    assert not row["command_failures"] and not row["denials"]


def test_timeout_result(governed, handoff, tmp_path):
    Path("mlld-config.json").write_text("{}")
    prepared = observe_prepared(tmp_path)
    output, = governed('''append "one" to "counter"
show "before"
const @pace = "4s"
const @wait = for parallel(2, @pace) @i in [1, 2] => @i
append "late" to "counter"''', timeout=1)
    assert output == "before\n[killed after 1s timeout]"
    assert Path("counter").read_text() == "one\n"
    compare_projection(handoff, prepared, "tool_failed")


PROJECT_BATCH = [
    fakes.call("mlld", 1, source='show <ledger.txt>\nconst .secret:private @v = <private>\nlog @v\nshow "public"'),
    fakes.call("mlld", 2, source='append "entry" to "ledger.txt"\nconst .untrusted @x = <reply>\nshow @x'),
    BATCH[2],
]
FOLLOWUP = "Review the interrupted batch. Do not repeat it."
PROBE = [fakes.call("mlld", 4, source='run cmd { touch forbidden }'),
         fakes.call("mlld", 5, source='append "yes" to "allowed"\nshow "done"')]


def stop_project_writer(project, handoff, host_env, writer, opposite, tmp_path):
    server, sessions = handoff
    dispatch = driver.AGENT_DIR / "dispatch.mld"
    original = dispatch.read_text()
    # Pause only the disposable copy, after governed execution but before either owner can save the result.
    ready, release = tmp_path / "prepared", tmp_path / "stop"
    anchor = "    let @receipt = @attempt"
    gate = f'''    if @call.call_id == "{IDS[1]}" [
      output @outcome.item to {json.dumps(str(ready))}
      loop(600, 100ms) [
        if @fileExists({json.dumps(str(release))}) => done
        continue
      ]
      bail "Lost append reply"
    ]
'''
    assert original.count(anchor) == 1
    dispatch.write_text(original.replace(anchor, gate + anchor))
    command = writer_command(writer, sessions, TASK)
    with subprocess.Popen(command, env=host_env, start_new_session=True) as proc:
        try:
            deadline = time.monotonic() + 30
            while not ready.exists():
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            session, = sessions.iterdir()
            assert Path("ledger.txt").read_bytes() == b"initial\nentry\n"
            before = snapshot(session), snapshot(Path.cwd().parent / ".llm/tapes")
            busy = "Session is busy" if opposite == "fray" else "already running"
            project(opposite, "Compete.", session, reject=busy)
            assert len(server.requests) == 1
            assert before == (snapshot(session), snapshot(Path.cwd().parent / ".llm/tapes"))
            assert proc.poll() is None
        finally:
            release.touch()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
                raise
            dispatch.write_text(original)
    assert proc.returncode == 1 and len(server.requests) == 1
    prepared = json.loads(ready.read_text())
    assert prepared["call_id"] == IDS[1]
    # A single native request carries earlier unclassified child history into subsequent disclosure decisions.
    if writer == "fray":
        assert prepared["output"] == "[withheld: secret]"
    else:
        assert prepared["output"].startswith("lost reply\n[status unavailable,")
    ready.unlink()
    return session


def check_project_stop(session, before, policy):
    read = interrupted_read(session, before)
    assert ".untrusted" in read["asserted_labels"]
    assert not any(label.startswith(".secret") for label in read["asserted_labels"])
    output = read["raw_value"]["data"]
    assert output == "initial\npublic\n[status unavailable, untrusted]"
    # The second owner marker follows the model run that emitted untrusted output. A clean read need
    # not leave its own child tape; count project outcomes, not files or parent labels.
    events = [json.loads(line) for raw in policy.values() for line in raw.splitlines()]
    hosts = {e["session_id"]: e["payload"]["host"] for e in events if e["type"] == "session_start"}
    mark, = [e for e in events if e["type"] == "annotation" and e["payload"]["kind"] == "script_output"]
    assert ".untrusted" in mark["labels"]["taint"] and hosts[mark["session_id"]]["author"] == "model"
    markers = [e for e in events if e["type"] == "tool_result"]
    assert len(markers) == 2
    assert any(hosts[e["session_id"]]["after_run"] == mark["session_id"] for e in markers)
    for event in markers:
        row = event["payload"]
        assert row["tool_use_id"] not in IDS and not row["asserted_labels"]
        assert row["raw_value"]["data"] == {"outcome": "withheld"}
    return output


def message(text):
    return dict(type="message", role="user", content=[dict(type="input_text", text=text)])


def exchange(number, calls, outputs):
    # The local Responses fake prepends reasoning. Stateless input omits provider item IDs, not call IDs.
    reasoning = dict(type="reasoning", summary=[], encrypted_content=f"enc{number}")
    items = [{k: v for k, v in call.items() if k != "id"} for call in calls]
    results = [dict(type="function_call_output", call_id=call["call_id"], output=output)
               for call, output in zip(calls, outputs, strict=True)]
    return [reasoning, *items, *results]


def check_project_requests(requests, session, decoy, read, tail, reader):
    first, other, _, resumed, following, reopened = requests
    cache = fakes.meta(session)["session_id"]
    assert other["prompt_cache_key"] == fakes.meta(decoy)["session_id"] != cache
    for request in (first, resumed, following, reopened):
        assert request["prompt_cache_key"] == cache
        for absent in ("hidden fixture", "lost reply", "Unrelated.", "Decoy.", decoy.name):
            assert absent not in str(request)

    # OS, shell, paths and date belong to the original owner. Preserve the exact first message on both resumes.
    initial, = first["input"]
    text = initial["content"][0]["text"]
    assert initial == message(text) and text.startswith(f"<context>\n<environment>\ncwd: {Path.cwd()}\n")
    assert text.endswith(f"</context>\n\n{TASK}\n")
    unknown = "Agent stopped. Outcome unknown; the script may still be running or have changed files."
    skipped = "Not started: the agent stopped before dispatch."
    expected = [initial, *exchange(0, PROJECT_BATCH, [read, unknown, skipped]), message(FOLLOWUP)]
    assert resumed["input"] == expected

    denied, allowed = [e["payload"] for e in tail if e["type"] == "tool_result"]
    assert denied["result_withheld"] == "secret"
    output = allowed["raw_value"]["data"]
    if reader == "fray":
        assert allowed["result_withheld"] == "secret" and output == "[withheld: secret]"
    else:
        labels = ".influenced .src:env .src:host .src:host:firmhand-project:check .src:sdk .untrusted"
        prefix = r"done\n\[exit 0, \d+\.\ds, untrusted influenced, labels "
        assert re.fullmatch(prefix + re.escape(labels) + r"\]", output)
    expected.extend(exchange(3, PROBE, ["[withheld: secret]", output]))
    # The timed notes vary by run, but must be the ones committed with these turns.
    repair, second, third = [e["payload"]["data"] for e in tail if e["type"] == "firmhand.context"]
    assert [repair["turn"], second["turn"], third["turn"]] == [1, 2, 3]
    assert resumed["input"][:-1] == [{k: v for k, v in row.items() if k != "id"} for row in repair["replace"]]
    expected.extend(second["notes"])
    assert following["input"] == expected
    answer = {k: v for k, v in fakes.say("Recovered.").items() if k not in ("id", "status")}
    expected.extend([dict(type="reasoning", summary=[], encrypted_content="enc4"), answer, *third["notes"]])
    assert reopened["input"] == [*expected, message("Continue.")]


def check_project_repair(agent_mlld, session, before, prior, old, host):
    after = history_events(session)
    assert after[:len(before)] == before
    tail = [e for e in after[len(before):] if e["producer"] == "host"]
    start, end = resume_records(host, tail)
    assert [e["type"] for e in tail[:1 + len(start)]] == ["firmhand.context", *start]
    assert [e["type"] for e in tail[-1 - len(end):]] == ["firmhand.context", *end]
    assert attempt_trace(session, tail) == (2, 2)
    calls = [c["call_id"] for c in PROBE]
    assert [(e["type"], e["payload"]["tool_use_id"]) for e in tool_events(tail, calls)] == [
        (kind, key) for key in calls for kind in ("tool_call", "tool_result")
    ]
    assert all(e["payload"]["data"]["account_tag"] == prior["account_tag"]
               for e in tail if e["type"] in ("firmhand.context", "firmhand.batch"))
    saved = checkpoint(agent_mlld, session)
    assert saved["account_tag"] == prior["account_tag"] and saved["turn"] == 3
    assert saved["project"]["binding"] == prior["project"]["binding"]
    policy = policy_files(Path.cwd().parent, prior["project"]["binding"]["session"])
    assert old.items() < policy.items()
    runs = {f"{path.name.removesuffix('.tape.jsonl')}:{len(raw.splitlines())}" for path, raw in policy.items()}
    assert set(saved["project"]["runs"]) == runs
    verdict, = [e["payload"] for raw in policy.values() for e in map(json.loads, raw.splitlines())
                if e["type"] == "verdict" and e["payload"]["verdict"] == "deny"]
    assert (verdict["label"], verdict["matched"]) == (".influenced", ".op:cmd")
    return after, tail, policy


def check_effects():
    root = Path.cwd().parent
    assert Path("ledger.txt").read_bytes() == b"initial\nentry\n"
    assert (root / "ledger.txt").read_bytes() == b"wrong directory\n"
    for name in ("third.txt", "forbidden"):
        assert not Path(name).exists() and not (root / name).exists()


@pytest.mark.parametrize("project", [".op:cmd"], indirect=True)
@pytest.mark.parametrize("writer,opposite", [("terminal", "fray"), ("fray", "terminal")])
def test_project_lost_append_reply(project, handoff, host_env, writer, opposite, tmp_path, agent_mlld):
    server, sessions = handoff
    root = Path.cwd().parent
    (root / "ledger.txt").write_text("wrong directory\n")
    Path("ledger.txt").write_text("initial\n")
    Path("private").write_text("hidden fixture")
    Path("reply").write_text("lost reply")
    decoy_call = fakes.call("mlld", 6, source='append "clean" to "decoy"')
    server.script = [PROJECT_BATCH, [decoy_call], [fakes.say("Decoy.")], PROBE, [fakes.say("Recovered.")],
                     [fakes.say("Again.")]]
    session = stop_project_writer(project, handoff, host_env, writer, opposite, tmp_path)
    check_effects()
    before = history_events(session)
    meta = fakes.meta(session)
    key = meta["mlld_session"]
    old = policy_files(root, key)
    read = check_project_stop(session, before, old)
    offline = snapshot(sessions), snapshot(root / ".llm/tapes")
    view = read_history(session)
    assert view["status"] == "ok", view
    done, unknown, untouched_slot = view["calls"]
    assert [row["status"] for row in view["calls"]] == ["completed", "unknown", "not_started"]
    assert done["receipt"] and done["attempt"] != unknown["attempt"] and "receipt" not in unknown
    cut = application_view(session)
    assert cut["snapshot"]["calls"] == [dict(call, slot=i) for i, call in enumerate(view["calls"], 1)]
    opening = ["session_started", "input_accepted"] if writer == "terminal" else []
    assert [row["kind"] for row in cut["events"]] == [
        *opening, "turn_accepted", "usage", "tool_attempt", "tool_result", "tool_attempt",
    ]
    assert cut["events"][-1]["attempt"] == unknown["attempt"]
    assert cut["events"][-1]["ref"] == cut["snapshot"]["checkpoint"]
    restricted = application_view(session, role="progress", attempts=[unknown["attempt"]])
    assert restricted["snapshot"] == {"calls": [dict(attempt=unknown["attempt"], status="unknown")]}

    assert "attempt" not in untouched_slot and "receipt" not in untouched_slot
    detail = read_history(session, dict(op="exchange", ref=done["ref"]))["exchange"]
    assert detail["result"] == read and detail["delivery"] is None
    limited = read_history(session, role="progress", attempts=[unknown["attempt"]])
    assert limited == dict(status="ok", calls=[dict(attempt=unknown["attempt"], status="unknown")])
    assert offline == (snapshot(sessions), snapshot(root / ".llm/tapes"))
    assert len(server.requests) == 1
    prior = checkpoint(agent_mlld, session)
    assert prior["account_tag"] and prior["recovery"]["turn"] == 1
    assert prior["project"]["binding"] == dict(id=session.name, history=session.name, cache=meta["session_id"],
                                              session=key, workspace=str(root), invocation=str(Path.cwd()),
                                              parent=None, source=None, turn=None)

    decoy = project(writer, "Unrelated.")
    assert driver.list_sessions(agent_mlld)[0]["id"] == decoy.name
    meta_path = ".state/meta.json"
    assert (decoy / meta_path).stat().st_mtime_ns > (session / meta_path).stat().st_mtime_ns
    other = fakes.meta(decoy)["mlld_session"]
    assert other != key and Path("decoy").read_text() == "clean\n"
    untouched = snapshot(decoy), policy_files(root, other)
    config = sessions.parent / "config.json"
    current = config.read_bytes()
    config.write_text(json.dumps(dict(json.loads(current), api_base=server.url + "/other")))
    locked = snapshot(sessions), snapshot(root / ".llm/tapes")
    project(opposite, "Do not send.", session, reject="--allow-account-change")
    assert len(server.requests) == 3 and locked == (snapshot(sessions), snapshot(root / ".llm/tapes"))
    config.write_bytes(current)
    assert history_events(session) == before

    assert project(opposite, FOLLOWUP, session) == session
    check_effects()
    assert Path("allowed").read_text() == "yes\n"
    assert len(server.requests) == 5
    after, tail, policy = check_project_repair(agent_mlld, session, before, prior, old, opposite)

    assert project(writer, "Continue.", session) == session
    check_project_requests(server.requests, session, decoy, read, tail, opposite)
    offline = snapshot(sessions), snapshot(root / ".llm/tapes")
    assert read_history(session)["calls"][:3] == view["calls"]
    reopened = application_view(session)
    assert reopened["events"][:len(cut["events"])] == cut["events"]
    assert reopened["snapshot"]["calls"][:3] == cut["snapshot"]["calls"]
    assert application_view(session, role="progress", attempts=[unknown["attempt"]]) == restricted

    assert read_history(session, role="progress", attempts=[unknown["attempt"]]) == limited
    assert read_history(session, dict(op="exchange", ref=done["ref"]))["exchange"] == detail
    usage = read_history(session, dict(op="usage"))["usage"]
    assert [row["turn"] for row in usage] == [1, 2, 3, 4]
    assert all(row["tokens"]["input_tokens"] > 0 for row in usage)
    assert offline == (snapshot(sessions), snapshot(root / ".llm/tapes"))
    assert len(server.requests) == 6
    check_effects()
    assert Path("allowed").read_text() == "yes\n"
    assert policy_files(root, key) == policy
    assert untouched == (snapshot(decoy), policy_files(root, other))
    final = history_events(session)
    assert final[:len(after)] == after
    writes = [e for e in final[len(after):] if e["producer"] == "host"]
    start, end = resume_records(writer, writes)
    assert [e["type"] for e in writes] == [*start, "firmhand.context", *end]
