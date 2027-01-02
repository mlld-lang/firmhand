"""The bootstrap uses the same installation as the live server, not the script's PATH."""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, say, transcript
from firmhand import session
from firmhand.host import AGENT_DIR

INTRO = 'run cmd { "$FIRMHAND_MLLD_BIN" howto intro }'


def test_hosted_and_standalone_prompts_match():
    assert session.PROMPT.read_bytes() == (AGENT_DIR / "prompt.md").read_bytes()


def test_prompt_examples_validate(tmp_path, installed_mlld):
    if not installed_mlld:
        pytest.skip("mlld not installed")
    examples = re.findall(r"^```mlld\n(.*?)^```$", session.PROMPT.read_text(), re.MULTILINE | re.DOTALL)
    assert examples
    for index, source in enumerate(examples, 1):
        script = tmp_path / f"example-{index}.mld"
        script.write_text(source)
        subprocess.run([installed_mlld, "validate", script], cwd=tmp_path, check=True, timeout=20)


def test_new_sessions_use_the_selected_installation(tmp_path):
    binary = str(tmp_path / "my mlld")
    session.save_setting("mlld_bin", binary)
    h = session.create(tmp_path, interactive=True)
    assert json.loads((h / "config.json").read_text())["mlld_bin"] == binary


def run_intro(tmp_path, **cfg):
    srv = FakeResponses([[call("mlld", 1, source=INTRO, description="Read the installed introduction")],
                         [say("done")]])
    try:
        h = make_session(tmp_path, srv.url, **cfg)
        a = load_runtime(h).Agent(h)
        try:
            assert a.run() == 0
        finally:
            if a._live:
                a._live.close()
    finally:
        srv.close()
    body = srv.requests[0]
    assert INTRO in body["instructions"] and INTRO in body["tools"][0]["description"]
    for topic in ("file-loading-ast", "core"):
        assert f'run cmd {{ "$FIRMHAND_MLLD_BIN" howto {topic} }}' in body["instructions"]
    return next(i["output"] for i in transcript(h) if i.get("type") == "function_call_output")


@pytest.mark.parametrize("configured", [True, False])
def test_intro_uses_the_live_binary_even_on_a_different_script_path(tmp_path, monkeypatch, configured):
    server = shutil.which("mlld")
    assert server
    folder = tmp_path / "custom tools"
    folder.mkdir()
    binary = folder / "mlld"
    binary.write_text('#!/bin/sh\nif [ "$1" = howto ]; then echo "selected $2"; exit; fi\n'
                      f'exec {shlex.quote(server)} "$@"\n')
    binary.chmod(0o755)
    path = os.environ["PATH"]
    if not configured:
        monkeypatch.setenv("PATH", str(folder) + os.pathsep + path)
    policy = {"set": {"PATH": path, "FIRMHAND_MLLD_BIN": "wrong"}}
    out = run_intro(tmp_path, mlld_bin="../custom tools/mlld" if configured else None, shell_environment_policy=policy)
    assert out.startswith("selected intro\n[status unavailable,"), out


def test_missing_or_incompatible_mlld_reports_the_problem(tmp_path):
    # Only the workspace binary is missing. The host interpreter's launcher still needs PATH (e.g. dirname).
    assert "not found on PATH" in run_intro(tmp_path / "missing", mlld_bin="firmhand-missing-mlld")
    binary = tmp_path / "mlld"
    binary.write_text("#!/bin/sh\nexit 1\n")
    binary.chmod(0o755)
    from firmhand.host.history import HistoryError

    with pytest.raises(HistoryError, match="Lost connection to mlld"):
        run_intro(tmp_path / "unsupported", mlld_bin=str(binary))


def test_failed_lookup_reports_the_executables_diagnostic(tmp_path):
    server = shutil.which("mlld")
    assert server
    binary = tmp_path / "mlld"
    binary.write_text('#!/bin/sh\nif [ "$1" = howto ]; then echo "help unavailable" >&2; exit 1; fi\n'
                      f'exec {shlex.quote(server)} "$@"\n')
    binary.chmod(0o755)
    assert "help unavailable" in run_intro(tmp_path, mlld_bin=str(binary))


def test_installed_intro_matches_the_cli(tmp_path, installed_mlld):
    binary = installed_mlld
    if not binary:
        pytest.skip("mlld not installed")
    expected = subprocess.check_output([binary, "howto", "intro"], text=True, cwd=tmp_path, timeout=20).strip()
    out = run_intro(tmp_path, mlld_bin=binary, tool_output_max_chars=len(expected) + 1024)
    assert expected and out.startswith(expected) and "[status unavailable," in out
