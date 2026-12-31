"""Store interactive provider views on the same conversation tape as the console."""
from __future__ import annotations

import contextlib
import json
import threading
import uuid
from pathlib import Path

from firmhand.runtime import agent, imagefiles

from .history import HistoryError, interpreter
from .sessions import conversation, has_history, pending_prefix, resume
from .workspace import bind_session, witness_checkpoint


def restore(host, binary, raw):
    # A native turn can leave a different editable view, an unanswered submission, or an open batch.
    # Never promote the working file to accepted history just because it exists.
    with conversation(binary, host.h) as history:
        meta = host.meta
        provider = host.cfg.get("provider") or "openai-responses"
        saved = resume(history, meta, provider=provider, raw=raw)
        info = agent.read_json(host.h / "session.json", {})
        host.project_evidence = bind_session(history, host.invocation, info, meta, restored=saved)
        host.verified = True
        host.withheld.update(history.withheld)
        host.last_account = saved.get("account_tag")
        host.input_recovery = saved.get("delivery")
        host.recovery = saved.get("recovery")
        source = saved["window"]["source"]
        if source == "view":
            host.items = host.redact(json.loads(raw)["items"])
            host.saved_len = host.recorded_length = host.rollback_at = len(host.items)
            host.saved_bytes = len(raw)
            return
        if host.recovery:
            host.meta.update(saved["meta"])
        fallback = saved.get("rollback")
        draft = pending_prefix(saved, meta, lambda: raw)
        view = history.pure("session-view.mld", "resumeView", provider=provider, items=host.redact(saved["items"]),
                            rollback=host.redact(fallback) if fallback is not None else None,
                            draft=host.redact(draft) if draft is not None else None, savedLen=saved["saved_len"])
        host.items = view["items"]
        host.rollback = view.get("rollback")
        host.edited_pending = host.rollback is not None
        host.saved_len = view["saved_len"]
        host.rollback_at = len(host.items)
        host.transcript_sha = meta.get("transcript_sha", "")
        host.saved_bytes = len(raw or b"")
        if source == "edit":
            host.load_transcript_if_edited(when="between turns", raw=raw)
            host.offline_notice = host.notes.pop()
        if host.recovery:
            host.recovery = (host.recovery, saved["items"], host.last_account)


def verify_writer(host, history, *, create=False):
    """Repeat the read-only checks on every writer acquisition, including admission before the worker."""
    info = agent.read_json(host.h / "session.json", {})
    disk = agent.read_json(host.state_dir / "meta.json", None)
    if history.session != host.history_key:
        raise HistoryError("Invalid history destination")
    fields = ("session_id", "turn", "mlld_session", "mlld_parent_session", "mlld_store", "stream_account")
    if disk is not None and any(disk.get(k) != host.meta.get(k) for k in fields):
        raise HistoryError("Session changed before input acceptance")
    if has_history(host.h):
        if not disk:
            raise HistoryError("Missing session metadata")
        saved = resume(history, disk)
        if saved.get("account_tag") != host.last_account:
            raise HistoryError("Session account changed before input acceptance")
        host.project_evidence = bind_session(history, host.invocation, info, disk, restored=saved)
    elif host.verified or host.meta.get("native_owner"):
        raise HistoryError("Missing verified conversation history")
    elif create:
        if host.meta.get("mlld_store") or host.meta.get("mlld_session"):
            raise HistoryError("Missing verified conversation history")
        if not host.granted and Path(host.cfg.get("workdir") or host.invocation).resolve() != host.invocation:
            raise HistoryError("Session workspace does not match the invocation")
        host.project_evidence = bind_session(history, host.invocation, info, host.meta)
        host.save_meta()
        host.verified = True


