"""Private project owners for the completed and interrupted handoff tests."""
import json
import shutil
import sys
from pathlib import Path

import pytest

from firmhand.host import driver, workspace
from firmhand.runtime import agent


def bind_fray_project(root):
    # Stage a separate entry point, never patch direct.sh or a shared application module to bind a host.
    agent = driver.AGENT_DIR
    for name in ("project.sh", "project-request.mld", "project-workspace.mld", "project-host.mjs"):
        shutil.copyfile(Path(__file__).with_name(name), agent / name)
    (agent / "grant").write_text(f"{root}\n")
    tools = agent / "host-bin"
    tools.mkdir()
    for name in ("node", "od", "wc", "base64",
                 "dirname", "date", "mkdir", "cp", "mktemp", "tr", "tail", "env", "rm", "mkfifo", "cut",
                 "mv", "uname", "sw_vers", "git", "realpath", "head", "iconv", "flock", "perl", "sha256sum", "shasum"):
        if path := shutil.which(name):
            (tools / name).symlink_to(path)
    idle = 'exe @enter() = [ => null ]\nexe @transport() = [ => null ]\nexe @leave() = [ => null ]\n'
    (agent / "command-owner.mld").write_text(idle + 'export { @enter, @transport, @leave }\n')


def launcher():
    project = driver.AGENT_DIR / "project.sh"
    return project if project.exists() else driver.AGENT_DIR / "direct.sh"


def influence_rules(operation):
    Path("mlld-config.json").write_text('{"policy":{"import":["./rules.mld"]}}')
    Path("rules.mld").write_text('''policy @rules = {
  * { llm: { influence_from: [.untrusted] } }
  .influenced { deny: [OP] }
}
export { @rules }
'''.replace("OP", operation))


@pytest.fixture
def project(request, handoff, fray, host_env, monkeypatch):
    root = Path.cwd()
    influence_rules(getattr(request, "param", ".op:tool:w"))
    bind_fray_project(root)
    host_env["MLLD_BOX"] = "on"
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


def writer_command(owner, sessions, task):
    if owner == "terminal":
        writer = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from firmhand.host import driver, workspace
driver.AGENT_DIR = Path(sys.argv[2])
workspace.Project = workspace.GovernedProject
sys.exit(driver.main(["-p", sys.argv[3]]))
"""
        return [sys.executable, "-I", "-c", writer, Path(driver.__file__).parents[2], driver.AGENT_DIR, task]
    return ["/bin/sh", launcher(), "--config", sessions.parent / "config.json", "--task", task]
