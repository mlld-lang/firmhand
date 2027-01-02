import hashlib
import json
import os
import re
import secrets
import sys
import time
from unittest.mock import Mock

import pytest

import fakes
from firmhand.host import driver as run
from firmhand.host import failurelog
from .support import chat, configure_api, history_events, replay_screen, terminal_client


def test_empty_retries_preserve_history_and_reset_after_tool(launch, tmp_path, monkeypatch):
    server, _ = launch
    tool = Mock(return_value="finished")
    monkeypatch.setattr(run.Driver, "tool_mlld", tool)
    sleeps = []
    real_sleep = time.sleep

    def sleep(seconds):
        if seconds == 0.2:
            sleeps.append(seconds)
        real_sleep(seconds)

    monkeypatch.setattr(run.time, "sleep", sleep)
    server.script = [[], [fakes.say("  ")], [fakes.call("mlld", 1, source="show 1")], [], [], [fakes.say("Done.")]]
    assert run.main() == 0
    tool.assert_called_once()
    assert len(server.requests) == 6
    assert len(sleeps) == 4
    for offset in (0, 3):
        first, second, third = server.requests[offset:offset + 3]
        assert first == second == third
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    meta = fakes.meta(directory)
    assert meta["model_calls"] == 6 and meta["output_tokens"] == 300
    items = fakes.transcript(directory)
    assert [i["id"] for i in items if i["type"] == "reasoning"] == ["rs2", "rs5"]
    assert len(fakes.developer_texts(items)) == 2
    rows = [json.loads(line) for line in (directory / "log" / "journal.jsonl").read_text().splitlines()]
    assert [row["text"] for row in rows if row["kind"] == "assistant"] == ["Done."]


def test_three_empty_replies_stop_and_keep_new_user_message(launch, tmp_path):
    server, _ = launch
    extra = {"role": "user", "type": "message", "content": [{"type": "input_text", "text": "Another note."}]}
    server.script = [[extra], [], [], [fakes.say("Not reached.")]]
    assert run.main() == 1
    assert len(server.requests) == 3
    assert server.requests[1]["input"] == server.requests[0]["input"] + [extra]
    assert server.requests[2] == server.requests[1]
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert fakes.transcript(directory) == server.requests[1]["input"]
    assert "3 consecutive responses" in fakes.meta(directory)["finish_summary"]


def test_http_latency_measured_locally(launch, tmp_path, monkeypatch):
    server, _ = launch
    original = fakes.send_sse

    def send(handler, events):
        frames = list(events)
        frames[-1]["response"]["_latency_s"] = 9999
        time.sleep(0.15)
        original(handler, frames)

    monkeypatch.setattr(fakes, "send_sse", send)
    server.script = [[fakes.say("Ready.")]]
    assert run.main() == 0
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    latency = fakes.meta(directory)["model_latency_s"]
    assert 0.1 <= latency < 9999
    rows = [json.loads(line) for line in (directory / "log" / "journal.jsonl").read_text().splitlines()]
    assert [row["latency_s"] for row in rows if row["kind"] == "model_call"] == [latency]


def retry_config(tmp_path, **settings):
    config = tmp_path / ".firmhand" / "config.json"
    config.parent.mkdir(exist_ok=True)
    config.write_text(json.dumps(settings))


def failure_log(directory):
    path = directory / "log" / "provider-failures.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.mark.parametrize("kind, expected", [
    ("http", "subscription usage limit"),
    ("failed", "context window"),
    ("error", "rate limit"),
    ("unknown", "HTTP 503"),
    ("spoofed", "provider reported a failed response"),
    ("known", "invalid_prompt"),
    ("unrecognized", "provider reported a failed response"),
])
def test_provider_errors_are_sanitized(launch, tmp_path, monkeypatch, capsys, kind, expected):
    server, _ = launch
    original = fakes.send_sse
    marker = "untrusted provider detail"

    def send(handler, events):
        if kind == "http":
            error = {"type": run.agent.USAGE_LIMIT_CODE, "message": marker}
            return fakes.send_json(handler, 429, {"error": error})
        if kind == "unknown":
            return fakes.send_json(handler, 503, {"error": {"code": marker}}, {"Retry-After": "0"})
        if kind == "spoofed":
            return fakes.send_json(handler, 200, {"status": "http_error", "http": marker, "code": marker})
        frames = list(events)
        if kind in ("failed", "known", "unrecognized"):
            code = {"failed": "context_length_exceeded", "known": "invalid_prompt"}.get(kind, marker)
            error = {"code": code, "message": marker}
            frames[-1] = {"type": "response.failed", "response": {"error": error}}
        else:
            frames[-1] = {"type": "error", "code": "rate_limit_exceeded", "message": marker, "retry_after_ms": 0}
        original(handler, frames)

    monkeypatch.setattr(fakes, "send_sse", send)
    call = fakes.call("mlld", 1, source="show 1")
    server.script = [[call]] * 5
    retried = kind in ("error", "spoofed", "unrecognized")
    retry_config(tmp_path, stream_max_retries=2, rejection_max_retries=2)
    execute = Mock(side_effect=AssertionError("ran a tool from a failed response"))
    monkeypatch.setattr(run.Driver, "tool_mlld", execute)
    assert run.main() == 1
    execute.assert_not_called()
    # Uncoded stream failures are retried, a recognized request-shape code is not. Their text never leaves.
    assert len(server.requests) == (5 if kind == "unknown" else 3 if retried else 1)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert expected in fakes.meta(directory)["finish_summary"]
    out, err = capsys.readouterr()
    assert marker not in out + err
    assert all(marker.encode() not in path.read_bytes() for path in directory.rglob("*") if path.is_file())


@pytest.mark.parametrize("stage, message, path", [
    (400, "Missing required parameter.", "input[0].content[0].type"),
    ("response.failed", "The request violates our safety policy.", None),
    ("error", None, None),
])
def test_private_rejection_report(launch, tmp_path, monkeypatch, capsys, stage, message, path):
    server, _ = launch
    error = {"code": "invalid_prompt", "message": message, "param": path, "request_id": "req_123abc"}
    if stage != "error":
        error["type"] = "invalid_request_error"
    reject_request(server, monkeypatch, 1, stage, error)
    server.script = [[fakes.call("mlld", 1, source="show 1")]]
    execute = Mock(side_effect=AssertionError("ran a tool from a failed response"))
    monkeypatch.setattr(run.Driver, "tool_mlld", execute)
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    summary = fakes.meta(directory)["finish_summary"]
    assert f"firmhand sessions diagnostics {directory.name}" in summary
    out, err = capsys.readouterr()
    assert "req_123abc" not in out + err
    assert all(b"req_123abc" not in path.read_bytes() for path in directory.rglob("*") if path.is_file())
    monkeypatch.setenv("FIRMHAND_MLLD_BIN", "not-installed")
    assert run.sessions_command(["diagnostics", directory.name]) == 0
    row, = json.loads(capsys.readouterr().out)
    assert row["stage"] == ("http" if stage == 400 else stage)
    assert row["http"] == (400 if stage == 400 else 200)
    assert row["turn"] == 1 and row["code"] == "invalid_prompt"
    assert row["message"] == message and row["param"] == path and row["request_id"] == "req_123abc"
    if path:
        assert row["type"] == "invalid_request_error" and row["wire_type"] == "string"
        assert row["input"] == {"index": 0, "transcript_index": 0, "kind": "message"}
    assert len(server.requests) == 1
    execute.assert_not_called()


def test_rejection_points_to_filtered_wire_item(launch, tmp_path, monkeypatch, capsys):
    server, _ = launch
    configure_api(tmp_path, monkeypatch, run.providers.RESPONSES, server.url + "/v1")
    server.script = [[fakes.call("mlld", 1, source="show 1")], []]
    original = fakes.send_sse

    def send(handler, events):
        if len(server.requests) == 1:
            return original(handler, events)
        error = {"code": "invalid_prompt", "message": "Expected a string at input[0].content[0].text"}
        fakes.send_json(handler, 422, {"error": error}, {"X-Request-ID": "req_abc123"})

    def edit(self, args, number):
        items = fakes.transcript(self.host.h)
        items[0]["content"][0].pop("text")
        items.insert(0, {"type": "reasoning", "summary": []})
        (self.host.h / "transcript.json").write_text(json.dumps(items))
        return "done"

    monkeypatch.setattr(fakes, "send_sse", send)
    monkeypatch.setattr(run.Driver, "tool_mlld", edit)
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    report, = run.diagnostics.read(directory)
    assert report["request_id"] == "req_abc123" and report["turn"] == 2
    assert report["param"] == "input[0].content[0].text" and report["wire_type"] == "missing"
    assert report["input"] == {"index": 0, "transcript_index": 1, "kind": "message"}
    assert len(server.requests) == 2
    assert "text" not in server.requests[1]["input"][0]["content"][0]
    assert report["input_count"] == len(server.requests[1]["input"])
    capsys.readouterr()
    assert run.sessions_command(["export", directory.name]) == 0
    assert "req_abc123" not in capsys.readouterr().out


