"""Output adapter for headless tasks. No session or provider ownership."""
from __future__ import annotations

import json
import sys

from firmhand import __version__


class PrintOutput:
    def __init__(self, as_json):
        self.json = as_json
        self.directory = None
        self.resumed = False

    def emit(self, kind, **fields):
        print(json.dumps({"type": kind, **fields}, ensure_ascii=False), flush=True)

    def open(self, directory, resumed):
        self.directory, self.resumed = directory, resumed
        if self.json:
            self.emit("session", schema=1, id=directory.name, path=str(directory), version=__version__, resumed=resumed)

    def event(self, kind, data):
        # Never serialize a whole callback: working context, credentials and raw provider frames are private.
        if kind == "script":
            if self.json:
                self.emit("tool_start", name="mlld", args=dict(source=data["source"], description=data["title"]))
            else:
                from firmhand.ui import clean
                print(" ├─ $ " + clean(data["source"]).split("\n")[0], file=sys.stderr)
        elif self.json:
            if kind == "outcome":
                self.emit("tool_end", name="mlld", result=data["output"], failed=data["failed"],
                          command_failures=data.get("command_failures", []), denials=data.get("denials", []))
            elif kind == "stream":
                name = {"response.output_text.delta": "text",
                        "response.reasoning_summary_text.delta": "reasoning"}.get(data["event"])
                if name:
                    self.emit(name, delta=data["data"]["delta"])
            elif kind == "usage":
                self.emit("model_call", turn=data["turn"])
            elif kind == "transcript_edit":
                self.emit("context_edit", before=data.get("before"), after=data.get("after"))
            elif kind == "retry":
                self.emit("retry", reason=data["reason"], wait_s=data["wait_s"])
            elif kind == "provider_failure":
                self.emit("provider_failure", **data)

    def error(self, message, code=2):
        print(message, file=sys.stderr)
        if self.json:
            self.emit("result", status="interrupted" if code == 130 else "error", summary=message)
        return code

    def finish(self, host, rc, final):
        meta = host.meta
        # The public stream predates lifecycle events. Map only the confirmed completion; a local error
        # (including loss of the outcome acknowledgement) still wins over an earlier response.
        status, summary = meta["status"], meta["finish_summary"]
        if not rc and final and final["status"] == "completed":
            status = "replied" if self.json and self.resumed else "done"
        if self.json:
            usage = ("model_calls", "tool_calls", "input_tokens", "cached_tokens", "cache_write_tokens",
                     "output_tokens", "cost_usd")
            self.emit("result", status=status,
                      summary=summary, session=str(self.directory), model=host.cfg["model"],
                      usage={key: meta.get(key) for key in usage})
        else:
            print(f"{status} · session {self.directory}", file=sys.stderr)
            print(summary, file=sys.stderr if rc else sys.stdout)
