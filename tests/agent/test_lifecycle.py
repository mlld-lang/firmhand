import json
import os
import signal
import sys
import threading

import pytest

import fakes

from repl_driver import wait_until
from firmhand.host import driver as run
from .support import navigation_terminal


def test_startup_and_resume_gates(provider_call):
    for first in (False, True):
        for resuming in (False, True):
            plan = provider_call("lifecycle", module="./app/lifecycle.mld", resuming=resuming, first=first)
            states = plan["states"]
            state = states[plan["initial"]]
            if resuming:
                assert state["loading"] and list(state["on"]) == ["reveal"]
                state = states[state["on"]["reveal"]]
            assert bool(state.get("waiting")) is not first
            assert ("switch" in state["on"]) is not first
            assert states[state["on"]["send"]]["busy"]
            assert not states[plan["shutdown"]]["on"]


def test_lifecycle_failure_stops_before_editor_or_provider(launch):
    server, _ = launch
    (run.AGENT_DIR / "app/lifecycle.mld").write_text('bail "unavailable"')
    with pytest.raises(run.HistoryError, match="lifecycle"), navigation_terminal():
        pytest.fail("editor started without lifecycle rules")
    assert not server.requests


def start(keys, screen):
    assert screen.waiting and not screen.busy
    keys.send_text("Start.\r")
    wait_until(lambda: screen.queued, timeout=3)
    assert not screen.waiting and not screen.busy
    assert screen.prompt() == run.Message("Start.")
    assert screen.busy and not screen.stopping


def test_interrupt_only_once_and_restore_before_next_turn(launch, monkeypatch):
    server, _ = launch
    signals = []
    with navigation_terminal() as (keys, screen):
        with monkeypatch.context() as patch:
            patch.setattr(os, "kill", lambda pid, sig: signals.append((pid, sig)))
            screen.interrupt()
            assert not signals
            start(keys, screen)
            keys.send_text("Discard.\r\x03")
            wait_until(lambda: signals, timeout=3)
            screen.interrupt()
            assert screen.busy and screen.stopping and not screen.steering()
            assert signals == [(os.getpid(), signal.SIGINT)]
        screen.interrupted()
        assert not screen.busy and not screen.stopping and screen.messages.empty()
        wait_until(lambda: screen.editor.buffer.text == "Discard.")
        keys.send_text("\x03Fresh.\r")
        wait_until(lambda: screen.queued, timeout=3)
        assert screen.prompt() == run.Message("Fresh.")
    assert not screen.busy and not screen.waiting
    assert not server.requests


def test_failed_turn_during_submission_preserves_draft(launch, monkeypatch):
    server, _ = launch
    with navigation_terminal() as (keys, screen):
        start(keys, screen)
        planned, release, refused = threading.Event(), threading.Event(), threading.Event()
        original = screen._plan

        def delayed(*args, **kwargs):
            plan = original(*args, **kwargs)
            planned.set()
            assert release.wait(5)
            return plan

        monkeypatch.setattr(screen, "_plan", delayed)
        monkeypatch.setattr(screen.editor, "flash", lambda *args: refused.set())
        body = "long paste " * 200
        draft = screen.on_paste(body).rstrip()
        keys.send_text(draft + "\r")
        try:
            assert planned.wait(3)
            screen.failed("Request failed.")
        finally:
            release.set()
        assert refused.wait(3)
        assert screen.messages.empty() and not screen.busy
        assert screen.editor.buffer.text == draft and screen.pastes == {1: body}
        assert screen.editor.buffer.history.get_strings() == ["Start."]
        keys.send_text("\r")
        wait_until(lambda: screen.queued, timeout=3)
        assert screen.prompt() == run.Message(body)
    assert not server.requests


def test_shell_completion_after_failure_stays_local(launch, monkeypatch):
    from firmhand import inputs

    server, _ = launch
    running, finish = threading.Event(), threading.Event()

    def shell(*args, **kwargs):
        running.set()
        assert finish.wait(5)
        return 0, "late output"

    monkeypatch.setattr(inputs, "run_shell", shell)
    with navigation_terminal() as (keys, screen):
        start(keys, screen)
        keys.send_text("!printf late\r")
        try:
            assert running.wait(3)
            screen.failed("Request failed.")
        finally:
            finish.set()
        wait_until(lambda: screen.shell is None, timeout=3)
        assert screen.messages.empty()
        assert any("output not shared" in screen.log.plain(i) for i in range(len(screen.log.lines)))
        keys.send_text("Next.\r")
        wait_until(lambda: screen.queued, timeout=3)
        assert screen.prompt() == run.Message("Next.")
    assert not server.requests


def test_cancel_dialog_then_switch_without_carrying_shell_output(launch, monkeypatch):
    from firmhand.host import accounts

    server, _ = launch
    with navigation_terminal() as (keys, screen):
        dialogs = []

        def cancel(dialog, action):
            dialogs.append((action, screen.loading, screen.waiting))
            return False

        monkeypatch.setattr(accounts.Dialog, "manage", cancel)
        keys.send_text("/accounts\r")
        wait_until(lambda: dialogs and screen.waiting and screen.app.is_running, timeout=3)
        assert dialogs == [("/accounts", True, False)]
        keys.send_text("!printf previous\r")
        wait_until(lambda: not screen.shell and not screen.messages.empty(), timeout=3)
        receive = screen.messages.receive

        def switch_after_hold(stopped):
            kind, entry = receive(stopped)
            if kind == "shared":
                keys.send_text("/new\r")
                wait_until(lambda: screen.switch, timeout=3)
            return kind, entry

        monkeypatch.setattr(screen.messages, "receive", switch_after_hold)
        assert screen.prompt() is None and screen.switch == ("new", None)
        assert not screen.waiting and not screen.busy
    with navigation_terminal() as (keys, screen):
        assert not screen.editor.buffer.history.get_strings()
        start(keys, screen)
    assert not server.requests


@pytest.mark.parametrize("interrupt", [False, True])
def test_recovery_requires_fresh_input_after_first_request(launch, tmp_path, monkeypatch, interrupt):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from firmhand.host import terminal

    server, _ = launch
    server.script = [[], [fakes.say("Recovered.")]]
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    send = fakes.send_sse
    screens = []
    recovered = threading.Event()

    class Screen(terminal.Terminal):
        def prompt(self, answer=None):
            if not screens:
                screens.append(self)
            elif answer:
                self.messages.put(None)
            else:
                assert not self.busy and self.messages.empty() and len(server.requests) == 1
                recovered.set()
                wait_until(lambda: self.editor.buffer.text == "Discard this.")
                keys.send_text("\x03Fresh input.\r")
            return super().prompt(answer)

    def reject(handler, events):
        if len(server.requests) == 1:
            keys.send_text("Discard this.\r")
            wait_until(lambda: screens[0].queued, timeout=3)
            if interrupt:
                keys.send_text("\x03")
                recovered.wait(5)
                return
            return fakes.send_json(handler, 403, {})
        return send(handler, events)

    monkeypatch.setattr(terminal, "Terminal", Screen)
    monkeypatch.setattr(fakes, "send_sse", reject)
    with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
        assert run.main(["--tui", "Failed prompt."]) == 0
    failed, fresh = server.requests
    assert failed["prompt_cache_key"] == fresh["prompt_cache_key"]
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    for items in (fresh["input"], fakes.transcript(directory)):
        text = json.dumps(items)
        assert "Fresh input." in text and "Failed prompt." not in text and "Discard this." not in text