@pytest.mark.parametrize("detail", ["Authorization: Bearer untrusted", "bad\x1b[31m", "Rejected: Compute a number.",
                                    "x" * 1000])
def test_rejection_withholds_unsafe_detail(launch, tmp_path, monkeypatch, detail):
    server, _ = launch
    server.script = [[]]
    reject_request(server, monkeypatch, 1, "response.failed", {
        "code": "invalid_prompt", "type": "private-marker", "message": detail,
        "param": "input[0].private-marker", "request_id": "private-marker",
    })
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    report, = run.diagnostics.read(directory)
    assert report["code"] == "invalid_prompt"
    assert all(report[key] == "withheld" for key in ("type", "message", "param", "request_id"))
    assert "private-marker" not in json.dumps(report)


def test_rejection_does_not_copy_unquoted_input(launch, tmp_path, monkeypatch):
    server, _ = launch
    server.script = [[]]
    reject_request(server, monkeypatch, 1, 400, {"message": "Problem with marigolds in submitted data"})
    # One rejection, one report. Retried rejections are covered by test_transient_provider_failure_*.
    retry_config(tmp_path, rejection_max_retries=0)
    assert run.main(["-p", "Some marigolds."]) == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    report, = run.diagnostics.read(directory)
    assert "marigolds" not in report["message"] and "[withheld]" in report["message"]


def test_rejection_reports_private_bounded_and_deleted(launch, tmp_path, monkeypatch):
    server, _ = launch
    server.script = [[]]
    reject_request(server, monkeypatch, 1, 400, {"code": "invalid_prompt"})
    assert run.main() == 1
    home = tmp_path / ".firmhand"
    directory, = (home / "sessions").iterdir()
    path = home / "trace" / directory.name / "rejections.json"
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    for turn in range(2, 20):
        assert run.diagnostics.save(directory, turn, '{}', None)
    rows = run.diagnostics.read(directory)
    assert len(rows) == run.diagnostics.LIMIT and rows[0]["turn"] == 1 and rows[-1]["turn"] == 19
    assert rows[0]["message"] is None and rows[0]["code"] == "invalid_prompt"
    assert run.sessions_command(["rm", directory.name, "-y"]) == 0
    assert not path.exists()


def test_local_validation_is_not_a_provider_rejection(launch, tmp_path, monkeypatch):
    server, _ = launch
    server.script = [[fakes.call("mlld", 1, source="show 1")], []]
    monkeypatch.setattr(run.Driver, "tool_mlld", Mock(return_value="done"))
    reject_request(server, monkeypatch, 2, 400, {"code": "invalid_prompt"})
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    first, = run.diagnostics.read(directory)
    with pytest.raises(run.Stop, match="effort") as exc:
        run.main(["--resume", directory.name, "--effort", "impossible", "-p", "Try again."])
    assert "invalid_prompt" not in str(exc.value) and "sessions diagnostics" not in str(exc.value)
    assert run.diagnostics.read(directory) == [first] and len(server.requests) == 2


def test_rejection_report_refuses_linked_trace(tmp_path):
    home = tmp_path / "home"
    directory = home / "sessions" / "example"
    directory.mkdir(parents=True)
    (home / "trace").symlink_to(tmp_path, target_is_directory=True)
    assert not run.diagnostics.save(directory, 1, '{}', None)
    assert not (tmp_path / directory.name).exists()
    with pytest.raises(OSError):
        run.diagnostics.read(directory)


def test_report_storage_failure_does_not_retry(launch, tmp_path, monkeypatch):
    server, _ = launch
    server.script = [[]]
    reject_request(server, monkeypatch, 1, 400, {"code": "invalid_prompt"})
    monkeypatch.setattr(run.diagnostics, "_path", Mock(side_effect=OSError("private reason")))
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    summary = fakes.meta(directory)["finish_summary"]
    assert "invalid_prompt" in summary and "Could not save" in summary and "private reason" not in summary
    assert len(server.requests) == 1


def reject_request(server, monkeypatch, at, status, error):
    original = fakes.send_sse
    rejected = []

    def send(handler, events):
        # A real rejection answers an identical retry the same way. Only a repaired request gets through.
        if len(server.requests) == at:
            rejected.append(server.requests[-1])
        if server.requests[-1] not in rejected:
            return original(handler, events)
        if status == "response.failed":
            return original(handler, [{"type": status, "response": {"error": error}}])
        if status == "error":
            return original(handler, [{"type": status, **error}])
        return fakes.send_json(handler, status, {"error": error})

    monkeypatch.setattr(fakes, "send_sse", send)


@pytest.mark.parametrize("status", [400, 422, "response.failed", "error"])
def test_rejected_edit_restores_completed_tool_batch(launch, tmp_path, monkeypatch, status):
    server, _ = launch
    server.script = [[fakes.call("mlld", 1, source="show 1")], [], [fakes.say("Recovered.")]]
    pure = run.History.pure
    plans = []

    def record(self, module, function, **args):
        plans.append(function)
        return pure(self, module, function, **args)

    monkeypatch.setattr(run.History, "pure", record)
    marker = "never echo diagnostics"
    detail = ("messages[3].content: unknown variant" if status == 422 else
              "No tool call found for function call output with call_id orphan.")
    reject_request(server, monkeypatch, 2, status, {"code": "validation_error", "message": detail + " " + marker})
    calls = []

    def edit(self, args, number):
        calls.append(number)
        orphan = {"type": "function_call_output", "call_id": "orphan", "output": "bad edit"}
        (self.host.h / "transcript.json").write_text(json.dumps([orphan]))
        return "tool ran once"

    monkeypatch.setattr(run.Driver, "tool_mlld", edit)
    assert run.main() == 0
    first, bad, fixed = [request["input"] for request in server.requests]
    assert plans.count("mergeEdit") == plans.count("repairPlan") == 1
    assert "editTransition" not in plans
    assert bad[0]["call_id"] == "orphan"
    assert fixed[0] == first[0] and "orphan" not in json.dumps(fixed)
    assert calls == [1] and json.dumps(fixed).count("tool ran once") == 1
    assert "last accepted transcript was restored" in json.dumps(fixed)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert fakes.meta(directory)["model_calls"] == 2 and fakes.meta(directory)["input_tokens"] == 2002
    assert not fakes.meta(directory)["transcript_edit_pending"]
    assert replay_screen(directory)["items"] == fakes.transcript(directory)
    assert "orphan" not in json.dumps(fakes.transcript(directory))
    assert all(marker.encode() not in p.read_bytes() for p in directory.rglob("*") if p.is_file())


@pytest.mark.parametrize("status", [400, 422, "response.failed", "error"])
def test_rejected_image_retry_preserves_text_and_tape(launch, tmp_path, monkeypatch, status):
    server, _ = launch
    server.script = [[fakes.call("mlld", 1, source="show 1")], [], [fakes.say("Recovered.")]]
    reject_request(server, monkeypatch, 2, status, {"code": "unknown_error",
                                                   "message": "input_image image_url normalization error"})

    def edit(self, args, number):
        items = fakes.transcript(self.host.h)
        items[0]["content"].append(run.agent.image_part(b"GIF89areject"))
        (self.host.h / "transcript.json").write_text(json.dumps(items))
        return "done"

    monkeypatch.setattr(run.Driver, "tool_mlld", edit)
    assert run.main() == 0
    first, bad, fixed = [request["input"] for request in server.requests]
    assert "input_image" in json.dumps(bad) and "image_url" not in json.dumps(fixed)
    assert fixed[0]["content"][0] == first[0]["content"][0]
    assert "last accepted transcript was restored" not in json.dumps(fixed)
    assert fixed[0]["content"][1]["text"] == run.providers.IMAGE_REMOVED
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert replay_screen(directory)["items"] == fakes.transcript(directory)
    assert "input_image" not in json.dumps(fakes.transcript(directory))


