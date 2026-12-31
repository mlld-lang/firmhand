# Native Firmhand roadmap

The [native application](native-application.md) and [plugin architecture](plugins.md) share one roadmap.
Execution and handoff come first. Test the application interface with a synthetic callback, then move the
shipped clients onto that interface **before** building plugin configuration or a registry. Neither handoff nor
ordinary lifecycle hooks require child operation guards or source attribution.

## One application, replaceable hosts

Firmhand requires a [host](native-application.md#replaceable-host-contract), not the Python host specifically.
Keep the Python TUI. A different host must be able to run the same mlld application without installing Python
or reimplementing agent decisions.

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

Prove [one execution path](native-application.md#one-governed-execution-path) in private fixtures for both hosts.
Persist the batch and attempt before dispatch. Check, run a model-authored child and record the outcome on the
same project policy session. Keep the conversation writer lock throughout. Require durable acknowledgement
before advancing.

**Exit:** Compare hosted and native traces for clean and untrusted data, denied then allowed work, directory binding,
child isolation, ordered diagnostics, mixed protected/public output, timeout and cancellation. No diagnostic retries.
Verify [diagnostic influence](https://github.com/mlld-lang/mlld/issues/749) before claiming parity. Distinguish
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

After phase 4, move every shipped client onto the same mlld application before starting phase 5. The
[convergence research](https://github.com/mlld-lang/firmhand/issues/108) showed that a second host can supply
project policy and tape operations with the workspace box enabled. Turn that experiment into a permanent test
of the [host contract](native-application.md#replaceable-host-contract).

**Start without waiting for mlld.** Unify session ownership, recovery and governed execution. Integrate clients
against the same commands and permitted event views. Verify project and non-project workspaces, including a
standalone launch from a subdirectory with an independently authorized policy root. Refuse unsupported launches
until the owner can enforce the required grants.

- Anchor conversation storage independently of any enclosing project, including for web and ACP. Resume existing
  sessions where current readers and verification suffice. Document unsupported histories and refuse them without
  changing the originals. Do not build a one-time migration, reset policy or retain a legacy executor.
- Preserve snapshot and hook ordering, cancellation, output clipping and cache accounting. Keep permitted policy
  denials and command diagnostics in journals, not just provider text.

### Requirements for the production switch

**Both upstream capabilities block the production switch and retirement, not the start of convergence.** Verify
both on a supported mlld build before replacing the hosted runner:

- [Incremental child output (mlld #763)](https://github.com/mlld-lang/mlld/issues/763). An authorized web client
  sees a public progress line while the child is still running, without duplicate output at completion.
- [Execution status with redaction (mlld #764)](https://github.com/mlld-lang/mlld/issues/764). A client can
  distinguish a permitted timeout from an undisclosed outcome while still receiving permitted parts of mixed
  output. If the status itself is protected, it stays withheld.

If either capability is missing, wait. Do not replay a script, infer a timeout from elapsed time, weaken
redaction or ship a second execution path to compensate.

**Exit:** Run terminal, chat, headless, web, ACP and standalone (including Harbor staging) through shipped entry
points. Repeat the two-way handoff and lost-reply tests with a non-Python host, without swapping executor
classes or rewriting launchers. Delete the superseded hosted script runner, duplicate policy and recovery
decisions, and fallback switches. Keep host-specific I/O, transports and rendering.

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
