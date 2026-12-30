"""Side questions run beside a terminal session, never inside the main provider conversation."""
import asyncio
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import fakes
from firmhand.host import driver, terminal
from firmhand.host.transfer import auxiliary_tag
from repl_driver import wait_until


def test_busy_and_idle_side_requests(launch, monkeypatch):
    server, _ = launch
    server.script = [[fakes.call("mlld", 1, source="show 42")], [fakes.say("Busy answer")],
                     [fakes.say("Main answer")], [fakes.say("Idle answer")], [fakes.say("Final answer")]]
    notes = []
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)

    class Screen(terminal.Terminal):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.renderer.notice = lambda text, *a: notes.append(text)

        def prompt(self, answer=None):
            if answer == "Main answer":
                keys.send_text("/btw Idle question\r")
                wait_until(lambda: "Idle answer" in notes, timeout=10)
                keys.send_text("Continue.\r")
            elif answer:
                self.messages.put(None)
            return super().prompt(answer)

    def tool(self, args, number):
        keys.send_text("/btw Busy question\r")
        wait_until(lambda: "Busy answer" in notes, timeout=10)
        return "42"

    monkeypatch.setattr(terminal, "Terminal", Screen)
    monkeypatch.setattr(driver.Driver, "tool_mlld", tool)
    with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
        assert driver.main(["--tui", "Start."]) == 0
    first, busy, second, idle, last = server.requests
    assert first["tools"] and second["tools"] and last["tools"]
    for request, question in ((busy, "Busy question"), (idle, "Idle question")):
        assert not request["tools"] and request["model"] == first["model"]
        assert "previous_response_id" not in request
        assert request["input"][-1]["content"][0]["text"] == question
        assert "Start." in str(request) and "encrypted_content" not in str(request["input"])
    assert "Main answer" in str(idle)
    assert "Busy" not in str(second) and "Idle" not in str(last)
    assert [n.split(" · ")[1] for n in notes if n.startswith("Side usage")] == ["1001 in", "1003 in"]
    session = next((Path.home() / ".firmhand/sessions").iterdir())
    transcript = (session / "transcript.json").read_text()
    assert "Busy" not in transcript and "Idle" not in transcript
    assert fakes.meta(session)["model_calls"] == 3


def test_side_snapshot_retains_only_bounded_dialogue(agent_mlld):
    with closing(driver.History(agent_mlld, driver.AGENT_DIR)) as history:
        user = dict(type="message", role="user", content=[
            dict(type="input_text", text="<context>\nprivate\n</context>\n\naccepted"),
            dict(type="input_image", image_url="private"),
        ])
        items = [fakes.say("old")] * 9 + [user, fakes.say("cut" + "x" * 1500),
                                         dict(type="reasoning", summary="private"),
                                         dict(type="function_call_output", output="private"),
                                         dict(type="message", role="developer", content=user["content"])]
        messages = history.pure("side.mld", "privateInput", text=dict(question="ask", items=items))
    assert [item["content"][0]["text"] for item in messages] == ["old"] * 6 + ["accepted", "x" * 1500, "ask"]
    assert "private" not in str(messages) and all("id" not in item for item in messages)


def test_side_refuses_account_change_and_never_dispatches_tools(launch, monkeypatch):
    server, store = launch
    release = threading.Event()

    def stalled(body):
        release.wait(10)
        return [fakes.say("cancelled answer")]

    server.script = [[fakes.call("mlld", 1, source="main")], [fakes.call("mlld", 2, source="unwanted")], stalled,
                     [fakes.say("Main answer")]]
    notes = []
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)

    class Screen(terminal.Terminal):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.renderer.notice = lambda text, *a: notes.append(text)

        def prompt(self, answer=None):
            if answer:
                assert answer == "Main answer"
                self.messages.put(None)
            return super().prompt(answer)

    def failures():
        return sum(n.startswith("Side question failed") for n in notes)

    def tool(self, args, number):
        assert args["source"] == "main"
        store.load.return_value["active"] = "different"
        keys.send_text("/btw wrong account\r")
        wait_until(lambda: failures() == 1, timeout=10)
        assert len(server.requests) == 1
        store.load.return_value["active"] = "original"
        keys.send_text("/btw no tools\r")
        wait_until(lambda: failures() == 2, timeout=10)
        keys.send_text("/btw stop this\r")
        wait_until(lambda: len(server.requests) == 3, timeout=10)
        keys.send_text("/btw cancel\r")
        wait_until(lambda: "Side question cancelled." in notes, timeout=10)
        release.set()
        return "ok"

    monkeypatch.setattr(terminal, "Terminal", Screen)
    monkeypatch.setattr(driver.Driver, "tool_mlld", tool)
    with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
        assert driver.main(["--tui", "Start."]) == 0
    first, side, cancelled, last = server.requests
    assert "stop this" in str(cancelled) and "stop this" not in str(last)
    assert "cancelled answer" not in notes
    assert first["tools"] and not side["tools"] and "no tools" in str(side)
    assert "no tools" not in str(last) and "unwanted" not in str(last)


@pytest.mark.parametrize("change", ["cancel", "switch"])
def test_side_discards_late_answer(launch, monkeypatch, change):
    server, _ = launch
    server.script = [[fakes.say("too late")]]
    notes = []
    original = driver.auxiliary

    async def exercise():
        with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
            screen = terminal.Terminal(lambda: [])
            screen.session(Path("before"))
            screen.renderer.notice = lambda text, *a: notes.append(text)
            stop = screen.side_stop = threading.Event()
            config = driver.agent.DEFAULT_CONFIG.copy()
            link = driver.Connection(driver.auth.Store(), config)
            link.pin()
            request = config, ("before", auxiliary_tag(link, "before"))

            def late(*args, **kwargs):
                kwargs["root"] = driver.AGENT_DIR
                answer = original(*args, **kwargs)
                assert answer == "too late"
                if change == "cancel":
                    screen.side_question("cancel")
                else:
                    screen.session(Path("after"))
                return answer

            monkeypatch.setattr(driver, "auxiliary", late)
            await screen._answer_side(request, dict(question="ask", items=[]), stop)
            assert screen.side_stop is None
            screen.controller.close()

    asyncio.run(exercise())
    assert len(server.requests) == 1
    assert notes == (["Side question cancelled."] if change == "cancel" else [])