@pytest.mark.parametrize("transfer", [False, True, "gateway"])
@pytest.mark.parametrize("edit_again", [False, True])
def test_pending_rollback_survives_restart_but_not_transfer(launch, tmp_path, monkeypatch, transfer, edit_again):
    server, store = launch
    monkeypatch.setitem(run.agent.DEFAULT_CONFIG, "max_turns", 1)
    server.script = [[fakes.call("mlld", 1, source="show 1")], [], [fakes.say("Recovered.")]]

    def configure_gateway(team):
        home = tmp_path / ".firmhand"
        home.mkdir(exist_ok=True)
        gateway = dict(api_base=server.url + "/v1", api_key_env="FIXTURE_KEY", accounts={"gw-": team})
        (home / "config.json").write_text(json.dumps(dict(gateway=gateway, model="gw-test")))

    if transfer == "gateway":
        monkeypatch.setenv("FIXTURE_KEY", secrets.token_urlsafe())
        configure_gateway("old")

    def edit(self, args, number):
        self.tool_security = {"secret": True}
        (self.host.h / "transcript.json").write_text('[{"role":"user","content":"replacement"}]')
        return "secret marker"

    monkeypatch.setattr(run.Driver, "tool_mlld", edit)
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert len(server.requests) == 1
    assert "secret marker" not in json.dumps(history_events(directory))
    if edit_again:
        # A second edit must not replace the original fallback with the first unconfirmed edit.
        (directory / "transcript.json").write_text('[{"role":"user","content":"second replacement"}]')
    else:
        (directory / "transcript.json").unlink()
    (directory / ".state" / "transcript.last_good.json").unlink(missing_ok=True)
    reject_request(server, monkeypatch, 2, 400, {"message": "bad history"})
    if transfer == "gateway":
        configure_gateway("new")
    elif transfer:
        store.load.return_value = {"active": "other"}
    args = ["--resume", directory.name, "-p", "Keep this follow-up."]
    if transfer:
        assert run.main([*args, "--allow-account-change"]) == 1
        assert len(server.requests) == 2
        assert "Compute a number" not in json.dumps(server.requests[-1])
    else:
        assert run.main(args) == 0
        assert len(server.requests) == 3
        recovered = json.dumps(server.requests[-1]["input"])
        assert "Compute a number" in recovered and "replacement" not in recovered
        assert recovered.count("Keep this follow-up.") == 1
        assert "secret marker" not in recovered and "[withheld: secret]" in recovered
        assert recovered.count("[harness] turn 1 ") == 1
        restored = replay_screen(directory)
        assert restored["items"] == fakes.transcript(directory) and "rollback" not in restored
    if edit_again:
        assert server.requests[1]["input"][0]["content"] == "second replacement"


def test_clipboard_rejection_does_not_poison_live_followups(launch, tmp_path, monkeypatch):
    server, _ = launch
    server.script = [[], [fakes.say("No image.")], [fakes.say("Next reply.")]]
    reject_request(server, monkeypatch, 1, 400, {"code": "invalid_image_url"})
    with terminal_client(setup="from firmhand import inputs; inputs.clipboard_image = lambda: b'GIF89aclip'") as client:
        send, expect = client
        send(b"Review \x16\r")
        expect(b"Retrying without images")
        expect(b"No image.", final=True)
        send(b"Continue\r")
        expect(b"Next reply.", final=True)
    first, retry, next_turn = server.requests
    assert "image_url" in json.dumps(first["input"])
    for request in (retry, next_turn):
        assert "image_url" not in json.dumps(request["input"])
        assert run.providers.IMAGE_REMOVED in json.dumps(request["input"])
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert replay_screen(directory)["items"] == fakes.transcript(directory)
    assert fakes.meta(directory)["model_calls"] == 2


@pytest.mark.parametrize("status, message, attempts", [
    (422, "tools[0]: missing field name", 1), (422, "messages[1].content: too long", 1),
    (400, "Unsupported reasoning_effort", 1), (422, "input.2: invalid type", 2),
    (400, "unsupported service tier", 1), (400, "validation", 1), (400, "tools[0]: missing field name", 1),
    (400, "messages[0].content: invalid type", 2), (400, "invalid transcript", 2),
    ("error", "Unsupported service tier", 1),
])
def test_edit_repair_is_bounded_and_specific(launch, tmp_path, monkeypatch, status, message, attempts):
    server, _ = launch
    server.script = [[fakes.say("Original.")]]
    assert run.main() == 0
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    (directory / "transcript.json").write_text("[]")
    original = fakes.send_sse

    def reject(handler, events):
        error = {"code": "validation_error", "message": message}
        if status == "error":
            return original(handler, [{"type": "error", **error}])
        return fakes.send_json(handler, status, {"error": error})

    monkeypatch.setattr(fakes, "send_sse", reject)
    assert run.main(["--resume", directory.name, "-p", "Follow up."]) == 1
    assert len(server.requests) == 1 + attempts
    assert ("Original." in json.dumps(server.requests[-1])) == (attempts == 2)
    assert fakes.meta(directory)["model_calls"] == 1


def test_unrelated_400_keeps_offline_edit_on_resume(launch, tmp_path, monkeypatch):
    server, _ = launch
    server.script = [[fakes.say("Removed answer")], [], [fakes.say("Done")]]
    assert run.main() == 0
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    (directory / "transcript.json").write_text('[{"role":"user","content":"Visible replacement"}]')
    reject_request(server, monkeypatch, 2, 400, {"code": "unsupported_parameter", "message": "Unsupported tier"})
    assert run.main(["--resume", directory.name, "-p", "Failed question"]) == 1
    assert len(server.requests) == 2
    assert run.main(["--resume", directory.name, "-p", "Follow-up"]) == 0
    for request in server.requests[1:]:
        assert "Visible replacement" in str(request["input"]) and "Removed answer" not in str(request["input"])
    assert "Failed question" not in str(server.requests[-1]["input"])
    assert fakes.meta(directory)["transcript_edits"] == 1


def test_edit_repair_between_prompts_survives_refresh(launch, tmp_path, monkeypatch):
    server, store = launch
    server.script = [[fakes.say("Keep this reply.")], [], [], [fakes.say("Fixed.")], [fakes.say("Finished.")]]
    read = run.read_prompt
    original = fakes.send_sse

    def edit(answer=None):
        if answer == "Keep this reply.":
            directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
            (directory / "transcript.json").write_text('[{"role":"user","content":"invalid edit"}]')
        return read(answer)

    def send(handler, events):
        if len(server.requests) == 2:
            return fakes.send_json(handler, 400, {"error": "history rejected"})
        if len(server.requests) == 3:
            return fakes.send_json(handler, 401, {"error": "expired"})
        return original(handler, events)

    monkeypatch.setattr(run, "read_prompt", edit)
    monkeypatch.setattr(fakes, "send_sse", send)
    assert chat(monkeypatch, "Start.\nKeep this question.\nMore.\n") == 0
    assert len(server.requests) == 5 and store.access_token.call_count == 2
    assert server.requests[2] == server.requests[3]
    for request in server.requests[2:]:
        context = json.dumps(request["input"])
        assert "invalid edit" not in context
        assert context.count("Keep this reply.") == context.count("Keep this question.") == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert replay_screen(directory)["items"] == fakes.transcript(directory)
    assert fakes.meta(directory)["model_calls"] == 3


def test_image_rejection_stops_without_images(launch, monkeypatch):
    server, _ = launch
    reject_request(server, monkeypatch, 1, "error", {"code": "invalid_image"})
    assert run.main() == 1
    assert len(server.requests) == 1


EVENT_FIELDS = {"turn", "attempt", "stage", "http", "code", "next", "layer", "retry", "limit", "wait_s",
                "attempts", "waited_s", "log"}
LOG_FIELDS = (EVENT_FIELDS - {"log"}) | {"id", "timestamp", "outcome", "report", "request", "error"}


def fail_requests(server, monkeypatch, kind, numbers, marker, code=None):
    original = fakes.send_sse

    def send(handler, events):
        if len(server.requests) not in numbers:
            return original(handler, events)
        error = {"message": marker, "code": code or marker}
        if kind == "http400":
            return fakes.send_json(handler, 400, {"error": error}, {"x-request-id": "req_failure123"})
        if kind == "failed":
            return original(handler, [{"type": "response.failed", "response": {"error": error}}])
        frames = list(events)
        frames.pop()
        original(handler, frames)

    monkeypatch.setattr(fakes, "send_sse", send)


def observed(monkeypatch):
    events = []
    observe = run.agent.SessionHost.observe

    def record(self, kind, **data):
        if kind == "provider_failure":
            events.append(data)
        observe(self, kind, **data)

    monkeypatch.setattr(run.agent.SessionHost, "observe", record)
    return events


