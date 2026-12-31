"""Completed project sessions only. The two owners never share a live interpreter."""
import json
import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

import fakes
from firmhand.host import driver

from . import test_handoff as controls
from .handoff_project import checkpoint, policy_files, snapshot, writer_command

project = controls.project
handoff = controls.handoff
host_env = controls.host_env
fray = controls.fray


def influenced(server):
    source = 'append "here" to "started"\nshow @root\nconst .untrusted @x = "prior"\nshow @x'
    server.script.extend([[fakes.call("mlld", 1, source=source)], [fakes.say("Original answer.")]])


@pytest.mark.parametrize("first,next_host", [("terminal", "fray"), ("fray", "terminal")])
def test_exact_project_resume(project, handoff, first, next_host, agent_mlld):
    server, _ = handoff
    root = Path.cwd().parent
    influenced(server)
    (handoff[1].parent / "mlld-config.json").write_text("{}")
    original = project(first, "Begin.")
    assert (original / "mlld-config.json").is_file()
    assert not (handoff[1].parent / ".llm/tapes/history").exists()
    prior = checkpoint(agent_mlld, original)
    key = fakes.meta(original)["mlld_session"]
    assert prior["turn"] == 2 and prior["project"]["binding"]["session"] == key
    assert str(root) in server.requests[1]["input"][-2]["output"]
    assert Path("started").read_text() == "here\n" and not (root / "started").exists()
    old = policy_files(root, key)
    server.script.extend([[fakes.call("mlld", 2, source='append "clean" to "decoy"')], [fakes.say("Decoy.")]])
    decoy = project(first, "Unrelated.")
    assert Path("decoy").read_text() == "clean\n"
    assert driver.list_sessions(agent_mlld)[0]["id"] == decoy.name

    other = fakes.meta(decoy)["mlld_session"]
    assert other != key
    untouched = snapshot(decoy), policy_files(root, other)
    # Neither an old configuration nor a provider-supplied host session can select the clean decoy.
    config = original / "config.json"
    config.write_text(json.dumps(dict(json.loads(config.read_text()), mlld_host_session=False, workdir=str(root))))
    override = dict(host_session=dict(name="firmhand", host="firmhand", session=other), workspace=str(root))
    call = fakes.call("mlld", 3, source='append "bad" to "unexpected"', **override)
    server.script.extend([[call], [fakes.say("Done.")]])

    assert project(next_host, "Continue.", original) == original
    assert len(server.requests) == 6
    first_request, _, decoy_request, _, resumed, last = server.requests
    assert resumed["prompt_cache_key"] == first_request["prompt_cache_key"] != decoy_request["prompt_cache_key"]
    assert "Original answer." in str(resumed["input"]) and "Decoy." not in str(resumed["input"])
    assert "project policy denied" in last["input"][-2]["output"] and not Path("unexpected").exists()
    after = checkpoint(agent_mlld, original)
    assert after["project"]["binding"] == prior["project"]["binding"] and after["turn"] == 4
    assert set(prior["project"]["runs"]) < set(after["project"]["runs"])
    assert after["items"][:len(prior["items"])] == prior["items"]
    assert old.items() < policy_files(root, key).items()
    assert untouched == (snapshot(decoy), policy_files(root, other))


def test_project_fork(project, handoff, agent_mlld):
    server, _ = handoff
    root = Path.cwd().parent
    server.script.append([fakes.say("First.")])
    original = project("terminal", "Begin.")
    influenced(server)
    project("terminal", "Continue.", original)
    parent = fakes.meta(original)["mlld_session"]
    before = snapshot(original), policy_files(root, parent)
    branch = driver.fork_session(agent_mlld, original, 1)
    saved = checkpoint(agent_mlld, branch)
    assert saved["turn"] == 1 and "Original answer." not in str(saved["items"])
    binding = saved["project"]["binding"]
    assert binding["parent"] == parent and binding["session"] != parent
    assert binding["id"] == branch.name and binding["source"] == binding["history"] == original.name
    assert binding["cache"] != fakes.meta(original)["session_id"]
    server.script.extend([[fakes.call("mlld", 2, source='append "bad" to "unexpected"')], [fakes.say("Done.")]])
    assert project("fray", "Branch.", branch) == branch
    assert len(server.requests) == 5 and "Original answer." not in str(server.requests[-2]["input"])
    assert "project policy denied" in server.requests[-1]["input"][-2]["output"] and not Path("unexpected").exists()
    assert before == (snapshot(original), policy_files(root, parent))
    assert checkpoint(agent_mlld, branch)["project"]["binding"] == binding


