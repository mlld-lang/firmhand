# Native Firmhand application

**Design target, not the current API.** See the [agent guide](../agent/README.md) for what runs today and
[plugin architecture](plugins.md) for how extensions participate. The [roadmap](native-application-roadmap.md)
covers both designs. Prove handoff without plugins, test the event interface with a synthetic callback, then
move shipped clients onto the shared application before implementing personal configuration or runtime guards.

A second host must be able to run and resume the same project conversation without installing Python or
reimplementing the agent. Test this with the terminal and a minimal Fray host. Fray is a consumer, not a
dependency. Agree on observable behavior before freezing an API.

## Who owns what

- **Firmhand in mlld** decides what happens next: provider requests and retries, context edits, steering, tool
  order, plugin composition, completion and recovery. Hosts should not need to know how to repair a conversation.
- **The mlld runtime** enforces policy, labels, sandbox placement and child isolation. It runs the bound workspace,
  reports effects, propagates cancellation and provides durable tape operations.
- **The trusted host** chooses an authorized account and workspace, provides scoped transport and private storage,
  holds the writer lock, performs physical I/O and acknowledges writes. A supervisor also enforces its lease.
  Neither model arguments nor a saved conversation can grant these capabilities.
- **A client** renders permitted views and submits user intent. Following a session does not grant permission to
  answer questions, take over the writer or execute work.

### Replaceable host contract

A running instance needs a host. It may rely on capabilities mlld does not provide, but not on a particular
host implementation. The Python TUI, a web service or Fray can supply them. Specify the contract by the facts
and effects exchanged, not by copying the current Python driver methods:

- **Ownership.** The host grants the account, workspace, invocation directory and storage under an exclusive
  lock. It enforces the scope of each operation. The application compares verified bindings, selects the resume
  or fork transition and decides what to repair. A historical binding never authorizes a new grant.
- **Execution.** The application orders the attempt, policy check, child, outcome and receipt. The host supplies
  access to the policy session, a bound child and durable storage. It can implement a capability through the
  mlld CLI or a live connection. Keep the parent callbacks out of model-authored children. A host that cannot
  enforce the requested grant must refuse before execution, not silently downgrade it.
- **Transport.** The host can provide a credentialed connection, SDK, timers, cancellation and private response
  storage. The application owns request construction, retry decisions, accounting and what enters the conversation.
- **Client interaction.** Exchange commands, permitted events, questions and answers. Keep editor state, rendering
  and device I/O local. Only the storage owner can acknowledge a durable write; a UI event is not a receipt.

#### Executable contract (private)

