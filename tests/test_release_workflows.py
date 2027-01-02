"""Publishing must validate the release ref, not rely on an unrelated green main build."""
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def job(source, name):
    match = re.search(rf"(?ms)^  {re.escape(name)}:\n(.*?)(?=^  [\w-]+:\n|\Z)", source)
    assert match, f"Missing workflow job: {name}"
    return match.group(1)


def test_pypi_requires_the_shared_checks_on_the_release_ref():
    source = (WORKFLOWS / "release.yml").read_text()
    checks = job(source, "checks")
    assert checks.strip().splitlines() == [
        "uses: ./.github/workflows/ci.yml",
        "    secrets:",
        "      MLLD_DEPLOY_KEY: ${{ secrets.MLLD_DEPLOY_KEY }}",
    ]
    publishing = job(source, "pypi")
    assert "    needs: checks\n" in publishing
    assert not re.search(r"^    (if|continue-on-error):", publishing, re.MULTILINE)
    assert "ref:" not in source


def test_shared_checks_cover_supported_platforms_browser_runtime_and_install():
    source = (WORKFLOWS / "ci.yml").read_text()
    assert "  workflow_call:\n" in source
    assert "platforms: ${{ steps.scope.outputs.platforms }}" in job(source, "scope")
    for name in ("mlld", "browser"):
        section = job(source, name)
        assert "os: ${{ fromJSON(needs.scope.outputs.platforms) }}" in section
        assert "runs-on: ${{ matrix.os }}" in section

    tests = job(source, "core")
    assert "core: ${{ steps.scope.outputs.core }}" in job(source, "scope")
    assert "target: ${{ fromJSON(needs.scope.outputs.core) }}" in tests
    assert "runs-on: ${{ matrix.target.os }}" in tests
    assert 'python: ["3.10", "3.14"]' in tests
    assert "pytest -v --suite=core" in tests
    quality = job(source, "quality")
    assert 'for file in src/firmhand/web/*.js; do node --check' in quality
    for command in ("pyflakes src tests .github/scripts", "uv build", "actionlint"):
        assert command in quality
    browser = job(source, "browser")
    assert "--suite=browser --require-browser" in browser
    assert "shard: [1, 2, 3]" in browser
    assert "--shard=${{ matrix.shard }}/3" in browser
    assert "--python 3.9" in job(source, "runtime-python39")
    assert 'sh install.sh' in job(source, "install-script")
    assert "continue-on-error" not in source


def test_workflows_declare_least_privilege_permissions_and_pin_third_party_actions():
    sha_ref = re.compile(r"uses:\s+[\w.-]+/[\w.-]+@[0-9a-f]{40}\b")
    for path in sorted(WORKFLOWS.glob("*.yml")):
        source = path.read_text()
        assert re.search(r"(?m)^permissions:\n  contents: read\n", source), path.name
        for line in source.splitlines():
            stripped = line.strip()
            if stripped.startswith("- uses:") or stripped.startswith("uses:"):
                if "./.github/" in stripped:
                    continue
                assert sha_ref.search(stripped), (path.name, stripped)


@pytest.mark.parametrize("workflow,name", [
    ("release.yml", "pypi"), ("nightly-live.yml", "smoke"),
])
def test_jobs_with_publish_access_or_secrets_do_not_restore_shared_dependency_caches(workflow, name):
    section = job((WORKFLOWS / workflow).read_text(), name)
    if "actions/setup-node@" in section:
        # An explicit cache input takes precedence over disabling automatic npm caching.
        assert "package-manager-cache: false" in section
        assert not any(line.strip().startswith("cache:") for line in section.splitlines())
    if "astral-sh/setup-uv@" in section:
        assert "enable-cache: false" in section


def test_core_and_browser_use_the_same_pinned_minimum_mlld():
    source = (WORKFLOWS / "ci.yml").read_text()
    build = job(source, "mlld")
    assert "repository: mlld-lang/mlld" in build and "persist-credentials: false" in build
    revision = re.search(r"MLLD_REV: ([a-f0-9]{40})\b", build).group(1)
    minimum = re.search(r"#(\d+)", build.split(revision, 1)[1].splitlines()[0]).group(1)
    for doc in ("README.md", "agent/README.md", "docs/benchmarks.md", "docs/native-application.md"):
        text = (ROOT / doc).read_text()
        assert any(revision[:10] in line and f"#{minimum}" in line for line in text.splitlines())
    for hint in ("host/exchange.py", "integrations/harbor.py"):
        assert f"#{minimum} or later" in (ROOT / "src/firmhand" / hint).read_text()

    assert "cargo build --locked --release -p mlld-cli" in build
    assert "actions/upload-artifact@" in build
    assert "name: mlld-${{ matrix.os }}" in build
    for name in ("core", "browser"):
        section = job(source, name)
        assert "actions/download-artifact@" in section
        assert section.index("$GITHUB_PATH") < section.index(f"--suite={name}")
        target = 'matrix.target.os' if name == 'core' else 'matrix.os'
        assert 'name: mlld-${{ ' + target + ' }}' in section


