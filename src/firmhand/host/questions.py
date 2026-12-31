"""Private, instance-scoped transport for native person questions, not chat or reviews."""
from __future__ import annotations

import threading
import time
import uuid
from copy import deepcopy
from dataclasses import dataclass

from ..runtime.mlldlive import LiveMlld, Request


@dataclass(frozen=True)
class QuestionRef:
    session: str
    instance: str
    origin: str
    request_id: int
    ask_id: str


@dataclass(frozen=True)
class QuestionRoute:
    """The owner binds one known asker and local recipient handles before dispatch."""

    owner: Questions
    origin: str
    present_to: tuple[object, ...]
    responder: object | None
    timeout_ms: int = 30_000


@dataclass(frozen=True)
class _Pending:
    request: Request
    view: dict
    expires_ms: int


class Questions:
    def __init__(self, live: LiveMlld, session: str):
        self.live = live
        self.session = session
        self.instance = uuid.uuid4().hex
        self._lock = threading.Lock()
        self._closed = False
        self._active: dict[Request, QuestionRoute] = {}
        self._pending: dict[QuestionRef, _Pending] = {}

    def start(self, live, route, options):
        with self._lock:
            if self._closed or live is not self.live or route.owner is not self or not route.origin:
                raise ValueError("Inactive question binding")
            # Never promote a forwarded flag or a host ask from a reused launch packet into a grant.
            binding = options.get("workspaceRun", {})
            if "asks" in options or "forwardQuestions" in binding:
                raise ValueError("Conflicting question transports")
            params = dict(options)
            if route.origin == "workspace":
                if binding.get("author") != "model":
                    raise ValueError("Expected a model workspace binding")
                params["workspaceRun"] = dict(binding, forwardQuestions=True)
            if route.responder is not None:
                params.update(asks="host", askTimeoutMs=route.timeout_ms)
            req = live.request("execute", **params)
            self._active[req] = route
            return req

    def receive(self, req, frame):
        ask = frame["guard_ask"]
        key = ask.get("askId")
        # Reviews use the same wire method. Even presenting one would expose operation arguments.
        if (type(frame.get("requestId")) is not int or frame["requestId"] != req.id
                or not isinstance(key, str) or not key or ask.get("source") != "person"):
            raise ValueError("Unexpected native question")
        with self._lock:
            if self._closed:
                return
            route = self._active[req]
            if route.origin == "workspace":
                if (ask.get("origin") != "workspace" or ask.get("menu") != "agent"
                        or not all(item.get("agentWritten") is True for item in ask["question"] + ask["options"])):
                    raise ValueError("Unexpected workspace question")
            elif "origin" in ask:
                raise ValueError("Unexpected question origin")
            ref = QuestionRef(self.session, self.instance, route.origin, req.id, key)
            if route.responder is None or ref in self._pending:
                raise ValueError("Unexpected native question")
            view = {k: ask[k] for k in ("question", "options", "menu", "freeText")}
            self._prune()
            self._pending[ref] = _Pending(req, view, frame["timestamp"] + route.timeout_ms)

    def _prune(self):
        # mlld can catch a timeout and keep running, even asking again on the same request.
        now = time.time_ns() // 1_000_000
        self._pending = {ref: wait for ref, wait in self._pending.items()
                         if wait.expires_ms > now and not wait.request.done.is_set()
                         and wait.request.cancelled_at is None and wait.request.proc is self.live.proc}

    def pending(self, recipient):
        with self._lock:
            self._prune()
            return {ref: deepcopy(wait.view) for ref, wait in self._pending.items()
                    if any(recipient is client for client in self._active[wait.request].present_to)}

    def answer(self, recipient, ref: QuestionRef, *, chosen=None, text=None) -> bool:
        with self._lock:
            self._prune()
            wait = self._pending.get(ref)
            if wait is None or type(ref.request_id) is not int:
                return False
            req, view = wait.request, wait.view
            if recipient is None or recipient is not self._active[req].responder:
                return False
            # An invalid wire answer can end the ask. Validate before claiming this exact wait.
            if isinstance(chosen, str) and text is None and any(chosen == opt["id"] for opt in view["options"]):
                answer = {"chosen": chosen}
            elif chosen is None and isinstance(text, str) and view["freeText"] is True:
                answer = {"text": text}
            else:
                return False
            del self._pending[ref]
            delivery = self.live.request("ask:answer", requestId=req.id, askId=ref.ask_id, **answer)
        reply = delivery.wait(5)
        return reply.get("result") == {"id": delivery.id, "requestId": req.id, "askId": ref.ask_id}

    def finish(self, req):
        with self._lock:
            del self._active[req]
            self._pending = {ref: wait for ref, wait in self._pending.items() if wait.request is not req}

    def close(self):
        with self._lock:
            self._closed = True
            self._pending.clear()
            active = list(self._active)
        for req in active:
            req.cancel()
