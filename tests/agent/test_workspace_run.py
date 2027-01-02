"""Exercise the private child boundary, not a project override for direct.sh."""
import contextlib
import json
import os
import time
from pathlib import Path

import pytest

from firmhand.host import driver, workspace
from firmhand.host.questions import QuestionRoute, Questions
from firmhand.runtime.mlldlive import LiveMlld


# Stop at the raw child result. The project preflight and projection into provider data are separate boundaries.
PARENT = '''import { @script } from "./workspace-run.mld"
import { @save } from @firmhand/session
const @call = @input.sdk
'''
NATIVE = '''tools @scripts = { mlld: { call: @script, description: "Run an mlld script" } }
llm @consumer(prompt, config) = [
  let @harness = @mx.llm.harness
  let @args = { source: @call.source, timeout_s: @call.timeout, description: "fixture" }
  let @reply = @harness.dispatch("mlld", @args, { toolUseId: "test-call" })
  if !@reply.ok [ bail "Child was not admitted" ]
  => @reply.value
]
const @answer = @consumer("fixture", { tools: [@scripts] })
=> @answer
'''
HOSTED = '''=> @script(@call.source, @call.timeout, "fixture")
'''


@pytest.fixture(params=("terminal", "native"))
def child(request, launch, tmp_path, agent_mlld, monkeypatch):
    root = Path.cwd()
    work = root / "nested"
    work.mkdir()
    monkeypatch.chdir(work)
    (root / "mlld-config.json").write_text('{"policy":{"import":["./rules.mld"]}}')
    (root / "rules.mld").write_text('policy @rules = { * { fs: { protect: ["@root/nested/blocked"] } } }')
    storage = tmp_path / "private" / "one"
    storage.mkdir(parents=True)
    sibling = storage.with_name("two")
    sibling.mkdir()
    (sibling / "data").write_text("other session")
    parent = driver.AGENT_DIR / "private-test.mld"
    native = request.param == "native"
    parent.write_text(PARENT + (NATIVE if native else HOSTED))
    with contextlib.closing(driver.History(agent_mlld, tmp_path)) as planner:
        if native:
            options = planner.pure("workspace-run.mld", "workspaceOptions", workspace=str(root),
                                   invocation=str(work), storage=str(storage))
        else:
            options = workspace.child_options(planner, work, storage=storage)
    binding = options["workspaceRun"]
    assert options["commandCwd"] == "invocation" and binding["author"] == "model"
    assert binding["workspace"] == str(root) and binding["invocationDirectory"] == str(work)
    # Use a fresh test-only tape to witness the runtime author, without a preflight or conversation.
    binding["host_session"] = dict(name="firmhand", host="firmhand", session="witness")
    env = dict(HOME=str(tmp_path), PATH=os.environ["PATH"], TMPDIR=os.environ.get("TMPDIR", "/tmp"))
    # Only fixed pwd/sleep commands and the in-memory counter need a process in a nested runner.
    if "fixed_process" in request.fixturenames:
        env["MLLD_BOX"] = "off"
    argv = [agent_mlld, "serve", "live", "--stdio"]
    with contextlib.closing(LiveMlld(argv, str(driver.AGENT_DIR if native else work), env, os.devnull)) as live:
        def start(source, timeout=5, *, route=None, observe=False, **fields):
            params = dict(filepath=str(parent), payload=dict(source=source, timeout=timeout, **fields),
                          hostModules={"@firmhand/session": {"save": ["packet"]}}, tape=False, **options)
            if observe:
                params["workspaceRun"] = dict(binding, observer={"version": 1})
            if route is not None:
                key = dict(binding["host_session"], session=route.owner.session)
                params["workspaceRun"] = dict(binding, host_session=key)
                return route.owner.start(live, route, params)
            return live.request("execute", **params)

        start.live = live

        yield start, storage, parent


def result(req):
    def reject_callback(event):
        if event["type"] == "host:call":
            pytest.fail("Child used parent callback")

    frame = req.wait(10, event=reject_callback)
    assert "error" not in frame, frame.get("error")
    return json.loads(frame["result"]["output"])


@pytest.fixture
def fixed_process():
    """Opt in only for fixed fixtures. Never disable the box for provider or storage isolation."""


def test_nested_workspace(child, fixed_process):
    start, storage, _ = child
    work = Path.cwd()
    root = work.parent
    (work / "input").write_text("nested")
    (root / "input").write_text("wrong")
    req = start('append "once" to "started"\nshow @root\nshow <input>\nrun cmd { pwd }',
                workspace=str(storage), invocationDirectory=str(root), author="user")
    run = result(req)
    assert run["ok"], run.get("error")
    assert [s for s in run["output"].splitlines() if s] == [str(root), "nested", str(work)]
    assert Path("started").read_text() == "once\n" and not (root / "started").exists()
    tape, = (root / ".llm/tapes/firmhand").glob("*.tape.jsonl")
    assert json.loads(tape.read_text().splitlines()[0])["payload"]["host"]["author"] == "model"
    denied = result(start('append "bad" to "blocked"'))
    assert denied["error"]["code"] == "POLICY_DENIED" and not Path("blocked").exists()


