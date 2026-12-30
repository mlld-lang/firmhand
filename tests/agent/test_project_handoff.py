"""Completed project sessions only. The two owners never share a live interpreter."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import fakes
from firmhand.host import driver, workspace
from firmhand.runtime import agent

from . import test_handoff as controls

handoff = controls.handoff
host_env = controls.host_env
fray = controls.fray


@pytest.fixture
def project(handoff, fray, host_env, monkeypatch):
    root = Path.cwd()
    (root / "mlld-config.json").write_text('{"policy":{"import":["./rules.mld"]}}')
    (root / "rules.mld").write_text('''policy @rules = {
  * { llm: { influence_from: [.untrusted] } }
  .influenced { deny: [.op:tool:w] }
}
export { @rules }
''')
    controls.bind_fray_project(root)
    host_env["MLLD_BOX"] = "off"
    monkeypatch.setattr(workspace, "Project", workspace.GovernedProject)
    (root / "nested").mkdir()
    monkeypatch.chdir(root / "nested")
    server, sessions = handoff
    server.script = []

    def submit(owner, task, session=None, *, reject=None):
        sid = session.name if session else None
        if owner == "fray":
            result = fray(task, resume=sid, reject=reject)
            if not reject:
                return sessions / result
            return
        args = ["-p", task] + (["--resume", sid] if sid else [])
        if reject:
            with pytest.raises((driver.Stop, driver.HistoryError, agent.SessionBusy), match=reject):
                driver.main(args)
            return
        prior = set(sessions.glob("*"))
        assert driver.main(args) == 0
        if session:
            return session
        created, = set(sessions.iterdir()) - prior
        return created

    return submit


def policy_files(root, key):
    files = {}
    for file in (root / ".llm/tapes/firmhand").glob("*.tape.jsonl"):
        raw = file.read_bytes()
        if json.loads(raw.splitlines()[0])["payload"]["host"]["session"] == key:
            files[file] = raw
    assert files
    return files


def snapshot(directory):
    return {p: p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def checkpoint(binary, directory):
    with driver.conversation(binary, directory) as history:
        return history.replay(recover=True)


def influenced(server):
    source = 'append "here" to "started"\nshow @root\nconst .untrusted @x = "prior"\nshow @x'
    server.script.extend([[fakes.call("mlld", 1, source=source)], [fakes.say("Original answer.")]])


@pytest.mark.parametrize("first,next_host", [("terminal", "fray"), ("fray", "terminal")])
def test_exact_project_resume(project, handoff, first, next_host, agent_mlld):
    server, _ = handoff
    root = Path.cwd().parent
    influenced(server)
    original = project(first, "Begin.")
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
    if writer == "fray":
        command = ["/bin/sh", driver.AGENT_DIR / "direct.sh", "--config", sessions.parent / "config.json",
                   "--task", "Begin."]
    else:
        start = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from firmhand.host import driver, workspace
driver.AGENT_DIR = Path(sys.argv[2])
workspace.Project = workspace.GovernedProject
sys.exit(driver.main(["-p", "Begin."]))
"""
        command = [sys.executable, "-I", "-c", start, Path(driver.__file__).parents[2], driver.AGENT_DIR]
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
