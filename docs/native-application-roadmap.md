# Native Firmhand roadmap

The [design](native-application.md) defines the behavior. This roadmap defines the order and the evidence needed to
finish each phase. For current work, see the [native board](https://github.com/orgs/mlld-lang/projects/1/views/2)
and the issues in each milestone. Use the [tracking workflow](../CONTRIBUTING.md#tracking-work) for updates.

Estimates are initial hours of active work for one agent, including local verification, not delivery dates. They
exclude review queues and upstream waits. Revisit estimates when splitting the next phase into issues. The first
three phases target a working handoff in **16–32 hours**; all six total **30–60 hours**.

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

## [4. Application interface](https://github.com/mlld-lang/firmhand/milestone/4) · 6–12 hours

Build [commands, events and questions](native-application.md#commands-events-and-questions) on the proven handoff.
Verify [child question forwarding](https://github.com/mlld-lang/mlld/issues/750) separately from policy reviews.

**Exit:** Submit, steer, interrupt and resume return explicit outcomes. Terminal, Fray and headless JSON derive
permitted views from the same events. Correlate answers to authorized recipients, handle unavailable answers safely
and distinguish delivered, undelivered and uncertain inputs without automatic resubmission.

## [5. Callable Firmhand](https://github.com/mlld-lang/firmhand/milestone/5) · 2–4 hours

Expose [one bounded interaction](native-application.md#calling-firmhand-from-mlld) to an mlld caller. The caller
controls cancellation and continuation; the internal agent loop stays private.

**Exit:** Two independent reviews fork from one verified checkpoint with separate usage accounting. Compare one with
the terminal under a fake provider. Return only permitted results and durable references. No model delegation tool.

## [6. Context and activity](https://github.com/mlld-lang/firmhand/milestone/6) · 6–12 hours

Build [context revisions and recall](native-application.md#context-revisions-and-rewind) and
[nested activity](native-application.md#activity-within-a-tool-call) on durable identities and event views.

**Exit:** Revisions and forks preserve policy history and never restore files implicitly. After a restart, recall
cited evidence offline or report a pruned source unavailable. Concurrent calls produce the same results and durable
ordering with no viewer, a slow viewer or a reconnecting viewer, without exposing restricted activity.
