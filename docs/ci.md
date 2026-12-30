# CI: fast feedback, complete checks

The normal entry point is [CI](../.github/workflows/ci.yml). It runs for every PR and every push to `main`.
The PyPI release workflow reuses it **on the release commit**, not on an unrelated green revision of `main`.

```text
change scope ──┐
quick checks ──┴─► minimum mlld ──► core + browser ──┐
                 └► runtime/install ─────────────────┴─► CI result
```

## What runs

Pull requests (including stacked PRs) run on **Linux only**. Code pushes to `main`, manual runs and release
workflows run on **Linux and macOS**. To check a macOS-sensitive change before merge, run
`gh workflow run ci.yml --ref <branch>` on a branch in this repository. It needs cached binaries for both platforms.

Change scope selects the same platforms for minimum mlld, core and browser. Both test jobs wait for the complete
mlld matrix, so excluding macOS at this step also keeps Linux PR tests from waiting for a macOS runner.

| Check | Coverage |
| --- | --- |
| Quick checks | Python/JS/workflow syntax, CI contracts, documentation assets, wheel and sdist builds; runs once |
| Minimum mlld | Restore or build `mlld-cli` at the pinned revision on each selected platform |
| Core | Non-browser tests (backend + Node contracts): Python 3.10/3.14, 3 parallel shards per runner |
| Browser | Chrome-required journeys and UI interactions: three shards per platform, on Python 3.10 |
| Runtime / install | Python 3.9 imports, installer smoke test |
| CI result | Always runs; verifies that every applicable job succeeded and writes a readable summary |

Core and browser are disjoint test sets. The default `pytest -q` still runs their union. CI does not retry failed
tests automatically, turn errors into warnings, or accept a missing browser. JUnit results and the 20 slowest test
phases are recorded; a test stalled for two minutes dumps thread stacks. Core jobs have a 60-minute budget and
stream test progress and diagnostics with a shard prefix, even if a worker never produces its JUnit report.

Each Linux Python version runs on three standard runners. Each runner executes three of nine shards, not a copy
of the whole suite. macOS keeps one runner per version with three shards to limit queue pressure. Every runner
must pass. A job's group number distinguishes its artifacts; the logs and JUnit filenames use global shard numbers.

Browser failures also retain screenshots and bounded diagnostic state. Artifact names include the platform and shard
so that results cannot overwrite one another.

A small allowlist of root documentation and files under `docs/` takes the quick path. A source change mixed with
docs, an unknown file type, a missing diff base, or any release caller takes the full path. Renaming a source file
into documentation is still a source change. We do **not** skip the workflow with `paths-ignore`: every PR gets a
final check, including docs-only PRs.

Superseded PR runs and ordinary `main` runs are cancelled. Release checks have their own concurrency group
so ordinary CI runs do not cancel them.

## Required-check migration

Configure branch protection/rulesets to require **`CI result`**, rather than individual matrix job names. Do this
when adopting the workflow: the former `test (...)` and `ui` job names no longer exist, and platform jobs are
intentionally skipped for documentation-only PRs. Workflow files cannot change the repository's ruleset for you.

The result gate only accepts skipped platform jobs after a successful documentation-only classification. A failure,
cancellation, missing scope output or missing job result cannot pass the gate. Releases never use the docs exception.

## Reproduce locally

Put the [minimum supported mlld](../README.md#running) or a newer compatible build on `PATH`. The native
agent tests use the installed interpreter with local fake providers. Other tests can substitute a stand-in for
workspace scripts. `--real-mlld` requires the real executable instead of that stand-in. Browser tests also need
Chrome or Chromium.

```sh
uv sync --locked --extra dev
uv run pyflakes src tests .github/scripts
uv run pytest -q --real-mlld tests/agent/test_entrypoints.py
uv run --no-sync python .github/scripts/ci.py parallel --shards 3 -- \
  uv run --no-sync pytest -q --suite=core --durations=20
uv run pytest -q --suite=browser --require-browser --shard=2/3 --durations=20
uv run pytest -q tests/test_ci.py tests/test_release_workflows.py
```

All test functions and fixtures constructing a `CDPPage` request the shared `chrome_binary` fixture. Tests depending
on it are classified as browser tests automatically, including imported, renamed and nested page fixtures. A regression
test enforces this dependency so reusing a fixture cannot silently send browser work to a job without Chrome or fonts.
An explicit `browser` marker is also supported. Sharding hashes the full pytest node ID with SHA-256, not Python's
randomized `hash()`. Collection tests verify that the two suites cover every test exactly once, imported browser
fixtures stay in the browser suite, and shards cover that suite without overlap. Run the same shard number/count to
reproduce a CI failure; no parallel-test plugin is needed. For example, `--suite=core --shard=5/9` runs one
Linux shard. Add `--group 2 3` before the `--` in the parallel command to reproduce the second runner (shards
4–6 of 9). Without `--group` the local command runs the entire core suite.

## Minimum mlld cache

For each OS and runner architecture, CI caches the executable at the full `MLLD_REV` commit in `ci.yml`.
A hit skips both checkout and compilation. On either path the job checks `mlld --version` and uploads the
executable as a one-day artifact for all core and browser jobs on that platform. Treat the binary as public:
forks can read the default branch's cache. Never cache the checkout, Cargo tree, build logs or credentials.

On a miss, only pushes or manual runs on `main` or `v*` tags in `mlld-lang/firmhand` can build. The isolated
job uses `MLLD_DEPLOY_KEY`, a read-only deploy key for `mlld-lang/mlld`, only at checkout. The normal GitHub
token cannot read a different private repository. The release workflow forwards just that key to CI.

PRs (including Dependabot) require an exact cache hit. If GitHub evicts a binary, run
`gh workflow run ci.yml --ref main`, wait for both **Minimum mlld** jobs to succeed, then rerun the failed
PR jobs. A new pin needs a trusted build of that revision; running an older pin cannot warm its cache.
To change the pin, first review and land the candidate's full commit ID in **Stage the reviewed mlld candidate**.
Run `gh workflow run ci.yml --ref main -f candidate_mlld=true` to build and test it on both platforms. Only that
manual run on `main` can select the candidate. The input is a switch, never a caller-supplied revision. Verify both
cache entries and the test results before promoting the SHA to `MLLD_REV` and updating the minimum in both READMEs.
Normal PRs, pushes, manual runs and releases continue to use the existing minimum until promotion. Bump the cache
key's `v1` prefix if the build recipe changes without a revision change.

## Reading a red check

Browser jobs first restore Chrome's `.app` bundle on macOS and check that its renderer responds. An invalid browser
installation fails immediately at that step, rather than timing out once per test. Startup failures also close the
browser and its temporary profile. `--version` alone is not enough: Chrome can print its version while unable to render.

Start with the **CI result** job summary, then open the failed job's test output and artifacts. Do not infer the cause
from a red badge alone:

- A test assertion needs investigation; a passing rerun is evidence of instability, not proof of a fix.
- Browser startup or communication errors need the failure diagnostics and runner timings. Do not solve them by
  disabling assertions or endlessly increasing waits.
- A green shared CI followed by a red publishing job is a **release** failure. PyPI `invalid-publisher` requires the
  maintainer to configure the matching trusted publisher/environment in PyPI.

Compare actual job and queue timings after rollout before promising a wall-clock target. The workflow reduces
repeated work and splits browser tests; runner availability and the slowest shard still determine elapsed time.