The [second-host experiment](https://github.com/mlld-lang/firmhand/issues/108#issuecomment-8260830784) is now a
[boxed handoff test](../tests/agent/project.sh) of the shipped [launcher](../agent/direct.sh). Its private
[Node adapter](../agent/project-host.mjs) uses the mlld CLI for fixed policy operations. Other hosts can
supply those facts and effects themselves. Node is required only for this project adapter.

**Standalone owner grant:** a trusted parent selects the project independently, starts the launcher in the
intended invocation directory and passes one newline-terminated physical root on descriptor 3, signaled by
`FIRMHAND_PROJECT_FD=3`. The signal alone grants nothing. The launcher consumes and closes the descriptor before
running helpers. It ignores an inherited `MLLD_FIRMHAND_ROOT`, walks physical ancestors and requires the nearest
`mlld-config.json` to be a regular file, not a link, at the granted root. Missing or conflicting grants, a
missing Node executable and a disabled box stop the project launch before session creation. A stale grant cannot
fall back to plain execution. The adapter checks the scope again at each callback.

The parent supplies a trusted installation, pinned mlld, Node (tested with 22), the [standalone shell
utilities](../agent/README.md#standalone-workspace-execution), private writable session storage, access to the
project policy tape and the authorized provider connection. It must renew the grant on every resume. The
[project entry point](../agent/project-workspace.mld) uses the shared session and governor. It has no command
or observer transport; the [test owner](../tests/agent/controlled-host.mjs) supplies those separately.

**Required for a live submission:** an authorized destination and private transport, canonical workspace and
invocation grants, exclusive conversation storage with verified replay and durable acknowledgments, a bounded
model-authored child, cancellation and a way to return the permitted result. For a project, also require policy
session verification, check, outcome recording and a child bound to that session. Never fall back to an
unbound child. Images, question responders, steering, live progress and observers are separate grants. An
unavailable responder cannot approve an action. An offline reader needs only authorized storage and a view;
it cannot start a provider, dispatch a child, repair history or notify an observer.

**Scope and lifetime:** the host acquires the writer before replay and retains it through publication or abort.
[Planning](../agent/session-plan.mld) verifies the exact conversation, account and checkpoint. The private
[project request](../agent/project-request.mld) compares the owner's grant to the recorded binding before
project I/O. The host pins that binding to one live request. Each callback needs the expected module, operation,
request ID and a fresh call ID; the reply echoes both IDs with untrusted data. Neither the model's arguments nor
restored configuration can select a tape, operation or credential. Only the parent gets the callbacks. Closing
or losing the request ends the grant; resume establishes a new one.

[Project callbacks](../agent/project-owner.mld) take the pinned binding. The application orders them as follows:

1. Before opening the conversation for submission, `initialize` a new policy session (matching open and close
   run IDs), or `verify` existing history and ancestry. Never initialize over missing resume evidence.
2. After the writer acknowledges `firmhand.attempt`, `check` receives the saved arguments and a fresh project
   tool-use ID, **not** the provider call ID. The verdict identifies that ID and the verified run counts. Only
   `allow` permits one child. The project tape is closed while the child runs.
3. `record` requires that allowance, the same ID and checked runs, and one of `ok`, `error`, `timeout` or
   `withheld`. Verify the earlier runs are intact before writing. A project acknowledgment confirms a policy
   marker, not a conversation result. Denied and unanswered calls never enter this phase.
4. The writer acknowledges the result with `firmhand.receipt` matching the attempt UUID, cache session, turn,
   slot and provider call ID. Only then can dispatch advance. `witness` supplies verified project history for
   the tool-turn checkpoint. Input delivery has its own `firmhand.input` acknowledgment, not a tool receipt.

Reject wrong grants, unexpected phases, reused IDs and malformed or missing receipts. On cancellation stop new
work, cancel the active operation and retain ownership until it stops. A killed owner cannot attest completion.
Recovery in mlld preserves committed results, marks outstanding attempts unknown and leaves unattempted slots
not started. Neither a policy marker nor a visible event authorizes replay. Compare event references only within
the same session, and only after projecting for the recipient.

Run the proof with the pinned interpreter, Node and local fake endpoints:

```sh
uv run pytest -q --real-mlld tests/agent/test_project_handoff.py tests/agent/test_handoff.py \
  tests/agent/test_interaction.py tests/agent/test_consumers.py
```

The independent launcher uses an allowlisted `PATH` without Python or Firmhand. Python drives the tests, fake
server and opposite terminal. The handoff and consumer tests keep the workspace box on; a separate fixed
`false` command diagnostic runs without a nested box on macOS. The [shared writer](../agent/session-host.sh)
handles conversation I/O, not policy decisions. Ordinary launches without an owner still refuse projects.

## Instance and session lifetime

A session is durable history. An application instance is its live owner. Run one instance per active session;
a host can run several independent sessions concurrently. Only one writer may advance a given session.

1. **Open, resume or fork.** Bind the workspace and account, acquire ownership and verify the exact session and
   lineage. Check account continuity before sending existing context. A fork gets its own identity and inherits
   the applicable policy history. Load current configuration and initialize plugins with the lifecycle reason.
2. **Submit.** Run one bounded interaction: one submission can involve several provider turns and tool batches.
   Accept steering and interruption while it runs. Return an explicit outcome; continuing requires new input or
   an explicit continuation. A headless host can submit once and exit. An interactive host keeps the instance.
3. **Switch or close.** End the instance, close its plugin resources and release ownership. Switching back means
   resuming with fresh live state, not reusing another session's callbacks, pending questions or MCP connection.

### Completed project handoff (private fixtures)

The [two-owner tests](../tests/agent/test_project_handoff.py) use the terminal and the independent launcher.
Both owners lock the conversation before replay, hold the lock through child execution and publication,
and release it on exit.
The next owner supplies its own connection, callbacks, authorized policy root and invocation directory.
It verifies the requested conversation and account before any repair, submission or provider call. A changed
account still requires explicit transfer; transfer does not authorize another workspace or policy session.

The private `firmhand.project` event binds the directory ID, history key, cache ID, canonical paths, policy
session and fork origin. The event is evidence to compare with the new owner's grant, not a grant itself.
After a tool turn, both owners include verified policy run IDs and event counts alongside the context checkpoint:
verifying only the remaining files would miss a removed run. These checks assume trusted local storage and the
project's configured tape verification; they do not protect against replacement of both stores. Extra policy
runs are not proof that an interrupted tool succeeded.

The terminal, web and ACP writers and standalone planner use [the same binding checks](../agent/project-session.mld).
New plain sessions record `firmhand.owner` without a policy key.
Older plain sessions can resume when their existing history, identity, working directory, turn and account checks
pass; resuming does not backfill owner records. Project sessions require a matching `firmhand.project` binding,
verified ancestry and every witnessed run. Do not infer a binding from saved settings or import private policy deltas.

Each session directory anchors its own history even when storage is inside an unrelated mlld project. The
streaming writer checks ownership under lock before admitting input and again when the worker takes over.
Before the first completed turn, input receipts identify the account but do not establish an accepted conversation.
Restore unsent drafts only for the intended recipient, with attachments in order. Never resend uncertain input.

An offline fork keeps the source history key and account tags. It gets a new directory, cache ID and
policy key, with the source's policy history at fork time even when the conversation was rewound. The minimal
consumer can resume that branch without opening the source for writing. This control covers completed sessions,
not batch recovery or the [lost-reply test](#first-acceptance-test-hand-off-a-session-after-a-lost-reply).

### Calling Firmhand from mlld


After both hosts pass the [handoff test](#first-acceptance-test-hand-off-a-session-after-a-lost-reply), let an
mlld program call the same application for one bounded interaction. The caller supplies input, an authorized
session or checkpoint reference if resuming or forking, and limits within the host's grant. It can cancel the
interaction. Return the permitted result, stop reason, usage and references to the session and durable outcomes.
The caller decides whether to continue. Cancellation leaves any uncertain effects for recovery, not retry.

Try a script that runs two independent reviews from one checkpoint. Give each its own fork and usage accounting.
Compare one review with the same submission through the terminal using a fake provider. The script composes
ordinary calls; the model gets no delegation tool. Keep the internal loop private.

## Context revisions and rewind

Distinguish three intents even if a client offers them together:

- **Revise working context.** Validate an edit or restore an earlier checkpoint as a new revision in the same
  session. Record its source and author. The next request uses the revised context; earlier events stay on tape.
- **Fork a conversation.** Start a new session from a verified checkpoint. Leave the original session intact.
- **Restore workspace files.** Request a separate, authorized write through a capability such as
  [workspace history](plugins.md#workspace-history-acceptance-case). Neither revising nor forking changes files.

None of these actions erases policy history or establishes that an earlier operation never happened.

### Folding and recalling evidence

Let the user explicitly fold completed work into a summary or expand it again as a context revision. Record the
summary's author, revision and ordered references to immutable tape events. Keep tool calls paired with their
results and outstanding work visible. Distinguish the original source, what a provider actually received when
known, and what is in the current working context. Folding does not erase prior exposure.

A reader can inspect one cited exchange without changing context, resuming the provider or rerunning a tool.
Check access for that reader on each lookup. After a restart, verify that a reader can recover an exact quoted
objection and its later correction offline. If the original body was pruned, report it unavailable rather than
presenting the summary as a quotation. Local recall should not require a graph service.

### Offline history

Import `@readHistory` from the installed `agent/offline.mld` in a **trusted** application script. Use a fresh
`serve live` `process` with `tape: false`, a virtual `filePath` in the authorized session directory and an absolute
module import pinned to the installation. No provider, workspace runner or callback is needed. See
[`read_history`](../tests/agent/support.py) for a working example with disposable sessions.

The application checks access first and supplies `payload.recipient` out of band. Bind `session` to the selected
session ID, `cache` to its verified owner ID (the 32 hex digits used in attempt bindings), and `role` to `owner`
or `progress`. The history key defaults to `session`; only the host can bind a separate `history` key. Use on
attempt-aware histories with one owner binding. Never take a grant, root or import path from a client, the model
or a tape. The SDK payload is private to the application, **not** a sandbox for untrusted scripts with filesystem
access. Send consumers only the returned view. Import, a reference, and a query alone confer no access.

```mlld
import { @readHistory } from "/installed/agent/offline.mld"
const @session = @input.sdk.session
const @list = @readHistory(@session, { op: "calls" })
const @usage = @readHistory(@session, { op: "usage", turn: 1 })
if @list.calls.length [
  let @detail = @readHistory(@session, { op: "exchange", ref: @list.calls[0].ref })
  => { detail: @detail, usage: @usage }
]
=> @list
```

- `calls` lists outcomes in batch order. An owner's `ref` identifies the session, the batch by its `run/event`
  tape address, and the unique `call_id` **within that batch**. A repeated ID on another turn is a different
  exchange. `not_started` has no attempt. `unknown` has an attempt but no conversation receipt, even after a
  repair. Neither the project policy marker nor a context edit confirms a result.
- `completed` and `failed` describe the outer tool outcome. `command_failures` lists exit codes **reported by
  released mlld stderr diagnostics** on the governed path, before clipping. A completed script may have `[1]`
  here. These are diagnostics, not authenticated process events: script stderr can imitate them, and caught
  failures, older records and other runners may provide none. `null` means no evidence, not zero failures.
- An owner's optional `denials` lists preflight `verdict` (`deny` or `ask`) and `check` reference, not reasons,
  arguments or review text. The governed journal and conversation tape use the same annotations. They are not
  added to the provider's text or a progress-only view. A withheld outcome has no annotations and the journal
  leaves `exit_code` and `killed` null.
- `exchange` returns the original requested `source`, recorded conversation `result`, and `delivery` when an
  explicit shown record identifies that dispatch. The two handoff writers record prepared results, not proof
  of provider receipt. Missing, pruned or uncheckable bodies are `null` (unavailable); withheld exchanges
  return no bodies. Stored bodies are resolved by mlld. Spilled source uses the verified assistant request.
- `exchanges` returns the same owner-only exchange rows in batch order with a single history scan. It is for
  trusted local aggregation, not for forwarding bodies to a recipient.
- `context` returns only tool outputs in the last committed working checkpoint. These can be edited or removed;
  they are never used as evidence of execution or delivery. Unsaved edits and pending repairs are not included.
- `usage` returns per-request tokens and cost, once per assistant turn. Omit `turn` for all turns.
- A `progress` grant must name an `attempts` allowlist. Only `calls` is permitted, with just `attempt` and
  `status` for visible attempts. No withheld entries, provider IDs, global counts, positions or tape cursors.

A missing or mismatched grant returns `denied`. An unknown exchange or unreadable tape returns `unavailable`.
Conflicting bindings stop the read. Treat host errors as unavailable; never forward raw errors or storage records.

### Offline session report

From the checkout, run the standalone developer utility with the pinned `mlld` on `PATH` (or set
`FIRMHAND_MLLD_BIN` to its absolute path). Select a **finished** session by its full ID:

```sh
agent/evaluate.sh 20260101-120000-abc123
agent/evaluate.sh 20260101-120000-abc123 --json > before.json
agent/evaluate.sh 20260102-120000-def456 --json > after.json
diff -u before.json after.json
```

Compare similar tasks, checking coverage first. For example, compare `definition_reads` per `classified` script
alongside `whole_reads`, not just the number of commands. A partial token sum isn't a session cost.

The launcher is for the local filesystem owner, **not** a service for untrusted callers. It checks ownership and
rejects symlinks at the session directory, state directory and metadata files under `$FIRMHAND_HOME/sessions`
(default `~/.firmhand/sessions`; use an absolute path). It expects the empty session mlld config and a single
owner binding. Metadata binds the reader; it isn't evidence. An invalid binding or unreadable history fails with
`Session unavailable`. Don't run against a live writer: calls and usage are separate reads. The evaluator has no
provider, callback or workspace runner. It neither replays source nor modifies a session.

Text and version 1 JSON reports contain the same measurements. `unknown` (`null`) differs from a measured zero.
Counts apply only to visible evidence. Reports omit prompts, source, results and session identifiers.

- **Outcomes** are recorded outer tool statuses, not proof a particular command ran. A trusted host may also
  import `@evaluate(session)` from `agent/evaluator.mld` with the reader binding above. Progress recipients get
  counts over allowlisted visible attempts only, never global totals, bodies or usage.
- **Inferred source** counts nonempty released requests with an attempt, including failed and unresolved ones.
  `command_only` means just `run cmd` blocks; `native` means no detected command or embedded block; everything
  else is `mixed`, including a lone embedded block. Count `cmd`, embedded `sh`/`js`/`node`/`py`, interpreter
  patterns like `python3 -c` inside commands or `sh`, common shell edits (`sed -i`, `perl -i`, `patch`,
  `apply_patch`) and native `patch` targets by occurrence. Native `<…>` reads are grouped by whole file, Markdown
  section (`#`), symbol listing (`??`), structural search (quoted selector) or other definition selector (`{…}`).
  Several names in one selector count once. These are patterns, not parsed or executed operations. Simple strings,
  heredocs and whole-line comments are masked. Escapes, deeper nesting, generated code, imports, examples or invalid
  syntax can fool the classifier. A loop counts once even if it never ran.
- **Inferred errors** group failed results by timeout footer, denial, syntax or interruption wording, other and
  unknown. `repeated_source` counts failures after the first with identical source among `comparable` failures.
  It doesn't prove a retry. **Command diagnostics** count reported nonzero exits, repeats of the same code after
  its first occurrence, and completed scripts with at least one such report. No reports means unknown, not success.
  Neither command attempts nor an exhaustive failure count is available.
- **Inferred duration** sums seconds from final `[exit …, …s…]` result footers and shows the number of matching
  scripts. This isn't a structured timer or wall-clock session time. Output can imitate a footer, and a timeout
  limit isn't elapsed time. **Usage** sums each available token field once per assistant turn and shows measured
  turns per field. `measured_turns` counts turns with any token data. Cached and reasoning tokens may overlap
  other fields; don't add the columns together.

## Runtime baseline

[mlld #772](https://github.com/mlld-lang/mlld/pull/772) merged as `8a57c28efc`. This is the minimum build for
both hosts. It includes [#752](https://github.com/mlld-lang/mlld/pull/752), which accounts for untrusted
`log`, stderr and `bail` diagnostics on the project session, not just stdout. A clean result or untrusted data
written only to a file does not by itself influence the next check. The parent can still restrict both results.

- **Live imports:** mlld can reuse parsed source across live requests, not evaluated modules or policy decisions.
- **Working directory:** use `commandCwd: "invocation"` for live requests and `workspaceRun.invocationDirectory`
  for child files and commands. Neither moves the project policy root. The outer setting does not configure the child.
- **Output:** `@process` from `@mlld/run` supports ordered effects or a redacted view, not both. With
  `{ redacted: true, status: true }` ([#771](https://github.com/mlld-lang/mlld/pull/771)), `ok` is always null.
  Use `redacted` for permitted entries and `status` for the independently authorized ending: `success`, `failure`
  (public `bail`), `timeout` (child budget) or `unavailable`. The last proves neither success nor failure. Parent
  cancellation and lost replies are separate. Do not infer status from a command diagnostic, text or elapsed time.
- **Progress:** live stdio `workspaceRun.observer: { version: 1 }` opts into a person-only view of one launch.
  Match `ready`, `entry` and `closing` frames by request ID and invocation. A permitted prefix can arrive live;
  the closing view may repeat it, add entries or withhold the view. Render each ordinal once. Never persist or
  forward these frames to a model. Only the ordinary reply supplies the result. Missing frames do not justify a
  retry. The [production switch](native-application-roadmap.md#requirements-for-the-production-switch) is separate.
- **Policy:** [#744](https://github.com/mlld-lang/mlld/issues/744) confirms that a constant outcome marker can pair
  a call with a successful child run already accounted for on the same project session. It cannot replace classification
  of actual result data. Test both clean and explicitly `.untrusted` output.
- **MCP:** mlld no longer replays a stdio `tools/call` after a lost reply. The outcome remains unknown.
- **Terminal tests:** on macOS, `"box": { "pty": true }` lets workspace commands allocate fresh pseudo-terminals.
  This is opt-in and not required for the headless test.

## One governed execution path

Project and non-project calls use the same [governor](../agent/governed.mld) in the standalone path and the
private hosted comparison. Only the owner can grant the optional project callbacks. Without them there is no
policy tape to check, not permission to ignore a project. Refuse a missing or changed binding before launch.

The hosted adapter keeps the snapshot gate ahead of the pre-hook. A block runs neither a child nor a post-hook.
A project refusal skips the post-hook too. The host applies its own shell filter and sandbox, writes permitted
full output to the tool log and supplies bounded windows for the shared Unicode clipper. A standalone writer
need not offer hooks or full logs. Neither the log nor the journal replaces the conversation receipt.

The executor substitution in the [handoff tests](../tests/agent/test_handoff.py) is private. At
[production cutover](https://github.com/mlld-lang/firmhand/issues/126), remove that substitution and the
superseded [host process path](../src/firmhand/host/workspace.py), after verifying incremental output and
status under redaction. Until then the production hosted runner remains in use and the shipped
[standalone launcher](../agent/direct.sh) requires the private owner grant for projects.
There is no runtime selector or retry through another executor.

A web owner can request `workspaceRun.observer` version 1. Route only frames matching the live request and its
ready invocation. Reconcile closing entries by ordinal **before** clipping; the completed tool panel replaces the
preview. Progress goes only to current subscribers, not the replay buffer, log, transcript, tape or provider. It
is a permitted prefix, not a stream of subprocess bytes. It can stop before a command or file operation. Losing
the viewer is not a reason to stop, restart or acknowledge the child.

The redacted governor requests `status: true` with the projection. `success`, `failure` and `timeout` are typed
runtime decisions. An unavailable ending has no exit code or killed flag. A completed receipt means the owner
recorded a reply, not proof of child success. A continuing command's exit warning belongs to that reply, not to
the child status. A whole-view refusal yields only the withholding marker. The interpreter can withhold later
views within the same parent request after a protected or unclassified child. In particular the standalone
request spans calls and turns, while hosted execution binds a fresh request per call. Respect each decision;
never resubmit to obtain a less restrictive view.

For each tool call, in batch order:

1. Persist the batch and the call's intent before dispatch. Associate the session, turn, batch slot and call with
   an owner-recorded attempt. A provider call ID or transport request ID alone is not proof of execution.
2. Check the proposed script against project history. Keep the policy root separate from the invocation directory.
   Use one policy session for preflight, model-authored execution and outcome recording. Release the project tape
   handle while the child owns it; retain exclusive ownership of the conversation.
3. Only an allowed call may start. Execute once in the bound `@mlld/run` child. The child must not inherit parent
   service connections, provider authority or host callbacks. Admission, actual start and a witnessed effect
   are different facts. [Plugin guards](plugins.md#dependencies-and-open-decisions) are not required for handoff.
4. Preserve ordered output and diagnostics even on failure. Project only permitted data before formatting it.
   Keep project classifications distinct from restrictions applied when returning child data to the parent.
   Never strip a label by name. Record the actual result prepared for the conversation separately from evidence
   of what a later provider request included.
5. Persist the outcome and obtain required acknowledgments before advancing. Failure to receive a reply does
   not undo a write. Never rerun a script to recover diagnostics, notify an observer or fill in a missing result.

## Commands, events and questions

Start with submit, steer, interrupt and resume, plus a permitted snapshot and ordered progress, usage and final
outcomes. Derive views for the terminal, Fray and plugins from the same events. A general progress feed must not
contain private prompts, raw tool output or account material. Apply restrictions before fan-out, including to
metadata that could reveal protected content by its count or position.

- **Transient events** such as streaming text and progress can be missed. A slow viewer can reconnect from a
  checkpoint without stalling execution.
- **Durable events** such as session transitions, accepted turns and tool outcomes have stable identities on tape.
  Reconstructing history does not execute work. [Plugin delivery](plugins.md#event-delivery) is a separate choice.
- **Requests** need a correlated answer from an authorized recipient. A progress notification is not an answer,
  a storage acknowledgment or a policy verdict.

Use mlld's native `ask` for Firmhand, plugin and model questions. Show the origin, route the answer back to the
asker and support both waiting for an answer and continuing unrelated work. The asker owns whether to ask again
on resume. A model question never grants authority; policy reviews remain separate. If a headless host cannot
answer a blocking question, return it unresolved or stop safely. Never assume consent or replay the operation.

### Ordered application views

Use `@applicationView(session)` from [offline.mld](../agent/offline.mld) with the same private SDK binding as
[offline history](#offline-history). Read from a separate process, not on the writer's command or storage path.
One read returns `{status: "ok", events, snapshot}` from verified host records. Check authorization again on
reconnect. Treat a missing grant as denied and a read error as unavailable. Never forward raw records or errors.
The [projection tests](../tests/agent/test_projection.py) exercise reads while the writer remains open.

The **owner** sees notifications in tape order. Each `ref` is `{session, event}` where `event` is the original
`run/event` tape address. A tool's `call` is instead the offline exchange reference: session, batch address and
call ID within that batch. Neither the call nor the attempt identifies a notification. For example, a script
with attempt `A` can produce `tool_attempt` at `run/e7` and `tool_result` at `run/e9`, even if its text and
provider ID recur in the next batch.

| Notification | Durable evidence and meaning |
| --- | --- |
| `session_started` or `session_resumed` | Instance and starting turn, saved at its first bounded submission. |
| `input_accepted` | Interaction, input ID and `submit` or `steer`. Acceptance is not provider delivery. |
| `turn_accepted` | Recorded assistant response. Request starts and retries do not advance the turn. |
| `usage` | Adjacent batch or context opening; counted once, never again at repair or edit. |
| `tool_attempt` | Bound intent, one-based batch slot and attempt. Not proof of an effect. |
| `tool_result` | Matching receipt, or a recorded skip without attempt or receipt. No invented result after a crash. |
| `interrupt_requested` | Accepted at the request or batch gate, not confirmation that work stopped. |
| `final` | Recorded outcome and reason. Only `stopped` with `interrupted` confirms the requested stop. |
| `session_ended` | Explicit close of this instance, not deletion of the session. |

Steering and interruption appear at their actual gates, possibly between slots. The slot on a gate is the
number already processed. Turns and tools inherit the accepted interaction only within its writer run. Older
histories still expose recorded turns and tools; never infer an acceptance, final or close from a message,
missing reply or session metadata. A notification cannot answer a question, grant permission or acknowledge a write.

An owner reconnects by replacing its view with `snapshot`: last notification `checkpoint`, latest committed
`context` reference if present, turn, call statuses and the latest submission and its final if recorded. An
attempt without a conversation receipt stays `unknown`; an untouched slot stays `not_started`. Neither a repair
nor reconnect runs work. The event list is the permitted durable history, not an instruction to redeliver it.

A **progress** reader allowlisted for `A` gets only `{kind: "tool_attempt", attempt: "A"}` and, when recorded,
for example `{kind: "tool_result", attempt: "A", status: "completed"}`. Its snapshot contains only `calls` with
attempt and status. Use the pair (attempt, kind) within this grant, never a global cursor. Withheld and other
attempts contribute no rows, placeholders, counters or gaps. A denied reader gets only `{status: "denied"}`.
Filter separately for each recipient **before** encoding or dispatch, never by trimming the owner's output.

For transient owner updates, pass the trusted running owner, proposed turn, observed `thinking` or `writing`
phase and immediate reader readiness to `@transientProgress` in [event-view.mld](../agent/event-view.mld).
Drop a null return. There is no queue, wait, durable reference, content, size counter or catch-up for these hints.

### Parent question routing (private binding)

The [live question tests](../tests/agent/test_questions.py) run a parent `match ask` and an explicitly imported
synthetic asker on one mlld server in separate requests. The host creates [Questions](../src/firmhand/host/questions.py)
for the session and supplies a `QuestionRoute` to `Exchange.execute` for each known asker. The host binds the origin
before dispatch; neither prompt text nor an event subscriber identifies the asker. This binding accepts only parent
`source: "person"` asks. A review stops the request without presenting it. Chat's narrow `Next message` handler and
its state acknowledgement cannot be combined with this route.

`pending(recipient)` returns only that recipient's questions, including menu, authorship markers and references
(session, fresh instance, origin, enclosing request ID, ask ID). The host supplies local recipient handles, not names
from a reply. Only the separately bound responder can answer. A displayed copy confers no rights. Validate the entire
reference and exactly one offered choice ID or permitted text before sending: an invalid wire answer can terminate
an ask. Claim the wait once and send only `ask:answer`, never a principal, storage receipt or user message.

The asking request waits; the host can answer during its wait or continue unrelated requests. With no responder,
the host omits `asks: "host"` and mlld refuses the question. A timeout expires the reference even if the asker catches
the refusal. Cancellation or instance close invalidates pending replies. Close the owner before switching; resuming
creates a new instance with no waits. Never retry a lost answer or replay a request. Only the asker can ask again.

### Workspace question routing (private owners)

The [workspace tests](../tests/agent/test_workspace_questions.py) bind the real governed terminal exchange and
expose the live pipes of a disposable, credential-free Fray launcher to the same question transport. The launcher
still owns the writer lock, checks and storage replies. Ordinary standalone launches have no question bridge.

The owner selects the reserved `workspace` origin for a model-authored binding to set `workspaceRun.forwardQuestions`
and binds a responder to set `asks: "host"`. The transport rejects prefilled grants. Neither model arguments nor
saved session data can opt in. With either option missing, mlld returns `HOST_ASK_UNAVAILABLE` to the child.
Protected prompts and options fail before presentation. Policy reviews stay separate.

The pinned runtime marks forwarded asks `source: "person"`, `origin: "workspace"`, `menu: "agent"` and marks
every question piece and option as agent-written. Check these before presenting. Route the answer to the enclosing
live request and its exact ask ID, not the provider call ID or a new child. Both a choice and typed text are
influenced script input without proof of intent. A choice labelled “Approve” cannot authorize a protected write.
Timeout, cancellation and close discard pending answers. Resume does not replay the script. Overlap tests use
independent policy sessions, not parallel tools in one conversation.

### Bounded commands (private owners)

[Interaction state](../agent/app/interaction.mld) belongs to the lock holder, not the editor or provider.
The [owner tests](../tests/agent/test_interaction.py) bind a scripted transport to the same
[loop](../agent/loop.mld) on both hosts. This is not a public launch path. The hosts still own account checks,
workspace grants, I/O and writer exclusion. The launcher closes the old owner before switching sessions.

- `session` is the exact directory ID, not the history key, policy key or prompt cache key. Bind the verified
  cache ID and last committed `turn` privately. Create a fresh `instance` UUID on every open, including resume.
- Each command carries `op`, `session`, `instance` and a positive integer `id` greater than the last accepted
  command ID for this instance. During an interaction it also targets the current `interaction` UUID. Pass only the
  latest state to `@command`; replace it with the returned `state`. Send `receipt` only to the authorized owner.
- A submit starts one interaction, not one provider turn. A retry does not advance `turn`. An accepted response
  advances the session-wide turn and can open an ordered tool batch. Slots are one-based. Only dispatched slots
  have attempt IDs. A receipt for an input is neither evidence of provider delivery nor a tool receipt.

| Command | Legal state and input | Receipt and transition |
| --- | --- | --- |
| `resume` | Opening the exact verified session under lock | `resumed` with checkpoint turn; idle, no request |
| `submit` | Idle, fresh nonblank `text` | `accepted` with new interaction and `input_id`; running |
| `steer` | Running at a tool gate, nonblank `text` | `accepted` with a distinct `input_id`; still running |
| `interrupt` | Running at a request or tool gate | `requested`; stopping, not yet stopped |

A fresh session starts idle. Rejections leave the state unchanged and return `rejected` with `wrong_owner`,
`wrong_interaction`, `stale_command`, `closed`, `unknown_command`, `not_opening`, `not_idle`, `not_running`,
`not_steerable`, `invalid_images` or `empty_input`. The host writes the accepted submission to its normal transcript.
Only then pass `{state, receipt, input, resume, receive, report, save}` to the private drive. `receipt` is the accepted
submission and `resume` the optional resume receipt. The trusted `save` callback takes a JSON packet of lifecycle
records and returns true only after the conversation writer acknowledges the batch. The drive saves private inputs
and identifiers before reporting acceptance, saves gate decisions before reporting them, and saves the final
before returning.
Do not run a chat prompt loop or a series of canned follow-ups inside that drive.

`receive` drains a finite list before each request and at batch slot zero and after each acknowledged result.
The gate names the target, proposed or opened turn, point (`request` or `batch`), completed slot and last command
ID. `report` receives each decision in order. This is cooperative: a running script can finish before the next
gate. Steering skips remaining slots, pairs their outcomes, then appends the new messages in order. It does not
reset the turn budget. An interrupt stops further dispatch; a pending batch must still commit its skipped slots.

On return `outcome` names the instance, session, interaction, submission input ID and last turn. `status` is
`completed` (`done`), `stopped` (`interrupted`, `stopped_max_turns`, `stopped_max_cost` or a usage limit), or
`failed` with the loop's failure reason (for example `failed`, `empty`, `refused` or `stream_interrupted`).
Only `stopped` with `interrupted` confirms the requested stop; it says nothing about external effects. The returned
owner is idle. Close with `@closeOwner(@owner, @save)` before unlocking or accept a new submit. A lost acknowledgement
or dead owner may leave **no** final outcome. Verify and repair on resume, never repeat an uncertain operation
or automatically continue. [Input delivery](#input-delivery) requires separate evidence across restarts.

### Activity within a tool call

When the runtime reports nested work, link each activity to its parent call and show its last reported milestone
separately from its running state and confirmed outcome. A live process is not evidence of progress. A start
notification is not proof of an effect, and a missing finish is not permission to retry. Apply the reader's
restrictions to the hierarchy itself, including child counts. Keep activity out of the model's context.

Compare two concurrent child runs with no viewer, a slow viewer and a reconnecting viewer. Results and durable
ordering must agree. A viewer that missed updates gets a permitted snapshot and a gap indication, not invented
progress or a replay of the work.

### Input delivery

Track each submission, including steering, by a stable identity rather than its text. **Accepted** means the
application took responsibility for the input. It is **pending** while awaiting delivery. On interruption,
failure or handoff, report what the owner can establish:

- **Delivered:** the input reached the provider through a request or live steering. Do not queue it again.
- **Undelivered:** the input is known not to have been sent. Return it to the authorized client as an editable
  draft, preserving order and attachments. Sending it requires a new submission.
- **Uncertain:** delivery may have occurred. Surface the uncertainty; never infer non-delivery from a lost reply
  or automatically resubmit the input.

#### Private owner request evidence

[Delivery tracking](../agent/app/delivery.mld) is part of the bounded command binding, not a second queue.
The writer acknowledges `firmhand.input` events before the owner advances. The verified session directory,
cache identity, owner instance and interaction scope each event. Account checks precede returning a private view.
The provider receives the normal transcript, never the input IDs or receipt records.

| Evidence at stop or handoff | Result |
| --- | --- |
| `accepted` only, including a steer held at a tool gate | Known unsent: return an editable draft |
| `sending` with a fresh attempt ID and ordered input IDs | Uncertain until a matching durable witness |
| `delivered` for that attempt after a completed or incomplete provider reply | Delivered, even if later work fails |

A local editor acknowledgement, a user record and a successful socket write are not delivery evidence.
A retry of an active request gets another attempt, not new input IDs. A transport failure or lost acknowledgement
can leave uncertainty even when the provider actually received the input. Do not retry as part of recovery.

On stop the private outcome's `delivery` contains `delivered` and `uncertain` ID lists and ordered `drafts` with
`input_id`, original `text` and `images` (immutable session snapshot references). The authorized `resume` receipt
can report the last interaction's view, including when no first turn finished. These are not progress events.
Never put a draft back into provider context automatically. An explicit new submit starts a new interaction with
new IDs. Forks do not inherit the original owner's pending inputs.

#### Live steering evidence

The streaming controller writes the same `firmhand.input` facts to the session tape. It records the original
submission before starting the worker, queued drafts before offering them to the socket, and a fresh attempt
before every live write. An ordinary WebSocket request is witnessed by its `response.created`. For streamed HTTP,
the first nonempty answer text on that request is a witness even if the user stops the reply. Without text, wait
for the correlated reply. Transport activity, local staging and a saved transcript alone are not witnesses.
The WebSocket successor commits the steer independently of saving its parent's assistant turn.

The [WebSocket API](https://developers.openai.com/api/reference/resources/responses/websocket-events#response.steer)
assigns IDs at acceptance. Send one unacknowledged steer at a time per connection. After acceptance, another
can be sent without waiting for the continuation. Bind the provider ID to that specific local submission and
parent, never to the text. A duplicate receipt cannot acknowledge the next submission.

| Evidence | Live steering state |
| --- | --- |
| Waiting locally, no send attempted | Pending; known unsent on stop |
| Send attempted, including a possible partial write | Pending; uncertain if interrupted |
| `response.steer.accepted` or `response.steer.pending` | Provider queued; still uncertain on disconnect |
| Correlated `response.steer.failed` | Not committed; eligible for the normal follow-up path |
| Matching successor `response.created` | Committed, even if the rest of that response is lost |

For a tool call, send the saved outputs on the same socket with the parent response ID. The provider adds its
queued input; do not include it again. A missing commitment ends the interaction without replaying the steer
through HTTP fallback, the next turn or the draft editor. The browser identifies uncertain submissions separately.
Ordinary retries after commitment still use conversation history, not a new steering submission.

The authorized browser client can offer **Edit draft** on reopening the same session with the same destination.
This only copies the text and ordered images into the editor. It never sends them. Withdrawn drafts are excluded;
uncertain inputs produce a separate notice. The session-open view is not part of public history, the waiting
queue, or the provider request. The private owner can read the same evidence on an authorized exact-ID handoff.

#### Web and ACP owners

[StreamInputs](../src/firmhand/host/stream_history.py) keeps one verified writer open from admission through
final acknowledgement. A new idle submission opens a fresh instance, even in the same browser tab or ACP
conversation. The [stream adapter](../agent/app/stream-owner.mld) uses the bounded command transitions and
input reducer. The accepted input ID is also the browser queue ID. Additional inputs in that interaction
are `steer` admissions, including deferred messages. Their inbox mode still decides when they can be offered;
acceptance does not send them. ACP rejects a second concurrent prompt in the same session.

An interrupt requests a stop; only a recorded final confirms it. The browser `idle.outcome` and ACP stop
reason use a separate read of the owner's final for that instance and submission, not the last provider delta.
On browser reconnect, `application` is the authorized snapshot or null. Only the private `delivery` view can
restore editable drafts. An unconfirmed write does not publish success or return input from the in-memory
queue. Reopen the session to check durable evidence; do not automatically repeat the submission.

Provider previews and transport receipts stay local. The prepared governed adapter uses the verified workspace
binding; the production script executor and incremental child output switch remain separate (#125 and #126).

### Headless output

The **private Phase 4 binding** uses the [ordered application views](#ordered-application-views) directly.
The shipped `firmhand -p TASK --json` still emits its existing `type`-based display stream and uses its existing
exit codes. Do not mix the two schemas. Switching shipped clients belongs to
[production convergence](native-application-roadmap.md#production-convergence-and-retirement).

Run [clients.mld](../agent/app/clients.mld) in a separate read-only mlld process with the session as the tape
root, a trusted module path, `tape: false` and the recipient bound by the host. Call
`@clientUpdates(session, client, options)` once per recipient and cut. Only the filtered view reaches a renderer.
The [private host tests](../tests/agent/test_clients.py) pass the resulting live RPC reply to
[client-output.mld](../agent/client-output.mld) with `--no-checkpoint`, not the writer's stdout or provider frames.

| Client | Frame | Output |
| --- | --- | --- |
| `terminal` | `{text, event}` | Status text; retain the event for correlation, never parse the display. |
| `fray` | `{topic, event}` | One JSON object per line with topic `firmhand.<kind>`. No Fray installation required. |
| `json` | Permitted event | One JSON object per line, with the same `kind`, fields and durable references. |

For one-shot owner output, set `options.instance` to the **new owner's instance**, including on resume.
A successful example has `session_started`, `input_accepted`, `turn_accepted`, `usage`, `final`, `session_ended`.
Use the `final` for the matching interaction and submission, not the last line, a tool status or the reader exit code.
A missing final means no confirmed outcome. A denied or unavailable read fails on stderr without event output.
Printing cannot answer a question or acknowledge a write. An unavailable answer can leave a withheld tool result
without preventing the interaction itself from completing.

For reconnect, replace local state from `@clientSnapshot(session)` and pull with `options.after` set to the owner
snapshot's `checkpoint`. Only later events are returned. A checkpoint outside the selected history is unavailable;
never silently replay from the start. Progress recipients replace their permitted calls instead: neither instance
selection nor a global checkpoint is available to them. Render live hints with
`@clientProgress(client, owner, turn, phase, ready)` and discard null. Hints never advance a checkpoint.

## First acceptance test: hand off a session after a lost reply

[The handoff tests](../tests/agent/test_handoff.py) run the same three calls in separate disposable projects,
terminal → minimal Fray and minimal Fray → terminal. Only the test copy of the dispatcher pauses. The append
has changed the file, the project has recorded the outcome and the child has returned. The writer then stops
**before** saving the second conversation result, not after saving it and losing an acknowledgement.

| Evidence at the stop | What the next request contains |
| --- | --- |
| Read: result and matching receipt | The original public lines and status, without the protected diagnostic. |
| Append: intent and attempt, no conversation result or receipt | Outcome unknown, even with one entry on disk. |
| Third call: listed in the batch, no attempt | Not started. |

The other owner cannot take the lock while the writer is paused. After a newer decoy session completes, a
changed account is refused before repair. Neither refusal changes history or contacts the local fake provider.
The authorized owner resumes by exact ID with an explicit follow-up. The test compares the actual ordered
request with the original context, calls, outputs and follow-up. Each run keeps its own environment, session
identity, tool timings and elapsed-time notes. Reopening again neither repeats the append nor starts slot three.

The parent marks the public read as untrusted. Separately, the project records the append's `.untrusted` output
as influence, even though the provider never receives that reply. In a **new** batch, the inherited policy denies
a command and permits a native write. The project verdict explains the denial; the provider sees only the
withheld marker and the allowed result. A project outcome marker cannot replace a conversation receipt.

This exercises private bindings, not a public Fray integration.
Run both directions and the non-project controls with `uv run pytest -q --real-mlld tests/agent/test_handoff.py`.

## Remaining Firmhand work

- Evaluate non-blocking delivery beyond the private owners. The feature-gated state waits from
  [#743](https://github.com/mlld-lang/mlld/pull/743) landed in #747. They are optional coordination, not durable
  receipts or a prerequisite for the first headless interaction.
- [Converge production execution](native-application-roadmap.md#production-convergence-and-retirement). Replace
  the hosted `Project.execute` path with the shared governor for project and non-project sessions. Keep host
  checks on grants and storage. Repeat the standalone handoff tests without substituting the terminal executor.
  Do not retry a failed launch through another executor.
- Verify that all clients use the same application decisions for submission, steering, interruption, resume and
  forks. Preserve verified history where existing readers suffice. Reject unsupported histories without replay,
  resetting policy or maintaining a second execution path.

Use the same [lifecycle hooks](plugins.md#application-lifecycle-hooks) in interactive and callable instances.
A full UI API, a TUI rewrite and removing all Python code are not prerequisites for handoff. See the
[two-host proposal](https://opgate.io/gh/mlld-lang/mlld/firmhand/native-firmhand) for the original experiment.
