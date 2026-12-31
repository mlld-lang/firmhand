import contextlib
import io
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

import pytest
from firmhand.host import driver as run


@contextlib.contextmanager
def navigation_terminal():
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput
    from firmhand.host.terminal import Terminal

    with (run.pinned_project(run.AGENT_DIR), create_pipe_input() as keys,
          create_app_session(input=keys, output=DummyOutput()), Terminal(list) as screen):
        yield keys, screen


def configure_api(tmp_path, monkeypatch, provider, url, **options):
    home = tmp_path / ".firmhand"
    home.mkdir(exist_ok=True)
    config = dict(provider=provider, api_base=url, auth="api_key", api_key_env="FIXTURE_KEY", **options)
    (home / "config.json").write_text(json.dumps(config))
    monkeypatch.setenv("FIXTURE_KEY", secrets.token_urlsafe())


def read_history(directory, query=None, **options):
    return read_view(directory, "readHistory", "@input.sdk.session, @input.sdk.query", query, **options)


def application_view(directory, **options):
    return read_view(directory, "applicationView", "@input.sdk.session", None, **options)


def read_view(directory, function, args, query, *, role="owner", attempts=(), session=None, source="offline.mld"):
    # Fresh process, no provider, workspace runner, or host module to receive a callback.
    module = json.dumps(str(run.AGENT_DIR / source))
    script = f"import {{ @{function} }} from {module}\n=> @{function}({args})"
    meta = json.loads((directory / ".state/meta.json").read_text())
    grant = dict(session=directory.name, role=role, attempts=attempts, cache=meta["session_id"])
    payload = dict(session=session or directory.name, query=query or {"op": "calls"}, recipient=grant if role else None)
    with run.conversation(os.environ["FIRMHAND_MLLD_BIN"], directory) as reader:
        grant["history"] = reader.session
        result = reader.request("process", script=script, filePath=str(directory / "offline.mld"),
                                payload=payload, tape=False)
        return json.loads(result["output"])


def history_events(directory, conversation=False):
    with contextlib.closing(run.History(os.environ["FIRMHAND_MLLD_BIN"], directory)) as history:
        query = {"conversation": "main"} if conversation else {}
        result = history.request("tape:read", name="history", host="firmhand", session=directory.name,
                                 base_path=str(directory), **query)
    return [row["event"] for row in result["events"]]


def replay_screen(directory):
    with run.conversation(os.environ["FIRMHAND_MLLD_BIN"], directory) as history:
        return history.replay(recover=True, timeline=True)


def chat(monkeypatch, lines, *args):
    monkeypatch.setattr(sys, "argv", ["firmhand", "--chat", *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(lines))
    return run.main()


def chat_command(setup=""):
    script = """
import secrets, sys
from pathlib import Path
from unittest.mock import Mock
sys.path.insert(0, sys.argv[1])
from firmhand.host import driver as run
run.AGENT_DIR = Path(sys.argv[2])
assert 'https://' not in (run.AGENT_DIR / 'providers/openai.mld').read_text()
store = Mock()
value = secrets.token_urlsafe()
store.load.return_value = {'active': 'original', 'accounts': {'original': {'access_token': value}}}
store.has_login.return_value = True
store.access_token.return_value = value
run.auth.Store = lambda: store
sys.argv = ['firmhand', '--chat']
"""
    script += setup + "\nsys.exit(run.main())\n"
    return [sys.executable, "-I", "-c", script, str(Path(run.__file__).parents[2]), str(run.AGENT_DIR)]


# The PTY can redraw an old "Worked for" after streaming the next preview. Mark each completed
# answer once, after the editor has repainted the idle state, without changing the displayed text.
_TURN_RECEIPT = r"""
import os
from firmhand.host.terminal import Terminal
render_turn = Terminal._render_turn
def render_with_receipt(self, state, answer):
    render_turn(self, state, answer)
    if state == "answered":
        def mark(app):
            app.after_render -= mark
            os.write(1, b"\x00turn-ready\x00")
        def redraw():
            self.app.after_render += mark
            self.app.invalidate()
        self.app.loop.call_soon_threadsafe(redraw)
Terminal._render_turn = render_with_receipt
"""


@contextlib.contextmanager
def terminal_client(*args, setup="", ready=None, exits=False):
    if os.name != "posix":
        pytest.skip("POSIX terminal")
    import fcntl
    import select
    import struct
    import termios

    master, slave = os.openpty()
    with os.fdopen(master, "r+b", buffering=0) as tty, os.fdopen(slave, "r+b", buffering=0) as terminal:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 110, 0, 0))
        modes = termios.ECHO | termios.ICANON | termios.ISIG
        before = termios.tcgetattr(slave)[3] & modes
        env = dict(os.environ, TERM="xterm-256color", PROMPT_TOOLKIT_NO_CPR="1")
        command = chat_command(_TURN_RECEIPT + setup + f"\nsys.argv[1:] = {['--tui', *args]!r}")
        with subprocess.Popen(command, stdin=terminal, stdout=terminal, stderr=terminal, env=env) as proc:
            pending = bytearray()

            def expect(text, *, final=False):
                deadline = time.monotonic() + 12
                while text not in pending and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.1)[0]:
                        pending.extend(tty.read(65536))
                    elif proc.poll() is not None:
                        break
                assert text in pending, bytes(pending[-2000:])
                end = pending.index(text) + len(text)
                seen = bytes(pending[:end])
                del pending[:end]
                return seen + expect(b"\x00turn-ready\x00") if final else seen

            try:
                expect(ready or (b"Esc to cancel" if "--resume" in args else b"? for shortcuts"))
                yield tty.write, expect
                if not exits:
                    tty.write(b"\x04")
                # Closing a full-screen viewer can block the child on its last redraw if we stop reading here.
                deadline = time.monotonic() + 5
                while proc.poll() is None:
                    remaining = deadline - time.monotonic()
                    assert remaining > 0, "Terminal did not exit within 5 seconds"
                    if select.select([master], [], [], min(0.05, remaining))[0]:
                        tty.read(65536)
                assert proc.returncode == 0
                assert termios.tcgetattr(slave)[3] & modes == before
            finally:
                if proc.poll() is None:
                    proc.kill()
