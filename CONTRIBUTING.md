# Contributing

Firmhand is an independent fork of Microsoft's Freehand. See the [code of conduct](CODE_OF_CONDUCT.md).

## Before you write code

Start with [an issue](https://github.com/mlld-lang/firmhand/issues) for every development change, including small
fixes and documentation. Say what should change and how to verify it. For security problems, use the
[private reporting process](SECURITY.md) instead; never post sensitive material to a public issue or board.

Firmhand has one design rule: **minimal for the model, complete for the human.**

- Changes that serve the person at the keyboard (display, sessions, undo, export, providers, installation) are
  welcome.
- Changes that decide something for the model are out of scope: plan mode, todo tools, built-in sub-agents, automatic
  compaction, per-command approval prompts, fixed poll intervals.
- Changes to what the model sees (the system prompt in `src/firmhand/prompt.md`, the tool descriptions, the status
  line, harness notes) change benchmark behaviour. Such a pull request needs benchmark evidence that it helps.

## Tracking work

The **issue** is the durable record. The [project board](https://github.com/orgs/mlld-lang/projects/1) shows
status, milestones group issues, and PRs carry the review. Track the issue, not a second card for its PR.

Every issue **In progress** or **In review** must have a GitHub assignee. Coordinate with the current owner before
taking over an assigned issue. Reassign it when ownership changes. If you can't assign yourself or edit the project,
comment on the issue and ask a maintainer to do it.

1. **Backlog → Ready.** Add the issue to Firmhand. Give it a testable outcome and link dependencies. For
   [native work](docs/native-application-roadmap.md), add `native-application` and the phase milestone when scheduled.
   Move to Ready when someone can start. Use the `blocked` label separately: name the blocker and what will unblock
   it on the issue. Remove the label when resolved.
2. **In progress.** Assign yourself before changing the status. Branch from current `main` (or the parent below).
   Include the issue number in the branch and commits, e.g. `fix/123-session-lock` and `Release the lock (#123)`.
   Post updates at meaningful checkpoints, not per command. Before handing off or shortening working context, record
   what changed and why, branch/PR, verification so far, blockers and the next step. Resume from that issue.
3. **In review.** Link the PR and record verification commands, results and any remaining gaps. Use `Closes #123`
   only on a PR that completes the issue when merged into `main`. Use `Refs #123` for partial work and stacked PRs
   targeting another branch. For dependent PRs, [verify the GitHub stack](#stacking-pull-requests) and record its
   number and bottom-up PR order on each issue first. Keep draft work In progress.
4. **Done.** After merge to `main`, check acceptance criteria, issue closure and board status. Update dependents.
   If work is dropped, close as not planned with a reason. Close a milestone only after checking its exit criteria.

With a recent GitHub CLI and project write access, for example:

```sh
url=$(gh issue view 123 --json url --jq .url)
gh project item-add 1 --owner mlld-lang --url "$url"  # if not already on the board
gh issue edit 123 --add-assignee @me
gh project item-edit 1 --owner mlld-lang --url "$url" --field Status --value 'In progress'
```

## Breaking down a phase

As the current phase nears completion, plan the next one. Read the design, roadmap, milestone and current
implementation. Check what the previous phase actually delivered, including open work and upstream constraints.

1. **Map the exit criteria to issues.** Reuse existing issues before opening new ones. Aim for one independently
   reviewable PR per issue, with a testable outcome and a way to verify it. Add the issues needed for the phase
   to its milestone and identify work that can run in parallel.
2. **Link dependencies.** Use GitHub's **Blocked by** relationships for actual prerequisites. Revisit deferred
   issues and replace milestone-level placeholders with specific issue links, including upstream blockers where
   possible. Record what will unblock each issue. Remove stale blockers and the `blocked` label when resolved.
3. **Review every open issue with no assignee and no milestone.** Search the whole repository, not just the
   board, the phase's labels or the Ready column. Run this from the repository to include all pages and exclude PRs:

   ```sh
   gh api --paginate 'repos/{owner}/{repo}/issues?state=open&assignee=none&milestone=none&per_page=100' \
     --jq '.[] | select(.pull_request == null) | [.number, .title]'
   ```

   **Add every ready, unblocked issue to the upcoming phase's milestone, even if unrelated to its theme.**
   Judge readiness from the work itself: can someone start now with a clear outcome and verification steps?
   Keep unrelated work in its own issue and PR. If a candidate cannot start, record the blocker or missing
   decision on the issue and leave it unscheduled for the next review.
4. **Update the board.** Follow [Tracking work](#tracking-work) for all phase issues and remaining candidates.
   Mark actionable work **Ready** immediately. Keep blocked or unrefined work in **Backlog** and label actual
   blockers as described above. Apply `native-application` only to native work, not everything in a native milestone.
5. **Check the plan.** Verify that every exit criterion has an issue and every ready candidate has a milestone.
   Update the milestone description with the issue mapping, parallel work and revised effort estimate. Count
   unrelated work in the estimate without turning it into a new architectural exit criterion.

## Stacking pull requests

For dependent changes, keep each PR independently reviewable. Branch B from A and target A in B's PR. Branch C
from B and target B. Independent changes target `main`.

```text
PR A (#41): feature/101-base   → main
PR B (#42): feature/102-child  → feature/101-base
PR C (#43): feature/103-tests  → feature/102-child
```

**Use GitHub’s native stacked pull requests.** Branch bases and cross-links alone do not register a stack.
With a recent GitHub CLI, link existing PRs by **PR number**, bottom to top (A, B, C):

```sh
gh stack link 41 42 43
```

For branches managed with `gh stack`, `gh stack submit` can push and register the stack when authorized.
Verify on GitHub that the stack targets `main` and lists the expected PRs in order. Check the stack view or
query `PullRequest.stack` for its number, base and ordered entries. If linking or verification fails, keep the
issues **In progress**, record the problem and ask a maintainer for help.

- Link the parent and child PRs and state the landing order in each description. Review the diff against the
  immediate parent. Keep changes to a lower layer in its own PR. Run tests at each layer.
- Land **bottom up**: A, then B, then C. Never merge B into A to land the stack. Before merging A, save the exact
  parent tip B is based on (`old_a=$(git rev-parse origin/feature/101-base)` after fetching and verifying that B
  includes it). Keep A until B is retargeted. If A changed during review, update B first; likewise for C when B moves.
- If A's commits are now ancestors of `origin/main`, just retarget B to `main`. After a squash or rebase merge,
  replay **only B's commits** onto the new base. For example, on a clean, owned branch with permission to rewrite:

  ```sh
  git fetch origin
  git switch feature/102-child
  git rebase --onto origin/main "$old_a"  # old_a is the saved A tip
  git push --force-with-lease origin HEAD:feature/102-child
  ```

- Retarget B on GitHub, update its issue link and stack notes, verify the diff contains only B and rerun checks.
  If B was rewritten, restack C on the new B using the saved **old B** tip. Coordinate rewrites with collaborators;
  never force-push someone else's branch. Delete parent branches only once no open PR targets them.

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
- Keep a change, its tests and its documentation together. Split work where reviewers can evaluate a distinct
  outcome on its own, not to meet a target number of open PRs or stack layers.
- For visual or interactive changes (CLI/TUI, web UI, HTML export), attach a before/after screenshot,
  terminal snippet, or short recording in the pull request description.

AI-assisted pull requests are welcome. Please test the change yourself, describe in plain language what changed and
how you verified it, and be ready to follow up on review questions. Run your agent from the repository root so it
loads [AGENTS.md](AGENTS.md), and disclose AI assistance in the pull request template.

## Layout

```
agent/                   canonical mlld agent, providers, tool dispatch and conversation history
src/firmhand/host/       driver.console launches the CLI; stream.py adapts the loop for web and ACP
src/firmhand/runtime/    shared stdlib session, workspace and transport primitives
src/firmhand/cli.py      utility commands; ui.py rendering; tui.py input and pickers;
                         session.py sessions and first-message context; export.py the HTML export
src/firmhand/control.py  a session driven by a program; server.py and web/ the browser interface on top of it
src/firmhand/mcp.py      MCP client behind `firmhand mcp`
src/firmhand/prompt.md   hosted system prompt; agent/prompt.md is the standalone source
src/firmhand/integrations/harbor.py   Harbor adapter for benchmark runs
tests/                   offline tests against scripted fake model APIs
```

The installed CLI and streaming clients use `agent/loop.mld`. See [the agent README](agent/README.md) for
the minimum mlld build. Harbor stages the standalone launcher and packaged mlld project in task
containers, not a second Python runner. Implement agent behavior in mlld, not in the host primitives.
Exercise `agent/governed.mld` through the shipped clients. Do not replace the workspace executor or rewrite
a launcher for handoff tests. Compare the full prepared result with the receipt and next provider input.

## Reporting bugs

Use the bug template. Include the Firmhand version (`firmhand --version`), the operating system, the provider and
model, and the steps to reproduce. `firmhand sessions export <id>` produces a web page of a session; check it for
secrets before you attach it.

Security problems are not reported in issues: see [SECURITY.md](SECURITY.md).

## Releases

See [the release checklist](docs/releasing.md) for mandatory checks and platform targets.
