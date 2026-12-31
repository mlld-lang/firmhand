"""Store interactive provider views on the same conversation tape as the console."""
from __future__ import annotations

import contextlib
import json
import threading
import uuid

from firmhand.runtime import agent, imagefiles

from .history import HistoryError, interpreter
from .sessions import conversation, pending_prefix, resume


def restore(host, binary, raw):
    # A native turn can leave a different editable view, an unanswered submission, or an open batch.
    # Never promote the working file to accepted history just because it exists.
    with conversation(binary, host.h) as history:
        meta = host.meta
        provider = host.cfg.get("provider") or "openai-responses"
        saved = resume(history, meta, provider=provider, raw=raw)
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


class StreamInputs:
    """Append private transport evidence under the same lock and tape as the active conversation."""

    def __init__(self, host, account, recipient):
        self.host = host
        self.scope = dict(recipient=recipient, session=host.h.name, cache=host.meta["session_id"], account_tag=account,
                          instance=uuid.uuid4().hex, interaction=uuid.uuid4().hex)
        self.lock = threading.RLock()
        self.history = None
        self.staged = []
        self.events = []
        self.names = {}
        self.request = None
        self.live = {}

    @contextlib.contextmanager
    def hold(self, session_lock):
        # Admission precedes the worker, and another message can arrive between follow-up turns.
        # During submit the UI shares the worker's writer rather than opening a second tape.
        stack = contextlib.ExitStack()
        try:
            with self.lock:
                stack.enter_context(session_lock)
                # Never let an enclosing workspace become the tape root for a private web session.
                with contextlib.suppress(FileExistsError):
                    with (self.host.h / "mlld-config.json").open("x", encoding="utf-8") as config:
                        config.write("{}")

                tape = stack.enter_context(conversation(interpreter(), self.host.h))
                tape.open()
                self.history = tape
            yield
        finally:
            with self.lock:
                self.history = None
                stack.close()

    def record(self, phase, **fields):
        with self.lock, contextlib.ExitStack() as stack:
            if not self.history:
                stack.enter_context(self.hold(agent.StreamHost._session_lock(self.host)))
                meta = agent.read_json(self.host.state_dir / "meta.json", None)
                if not meta:
                    self.host.save_meta()
                elif meta.get("session_id") != self.scope["cache"] or meta.get("turn") != self.host.meta["turn"]:
                    raise HistoryError("Session changed before input acceptance")
            fact = dict(self.scope, phase=phase, **fields)
            self.history.record([dict(kind="event", type="firmhand.input", data=fact)])
            self.events.append(dict(producer="host", payload=dict(data=fact)))

    def recovery(self):
        # Project only acknowledged facts, with exactly the same reducer as a fresh owner.
        with self.host.private_planner() as planner:
            return planner.pure("app/delivery.mld", "restoreInputs", events=self.events,
                                session=self.scope["session"], cache=self.scope["cache"])

    def accept(self, draft):
        parts = [dict(type="input_image", image_url=imagefiles.store(self.host.h, data), detail="auto")
                 for _, data in draft.images]
        self.record("accepted", input_id=draft.id, text=draft.text, images=parts)
        self.names[draft.id] = [name for name, _ in draft.images]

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
        self.history.record(records)
        host.last_account = self.account
        if not pending:
            host.committed_sha = host.transcript_sha
            host.recorded_length = len(host.items)
