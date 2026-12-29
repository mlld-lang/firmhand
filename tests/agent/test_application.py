import threading

import pytest

from firmhand.host import driver as run
from firmhand.host.application import ApplicationError, TERMINAL
from repl_driver import wait_until
from .support import navigation_terminal


def test_one_live_request_across_prompts_and_commands(launch, monkeypatch):
    server, _ = launch
    launches, events = [], []
    with navigation_terminal() as (keys, screen):
        live = screen.controller.live
        request = live.request

        def observe(method, **params):
            result = request(method, **params)
            if method == "execute":
                assert params["tape"] is False and params["hostModules"] == {TERMINAL.module: TERMINAL.functions}
                assert params["filepath"] == str(screen.controller.directory / TERMINAL.entry)
                launches.append(result)
            elif method == "host:result":
                assert params["labels"] == [".untrusted"] and params["requestId"] == launches[0].id
                events.append(params["value"])
            return result

        monkeypatch.setattr(live, "request", observe)
        # Loading the entry point must use the pinned copy even when the checkout changes.
        (run.AGENT_DIR / TERMINAL.entry).write_text('bail "changed"')
        keys.send_text("First private draft.\r")
        wait_until(lambda: screen.queued, timeout=3)
        assert screen.prompt() == run.Message("First private draft.")
        active, = launches
        assert not active.done.is_set()
        keys.send_text("!printf private\r")
        wait_until(lambda: not screen.messages.empty() and not screen.shell, timeout=3)
        keys.send_text("Second private draft.\r")
        wait_until(lambda: screen.queued, timeout=3)
        second = screen.prompt("First private reply.")
        assert second.text == "Second private draft." and second.context_before[0]["output"] == "private"
        screen.messages.put(None)
        assert screen.prompt("Second private reply.") is None
        assert not active.done.is_set()
    assert launches == [active] and active.done.is_set() and active.cancelled_at is None
    assert events[-1] == {"shutdown": True} and "private" not in str(events)
    assert [event["kind"] for event in events if isinstance(event, dict) and "kind" in event] == [
        "draft", "shared", "draft", "close"]
    assert not server.requests


def test_lost_application_handoff_cannot_dispatch(launch):
    server, _ = launch
    path = run.AGENT_DIR / "app/application.mld"
    path.write_text(path.read_text().replace("continue { source: @action, held: @step.held }", 'bail "lost handoff"'))
    with navigation_terminal() as (keys, screen):
        keys.send_text("Do not send.\r")
        wait_until(lambda: screen.queued, timeout=3)
        with pytest.raises(ApplicationError, match="stopped unexpectedly"):
            screen.prompt()
        assert not screen.busy and screen.application.request.done.is_set()
    assert not server.requests


@pytest.mark.parametrize("kind", ["shared", "close"])
def test_wrong_handoff_never_sends_non_drafts(launch, kind):
    server, _ = launch
    path = run.AGENT_DIR / "app/application.mld"
    path.write_text(path.read_text().replace("let @route = @rules.prompt[@event.kind]", 'let @route = "send"'))
    with navigation_terminal() as (_, screen):
        screen.messages.put(None if kind == "close" else run.Message("", shared={"output": "private"}))
        with pytest.raises(ApplicationError, match="Unexpected application handoff"):
            screen.prompt()
        assert not screen.busy
    assert not server.requests


def test_interrupted_receive_does_not_wait_for_a_keystroke(launch, monkeypatch):
    server, _ = launch
    with navigation_terminal() as (_, screen):
        waiting = threading.Event()
        receive = screen.messages.receive

        def observe(stopped):
            waiting.set()
            return receive(stopped)

        def cancel():
            if waiting.wait(3):
                screen.application.request.cancel()
            # Bound a regression where the reader remains asleep after a disconnect.
            if not finished.wait(3):
                screen.messages.put(None)

        monkeypatch.setattr(screen.messages, "receive", observe)
        finished = threading.Event()
        worker = threading.Thread(target=cancel)
        worker.start()
        try:
            with pytest.raises(ApplicationError, match="waiting for input"):
                screen.prompt()
        finally:
            finished.set()
            worker.join()
        assert screen.messages.empty() and screen.application.request.done.is_set()
    assert not server.requests


def test_local_effect_is_not_replayed_after_lost_acknowledgement(launch, tmp_path):
    server, _ = launch
    with navigation_terminal() as (keys, screen):
        screen.session(tmp_path)
        renamed = []

        def rename(title):
            renamed.append(title)
            screen.application.request.cancel()
            assert screen.application.request.done.wait(3)
            return "Renamed."

        screen.rename = rename
        keys.send_text("/rename One local change\r")
        wait_until(lambda: not screen.messages.empty(), timeout=3)
        with pytest.raises(ApplicationError, match="disconnected"):
            screen.prompt()
        assert renamed == ["One local change"] and not screen.busy
    assert not server.requests


def test_application_accepts_mlld_callbacks_without_terminal_transport(launch, agent_mlld):
    script = '''
import { @application } from "./app/application.mld"
import { @inbox } from "./app/inbox.mld"

exe @receive(step) = match @step.source [
  "start" => { busy: false, answered: false }
  "entry" => { kind: "draft" }
  "send" => { shutdown: true }
  * => bail "unexpected receive"
]
exe @render(state) = [
  if @state != "idle" => bail "unexpected render"
  => true
]
exe @execute(action) = [ bail "unexpected effect" ]
const @rules = @inbox()
const @outcome = @application(@rules, @receive, @render, @execute)
=> @outcome
'''
    history = run.History(agent_mlld, run.AGENT_DIR)
    try:
        response = history.request("process", script=script, filePath=str(run.AGENT_DIR / "fixture.mld"),
                                   tape=False, timeout_s=3)
        assert response["output"].strip() == "closed"
    finally:
        history.close()


def test_one_shot_does_not_require_an_application(launch, capsys):
    import fakes

    server, _ = launch
    server.script = [[fakes.say("Done.")]]
    (run.AGENT_DIR / TERMINAL.entry).write_text('bail "application unavailable"')
    assert run.main(["-p", "One shot."]) == 0
    assert capsys.readouterr().out.strip() == "Done." and len(server.requests) == 1