def test_mlld_cache_only_shares_the_pinned_executable_and_never_checks_out_on_a_pr():
    source = (WORKFLOWS / "ci.yml").read_text()
    build = job(source, "mlld")
    assert "  workflow_dispatch:\n" in source
    assert "github.repository == 'mlld-lang/firmhand'" in build
    assert "(github.event_name == 'push' || github.event_name == 'workflow_dispatch')" in build
    assert "(github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/v'))" in build
    stage, cache, cold, checkout, compile_step, verify, upload = build.split("\n      - ")[1:]
    option = source.split("      candidate_mlld:", 1)[1].split("  workflow_call:", 1)[0]
    assert "type: boolean" in option and "default: false" in option
    assert "github.event_name == 'workflow_dispatch' && github.workflow == 'CI' &&" in stage
    assert "github.ref == 'refs/heads/main' && inputs.candidate_mlld && env.CAN_BUILD == 'true'" in stage
    assert re.search(r"run: echo 'MLLD_REV=[a-f0-9]{40}' >> \"\$GITHUB_ENV\"", stage)
    assert source.count("inputs.candidate_mlld") == 1
    assert "actions/cache@" in cache and "restore-keys:" not in cache
    assert "key: mlld-cli-v1-${{ runner.os }}-${{ runner.arch }}-${{ env.MLLD_REV }}" in cache
    for step in (cache, upload):
        assert re.findall(r"(?m)^ +path: (.*)$", step) == ["${{ runner.temp }}/mlld"]
    miss = "if: steps.binary.outputs.cache-hit != 'true'"
    assert miss + " && env.CAN_BUILD != 'true'" in cold and "exit 1" in cold
    assert miss + " && env.CAN_BUILD == 'true'" in checkout
    assert source.count("secrets.MLLD_DEPLOY_KEY") == 1
    assert "ssh-key: ${{ secrets.MLLD_DEPLOY_KEY }}" in checkout
    assert "ref: ${{ env.MLLD_REV }}" in checkout
    assert miss in compile_step and "cargo build --locked" in compile_step
    assert '"$RUNNER_TEMP/mlld" --version' in verify and "if:" not in verify


def test_one_required_result_checks_skips_and_failures_without_skipping_the_workflow():
    source = (WORKFLOWS / "ci.yml").read_text()
    assert "paths-ignore:" not in source and "paths:" not in source.split("jobs:")[0]
    assert "cancel-in-progress:" in source and "github.event_name == 'pull_request'" in source
    assert "group: ci-${{ github.workflow }}-" in source
    result = job(source, "result")
    assert "name: CI result" in result and "if: always()" in result
    checks = re.findall(r"^  ([\w-]+):$", source.split("jobs:", 1)[1], re.MULTILINE)
    needs = re.search(r"needs: \[([^]]+)\]", result).group(1).split(", ")
    assert set(needs) == set(checks) - {"result"}
    assert "toJSON(needs)" in result and "ci.py result" in result
    for name in set(needs) - {"scope", "quality"}:
        source_job = job(source, name)
        required = "scope, quality, mlld" if name in ("core", "browser") else "scope, quality"
        assert f"needs: [{required}]" in source_job
        assert "if: needs.scope.outputs.full == 'true'" in source_job
    for name in ("core", "browser"):
        source_job = job(source, name)
        assert "--durations=20" in source_job and "--junitxml=" in source_job
        assert "if: always()" in source_job and "actions/upload-artifact@" in source_job


def test_only_the_canonical_repository_can_publish():
    source = job((WORKFLOWS / "release.yml").read_text(), "pypi")
    gate = 'test "$GITHUB_REPOSITORY" = mlld-lang/firmhand'
    assert source.index(gate) < source.index("actions/checkout@")