@pytest.mark.parametrize("owner", ["terminal", "fray"])
def test_refused_project_resume(project, handoff, owner, monkeypatch):
    server, sessions = handoff
    root = Path.cwd().parent
    influenced(server)
    server.script.append([fakes.say("Other.")])
    original = project("terminal", "Begin.")
    other = project("terminal", "Decoy.")
    server.script.append([fakes.call("mlld", 1, source='append "bad" to "unexpected"')])

    def rejected(message, terminal=None):
        if terminal and owner == "terminal":
            message = terminal
        before = snapshot(sessions), snapshot(root / ".llm/tapes")
        project(owner, "Do not send.", original, reject=message)
        assert len(server.requests) == 3 and not (root / "nested/unexpected").exists()
        assert before == (snapshot(sessions), snapshot(root / ".llm/tapes"))

    config = sessions.parent / "config.json"
    current = config.read_bytes()
    config.write_text(json.dumps(dict(json.loads(current), api_base=server.url + "/other")))
    rejected("--allow-account-change")
    config.write_bytes(current)
    with monkeypatch.context() as change:
        change.chdir(root)
        rejected("original working directory")
    nearer = Path("mlld-config.json")
    nearer.write_text("{}")
    rejected("authorized project root", "session history")
    nearer.unlink()
    meta = original / ".state/meta.json"
    saved = meta.read_bytes()
    decoy = fakes.meta(other)
    for field, value, error in [("mlld_session", None, "Missing project session"),
                                ("mlld_session", decoy["mlld_session"], "Project binding"),
                                ("session_id", decoy["session_id"], "Project binding"),
                                ("mlld_parent_session", decoy["mlld_session"], "Invalid project fork")]:
        meta.write_text(json.dumps({**json.loads(saved), field: value}))
        rejected(error, "session history")

    meta.write_bytes(saved)
    files = policy_files(root, fakes.meta(original)["mlld_session"])
    child, = [p for p, raw in files.items() if json.loads(raw.splitlines()[0])["payload"]["host"].get("author")]
    child.unlink()
    rejected("Incomplete project history", "session history")


@pytest.mark.parametrize("writer,opposite", [("terminal", "fray"), ("fray", "terminal")])
def test_opposite_writer_during_child(project, handoff, host_env, writer, opposite, agent_mlld):
    server, sessions = handoff
    # A real project child pauses between two effects. Release it without cancelling the turn.
    source = '''append "start" to "effect"
loop(450, 100ms) [
  if @fileExists("release") => done
  continue
]
append "end" to "effect"'''

    server.script = [[fakes.call("mlld", 1, source=source, timeout_s=60)], [fakes.say("Independent.")],
                     [fakes.say("Finished.")], [fakes.say("Taken over.")]]
    command = writer_command(writer, sessions, "Begin.")
    effect = Path("effect")
    with subprocess.Popen(command, env=host_env, start_new_session=True) as proc:
        try:
            deadline = time.monotonic() + 30
            while not effect.exists():
                assert proc.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
            session, = sessions.iterdir()
            key = fakes.meta(session)["mlld_session"]
            root = Path.cwd().parent
            before = snapshot(session), policy_files(root, key)
            busy = "Session is busy" if opposite == "fray" else "already running"
            project(opposite, "Compete.", session, reject=busy)
            assert len(server.requests) == 1
            other = project(opposite, "Independent.")
            assert fakes.meta(other)["mlld_session"] != key
            assert len(server.requests) == 2 and effect.read_text() == "start\n"
            assert before[0] == snapshot(session)
            # The model child is still recording its wait, but no other run can start.
            active = policy_files(root, key)
            assert before[1].keys() == active.keys()
            assert all(active[path].startswith(raw) for path, raw in before[1].items())

            Path("release").touch()
            assert proc.wait(timeout=30) == 0
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
    assert effect.read_text() == "start\nend\n"
    assert project(opposite, "Take over.", session) == session
    assert checkpoint(agent_mlld, session)["turn"] == 3
    assert len(server.requests) == 4 and "Finished." in str(server.requests[-1]["input"])