class StreamInputs:
    """Append private transport evidence under the same lock and tape as the active conversation."""

    def __init__(self, host, account, recipient):
        self.host = host
        self.binding = dict(recipient=recipient, session=host.h.name, cache=host.meta["session_id"], account=account)
        self.lock = threading.RLock()
        self.stack = contextlib.ExitStack()
        self.history = self.state = None
        self.broken = self.batch_open = False
        self.staged = []
        self.names = {}
        self.request = None
        self.live = {}

    def begin(self, draft):
        # Transfer the open writer to the worker. Reopening it would split the owner run and allow a
        # competing submission between acceptance and the first request, or between queued follow-ups.
        with contextlib.ExitStack() as stack:
            stack.enter_context(agent.StreamHost._session_lock(self.host))
            with contextlib.suppress(FileExistsError):
                with (self.host.h / "mlld-config.json").open("x", encoding="utf-8") as config:
                    config.write("{}")
            self.history = stack.enter_context(conversation(interpreter(), self.host.h))
            self.binding["resuming"] = has_history(self.host.h)
            verify_writer(self.host, self.history, create=True)
            if not self.history.tape:
                self.history.open()
            if self.host.recovery:
                Recorder(self.host, self.history, self.binding["account"])
            self.accept(draft)
            self.staged.append(draft.id)
            self.stack = stack.pop_all()

    def apply(self, function, **args):
        with self.lock:
            if self.broken:
                raise HistoryError("Unconfirmed streaming checkpoint")
            self.broken = True
            plan = self.history.pure("app/stream-owner.mld", function, state=self.state, **args)
            self.history.record(plan["records"])
            self.state = plan["state"]
            self.broken = False
            return plan

    def record(self, phase, **fields):
        self.apply("streamEvidence", binding=self.binding, change=dict(phase=phase, **fields))

    def command(self, op, **message):
        return self.apply("streamCommand", binding=self.binding, op=op, message=message, turn=self.host.meta["turn"])

    def accept(self, draft):
        images = [dict(type="input_image", image_url=imagefiles.store(self.host.h, data), detail="auto")
                  for _, data in draft.images]
        plan = self.command("steer" if self.state else "submit", text=draft.text, images=images)
        draft.id = plan["input_id"]
        self.names[draft.id] = [name for name, _ in draft.images]
        # Before turn one delivery is the only durable account witness, even if the worker stops.
        if not self.host.meta["turn"]:
            self.host.last_account = self.binding["account"]

    def finish(self, status):
        with self.stack:
            if self.batch_open:
                raise HistoryError("Unconfirmed streaming batch")
            receipt = dict(session=self.host.h.name, instance=self.state["instance"],
                           interaction=self.state["interaction"], input_id=self.state["submission"])
            plan = self.apply("finishStream", turn=self.host.meta["turn"], status=status)
        recovery = dict(recipient=self.binding["recipient"], account_tag=self.binding["account"], view=plan["delivery"])
        with conversation(interpreter(), self.host.h) as reader:
            return recovery, reader.client_final(self.binding["cache"], "json", receipt)

    def sending(self):
        if self.staged:
            self.request = uuid.uuid4().hex
            self.record("sending", ids=list(self.staged), attempt=self.request)

    def received(self):
        if self.request:
            self.record("delivered", ids=self.staged, attempt=self.request)
            self.staged = []
            self.request = None

    def steer(self, phase, row):
        key = row.queue_id
        if not key:  # Shared shell output is not an editable submission.
            return
        if phase == "sending":
            self.live[key] = uuid.uuid4().hex
        self.record(phase, ids=[key], attempt=self.live[key])
        if phase != "sending":
            del self.live[key]


class Recorder:
    def __init__(self, host, history, account):
        self.host, self.history = host, history
        history.withheld = host.withheld
        self.account = account
        if history.session != host.history_key:
            raise HistoryError("Invalid history destination")
        if host.recovery:
            self.open()
            history.recover(*host.recovery)
            host.recovery = None

    def open(self):
        if not self.history.tape:
            self.history.open()

    def revise(self):
        self.output = self.calls = self.prompts = self.tail = []
        self.view_size = 0
        self.status = None
        self.start = len(self.host.items)
        self.usage = dict(tokens={}, cost=0)
        self.counters = ["model_calls", "input_tokens", "output_tokens", "cached_tokens", "cache_write_tokens",
                         "reasoning_tokens", "last_context_tokens"]
        self.save("replace")

    def begin(self, turn, action):
        host = self.host
        refused = turn.disposition == "refused"
        self.output = [] if refused else turn.output
        self.view_size = 0 if refused else len(turn.items)
        self.calls = [] if refused else [call["call_id"] for call in turn.calls]
        self.usage = dict(tokens=turn.tokens, cost=action["cost"])
        self.counters = list(action["totals"])
        self.start = len(host.items)
        self.tail = list(host.prompt_tail)
        self.prompts = host.items[self.start - len(self.tail):]
        self.status = turn.response.get("status")
        if action["checkpoint"] in ("batch_append", "batch_replace"):
            self.save(action["checkpoint"])
            host.save_meta()

    def save(self, mode, *, interrupted=False):
        pending = mode in ("batch_append", "batch_replace")
        host, meta = self.host, self.host.meta
        closing = self.calls and not pending
        selection = dict(model=host.cfg.get("model") or "", effort=host.cfg.get("reasoning_effort"))
        counters = self.counters + ["cache_keepalives", "cache_keepalive_cost_usd"]
        totals = {k: meta[k] for k in counters if k in meta}
        batch = dict(turn=meta["turn"], usage=dict(self.usage, totals=totals), calls=self.calls, selection=selection)
        # Keep append traffic proportional to the new rows. No previous history or fallback enters the live loop.
        rows = host.items if mode in ("replace", "batch_replace") else host.items[self.start:]
        window = dict(rows=host.redact(rows), status=self.status, outputSize=self.view_size,
                      output=[] if closing else self.output,
                      prompts=[] if closing else self.prompts, tail=[] if closing else self.tail)
        fallback = host.rollback if host.edited_pending else None
        digest = None if pending or interrupted else host.transcript_sha
        records = self.history.pure("session-view.mld", "viewCheckpoint", provider=host.provider.name, batch=batch,
                                    mode=mode, window=window, account=self.account,
                                    rollback=host.redact(fallback) if fallback is not None else None,
                                    hidden=sorted(host.withheld), digest=digest)
        kind = "firmhand.batch" if pending else "firmhand.context"
        if not records or records[-1].get("type") != kind or records[-1]["data"].get("turn") != meta["turn"]:
            raise HistoryError("Invalid session checkpoint")
        self.open()
        if host.project_evidence and closing:
            host.project_evidence = witness_checkpoint(self.history, host.project_evidence, records)
        self.history.record(records)
        if host.inputs:
            host.inputs.batch_open = pending
        host.last_account = self.account
        if not pending:
            host.committed_sha = host.transcript_sha
            host.recorded_length = len(host.items)