@pytest.mark.parametrize("kind, stage", [("cut", "stream"), ("failed", "stream"), ("http400", "http")])
def test_transient_provider_failure_recovers(launch, tmp_path, monkeypatch, capsys, kind, stage):
    server, store = launch
    marker = "untrusted provider detail"
    execute = Mock(return_value="one result")
    monkeypatch.setattr(run.Driver, "tool_mlld", execute)
    events = observed(monkeypatch)
    fail_requests(server, monkeypatch, kind, (2, 3), marker)
    partial = [fakes.call("mlld", 2, source="show 2")]
    server.script = [[fakes.call("mlld", 1, source="show 1")], partial, partial, [fakes.say("Recovered.")]]
    assert run.main() == 0
    # Neither the tool that already ran nor a call from a cut response runs because of a retry.
    execute.assert_called_once()
    assert len(server.requests) == 4 and server.requests[1] == server.requests[2] == server.requests[3]
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert "Recovered." in json.dumps(fakes.transcript(directory))
    path = directory / "log" / "provider-failures.jsonl"
    assert path.stat().st_mode & 0o777 == 0o600
    rows = failure_log(directory)
    assert [row["next"] for row in rows] == ["retry", "retry", "recovered"]
    assert [row.get("attempt") for row in rows] == [1, 2, None]
    assert all(row["turn"] == 2 and set(row) <= LOG_FIELDS for row in rows)
    assert all(row["stage"] == stage and row["layer"] == "stream" and row["wait_s"] > 0 for row in rows[:2])
    assert [row["retry"] for row in rows[:2]] == [1, 2]
    # Failures the reply does not explain share a longer limit than a recognized transient stream error.
    assert [row["limit"] for row in rows[:2]] == [22, 22]
    assert rows[2]["outcome"] == "recovered" and rows[2]["attempts"] == 2
    assert rows[2]["waited_s"] == pytest.approx(rows[0]["wait_s"] + rows[1]["wait_s"], abs=0.01)
    # The provider's words stay in the private diagnostics store. The log only says where that report is.
    report = {"store": f"trace/{directory.name}/rejections.json", "turn": 2}
    assert [row.get("report") for row in rows] == ([None] * 3 if kind == "cut" else [report, report, None])
    assert [row.get("http") for row in rows] == ([400, 400, None] if kind == "http400" else [None] * 3)
    assert not any("code" in row for row in rows)
    # Each event is the log line's public part, and points at that line.
    assert len(events) == 3 and all(set(event) <= EVENT_FIELDS for event in events)
    assert [event["log"] for event in events] == [{"path": "log/provider-failures.jsonl", "id": row["id"]}
                                                   for row in rows]
    for event, row in zip(events, rows):
        assert all(row[key] == value for key, value in event.items() if key != "log")
    # A failure the reply does not explain also points at the kept request; an event never does.
    assert [set(row.get("request", ())) for row in rows] == [{"sha256", "store"}, {"sha256", "store"}, set()]
    # The provider's own words are kept for the owner whenever the report had to withhold them.
    assert [set(row.get("error", ())) for row in rows] == (
        [set()] * 3 if kind == "cut" else [{"sha256", "store"}, {"sha256", "store"}, set()])
    out, err = capsys.readouterr()
    token = store.load.return_value["accounts"]["original"]["access_token"]
    text = path.read_text()
    # Session files can be exported: the request ID stays in the private report the line points to.
    private = [marker, "Compute a number.", "instructions", "show 1", "req_failure123", token]
    assert not any(value in text for value in private)
    assert marker not in out + err
    assert "retrying in" in err and "log/provider-failures.jsonl" in err
    assert all(marker.encode() not in item.read_bytes() for item in directory.rglob("*") if item.is_file())


@pytest.mark.parametrize("kind, message", [
    ("cut", "stream ended before a complete response"),
    ("failed", "provider reported a failed response"),
    ("http400", "request failed (HTTP 400)"),
])
def test_transient_provider_failure_exhausts(launch, tmp_path, monkeypatch, kind, message):
    server, _ = launch
    retry_config(tmp_path, stream_max_retries=3, rejection_max_retries=3)
    requests = 4
    execute = Mock(side_effect=AssertionError("ran a tool from a failed response"))
    monkeypatch.setattr(run.Driver, "tool_mlld", execute)
    events = observed(monkeypatch)
    fail_requests(server, monkeypatch, kind, range(1, 20), "untrusted provider detail")
    server.script = [[fakes.call("mlld", 1, source="show 1")]] * 6
    assert run.main() == 1
    execute.assert_not_called()
    assert len(server.requests) == requests and all(r == server.requests[0] for r in server.requests)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    summary = fakes.meta(directory)["finish_summary"]
    assert message in summary and f"Stopped after {requests} attempts over" in summary
    assert str(directory / "log" / "provider-failures.jsonl") in summary
    rows = failure_log(directory)
    assert [row["next"] for row in rows] == ["retry"] * (requests - 1) + ["stop"]
    assert [row["attempt"] for row in rows] == list(range(1, requests + 1))
    assert [(row["layer"], row["retry"], row["limit"]) for row in rows[:-1]] == [
        ("stream", n, 3) for n in range(1, requests)]
    assert "ended early" not in summary
    # The waits back off: each is about twice the one before.
    assert all(1.5 < later["wait_s"] / earlier["wait_s"] < 2.5 for earlier, later in zip(rows, rows[1:-1]))
    last = rows[-1]
    assert last["outcome"] == "stopped" and last["attempts"] == requests and "wait_s" not in last
    assert last["waited_s"] == pytest.approx(sum(row["wait_s"] for row in rows[:-1]), abs=0.01)
    assert events[-1]["next"] == "stop" and events[-1]["log"]["id"] == last["id"]
    assert "untrusted" not in json.dumps(events)


@pytest.mark.parametrize("kind, code", [
    ("http400", "content_policy_violation"), ("failed", "insufficient_quota"), ("failed", "invalid_request_error"),
    ("http400", "invalid_prompt"), ("failed", "invalid_prompt"), ("failed", "cyber_policy"),
])
def test_recognized_provider_rejection_stops_at_once(launch, tmp_path, monkeypatch, kind, code):
    server, _ = launch
    fail_requests(server, monkeypatch, kind, range(1, 20), "untrusted provider detail", code)
    server.script = [[fakes.say("must not arrive")]] * 3
    assert run.main() == 1
    assert len(server.requests) == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    row, = failure_log(directory)
    assert row["next"] == "stop" and row["code"] == code and row["attempts"] == row["attempt"] == 1
    assert row["outcome"] == "stopped" and row["waited_s"] == 0
    assert "Stopped after 1 attempt." in fakes.meta(directory)["finish_summary"]
    if code == "cyber_policy":
        # The provider decides this on content. Say so, rather than "a failed response".
        assert "flagged for possible cybersecurity risk (cyber_policy)" in fakes.meta(directory)["finish_summary"]


def test_terminal_shows_failed_attempts_and_the_log(launch, tmp_path, monkeypatch):
    server, _ = launch
    retry_config(tmp_path, rejection_max_retries=1)
    fail_requests(server, monkeypatch, "cut", (1, *range(3, 20)), "untrusted provider detail")
    server.script = [[fakes.say("lost")], [fakes.say("Recovered.")]] + [[fakes.say("lost")]] * 6
    with terminal_client() as (send, expect):
        send(b"Check\r")
        seen = expect(b"Recovered.", final=True)
        assert b"Provider stream failed: attempt 1, stream retry 1 of 1; retrying in" in seen
        # The notice can wrap between words at this width.
        assert b"log/provider-failures.jsonl" in seen and b"(pf_" in seen
        send(b"Again\r")
        seen = expect(b"Stopped after 2 attempts over 0s of waiting.")
        assert b"Provider stream failed: attempt 1, stream retry 1 of 1; retrying in" in seen
        assert b"stream ended before a complete response arrived." in seen
        seen = expect(b"provider-failures.jsonl")
        assert b"Failure" in seen
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    rows = [row for row in failure_log(directory) if row["turn"] <= 2]
    assert [row["next"] for row in rows] == ["retry", "recovered", "retry", "stop"]


def kept_requests(tmp_path, directory):
    folder = tmp_path / ".firmhand" / "trace" / directory.name / "rejected"
    return folder, sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def bare_400(server, monkeypatch, numbers, bodies=("Bad Request",), delay=0):
    original = fakes.send_sse

    def send(handler, events):
        if len(server.requests) not in numbers:
            return original(handler, events)
        time.sleep(delay)
        body = bodies[(len(server.requests) - 1) % len(bodies)].encode()
        handler.send_response(400)
        handler.send_header("Content-Type", "text/plain")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("x-request-id", f"req_distinct{len(server.requests)}")
        handler.end_headers()
        handler.wfile.write(body)

    monkeypatch.setattr(fakes, "send_sse", send)


def test_identical_immediate_400_uses_its_whole_limit_and_keeps_the_request(launch, tmp_path, monkeypatch, capsys):
    server, store = launch
    retry_config(tmp_path, rejection_max_retries=5)
    events = observed(monkeypatch)
    bare_400(server, monkeypatch, range(1, 20))
    server.script = [[fakes.say("must not arrive")]] * 14
    monkeypatch.setattr(sys, "argv", ["firmhand", "-p", "Compute a number.", "--json"])
    assert run.main() == 1
    # Identical rejections do not end the episode early: every retry of the limit is spent on the same request,
    # under the session's own cache key.
    assert len(server.requests) == 6 and all(request == server.requests[0] for request in server.requests)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    stored = fakes.meta(directory)["session_id"]
    assert server.requests[0]["prompt_cache_key"] == stored
    assert {headers["session_id"].replace("-", "") for headers in server.headers} == {stored}
    summary = fakes.meta(directory)["finish_summary"]
    assert "ended early" not in summary and "Stopped after 6 attempts over" in summary
    assert str(directory / "log" / "provider-failures.jsonl") in summary
    folder, names = kept_requests(tmp_path, directory)
    digest = hashlib.sha256((folder / names[0]).read_bytes()).hexdigest()
    # Identical retries share one file, named by its content.
    assert names == [f"{digest[:16]}.json", f"{digest[:16]}.meta.json"]
    assert f"saved for inspection: {folder / names[0]}" in summary
    assert all((folder / name).stat().st_mode & 0o777 == 0o600 for name in names)
    assert json.loads((folder / names[0]).read_text()) == server.requests[0]
    note = json.loads((folder / names[1]).read_text())
    assert note["sha256"] == digest and note["count"] == 6 and note["turn"] == 1
    assert set(note["headers"]) == {"Content-Type", "session_id"}
    token = store.load.return_value["accounts"]["original"]["access_token"]
    kept = "".join((folder / name).read_text() for name in names)
    assert token not in kept and "req_distinct" not in kept and "uthorization" not in kept
    ref = {"sha256": digest, "store": f"trace/{directory.name}/rejected/{names[0]}"}
    rows = failure_log(directory)
    assert [row["next"] for row in rows] == ["retry"] * 5 + ["stop"]
    assert [row["limit"] for row in rows[:5]] == [5] * 5
    assert all(row["request"] == ref and set(row) <= LOG_FIELDS for row in rows)
    reports = run.diagnostics.read(directory)
    assert len(reports) == 6
    assert all((row["request_sha256"], row["request_store"]) == (digest, ref["store"]) for row in reports)
    # Only the hash and the store path leave the private store. The events carry neither.
    assert all(set(event) <= EVENT_FIELDS for event in events)
    out, err = capsys.readouterr()
    assert digest not in out + json.dumps(events) and "req_distinct" not in out + err
    # The wire body names its fields; no session file, event or output line is a copy of it.
    wire = ('"parallel_tool_calls"', '"prompt_cache_key"', '"instructions"')
    assert not any(key in out + json.dumps(events) for key in wire)
    for path in directory.rglob("*"):
        if path.is_file():
            text = path.read_text(errors="replace")
            assert "req_distinct" not in text and not any(key in text for key in wire), path


