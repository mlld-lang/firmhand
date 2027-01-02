"""Owner-only log of failed provider attempts, and the fixed-vocabulary event the interfaces show for each."""
import json
import math
import os
import secrets
import stat
import time

NAME = "log/provider-failures.jsonl"
STAGES = ("http", "stream", "transport")
LAYERS = ("request", "stream", "connection", "refresh", "fallback")
WHAT = {"http": "request failed", "stream": "stream failed", "transport": "could not be reached"}


def _count(value, low, high):
    return type(value) in (int, float) and value % 1 == 0 and low <= value <= high


def _seconds(value):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 86400


def event(value, turn, codes, error):
    """Rebuild the event from the agent's fields: nothing outside this vocabulary reaches a log or a client."""
    if not isinstance(value, dict) or not _count(value.get("turn"), 1, 10 ** 9) or value["turn"] != turn:
        raise error("Unexpected provider failure from agent.mld")
    after = value.get("next")
    if after == "recovered":
        if (set(value) != {"turn", "next", "attempts", "waited_s", "recovered_with"}
                or value["recovered_with"] not in ("fresh_key", "normal_key")):
            raise error("Invalid provider recovery from agent.mld")
        fields = {}
    else:
        http, code = value.get("http"), value.get("code")
        if (not _count(value.get("attempt"), 1, 10 ** 6) or value.get("stage") not in STAGES
                or (http is not None and not _count(http, 400, 599)) or (code is not None and code not in codes)):
            raise error("Invalid provider failure from agent.mld")
        fields = {"attempt": int(value["attempt"]), "stage": value["stage"]}
        if http is not None:
            fields["http"] = int(http)
        if code is not None:
            fields["code"] = code
    if after == "retry":
        attempt, limit = value.get("retry"), value.get("limit")
        if (value.get("layer") not in LAYERS or not _seconds(value.get("wait_s"))
                or (attempt is not None and not _count(attempt, 1, 10 ** 6))
                or (limit is not None and not _count(limit, 0, 100))):
            raise error("Invalid provider retry from agent.mld")
        fields.update(layer=value["layer"], wait_s=value["wait_s"])
        if value.get("key") is not None:
            if value["key"] != "fresh":
                raise error("Invalid provider retry from agent.mld")
            fields["key"] = "fresh"
        if attempt is not None:
            fields["retry"] = int(attempt)
        if limit is not None:
            fields["limit"] = int(limit)
    elif after in ("stop", "recovered"):
        if not _count(value.get("attempts"), 1, 10 ** 6) or not _seconds(value.get("waited_s")):
            raise error("Invalid provider outcome from agent.mld")
        fields.update(attempts=int(value["attempts"]), waited_s=round(value["waited_s"], 3))
        if after == "recovered":
            fields["recovered_with"] = value["recovered_with"]
    elif after != "repair":
        raise error("Invalid provider failure from agent.mld")
    return {"turn": int(turn), **fields, "next": after}


def append(directory, record, **private):
    """Add one line and return its reference, or None: a log that cannot be written must not stop the turn."""
    path = directory / NAME
    entry = "pf_" + secrets.token_hex(6)
    line = {"id": entry, "timestamp": round(time.time(), 3), **record}
    line.update((key, value) for key, value in private.items() if value is not None)
    if record["next"] == "stop":
        line["outcome"] = "stopped"
    elif record["next"] == "recovered":
        line["outcome"] = "recovered"
    data = (json.dumps(line, ensure_ascii=True) + "\n").encode("ascii")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, flags, 0o600)
        try:
            info = os.fstat(fd)
            # A file someone else created or widened is not the private log. Leave it alone.
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (
                    os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
                return None
            os.write(fd, data)
        finally:
            os.close(fd)
    except OSError:
        return None
    return {"path": NAME, "id": entry}


def describe(provider, record):
    """One line for a person: what failed, which attempt, what happens next and where the detail is."""
    if record["next"] == "recovered":
        return None
    what = f"{provider} {WHAT[record['stage']]}"
    if record.get("http"):
        what += f" (HTTP {record['http']})"
    if record.get("code"):
        what += f" · {record['code']}"
    if record["next"] == "retry":
        count = f", {record['layer']} retry {record['retry']} of {record['limit']}" if record.get("limit") else ""
        fresh = " with a fresh cache key" if record.get("key") else ""
        step = f"attempt {record['attempt']}{count}; retrying in {record['wait_s']:.2g}s{fresh}"
    elif record["next"] == "repair":
        step = f"attempt {record['attempt']}; repairing the request"
    else:
        step = f"stopped after {stopped(record)}"
    log = record.get("log")
    where = f" · {log['path']} ({log['id']})" if log else ""
    return f"{what}: {step}{where}"


def stopped(record):
    tries = "1 attempt" if record["attempts"] == 1 else f"{record['attempts']} attempts"
    return f"{tries} over {record['waited_s']:.0f}s of waiting" if record["attempts"] > 1 else tries
