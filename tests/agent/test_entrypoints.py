"""The console and module launchers must select the same trusted mlld project."""
import contextlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import fakes
from firmhand.host import AGENT_DIR, driver as run

from .support import application_view


def test_checkout_resources():
    project = Path(__file__).resolve().parents[2] / "agent"
    assert AGENT_DIR == project
    assert (project / "mlld-config.json").is_file()
    assert (project / "agent.mld").is_file()
    assert (project / "providers/openai.mld").is_file()


def test_console_and_module_share_driver(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path))
    commands = [[Path(sys.executable).with_name("firmhand")], [sys.executable, "-I", "-m", "firmhand"]]
    commands.append([sys.executable, "-I", "-m", "firmhand.cli"])
    for command in commands:
        help_text = subprocess.check_output([*command, "--help"], cwd=tmp_path, env=env, text=True)
        assert all(flag in help_text for flag in ("--tui", "--chat", "--history", "--allow-account-change",
                                                 "--print", "--json", "--continue", "--api-base"))


def test_installed_print_reads_stdin_once_and_rejects_empty_tasks(tmp_path, agent_mlld):
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    env = dict(HOME=str(home), PATH=os.environ["PATH"], FIRMHAND_MLLD_BIN=agent_mlld)
    console = Path(sys.executable).with_name("firmhand")

    def invoke(*args, stdin=""):
        return subprocess.run([console, *args], input=stdin, text=True, capture_output=True,
                              cwd=work, env=env, timeout=30)

    with contextlib.closing(fakes.FakeResponses([[fakes.say("First.")], [fakes.say("Second.")]])) as server:
        root = home / ".firmhand"
        root.mkdir()
        cfg = dict(provider="openai-responses", auth="none", api_base=server.url + "/v1", model="local")
        (root / "config.json").write_text(json.dumps(cfg))
        for task in ("", "  ", "-"):
            result = invoke("-p", task, "--json", stdin="  \n")
            assert result.returncode == 2 and "No task" in result.stderr
            assert json.loads(result.stdout)["status"] == "error"
        assert not server.requests and not (root / "sessions").exists()
        task = "explain this diff:\n--- a/file\n+++ b/file"
        result = invoke("--print", "-", "--api-base", cfg["api_base"], "--json", stdin=task + "\n")
        assert result.returncode == 0, result.stderr
        events = [json.loads(line) for line in result.stdout.splitlines()]
        assert events[0]["type"] == "session" and events[0]["schema"] == 1
        assert all("type" in event and "kind" not in event for event in events)
        assert events[-1]["type"] == "result" and events[-1]["status"] == "done" and events[-1]["summary"] == "First."

        result = invoke("-c", "-p", "continue")
        assert result.returncode == 0 and result.stdout == "Second.\n", result.stderr
        first, second = server.requests
        assert first["input"][-1]["content"][0]["text"].endswith(task + "\n")
        assert "First." in json.dumps(second["input"])
        assert second["input"][-1]["content"][0]["text"] == "continue"


def test_resume_from_other_entrypoint(tmp_path, agent_mlld):
    (tmp_path / "agent").mkdir()
    (tmp_path / "agent/agent.mld").write_text('bail "untrusted workspace"')
    home = tmp_path / ".firmhand"
    home.mkdir()
    env = dict(HOME=str(tmp_path), PATH=os.environ["PATH"], FIRMHAND_MLLD_BIN=agent_mlld)
    script = [[fakes.call("mlld", 1, source='show "tool result"')], [fakes.say("Initial.")], [fakes.say("Resumed.")]]
    with contextlib.closing(fakes.FakeResponses(script)) as server:
        cfg = dict(provider="openai-responses", auth="none", api_base=server.url + "/v1", model="local")
        (home / "config.json").write_text(json.dumps(cfg))
        console = Path(sys.executable).with_name("firmhand")
        output = subprocess.check_output([console, "-p", "Start."], cwd=tmp_path, env=env, text=True, timeout=30)
        assert "Initial." in output
        session, = (home / "sessions").iterdir()
        (session / "transcript.json").unlink()
        command = [sys.executable, "-I", "-m", "firmhand.cli", "--resume", session.name, "-p", "Continue."]
        assert "Resumed." in subprocess.check_output(command, cwd=tmp_path, env=env, text=True, timeout=30)
        assert len(server.requests) == 3
        assert "tool result" in json.dumps(server.requests[-1]["input"])


def test_agent_self_edit_waits_for_next_launch(launch, tmp_path, monkeypatch):
    server, _ = launch
    original = fakes.send_sse
    seen = []
    pure = run.History.pure

    def record(self, *args, **kwargs):
        seen.append(run.project())
        return pure(self, *args, **kwargs)

    def edit(self, args, number):
        # The pending tool result must still reach finishTurn(), even after changing its interface.
        (run.AGENT_DIR / "transcript.mld").write_text('bail "new transcript implementation"')
        (run.AGENT_DIR / "agent.mld").write_text('bail "new driver implementation"')
        return "result before refresh"

    def refresh(handler, events):
        if len(server.requests) == 2:
            return fakes.send_json(handler, 401, {})
        original(handler, events)

    monkeypatch.setattr(run.History, "pure", record)
    monkeypatch.setattr(run.Driver, "tool_mlld", edit)
    monkeypatch.setattr(fakes, "send_sse", refresh)
    server.script = [[fakes.call("mlld", 1, source="show 1")], [], [fakes.say("Completed.")]]
    assert run.main() == 0
    assert len(server.requests) == 3 and server.requests[1] == server.requests[2]
    assert "result before refresh" in json.dumps(server.requests[-1]["input"])
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert fakes.meta(directory)["turn"] == 2
    snapshot, = set(seen)
    assert snapshot != run.AGENT_DIR and not snapshot.exists()
    assert run.main() == 1
    assert len(server.requests) == 3


