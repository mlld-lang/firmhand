"""Private native question bindings against a single real live server, without a provider."""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock

import pytest

from firmhand.host.exchange import Exchange, Interface
from firmhand.host.questions import QuestionRoute, Questions
from firmhand.runtime.mlldlive import LiveMlld


PARENT = '''
const @choice = match ask "Which color?" [
  "Red" => "red"
  "Blue" => "blue"
]
=> @choice
'''
SYNTHETIC = '''
const .influenced @piece = "name"
exe @name() = match ask `Which ${@piece}?` [
  "Default" => "anonymous"
  * => @mx.answer.text
]
export { @name }
'''


@pytest.fixture
def owner(tmp_path, agent_mlld):
    (tmp_path / "parent.mld").write_text(PARENT)
    (tmp_path / "synthetic.mld").write_text(SYNTHETIC)
    (tmp_path / "plugin.mld").write_text('import { @name } from "./synthetic.mld"\n=> @name()\n')
    argv = [agent_mlld, "serve", "live", "--stdio"]
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"]}
    with closing(LiveMlld(argv, str(tmp_path), env, os.devnull)) as live:
        with closing(Questions(live, "session")) as questions:
            yield questions


def run(route, *, check=lambda *_: None, timeout=6, **kwargs):
    interface = Interface(route.origin + ".mld", "@fixture/storage", {"save": ["packet"]})
    service = Mock(side_effect=AssertionError("unexpected storage request"))
    exchange = Exchange(route.owner.live, interface, service, check, RuntimeError)
    return exchange.execute({}, questions=route, timeout=timeout, **kwargs)


def pending(route, task, after=None):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        for ref in route.owner.pending(route.present_to[0]):
            if ref.origin == route.origin and ref != after:
                return ref
        if task.done():
            pytest.fail(f"request ended before asking: {task.result()}")
        time.sleep(0.01)
    pytest.fail("no question presented")


def output(frame):
    assert "error" not in frame, frame
    return frame["result"]["output"].strip()


def test_reverse_answers_and_private_views(owner, monkeypatch):
    # Only validated answers may reach live; in particular there is no storage or chat acknowledgement.
    sent = []
    request = owner.live.request

    def record(method, **fields):
        if method != "execute":
            sent.append((method, fields))
        return request(method, **fields)

    monkeypatch.setattr(owner.live, "request", record)

    terminal, editor, printer, observer = object(), object(), object(), object()
    parent = QuestionRoute(owner, "parent", (terminal, printer), terminal)
    plugin = QuestionRoute(owner, "plugin", (editor,), editor)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(run, parent)
        color = pending(parent, first)
        second = pool.submit(run, plugin)
        name = pending(plugin, second)
        assert color.session == name.session == "session" and color.instance == name.instance == owner.instance
        assert color.request_id != name.request_id and color.ask_id != name.ask_id
        assert owner.pending(observer) == {}
        assert list(owner.pending(editor)) == [name]
        assert owner.pending(editor)[name]["question"] == [{"text": "Which name?", "agentWritten": True}]

        assert list(owner.pending(terminal)) == [color]
        view = owner.pending(printer)[color]
        assert view == {"question": [{"text": "Which color?", "agentWritten": False}], "menu": "developer",
                        "freeText": False, "options": [{"id": "1", "label": "Red", "agentWritten": False},
                                                       {"id": "2", "label": "Blue", "agentWritten": False}]}
        view["options"][0]["id"] = "3"
        for other in (printer, observer, editor, None):
            assert not owner.answer(other, color, chosen="1")
        for change in ({"session": "other"}, {"instance": "old"}, {"origin": name.origin},
                       {"request_id": name.request_id}, {"ask_id": name.ask_id}):
            assert not owner.answer(terminal, replace(color, **change), chosen="1")
        assert not owner.answer(terminal, color, chosen="3")
        assert not owner.answer(terminal, color, text="Blue")
        assert not owner.answer(editor, name, chosen="1", text="ignored")
        assert not owner.answer(editor, name)
        assert not owner.answer(editor, name, chosen="2")
        assert not first.done() and not second.done()
        assert owner.answer(editor, name, text="Default")
        assert not owner.answer(editor, name, chosen="1")
        assert output(second.result(3)) == "Default"
        assert not first.done()
        assert owner.answer(terminal, color, chosen="2")
        assert output(first.result(3)) == "blue"
        assert not owner.pending(terminal) and not owner.pending(editor)
        assert sent == [
            ("ask:answer", {"requestId": name.request_id, "askId": name.ask_id, "text": "Default"}),
            ("ask:answer", {"requestId": color.request_id, "askId": color.ask_id, "chosen": "2"}),
        ]


