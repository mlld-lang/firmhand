"""Slash commands that are messages: the person's own, the project's (when trusted), skills, /init and /review."""
from __future__ import annotations

from contextlib import closing

from fakes import FakeResponses, say
from firmhand import cli, hooks, session, usercommands
from firmhand.runtime import auth


def test_commands_come_from_files_skills_and_firmhand_and_expand_with_their_arguments(tmp_path, isolated_home):
    mine = auth.home() / "commands"
    mine.mkdir(parents=True)
    (mine / "fix-issue.md").write_text("---\ndescription: fix a GitHub issue\n---\nFix issue $ARGUMENTS, with a test.")
    (mine / "Bad Name.md").write_text("ignored")
    project = tmp_path / "proj"
    (project / ".firmhand" / "commands").mkdir(parents=True)
    (project / ".firmhand" / "commands" / "fix-issue.md").write_text("# The project's own\nFix it the project's way.")
    (project / ".agents" / "skills" / "deploy").mkdir(parents=True)
    (project / ".agents" / "skills" / "deploy" / "SKILL.md").write_text(
        "---\nname: deploy\ndescription: ship it\n---\nsteps")

    names = {c["name"]: c for c in usercommands.available(project, project=True, taken=["/review"])}
    assert set(names) == {"init", "fix-issue", "deploy"}                     # /review is taken; a bad name is not
    assert names["fix-issue"]["description"] == "The project's own"          # the project's replaces the person's
    expected = "# The project's own\nFix it the project's way.\n\n42"
    assert usercommands.expand(project, "/fix-issue 42", project=True) == expected
    assert usercommands.expand(project, "/fix-issue 42", project=False) == "Fix issue 42, with a test."
    assert "deploy/SKILL.md first" in usercommands.expand(project, "/deploy staging", project=True)
    assert usercommands.expand(project, "/deploy", project=False) is None   # an untrusted folder's skills stay out
    assert usercommands.expand(project, "/init", project=False).startswith("Look through this repository")
    assert "Do not change any file." in usercommands.expand(project, "/review", project=False)
    assert usercommands.expand(project, "/nothing here", project=False) is None


def test_print_resume_uses_verified_session_workdir_for_hooks_and_commands(tmp_path, isolated_home, monkeypatch):
    project = tmp_path / "proj"
    (project / ".firmhand" / "commands").mkdir(parents=True)
    (project / ".firmhand" / "commands" / "greet.md").write_text("Say hello to $ARGUMENTS", encoding="utf-8")
    session.set_trust(project, True)
    seen = []
    monkeypatch.setattr(hooks, "attach", lambda ag, sdir, wd: seen.append(wd))
    with closing(FakeResponses([[say("first")], [say("ok")]])) as server:
        session.save_setting("api_base", server.url)
        monkeypatch.chdir(project)
        assert cli.main(["-p", "begin"]) == 0
        directory, = session.sessions_dir().iterdir()
        monkeypatch.chdir(tmp_path)
        assert cli.main(["--resume", directory.name, "-p", "/greet world"]) != 0
        assert len(server.requests) == 1
        monkeypatch.chdir(project)
        assert cli.main(["--resume", directory.name, "-p", "/greet world"]) == 0
    assert seen == [project, project]
    users = [item for item in server.requests[1]["input"] if item.get("role") == "user"]
    assert users[-1]["content"][0]["text"] == "Say hello to world"
