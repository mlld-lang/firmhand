"""Offline controls for the lost-reply handoff, using the real mlld agent."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

import fakes
from firmhand.host import driver

from .support import history_events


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


def tool_events(events):
    batch, = [e["payload"]["data"] for e in events if e["type"] == "firmhand.batch"]
    assert batch["ids"] == IDS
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
    """Minimal Fray-side consumer: only the standalone launcher runs the agent."""
    launcher = driver.AGENT_DIR / "direct.sh"
    config = tmp_path / ".firmhand/config.json"

    def submit(task, resume=None, *, reject=None):
        command = ["/bin/sh", launcher, "--config", config, "--task", task]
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
    assert payloads[:2] == reference_outputs[:2]
    # Standalone can emit a blank separator when displaying a multi-line file.
    assert payloads[2] in (reference_outputs[2], "initial\n\nentry")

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
    assert attempt_trace(original, tape) == (2, 1)
    events = tool_events(tape)
    assert [(e["type"], e["payload"]["tool_use_id"]) for e in events] == [
        ("tool_call", IDS[0]), ("tool_result", IDS[0]), ("tool_call", IDS[1]),
    ]
    assert events[1]["payload"]["raw_value"]["data"].startswith("initial\n[exit 0,")
    assert not any(e["type"] == "firmhand.context" for e in tape)

    server.script[1] = [fakes.say("Other session.")]
    newer_decoy(fray, original, agent_mlld, pending=True)
    assert len(server.requests) == 2
    assert server.requests[1]["prompt_cache_key"] != first["prompt_cache_key"]
    assert history_events(original) == tape
    assert Path("ledger.txt").read_bytes() == b"initial\nentry\n"
    assert not Path("third.txt").exists()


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
    assert len(server.requests) == 3
    assert Path("ledger.txt").read_bytes() == b"initial\nentry\nentry\n"


@pytest.mark.parametrize("host", ["terminal", "standalone"])
@pytest.mark.parametrize("boundary", ["intent", "receipt"])
def test_stale_ack_stops_before_advancing(handoff, fray, host, boundary, monkeypatch):
    server, sessions = handoff
    intent = boundary == "intent"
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
    assert not any(event["type"] == "firmhand.context" for event in tape)
    assert Path("ledger.txt").read_bytes() == (b"initial\n" if intent else b"initial\nentry\n")
    assert not Path("third.txt").exists()