def test_blocking_then_unrelated_work_while_pending(owner):
    client = object()
    route = QuestionRoute(owner, "parent", (client,), client)

    def respond(*_):
        for ref in owner.pending(client):
            assert owner.answer(client, ref, chosen="1")

    assert output(run(route, check=respond)) == "red"
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(run, route)
        ref = pending(route, task)
        assert output(owner.live.request("process", script='show "independent"', tape=False).wait(2)) == "independent"
        assert not task.done()
        assert owner.answer(client, ref, chosen="2")
        assert output(task.result(3)) == "blue"


def test_timeout_and_unavailable_responder(owner):
    client = object()
    route = QuestionRoute(owner, "parent", (client,), client, timeout_ms=500)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(run, route)
        ref = pending(route, task)
        assert task.result(3)["error"]["denial"]["code"] == "HOST_ASK_TIMEOUT"
    assert not owner.answer(client, ref, chosen="1")
    assert run(replace(route, responder=None))["error"]["denial"]["code"] == "HOST_ASK_UNAVAILABLE"
    assert not owner.pending(client)


def test_asker_can_catch_timeout_and_ask_again(owner, tmp_path):
    (tmp_path / "parent.mld").write_text('''
exe @color() = match ask "Choose" [ "Red" => "red" ]
const @first = try @color()
if @first.ok => bail "unexpected answer"
=> @color()
''')
    client = object()
    route = QuestionRoute(owner, "parent", (client,), client, timeout_ms=600)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(run, route)
        first = pending(route, task)
        second = pending(route, task, after=first)
        assert first.request_id == second.request_id and first.ask_id != second.ask_id
        assert list(owner.pending(client)) == [second]
        assert not owner.answer(client, first, chosen="1")
        assert owner.answer(client, second, chosen="1")
        assert output(task.result(3)) == "red"


def test_cancel_and_switch_drop_waits_without_replay(owner):
    client = object()
    route = QuestionRoute(owner, "parent", (client,), client)
    plugin = replace(route, origin="plugin")
    stop = threading.Event()

    def check(*_):
        if stop.is_set():
            raise InterruptedError("cancelled by host")

    with ThreadPoolExecutor(2) as pool:
        task = pool.submit(run, route, check=check)
        cancelled = pending(route, task)
        old = pool.submit(run, plugin)
        stale = pending(plugin, old)
        stop.set()
        with pytest.raises(InterruptedError, match="cancelled by host"):
            task.result(3)
        assert not owner.answer(client, cancelled, chosen="1")
        assert list(owner.pending(client)) == [stale]
        owner.close()
        with pytest.raises(TimeoutError, match="cancelled"):
            old.result(3)
        assert not owner.pending(client) and not owner.answer(client, stale, chosen="1")
        with pytest.raises(ValueError, match="Inactive"):
            run(route)
        with closing(Questions(owner.live, owner.session)) as resumed:
            assert not resumed.pending(client)
            assert resumed.instance != stale.instance
            fresh = replace(route, owner=resumed)
            new = pool.submit(run, fresh)
            ref = pending(fresh, new)
            assert not resumed.answer(client, replace(ref, instance=stale.instance), chosen="1")
            assert resumed.answer(client, ref, chosen="2")
            assert output(new.result(3)) == "blue"


@pytest.mark.parametrize("rules", [
    'policy @review = { .net:w { ask: "Check" } }',
    'guard @gate = match [ * => ask "Check" ]\npolicy @review = { .net:w { before: @gate } }',
])
def test_no_policy_review_or_chat_handoff(owner, tmp_path, rules):
    client = object()
    route = QuestionRoute(owner, "parent", (client,), client)
    prompt = Mock(side_effect=AssertionError("unexpected chat input"))
    with pytest.raises(RuntimeError, match="Conflicting"):
        run(route, prompt=prompt)
    prompt.assert_not_called()
    (tmp_path / "parent.mld").write_text(rules + '''
exe .net:w @deliver(message) = [ => @message ]
const @value = @deliver("private")
show @value
''')
    with pytest.raises(ValueError, match="Unexpected native question"):
        run(route)
    assert not owner.pending(client)
