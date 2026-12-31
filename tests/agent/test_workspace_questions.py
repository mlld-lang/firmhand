"""Opt-in questions from real workspace children, not user input or approvals."""
import json
import os
import select
import signal
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

import fakes
from firmhand.host import driver, workspace
from firmhand.host.questions import QuestionRoute, Questions

from . import test_handoff as controls
from . import test_workspace_run as boundary
from .support import history_events
from .test_questions import pending

child = boundary.child
handoff = controls.handoff
host_env = controls.host_env

CHOICE = '''append "start" to "starts"
const @pick = match ask "Which color?" [
  "Red" => "red"
  "Blue" => "blue"
]
append @pick to "colors"
show `choice=${@pick} influenced=${@pick.mx.influenced}`
show @pick.mx.answer
'''
WORDS = '''const @name = match ask "Which name?" [
  "Default" => "anonymous"
  * => @mx.answer.text
]
append @name to "names"
show `name=${@name} influenced=${@name.mx.influenced}`
show @name.mx.answer
'''


def collect(req, route, expect_question=False):
    owner = route.owner

    def receive(event):
        if event["type"] == "host:call":
            pytest.fail("Child reached a parent callback")
        if event["type"] == "guard_ask":
            assert expect_question, "Unexpected workspace question"
            owner.receive(req, event)
            ref, = owner.pending(route.present_to[0])
            assert ref.request_id == req.id and ref.ask_id == event["guard_ask"]["askId"]

    try:
        frame = req.wait(8, receive)
        assert "error" not in frame, frame.get("error")
        return json.loads(frame["result"]["output"])
    finally:
        owner.finish(req)


def test_independent_workspace_questions_in_reverse(child):
    start, _, _ = child
    responder, printer = object(), object()
    with closing(Questions(start.live, "one")) as one, closing(Questions(start.live, "two")) as two:
        first = QuestionRoute(one, "workspace", (responder, printer), responder)
        second = replace(first, owner=two)
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(collect, start(CHOICE, route=first), first, True)
            color = pending(first, a)
            b = pool.submit(collect, start(WORDS, route=second), second, True)
            name = pending(second, b)
            assert color.request_id != name.request_id and color.ask_id != name.ask_id
            assert color.origin == name.origin == "workspace"
            view = one.pending(printer)[color]
            assert view["menu"] == "agent" and not view["freeText"]
            assert view["question"] == [{"text": "Which color?", "agentWritten": True}]
            assert view["options"] == [{"id": "1", "label": "Red", "agentWritten": True},
                                       {"id": "2", "label": "Blue", "agentWritten": True}]
            assert two.pending(responder)[name]["freeText"]
            assert not one.answer(printer, color, chosen="1")
            assert not one.answer(responder, replace(color, ask_id=name.ask_id), chosen="1")
            assert not two.answer(responder, replace(name, request_id=color.request_id), text="wrong")
            assert not Path("colors").exists() and not Path("names").exists()
            assert two.answer(responder, name, text="Default")
            words = b.result(3)
            assert words["ok"] and words["output"].strip() == "name=Default influenced=true", words
            assert not two.answer(responder, name, text="late")
            assert not a.done() and not Path("colors").exists()
            assert one.answer(responder, color, chosen="2")
            choice = a.result(3)
            assert choice["ok"] and choice["output"].strip() == "choice=blue influenced=true", choice
        assert Path("colors").read_text() == "blue\n" and Path("names").read_text() == "Default\n"
        assert Path("starts").read_text() == "start\n"


@pytest.mark.parametrize("stop", ["timeout", "cancel", "close"])
def test_waiting_workspace_question_stops(child, stop):
    start, _, _ = child
    client = object()
    with closing(Questions(start.live, "wait")) as owner, ThreadPoolExecutor(1) as pool:
        route = QuestionRoute(owner, "workspace", (client,), client, timeout_ms=650 if stop == "timeout" else 5000)
        req = start(CHOICE, route=route, timeout=10)
        task = pool.submit(collect, req, route, True)
        ref = pending(route, task)
        if stop == "timeout":
            assert task.result(3)["error"]["code"] == "HOST_ASK_TIMEOUT"
        else:
            if stop == "cancel":
                req.cancel()
            else:
                owner.close()
            with pytest.raises(TimeoutError, match="cancelled"):
                task.result(3)
        assert req.done.is_set() and not owner.pending(client)
        assert not owner.answer(client, ref, chosen="1")
        assert Path("starts").read_text() == "start\n" and not Path("colors").exists()


