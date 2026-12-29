# Rules for coding agents in this repository

Firmhand itself loads this file into the first message of a session started here. Other agents that read `AGENTS.md`
do the same.

## Track all development

- Start or resume by reading this file, the GitHub issue and its latest comments, and any linked PRs. Check the
  branch and working tree. For native work, also read the [roadmap](docs/native-application-roadmap.md) and milestone.
- When planning a phase, follow [Breaking down a phase](CONTRIBUTING.md#breaking-down-a-phase). Review every
  open issue with no assignee and no milestone. Include all ready, unblocked candidates in the upcoming milestone,
  even if unrelated to the phase's theme.
- Every issue **In progress** or **In review** must have a GitHub assignee. Coordinate with the current owner
  before taking over an assigned issue. Reassign it when ownership changes.
- Before editing, find or open an issue with acceptance criteria, assign it to the person responsible and set it
  to **In progress** on the [Firmhand board](https://github.com/orgs/mlld-lang/projects/1).
  Follow [the workflow](CONTRIBUTING.md#tracking-work), including for small fixes and docs.
  Never post security reports or private data publicly. If access or permission is missing, tell the user what
  needs updating; don't silently skip tracking or claim an update succeeded.
- Split work at logical review boundaries, not to meet a PR count or stack size. Keep a change, its tests and
  its documentation together.
- Use an issue-numbered feature branch, reference the issue in commits and open a linked PR when authorized.
  For [dependent PRs](CONTRIBUTING.md#stacking-pull-requests), target each child at its immediate parent, not `main`.
  Register a native GitHub stack with `gh stack link` (existing PR numbers, bottom to top). Chained bases alone
  are not a stack. Verify the stack on GitHub and record its number and PR order on each issue before **In review**.
- On the issue, record meaningful checkpoints, decisions, blockers and verification. Before a substantial context
  edit or handoff, leave the branch/PR, current state, tests and next step there. Preserve these instructions and
  the issue number across edits; after a reset or handoff, reload them from the repo and GitHub, not chat memory.
- Set **In review** when the PR is ready. After landing, verify closure and **Done**, and update dependent issues.
  Do not close work just because local tests passed.

## Commands

```bash
uv sync --extra dev                                # set up
uv run pyflakes src tests .github/scripts          # lint; must print nothing
uv run pytest -q --real-mlld tests/agent -k <name>  # real mlld on PATH; local fake providers only
uv run pytest -q tests/test_runtime.py -k <name>     # legacy runtime
uv run pytest -q tests/test_web_e2e.py --require-browser  # targeted real-browser test file
# Broad local core check (3 shards, mlld on PATH); avoid single-threaded `pytest -q` (~15 min with Chrome):
uv run --no-sync python .github/scripts/ci.py parallel --shards 3 -- uv run --no-sync pytest -q --suite=core
```

While iterating locally, run `pyflakes` and only the directly affected test file(s); leave the full cross-OS and full
browser suite to GitHub CI rather than running single-threaded `uv run pytest -q` after every edit.

When changing `src/firmhand/runtime/`, verify stdlib-only Python 3.9 imports:

```bash
uv run --no-project --python 3.9 python -I -c \
  "import sys; sys.path.insert(0, 'src/firmhand/runtime'); import agent, providers, auth, shellenv, wsclient, calltrace"
```

When changing `desktop/`, run `python3 ../.github/scripts/npm_audit.py`, `npm run test:build-deps`, and
`npm run test:updates` inside `desktop/`.

## Layout

- `agent/`: the canonical mlld agent, including the loop, providers, tool orchestration, transcript and tape logic.
  It ships in the Python wheel. See `agent/README.md` for the required interpreter and host protocol.
- `src/firmhand/host/`: Python host for the terminal and headless CLI (`host.driver.console`), plus the
  streaming adapter for web, desktop and ACP. All use the same mlld agent loop.
- `src/firmhand/integrations/harbor.py`: stages the standalone mlld agent in benchmark containers.
- `src/firmhand/runtime/`: shared helpers and legacy Python agent. Standard library only, with Python 3.9
  import compatibility. Do not add a dependency or 3.10+ syntax here
  (`from __future__ import annotations` is what makes the type hints work).
- `src/firmhand/`: the command line and the interactive interface (prompt_toolkit, rich), Python 3.10+.
- `src/firmhand/control.py`, `server.py`, `web/`: the browser interface (`firmhand web`). Standard library and plain
  JavaScript, no build step and no dependency. `desktop/` is an Electron shell around it and holds no agent code.
- `src/firmhand/mcp.py`: the MCP client behind `firmhand mcp`. The model uses the CLI from mlld scripts,
  not a separate model tool.
- `src/firmhand/prompt.md` and `agent/prompt.md`: hosted and standalone system prompt sources.
- `tests/`: offline tests. `fakes.py` and `fake_providers.py` script the model APIs; `repl_driver.py` drives the
  interactive interface in a pseudo-terminal.

## Rules

- Agent behavior belongs in mlld. Python provides host capabilities and user interfaces. If a missing mlld
  capability forces new agent behavior into Python, document the limitation and link the upstream request.
  Do not maintain a parallel implementation in the legacy Python agent.
- What the model sees (`prompt.md`, the tool descriptions in `tool_specs`, the status line, harness notes, the
  first message's context block in `session.context_block`) is not changed as part of another task. Ask first.
- Do not add a feature that decides something for the model: no plan mode, todo tool, sub-agent tool, automatic
  compaction or approval prompt.
- A change in behaviour comes with a test. Never call a real model API from a test.
- The version lives in four places that must match: `__version__` in `src/firmhand/__init__.py`, `VERSION` in
  `src/firmhand/runtime/agent.py`, `version` in `desktop/package.json`, and `desktop/package-lock.json`.
- Do not edit `CHANGELOG.md` in ordinary pull requests; maintainers update it at release time to avoid merge conflicts.
- Lines are at most 120 characters. Comments say why, not what.
- Never write credentials, tokens or the contents of `~/.firmhand/auth.json` to a log, transcript or test fixture.
- Do not commit temporary debugging or reproduction artifacts (such as local `reproductions/` scripts or screenshots).
- After implementing a feature and verifying that its tests pass, commit your changes for that feature.
- Commit only your own changes; leave unrelated or pre-existing changes untouched unless explicitly asked to
  include them.
- Do not push or tag unless asked.
