"""Synthetic sessions only. No workspace, provider, callback or history replay."""
import contextlib
import json
import os
import subprocess

import pytest

from firmhand.host import driver

from .support import read_history, read_view


@pytest.fixture
def session(agent_mlld, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("FIRMHAND_HOME", str(tmp_path / "private home"))
    monkeypatch.setenv("FIRMHAND_MLLD_BIN", agent_mlld)
    directory = tmp_path / "private home/sessions/20260101-120000-abc123"
    (directory / ".state").mkdir(parents=True)
    (directory / "session.json").write_text(json.dumps(dict(id=directory.name, title="private-title")))
    (directory / ".state/meta.json").write_text(json.dumps(dict(session_id="a" * 32)))
    (directory / "mlld-config.json").write_text("{}")
    return directory


def record(directory, turns):
    with contextlib.closing(driver.History(os.environ["FIRMHAND_MLLD_BIN"], directory)) as writer:
        opened = writer.request("tape:open", name="history", host="firmhand", session=directory.name,
                                basePath=str(directory))
        writer.tape = opened["tape"]
        writer.record([dict(kind="user", text="private-prompt", conversation="main")])
        for index, (source, outcome, tokens) in enumerate(turns, 1):
            args = dict(source=source)
            tool = dict(tool=driver.mlldlive.HostSession.TOOL, toolUseId=f"private-id-{index}")
            call = dict(type="function_call", name="mlld", call_id=tool["toolUseId"], arguments=json.dumps(args))
            reply = dict(kind="assistant", conversation="main", message=json.dumps([call]), model="private-model",
                         toolUseIds=[call["call_id"]])
            mark = dict(turn=index, usage=dict(tokens=tokens), attempts=True, ids=reply["toolUseIds"], output_count=1)
            key = dict(id=f"private-attempt-{index}", call_id=call["call_id"], session="a" * 32, turn=index, number=1)
            writer.record([reply, dict(kind="event", type="firmhand.batch", data=mark)])
            writer.record([dict(kind="tool_call", args=args, **tool),
                           dict(kind="event", type="firmhand.attempt", data=key)])
            if outcome is not None:
                writer.record([dict(kind="tool_result", **outcome, **tool),
                               dict(kind="event", type="firmhand.receipt", data=key)])


def evaluate(directory, **grant):
    return read_view(directory, "evaluate", "@input.sdk.session", None, source="evaluator.mld", **grant)


def invoke(directory, *options, success=True):
    command = ["sh", str(driver.AGENT_DIR / "evaluate.sh"), directory.name, *options]
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    assert "private-" not in result.stdout + result.stderr
    if not success:
        assert result.returncode and not result.stdout and result.stderr == "Session unavailable\n"
    else:
        assert result.returncode == 0 and not result.stderr, result.stderr
    return result.stdout


def snapshot(directory):
    return {p.relative_to(directory): p.read_bytes() for p in directory.rglob("*") if p.is_file()}


def test_report(session, tmp_path):
    marker = tmp_path / "private-replayed"
    commands = f"run cmd {{ touch '{marker}' }}\nrun cmd {{ python3 -c 'print(1)' }}"
    mixed = 'run cmd { sed -i s/a/b/ x }\nshow <src/api.py { foo }>\nshow <readme.md # A>'
    native = '''// run cmd { false }
show "run cmd { ignored }"
const @example = <<'M'
run cmd { private-example }
M
show <src/api.py { fn?? }>

show <src/api.py { "print($A)" }>
show <file.txt>
patch <src/api.py { foo }> with "private-body"'''
    failure = dict(outcome="failed", error="private-parse error\n[exit 1, 0.5s]")
    record(session, [
        (commands, dict(value="private-output\n[exit 0, 1.5s, labels private-label]",
                        hostFields=dict(command_failures=[1, 1, 2])), dict(input_tokens=12, output_tokens=5)),
        (mixed, failure, dict(input_tokens=7, cached_tokens=0)),
        (mixed, failure, None),
        (native, dict(value="private-output"), None),
        ('run py { print(1) }', dict(outcome="failed", error="[killed after 120s timeout]"), None),
    ])
    before = snapshot(session)
    report = evaluate(session)
    assert report["status"] == "ok", report
    assert json.loads(invoke(session, "--json")) == report
    text = invoke(session)
    assert snapshot(session) == before and not marker.exists()
    assert report["outcomes"] == dict(visible_calls=5, completed=2, failed=3, unknown=0, withheld=0, not_started=0)
    assert report["inferred_source"] == dict(classified=5, command_only=1, native=1, mixed=3, command_blocks=4,
                                            embedded_blocks=1, indirect_interpreters=1, shell_edits=2, native_patches=1,
                                            definition_reads=2, whole_reads=1, section_reads=2, symbol_lists=1,
                                            structural_searches=1)
    assert report["command_diagnostics"] == dict(completed_with_exits=1, reported_exits=3, repeated_exit_codes=1,
                                                 command_attempts=None)
    assert report["inferred_duration"] == dict(measured_scripts=3, seconds=2.5)
    errors = report["inferred_errors"]
    assert errors["syntax"] == 2 and errors["timeout"] == errors["repeated_source"] == 1
    usage = report["usage"]
    assert usage["measured_turns"] == 2 and usage["turns"] == 5
    assert usage["tokens"] == dict(input_tokens=19, output_tokens=5, cached_tokens=0, cache_write_tokens=None,
                                   reasoning_tokens=None)
    assert usage["turns_per_field"]["output_tokens"] == 1
    assert "completed with exits 1" in " ".join(text.split()) and "2/5 turns measured" in text
    assert "command attempts unknown" in " ".join(text.split())


def test_limited_and_incomplete(session):
    record(session, [("run cmd { private-command }", dict(labels=[".secret"]), dict(output_tokens=42)),
                     ("show 1", dict(value="private-value"), None), ("show 2", None, None)])
    allowed = dict(role="progress", attempts=["private-attempt-1", "private-attempt-2"])
    assert read_history(session, dict(op="exchanges"), **allowed) == {"status": "denied"}
    assert evaluate(session, role=None) == {"status": "denied"}
    limited = evaluate(session, **allowed)
    assert limited["outcomes"]["visible_calls"] == limited["outcomes"]["completed"] == 1
    assert limited["usage"] is limited["inferred_source"] is limited["inferred_duration"] is None
    assert limited["outcomes"]["withheld"] is limited["outcomes"]["not_started"] is None
    assert "private-" not in json.dumps(limited)
    report = json.loads(invoke(session, "--json"))
    assert report["outcomes"]["withheld"] == report["outcomes"]["unknown"] == 1
    assert report["inferred_source"]["classified"] == 2 and report["inferred_source"]["command_blocks"] == 0
    assert report["inferred_duration"]["seconds"] is report["command_diagnostics"]["reported_exits"] is None
    assert "reported exits unknown" in " ".join(invoke(session).split())


def test_invalid_owner(session):
    record(session, [("show 1", dict(value="private-value"), None)])
    meta = session / ".state/meta.json"
    meta.write_text(json.dumps(dict(session_id="b" * 32)))
    invoke(session, "--json", success=False)
    meta.rename(session / "private-meta")
    meta.symlink_to(session / "private-meta")
    invoke(session, success=False)


def test_no_accessible_bodies(session):
    record(session, [("run cmd { private-command }", dict(labels=[".secret"]), None)])
    report = json.loads(invoke(session, "--json"))
    assert report["inferred_source"]["classified"] == 0
    assert report["inferred_source"]["command_only"] is report["usage"]["tokens"]["input_tokens"] is None
    assert report["usage"]["measured_turns"] == 0
    text = " ".join(invoke(session).split())
    assert "command only unknown" in text and "input tokens unknown" in text


def test_bad_session_binding(session):
    (session / "session.json").write_text(json.dumps(dict(id="private-wrong-session")))
    invoke(session, success=False)
    other = session.with_name("20260101-120000-abc124")
    other.symlink_to(session, target_is_directory=True)
    invoke(other, "--json", success=False)