def test_positional_prompt_uses_native_terminal_once(launch, tmp_path, monkeypatch):
    from firmhand.host.terminal import Terminal
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import DummyInput
    from prompt_toolkit.output import DummyOutput

    server, _ = launch
    server.script = [[fakes.say("First answer.")]]
    monkeypatch.setattr(sys, "argv", ["firmhand", "!literal prompt"])
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)

    def close_input(screen):
        screen.messages.put(None)
        screen.ready.set()

    monkeypatch.setattr(Terminal, "_run", close_input)
    with create_app_session(input=DummyInput(), output=DummyOutput()):
        assert run.console() == 0
    request, = server.requests
    assert json.dumps(request["input"]).count("!literal prompt") == 1
    directory, = (tmp_path / ".firmhand" / "sessions").iterdir()
    assert run.has_history(directory)


def test_management_command_keeps_connection_options_on_either_side(monkeypatch, tmp_path):
    from firmhand import cli

    monkeypatch.setenv("HOME", str(tmp_path))
    seen = []
    monkeypatch.setattr(cli, "cmd_check", lambda args: seen.append((args.model, args.effort)) or 0)
    flags = ["--model", "test-model", "--effort=high"]
    assert cli.main([*flags, "check"]) == cli.main(["check", *flags]) == 0
    assert seen == [("test-model", "high")] * 2


def test_in_process_native_mode_after_shared_options(launch, monkeypatch):
    from firmhand import cli

    calls = []
    monkeypatch.setattr(run, "launch", lambda argv, **kw: calls.append((argv, kw)) or 0)
    for argv in (["--model", "some-model", "--chat"], ["--resume", "some-id", "--allow-account-change", "--tui"]):
        assert cli.main(argv) == 0
        assert calls.pop() == (argv, {"default_tui": True})
    assert cli.management_command(["mcp", "add", "helper", "--", "helper", "--chat"], {"mcp"})


def test_in_process_print_and_terminal_fork_share_verified_history(launch, tmp_path, monkeypatch, capsys):
    from firmhand import cli
    from firmhand.host.terminal import Terminal
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    server, _ = launch
    server.script = [[fakes.say("First answer.")], [fakes.say("Branched answer.")]]
    assert cli.main(["-p", "Initial prompt", "--json"]) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [e["type"] for e in events].count("result") == 1
    root = tmp_path / ".firmhand" / "sessions"
    original, = root.iterdir()
    assert run.has_history(original)
    for stream in (sys.stdin, sys.stdout):
        monkeypatch.setattr(stream, "isatty", lambda: True)

    receive = Terminal._receive

    def close_after_prompt(screen):
        if screen.messages.empty():
            screen.messages.put(None)
        return receive(screen)

    monkeypatch.setattr(Terminal, "_receive", close_after_prompt)
    with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
        assert cli.main(["-c", "--fork-session", "Second prompt"]) == 0
    branch, = set(root.iterdir()) - {original}
    assert run.has_history(branch)
    original_final = application_view(original)["snapshot"]["final"]
    branch_final = application_view(branch)["snapshot"]["final"]
    assert original_final["instance"] != branch_final["instance"]
    assert [original_final["turn"], branch_final["turn"]] == [1, 2]

    assert fakes.meta(original)["turn"] == 1 and fakes.meta(branch)["turn"] == 2
    _, followup = server.requests
    items = json.dumps(followup["input"])
    assert "First answer." in items and items.count("Second prompt") == 1


def test_live_check_exercises_real_native_loop_in_temporary_workspace(launch, tmp_path, monkeypatch, capsys):
    from firmhand import cli

    # macOS commonly supplies /var while the session owner sees /private/var.
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.setattr(tempfile, "tempdir", str(alias))
    server, store = launch
    store.active.return_value = {"subject": "test", "refresh_token": True}
    monkeypatch.setattr(cli.auth, "list_models", lambda *_: [{"slug": "gpt-5"}])
    monkeypatch.setattr(cli, "plan_line", lambda: "test")
    monkeypatch.setattr(cli, "reasoning_round_trip", lambda *_: (True, "OK"))
    assert not hasattr(run.agent, "Agent")
    server.script = [[fakes.call("mlld", 1, source='show "firmhand-check"\nshow <check_token.txt>')],
                     [fakes.say("Done.")]]
    assert cli.main(["check"]) == 0
    assert "streaming: 2 completed responses" in capsys.readouterr().out
    assert "firmhand-check" in json.dumps(server.requests[-1]["input"])
    assert not (tmp_path / ".firmhand" / "sessions").exists()