def test_owner_rejects_overlapping_storage(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "mlld-config.json").write_text("{}")
    nested = project / "nested"
    nested.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(nested, target_is_directory=True)
    for invalid in (project, tmp_path, nested, alias, project / "mlld-config.json"):
        with pytest.raises(ValueError, match="separate"):
            workspace.child_options(None, nested, storage=invalid)


def test_private_storage(child):
    start, storage, _ = child
    sibling = storage.with_name("two")
    assert result(start(f'append "mine" to "{storage}/data"'))["ok"]
    assert (storage / "data").read_text() == "mine\n"
    read = result(start(f'show <{storage}/data>'))
    assert read["ok"] and read["output"].strip() == "mine"
    (storage / "link").symlink_to(sibling, target_is_directory=True)
    for path in (sibling, storage / "link"):
        for source in (f'show <{path}/data>', f'append "other" to "{path}/data"'):
            run = result(start(source, storage=str(sibling), policy={"fs": {"write": [str(sibling)]}}))
            assert not run["ok"] and "other session" not in run["output"]
    assert (sibling / "data").read_text() == "other session"


def test_child_inherits_no_parent_authority(child):
    start, _, parent = child
    parent.write_text('''secret @reserved = { from: "env:FIRMHAND_NEXT_ACCESS", as: "CHECK" }
''' + parent.read_text())
    check = result(start('const @marker = @input.sdk.parentOnly ?? "empty"\nshow @marker', parentOnly="private"))
    assert check["ok"] and check["output"].strip() == "empty", check
    reserved = result(start('secret @alias = { from: "env:FIRMHAND_NEXT_ACCESS", as: "CHECK" }\n'
                            'run cmd { true } using secret:alias'))
    assert reserved["error"]["code"] == "POLICY_DENIED" and "reserved to the parent" in reserved["error"]["message"]
    for source in ('import { @save } from @firmhand/session\nshow @save("child")',
                   'import { @process } from @mlld/run\nconst @r = @process(\'show "nested"\')'):
        assert not result(start(source))["ok"]


@pytest.mark.parametrize("stop", ["cancel", "timeout"])
def test_child_stops_after_one_start(child, fixed_process, stop):
    start, _, _ = child
    req = start('append "one" to "starts"\nrun cmd { sleep 2 }\nappend "late" to "effects"',
                timeout=1 if stop == "timeout" else 10)
    starts = Path("starts")
    limit = time.monotonic() + 10
    while not starts.exists() and not req.done.is_set() and time.monotonic() < limit:
        time.sleep(0.01)
    assert starts.exists() and not req.done.is_set()
    ready = time.monotonic()
    if stop == "cancel":
        req.cancel()
        with pytest.raises(TimeoutError, match="cancelled"):
            req.wait(5)
    else:
        assert result(req)["error"]["code"] == "TIMEOUT"
    assert req.done.is_set() and time.monotonic() - ready < 2
    # Keep the parent alive past the original effect deadline to detect a detached child.
    time.sleep(max(0, ready + 2.2 - time.monotonic()))
    assert starts.read_text() == "one\n" and not Path("effects").exists()


def test_child_cannot_reach_live_parent_service(child, fixed_process):
    start, _, parent = child
    parent.write_text('''service @counter [ bump() ] = node {
  let n = 0;
  return { bump: () => ++n };
}
if @counter.bump() != 1 [ bail "Parent service unavailable" ]
''' + parent.read_text())
    source = "show @counter.bump()"
    run = result(start(source))
    assert not run["ok"] and "counter" in run["error"]["message"]
    with contextlib.closing(Questions(start.live, "service")) as owner:
        client = object()
        req = start(source, route=QuestionRoute(owner, "workspace", (client,), client))
        try:
            run = result(req)
            assert not run["ok"] and "counter" in run["error"]["message"]
        finally:
            owner.finish(req)


def test_progress_ordinals_and_viewer_loss():
    received = []
    watch = workspace.ChildProgress(received.append)
    ready = dict(type="ready", invocation="owner", version=1)
    entry = dict(ordinal=0, redacted=False, content="line\n")
    watch(ready)
    watch(dict(type="entry", invocation="neighbor", entry=dict(entry, content="other")))
    watch(dict(type="entry", invocation="owner", entry=entry))
    assert received == ["line\n"]
    watch(dict(type="closing", invocation="owner", withheld=False,
               entries=[entry, dict(entry, ordinal=1), dict(entry, ordinal=2, content="masked", redacted=True)]))
    watch(dict(type="entry", invocation="owner", entry=dict(entry, ordinal=3)))
    assert received == ["line\n", "line\n"]

    def disconnected(text):
        raise BrokenPipeError

    watch = workspace.ChildProgress(disconnected)
    watch(ready)
    watch(dict(type="entry", invocation="owner", entry=entry))
    assert watch.display is None


def test_cancel_observed_child(child):
    start, _, _ = child
    seen = []
    req = start('''show "first"
const @pace = "8s"
const @wait = for parallel(2, @pace) @i in [1, 2] => @i
append "late" to "effects"''', observe=True, timeout=12)

    def cancel(text):
        seen.append(text)
        req.cancel()

    with pytest.raises(TimeoutError, match="cancelled"):
        req.wait(6, observer=workspace.ChildProgress(cancel))
    assert seen == ["first\n"] and not Path("effects").exists()
