# Contributing

Firmhand is an independent fork of Microsoft's Freehand. See the [code of conduct](CODE_OF_CONDUCT.md).

## Before you write code

Open an issue first for anything larger than a small fix, and say what you intend to change. It saves you from
writing something that will not be merged.

Firmhand has one design rule: **minimal for the model, complete for the human.**

- Changes that serve the person at the keyboard (display, sessions, undo, export, providers, installation) are
  welcome.
- Changes that decide something for the model are out of scope: plan mode, todo tools, built-in sub-agents, automatic
  compaction, per-command approval prompts, fixed poll intervals.
- Changes to what the model sees (the system prompt in `src/firmhand/prompt.md`, the tool descriptions, the status
  line, harness notes) change benchmark behaviour. Such a pull request needs benchmark evidence that it helps.

## Pull requests

Install [mlld](README.md#running) on `PATH`. Run lint and tests for the files you changed. For example:

```bash
uv sync --extra dev
uv run pyflakes src tests .github/scripts
uv run pytest -q --real-mlld tests/agent/test_entrypoints.py
```

For a browser change, run the affected test file with `--require-browser`. See [CI](docs/ci.md) for the
parallel core command, browser shards, failure artifacts and the required PR check.

Both suites must pass before merging code changes. In addition:

- Add or update a test for any change in behaviour. Tests run offline against the scripted fake model APIs in
  `tests/`.
- `src/firmhand/runtime/` uses only the standard library and must import on Python 3.9.
- Do not edit [CHANGELOG.md](CHANGELOG.md) in ordinary pull requests; maintainers update it at release time.
- Keep a pull request to one change, and keep open pull requests to 2-3 at a time so reviews stay thorough.
- For visual or interactive changes (CLI/TUI, web UI, desktop, HTML export), attach a before/after screenshot,
  terminal snippet, or short recording in the pull request description.

AI-assisted pull requests are welcome. Please test the change yourself, describe in plain language what changed and
how you verified it, and be ready to follow up on review questions. Run your agent from the repository root so it
loads [AGENTS.md](AGENTS.md), and disclose AI assistance in the pull request template.

## Layout

```
agent/                   canonical mlld agent, providers, tool dispatch and conversation history
src/firmhand/host/       driver.console launches the CLI; stream.py adapts the loop for web, desktop and ACP
src/firmhand/runtime/    shared stdlib session, workspace and transport primitives
src/firmhand/cli.py      utility commands; ui.py rendering; tui.py input and pickers;
                         session.py sessions and first-message context; export.py the HTML export
src/firmhand/control.py  a session driven by a program; server.py and web/ the browser interface on top of it
src/firmhand/mcp.py      MCP client behind `firmhand mcp`
desktop/                 Electron shell around `firmhand web`
src/firmhand/prompt.md   hosted system prompt; agent/prompt.md is the standalone source
src/firmhand/integrations/harbor.py   Harbor adapter for benchmark runs
tests/                   offline tests against scripted fake model APIs
```

The installed CLI and streaming clients use `agent/loop.mld`. See [the agent README](agent/README.md) for
the minimum mlld build. Harbor stages the standalone launcher and packaged mlld project in task
containers, not a second Python runner. Implement agent behavior in mlld, not in the host primitives.

## Reporting bugs

Use the bug template. Include the Firmhand version (`firmhand --version`), the operating system, the provider and
model, and the steps to reproduce. `firmhand sessions export <id>` produces a web page of a session; check it for
secrets before you attach it.

Security problems are not reported in issues: see [SECURITY.md](SECURITY.md).

## Releases

See [the release checklist](docs/releasing.md) for mandatory checks, desktop dependency overrides and platform targets.
