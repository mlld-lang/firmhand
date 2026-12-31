# Native Firmhand roadmap

The [native application](native-application.md) and [plugin architecture](plugins.md) share one roadmap.
Execution and handoff come first. Test the application interface with a synthetic callback, then move the
shipped clients onto that interface **before** building plugin configuration or a registry. Neither handoff nor
ordinary lifecycle hooks require child operation guards or source attribution.

## One application, replaceable hosts

The Firmhand application must run in mlld without a Python installation. Keep the Python TUI and host.
Require a [host](native-application.md#replaceable-host-contract) to supply capabilities missing from mlld,
not a specific implementation. Another host must not need to import Python or reimplement agent decisions.

**Migration includes removal.** Private fixtures prove behavior, not adoption. For each replacement, name the
production callers, verify them through their shipped entry points and delete the superseded implementation.
Give any temporary parallel path an explicit removal point. Build new behavior once on the shared path.

See the [native board](https://github.com/orgs/mlld-lang/projects/1/views/2) and milestone issues for current work.
Follow the [tracking workflow](../CONTRIBUTING.md#breaking-down-a-phase) to split and estimate each upcoming phase.
Milestone links follow the work, not the phase number.

Estimates cover one agent's active work and local verification, excluding review queues and upstream waits. The
first three phases target a working handoff in **16–32 hours**. Estimates for expanded phases cover only the
original application scope. Estimate plugin work when planning each phase, including integration tests.

## [1. Acceptance harness](https://github.com/mlld-lang/firmhand/milestone/1) · 2–4 hours

Build the [lost-reply test](native-application.md#first-acceptance-test-hand-off-a-session-after-a-lost-reply)
before changing execution. Start with the [terminal control](https://github.com/mlld-lang/firmhand/issues/21).
Use the same fixture for the [minimal Fray host](https://github.com/mlld-lang/firmhand/issues/22) and the
[interrupted append](https://github.com/mlld-lang/firmhand/issues/23). Fray is a consumer, not a dependency.

**Exit:** The uninterrupted non-project control runs under both hosts. A deterministic stop leaves a committed read,
one physical append without a recorded result, and an untouched third slot. The fixture captures the exact session
and provider input for comparison. Do not relax standalone project refusal to make the harness pass.

## [2. Governed execution](https://github.com/mlld-lang/firmhand/milestone/2) · 8–16 hours

Use [one execution path](native-application.md#one-governed-execution-path) for both hosts. Persist the batch and
attempt before dispatch. Check, run a model-authored child and record the outcome on the same project policy session.
Keep the conversation writer lock throughout. Require durable acknowledgement before advancing.

**Exit:** Compare hosted and native traces for clean and untrusted data, denied then allowed work, directory binding,
child isolation, ordered diagnostics, mixed protected/public output, timeout and cancellation. No diagnostic retries.
Resolve [diagnostic influence](https://github.com/mlld-lang/mlld/issues/749) before claiming parity. Distinguish
project classifications from parent restrictions and from the bytes actually sent to a provider.

## [3. Session handoff](https://github.com/mlld-lang/firmhand/milestone/3) · 6–12 hours

Implement [session ownership and recovery](native-application.md#instance-and-session-lifetime). Run the phase 1
scenario in a project in **both directions** with a newer decoy session present.

**Exit:** Verify identity and lineage, reject the wrong account before any request, exclude competing writers and
compare the next provider input. Preserve the read, report the append as unknown without repeating it, and leave the
third call not started. Keep the non-project control passing. Prove this before freezing an application API.

## [4. Application interface](https://github.com/mlld-lang/firmhand/milestone/4) · 6–12 hours before plugin checks

Build [commands, events and questions](native-application.md#commands-events-and-questions) on the proven handoff.
Verify [child question forwarding](https://github.com/mlld-lang/mlld/issues/750) separately from policy reviews.
Use a synthetic mlld callback to test the [event contract](plugins.md#application-lifecycle-hooks) without loading
personal configuration. Expose [authorized history](https://github.com/mlld-lang/firmhand/issues/28) for offline reads.

**Exit:** Submit, steer, interrupt and resume return explicit outcomes. Terminal, Fray, headless JSON and the test
callback see permitted views of the same ordered events, with matching durable identities and no restricted metadata.
Reading history never invokes the callback. Correlate answers to authorized recipients, handle unavailable answers
safely and distinguish delivered, undelivered and uncertain inputs without automatic resubmission.

## Production convergence and retirement

Complete this work after phase 4 and before phase 5. Start the
[convergence investigation](https://github.com/mlld-lang/firmhand/issues/108) alongside phase 4. Use its findings
to split and estimate the work:

- Specify the commands, events, grants and acknowledgments a host must provide or consume. Identify decisions
  that still depend on Python and move them into the application.
- Compare the hosted executor with the native governor. Account for hooks, snapshot ordering, cancellation,
  diagnostics, protected output, timeouts and usage. For each gap, identify host I/O to keep, behavior to move
  into Firmhand, or a missing mlld capability demonstrated by a minimal test. Call out intentional removals.
- Run a project from the standalone launcher without Python. Verify an authorized root distinct from the invocation
  directory, policy continuity, forks and handoff. Report blockers and refuse unsupported launches rather than
  bypassing policy. Exercise non-project workspaces too.
- Resume existing sessions where current readers and verification suffice. Document unsupported histories and
  refuse them without modifying the originals. Do not build a one-time migration, reset policy or keep an old
  executor for compatibility. New sessions must still pass the phase 3 recovery tests.

Before switching callers, compare what users see **during** a tool call as well as the final result. The hosted
runner streams permitted output to a log the web client follows. The native child returns effects at completion.
Its redacted view can release mixed output but withhold the cause of failure, including a timeout. Decide whether
to require runtime support for these behaviors or explicitly change the client contract. Never replay a call,
expose withheld metadata or infer a timeout from elapsed time.

Preserve structured policy denials and released command diagnostics in journals, not just provider text. Verify
snapshot and hook ordering, cancellation, clipping and cache charges through the final adapters. Bind conversation
storage independently of any enclosing project for streaming clients as well as terminal and standalone.

**Exit:** Exercise terminal, chat, headless, web, ACP and standalone (including Harbor staging) through shipped
entry points. Run the handoff and lost-reply cases without swapping executor classes or rewriting launcher files.
Demonstrate a second host with no Python dependency. Remove the old hosted script runner, duplicate policy and
recovery decisions, and fallback switches. Keep host-specific I/O, transports and rendering. A blocked path is
not evidence of convergence.

Implement [session scratch](https://github.com/mlld-lang/firmhand/issues/26) once the shared executor is in use.
Keep scratch optional for handoff and independent of the retirement criteria.

## 5. Configuration, plugins and lifecycle hooks

Implement [personal configuration and composition](plugins.md#configuration-and-composition) in the shared
application. Dispatch inline, local and registry callbacks on both hosts. Support named actions, skills and
attributed context, subject to separate review of model-visible changes. Exercise the same interface with a
shipped default such as skill discovery. Do not require Opgate or a new runtime guard to use a turn hook.

**Exit:** Verify registration order, settings and disabled defaults. Invalid configuration fails startup with a
useful diagnostic. An optional service outage is reported; a required outage pauses affected work. Verify private
resource reuse across turns, cleanup on switch and fresh authorization on resume with a local fake service.

## [6. Callable Firmhand](https://github.com/mlld-lang/firmhand/milestone/5) · 2–4 hours before plugin checks

Expose [one bounded interaction](native-application.md#calling-firmhand-from-mlld) to an mlld caller. The caller
controls cancellation and continuation; the internal agent loop stays private.

**Exit:** Two independent reviews fork from one verified checkpoint with separate usage accounting. Compare one with
the terminal under a fake provider. Initialize configured plugins in each fork and prove that cancelling one cannot
affect the other's resources. Return only permitted results and durable references. No model delegation tool.

## [7. Context and activity](https://github.com/mlld-lang/firmhand/milestone/6) · 6–12 hours before plugin checks

Build [context revisions and recall](native-application.md#context-revisions-and-rewind) and
[nested activity](native-application.md#activity-within-a-tool-call) on durable identities and event views.
The [folding operation](https://github.com/mlld-lang/firmhand/issues/27) must work without a plugin installed.

**Exit:** Revisions and forks preserve policy history and never restore files implicitly. A test hook observes a
committed revision without confusing historical delivery with current input. After a restart, recall cited evidence
offline or report a pruned source unavailable. Concurrent calls produce the same results and durable ordering with
no viewer, a slow viewer or a reconnecting viewer, without exposing restricted activity.

## 8. Runtime governance, evidence and reliable delivery

Connect [operation guards and observers](plugins.md#runtime-hooks-and-guards) to the shared execution path as
[mlld support](plugins.md#dependencies-and-open-decisions) becomes available. Independent work on subscription
progress and [redelivery](plugins.md#event-delivery) can overlap earlier phases once durable event views exist.
Do not block the application interface on upstream operation coverage.

**Exit:** On both hosts, distinguish refusal, failed preparation, execution and unknown outcomes for covered
operations. Verify read attribution, native write review and command outcomes.
Link [authorized source evidence](plugins.md#source-evidence-and-provenance) to the exact provider input and
originating response. Lose an acknowledgment, restart and redeliver only the notification to an opted-in
subscriber. Confirm deduplication and no repeated operation or provider call.

## 9. Opgate and workspace history acceptance

Exercise the shared interfaces with the [Opgate recorder](plugins.md#opgate-acceptance-case) and
[workspace history](plugins.md#workspace-history-acceptance-case). Use disposable worktrees, local fakes and
both hosts. Verify the Opgate adapter separately. Keep service policy and snapshot logic out of the core.

**Exit:** A protected edit requires complete delivery of the required revision to the deciding request. An identical
copy or earlier briefing alone fails. Verify private reconnection after handoff. Require a checkpoint before a
covered write, surface conflicts on explicit undo and never repeat an uncertain restore. Neither plugin needs a
host-specific dispatch path.
