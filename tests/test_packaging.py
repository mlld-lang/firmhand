"""Release plumbing: one version everywhere, and `firmhand update` picks the tool that installed Firmhand."""
from __future__ import annotations

from pathlib import Path

import firmhand
from firmhand import cli
from firmhand.runtime import agent


def test_runtime_version_matches_the_package():
    assert agent.VERSION == firmhand.__version__


def test_update_uses_the_installer(tmp_path):
    pkg = tmp_path / "lib" / "python3.12" / "site-packages" / "firmhand" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    assert cli.update_command(tmp_path, pkg) is None  # Never replace a pip install with upstream Freehand.
    (tmp_path / "pipx_metadata.json").write_text("{}")
    assert cli.update_command(tmp_path, pkg) == ["pipx", "upgrade", "firmhand"]
    (tmp_path / "uv-receipt.toml").write_text("")
    assert cli.update_command(tmp_path, pkg) == ["uv", "tool", "upgrade", "firmhand"]
    assert cli.update_command(tmp_path, Path(firmhand.__file__)) is None     # this source checkout


def test_install_sh_says_how_to_reach_firmhand_when_its_directory_is_not_on_path(tmp_path):
    # uv's installer puts its directory on PATH for new shells only; "next: firmhand login" in this one would fail.
    import os
    import subprocess
    fake = tmp_path / "fake-bin"
    tools = tmp_path / "tools-bin"
    fake.mkdir()
    tools.mkdir()
    (tools / "env").write_text("export PATH=...\n")
    uv = fake / "uv"
    uv.write_text(f'#!/bin/sh\n[ "$1 $2" = "tool dir" ] && echo "{tools}"\nexit 0\n')
    uv.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / "install.sh"
    run = lambda path: subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True,
                                      env={**os.environ, "PATH": path}).stdout
    told = run(f"{fake}:/usr/bin:/bin")
    assert f'. "{tools}/env"' in told and "not on this shell's PATH yet" in told
    assert "not on" not in run(f"{fake}:{tools}:/usr/bin:/bin")


def test_install_sh_builds_from_its_checkout_unless_told_otherwise(tmp_path):
    # Firmhand is not on PyPI yet, so the one-line install must not ask uv for a package it cannot find there.
    import os
    import subprocess
    fake = tmp_path / "fake-bin"
    fake.mkdir()
    log = tmp_path / "uv-args"
    uv = fake / "uv"
    uv.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n[ "$1 $2" = "tool dir" ] && echo "{tmp_path}"\nexit 0\n')
    uv.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / "install.sh"
    env = {k: v for k, v in os.environ.items() if k != "FIRMHAND_INSTALL_SPEC"}
    run = lambda **extra: subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, check=True,
                                         env={**env, "PATH": f"{fake}:/usr/bin:/bin", **extra})
    run()
    assert f"tool install --upgrade --python 3.12 {script.parent}" in log.read_text()
    log.unlink()
    run(FIRMHAND_INSTALL_SPEC=str(tmp_path / "checkout"))
    assert f"tool install --upgrade --python 3.12 {tmp_path / 'checkout'}" in log.read_text()
