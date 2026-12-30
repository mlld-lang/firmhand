"""Offline controls for the lost-reply handoff, using the real mlld agent."""
import json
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
    for output, expected in zip(outputs, ["initial", "appended", "initial\nentry"]):
        assert output.startswith(expected + "\n[exit 0")


def test_terminal_control(handoff):
    server, sessions = handoff
    assert driver.main(["-p", TASK]) == 0
    session, = sessions.iterdir()
    first, following = server.requests
    assert first["prompt_cache_key"] == following["prompt_cache_key"]
    check_control(session, following["input"])