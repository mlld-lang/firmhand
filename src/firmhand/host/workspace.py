"""A workspace policy session shared between host checks and model-authored scripts."""
import base64
import contextlib
import json
import os
import re
import uuid
from functools import partial
from pathlib import Path

from firmhand.runtime import mlldlive

from . import project as agent_project
from .connection import Stop
from .exchange import Exchange, Interface
from .history import History


WORKSPACE = Interface("hosted-workspace.mld", "@firmhand/project", {"check": ["packet"], "record": ["packet"]})


def policy_root(invocation):
    return next((p for p in (invocation, *invocation.parents) if (p / "mlld-config.json").is_file()), None)


def child_options(planner, cwd, *, storage=None):
    """Bind a private child request from owner paths, never tool arguments or a restored session."""
    invocation = Path(cwd).resolve(strict=True)
    root = policy_root(invocation) or invocation
    paths = dict(workspace=str(root), invocation=str(invocation))
    if storage is not None:
        private = Path(storage).resolve(strict=True)
        if not private.is_dir() or private.is_relative_to(root) or root.is_relative_to(private):
            raise ValueError("Private storage must be separate from the workspace")
        paths["storage"] = str(private)
    return planner.pure("workspace-run.mld", "workspaceOptions", **paths)


class Project(mlldlive.HostSession):
    # Reuse the runtime's conservative write check and classification-only result records.
    # A script needs exclusive ownership of the file-backed session between these two operations.
    def __init__(self, live, session):
        self.live = live
        self.key = dict(name="firmhand", host="firmhand", session=session)

    def _persist(self, req):
        return self._result(req)

    @contextlib.contextmanager
    def opened(self, parent=None):
        req = self.live.request("tape:open", **self.key, basePath=self.live.cwd, forkedFrom=parent, lockWaitMs=0)
        try:
            self.tape = self._result(req)["tape"]
            try:
                yield
            finally:
                self.close()
        except BaseException:
            self.live.kill(req.proc)
            raise

    def verify(self, session, **options):
        params = {**self.key, "session": session, "basePath": self.live.cwd}
        result = self._result(self.live.request("tape:verify", **params, **options))
        if not result.get("verified") or not result.get("files"):
            raise RuntimeError("Missing or invalid project policy tape")
        return result["files"]

    def migrate(self, path, session):
        # Earlier versions kept classification-only host records as deltas under the session lock.
        # Never copy a private conversation tape, payloads or unverifiable bytes into a checkout.
        store = mlldlive.TapeStore(path, True).load()
        if store["payloads"]:
            raise RuntimeError("Unexpected policy payloads")
        for row in self.verify(session, store=store):
            run = row["runId"]
            target = Path(row["path"])
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", run) or target.name != run + ".tape.jsonl":
                raise RuntimeError("Invalid policy run")
            if any(folder.is_symlink() for folder in list(target.parents)[:3]):
                raise RuntimeError("Symlinked policy tape directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode(store["files"][run], validate=True)
            try:
                with target.open("xb") as f:
                    f.write(data)
            except FileExistsError:
                if target.is_symlink() or target.read_bytes() != data:
                    raise RuntimeError("Conflicting policy run") from None

    @classmethod
    def for_tool(cls, worker, live):
        meta = worker.meta
        current, parent = meta.get("mlld_session"), meta.get("mlld_parent_session")
        enabled = worker.cfg.get("mlld_host_session")
        if enabled is None:
            cwd = Path(live.cwd).resolve()
            enabled = bool(current or parent or any((p / "mlld-config.json").is_file() for p in (cwd, *cwd.parents)))
        if not isinstance(enabled, bool):
            raise ValueError("Invalid project policy setting")
        if not enabled:
            return None
        project = cls(live, current or uuid.uuid4().hex)
        if meta.get("mlld_store"):
            project.migrate(worker.state_dir / "mlld.jsonl", current or parent)
        if current or parent:
            project.verify(current or parent)
        return project

    @classmethod
    def execute(cls, host, live, args, cmd, timeout, write):
        project = cls.for_tool(host, live)
        if not project:
            return host.process_script(live, cmd, timeout, write)
        with project.opened(host.meta.get("mlld_parent_session")):
            host.meta.update(mlld_session=project.key["session"], mlld_store=False)
            host.save_meta()
            key, check = project.check(args)
            verdict = check.get("verdict")
            if verdict != "allow":
                reason = "requires approval" if verdict == "ask" else "denied"
                write(f"mlld: project policy {reason}; the script was not run\n")
                return {"status": "denied", "denials": [{"verdict": verdict, "check": check.get("check")}]}
        result = host.process_script(live, cmd, timeout, write, host_session={**project.key, "author": "model"})
        if (result.get("error") or {}).get("code") != "INVALID_REQUEST":
            with project.opened():
                project.record(key, result)
        return result


class GovernedProject(Project):
    """Private binding for the two-host gate. Do not replace the production runner before parity."""

    view = "redacted"

    def check(self, host, key, args):
        with self.opened(host.meta.get("mlld_parent_session")):
            host.meta.update(mlld_session=self.key["session"], mlld_store=False)
            host.save_meta()
            result = self._result(self.live.request("check", tape=self.tape, tool=self.TOOL, toolUseId=key,
                                                    args=args, labels=[".op:tool:w"]))
            if result.get("toolUseId") != key or result.get("verdict") not in ("allow", "deny", "ask"):
                raise ValueError("Invalid project check")
        self.checked = {row["runId"]: row["events"] for row in self.verify(self.key["session"])}
        return dict(id=key, verdict=result["verdict"], check=result.get("check"))

    def record(self, key, status):
        files = self.verify(self.key["session"])
        if not self.checked.items() <= {row["runId"]: row["events"] for row in files}.items():
            raise ValueError("Project history changed during execution")
        with self.opened():
            fields = {"outcome": "failed", "error": status}
            if status in ("ok", "withheld"):
                fields = {"value": {"outcome": "recorded" if status == "ok" else "withheld"}}
            saved = self._result(self.live.request("tape:record", tape=self.tape, kind="tool_result", tool=self.TOOL,
                                                   toolUseId=key, labels=[], **fields))
            if not saved.get("event"):
                raise ValueError("Missing project record")

    @classmethod
    def execute(cls, host, live, args, cmd, timeout, write, *, binding, hidden):
        # Only an owner binding enables policy callbacks. Never silently downgrade a changed workspace.
        invocation = Path(live.cwd).resolve(strict=True)
        root = policy_root(invocation)
        project = None
        if binding:
            if (not root or str(root) != binding["workspace"] or str(invocation) != binding["invocation"]
                    or binding["session"] != host.meta.get("mlld_session") or binding["id"] != host.h.name):
                raise ValueError("Workspace binding changed")
            project = cls(live, binding["session"])
            project.verify(binding["session"])
        elif root or host.meta.get("mlld_session") or host.meta.get("mlld_parent_session"):
            raise ValueError("Missing workspace binding")
        with contextlib.closing(History(live.argv[0], host.h)) as planner:
            options = child_options(planner, invocation)
        if project:
            options["workspaceRun"]["host_session"] = project.key
        current = None
        status = None

        def service(name, packet):
            nonlocal current, status
            host._check_cancel()
            if not project or not isinstance(packet, dict):
                raise ValueError("Unexpected project callback")
            key = packet["id"]
            if name == "check" and current is None and isinstance(key, str) and key and packet["args"] == args:
                current = key
                check = project.check(host, key, args)
                if check["verdict"] != "allow":
                    status = "denied"
                return check
            if name == "record" and current and key == current and status is None:
                status = packet["status"]
                if status not in ("ok", "timeout", "error", "withheld"):
                    raise ValueError("Invalid workspace status")
                project.record(key, status)
                return dict(id=key, saved=True)
            raise ValueError("Unexpected project callback")

        tick = host._cache_keepalive()

        def poll(done, deadline):
            host._check_cancel()
            if tick and done is not None:
                tick(done, deadline)

        # Preserve this host's box and filtered shell, never the provider interpreter or its credentials.
        reserved = {"FIRMHAND_NEXT_ACCESS", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", host.cfg.get("api_key_env")}
        env = {k: v for k, v in live.env.items() if k not in reserved}
        with contextlib.closing(mlldlive.LiveMlld(live.argv, str(agent_project()), env, os.devnull)) as owner:
            rpc = Exchange(owner, WORKSPACE, service, poll, RuntimeError)
            payload = dict(args=args, timeout=timeout, view=cls.view, project=bool(project), hidden=hidden)
            frame = rpc.execute(payload, workspace=options, timeout=timeout + 60)
        result = json.loads(frame["result"]["output"])
        if project and (not status or result["status"] != status):
            raise ValueError("Missing verified project outcome")
        write(result.pop("text", ""))
        return result


def bind_project(history, cwd, info, meta, *, restored=None):
    """Only the private governed runner can open this kind of conversation. Called under the writer lock."""
    if Project is not GovernedProject:
        if restored and restored.get("project"):
            raise Stop("This session requires a governed project owner.")
        return
    invocation = Path(cwd).resolve(strict=True)
    root = policy_root(invocation)
    if not root:
        if (restored and restored.get("project")) or meta.get("mlld_session") or meta.get("mlld_parent_session"):
            raise Stop("Missing authorized project root.")
        return
    if restored is None:
        meta.update(mlld_session=uuid.uuid4().hex, mlld_store=False)
    binding = history.pure("project-session.mld", "projectBinding", id=history.directory.name, history=history.session,
                           workspace=str(root), invocation=str(invocation), info=info, meta=meta,
                           resume=restored.get("project", {"missing": True}) if restored is not None else None)

    if restored is not None:
        return project_checkpoint(history, restored["project"])["data"]

    key = dict(name="firmhand", host="firmhand", session=binding["session"], basePath=str(root))
    opened = history.request("tape:open", **key, forkedFrom=binding["parent"], lockWaitMs=0)
    history.request("tape:close", tape=opened["tape"])
    record = history.pure("project-session.mld", "projectRecord", binding=binding, opened=opened)
    history.record([record])
    return record["data"]


def project_checkpoint(history, recorded):
    binding = recorded["binding"]
    checked = history.request("tape:verify", name="firmhand", host="firmhand", session=binding["session"],
                              basePath=binding["workspace"])
    return history.pure("project-session.mld", "verifyProject", recorded=recorded, checked=checked)


class WorkspaceTools:
    """Shared execution boundary for console and streaming turns."""

    def run_script(self, history, call_id, args, number, seconds):
        self.tool_hidden = call_id in history.withheld
        return self.host.execute_script(args, number, self.dispatch, partial(history.tool_output, call_id),
                                        seconds=seconds, blocked=self.blocked)

    def blocked(self, reason):
        self.tool_status = "blocked"
        return reason

    def dispatch(self, live, args, cmd, timeout, write):
        self.host._check_cancel()
        try:
            options = {}
            if Project is GovernedProject:
                evidence = getattr(self, "project_evidence", None)
                options = dict(binding=evidence and evidence["binding"], hidden=self.tool_hidden)
            result = Project.execute(self.host, live, args, cmd, timeout, write, **options)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            self.host._check_cancel()
            raise Stop("Cannot verify or update workspace policy history; check mlld and the project tape.") from exc
        if (result.get("error") or {}).get("code") == "INVALID_REQUEST":
            raise Stop("Model-authored workspace sessions require mlld with host_session.author support.")
        self.tool_security = dict(result.get("security") or {}, command_failures=result.get("command_failures"),
                                  denials=result.get("denials"))
        self.tool_status = result["status"]
        return result
