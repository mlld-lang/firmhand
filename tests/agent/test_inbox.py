import sys

import pytest

import fakes
from repl_driver import wait_until
from firmhand.host import driver as run
from .support import navigation_terminal


def test_shared_output_waits_for_a_draft_and_stays_in_order(launch, monkeypatch):
    server, _ = launch
    with navigation_terminal() as (keys, screen):
        calls = []
        request = screen.controller.request

        def observe(method, **kwargs):
            assert kwargs["noEffects"]
            calls.append((kwargs["function"], kwargs["args"]))
            return request(method, **kwargs)

        monkeypatch.setattr(screen.controller, "request", observe)
        keys.send_text("!printf private-one\r")
        wait_until(lambda: screen.messages.qsize() == 1 and not screen.shell)
        keys.send_text("!printf private-two\r")
        wait_until(lambda: screen.messages.qsize() == 2 and not screen.shell)
        keys.send_text("private-draft\r")
        wait_until(lambda: screen.queued)
        message = screen.prompt()
        assert message.text == "private-draft"
        assert [result["output"] for result in message.context_before] == ["private-one", "private-two"]
        assert not screen.steering()
        keys.send_text("!printf private-late\r")
        wait_until(lambda: not screen.messages.empty() and not screen.shell)
        # The turn ended without another tool boundary. Output alone cannot start a new turn.
        screen.messages.put(None)
        assert screen.prompt("Done.") is None
        assert calls.count(("inbox", {})) == 1 and "private" not in str(calls)
    assert not server.requests


def test_take_back_only_at_tail_and_discard_on_interrupt(launch):
    server, _ = launch
    with navigation_terminal() as (keys, screen):
        keys.send_text("Start\r")
        wait_until(lambda: screen.queued)
        assert screen.prompt() == run.Message("Start")
        keys.send_text("first\r!printf result\r")
        wait_until(lambda: screen.messages.qsize() == 2 and not screen.shell)
        assert screen.take_back() is None and screen.queued == ["first"]
        body = "pasted " * 300
        token = screen.on_paste(body)
        keys.send_text(token + "\r")
        wait_until(lambda: len(screen.queued) == 2)
        keys.send_text("\x1b[A")
        wait_until(lambda: screen.editor.buffer.text == token.rstrip() and len(screen.queued) == 1, timeout=3)
        assert screen.pastes == {1: body}
        assert screen.queued == ["first"]
        screen.interrupted()
        assert screen.messages.empty()
        assert any("Pending messages discarded" in screen.log.plain(i) for i in range(len(screen.log.lines)))
        keys.send_text("\r")
        wait_until(lambda: screen.queued)
        assert screen.prompt() == run.Message(body)
    assert not server.requests


def test_missing_inbox_rules_cannot_consume_a_draft(launch):
    server, _ = launch
    (run.AGENT_DIR / "app/inbox.mld").write_text('bail "unavailable"')
    with navigation_terminal() as (keys, screen):
        keys.send_text("Do not send.\r")
        wait_until(lambda: screen.queued)
        with pytest.raises(run.HistoryError, match="inbox rules"):
            screen.prompt()
        assert screen.queued == ["Do not send."]
    assert not server.requests


def test_steering_follows_completed_and_skipped_tools(launch, monkeypatch):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from firmhand.host import terminal

    server, _ = launch
    server.script = [[fakes.call("mlld", i, source=f"show {i}") for i in (1, 2)], [fakes.say("Done.")]]
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)

    class Screen(terminal.Terminal):
        def prompt(self, answer=None):
            if self.busy:
                self.messages.put(None)
            return super().prompt(answer)

    def tool(self, args, number):
        assert number == 1
        screen = self.steering.__self__
        keys.send_text("/new\rBefore.\r!printf shared\r")
        wait_until(lambda: screen.messages.qsize() == 2 and not screen.shell)
        keys.send_text("After.\r")
        wait_until(lambda: len(screen.queued) == 2)
        assert not screen.switch
        return "First finished."

    monkeypatch.setattr(terminal, "Terminal", Screen)
    monkeypatch.setattr(run.Driver, "tool_mlld", tool)
    with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
        assert run.main(["--tui", "Start."]) == 0
    assert len(server.requests) == 2
    context = server.requests[1]["input"]
    first, second, *steering = [item for item in context if item.get("role") != "developer"][-5:]
    assert first["output"] == "First finished." and "Not started" in second["output"]
    before, shared, after = [item["content"][0]["text"] for item in steering]
    assert before == "Before." and shared.endswith("$ printf shared\nshared\n[exit 0]") and after == "After."
