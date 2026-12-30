"""Offline controls for the lost-reply handoff, using the real mlld agent."""
import json
import os
import subprocess
from pathlib import Path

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


def tool_events(session):
    events = history_events(session)
    batch, = [e["payload"]["data"] for e in events if e["type"] == "firmhand.batch"]
    assert batch["ids"] == IDS
    return [e for e in events if e["type"] in ("tool_call", "tool_result", "tool_failed")]


def check_control(session, provider_input):
    assert Path("ledger.txt").read_text() == "initial\nentry\n"
    assert Path("third.txt").read_text() == "started\n"
    events = tool_events(session)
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
def fray(agent_mlld, handoff, tmp_path):
    """Minimal Fray-side consumer: only the standalone launcher runs the agent."""
    launcher = driver.AGENT_DIR / "direct.sh"
    config = tmp_path / ".firmhand/config.json"
    env = dict(HOME=str(tmp_path), FIRMHAND_MLLD_BIN=agent_mlld, TMPDIR=os.environ.get("TMPDIR", "/tmp"))

    def submit(task, resume=None):
        command = ["/bin/sh", launcher, "--config", config, "--task", task]
        if resume:
            command.extend(["--resume", resume])
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, result.stderr
        reply = json.loads(result.stdout)
        assert reply["status"] == "done"
        return reply["session"]

    return submit


def newer_decoy(fray, original, agent_mlld):
    decoy = fray("Unrelated task.")
    assert decoy != original
    ids = [row["id"] for row in driver.list_sessions(agent_mlld)]
    assert ids[:2] == [decoy, original]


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

    newer_decoy(fray, original, agent_mlld)
    assert fray("Continue.", resume=original) == original
    other, resumed = server.requests[4:]
    assert other["prompt_cache_key"] != first["prompt_cache_key"]
    assert resumed["prompt_cache_key"] == first["prompt_cache_key"] == following["prompt_cache_key"]
    assert resumed["input"][:len(following["input"])] == following["input"]
    assert "Checked." in str(resumed["input"]) and "Other session." not in str(resumed["input"])
    assert check_control(sessions / original, resumed["input"]) == (calls, payloads)
