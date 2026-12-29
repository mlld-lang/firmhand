"""Live interactive application channel, separate from the agent execution and credentials."""
import queue
from pathlib import Path

from .exchange import Interface


TERMINAL = Interface("hosted-application.mld", "@firmhand/terminal",
                     {"receive": ["source"], "render": ["state"], "execute": ["plan"]})


class ApplicationError(OSError):
    """An unknown callback outcome must not restart a prompt or repeat a local operation."""


class Application:
    def __init__(self, live, rules):
        self.live = live
        self.seen = set()
        self.ready = None
        self.request = live.request("execute", filepath=str(Path(live.cwd) / TERMINAL.entry), tape=False,
                                    payload={"rules": rules}, hostModules={TERMINAL.module: TERMINAL.functions})

    def _next(self):
        # Request.wait consumes the whole execution. Instead, leave the request parked at receive
        # between prompts so the main thread can run the agent and handle SIGINT.
        try:
            frame = self.request.frames.get(timeout=2)
        except queue.Empty:
            raise ApplicationError("Terminal application timed out.") from None
        if not isinstance(frame, dict) or not isinstance(frame.get("event"), dict):
            raise ApplicationError("Terminal application stopped unexpectedly.")
        return TERMINAL.callback(frame["event"], self.request.id, self.seen, ApplicationError)

    def _answer(self, key, value):
        if self.request.done.is_set():
            raise ApplicationError("Terminal application disconnected.")
        try:
            reply = self.live.request("host:result", requestId=self.request.id, callId=key,
                                      labels=[".untrusted"], value=value).wait(2)
        except OSError:
            raise ApplicationError("Lost connection to terminal application.") from None
        if "error" in reply:
            raise ApplicationError("Terminal application refused a callback result.")

    def _expect(self, function):
        key, name, arg = self._next()
        if name != function:
            raise ApplicationError("Unexpected terminal callback sequence.")
        return key, arg

    @staticmethod
    def _source(step, held):
        if not isinstance(step, dict) or step.get("held") != held:
            raise ApplicationError("Unexpected application input order.")
        return step.get("source")

    def prompt(self, turn, receive, render, execute=None):
        try:
            if self.ready is None:
                self.ready, step = self._expect("receive")
                if self._source(step, 0) != "start":
                    raise ApplicationError("Unexpected application startup.")
            self._answer(self.ready, turn)
            self.ready = None
            key, state = self._expect("render")
            render(state)
            self._answer(key, True)
            # One private payload can be outstanding. Only a matching handoff releases a draft.
            held, kind, payload = 0, None, None
            while True:
                key, name, arg = self._next()
                if name == "execute" and execute is not None and kind in ("local", "shared"):
                    opened = execute(arg, payload)
                    self._answer(key, opened)
                    held += int(arg == "hold")
                    kind = None if opened else "close"
                    continue
                if name != "receive":
                    raise ApplicationError("Unexpected application callback.")
                match self._source(arg, held), kind:
                    case "entry", None | "blank":
                        event, payload = receive()
                        kind = event["kind"]
                        self._answer(key, event)
                    case ("send", "draft") | ("leave", "close"):
                        self.ready = key
                        return payload if kind == "draft" else None
                    case _:
                        raise ApplicationError("Unexpected application handoff.")
        except BaseException:
            self.request.cancel()
            raise

    def line_prompt(self, read, answer=None):
        # Keep the reply and the next literal line in this process, just like terminal drafts.
        reply = None

        def render(state):
            nonlocal reply
            if state == "answered":
                reply = answer
            elif state != "idle":
                raise ApplicationError("Invalid line chat render request.")

        def receive():
            nonlocal reply
            value = read(reply)
            reply = None
            if value is None:
                return {"kind": "close"}, None
            return {"kind": "blank" if value == "" else "draft"}, value

        turn = dict(busy=answer is not None, answered=answer is not None)
        return self.prompt(turn, receive, render)

    def close(self):
        if self.request.done.is_set() or self.request.cancelled_at is not None:
            return
        try:
            if self.ready is not None:
                self._answer(self.ready, {"shutdown": True})
                self.request.wait(2)
        except OSError:
            pass
        finally:
            self.request.cancel()
