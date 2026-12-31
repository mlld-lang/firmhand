"""Read-only application history, using a fresh interpreter per reader."""
import contextlib
import json

import pytest

from firmhand.host import driver

from .support import read_history


@pytest.mark.parametrize("stored", [False, True])
def test_bodies(agent_mlld, tmp_path, monkeypatch, stored):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FIRMHAND_MLLD_BIN", agent_mlld)
    directory = tmp_path / "20260101-120000-abc123"
    directory.mkdir()
    (directory / ".state").mkdir()
    (directory / ".state/meta.json").write_text(json.dumps(dict(session_id="a" * 32)))
    (directory / "mlld-config.json").write_text("{}")
    tool = dict(tool=driver.mlldlive.HostSession.TOOL, toolUseId="same")
    source = "show 1\n" * 300
    original = "sample" * 1000
    with contextlib.closing(driver.History(agent_mlld, directory)) as writer:
        opened = writer.request("tape:open", name="history", host="firmhand", session=directory.name,
                                basePath=str(directory), bodies={"storeAll": stored})
        writer.tape = opened["tape"]
        args = dict(source=source)
        call = dict(type="function_call", name="mlld", call_id="same", arguments=json.dumps(args))
        reply = dict(kind="assistant", conversation="main", message=json.dumps([call]), model="local",
                     toolUseIds=["same"])
        usage = dict(tokens=dict(input_tokens=19, output_tokens=5, private="never"), cost=0.1)
        mark = dict(turn=1, notes=[], usage=usage, account_tag="never")
        batch = dict(kind="event", type="firmhand.batch", data=dict(mark, attempts=True, ids=["same"], output_count=1))
        key = dict(id="first", call_id="same", session="a" * 32, turn=1, number=1)
        writer.record([dict(kind="user", text="never", conversation="main")])
        writer.record([reply, batch])
        writer.record([dict(kind="tool_call", args=args, **tool),
                       dict(kind="event", type="firmhand.attempt", data=key)])
        writer.record([dict(kind="tool_result", value=original, **tool),
                       dict(kind="event", type="firmhand.receipt", data=key)])
        edited = dict(type="function_call_output", call_id="same", output="edited")
        writer.record([dict(kind="event", type="firmhand.context", data=dict(mark, replace=[edited]))])
    view = read_history(directory)
    assert view["status"] == "ok", view
    row, = view["calls"]
    assert row["status"] == "completed" and row["attempt"] == "first"
    detail = read_history(directory, dict(op="exchange", ref=row["ref"]))
    assert detail["status"] == "ok", detail
    assert detail["exchange"] == dict(row, source=source, result=original, delivery=None)
    assert read_history(directory, dict(op="context"))["outputs"] == [dict(call_id="same", output="edited")]
    usage = read_history(directory, dict(op="usage", turn=1))
    assert usage["usage"][0]["tokens"] == dict(input_tokens=19, output_tokens=5)
    assert "never" not in json.dumps([view, detail, usage])
    denied = {"status": "denied"}
    assert read_history(directory, role=None) == denied
    assert read_history(directory, session="20260101-120000-abc124") == denied
    assert read_history(directory, role="progress") == dict(status="ok", calls=[])
    assert read_history(directory, dict(op="usage"), role="progress") == denied
    assert read_history(directory, dict(op="context"), role="progress") == denied
    query = dict(op="exchange", ref=row["ref"], recipient=dict(role="owner"))
    assert read_history(directory, query, role="progress", attempts=["first"]) == denied
    assert read_history(directory, dict(op="exchange", ref="first")) == dict(status="unavailable")
    if stored:
        payloads = directory / ".llm/tapes/history/payloads"
        body, = [p for p in payloads.iterdir() if b"sample" in p.read_bytes()]
        body.unlink()
        pruned = read_history(directory, query)
        assert pruned == dict(status="ok", exchange=dict(row, source=source, result=None, delivery=None))
        assert "edited" not in json.dumps(pruned)
        arguments, = [p for p in payloads.iterdir() if b'"args":' in p.read_bytes()]
        arguments.unlink()
        assert read_history(directory, query)["exchange"]["source"] is None
    tape, = (directory / ".llm/tapes/history").glob("*.tape.jsonl")
    tape.write_bytes(b"not a tape\n")
    assert read_history(directory, role=None) == denied
    assert read_history(directory) == dict(status="unavailable")