def test_workspace_question_isolation(child):
    start, _, parent = child
    client = object()
    parent.write_text('secret @reserved = { from: "env:FIRMHAND_NEXT_ACCESS", as: "CHECK" }\n' + parent.read_text())
    with closing(Questions(start.live, "isolation")) as owner:
        route = QuestionRoute(owner, "workspace", (client,), client)
        for missing in (replace(route, responder=None), replace(route, origin="parent")):
            result = collect(start(CHOICE, route=missing, asks="host", forwardQuestions=True), missing)
            assert result["error"]["code"] == "HOST_ASK_UNAVAILABLE", result
        assert not Path("colors").exists()
        for source, reason in (
            ('const .secret @q = "hidden prompt"\nconst @x = match ask @q [ "yes" => 1 ]', "protected question"),
            ('const .secret @q = ["hidden option"]\nconst @x = match ask "Which?" from @q', "protected question"),
            ('guard @gate = match [ * => ask "review" ]\npolicy @p = { .op:output { before: @gate } }\n'
             'output "no" to "reviewed"', "Unhandled guard ask"),
            ('secret @alias = { from: "env:FIRMHAND_NEXT_ACCESS", as: "CHECK" }\n'
             'run cmd { true } using secret:alias', "reserved to the parent"),
        ):
            req = start(source + '\nappend "bad" to "forbidden"', route=route)
            result = collect(req, route)
            assert not result["ok"] and reason in result["error"]["message"], result
            assert not owner.pending(client)
        assert not Path("reviewed").exists() and not Path("forbidden").exists()


def test_workspace_route_refuses_parent_questions_and_inherited_grants(child):
    start, _, parent = child
    client = object()
    with closing(Questions(start.live, "wrong-origin")) as owner:
        route = QuestionRoute(owner, "workspace", (client,), client)
        for params in ({"workspaceRun": {"forwardQuestions": True}}, {"asks": "host"}):
            with pytest.raises(ValueError, match="Conflicting"):
                owner.start(start.live, route, params)
        with pytest.raises(ValueError, match="model workspace"):
            owner.start(start.live, route, {"workspaceRun": {"author": "human"}})
        parent.write_text('const @x = match ask "Which color?" [ "Red" => 1 ]\n' + parent.read_text())
        with pytest.raises(ValueError, match="Unexpected workspace question"):
            collect(start(CHOICE, route=route), route, True)
        assert not owner.pending(client) and not Path("starts").exists()


def fray_session(host_env, config, task, route_for, respond, resume=None):
    # Expose only the disposable, no-key launcher's live pipes. Its session lock, project checks,
    # harness dispatch, history writes and acknowledgements are still the standalone owner's.
    launcher = driver.AGENT_DIR / "direct.sh"
    command = ["/bin/sh", launcher, "--config", config, "--task", task]
    if resume:
        command.extend(["--resume", resume])
    argv = [host_env["FIRMHAND_MLLD_BIN"], "serve", "live", "--stdio"]
    proc = subprocess.Popen(command, env=host_env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True, start_new_session=True)

    def read():
        assert select.select([proc.stdout], [], [], 15)[0], "Standalone owner timed out"
        return json.loads(proc.stdout.readline())

    try:
        request = read()
        assert request["method"] == "execute" and request["id"] == 1
        params = request["params"]
        with closing(driver.mlldlive.LiveMlld(argv, str(Path.cwd()), host_env, os.devnull)) as live:
            route = route_for(live, params["workspaceRun"])
            with closing(route.owner) as owner:
                req = owner.start(live, route, params)
                assert req.id == request["id"]

                def receive(event):
                    if event["type"] == "guard_ask":
                        owner.receive(req, event)
                        respond(owner)
                    elif event["type"] == "host:call":
                        print(json.dumps({"event": event}), file=proc.stdin, flush=True)
                        reply = read()
                        assert reply["method"] == "host:result"
                        assert "error" not in live.request("host:result", **reply["params"]).wait(5)

                try:
                    frame = req.wait(40, receive)
                finally:
                    owner.finish(req)
                assert "error" not in frame, frame.get("error")
                output, _ = proc.communicate(json.dumps(frame) + "\n", timeout=10)
                assert proc.returncode == 0 and json.loads(output)["status"] == "done"
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=5)
        proc.stdin.close()
        proc.stdout.close()


