# Firmhand plugin architecture

**Design target, not installation instructions.** The [native application](native-application.md) manages plugins
in mlld, not in each host. The model keeps one tool, `mlld`. Opgate is an acceptance case, not a special path.

Test the event contract with a synthetic callback in phase 4. Build configuration and plugin loading only after
[production convergence](native-application-roadmap.md#production-convergence-and-retirement), so every client
uses the same extension points.

## Design principles

A hook is the smallest useful customization: one function that responds to an event. A plugin packages related
customizations for reuse. Write the function in personal configuration, move it to a local module or publish it
through the mlld registry. None of those moves should change how Firmhand calls it.

Firmhand defines extension points, not a second language or package manager. Use ordinary imports, functions and
error handling. Use MCP for external services. Keep three responsibilities distinct: **observe** what happened,
**govern** whether an operation may proceed and **prepare** anything it needs before it starts.

## Configuration and composition

Proposed entry point: `$FIRMHAND_HOME/init.mld` (normally `~/.firmhand/init.mld`). Keep machine-managed state,
credentials and history separate. Firmhand never rewrites the user's program. A repository can inform a choice in
personal configuration but cannot activate executable code. Trust in project instructions or skills is not consent
to run project configuration.

### Authoring a hook or plugin

The examples use working mlld syntax. The event names, fields and registration format are **proposals**. Each
`init.mld` below replaces the previous one. Start with an inline hook:

```mlld
exe @finished(event) = [ log `Finished turn ${@event.turn}` ]
const @plugins = [{ onTurnCompleted: @finished }]
export { @plugins }
```

To reuse the hook, export a callback object from `notices.mld`. Give it a second callback and a default setting:

```mlld
exe @started(event) = [ log `${@event.settings.label}: starting ${@event.turn}` ]
exe @finished(event) = [ log `${@event.settings.label}: finished ${@event.turn}` ]
const @notices = {
  defaults: { label: "local" },
  onTurnStarted: @started,
  onTurnCompleted: @finished
}
export { @notices }
```

Register that object in `init.mld`:

```mlld
import { @notices } from "./notices.mld"
const @plugins = [{ id: "console", plugin: @notices }]
export { @plugins }
```

A registry import works the same way. Here `@example/audit` is a **fictional** package tested with a pinned
local fixture. The user wants two destinations with different settings and availability requirements:

```mlld
import { @notices } from "./notices.mld"
import { @audit } from @example/audit
const @plugins = [
  { id: "console", plugin: @notices, settings: { label: "work" } },
  { id: "dev", plugin: @audit, settings: { destination: "dev" } },
  { id: "prod", plugin: @audit, settings: { destination: "prod" }, required: true }
]
export { @plugins }
```

Prefer directly exported objects to keep settings separate from user choices such as `required`. A factory can
also return callbacks: on the [minimum build][baseline] they retain access to their defining module's private
constants and helpers ([mlld #757](https://github.com/mlld-lang/mlld/issues/757)).

### Resolving registrations

- Start with shipped registrations in order. Use the same interfaces for built-ins such as skill discovery. Shipping
  a default does not make it required. A user entry targeting a shipped ID changes its settings in place or disables
  it with `enabled: false`. Append new registrations in declaration order.
- Merge settings by key: module defaults, shipped settings, then user overrides. Keep `required`, identity and
  delivery options outside plugin settings. Disabling dispatch cannot undo import-time effects.
- Use distinct stable registration IDs for repeated instances, durable subscriptions and remembered requirements.
  Reject ambiguous duplicates. An inline observer without durable state need not invent an ID. Two registrations of
  one module get distinct settings, not private copies of module globals. Key shared state by registration.

Treat installed plugins as trusted code in v1. Give each callback only the information it needs and keep it
out of the credential-bearing execution context. Filtered event views are not a sandbox: even contained imports
can read run inputs. Do not claim isolation between plugins until the runtime boundaries have been tested.

## What a plugin can do

- **Observe** session start, resume, fork and end, prompts, model turns, tool calls and outcomes, and context
  changes. Distinguish a user interaction from each model turn within it. Emit structured events rather than
  asking plugins to tail an editable transcript.
- **Govern** resolved operations before they take effect. The trusted parent supplies guards and observers to
  the runtime. A guard may consult a scoped service and refuse an operation, never override a stricter refusal.
  A passive observer cannot approve work. A missing verdict is not an allow.
- **Provide** skills and explicit mlld functions for services such as decision lookup. Expose only the intended
  interface to model scripts. Keep recording, session binding and guard callbacks private to the parent.
- **Contribute named user actions** such as initializing a project, reviewing changes or invoking a skill.
  A terminal can present `/init` and `/review`; Fray can offer the same actions in a command palette. Clients
  choose the syntax. Registration alone neither runs the action nor exposes a new tool to the model.
- **Contribute context** through independently configurable, attributed additions: trusted static system prompt
  addenda, initial session context and runtime messages. Do not promote service responses to system instructions,
  fabricate user messages or rewrite history. Model-visible changes need separate review before implementation.
- **Ask** using native mlld `ask`, with the same origin and answer routing as the application. A plugin can wait
  for a response or let unrelated work continue. It decides whether an unanswered question still matters on resume.

### Scoped auxiliary inference

A plugin can request one bounded, tool-free model call, for example to answer a user's side question (`/btw`)
while the main interaction continues. The host binds the authorized account and spending limit without giving
credentials to the plugin. Send only explicitly selected input permitted for that provider. Do not inherit the
main provider conversation, steer the running turn or add the question or answer to working context.

Report usage separately and let the requester cancel just this call. With a fake provider, verify that an
account change before dispatch prevents the request and that a late answer cannot reach another session.

## Application lifecycle hooks

Firmhand dispatches these callbacks explicitly in mlld. One interaction can include several provider turns, each
with multiple tool calls. Use the application's [ordered events](native-application.md#commands-events-and-questions),
not transcript edits or one host's display updates. These names describe proposed boundaries, not a frozen API.

| Callback | When it fires and what it receives |
| --- | --- |
| `onSessionStarted` | A new session opens: verified session and instance identities. |
| `onSessionResumed` | An existing session reopens: identity and recovered checkpoint. |
| `onSessionForked` | A fork opens: new identity and permitted reference to its parent checkpoint. |
| `onSessionEnded` | Normal close or switch: instance and close reason, not deletion of history. |
| `onPromptSubmitted` | Input accepted: submission, interaction and kind, not proof of provider delivery. |
| `onTurnStarted` | A provider turn begins: interaction and turn IDs. |
| `onTurnCompleted` | The turn ends: turn ID, outcome and permitted usage, not necessarily the end of work. |
| `onToolCall` | A script is proposed: turn, batch slot, call and recorded attempt, not proof of execution. |
| `onToolResult` | An outcome is recorded: attempt, status and permitted result reference, even on refusal. |
| `onInterrupted` | Interruption is recorded: affected work and known or uncertain outcomes. |
| `onContextChanged` | A revision commits: previous and new revision, reason and authorized references. |

Pass **one event object** containing the recipient's permitted view, session and applicable correlation IDs,
registration identity where present and merged `settings`. Filter before dispatch, including metadata that might
reveal protected content. Do not include raw prompts or results by default. Visit registrations in resolved order
for each event and skip absent handlers. Keep the order of durable events independent of observer completion time.
A passive callback's return value cannot change the outcome, authorize work or count as a policy verdict.

The [Phase 4 acceptance test](../tests/agent/test_consumers.py) binds a [synthetic observer](../tests/agent/passive.mld)
without a plugin loader. At the private owners' command gates and close, a separate mlld reader pulls the current
instance's permitted events from the same source as the terminal, minimal Fray and headless JSON. It invokes the
observer once per event, not once per batch. These are observations of committed evidence, not synchronous hooks
before execution. The fixture advances its own cursor before calling the observer and ignores the return value.
It makes no promise about delivery latency, retries or catching up after a missed notification.

Compare durable references **within** one session. A narrower observer sees only its allowlisted, non-withheld
attempts and statuses, not the owner's cursor, submission IDs or neighboring slots. Acceptance does not prove
provider delivery; an attempt does not prove an effect. After a lost reply, an attempt can remain unknown while
the next slot was never started. Neither an offline read (even one denied access) nor reopening a session sends
old events to the observer. This test does not specify registration names, native operation hooks or plugin policy.

## Runtime hooks and guards

One `onToolCall` can cover a file read, an append and a command. To govern the append, the runtime must report
the **resolved operation inside the isolated child** before it takes effect. A top-level mlld `hook` or guard in
an imported module can affect the importer, but does not follow the model into `@mlld/run`. Native before/after
hooks can miss a denial or failure and do not cover every direct command. Never infer success from a hook pair,
parse the script to predict effects or inject wrappers into it.

For each covered operation, the proposed contract is:

1. **Check.** Respect runtime policy. Run applicable plugin guards in registration order; stop on refusal. No
   plugin can relax a stricter decision. A missing required verdict is not permission.
2. **Prepare.** After admission, wait for required preparation such as a checkpoint. An unavailable dependency
   follows the availability rules below. A refused operation needs no checkpoint.
3. **Execute once.** Only the runtime performs the admitted operation. Correlate it with its parent attempt and
   run, including when operations run concurrently. Admitting a command does not prove its effects.
4. **Observe.** Report the witnessed outcome, including refusal, failure or uncertainty, to authorized subscribers.
   Distinguish preparation failure from an attempted write. A later observer failure cannot undo a completed write.

Keep callback definitions, service handles and credentials in the trusted application. The child cannot choose,
replace or invoke the reviewers. Use the same runtime integration on both hosts; see
[dependencies](#dependencies-and-open-decisions).

## Session lifetime and availability

Use one long-lived mlld `execute` per [active instance](native-application.md#instance-and-session-lifetime).
Do not start one per callback or share a stateful `call` module across sessions.
The host authorizes the account, workspace and private storage. Firmhand checks ownership and lineage, loads
current configuration and initializes each registration once with the session identity and opening reason.
The plugin manages its own resources.

For example, the [Opgate recorder](https://opgate.io/gh/mlld-lang/mlld/firmhand/plugin-recorder) should reuse a
private MCP connection across turns. The host need not implement Opgate authentication or interpret receipts.
Keep recorder authority out of model scripts, event payloads and saved state.

On normal close or switch, notify plugins, run shutdown callbacks and dispose of resources before releasing
ownership. Cancellation or a crash may prevent cleanup. On resume, restore only permitted durable data from
plugin-owned tapes or files scoped to the session and registration. Reauthorize connections, even on the same
host. Never migrate live handles, pending questions or credentials with the session.

### Configuration errors and operational failures

`init.mld` and its imports are one program. Fail startup for that instance on syntax errors, missing imports,
invalid settings or malformed callbacks. Identify the import or registration and report the underlying error.
Do not build a fallback loader or supervise each plugin separately. Keep module top levels declarative;
perform fallible setup in initialization and handle recoverable errors with ordinary mlld `try`.

Native mlld operation hooks differ from Firmhand lifecycle callbacks. An ordinary hook error warns and execution
continues. An explicit `bail` in the hook or a helper ends execution even inside a `try` around the operation
([mlld #756](https://github.com/mlld-lang/mlld/issues/756)). A before-hook can prevent the operation; an after-hook
cannot undo its effects. Never replay a write just because the enclosing script failed.

The user, not the author, chooses whether a plugin is **required**. This governs operational availability, not
whether invalid code loads. On resume reconcile remembered requirements with current registrations. Treat a
missing required registration as unavailable. Apply the same rules at initialization and mid-session:

- **Optional:** notify the user and continue without the unavailable plugin.
- **Required:** pause affected work. Offer retry of readiness, continue without this plugin for this instance, or
  cancel. Record the authorized choice and any gap without changing personal configuration. In headless use,
  require an explicit host override to continue without coverage; otherwise stop or leave the request unresolved.

Only Firmhand can accept that override. A plugin or model cannot authorize it. **A policy refusal is final**,
not an outage. Record when coverage resumes; do not backdate enforcement.

| State | Behavior |
| --- | --- |
| Active | Run configured callbacks and checks. |
| Suspended | After a failed readiness check, retry readiness only. Offer to re-enable when healthy. |
| Disabled | Skip dispatch and polling. An explicit configuration disablement persists until changed. |

### Timeouts and cancellation

Bound the service request itself. An enclosing callback timeout can arrive **after** an MCP write finishes.
Even a service deadline bounds the wait, not the remote effect. On cancellation, stop new work and discard late
responses for another instance. Preserve known outcomes and mark uncertain effects unknown. Never retry the
operation to find out what happened. Require the [mlld #745 fix](https://github.com/mlld-lang/mlld/issues/745)
for non-idempotent stdio MCP calls; older clients could retry after losing a reply.

## Event delivery

Use the application's ordered events and recipient-specific views. Live progress can be missed. For durable
notifications, use a stable session and tape event identity. Correlate tool events with the owner-recorded
attempt and distinguish multiple operations and outcomes within it. Neither a provider call ID, an attempt alone
nor matching text identifies a unique event.

All three subscription options default to off:

- **Acknowledgment:** wait at an agreed boundary for confirmation and persist progress per registration and
  subscription. This is distinct from storage acknowledgment, a guard verdict or an answer to a question.
- **Redelivery:** permit another delivery of the same unacknowledged durable event. Recheck recipient access.
  The subscriber must deduplicate by stable identity, including after restart.
- **Catch-up (deferred):** deliver missed history after inactivity, subject to the recipient's permissions.

If a required recorder loses its reply and redelivery is off, apply availability rules to the recorder. With
redelivery enabled, resend only the notification, never the write, guard, preparation or provider request.
A recovered notification cannot establish that an offline guard ran. Reading history alone triggers no callbacks.

## Source evidence and provenance

A read, permission to return text and delivery to a provider are three different facts. A plugin should not have
to reconstruct them from a stream of notifications. The initial [source evidence contract][evidence] is:

1. **mlld establishes provenance.** Link an observed read and revision to its authorized output representation
   with a scoped reference outside child-supplied text. Possession does not grant access. Resolve it locally,
   offline, with a fresh check for the reader. An expired or unavailable reference is not positive evidence.
2. **Firmhand establishes delivery.** Trace the representation through redaction, clipping and context edits to the
   final logical provider input. Link the request attempt, account, branch and response to the operation the model
   requested. Preserve historical delivery separately from current availability. Unknown transport, continuation
   state or attribution cannot certify delivery. Delivery does not establish understanding.
3. **The plugin decides applicability.** For the first required-guide rule, count only the complete, directly
   rendered, permitted text of the required revision in the request that produced the decision. A digest, summary,
   clipped result or identical text from another source does not qualify. Prior delivery alone is insufficient.

A later rule could target a complete named section or definition, combine mapped fragments or accept a verified
prior briefing. Keep those policy choices distinct from the facts. Removing a guide from context changes the next
request, not the evidence for a previous one.

[evidence]: https://opgate.io/gh/mlld-lang/mlld/firmhand/source-evidence

## Opgate acceptance case

Use a disposable repository, a fake provider and a rule requiring a pinned skill before editing a file. Test a
local recorder first, then verify the adapter against Opgate. Opgate owns policy, receipts and Git integration.

1. Bind a private recorder to the authorized session and worktree. Open another session concurrently. Verify that
   events, decisions and connections do not cross and the model cannot invoke the recorder.
2. Run `const @guide = <SKILL.md>` and `show @guide.length`. Deny the edit before any mutation. Repeat with a
   different file containing identical bytes, a clipped result and withheld text. None proves delivery.
3. Run `show <SKILL.md>` and request an edit in the same script. Deny it: that read came after the model decision.
   Verify complete delivery in the next provider input, then allow the authorized edit requested by its response.
   Remove the guide before a later request or change its required revision. Deny the next edit but retain the earlier
   delivery record.
4. Distinguish two identical writes, even with a repeated provider call ID. Record a failed command inside a
   successful script separately from the script outcome.
5. Lose a recorder acknowledgment after a witnessed append. With redelivery enabled expect one physical append
   and one deduplicated record. Exercise outage, authorized waiver, explicit gap and recovery. Switch hosts and
   verify fresh authorization and a new connection before recording resumes.

## Workspace history acceptance case

Use a disposable worktree to test a plugin that provides snapshots, diffs and undo. The trusted host supplies
scoped file operations. A passive notification after a write is too late to guarantee a checkpoint.

1. Refuse an edit and verify no preparation runs. For allowed work spanning several batches, delay required
   checkpoint acknowledgment. No covered write may start before the checkpoint is ready. Fail preparation and
   verify affected work pauses. If the user explicitly waives coverage, do not claim undo for that gap.
2. Compare the files with the checkpoint. Viewing the diff, reopening the session or
   [revising working context](native-application.md#context-revisions-and-rewind) must not restore files.
3. Edit a changed file by hand. Request undo and verify the client shows the conflict. Cancellation leaves files
   untouched. Require explicit authorization for the selected restoration, including any overwrite, and preserve
   intervening edits for recovery. Record the restoration as a new effect, not a deletion of prior history.
4. Lose the reply after a restore changes a file. Resume and verify the outcome is reported as unknown and the
   restore is not repeated.

## Future plugin acceptance cases

These opt-in examples come after Opgate and workspace history. Test both offline with local fakes.

### Local task tracker with watches

1. Use a named action to save a task, a note on where to resume and references to two external trackers.
   Reopen the list in a new instance. Listing tasks must not run code from a tracker, poll it or call a model.
2. Explicitly start a bounded watch using a trusted mlld function. Compare revisions, preserve the last good
   reading on failure and flag a change for review. A changed tracker does not complete the task or wake a model.
3. Switch sessions during a check. Stop the watch and verify a late result cannot update the new session.

### Draft-only session observer

1. Subscribe to selected, permitted checkpoints with redelivery enabled. Use a user-set budget for
   [auxiliary inference](#scoped-auxiliary-inference) to draft a private decision note citing the source events.
   The observer cannot publish, steer the main session or turn a recorded instruction into new work.
2. Persist a cursor and drafts in plugin-owned storage. Redeliver the same checkpoint after restart and verify
   there is no second call or duplicate draft. Leave an interrupted request with uncertain outcome for inspection.
3. Disable the observer mid-turn. Its work stops without interrupting the main interaction.

## Dependencies and open decisions

[Research notes and test limits](https://github.com/mlld-lang/firmhand/issues/77) cover mlld `a7713618cf` and
`66d63d5043`. A working language primitive is not a shipped Firmhand plugin API.

| Capability | Evidence or remaining owner |
| --- | --- |
| Imports and dispatch | Verified inline, local and pinned offline registry callbacks, settings and overrides. |
| Resource lifetime | Verified independent live executions with a local fake MCP service, without nested boxing. |
| Recovery | Verified distinct tape attempts and deduplication with a synthetic observer, not production delivery. |
| Output and MCP | [mlld #747][baseline] adds ordered or redacted output and avoids lost-reply MCP replay. |
| Application hooks | Firmhand owns registration, event views, lifecycle, availability and acknowledgment progress. |
| Child operations | [mlld #746][ops]: parent review, reads and commands. [#754][writes]: native writes. |
| Source evidence | Need mlld's read-to-output link and Firmhand's provider-input correlation. |
| Deferred | Historical catch-up, fragment mapping, prior-briefing rules and per-plugin isolation. |

[baseline]: native-application.md#runtime-baseline
[ops]: https://github.com/mlld-lang/mlld/issues/746
[writes]: https://github.com/mlld-lang/mlld/pull/754

Open questions:

- Finalize registration IDs, shipped defaults and migration from JSON.
- Verify boxed MCP lifetime and private binding to Opgate's unlisted `opgate_log_event`. The audited client
  identifies as `mlld` and discovers listed tools. Test real authorization and reconnection without exposing it.
- Verify how trusted mlld callbacks consume child operation reviews without host-specific dispatch. Set deadline
  budgets, concurrency limits and cancellation behavior for outstanding acknowledgments and questions.

## Stretch goals

Project `init.mld` with separate executable trust, a fully bare core without defaults, plugin-specific capability
isolation using mlld policy, and UI extensions for the future mlld TUI are optional. Replacing an execution backend
is not required for Opgate v1; follow the [mlld shell work](https://github.com/mlld-lang/mlld/pull/748) separately.