@pytest.mark.parametrize("case", ["changing", "recovers"])
def test_code_less_400_keeps_the_request_and_the_accepted_one(launch, tmp_path, monkeypatch, case):
    server, _ = launch
    retry_config(tmp_path, rejection_max_retries=4)
    if case == "changing":
        bare_400(server, monkeypatch, range(1, 20), bodies=("Bad Request", "Bad Request", "Busy"))
    else:
        bare_400(server, monkeypatch, (1,))
    server.script = [[fakes.say("Recovered.")]] * 6
    assert run.main() == (1 if case == "changing" else 0)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    folder, names = kept_requests(tmp_path, directory)
    rows = failure_log(directory)
    assert len({request["prompt_cache_key"] for request in server.requests}) == 1
    if case == "changing":
        assert len(server.requests) == 5 and [row["next"] for row in rows] == ["retry"] * 4 + ["stop"]
        assert len(names) == 2
    else:
        assert len(server.requests) == 2 and [row["next"] for row in rows] == ["retry", "recovered"]
        rejected, = (name for name in names if re.fullmatch(r"[0-9a-f]{16}\.json", name))
        # The first accepted request after the rejection is kept once, for comparison.
        assert names == sorted([rejected, rejected.replace(".json", ".meta.json"), f"accepted-after-{rejected}"])
        accepted = folder / f"accepted-after-{rejected}"
        assert json.loads(accepted.read_text()) == server.requests[1] == json.loads((folder / rejected).read_text())
        assert accepted.stat().st_mode & 0o777 == 0o600
        assert "request" not in rows[1]


def test_accepted_request_is_kept_after_a_stopped_episode(launch, tmp_path, monkeypatch):
    server, _ = launch
    retry_config(tmp_path, rejection_max_retries=1)
    bare_400(server, monkeypatch, (1, 2))
    server.script = [[]] * 2 + [[fakes.say("Accepted.")], [fakes.say("Again.")]]
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert run.main(["--resume", directory.name, "-p", "Carry on."]) == 0
    assert run.main(["--resume", directory.name, "-p", "Once more."]) == 0
    folder, names = kept_requests(tmp_path, directory)
    accepted, = (name for name in names if name.startswith("accepted-after-"))
    # Only the first accepted request is kept, not the ones after it.
    assert len(names) == 3 and json.loads((folder / accepted).read_text()) == server.requests[2]


def test_rejected_store_is_bounded_private_and_refuses_links(tmp_path):
    from firmhand.host import rejected

    directory = tmp_path / "home" / "sessions" / "example"
    directory.mkdir(parents=True)
    folder = tmp_path / "home" / "trace" / "example" / "rejected"
    refs = []
    for n in range(7):
        body = json.dumps({"input": [n]})
        refs.append(rejected.save(directory, {"kind": "rejected", "body": body, "headers": {
            "Content-Type": "application/json", "Authorization": "Bearer secret", "Cookie": "secret"}}, n, "secret"))
        os.utime(folder / f"{refs[-1]['sha256'][:16]}.json", (n, n))
    kept = sorted(path.name for path in folder.iterdir() if rejected.BODY.match(path.name))
    assert kept == sorted(f"{ref['sha256'][:16]}.json" for ref in refs[2:])
    assert len(list(folder.iterdir())) == 10 and "secret" not in "".join(p.read_text() for p in folder.iterdir())
    assert rejected.pending(directory)
    accepted = rejected.save(directory, {"kind": "accepted", "body": "{}"}, 8, None)
    assert accepted["store"] == f"trace/example/rejected/accepted-after-{refs[-1]['sha256'][:16]}.json"
    assert not rejected.pending(directory)
    assert rejected.save(directory, {"kind": "accepted", "body": "{}"}, 9, None) is None
    # A body that echoes the credential, is not a request, or would be written through a link is not kept.
    assert rejected.save(directory, {"kind": "rejected", "body": '{"key": "secret"}'}, 9, "secret") is None
    assert rejected.save(directory, {"kind": "rejected", "body": "[]"}, 9, None) is None
    other = tmp_path / "home" / "sessions" / "linked"
    other.mkdir()
    (tmp_path / "home" / "trace" / "linked").symlink_to(tmp_path, target_is_directory=True)
    assert rejected.save(other, {"kind": "rejected", "body": "{}"}, 1, None) is None
    assert not (tmp_path / "rejected").exists() and not rejected.pending(other)


@pytest.mark.parametrize("message", ["Nicht unterstützt: \u00e9\u4e2d\u6587", "x" * 40000, "holds the credential"])
def test_stream_error_keeps_the_provider_words_and_the_request_privately(launch, tmp_path, monkeypatch, capsys,
                                                                         message):
    server, store = launch
    retry_config(tmp_path, rejection_max_retries=1)
    events = observed(monkeypatch)
    original = fakes.send_sse
    leaked = message == "holds the credential"

    def send(handler, frames):
        token = store.load.return_value["accounts"]["original"]["access_token"]
        text = f"{message} {token}" if leaked else message
        failed = {"type": "error", "code": "unlisted_code", "message": text, "param": "input[3]",
                  "sequence_number": 4}
        original(handler, [*list(frames)[:2], failed])

    monkeypatch.setattr(fakes, "send_sse", send)
    server.script = [[fakes.say("never")]] * 3
    monkeypatch.setattr(sys, "argv", ["firmhand", "-p", "Compute a number.", "--json"])
    assert run.main() == 1
    assert len(server.requests) == 2 and server.requests[0] == server.requests[1]
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    folder, names = kept_requests(tmp_path, directory)
    reports = run.diagnostics.read(directory)
    rows = failure_log(directory)
    # The sanitized report is what it was: nothing of the provider's words.
    assert [(row["stage"], row["code"], row["message"]) for row in reports] == [("error", "withheld", "withheld")] * 2
    body, = (name for name in names if re.fullmatch(r"[0-9a-f]{16}\.json", name))
    assert json.loads((folder / body).read_text()) == server.requests[0]
    assert all(row["request_store"] == f"trace/{directory.name}/rejected/{body}" for row in reports)
    assert all(row["request"]["store"] == f"trace/{directory.name}/rejected/{body}" for row in rows)
    note = json.loads((folder / body.replace(".json", ".meta.json")).read_text())
    sent = note["sent"]
    assert sent["url"].endswith("/v1/responses") and sent["body_bytes"] == (folder / body).stat().st_size
    assert sent["header_names"] == ["Content-Type", "session_id"] and note["count"] == 2
    assert sent["stream_events"] == 3 and len(sent["last_events"]) == 3 and sent["last_events"][-1] == "error"
    errors = [name for name in names if name.startswith("error-")]
    if leaked:
        # Words that carry the credential are not kept anywhere.
        assert not errors and not any("error_store" in row for row in reports)
        assert not any("error" in row for row in rows)
    else:
        name, = errors
        path = folder / name
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        assert name == f"error-{digest[:16]}.json" and path.stat().st_mode & 0o777 == 0o600
        assert len(data) <= 16 * 1024
        ref = {"sha256": digest, "store": f"trace/{directory.name}/rejected/{name}"}
        assert all((row["error_sha256"], row["error_store"]) == (digest, ref["store"]) for row in reports)
        assert all(row["error"] == ref for row in rows)
        if len(message) < 1000:
            kept = json.loads(data)
            assert kept == {"stage": "error", "event": "error", "sequence_number": 4, "error": {
                "code": "unlisted_code", "type": "error", "message": message, "param": "input[3]"}}
        else:
            assert b"unlisted_code" in data and b"x" * 1000 in data
    # Nothing raw leaves the private store.
    out, err = capsys.readouterr()
    shown = out + err + json.dumps(events)
    assert "unlisted_code" not in shown and message[:20] not in shown and "input[3]" not in shown
    assert all(set(event) <= EVENT_FIELDS for event in events)
    for item in directory.rglob("*"):
        if item.is_file():
            text = item.read_text(errors="replace")
            assert "unlisted_code" not in text and message[:20] not in text, item