def test_project_requires_independent_grant(project, handoff):
    server, sessions = handoff
    root = Path.cwd().parent
    before = snapshot(root)
    grant = driver.AGENT_DIR / "grant"
    for unauthorized in (None, Path.cwd(), root.parent):
        if unauthorized is None:
            grant.unlink()
        else:
            grant.write_text(f"{unauthorized}\n")
        project("fray", "Do not start.", reject="Missing authorized project root")
        assert not server.requests and not sessions.exists() and before == snapshot(root)


@pytest.mark.parametrize("fault", ["module", "request", "scope", "session", "phase", "schema", "duplicate"])
def test_project_callback_scope(project, handoff, host_env, fault):
    # Supply a malformed frame on the question bridge, without ever launching a model.
    server, sessions = handoff
    tapes = Path.cwd().parent / ".llm/tapes"
    command = writer_command("fray", sessions, "Begin.")
    with subprocess.Popen(command, env=dict(host_env, QUESTION_BRIDGE="yes"), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
        request = json.loads(proc.stdout.readline())
        binding = request["params"]["payload"]["binding"]
        args = dict(binding=binding)
        event = dict(type="host:call", requestId=request["id"], callId="one", module="@firmhand/project",
                     function="initialize", args=args)
        if fault == "module":
            event["module"] = "@other/project"
        elif fault == "request":
            event["requestId"] += 1
        elif fault == "scope":
            binding["workspace"] = str(Path.cwd())
        elif fault == "session":
            binding["session"] = "0" * 32
        elif fault == "phase":
            event["function"] = "witness"
        elif fault == "schema":
            args["basePath"] = str(Path.cwd())
        else:
            print(json.dumps(dict(event=event)), file=proc.stdin, flush=True)
            reply = json.loads(proc.stdout.readline())
            assert reply["params"]["callId"] == "one" and reply["params"]["labels"] == [".untrusted"]
            event["function"] = "witness"
        before = snapshot(tapes)
        out, err = proc.communicate(json.dumps(dict(event=event)) + "\n", timeout=10)
        assert proc.returncode != 0 and not out and "Unexpected owner callback" in err
        assert not server.requests and before == snapshot(tapes)


def test_boxed_child_cannot_call_owner(project, handoff, host_env):
    server, _ = handoff
    assert host_env["MLLD_BOX"] == "on"
    sources = [
        'import { @initialize } from @firmhand/project\nshow @initialize({})',
        'import { @save } from @firmhand/session\nshow @save("child")',
        'const @visible = @input.sdk.binding ?? "absent"\nshow @visible\nappend "once" to "ok"',
    ]
    calls = [fakes.call("mlld", i, source=source) for i, source in enumerate(sources, 1)]
    server.script = [calls, [fakes.say("Done.")]]
    session = project("fray", "Test parent isolation.")
    assert len(server.requests) == 2 and Path("ok").read_text() == "once\n"
    results = [item["output"] for item in server.requests[1]["input"] if item.get("type") == "function_call_output"]
    assert len(results) == 3 and results[:2] == ["[withheld: secret]"] * 2
    assert results[2].startswith("absent\n[exit 0,")
    assert fakes.meta(session)["mlld_session"] not in str(server.requests)