@pytest.fixture(params=["terminal", "fray"])
def governed_questions(request, handoff, host_env, monkeypatch):
    server, sessions = handoff
    terminal = request.param == "terminal"
    Path("mlld-config.json").write_text('{"policy":{"import":["./rules.mld"]}}')
    Path("rules.mld").write_text('''policy @rules = { * { fs: { protect: ["@root/blocked"] } } }
export { @rules }
''')
    if terminal:
        monkeypatch.setattr(workspace, "Project", workspace.GovernedProject)
    else:
        controls.bind_fray_project(Path.cwd())
        host_env["MLLD_BOX"] = "off"
        launcher = driver.AGENT_DIR / "direct.sh"
        code = launcher.read_text()
        bridge = '[ "$credential" = none ] || exit 1\nexec 4>&1 5<&0\n'
        code = code[:code.index("# Keep the credentialed process")] + bridge + code[code.index('wire "$request" >&4'):]
        launcher.write_text(code.replace('wait "$pid"', ':'))

    client = object()
    printer = object()

    def run(sources, answers, *, origin="workspace", headless=False, resume=None):
        sent = []
        calls = [fakes.call("mlld", i, source=source, timeout_s=10) for i, source in enumerate(sources, 1)]
        if calls:
            server.script.append(calls)
        server.script.append([fakes.say("Done.")])

        def route_for(live, binding):
            owner = Questions(live, binding["host_session"]["session"])
            return QuestionRoute(owner, origin, (client, printer), None if headless else client, timeout_ms=3000)

        def respond(owner):
            for ref, view in owner.pending(client).items():
                assert ref.origin == "workspace" and view["menu"] == "agent"
                assert len(sent) < len(answers), "Unexpected presentation"
                prompt, answer = answers[len(sent)]
                assert view["question"] == [{"text": prompt, "agentWritten": True}]
                assert not owner.answer(printer, ref, **answer)
                assert owner.answer(client, ref, **answer)
                sent.append(ref)

        if terminal:
            class BoundExchange(driver.Exchange):
                def execute(self, payload, **kwargs):
                    route = route_for(self.live, kwargs["workspace"]["workspaceRun"])
                    check = self.check

                    def poll(done, deadline):
                        check(done, deadline)
                        respond(route.owner)

                    self.check = poll
                    with closing(route.owner):
                        return super().execute(payload, questions=route, **kwargs)

            monkeypatch.setattr(workspace, "Exchange", BoundExchange)
            args = ["-p", "Run the fixture."] + (["--resume", resume] if resume else [])
            assert driver.main(args) == 0
        else:
            fray_session(host_env, sessions.parent / "config.json", "Run the fixture.", route_for, respond, resume)
        session, = sessions.iterdir()
        assert len(sent) == len(answers)
        assert all(ref.session == fakes.meta(session)["mlld_session"] for ref in sent)
        return session

    server.script = []
    return run


def test_governed_workspace_questions_and_resume(governed_questions, handoff):
    server, _ = handoff
    answers = [("Which color?", {"chosen": "2"}), ("Which name?", {"text": "Ada"})]
    session = governed_questions([CHOICE, WORDS], answers)
    assert controls.attempt_trace(session, history_events(session)) == (2, 2)
    assert Path("colors").read_text() == "blue\n" and Path("names").read_text() == "Ada\n"
    assert governed_questions([], [], resume=session.name) == session
    assert len(server.requests) == 3
    assert controls.attempt_trace(session, history_events(session)) == (2, 2)
    assert Path("starts").read_text() == "start\n"
    assert Path("colors").read_text() == "blue\n" and Path("names").read_text() == "Ada\n"


@pytest.mark.parametrize("missing", ["forward", "responder"])
def test_governed_question_requires_both_grants(governed_questions, handoff, missing):
    server, _ = handoff
    options = {"origin": "parent"} if missing == "forward" else {"headless": True}
    session = governed_questions([CHOICE], [], **options)
    assert controls.attempt_trace(session, history_events(session)) == (1, 1)
    assert len(server.requests) == 2
    assert Path("starts").read_text() == "start\n" and not Path("colors").exists()


def test_governed_question_does_not_authorize_writes(governed_questions, handoff):
    server, _ = handoff
    source = '''const @answer = match ask "Write?" [ "Approve" => "yes" ]
append @answer to "blocked"
append "bad" to "after"'''
    session = governed_questions([source], [("Write?", {"chosen": "1"})])
    assert not Path("blocked").exists() and not Path("after").exists()
    assert controls.attempt_trace(session, history_events(session)) == (1, 1)
    result, = [row for row in server.requests[-1]["input"] if row.get("type") == "function_call_output"]
    assert result["output"] == "[withheld: secret]"
