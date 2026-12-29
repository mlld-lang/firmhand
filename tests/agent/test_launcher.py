import contextlib
import io
import json
import sys
from unittest.mock import Mock

import pytest

import fakes
from firmhand.host import driver as run
from firmhand.host.exchange import LAUNCHER, Exchange
from repl_driver import wait_until


def test_launcher_consumes_only_public_outcomes(launch, agent_mlld):
    steps = iter([
        ("open", "start", "setup"),
        ("open", "login", "new"),
        ("drive", "create", dict(kind="failure", committed=False)),
        ("drive", "restart", dict(kind="failure", committed=False)),
        ("drive", "restart", dict(kind="failure", committed=True)),
        ("drive", "recover", dict(kind="reconnect")),
        ("drive", "reconnect", dict(kind="interrupt", tty=True, committed=True)),
        ("drive", "interrupt", dict(kind="end", code=0)),
        ("close", 0, "fork"),
        ("open", "fork", "resume"),
        ("drive", "restore", dict(kind="failure", committed=False)),
        ("drive", "recover", dict(kind="end", code=0)),
        ("close", 0, "new"),
        ("open", "new", "new"),
        ("drive", "create", dict(kind="interrupt", tty=False, committed=True)),
        ("close", 130, "exit"),
    ])

    def service(name, arg):
        operation, value, outcome = next(steps)
        assert (name, arg) == (operation, value)
        return outcome

    with contextlib.closing(run.History(agent_mlld, run.AGENT_DIR)) as host:
        exchange = Exchange(host.live, LAUNCHER, service, lambda *_: None, run.Stop)
        frame = exchange.execute({"tui": True})
    assert "error" not in frame and json.loads(frame["result"]["output"]) == {"status": 130}
    assert not list(steps)


def test_failed_setup_does_not_reopen_login(launch, monkeypatch, tmp_path):
    from firmhand.host import accounts

    server, store = launch
    store.has_login.return_value = False
    login = Mock(return_value=True)
    monkeypatch.setattr(accounts.Dialog, "manage", login)
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    with pytest.raises(run.SetupNeeded):
        run.main(["--tui", "Not sent."])
    login.assert_called_once_with("/login")
    assert not server.requests
    assert not (tmp_path / ".firmhand" / "sessions").exists()


def test_reconnect_fork_and_new_release_previous_session(launch, monkeypatch, tmp_path):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from firmhand.host import terminal

    server, _ = launch
    server.script = [[fakes.say(text)] for text in ("Alpha.", "Beta.", "Gamma.", "Delta.")]
    assert run.main(["-p", "Initial."]) == 0
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    entries = iter(["/model test-model", "Second.", "/fork", "Third.", "/new", "Fourth.", None])
    screens, grants = [], []
    initialize = run.Driver.__init__

    def record(worker, *args, **kwargs):
        grants.append(kwargs["allow_account_change"])
        initialize(worker, *args, **kwargs)

    class Screen(terminal.Terminal):
        def __enter__(self):
            if screens:
                assert not screens[-1].thread.is_alive() and screens[-1].application.request.done.is_set()
            screens.append(self)
            return super().__enter__()

        def _receive(self):
            entry = next(entries)
            if entry is None:
                self.messages.put(None)
            else:
                keys.send_text(entry + "\r")
                wait_until(lambda: not self.messages.empty(), timeout=3, what=entry)
            return super()._receive()

    monkeypatch.setattr(run.Driver, "__init__", record)
    monkeypatch.setattr(terminal, "Terminal", Screen)
    with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
        assert run.main(["--tui", "--resume", directory.name, "--allow-account-change"]) == 0
    assert not list(entries) and len(screens) == 3
    assert grants == [True, False, False, False]
    first, second, branch, fresh = server.requests
    assert second["model"] == "test-model" and first["prompt_cache_key"] == second["prompt_cache_key"]
    assert "Beta." in json.dumps(branch["input"]) and "Third." in json.dumps(branch["input"])
    assert "Gamma." not in json.dumps(fresh["input"]) and "Fourth." in json.dumps(fresh["input"])


def test_lost_driver_receipt_does_not_replay_a_completed_turn(launch, monkeypatch):
    server, _ = launch
    server.script = [[fakes.say("Completed.")]]
    request = run.mlldlive.LiveMlld.request
    lost = []

    def disconnect(self, method, **params):
        if method == "host:result" and params.get("value") == {"kind": "end", "code": 0}:
            lost.append(params["callId"])
            return Mock(wait=Mock(return_value={"error": {"code": "CALL_NOT_FOUND"}}))
        return request(self, method, **params)

    monkeypatch.setattr(run.mlldlive.LiveMlld, "request", disconnect)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Once.\n"))
    with pytest.raises(run.Stop, match="Cannot deliver host:result"):
        run.main(["--chat"])
    assert len(lost) == len(server.requests) == 1