def test_error_store_is_bounded(tmp_path):
    from firmhand.host import rejected

    directory = tmp_path / "home" / "sessions" / "example"
    directory.mkdir(parents=True)
    folder = tmp_path / "home" / "trace" / "example" / "rejected"
    refs = []
    for n in range(13):
        refs.append(rejected.save(directory, {"kind": "error", "body": json.dumps({"error": n})}, n, None))
        os.utime(folder / refs[-1]["store"].rsplit("/", 1)[1], (n, n))
    kept = sorted(path.name for path in folder.iterdir())
    assert kept == sorted(ref["store"].rsplit("/", 1)[1] for ref in refs[3:]) and len(kept) == 10
    assert all((folder / name).stat().st_mode & 0o777 == 0o600 for name in kept)
    # The same words are one file, and a body's own bound is separate.
    assert rejected.save(directory, {"kind": "error", "body": json.dumps({"error": 12})}, 14, None) == refs[-1]
    assert rejected.save(directory, {"kind": "rejected", "body": "{}"}, 14, None)
    assert len([path for path in folder.iterdir() if path.name.startswith("error-")]) == 10
    assert rejected.save(directory, {"kind": "sent", "url": "https://example.invalid/v1", "header_names": ["A b"],
                                     "events": 2, "recent": ["response.created", "not a name!"]}, 14, None)
    note, = (json.loads(path.read_text()) for path in folder.iterdir() if path.name.endswith(".meta.json"))
    assert note["sent"] == {"body_bytes": 2, "url": "https://example.invalid/v1", "header_names": [],
                            "stream_events": 2, "last_events": ["response.created"]}


LAPSED = {"error": {"message": "Bad Request", "type": None, "code": None, "param": None}, "status": 400}


def answer_400(server, monkeypatch, numbers, body):
    original = fakes.send_sse

    def send(handler, events):
        if len(server.requests) in numbers:
            return fakes.send_json(handler, 400, body)
        return original(handler, events)

    monkeypatch.setattr(fakes, "send_sse", send)


def bearer(server, number):
    return server.headers[number]["Authorization"]


def test_bare_400_renews_a_lapsed_login_once_and_resends(launch, tmp_path, monkeypatch, capsys):
    server, store = launch
    events = observed(monkeypatch)
    execute = Mock(return_value="one result")
    monkeypatch.setattr(run.Driver, "tool_mlld", execute)
    answer_400(server, monkeypatch, (2,), LAPSED)
    server.script = [[fakes.call("mlld", 1, source="show 1")], [], [fakes.say("Finished.")]]
    assert run.main() == 0
    execute.assert_called_once()
    # One renewal, and the same request goes out again under the new login.
    assert len(server.requests) == 3 and server.requests[1] == server.requests[2]
    assert store.access_token.call_count == 2
    store.access_token.assert_called_with(force_refresh=True)
    assert bearer(server, 0) == bearer(server, 1) != bearer(server, 2)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    rows = failure_log(directory)
    assert [(row["next"], row.get("layer"), row.get("http")) for row in rows] == [
        ("retry", "refresh", 400), ("recovered", None, None)]
    assert rows[0]["wait_s"] == 0 and rows[1]["attempts"] == 1 and set(rows[0]) <= LOG_FIELDS
    assert events[0]["layer"] == "refresh" and all(set(event) <= EVENT_FIELDS for event in events)
    out, err = capsys.readouterr()
    assert "request failed (HTTP 400): attempt 1; renewing the login" in err
    tokens = [bearer(server, n).split()[-1] for n in range(3)]
    shown = out + err + json.dumps(events) + (directory / "log" / "provider-failures.jsonl").read_text()
    assert not any(token in shown for token in tokens)
    assert fakes.meta(directory)["turn"] == 2


def test_bare_400_that_outlives_the_renewal_takes_its_ordinary_schedule(launch, tmp_path, monkeypatch):
    server, store = launch
    retry_config(tmp_path, rejection_max_retries=2)
    answer_400(server, monkeypatch, range(1, 20), LAPSED)
    server.script = [[fakes.say("never")]] * 6
    assert run.main() == 1
    # The renewal, then the two ordinary retries: one renewal only, and no advice to log in again.
    assert len(server.requests) == 4 and store.access_token.call_count == 2
    assert bearer(server, 0) != bearer(server, 1) == bearer(server, 2) == bearer(server, 3)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    summary = fakes.meta(directory)["finish_summary"]
    assert "request failed (HTTP 400)" in summary and "Stopped after 4 attempts over" in summary
    assert "firmhand login" not in summary and "rejected the login" not in summary
    rows = failure_log(directory)
    assert [(row["next"], row.get("layer")) for row in rows] == [
        ("retry", "refresh"), ("retry", "stream"), ("retry", "stream"), ("stop", None)]
    assert [row["attempt"] for row in rows] == [1, 2, 3, 4]
    folder, names = kept_requests(tmp_path, directory)
    assert len([name for name in names if re.fullmatch(r"[0-9a-f]{16}\.json", name)]) == 1


@pytest.mark.parametrize("body", [
    {"error": {"message": "Bad Request", "type": None, "code": "bad_request", "param": None}},
    {"error": {"message": "Bad request body", "type": None, "code": None, "param": None}},
    {"error": {"message": "Bad Request", "type": None, "code": None, "param": "input"}},
    {"error": {"message": "Bad Request", "type": "invalid_request_error", "code": None, "param": None}},
    {"detail": "Bad Request"}, "Bad Request",
])
def test_other_400_bodies_do_not_renew_the_login(launch, tmp_path, monkeypatch, body):
    server, store = launch
    retry_config(tmp_path, rejection_max_retries=1)
    answer_400(server, monkeypatch, range(1, 20), body)
    server.script = [[fakes.say("never")]] * 3
    assert run.main() == 1
    assert store.access_token.call_count == 1 and len({bearer(server, n) for n in range(len(server.requests))}) == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert not any(row.get("layer") == "refresh" for row in failure_log(directory))


def test_failure_log_refuses_a_shared_file(tmp_path):
    record = {"turn": 1, "attempt": 1, "stage": "stream", "next": "stop", "attempts": 1, "waited_s": 0}
    path = tmp_path / failurelog.NAME
    assert failurelog.append(tmp_path, record) == {"path": failurelog.NAME, "id": failure_log(tmp_path)[0]["id"]}
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    assert failurelog.append(tmp_path, record) is None and len(failure_log(tmp_path)) == 1
    path.unlink()
    path.symlink_to(tmp_path / "elsewhere")
    assert failurelog.append(tmp_path, record) is None and not (tmp_path / "elsewhere").exists()


@pytest.mark.parametrize("change", [
    {"stage": "untrusted provider detail"}, {"code": "untrusted provider detail"}, {"http": "400"}, {"turn": 2},
    {"next": "wait"}, {"layer": "other"}, {"wait_s": float("inf")}, {"message": "untrusted provider detail"},
])
def test_failure_event_keeps_only_the_fixed_vocabulary(change):
    value = {"turn": 1, "attempt": 1, "stage": "http", "http": 400, "code": "invalid_prompt", "next": "retry",
             "layer": "stream", "retry": 1, "limit": 2, "wait_s": 0.2}
    codes = {"invalid_prompt"}
    assert failurelog.event(value, 1, codes, run.Stop) == value
    recovered = {"turn": 1, "next": "recovered", "attempts": 3, "waited_s": 1.4}
    assert failurelog.event(recovered, 1, codes, run.Stop) == recovered
    with pytest.raises(run.Stop):
        failurelog.event({**recovered, "recovered_with": "fresh_key"}, 1, codes, run.Stop)
    assert "key" not in failurelog.event({**value, "key": "fresh"}, 1, codes, run.Stop)
    if "message" in change:
        assert failurelog.event({**value, **change}, 1, codes, run.Stop) == value
    else:
        with pytest.raises(run.Stop):
            failurelog.event({**value, **change}, 1, codes, run.Stop)


