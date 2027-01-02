"""Private copies of requests a provider rejected without saying why, and of the first one it accepted afterwards.

Owner-only files beside the rejection reports, outside the session directory. Never events, exports or history.
"""
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from pathlib import Path

from firmhand import safepath
from firmhand.runtime import calltrace

KEEP = 5
KEEP_ERRORS = 10
MAX_BYTES = 32 * 1024 * 1024
MAX_ERROR_BYTES = 16 * 1024
# Routing only. Authorization, cookies and tokens are added outside the adapter and never reach this module.
HEADERS = ("content-type", "accept", "session_id", "user-agent")
BODY = re.compile(r"[0-9a-f]{16}\.json\Z")
ERROR = re.compile(r"error-[0-9a-f]{16}\.json\Z")
NAME = re.compile(r"[A-Za-z0-9_.\[\]-]{1,80}\Z")


def _folder(directory):
    home = directory.parent.parent
    return home, safepath.check_within(home, calltrace.trace_dir(directory) / "rejected" / "x").parent


def store(directory, name):
    """The path as the reports and the failure log give it: relative to the Firmhand home."""
    return f"trace/{directory.name}/rejected/{name}"


def _private(path):
    info = path.lstat()
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not getattr(info, "st_reparse_tag", 0)
            and (os.name != "posix" or (info.st_uid == os.geteuid() and not info.st_mode & 0o077)))


def _write(home, path, data):
    safepath.make_parents(home, path)
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with temporary:
            temporary.write(data)
        os.replace(temporary.name, path)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def _bodies(folder, pattern=BODY):
    """Kept rejected bodies, oldest first. Anything that is not a private regular file is not ours."""
    try:
        found = [path for path in folder.iterdir() if pattern.match(path.name) and _private(path)]
    except OSError:
        return []
    return sorted(found, key=lambda path: (path.stat().st_mtime_ns, path.name))


def _error(directory, text, access):
    """The provider's own words for a failure the report had to withhold: bounded, and never a credential."""
    data = text.encode("utf-8")[:MAX_ERROR_BYTES]
    if access and access in text:
        return None
    home, folder = _folder(directory)
    digest = hashlib.sha256(data).hexdigest()
    path = folder / f"error-{digest[:16]}.json"
    kept = _bodies(folder, ERROR)
    if path in kept:
        os.utime(path)
    else:
        _write(home, path, data)
        for stale in kept[:max(0, len(kept) + 1 - KEEP_ERRORS)]:
            stale.unlink(missing_ok=True)
    return {"sha256": digest, "store": store(directory, path.name)}


def _sent(directory, packet, access):
    """How the newest kept request went out: names, sizes and counts only."""
    home, folder = _folder(directory)
    bodies = _bodies(folder)
    if not bodies:
        return None
    side = bodies[-1].with_suffix(".meta.json")
    note = json.loads(side.read_bytes())
    url, names, count, recent = (packet.get(key) for key in ("url", "header_names", "events", "recent"))
    facts = {"body_bytes": bodies[-1].stat().st_size}
    if isinstance(url, str) and len(url) <= 300 and not (access and access in url):
        facts["url"] = url
    if isinstance(names, list):
        facts["header_names"] = [name for name in names if isinstance(name, str) and NAME.match(name)][:40]
    if type(count) in (int, float) and 0 <= count < 10 ** 9:
        facts["stream_events"] = int(count)
    if isinstance(recent, list):
        facts["last_events"] = [name for name in recent if isinstance(name, str) and NAME.match(name)][-3:]
    note["sent"] = facts
    _write(home, side, json.dumps(note).encode("ascii"))
    return {"sha256": note.get("sha256"), "store": store(directory, bodies[-1].name)}


def _answer(folder, body):
    return folder / f"accepted-after-{body.name}"


def pending(directory):
    """Whether the latest kept rejection still lacks the accepted request to compare it with."""
    try:
        _, folder = _folder(directory)
        bodies = _bodies(folder)
        return bool(bodies) and not os.path.lexists(_answer(folder, bodies[-1]))
    except (OSError, ValueError):
        return False


def save(directory, packet, turn, access):
    """Keep one body and return its reference, or None: storage must never change what happens to the request."""
    try:
        kind, text = packet.get("kind"), packet.get("body")
        if kind == "sent":
            return _sent(directory, packet, access)
        if kind not in ("rejected", "accepted", "error") or not isinstance(text, str):
            return None
        if kind == "error":
            return _error(directory, text, access)
        data = text.encode("utf-8")
        # A body that is not a JSON object is not a request, and one that echoes the credential is not kept.
        if len(data) > MAX_BYTES or (access and access in text) or not isinstance(json.loads(text), dict):
            return None
        home, folder = _folder(directory)
        digest = hashlib.sha256(data).hexdigest()
        bodies = _bodies(folder)
        if kind == "accepted":
            if not bodies or os.path.lexists(_answer(folder, bodies[-1])):
                return None
            path = _answer(folder, bodies[-1])
            _write(home, path, data)
            return {"sha256": digest, "store": store(directory, path.name)}
        path = folder / f"{digest[:16]}.json"
        sent = packet.get("headers")
        headers = {key: value for key, value in (sent.items() if isinstance(sent, dict) else ())
                   if isinstance(key, str) and key.lower() in HEADERS and isinstance(value, str)
                   and len(value) <= 200 and not (access and access in value)}
        now = int(time.time())
        note = {"sha256": digest, "turn": turn, "first": now, "last": now, "count": 1, "headers": headers}
        side = path.with_suffix(".meta.json")
        if path in bodies:
            # Identical retries share one file. Only the count and the time of the last rejection change.
            try:
                old = json.loads(side.read_bytes())
                note.update(first=old["first"], count=old["count"] + 1)
            except (OSError, ValueError, KeyError, TypeError):
                pass
            os.utime(path)
        else:
            _write(home, path, data)
            for stale in bodies[:max(0, len(bodies) + 1 - KEEP)]:
                for extra in (stale, stale.with_suffix(".meta.json"), _answer(folder, stale)):
                    extra.unlink(missing_ok=True)
        _write(home, side, json.dumps(note).encode("ascii"))
        return {"sha256": digest, "store": store(directory, path.name)}
    except (OSError, ValueError, RecursionError, AttributeError):
        return None
