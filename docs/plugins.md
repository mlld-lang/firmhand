# Firmhand plugin architecture

**Design target, not installation instructions.** Build on the [native application](native-application.md) once
both hosts can use the same governed workspace path. Opgate is the first integration, not a special dispatch path.

A plugin is an mlld module. A user can start with a callback in personal configuration, extract it into a local
module, then publish it through mlld's registry. Use MCP for external services rather than inventing another
plugin protocol. The model keeps one tool, `mlld`, and writes ordinary scripts whether or not Opgate is active.

## Configuration and composition

Proposed entry point: `$FIRMHAND_HOME/init.mld` (normally `~/.firmhand/init.mld`). Ship defaults as mlld and let
users extend or override them. Move built-ins such as skill discovery onto the same interfaces incrementally.
Keep machine-managed state, credentials and session history separate. Firmhand never rewrites the user's program.

Firmhand can ship a standard set of plugins enabled by default. They use the same interfaces as user-installed
plugins. Shipping a plugin does not make it a core dependency or mark it required for a session.

For example, this illustrates composition, **not a settled API or an available package**:

```mlld
import { @opgate } from @opgate/firmhand
exe @finished(event) = [ log `Finished turn ${@event.turn}` ]
const @plugins = [
  { plugin: @opgate, required: true },
  { onTurnCompleted: @finished }
]
export { @plugins }
```

The mlld audit verified local imports, lists of executable callbacks and a module-owned callback registry.
The registration syntax, configuration migration from JSON and exact shape of the defaults remain open.
A repository may inform a decision in personal configuration, but cannot install or activate executable code
on its own. Trusting project instructions or skills is not consent to run project configuration.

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

## Session lifetime and availability

Initialize each plugin once per application instance with the session identity and reason for opening it.
Keep live resources scoped to that instance. The plugin can use mlld state, tapes or files for its own data;
there is no separate Firmhand plugin database. Closing or switching sessions ends the instance.

The user, not the plugin author, chooses whether a plugin is **required**. On resume load current configuration
but remember previously required plugins. A missing requirement must not silently disappear on another host.
Use the same rule at startup and mid-session, including when a running plugin reports an unavailable service.

- **Optional:** notify the user and continue without the unavailable plugin.
- **Required:** pause affected work. Offer retry, continue without this plugin for this instance, or cancel.
  Record the user's choice and any coverage gap without changing personal configuration. Headless continuation
  without the plugin requires an explicit override from the authorized host. Otherwise leave the request unresolved
  or stop. Never retry an operation whose outcome is unknown.

This exception is for **unavailability**, not a policy denial. Only Firmhand can accept an authorized override;
a plugin or model cannot ask itself for permission. Record when coverage resumes; do not backdate enforcement.

| State | Behavior |
| --- | --- |
| Active | Run configured callbacks and checks. |
| Suspended | After a failed readiness check, retry readiness only. Offer to re-enable when healthy. |
| Disabled | Load failure, crash or explicit disablement. No polling; reload explicitly or start a new instance. |

A readiness probe must not replay the failed operation. An explicit configuration choice to disable a plugin
persists until the user changes it; a temporary availability override does not carry over to the next instance.

## Event delivery

Use the application's ordered events and recipient-specific views. All three subscription options default to off:

- **Acknowledgment:** wait for confirmation before advancing past the agreed boundary.
- **Redelivery:** permit another delivery of the same unacknowledged durable event, never another execution.
- **Catch-up (deferred):** deliver missed history after inactivity, subject to the recipient's permissions.

Use stable tape identities for durable events. Track acknowledged progress for subscriptions that need it.
Subscribers that opt into repeat delivery must deduplicate by identity. If a required recorder loses its reply
and redelivery is off, handle the unavailable recorder, not the already executed write. A recovered notification
cannot establish that an offline guard ran. No automatic historical replay in v1.

## Opgate acceptance case

Use a disposable repository with a rule requiring the model to read a pinned skill before editing a file.

1. Bind a recorder to this session and worktree. Open another session concurrently and verify that their events,
   decisions and service connections do not cross. Confirm the model cannot invoke the private recording interface.
2. Run `const @guide = <SKILL.md>` followed by `show @guide.length`. The runtime accessed the file, but the model
   did not receive its contents. Deny the protected edit before the file changes.
3. Run `show <SKILL.md>`. Only count full delivery if the permitted text reaches the model in a subsequent request.
   Check clipped, withheld and edited-out results. An edit authored in the same script cannot rely on that read.
4. After full delivery, allow the next authorized edit. Correlate the concrete operation and outcome with the
   session, model turn, tool call, run and attempt. Distinguish two identical writes. Record a failed command
   inside a successful script separately from the script outcome. Command admission does not prove every side
   effect of a subprocess.
5. Lose the recorder reply after a witnessed append. Verify one append, an explicit gap if coverage is waived,
   and no duplicate record on opted-in redelivery. Exercise a readiness failure, recovery and session switch.

Firmhand supplies the facts. Opgate owns policy interpretation, evidence extraction, receipts and Git integration.
Test against a local fake first, then verify the adapter against Opgate itself. No real model calls are needed.

## Workspace history acceptance case

Use a disposable worktree to test a plugin that provides snapshots, diffs and undo. The trusted host supplies
scoped file operations. A passive notification after a write is too late to guarantee a checkpoint.

1. Run one interaction with several tool batches. Delay checkpoint acknowledgment and verify that no operation
   covered by the checkpoint can change files before it is ready. If preparation fails, apply the availability
   rules above. Never claim undo coverage for work that proceeded without a checkpoint.
2. Compare the files with the checkpoint. Viewing the diff, reopening the session or
   [revising working context](native-application.md#context-revisions-and-rewind) must not restore files.
3. Edit a changed file by hand. Request undo and verify the client shows the conflict. Cancellation leaves files
   untouched. Require explicit authorization for the selected restoration, including any overwrite, and preserve
   intervening edits for recovery. Record the restoration as a new effect, not a deletion of prior history.
4. Lose the reply after a restore changes a file. Resume and verify the outcome is reported as unknown and the
   restore is not repeated.

## Dependencies and open decisions

- [mlld #746](https://github.com/mlld-lang/mlld/issues/746): launch-scoped guards and observers for child
  operations. A parent-only guard does not govern a child write. Do not parse script text or inject wrappers.
- [mlld #747](https://github.com/mlld-lang/mlld/pull/747) addresses ambiguous MCP outcomes and safe output views,
  not guard installation or proof of delivery. Decide how to link a projected span to an actual provider input
  without exposing protected contents. See [#730](https://github.com/mlld-lang/mlld/issues/730).
- Agree with Opgate on a Firmhand adapter and trusted session binding. The audited mlld MCP client identifies
  itself as `mlld` and discovers listed tools. `opgate_log_event` is intentionally unlisted. How should a plugin
  bind the recorder across requests and reconnects without publishing that capability to model scripts?
- Specify ordering, timeout and cancellation for multiple guards and acknowledged subscribers, and how a host
  handles outstanding questions on interruption. Keep transport retries distinct from event redelivery.

## Stretch goals

Project `init.mld` with separate executable trust, a fully bare core without defaults, plugin-specific capability
isolation using mlld policy, and UI extensions for the future mlld TUI are optional. Replacing an execution backend
is not required for Opgate v1; follow the [mlld shell work](https://github.com/mlld-lang/mlld/pull/748) separately.