def test_native_retry_policy(provider_call):
    def retry(function, **args):
        return provider_call(function, module="./retry.mld", **args)

    clock = {"seconds": 784111767, "nanos": 500000}
    assert retry("retryAfter", raw="Sun, 06 Nov 1994 08:49:37 GMT", clock=clock) == pytest.approx(9.9995)
    assert retry("retryAfter", raw="Sun, 06 Nov 1994 08:49:07 GMT", clock=clock) == 0
    assert retry("retryAfter", raw=" 0.125 ", clock=clock) == 0.125
    assert retry("retryAfter", raw="not a date", clock=clock) is None
    cfg = {"request_max_retries": 4, "stream_max_retries": 5}
    failure = {"layer": "request", "status": "failed", "http": 503}
    state = {}
    for n in range(4):
        plan = retry("retryPlan", cfg=cfg, failure=failure, previous=state, clock=clock)
        assert plan["event"]["wait_s"] == pytest.approx(0.2 * 2 ** n)
        state = plan["state"]
    assert retry("retryPlan", cfg=cfg, failure=failure, previous=state, clock=clock) is None
    cfg["retry_budget_s"] = 0.1
    assert retry("retryPlan", cfg=cfg, failure=failure, previous={}, clock=clock) is None
    # The default stream schedule backs off to a minute a try and gives up after about five minutes.
    cfg = provider_call("settings", module="./settings.mld", options={"model": "gpt-6.1-sol"}, prices={}, host={})
    assert (cfg["request_max_retries"], cfg["stream_max_retries"], cfg["retry_budget_s"]) == (4, 12, None)
    cut = {"status": "interrupted", "cut": True}
    transient = {"layer": "stream", "status": "failed", "code": "server_error"}
    state, waits = {}, []
    for n in range(12):
        plan = retry("retryPlan", cfg=cfg, failure=transient, previous=state, clock=clock)
        assert plan["action"] == {"layer": "stream", "attempt": n + 1, "max_retries": 12, "fallback": False,
                                  "wait_s": plan["event"]["wait_s"]}
        waits.append(plan["event"]["wait_s"])
        state = plan["state"]
    assert waits == pytest.approx([min(60, 0.2 * 2 ** n) for n in range(12)])
    assert 270 < sum(waits) < 300 and state["waited"] == pytest.approx(sum(waits))
    assert retry("retryPlan", cfg=cfg, failure=transient, previous=state, clock=clock) is None
    advised = {"layer": "stream", "status": "rate_limit", "after": 90}
    assert retry("retryPlan", cfg=cfg, failure=advised, previous={}, clock=clock)["event"]["wait_s"] == 90
    assert retry("retryPlan", cfg={**cfg, "retry_budget_s": 1}, failure=cut,
                 previous={"waited": 0.9}, clock=clock) is None
    assert retry("retryPlan", cfg=cfg, failure=cut, previous={"waited": 3599.9},
                 clock=clock) is None
    # A finished response with an unusable call is not a cut stream: sending it again would only repeat it.
    stops = [{"status": "interrupted"}, {"status": "failed", "category": "provider", "code": "insufficient_quota"},
             {"status": "failed", "category": "provider", "permanent": True},
             {"status": "failed", "category": "http", "http": 400, "permanent": True},
             {"status": "failed", "category": "provider", "code": "server_overloaded"},
             {"status": "failed", "category": "provider", "repair": {"edit": True, "images": False}},
             {"status": "failed", "category": "http", "http": 400, "repair": {"edit": False, "images": True}},
             {"status": "failed", "category": "http", "http": 400, "code": "invalid_request_error"},
             {"status": "failed", "category": "http", "http": 422},
             {"status": "failed", "category": "http", "http": 404},
             {"status": "context_full"}, {"status": "usage_limit"}, {"status": "failed", "category": "transport"},
             {"status": "failed", "category": "http", "http": 400, "code": "invalid_prompt"},
             {"status": "failed", "category": "provider", "code": "invalid_prompt"},
             {"kind": "http", "http": 400}, {"kind": "http", "http": 422}]
    for stop in stops:
        assert retry("retryPlan", cfg=cfg, failure=stop, previous={}, clock=clock) is None, stop
    # A cut stream, an uncoded stream failure and a bare 400 have cleared only after several minutes, so they
    # back off the same way for longer: 22 retries, about fifteen minutes.
    assert cfg["rejection_max_retries"] == 22
    for bare, limit in [({"status": "failed", "category": "provider"}, 22), (cut, 22),
                        ({"status": "failed", "category": "http", "http": 400}, 22)]:
        state, again = {}, []
        for n in range(limit):
            plan = retry("retryPlan", cfg=cfg, failure=bare, previous=state, clock=clock)
            assert (plan["action"]["layer"], plan["action"]["attempt"], plan["action"]["max_retries"]) == (
                "stream", n + 1, limit)
            again.append(plan["event"]["wait_s"])
            state = plan["state"]
        assert again == pytest.approx([min(60, 0.2 * 2 ** n) for n in range(limit)]) and max(again) == 60
        assert 14 * 60 < sum(again) < 16 * 60
        assert retry("retryPlan", cfg=cfg, failure=bare, previous=state, clock=clock) is None
    assert retry("retryPlan", cfg={**cfg, "rejection_max_retries": 0},
                 failure={"status": "failed", "category": "http", "http": 400}, previous={}, clock=clock) is None
    assert retry("retryPlan", cfg={**cfg, "retry_budget_s": 1}, failure={"status": "failed", "http": 400},
                 previous={"waited": 0.9}, clock=clock) is None
    for message, category in [("invalid certificate", "certificate"), ("policy denied", "policy"),
                              ("other private text", "transport")]:
        error = retry("transportFailure", error={"message": message})
        assert error == {"status": "failed", "category": category}
        with pytest.raises(run.Stop) as exc:
            run.Driver.answer(error)
        assert category in str(exc.value) and message not in str(exc.value)


@pytest.mark.parametrize("failure", ["network", "503", "429", "stream"])
def test_transient_retry_after_tool(launch, tmp_path, monkeypatch, failure):
    server, _ = launch
    original = fakes.send_sse
    execute = Mock(return_value="one result")
    monkeypatch.setattr(run.Driver, "tool_mlld", execute)
    received = []

    def send(handler, events):
        received.append(time.monotonic())
        if len(server.requests) == 2:
            if failure == "network":
                handler.close_connection = True
                return
            if failure == "stream":
                return original(handler, [{"type": "error", "code": "rate_limit_error", "retry_after_ms": 350}])
            return fakes.send_json(handler, int(failure), {}, {"Retry-After": "0.35"})
        original(handler, events)

    monkeypatch.setattr(fakes, "send_sse", send)
    server.script = [[fakes.call("mlld", 1, source="show 1")], [], [fakes.say("Recovered.")]]
    assert run.main() == 0
    execute.assert_called_once()
    assert len(server.requests) == 3 and server.requests[1] == server.requests[2]
    assert received[2] - received[1] >= (0.17 if failure == "network" else 0.34)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    meta = fakes.meta(directory)
    assert meta["model_calls"] == meta["turn"] == 2 and meta["input_tokens"] == 2002
    assert meta["tool_calls"] == 1
    assert replay_screen(directory)["items"] == fakes.transcript(directory)
    assert "Recovered." in json.dumps(fakes.transcript(directory))


def test_console_retry_wait_requires_matching_turn(launch, tmp_path, monkeypatch):
    server, _ = launch
    send = fakes.send_sse
    service = run.Driver.host_service

    def busy(handler, events):
        if len(server.requests) == 1:
            return fakes.send_json(handler, 503, {}, {"Retry-After": "0"})
        return send(handler, events)

    def stale(self, name, value, deadline):
        receipt = service(self, name, value, deadline)
        return dict(receipt, turn=0) if name == "retry" else receipt

    monkeypatch.setattr(fakes, "send_sse", busy)
    monkeypatch.setattr(run.Driver, "host_service", stale)
    server.script = [[], [fakes.say("must not send")]]
    assert run.main() == 1
    assert len(server.requests) == 1
    directory, = (tmp_path / ".firmhand/sessions").iterdir()
    assert not fakes.meta(directory)["model_calls"]


@pytest.mark.parametrize("case, expected", [("refresh", 3), ("budget", 1), ("cap", 2), ("quota", 1)])
def test_transient_retry_limits(launch, tmp_path, monkeypatch, case, expected):
    server, store = launch
    config = tmp_path / ".firmhand" / "config.json"
    config.parent.mkdir()
    settings = {"request_max_retries": 1} if case in ("refresh", "cap") else {"retry_budget_s": 0.25}
    config.write_text(json.dumps(settings))

    def send(handler, events):
        if case == "refresh" and len(server.requests) == 2:
            return fakes.send_json(handler, 401, {})
        error = {"code": "insufficient_quota"} if case == "quota" else {}
        delay = "2" if case == "budget" else "0"
        return fakes.send_json(handler, 503, {"error": error}, {"Retry-After": delay})

    monkeypatch.setattr(fakes, "send_sse", send)
    assert run.main() == 1
    assert len(server.requests) == expected and all(r == server.requests[0] for r in server.requests)
    assert store.access_token.call_count == (2 if case == "refresh" else 1)
    directory, = (config.parent / "sessions").iterdir()
    meta = fakes.meta(directory)
    assert "HTTP 503" in meta["finish_summary"] and meta["model_calls"] == meta["turn"] == 0


