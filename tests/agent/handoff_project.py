"""Private project owners for the completed and interrupted handoff tests."""
import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from firmhand.host import driver, workspace
from firmhand.runtime import agent


def bind_fray_project(root):
    # A disposable, single-project owner, not a flag or environment switch in the shipped launcher.
    agent = driver.AGENT_DIR
    script = agent / "direct.sh"
    code = script.read_text()
    grant = f'''[ "$dir" = {shlex.quote(str(root))} ] && [ -f "$dir/mlld-config.json" ] || {{
    echo 'Missing authorized project root' >&2; exit 1
}}
'''
    code = code[:code.index("        echo 'Use firmhand")] + '        break\n' + code[code.index("    fi\n"):]
    script.write_text(code.replace("umask 077", grant + "umask 077"))
    owner = Path(__file__).with_name("project-owner.mld").read_text()
    binary = json.dumps(os.environ["FIRMHAND_MLLD_BIN"])
    owner = owner.replace("OWNER_BIN", binary)
    (agent / "project-owner.mld").write_text(owner.replace("ROOT_PATH", json.dumps(str(root))))
    entry = agent / "workspace.mld"
    start = 'import { @preflight, @record, @witness } from "./project-owner.mld"\n'
    start += '''const @evidence = @input.sdk.projectRecord.data
const @policyKey = @input.sdk.meta.mlld_session
exe @proof() = @witness(@evidence)
exe @checkProject(packet) = @preflight(@packet, @policyKey)
exe @recordProject(packet) = @record(@packet, @policyKey)
'''
    bound = '{ ...@start, projectPolicy: { check: @checkProject, record: @recordProject, witness: @proof } }'
    entry.write_text(start + entry.read_text().replace("@drive(@start,", f"@drive({bound},"))
    module = "project-request.mld"
    (agent / module).write_text(Path(__file__).with_name(module).read_text())
    launch = agent / "session-request.mld"
    paths = f'{binary}, {json.dumps(str(root))}'
    prepare = f'const @owner = @prepareProject({paths}, @launch, @key, @info, @meta, @restored)'
    code = launch.read_text().replace('if @restored.project [ bail "This session requires a governed project owner" ]',
                                      prepare)
    code = code.replace('meta: @meta, plan:', 'meta: @owner.meta, projectRecord: @owner.record, plan:')
    code = code.replace('@workspaceOptions(@launch.workspace, @launch.workspace)', '@owner.options')
    launch.write_text('import { @prepareProject } from "./project-request.mld"\n' + code)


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
    return ["/bin/sh", driver.AGENT_DIR / "direct.sh", "--config", sessions.parent / "config.json", "--task", task]
