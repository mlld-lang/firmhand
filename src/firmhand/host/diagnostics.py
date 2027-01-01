"""Offline, local-only storage for projected provider rejections. Not session or event data."""
import json
import os
import stat
import tempfile
import time
from pathlib import Path

from firmhand import safepath
from firmhand.runtime import calltrace


LIMIT = 16
MAX_BYTES = 64 * 1024


def _path(directory):
    return safepath.check_within(directory.parent.parent, calltrace.trace_dir(directory) / "rejections.json")


def read(directory):
    path = _path(directory)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return []
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0) or info.st_nlink != 1
            or (os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077))):
        raise OSError("Not a private report")
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Oversized report")
    rows = json.loads(data)
    if not isinstance(rows, list) or len(rows) > LIMIT or not all(isinstance(row, dict) for row in rows):
        raise ValueError("Invalid report")
    return rows


def save(directory, turn, wire, access, extra=None):
    if not isinstance(wire, str) or len(wire) > 3072:
        return False
    try:
        report = json.loads(wire)
        if not isinstance(report, dict):
            return False
        # Only the owner knows the actual credential. Never send it to the adapter to check an echo.
        for key, value in report.items():
            if access and isinstance(value, str) and access in value:
                report[key] = "withheld"
        rows = read(directory)
        rows.append(dict(report, **(extra or {}), turn=turn, timestamp=int(time.time())))
        # Keep the first failure even if automatic retries fill the window.
        if len(rows) > LIMIT:
            del rows[1]
        data = json.dumps(rows).encode("ascii")
        if len(data) > MAX_BYTES:
            return False
        path = _path(directory)
        safepath.make_parents(directory.parent.parent, path)
        temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        try:
            with temporary:
                temporary.write(data)
            os.replace(temporary.name, path)
        finally:
            Path(temporary.name).unlink(missing_ok=True)
        return True
    except (OSError, ValueError, RecursionError):
        return False
