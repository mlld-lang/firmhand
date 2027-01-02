# Firmhand agent

[Terminal](#terminal) · [Providers](#providers) · [Implementation](#implementation) ·
[Streaming clients](#streaming-clients) · [Direct headless mode](#direct-headless-mode) ·
[Standalone workspace execution](#standalone-workspace-execution)

## Terminal

Use Python 3.10+ and [mlld #762](https://github.com/mlld-lang/mlld/pull/762) as merged (`8b40a74ffd`)
or later. The 2.2.0 version string alone is insufficient: Firmhand requires live stdio, `howto`,
`host_session.author`, `hostModules` and `@http.stream`. Put mlld on PATH or set `FIRMHAND_MLLD_BIN`.
From the repository root:

```sh
uv run firmhand --check
uv run firmhand --chat
uv run firmhand -p "Read README.md and summarize this project."
uv run firmhand --sessions
uv run firmhand --resume SESSION -p "Explain the installation steps."
```

`firmhand "message"` submits a literal first prompt to the TUI. `firmhand check` runs the native agent against
the configured provider in a disposable workspace. It is a live diagnostic, unlike `--check`.

`--check` verifies provider configuration and runs a constant expression through mlld's live protocol
with model authorship and host modules in an isolated temporary directory, without calling a provider.
`-p`, `--chat` and `--tui` use the configured provider and run scripts in the current directory.
Run the launcher from a trusted installation. To work in another folder, invoke it by absolute path from there.

The console and module launchers enter `firmhand.host.driver.console`. Interactive sessions use
`app/launcher.mld` for session transitions and `app/application.mld` for the prompt loop. One-shot prompts go
straight to the same agent driver. The Python host supplies credentials, verified history, file and session locks,
hooks, transport, rendering and immediate cancellation. Only the workspace adapter runs model scripts, in a
separate mlld process without provider credentials. The UI in `firmhand.ui` does not start sessions.

The console, module launchers and `firmhand.cli.main(argv)` use the same session parser. `-c` continues the
latest native session here. `-p -` reads one task from stdin; empty tasks are rejected before opening a session.
`-p TASK --json` projects native display events, not raw provider responses. Use `--history SESSION`
to reconstruct a native conversation, not `trace --verify`, which expects streaming request traces.
The old REPL is a test-only reference in `tests/reference_repl.py` for historical behavior including rewind and
snapshot undo. Its tests do not establish native terminal parity. Add launcher tests under `tests/agent/`.

### Full-screen terminal

```sh
uv run firmhand
uv run firmhand --resume SESSION
```

`uv run firmhand` defaults to `--tui`, which requires a POSIX terminal. It uses the same persistent mlld chat, steering,
login checks and tape as `--chat`. `--resume SESSION` shows the verified history before the first prompt.
Scrollback keeps earlier messages and script descriptions even when a context edit removed them. A marker identifies the
turn that saved each edit. Browsing and quitting does not append a turn, rerun tools or call the model.
The session ID is printed on exit. Input recall is in memory only.

When starting a new chat in a folder with project instructions or skills, the TUI asks once whether to include
those files. The decision is saved under `projects` in `config.json`. Without an explicit yes, headless
runs omit these files and warn on stderr. This setting controls context, not permission to execute scripts.

These TUI commands are local. They never add a prompt or steer a running batch:

- `/quit` (or `/exit`) closes the terminal client. `/resume` opens `/sessions`.
- `/skills` lists available skills. `/mcp` lists configured server names without starting them.
- Unrecognized slash commands remain in the composer for correction instead of being sent to the model.

- `/help` lists the available commands and keys. `/status` shows the model, credential type, context usage,
  activity and session path. `/usage` shows cumulative token counts and cost when known.
- `/copy` copies the latest assistant reply. `/copy 2` copies the previous one. `/copy code` or `/copy code 2`
  copies a fenced code block from that reply, offering a picker if there are several.
- Between prompts, `/export` saves `firmhand-SESSION.html` in the working directory. `/export notes.md` writes
  Markdown instead. Use a new filename; existing files are never overwritten. Both formats include **full tape
  history**, including messages removed from working context, image snapshots, scripts and their visible results.
  Protected results remain withheld. Review the file before sharing it.

Display and input settings take effect immediately and persist in `~/.firmhand/config.json`:

- `/theme` opens the palette picker. `/theme light` and `/theme dark` set a palette. `/theme auto` refreshes
  the background colour and follows terminal appearance reports where supported.
- `/vim` and `/mouse` toggle Vim editing and mouse capture. Both also accept `on` and `off`. In Vim insert
  mode, Esc enters normal mode; press `i` to type again. With mouse capture off, PgUp and PgDn still scroll.
- `/thinking` opens the reasoning summary picker. `/thinking full` displays available provider summaries on
  subsequent replies and when reopening saved history. `titles` (the default) and `off` leave summaries out of
  interactive scrollback. This does not change reasoning effort or add summaries to `/copy` or `/export`.

Between prompts, change the model without starting a new session:

- `/model` or **Alt-P** opens the model picker. Type to filter or enter an unlisted ID. The list comes from saved
  choices, local metadata and bundled model names, not a live availability check. `/model ID` selects directly.
- `/effort` lists reasoning levels for the selected model. `/effort high` selects one directly.
- `/provider` lists the four provider adapters. `/provider anthropic claude-opus-4-8` selects both at once.
  The destination must already be configured or have a standard endpoint and available login or key.
  Confirm a change of provider, endpoint or account before sending existing context. Cancel is the default.

The next prompt starts a fresh driver with the same session, working messages, tool results and cumulative usage.
No model request is made by a picker. Model or account changes omit earlier private reasoning and signatures from
working context, not from the original tape. Effort-only changes retain that context. Local commands cannot steer
an active batch and do not write global defaults.

Between prompts, use these local commands to change conversations:

- `/sessions` lists sessions for this workspace, newest activity first. Choose with ↑/↓ and Enter, or Esc to cancel.
- `/rename Project review` changes the current title without adding a turn. New sessions use the first line of
  the first prompt, clipped to 80 characters. Titles are saved in local session metadata and shown by `--sessions`.
  Older untitled sessions appear by ID. Forks copy the title with a `(branch)` suffix and can be renamed separately.
- `/new` opens a blank chat. It creates a session only when you send the first prompt.
- `/fork` opens an independent copy through the latest completed turn. `/fork 3` copies through turn 3.
  Turn numbers count model responses, including tool batches. Forking never rewinds workspace files.

Switching clears input recall. The same workspace and account checks apply as for `--resume`; an initial
`--allow-account-change` does not apply to another selection. These commands never steer an active batch.

Completed scripts share a summary, for example `Ran 4 mlld scripts · 1–4 · 1 failed: 3`. The latest group lists
script descriptions and durations until a new group starts. **Ctrl-O** toggles the latest list; `/tool 1-4`
toggles a specific group. The activity line names the running script and keeps its name while awaiting the model.

**Alt-O** or `/tool` opens a viewer for the latest script. `/tool 3` opens script 3 without moving scrollback.
Browse with ← and →, scroll with ↑ and ↓ or PgUp and PgDn, copy with `y`, and close with Esc.
Entries show the result returned to the model, including any truncation, not a raw log. Secret results remain
withheld. Resumed sessions use recorded source and results, never the current workspace. The controls are local
and work during a batch without steering it.

Type `/context` to inspect a local snapshot of the working transcript, including harness notes and a preview of
any pending edits. It is not the full provider request. Calls, results, reasoning and images appear as placeholders.
Esc returns to scrollback. Open `/context` again for a new snapshot. This command is local to the TUI: it never
steers a batch or sends a message. In `--chat` and `-p` the same text remains an ordinary prompt.

- Enter sends a message, or steers at the next tool boundary while busy. Up on an empty draft takes back a
  pending message until the agent reads it. Esc then Enter or Ctrl-J inserts a newline.
- `!command` runs in your local shell in the workspace. The command, combined output and exit status go to the
  model with your next prompt, or steer at the next tool boundary while busy. Running it alone does not start a
  model turn. Unsent output is discarded when you leave the chat.
- `!!command` runs locally without sharing the command or output, saving it in the session, or adding it to prompt
  history. Both forms run with your own shell permissions, not in the model sandbox. Esc or Ctrl-C stops the shell
  without sharing partial output or interrupting a running model tool. Ctrl-O shows more output. Start with a
  space to send a literal `!` prompt. Shell shortcuts are TUI-only; `--chat` and `-p` treat them as text.
- Type `/` for local commands, `@` to complete a workspace path, or `?` on an empty draft for shortcuts.
- Ctrl-F searches scrollback. Ctrl-G opens the draft in your editor. Esc stops the current turn while busy.
- Paste multiple lines as one draft in terminals supporting bracketed paste. Up recalls earlier prompts.
- Ctrl-V pastes a clipboard image. Drop an image file or select it from `@` completion to insert an `[Image #N]`
  placeholder. Backspace or Delete removes the whole placeholder. A local image path in a message also attaches
  the file; quote paths with spaces. Up recalls submitted file paths but not clipboard images.
- Attach up to eight PNG, JPEG, GIF or WebP images per message, including when steering. The editor accepts files
  up to 20 MB and resizes large images to fit the configured budget (at most 4 MB each). Submitted snapshots stay
  with the session across resume, forks and provider changes. `--chat` and `-p` treat paths as ordinary text.
- PgUp/PgDn scroll through messages. End returns to the latest message.
- Ctrl-C clears an idle draft or interrupts work. After a failure or interruption, the first unclaimed message
  returns to an empty editor. If you were typing, your draft stays in place. Press Up in an empty editor for
  remaining unsent drafts in order, with their paste and image placeholders. Nothing is sent until you press Enter.
  Ctrl-D at an empty idle prompt quits.

### Line input and interruption

`--chat` reads one prompt per line until EOF (Ctrl-D) or Ctrl-C at the prompt. Blank lines are ignored. It also
accepts `--resume SESSION` and `--allow-account-change`. The launcher prints each answer to stdout after
verifying its final event. With all three streams on a POSIX terminal, it also previews the answer on stderr.
Pipes and redirected output never receive provisional text.
`loop.mld` waits for follow-ups using native `match ask` over live stdio (24-hour idle
limit). This is the only question. The
launcher never answers guard or policy reviews. Ordinary follow-ups send only the new text and context delta.
Edits replace context; restarting uses the tape. A provider error
ends the run. Only credential refresh or changing model settings restarts the driver between prompts.

In an interactive POSIX terminal, **Enter steers**: type a new message while the agent works. A running script
finishes, but remaining calls in that batch are marked not started. If you send a message while the model is
responding, its request finishes before the agent checks for input, so it can skip the entire proposed batch.
Messages arrive in order before the next model request. Steering does not reset the prompt's turn limit.
Piped lines remain separate prompts.

The TUI, line chat and `-p` share the same bounded application drive. A locked console gets one instance;
each submitted prompt gets its own interaction and delivery receipts. A separate owner reader checks the
instance, interaction and submission before the next prompt or successful result. The private event stream
uses `kind`; `-p --json` keeps its schema 1 `type` records and `done` / `replied` result names. Streaming
deltas are previews, not confirmation. Neither replay nor opening a saved session submits a prompt.

If a send was uncertain, check the session before deciding whether to send again. Unsent inputs return to
the terminal editor as drafts, with verified image snapshots. Press Enter to submit a reviewed draft. The
console never silently retries a draft on resume.

Ctrl-C during a request or tool stops work. Interactive `--chat` prompts again if a checkpoint exists; enter a
new message to continue or Ctrl-D to exit with status 130. `-p` and piped chat exit immediately with status 130
without consuming another prompt. An interrupted script may already have changed files.
Inspect the workspace before continuing. During a tool batch, Ctrl-C checkpoints results already returned, marks
an in-flight call interrupted and lists later calls as not started. `--resume` sends these outcomes alongside your
next prompt; it never retries the batch. Interrupting a model request before any reply leaves the previous
checkpoint unchanged.

If the launcher is killed mid-batch, `--resume` reconstructs it from native tape events before accepting a new
prompt. A recorded dispatch without a result has an **unknown outcome**: the script might still be running.
Check the workspace and running processes before resuming. A call with no dispatch is marked not started.
`--history` and `--fork` see only completed checkpoints until `--resume` saves the recovered turn. A session
that stopped before its first reply or batch record has no turn to recover.

## Providers

Run `uv run firmhand` to set up a missing login. Between prompts:

- `/login` offers ChatGPT browser sign-in (including another account), API keys, a local Chat Completions server,
  and the official Copilot SDK. Pick a service to set the default. Enter keys only in the masked field.
- `/accounts` selects a saved ChatGPT account or connection. Changing the default does not authorize sending
  existing conversation history to another account: confirm that transfer separately before the next prompt.
- `/logout` asks which credential to remove and requires confirmation. Environment variables are not removed.

Firmhand uses `~/.firmhand` for settings, sign-ins, saved keys, project trust and sessions. `FIRMHAND_HOME`
overrides that whole directory. All clients using the same home share the active account and refresh lock.
**Do not copy auth.json**: refresh tokens rotate. The default is ChatGPT with no automatic API-key fallback.

Only sessions with mlld history tapes can be resumed by this launcher. Older Python sessions are left alone.
Nothing is automatically copied from `~/.firmhand-next`. To inspect a previous tape offline, run
`FIRMHAND_HOME="$HOME/.firmhand-next" firmhand --history SESSION`.

From the CLI, `uv run firmhand login`, `uv run firmhand login openai --default`, `uv run firmhand status` and
`uv run firmhand logout openai` manage the same credentials. `--default` sets the provider for new sessions.
Use `login --help` for supported presets. Vertex AI's Google Cloud authentication is not supported by the mlld
transport. `--check`, `--chat` and `-p` never open interactive setup.

To configure a connection manually in `~/.firmhand/config.json`, choose **one** of these examples and set a
`model` available to that account:

```json
{"provider": "openai-responses", "auth": "api_key", "api_key_env": "OPENAI_API_KEY", "model": "gpt-5"}
```

```json
{"provider": "openai-chat", "api_base": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY",
 "model": "openai/gpt-5"}
```

```json
{"provider": "anthropic", "api_key_env": "ANTHROPIC_API_KEY", "model": "claude-sonnet-4-6"}
```

```json
{"provider": "copilot", "model": "gpt-5"}
```

`api_key_env` names a variable, **not the key**. The launcher checks the environment and then Firmhand's original
credential store. HTTP destinations require HTTPS except `localhost` and `127.0.0.1`. A compatible local server can
use `openai-chat`, `"auth": "none"` and an `api_base` such as `http://127.0.0.1:8080/v1`. For Gemini, use
`openai-chat`, `https://generativelanguage.googleapis.com/v1beta/openai` and `GEMINI_API_KEY`. Use `stream: false`
for providers returning a JSON response. ChatGPT subscriptions always request SSE. `--check` validates local
configuration, not provider access. Copilot requires Python 3.11+, the `copilot` extra and the original SDK sign-in
(`uv run --extra copilot firmhand login copilot`, then `uv run --extra copilot firmhand`). Its SDK handles auth
and organization policy, not tool execution. It does not use a custom endpoint or an API key.

Use `--provider`, `--model` and `--effort` with the TUI, `--chat` or `-p`. For example:

    uv run firmhand --model gpt-6.1-sol --effort high
    uv run firmhand --resume SESSION --provider anthropic --model claude-opus-4-8 --allow-account-change

The terminal and headless CLI keep the editable transcript in Responses item format. Checkpoints remember
the model and effort, not credentials or endpoints. Resume with the same connection (repeat `--provider` if it
was an override) to restore those choices.
Changing provider, endpoint, gateway account or credential requires `--allow-account-change` for that resume only.
The gateway check uses the first matching account prefix for the selected model, not the whole account map.
Older gateway checkpoints need confirmation once because their tags did not include the account.
The new connection uses its own model defaults unless overridden. A saved session cannot redirect credentials.

### Which settings apply to terminal and headless sessions?

The launcher reads the connection from the current Firmhand home. Command-line options override the selection
for this invocation. An explicit `--provider` bypasses gateway routing. When changing `--api-base`, supply
`--api-key-env` explicitly for a keyed custom endpoint. `--check` verifies local setup, not model access.

`FIRMHAND_MLLD_BIN` or `PATH` selects the executable. The host pins the workspace box on and passes a core
set of environment variables to the script process. Editing the session's `mlld_bin`, `mlld_box` or
`shell_environment_policy` does not override those choices. These are not universal defaults: see the
[security guide](../docs/security.md) for other clients and the standalone launcher.

## Implementation

- `app/launcher.mld` owns the interactive session loop above the prompt and agent loops. A single
  `hosted-launcher.mld` request binds `open`, `drive` and `close` for the lifetime of `--tui` or `--chat`.
  The launcher sees operation names, status codes and flags, never account details, session paths, input
  or error bodies. Each driver releases its lock before reporting an outcome. A reconnect consumes an
  already submitted message once; recovery requires new input. Only a failed first request without a
  committed turn can reuse the initial context. A switch closes the old editor before opening or forking
  another session and clears the initial account override. One-shot `-p` uses the same driver directly.
- `app/application.mld` runs the TUI and `--chat` prompt loop. `hosted-application.mld` binds `receive`, `render`
  and `execute` to `@firmhand/terminal` for one live, untaped request per chat. It sees turn flags, entry
  kinds and recognized local command names, never draft text, shell results, replies or command arguments.
  Each `receive` after a submission acknowledges the handoff before the host can start the model turn.
  While mlld waits there, the main thread runs the separate agent and remains available for SIGINT.
  In the TUI the editor alone reads the terminal. In `--chat` the host reads one literal line at a time;
  the application skips blanks without reprinting the answer. Line chat exposes no local command effects.
  One-shot `-p` bypasses the application. Failed acknowledgements stop the application without retrying effects.
  The following planners remain isolated `noEffects` calls: mlld exposes request-scoped host callbacks
  on `execute`, not on `call`. A broken local command import must not stop ordinary input.
- `app/input.mld` routes submitted editor input from its shape and a recognized command name, not raw drafts,
  credential arguments or shell contents. It decides login restrictions, shell sharing and recall eligibility.
  A separate pure call in the pinned controller interpreter keeps ordinary prompts independent of a failed
  local command module. Editing, paste expansion and attachment handling stay in the terminal.
- `app/lifecycle.mld` builds the terminal state machine before the editor starts. It gates input during
  resume, local dialogs and session switches, and defines when the editor can signal an interrupt or share
  shell output. The host applies the transitions under the inbox lock, not through an RPC on the signal path.
  Recovery invalidates unfinished submissions and shell jobs from the failed turn. A draft still being
  prepared stays editable; late shell output stays local. Each new chat starts with a fresh terminal.
- `app/inbox.mld` defines which entries start a prompt, wait for one, steer at a tool boundary, can be
  reclaimed, or are returned or dropped on interruption. The terminal loads the table once before reading the first
  prompt. Both threads can then claim entries atomically without waiting for mlld under a queue lock. The
  prompt reader holds shared shell output only for the current chat; it never opens a model turn by itself.
- `app/stream.mld` specializes the same lifecycle for the web and ACP controllers. They cache the
  pure table per client type. Web accepts steering and separate follow-up turns; ACP rejects a second prompt.
  Live WebSocket receipts and boundary delivery carry the local draft ID, never sent to the provider. A failed
  or stopped turn drains the transport inbox and returns unclaimed drafts with their images. The host reserves
  the session while applying settings in the planned order, without holding the inbox lock during conversion.
- `app/controller.mld` dispatches terminal events in a separate, credential-free interpreter. `navigation.mld`
  plans session changes. `targets.mld` selects the model, provider and effort menus from displayable catalog data.
  `preferences.mld` plans display and input changes, including toggles and their persistent values.
  `local.mld` checks informational commands, selects replies and scripts by index, validates displayed group
  ranges and gates exports without receiving reply bodies, scripts, outputs or destination paths. Python
  renders the picker and applies the returned action. The launcher retains
  session locks, disk writes, account checks and transfer confirmation. Failed commands never become prompts.
- `hosted-agent.mld`, `agent.mld` and `workspace.mld` share `loop.mld`, which owns the live conversation and
  decides which calls to dispatch and whether to continue. Only `workspace.mld` registers a native tool with
  the mlld harness.
- All hosted clients bind `@firmhand/driver` to the `hosted-agent.mld` execute
  request only. `request(action)`, `retry(action)`, `pause(seconds)`, `repair(reason)`, `sdk_request(body)`,
  `open_batch(wire)`, `workspace(intent)`, `save_result(packet)`, `turn_facts(turn)` and `commit(plan)` use `host:call`
  and `host:result` with untrusted results. The host accepts SDK calls only on a Copilot connection.
  One-shot UI requests cannot pause, repair context or dispatch tools.
  Workspace scripts run in a separate process without these bindings.
  An interpreter rejecting `hostModules` stops the execution. The host never replays it to switch protocols.
- `settings.mld` restores model choices and reconciles reasoning effort on startup, switches and resume. Explicit
  levels must be supported; saved or configured levels use the nearest offered level, preferring higher on ties.
  Terminal, web and ACP use the same resolver for provider defaults, gateway protocols, model options and
  context limits. A picker resolves its whole list against the target service of each model, not the active
  adapter. The browser previews effort changes using the same ranking. The host binds an allowed protocol
  to its configured endpoint and supplies only hostnames and source labels in place of URLs and request
  extensions. Credentials and sandbox configuration stay outside the selection calls.
- `providers/transport.mld` handles HTTP requests with host-scoped key injection. `providers/completion.mld`
  selects the request builder and reply reader for each HTTP provider. `providers/chat.mld` and
  `providers/chat_options.mld` handle Chat Completions, tool-call fragments, reasoning controls and vendor
  signatures. `providers/anthropic.mld` handles Messages, signed thinking, tool blocks and prompt caching.
  `providers/copilot.mld` builds the history events for the official SDK, joins reply chunks, deduplicates tool
  requests echoed on continuation chunks and translates finish reasons and usage.
  The host checks the account and organization policy, owns the disposable SDK session and withholds filtered
  output and private event fields before returning the chunks.
- `response.mld` rejects a whole batch with missing, invalid or duplicate call IDs before any tool runs.
  Chat Completions fills missing or blank IDs first, reserving every explicit ID in the response. IDs can
  repeat across responses, and distinct IDs in a batch can run identical scripts.
- `providers/openai.mld` builds Responses requests using the tool schema in `tools.mld`, calls the Responses API with a
  host-scoped secret, assembles SSE events, and extracts transcript items, answer text and tool calls.
- `providers/sse.mld` handles incremental events for ChatGPT subscriptions, Responses, Chat Completions and
  Anthropic Messages with `@http.stream`. Chat reads through `[DONE]` or clean EOF
  for trailing usage. Messages assembles signed thinking, text and tool input one block at a time. It requires
  a stop reason and `message_stop` before dispatch. All interactive hosts receive `display` events. Answer
  deltas appear immediately, before a possible late refusal. Tool arguments and signatures never appear in
  these events. The TUI renders live Markdown inline with the transcript, but only accepted text enters
  scrollback, search and copy. Retry, cancellation and refusal clear the preview. `stream_idle_timeout_ms` defaults to
  300000. The 5 MiB response cap still applies. `stream: false` reads a buffered reply from the same HTTP
  handle. A failed open never falls through to another transport.
- `response.mld` plans the batch for every provider, including empty retries, commentary, final replies and journal
  entries. A refusal stops the turn before dispatch. Only accounting, checkpoint metadata and a discarded block count
  enter the refusal checkpoint, never provisional text or raw refusal details. Duplicate tool call IDs within one
  response reject the entire batch before dispatch and produce a correction note instead of unpaired calls.
  Identical scripts with distinct IDs and repeated batches (including their IDs) in later responses are valid.
- `retry.mld` parses `Retry-After` (seconds or HTTP date) and calculates the next delay and retry counters.
  Providers classify errors. The shared loop emits a `retry` event with the delay and sanitized status for the TUI.
- `tools.mld` parses strict JSON and checks the tool name, source and timeout. A rejected call gets an error result
  in its original position without starting a workspace script.
- `results.mld` truncates the visible output by Unicode code point and adds status and labels. It builds the
  transcript item, failure flag and corresponding tape record for each completed, rejected, skipped or interrupted
  call. Both launchers do this in the running agent. The hosted runner withholds protected output before
  returning execution facts and supplies only bounded windows of large logs.
- `usage.mld` tracks tokens, cumulative cost and model latency, and builds each model-call journal entry.
  The host supplies the saved cost and latency when starting or refreshing the driver, timestamps journal entries
  and persists them locally. Tape checkpoints keep only per-call tokens, token totals and the unrounded call cost.
- `transcript.mld` constructs user items for live, recorded and replayed submissions. It plans turn transitions,
  builds developer messages and chooses between incremental updates and replacements for the live loop and tape.
- `edits.mld` merges the unsaved tail, estimates edited context size, distinguishes viewing images from rewriting
  messages, and plans missing result repairs on resume. It decides when to capture, extend or clear the rollback
  buffer and when the tape still needs a replacement after the provider accepts an edit. The host keeps the buffer
  local, passes only flags to the transition planner, and blocks fallback transfers between accounts. It also validates
  the file, masks withheld results before the merge, inspects image headers and freezes image paths on disk.
- `titles.mld` names a session from its original first prompt, before shared context is added. It clips local
  renames and branch titles by Unicode code point, reserving room for a single branch suffix.
- `history.mld` prepares the state for resuming or branching a session. It restores usage counters, separates
  any unsaved tool batch from the editable prefix, and tells the terminal the last completed turn it can fork.
  A branch gets its own title and counters through the chosen turn, with cost rounded after summing. It references
  the original tape key, even when branching from another branch.
  Python checks the workspace, lock, account and saved turn before applying a resume or writing a repair.
- `recording.mld` constructs user, assistant, tool and checkpoint records for `history.mld` to replay.
  The history adapter withholds protected values before calling the packaged module with `noEffects` in the
  credential-free history process. Only the host writes the returned batch, in one `tape:record` operation.
- The host driver mirrors the transcript to disk, records the journal and handles OAuth, images and workspace execution.
  The trusted driver and workspace use separate live processes. Only the driver gets the access credential.
  In the terminal and headless CLI, the tool process uses the workspace box and core environment. This is not isolation
  from all files readable by your account. The driver requests no run tape.

The hosted runner uses live `process` to stream output while a script runs. Native `@mlld/run` can return
ordered effects including stderr and output before errors, but only at completion on the minimum build. Its
redacted view can also withhold timeout status. See the
[production switch requirements](../docs/native-application-roadmap.md#requirements-for-the-production-switch).
Never replay a script for missing diagnostics: it may already have changed files.

All hosted clients use `Project.execute` in `host/workspace.py`. In an mlld project, the normal write gate
and the workspace script share a file-backed policy session, even when resuming through a different client.
The host closes its handle before a model-authored launch and reopens it to record the result labels.
mlld writes native run records under the project’s `.llm/tapes/firmhand/`; these may contain commands and
outputs. Keep them private and preserve them for resumes and forks. A project resume requires a verified
conversation binding and its policy runs. Older classification-only records, private deltas and unbound
project histories cannot establish that lineage. Firmhand refuses them without importing records or starting
a fresh policy session. Restore the original matching stores from backup or start a separate conversation.
A missing or invalid policy tape or a failed result recording stops the batch;
an unsupported launcher is never retried as human-authored. Outside projects the host normally skips the project gate.

`transcript.json` is editable working context, not a deletion mechanism. A separate, credential-free mlld process
records the session under `.llm/tapes/history/` in the session directory, never the workspace. It records the initial
user message, accepted assistant items, calls and results, and a `firmhand.context` checkpoint with usage and notes
for each completed turn. The assistant and its first checkpoint are written atomically.
Before tool execution, `firmhand.batch` saves the turn, ordered call IDs, account
fingerprint and usage. Each non-skipped slot saves a private `firmhand.attempt` event alongside its `tool_call`
with a fresh ID, session, turn, slot number and provider call ID. This is intent, not evidence of a start or effect.
The result and its matching `firmhand.receipt` are written together. Both hosts require the matching acknowledgement
before advancing. A lost reply stops the batch without retry, even if the write succeeded. Neither event is a
provider message. An edit adds a replacement checkpoint instead of rewriting prior events. For an image attachment,
`firmhand.images` records the snapshot references atomically with the user message. The bytes stay in the session
image directory, not in the tape or journal. Refused output is not recorded. Tool results marked secret are withheld
from the tape, transcript, terminal and subsequent requests.
The tape is local and unsigned by default; treat it as private, untrusted data. Keep the entire session together.
This tape is independent of workspace policy checks. A history write failure stops the run.

On resume, both hosts read the verified tape in slot order after the last completed checkpoint. New batches mark
`attempts: true`. For older unmarked batches, any recorded attempt or pending receipt also requires paired evidence.
Only legacy histories without those bindings use ordered calls and outcomes alone. An explicit interruption or
redirection can skip a slot without intent. Missing or conflicting bindings stop recovery; a provider ID or matching
script alone cannot identify a result.

A saved result counts even if its acknowledgement was lost. An intent without an outcome stays unknown; unreached
slots are not started. Neither host reruns a tool or adds a receipt. Before recording new input, the authorized
writer saves the repaired context, original usage and the length of the recovered transcript tail. If that save
loses its reply too, the next writer can restore the same editing boundary and count recorded calls without a
second repair. Inspecting history does not commit a repair.

To recover the working context as of a completed turn, use the session directory name from
`~/.firmhand/sessions/` (omit `--turn` for the last completed turn):

```sh
uv run firmhand --history SESSION --turn 1 > recovered.json
```

This is offline. `history.mld` reads the native tape and returns `{turn, items}` without loading or modifying
`transcript.json`, using login credentials, calling a model or rerunning tools. Only turns with a completed
checkpoint can be recovered. To see something removed by an edit, select a turn from before that edit.

To continue from an earlier turn, fork the conversation offline. The command prints a new session ID:

```sh
uv run firmhand --fork SESSION --turn 3
uv run firmhand --resume NEW_SESSION -p "Try another approach."
```

Omit `--turn` to fork the latest checkpoint. `history.mld` uses native tape `.fork()` to copy the prefix,
including earlier turns and edits. If that prefix contains private input receipts, the branch starts instead
with the selected context and its referenced images. Earlier turns remain available in the original session;
unsent drafts are not copied. The new session starts with the usage through that turn, a fresh cache ID,
and a separate transcript. It keeps the original working directory, image snapshots and workspace policy ancestry.
The policy history, unlike the conversation, is **not** rolled back. The original session remains usable.

**TODO:** Revisit workspace snapshots and file restoration in a future release. For now, rewind is conversation-only.
It leaves workspace files untouched, even when they differ from what the earlier conversation describes.

Each hosted turn opens a batch containing usage, model output and ordered call IDs. Drivers acknowledge
`open_batch` with the turn number before dispatch or checkpointing. For tools,
`loop.mld` includes the assistant and pending checkpoint together. The host verifies them against the batch,
fills in the local account tag and any redacted snapshot, and records both before the first dispatch. A refusal
has only a context checkpoint, with no assistant record. `dispatch.mld` calls `workspace` with slot zero to check for
steering and interruption, then sends one validated script, validation error or skip reason per numbered slot.
The host checks turn, sequence number and call ID before executing. `workspace` returns execution facts;
the shared mlld dispatch loop builds the transcript item, UI event and tape record. `save_result` persists that
slot and returns steering and interruption flags. Until that save succeeds the host rejects further dispatches
and commits. Neither script text nor tool output travels through chat input. Every accepted turn, even a
tool-free final answer, calls `turn_facts(turn)` once after all slots have returned. The host checks for edits
and returns only edit flags, notices, status counters and interruption state. The running agent uses `turn.mld`
to plan the final records, context update and next action. `commit(plan)` validates the records, fills in the
account tag and any redacted replacement and rollback snapshots, then saves before acknowledging the turn. For a
continuation, the callback returns a context delta or replacement and any steering. For a chat follow-up, the
host sends the context update separately with the next message so it can include edits made while waiting.

For Anthropic tool batches, `keepalive.mld` plans and bills refreshes of a live five-minute cache.
Terminal and standalone keep the request in the interpreter and run `warm.mld` alongside the tool.
Streaming hosts keep the request in memory, recheck the account at each timer tick that triggers a read,
and use the same mlld policy and billing for native HTTP and SDK requests. `hosted-refresh.mld` runs without
callbacks or reply reducers under the tool deadline. The workspace never receives the request.
Only a non-streaming `max_tokens: 0` copy goes back to the original endpoint.
`cache_keepalive_s` defaults to 240 seconds from request start (0 or null disables it);
`cache_keepalive_max` caps reads per command. Paid refreshes count toward session usage and `max_cost_usd`,
not turns or context size. Refreshes stop on expiry, failure, a partial hit or exhausted savings. The tool has
its own timeout; an in-flight native refresh has a separate one-second timeout. The result checkpoint includes
refresh costs, and `log/journal.jsonl` gets a `cache_keepalive` entry with no request or response content.

mlld validation warns about conditional state writes here. The bridge handles untrusted data, not trusted assertions.

The launcher prints the session ID on stderr. `firmhand sessions` and `firmhand --sessions` (JSON) read the same
local metadata in `~/.firmhand/sessions` without a login or conversation text, newest first. Use
`firmhand sessions --all` to include other folders, `firmhand sessions export ID` for the full tape history, or
`firmhand sessions rm ID` to delete an mlld session. Run `--resume SESSION -p "..."` from the original directory to
continue the latest completed turn. Resume verifies the tape, restores context (even without `transcript.json`),
accepts edits to the working copy, and keeps the same cache ID, cumulative usage and turn numbering. It does not
rerun tools or restore files. Keep the session metadata and image snapshots alongside the tape.

If the active provider account differs from the last completed turn, resume stops before sending any context.
To intentionally share this conversation with the active account, use:

```sh
uv run firmhand --resume SESSION --allow-account-change -p "Continue."
```

The override applies to this invocation only. Each completed turn records a tape-specific fingerprint of the
account, not the login identifier or credentials. A fork checks the account at its selected turn. Older sessions
without a fingerprint need the flag once, until a turn completes. A login change during a run cannot be authorized
with this flag. Offline history, listing and forking still need no login.

A session's `config.json` can set `max_turns` to limit completed model turns per prompt and `max_cost_usd` to
stop further requests once cumulative recorded spend reaches the cap. Failed attempts do not consume a turn.
Cost is checked between requests, not predicted in advance. A configured `post_turn` hook runs once per user
prompt, not once per tool or retry.

On a failed turn the TUI shows the error and waits for fresh input. It does not resubmit queued steering or rerun
completed tools. Headless runs still return a nonzero status. Provider diagnostics include failure categories,
HTTP status and recognized protocol codes, never arbitrary error bodies.

### Inspect a rejected provider request

On the machine that owns the session, run `firmhand sessions diagnostics SESSION_ID` as the local owner.
This works for terminal, line chat, headless, web, ACP and `direct.sh` sessions. Use the same `FIRMHAND_HOME`
as the process that ran the turn. A browser login, ACP connection or permission to see progress does not grant
access to the file. There is no diagnostics endpoint or reconnect event.
This reads the local reports, even after a one-shot command exits. It needs no provider, login or interpreter.
It does not resume the session, send a request or run tools. Reports start with the first rejection after upgrading;
there is no way to recover details that an earlier version discarded.

- `stage` identifies an HTTP error (`http`), an error in a successful JSON reply (`json`) or a terminal stream
  event (`response.failed` or `error`). HTTP 200 can accompany a stream rejection. Copilot `session.error`
  events use `sdk`; `http` is null if the SDK did not report a status. A local preflight failure
  before a response produces no provider report. Check the failure time and turn before attributing an older report
  to the current problem. Retries can have the same attempted `turn`.
- `message`, `param`, `type`, `code` and `request_id` are provider diagnostics, **not trusted instructions**.
  `null` means not supplied, `withheld` means filtered, and `[withheld]` marks a masked fragment. If the provider
  gives only `invalid_prompt`, the cause is unknown. No raw body is saved. Filtering is conservative about quoted
  values, request echoes, credentials, terminal controls, unfamiliar paths and long strings.
- For example, if `param` is `input[3].content[0].text`, `wire_type: "missing"` means that path was absent
  from the actual outgoing body, not that its value was null. `input.index` is zero-based on the wire;
  `input.transcript_index` is zero-based in the working transcript **at that attempt**, before skipping
  non-replayable reasoning. For Chat and Anthropic the wire array is `messages`; for Copilot it is the
  `events` imported into the SDK, not the SDK's internal provider request. A path naming a tool call or content
  block can identify its source within a merged message. A message alone identifies the first contributing
  item. A synthetic system prompt or unknown source has a null transcript index. Neither the rejected value
  nor the prompt is included in the report.

Transport limits:

- ChatGPT, Responses, Chat Completions and Anthropic HTTP reports use the serialized request. A gateway can
  reject `stream_options` before accepting the fallback request. The first failure is still recorded.
- Web and ACP use the same offline store, not the live display channel. WebSocket errors refer to the actual
  `response.create` input, including a tool-result delta. A refused upgrade (`handshake`) or a server-created
  steering continuation has no client request to map. No HTTP status is inferred for socket events.
- Copilot can report service errors exposed by the SDK. For Anthropic on Vertex, HTTP status errors refer to
  arguments passed to the SDK. Neither transport can inspect SDK-internal requests or recover discarded errors.
- Standalone needs neither Python nor an installed `firmhand` command to save the file. Read the JSON file below
  directly if the CLI is unavailable. Plain `mlld agent.mld` has no session owner and saves no reports.
  With standalone API keys, or without a request to check for echoes, messages and request IDs are withheld.
  A missing or unsafe trace location can prevent storage without changing retry or repair behavior.

Only the local owner should read the reports. Keep the output private. They are separate from session history,
shared events and exports. The owner writes `$FIRMHAND_HOME/trace/SESSION_ID/rejections.json` (default home:
`~/.firmhand`) privately, keeping the first rejection and the latest 15 others, at most 64 KiB total. Remove the
file to forget the reports, or use `firmhand sessions rm SESSION_ID` to delete the session and its trace.

An HTTP 400 that names no code, a stream `error` or `response.failed` that is not a permanent verdict, and a
stream cut before its end cannot be explained by the report, so for terminal, line chat and headless sessions
the owner also keeps the request itself, in `$FIRMHAND_HOME/trace/SESSION_ID/rejected/`:

- `<first 16 hex of sha256>.json` is the JSON request body the adapter sent, as serialized by the adapter. Its
  report entry (`request_sha256`, `request_store`) and its `log/provider-failures.jsonl` lines (`request`)
  carry only the hash and this path. Identical retries share one file.
- `<same prefix>.meta.json` has the hash, the turn, the first and last time, how many times that body was
  rejected and the `Content-Type` and `session_id` request headers. No other header is kept: credentials are
  added outside the adapter and never reach the store, and a body that contains the credential is not kept.
  For ChatGPT requests `sent` adds the URL, the names of the headers the adapter set (the interpreter adds
  its own, which the adapter cannot see), the body's size in bytes, and for a stream how many events were read
  and the names of the last three.
- `accepted-after-<same prefix>.json` is the first request the provider accepted after that rejection, in the
  same or a later run of the session. Only that one is kept.
- `error-<first 16 hex of sha256>.json` is the provider's own error (its `code`, `type`, `message` and
  `param`, with the event's name and sequence number), kept whenever the report had to write `withheld` and for
  every stream error. It is cut at 16 KiB, the ten most recent distinct ones are kept, and one that contains
  the credential is not. The report entry (`error_sha256`, `error_store`) and the failure log line (`error`)
  carry only the hash and path. Treat the text as untrusted, and do not share it.

The store holds the five most recent distinct rejected bodies of a session, each at most 32 MiB, in owner-only
files. These are full request bodies, with the prompt and the conversation: compare them locally, for example
with `diff <(jq -S . REJECTED) <(jq -S . ACCEPTED)`, and do not share them. Delete the `rejected` folder to
forget them; `firmhand sessions rm SESSION_ID` removes it with the rest of the trace. Web, ACP, Copilot SDK and
`direct.sh` sessions do not keep request bodies.

### Retry and recovery

A completed reply without text or calls
gets up to two retries, counting usage but not adding blank messages. Refusals and interrupted streams stop immediately.
Before a ChatGPT request enters the five-minute expiry margin, or on HTTP 401 or an explicit invalid/expired
access token code on HTTP 400, mlld can request one credential refresh per prompt. The subscription endpoint
answers a lapsed token with a bare HTTP 400 (`Bad Request`, no code, type or param), so that exact reply
renews the login once per run of failures and resends the request; if it still fails it is retried as any
code-less 400. Other 400s do not rotate credentials. The host checks for an account change, reuses an
already rotated login or refreshes it, and starts a fresh driver with the saved transcript, token totals and
retry counters.
This does not rerun completed tools. There is no automatic compaction.

Each submission, merge, repair and accepted reply carries its own edit transition. Accepting a reply clears
the rollback buffer, but does not consume a replacement still due on tape. Hosted merge and repair run in the
uncredentialed history interpreter. Only the repaired context, not the fallback buffer, goes to the live loop.

Only an explicit history rejection, indexed message schema error or mismatched tool history can trigger a
rollback. A generic HTTP 400 leaves the edit pending. On restart, the terminal and standalone launchers use
the saved draft boundary and transcript hash to recover the edit without resending the failed submission.
When an edit is rejected, mlld can retry with the unedited context, keeping completed calls, results and new input.
A checkpoint containing an unconfirmed edit also saves its redacted
fallback for same-account recovery. Transferring a session never sends that hidden fallback to a different account.
Image validation failures can replace image parts with rejection markers in working context. Original snapshot
references remain on tape. An HTTP 400 explicitly rejecting replayed reasoning or a thinking signature can
remove earlier reasoning items, leaving tool signatures and results intact. A request signature or reasoning
setting error does not trigger that repair. Repairs retry only a changed request and keep raw provider errors
out of model history. A successful retry checkpoints the repaired context.

Transient network and 5xx failures allow `request_max_retries` (default 4); HTTP 408/409, temporary rate limits
and explicit transient stream errors allow `stream_max_retries` (default 12). These counters apply to one model
request. An unclassified 429 needs `Retry-After` to qualify.
A stream that ends before the provider finishes the response, and a stream failure that carries no recognized
code, are also stream retries: nothing from such a response is dispatched, so the same request is sent again.
A finished response with an unusable tool call is not retried. In the terminal, line chat, headless and
standalone runs, an HTTP 400 with no recognized code and no applicable repair is a stream retry too: identical
requests have succeeded moments later. A 400 or stream error with a recognized code, such as `invalid_prompt`,
still stops at once. Web and ACP keep their own handling of HTTP 400. These three failures say nothing about
the request, which has been accepted unchanged later, so they share their own limit, `rejection_max_retries`
(default 22, about fifteen minutes of waiting on the same backoff), while a recognized transient stream error
keeps `stream_max_retries`. Every attempt is the same request under the session's own cache key. The stop
message says where the rejected request was saved.
Subscription exhaustion, quota and context errors are terminal even with retry advice. Without server advice,
waits start at 0.2 seconds and double with ±10% jitter up to 60 seconds, about five minutes for the default 12
stream retries. Server advice is honored even above that cap. `retry_budget_s` optionally caps cumulative waits
for that request, and one request never waits an hour. Ctrl-C cancels a wait. Failed attempts do not add
transcript items, turns or token charges.

### Provider failure log

Every failed provider attempt in a terminal, line chat, headless, web or ACP session adds one JSON line to
`log/provider-failures.jsonl` in the session directory, created for the owner only (mode 0600). A line has an
`id`, a `timestamp`, the `turn`, the `attempt` within this request, the `stage` (`http`, `stream` or
`transport`), the `http` status and allowlisted `code` if any, and `next`: `retry` (with `layer`, `retry`,
`limit` and `wait_s`), `repair`, or `stop` (with `attempts`, `waited_s` and `outcome: "stopped"`). A request
that succeeds after failures adds a closing line with `next: "recovered"`, `outcome: "recovered"`, `attempts`
and `waited_s`. The log never holds credentials, request bodies, prompt text, provider messages or request
IDs. When the private diagnostics store above saved a report for the attempt, the line's `report` names that
store and turn instead, and when a rejected request was kept, `request` gives its hash and place there.

The same fields, without `report` and `request`, go to the interfaces as one `provider_failure` event per
line, with a `log` reference (`path` within the session and the line's `id`). The terminal prints a notice,
`--json` output and the web event stream carry the event, and the final error says how many attempts were
made, over how long, and where the log is. ACP clients get the existing retry notice and that final error.
None of this is added to the transcript or sent to the model. `direct.sh` and plain `mlld agent.mld` apply the
same retries but have no session owner to write the log or show the event.

Run `uv run pytest -q --real-mlld tests/agent` with mlld installed. Tests compare requests, replies and tool arguments
against Python reference behavior using loopback fake providers and a mocked Copilot bridge.


### Streaming clients

Web and ACP enter `loop.mld` through `host.stream.StreamingClient`. Sessions use the same private
conversation tape as the console and standalone launcher. `session-view.mld` converts between canonical tape
items and provider-shaped editing views. An unchanged `transcript.json` can be reused when its digest matches
the checkpoint; a missing file is reconstructed from the tape. Rewinds and shared shell context update the
current checkpoint without spending a turn. Earlier events remain on the private tape, not in the next request.
A browser branch seeds a new tape with the selected prefix and its matching rollback boundary. Even when the
whole transcript is selected, it needs its own checkpoint. Account tags use the same tape key as the parent.
The human journal and file snapshots are separate from model context. Older streaming sessions without a tape
are adopted on their next completed response; adoption does not invent events for earlier turns.

`edits.mld` merges changes to the working transcript and selects when to capture or retain a rollback buffer.
The host stores the unedited prefix and completed batch in `.state/transcript.last_good.json`, extending it with
new submissions until the provider accepts the edit. Rejection after a restart restores those results and messages
without replaying tools. On restart, a changed working file goes through the same merger as a live edit,
including for a bare array of items. Branch and rewind locate the selected message in both copies before
changing either one. Only matching positions and counts go to the cut planner; the rollback buffer is not
part of the streaming exchange.

Web and ACP pin the provider, endpoint, gateway account and sign-in to a session-scoped
fingerprint. A changed destination (including a replaced API key), or an older conversation without a pin,
requires confirmation before the next submission. The web composer keeps a cancelled draft; ACP uses
`session/request_permission` with one-time choices. Approval is bound to the destination and working file,
checked again under the session lock. Only the current transcript transfers, never the rollback copy.
Journal-based titles and suggestions cannot follow a transfer, since the journal can contain removed text.
Switching models on the same account or refreshing a subscription token needs no confirmation.

`hosted-agent.mld` runs the same request, open, dispatch and commit sequence for every hosted client.
`HostedBatch` checks that the opening contains unique ordered call IDs. Slot zero checks steering; each
one-based `workspace` call requires a matching `save_result` before the next script. Both acknowledgements
identify the turn, slot, call and any attempt. An accepted reply (including an empty one) ends with `turn_facts` and
`commit`. Refusals save usage only at opening. A retry carries the current request budget, never the
previous turn’s action. Only the console can ask for a real follow-up.

For private provider views, `request(action)` returns the decision and measurements rather than the raw
response or replay history. `turn.mld` projects the same checkpoint lifecycle onto the local tape writer,
which already has the signed rows. `StreamTurn` streams deltas directly to the UI and checks the planned
IDs against the private response before billing. Credentials, raw streams and image bytes stay local.
`hosted-display.mld` runs the same `@apiComplete` as the console for
Responses, Chat Completions and Anthropic Messages, including buffered HTTP. The host supplies visible items and
wire settings to a tape-free interpreter with a secret scoped to the validated endpoint. Before sending, mlld
waits for `@firmhand/provider.sending(wire)` to validate the deployment and record the uncredentialed request.
A Chat gateway rejecting `stream_options` gets one rebuilt request with its own acknowledgement.
The same invocation runs `response.mld`'s `@streamDigest` and returns the replay and dispatch plan alongside
(not inside) the raw reply. A provider extension cannot substitute for a missing plan. WebSocket and SDK
replies use the same digest in a separate private planner.

Both planners use the same canonical assistant items to extract calls, decide acceptance and write tape events.
For Chat, Copilot and Anthropic the private planner also returns the accepted editing view. A grouped row can
hold multiple calls and signed extensions that a round trip through the tape format would otherwise change.
Append offsets count editing rows, not canonical items. Neither representation crosses the live exchange.

Only text, provider summaries and block boundaries go to the UI;
private tool fragments count as activity but are not displayed. Stopping a reply keeps the text already shown.
A late refusal cannot retract displayed deltas, but discards the response before tool dispatch. The native 5 MiB
response cap applies. WebSocket steering and Vertex keep their previous transports.
Copilot emits progress only until the SDK's final managed-policy check succeeds. The host
delivers the joined answer once after mlld validates the message chunks; no provisional text enters the UI.
`retry.mld` classifies provider codes for the native and callback transports.
Only codes listed in `catalog.json` cross the live exchange, never raw error bodies. `loop.mld` references
the failed attempt for each retry or recovery; it cannot restage a turn or run a tool. The `retry` callback can
wait or prepare a connection change but cannot send the request. Only after checking the turn, attempt serial
and retry layer does mlld start the next iteration. Request retries reuse
credentials, whereas stream retries reset the request count. After request exhaustion, lost
connections can wait for the network (5, 10, 20, 40, then 60 seconds), subject to the configured wait budget.
WebSocket streams can fall back once to HTTPS. When retries stop, mlld selects a terminal status and orders
applicable repairs (restore an edit, pair missing results, strip images or strip reasoning). The host performs
at most one successful repair in the provider-shaped history. A new turn requires a matching acknowledgement.
The client owns credentials, cancellable waits and local diagnostics.
The loop never requests automatic summaries. A context overflow ends the turn with `context_full` and leaves
history available for inspection and editing, even when an older session enabled compaction.
Titles and suggestions use an isolated, tool-free invocation of the native provider loop with no session or tape.

## Direct headless mode

With mlld alone, run `mlld agent/agent.mld --task "Explain recursion" --config /absolute/path/to/direct.json`.
Supply a trusted JSON file with `--config`, or create `~/.firmhand/direct.json`. This is deliberately separate
from subscription settings: direct mode does not read account state or switch to API billing implicitly.

- `{"auth":"api_key"}` uses OpenAI Responses. Add `"provider":"openai-chat"` and a `"model"` for Chat Completions.
  Both use `OPENAI_API_KEY` and the official OpenAI endpoint only.
- `{"auth":"api_key","provider":"anthropic"}` uses Messages with `ANTHROPIC_API_KEY` at the official endpoint.
- `{"auth":"none","api_base":"https://example.org/v1"}` uses an unkeyed endpoint. Set `provider` as above to
  select its wire format. The interpreter's private-host policy still applies.

`--model` and `--effort` override the file. Plain file invocation does not load project instructions or session
files. Use the standalone workspace launcher below or `firmhand -p` for project context.

Direct mode shares the hosted request and stream retry budgets. Waits use mlld pacing. A failed attempt adds
no usage, whereas an empty completion counts toward usage and stops after three consecutive blanks.

For a scripted conversation, supply a nonempty JSON array of prompts instead of `--task`:

```sh
printf '%s\n' '["Explain recursion", "Give an example"]' | mlld agent/agent.mld --conversation
```

All prompts are validated first. The agent keeps context in memory and sends each follow-up only after the
previous prompt has a final answer. On completion `answers` lists the replies in order and `answer` is the last.

The same loop returns JSON with `status`, `answer`, `usage` and `balance` for a completed reply. Check `status`:
`requires_workspace` means the plain file invocation validated a proposed tool batch but did **not** execute it.

### Standalone workspace execution

With the [required mlld build](#terminal),
use the POSIX launcher from the directory where you want scripts to run:

```sh
sh /absolute/path/to/agent/direct.sh --task "Read README.md and summarize this repository."
```

This **executes model-authored scripts**. Use a trusted installation and a `direct.json` as above.
The same `--config`, `--model`, `--effort` and `--conversation` options work here. Set `FIRMHAND_MLLD_BIN`
to select an absolute binary path instead of `mlld` on PATH. The launcher defaults to `MLLD_BOX=on`.
The working directory anchors relative paths; it is not a guarantee of filesystem isolation.

Plain `mlld agent/agent.mld` resolves `@root` to the installed agent, not the calling directory. Only live
`workspaceRun` can pin an unrelated workspace. The launcher sends a single `execute` request with the physical
working directory and model authorship. No Python host is involved. The mlld loop runs inside one `llm` call,
dispatches validated calls in order through the harness and runs each script in a fresh `@mlld/run` child.
`direct.mld` withholds protected output, clips long results and returns ordered results to the provider.

The private `workspace-run.mld` binding takes physical directories from the owner. In a project the authorized
workspace is the policy root; `workspaceRun.invocationDirectory` selects where child files and commands start.
`commandCwd: "invocation"` controls the outer request only. The optional private directory is an explicit
native file grant, not a replacement for the command sandbox. Never reconstruct grants from saved context or
model arguments.

`governed.mld` pairs the owner’s check and outcome around the bound child with a fresh project ID. Only an
allow starts the child. The owner closes the project tape during execution but retains the conversation writer
lock. A successful project marker pairs the check with the already classified run; it does not copy the child’s
output or the parent’s restrictions. Missing history or a missing receipt stops the batch. The hosted adapter
(`GovernedProject`) and standalone project owner exercise the same private path. Both require the fix for
[diagnostic influence](https://github.com/mlld-lang/mlld/issues/749). Production retains its hosted checks;
`direct.sh` refuses projects, including those found in an ancestor, without a fresh grant from a trusted owner.

The owner selects one view before launch. Standalone uses ordered effects, including output committed before
failure or timeout. Concatenate the entries once, not the success document, which may add blank lines. Effects
have aggregate restrictions. A failure can add a code, never an unclassified error message. The private project
route defaults to the runtime’s redacted view, which can also return a permitted `bail` diagnostic. Only released
entries contribute to a partial result. Their restrictions stay on the conversation record without printing
internal labels or a marker per protected entry. A withheld view hides even success or failure; non-bail errors
and timeouts may look identical in this mode. Use effects when the owner needs explicit timeout reporting,
never a second launch. The parent’s `.untrusted` restriction is independent of the project’s next verdict.
A prepared result or tape receipt alone is not evidence that a provider received those bytes.

Both launchers use `discovery.mld` to select sources, build the environment, parse skill metadata and limit
excerpts. The host supplies OS facts and bounded file reads. Standalone reads trust from
`$FIRMHAND_HOME/config.json` (default `~/.firmhand/config.json`),
not the provider configuration. Personal `AGENTS.md` and skills apply even in an unknown or untrusted folder.
Only an explicit `trusted` entry under `projects` for the Git root (or working directory outside Git) enables:

- `AGENTS.md`, falling back to `CLAUDE.md` in each directory from the repository root down to the working directory.
- `.agents/skills` and `.firmhand/skills` at the root and working directory. Only metadata is listed. A later
  manual-only override hides an earlier skill of the same name.

Discovery follows symlinks inside the trusted project root and preserves the requested paths in the prompt.
Personal skill links must stay under `$FIRMHAND_HOME/skills`. Personal instruction links must resolve to Markdown
under `$FIRMHAND_HOME`, excluding sessions, workspaces and worktrees. An out-of-bounds `AGENTS.md` does not
prevent the safe `CLAUDE.md` fallback. Resume reuses the saved context instead of discovering it again.
When `firmhand` is on PATH, standalone lists configured MCP server names, not commands or connection details.

The launcher automatically saves each conversation under `$FIRMHAND_HOME/sessions` (default
`~/.firmhand/sessions`). It prints the session ID on stderr and includes `session` in the JSON reply.
Resume from the original working directory with either launcher:

```sh
sh /absolute/path/to/agent/direct.sh --resume SESSION --task "Explain the installation steps."
firmhand --history SESSION
firmhand --resume SESSION -p "Continue."
```

Both launchers share the session lock and verified conversation tape. Only the prepared tool results are
recorded, not a raw workspace run tape or full output log. A pending batch is saved before dispatch. Resume
reconstructs interrupted calls without running them again. The current provider configuration, not a destination
saved in history, controls where the next request goes. Changing provider, endpoint, gateway account or credential
requires `--allow-account-change` for that invocation. Plain file invocation without `direct.sh` does not create a
Firmhand session.

`launch.mld` selects the provider and credential source. `direct.sh` clears both API key variables before
running helpers. Only `session-identity.mld` (isolated, no checkpoints, private stdin) and the credentialed
provider process receive the selected value. The identity planner returns only a tag bound to the tape key;
`session-request.mld` applies the gateway route and transfer rules before starting the provider.

`session-store.mld` specifies the ordered operations for each callback. The launcher holds the lock and
performs only those tape and file operations, not a scan for staged files. It checks the working copy before
recording a replacement and again before publishing it. A failed operation never acknowledges the save.

The prompt names the session's editable `transcript.json`. Edits replace the saved prefix, keeping the current
tool batch and results. If a provider rejects an edit, the previous context can be restored without repeating
the tools. An account change never authorizes that hidden fallback.

A local image in a user message in the editable transcript is frozen on save, not reread from the original
path on resume. Both launchers use the same session-relative `firmhand-image:` references. The standalone
writer accepts PNG, JPEG, GIF and WebP from the workspace, session attachments and temporary directories,
subject to `image_max_bytes` (20 MB maximum). Only the request copy expands verified snapshots. Missing,
changed or invalid images produce a text warning instead of sending the file.

The launcher needs `sha256sum` or `shasum`, and `flock` or Perl for the session lock. Context discovery uses
`realpath`, `head -c` and `iconv`. Local images also use `od` and `base64`; `file:` URL decoding uses Perl.

For `auth: "api_key"`, export the selected provider's key before starting the launcher. The launcher passes only
that provider key to the workspace interpreter, not to child commands. It checks that child scripts cannot
redeclare a parent credential source ([mlld #723](https://github.com/mlld-lang/mlld/issues/723)) before the first
provider request. Older builds without that protection refuse keyed execution. Use a current build or `firmhand -p`.

For ordinary use in a directory with `mlld-config.json` or below one, run `firmhand -p`. Only a trusted parent
using the [private owner contract](../docs/native-application.md#executable-contract-private) can start a standalone
project session. That route also requires Node, the box enabled and a new root grant on every launch. Neither
provider configuration nor saved context authorizes a project. Harbor does not supply a grant.