@pytest.mark.parametrize("status, code", [(401, "expired"), (400, "token_expired")])
def test_refresh_retries_only_rejected_request(launch, tmp_path, monkeypatch, status, code):
    server, store = launch
    original = fakes.send_sse
    execute = Mock(return_value="tool result")
    monkeypatch.setattr(run.Driver, "tool_mlld", execute)

    def send(handler, events):
        if len(server.requests) == 2:
            return fakes.send_json(handler, status, {"error": {"code": code}})
        original(handler, events)

    monkeypatch.setattr(fakes, "send_sse", send)
    server.script = [[fakes.call("mlld", 1, source="show 1")], [], [fakes.say("Finished.")]]
    assert run.main() == 0
    execute.assert_called_once()
    assert len(server.requests) == 3 and server.requests[1] == server.requests[2]
    assert store.access_token.call_count == 2
    store.access_token.assert_called_with(force_refresh=True)
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    meta = fakes.meta(directory)
    assert meta["turn"] == meta["model_calls"] == 2
    assert meta["input_tokens"] == 2002 and meta["tool_calls"] == 1
    assert len(fakes.developer_texts(fakes.transcript(directory))) == 2


@pytest.mark.parametrize("change", ["repeat", "switch", "blanks", "turn_limit"])
def test_refresh_is_bounded(launch, tmp_path, monkeypatch, change):
    server, store = launch
    original = fakes.send_sse
    if change == "turn_limit":
        monkeypatch.setitem(run.agent.DEFAULT_CONFIG, "max_turns", 1)

    def send(handler, events):
        if change == "switch":
            store.load.return_value = {"active": "another"}
        if change == "blanks" and len(server.requests) != 3:
            return original(handler, events)
        fakes.send_json(handler, 401, {"error": "expired"})

    monkeypatch.setattr(fakes, "send_sse", send)
    server.script = [[], [], [], [], [fakes.say("Not reached")]]
    assert run.main() == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    message = fakes.meta(directory)["finish_summary"]
    if change == "turn_limit":
        assert len(server.requests) == 2 and "firmhand login" in message
    elif change == "blanks":
        assert len(server.requests) == 4 and "3 consecutive responses" in message
    elif change == "repeat":
        assert len(server.requests) == 2 and "firmhand login" in message
    else:
        assert len(server.requests) == 1
        store.access_token.assert_called_once_with()
        if change == "switch":
            assert "login changed" in message


def test_refresh_error_does_not_persist_auth_details(launch, tmp_path, monkeypatch, capsys):
    server, store = launch
    marker = "untrusted refresh error"
    store.access_token.side_effect = [store.access_token.side_effect(), run.auth.AuthError(marker)]
    monkeypatch.setattr(fakes, "send_sse", lambda handler, events: fakes.send_json(handler, 401, {}))
    assert run.main() == 1
    assert len(server.requests) == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert "firmhand login" in fakes.meta(directory)["finish_summary"]
    out, err = capsys.readouterr()
    assert marker not in out + err
    assert all(marker.encode() not in path.read_bytes() for path in directory.rglob("*") if path.is_file())


def test_long_tool_chain_has_no_implicit_request_cap(launch, tmp_path, monkeypatch):
    server, _ = launch
    tool = Mock(return_value="done")
    monkeypatch.setattr(run.Driver, "tool_mlld", tool)
    server.script = [[fakes.call("mlld", i, source="show 1")] for i in range(1, 22)] + [[fakes.say("Finished.")]]
    assert run.main() == 0
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert len(server.requests) == fakes.meta(directory)["model_calls"] == 22
    assert tool.call_count == 21
    assert fakes.meta(directory)["finish_summary"] == "Finished."


def test_refresh_before_request_reaches_expiry_margin(launch):
    server, store = launch
    issue = store.access_token.side_effect

    def expiring(**kwargs):
        value = issue(**kwargs)
        if not kwargs:
            account = store.load.return_value["accounts"]["original"]
            account["expires_at"] = time.time() + run.auth.REFRESH_MARGIN_S - 1
        return value

    store.access_token.side_effect = expiring
    server.script = [[fakes.say("OK")]]
    assert run.main() == 0
    assert len(server.requests) == 1 and store.access_token.call_count == 2
    store.access_token.assert_called_with(force_refresh=True)


def test_one_prompt_renews_the_login_each_time_it_nears_expiry(launch, monkeypatch):
    server, store = launch
    issue = store.access_token.side_effect
    monkeypatch.setattr(run.Driver, "tool_mlld", Mock(return_value="one result"))

    def expiring(**kwargs):
        # Every login issued during this prompt is already inside the margin, as after an hour of work.
        value = issue(**kwargs)
        store.load.return_value["accounts"]["original"]["expires_at"] = time.time() + run.auth.REFRESH_MARGIN_S - 1
        return value

    store.access_token.side_effect = expiring
    server.script = [[fakes.call("mlld", 1, source="show 1")], [fakes.call("mlld", 2, source="show 2")],
                     [fakes.say("OK")]]
    assert run.main() == 0
    # One renewal before each of the three requests; a single renewal left the later requests on a lapsed login.
    assert len(server.requests) == 3 and store.access_token.call_count == 4
    assert len({headers["Authorization"] for headers in server.headers}) == 3


@pytest.mark.parametrize("code, attempts", [("invalid_request_error", 1), ("invalid_token", 2)])
def test_bad_request_refresh_is_specific_and_bounded(launch, monkeypatch, code, attempts):
    server, store = launch

    def reject(handler, events):
        error = {"code": code, "message": "request quoted token_expired"}
        return fakes.send_json(handler, 400, {"error": error})

    monkeypatch.setattr(fakes, "send_sse", reject)
    assert run.main() == 1
    assert len(server.requests) == store.access_token.call_count == attempts


def test_refresh_reuses_concurrent_login_rotation(launch, monkeypatch):
    server, store = launch
    original = fakes.send_sse

    def reject(handler, events):
        if len(server.requests) == 1:
            store.access_token.side_effect()
            return fakes.send_json(handler, 401, {})
        return original(handler, events)

    monkeypatch.setattr(fakes, "send_sse", reject)
    server.script = [[], [fakes.say("OK")]]
    assert run.main() == 0
    assert store.access_token.call_count == 2
    store.access_token.assert_called_with()


@pytest.mark.parametrize("diagnostic,repair", [
    ("Invalid encrypted reasoning signature", True), ("Invalid request signature", False),
    ("Invalid signature in 'thinking' block", True), ("Missing thought_signature in functionCall", False),
    ("The encrypted content could not be verified", True), ("Invalid reasoning budget", False),
    ("reasoning_effort unsupported", False), ("Reasoning summary not supported", False),
])
def test_explicit_reasoning_rejection_only(launch, tmp_path, monkeypatch, diagnostic, repair):
    server, _ = launch
    retry_config(tmp_path, rejection_max_retries=2)
    server.script = [[fakes.say("First answer.")], [], [fakes.say("Recovered.")], [fakes.say("Later.")]]
    original = fakes.send_sse

    def reject(handler, events):
        # Only a repaired request gets through: the plain retries of an uncoded 400 are rejected again.
        if len(server.requests) >= 2 and server.requests[-1] == server.requests[1]:
            return fakes.send_json(handler, 400, {"error": {"message": diagnostic}})
        return original(handler, events)

    monkeypatch.setattr(fakes, "send_sse", reject)
    assert run.main() == 0
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert run.main(["--resume", directory.name, "-p", "Follow up."]) == (0 if repair else 1)
    assert len(server.requests) == (3 if repair else 4)
    assert "enc0" in str(server.requests[1]["input"])
    assert ("enc0" in str(fakes.transcript(directory))) != repair
    if repair:
        assert run.main(["--resume", directory.name, "-p", "Next."]) == 0
        for request in server.requests[2:]:
            history = str(request["input"])
            assert history.count("rejected earlier reasoning items") == 1 and "enc0" not in history
            assert "First answer." in history and history.count("Follow up.") == 1 and diagnostic not in history


def test_reasoning_repair_keeps_required_tool_signatures(provider_call):
    tool = {"type": "function_call", "call_id": "a", "vendor": {"extra_content": {"thought_signature": "keep"}}}
    msg = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "answer"}]}
    rows = [{"type": "reasoning", "encrypted_content": "old"},
            dict(msg, vendor={"anthropic": {"type": "thinking", "signature": "old"}}),
            dict(msg, vendor={"reasoning_content": "old", "reasoning_details": ["old"]}), tool]

    def plan(items):
        return provider_call("repairPlan", module="./session-edits.mld", items=items,
                             rollback=[{"role": "user", "content": "private"}], reason={"http": 400, "reasoning": True})

    fixed = plan(rows)["items"]
    assert fixed[:-1] == [msg, tool] and fixed[-1]["role"] == "developer"
    assert plan(fixed) is None


@pytest.mark.parametrize("message", [
    "messages[10].content: invalid type", "no tool output found for function call",
    "invalid image or invalid reasoning signature", "invalid history", "reasoning_effort: invalid image",
    "number of function response parts is wrong", "the image data could not decode", "invalid input[0].name",
])
def test_private_and_native_diagnostic_matches_agree(provider_call, message):
    from firmhand.host.stream import diagnostic_flags
    from firmhand.runtime.agent import ModelError
    flags = diagnostic_flags(ModelError(400, message))["diagnostics"]
    assert all(type(value) is bool for value in flags.values())
    assert provider_call("diagnostics", module="./retry.mld", message=message) == flags
