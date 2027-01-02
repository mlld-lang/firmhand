"""A workspace policy session shared between host checks and model-authored scripts."""
import contextlib
import json
import os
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

    @classmethod
    def for_tool(cls, worker, live):
        current = worker.meta.get("mlld_session")
        if not current:
            if policy_root(Path(live.cwd).resolve()) or worker.meta.get("mlld_parent_session"):
                raise RuntimeError("Missing verified project ownership")
            return None
        project = cls(live, current)
        project.verify(current)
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


class ChildProgress:
    """One request, one foreground invocation. The final reply remains authoritative."""

    def __init__(self, display):
        self.display = display
        self.invocation = None
        self.ordinal = 0

    def __call__(self, frame):
        kind, invocation = frame.get("type"), frame.get("invocation")
        if not self.display or not isinstance(invocation, str) or not invocation:
            return
        if kind == "ready" and self.invocation is None and frame.get("version") == 1:
            self.invocation = invocation
            return
        if invocation != self.invocation:
            return
        if kind == "entry":
            self.entry(frame.get("entry"))
        elif kind == "closing":
            entries = frame.get("entries")
            if frame.get("withheld") is False and isinstance(entries, list):
                for entry in entries:
                    self.entry(entry)
            self.display = None

    def entry(self, entry):
        if not self.display or not isinstance(entry, dict) or entry.get("ordinal") != self.ordinal:
            return
        self.ordinal += 1
        if entry.get("redacted") is False and isinstance(entry.get("content"), str):
            try:
                self.display(entry["content"])
            except Exception:  # Losing a viewer must not interrupt the owner or its receipt.
                self.display = None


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
            display = getattr(host, "workspace_progress", None)
            observer = None
            if display and not hidden:
                options["workspaceRun"]["observer"] = {"version": 1}
                observer = ChildProgress(display)
            frame = rpc.execute(payload, workspace=options, timeout=timeout + 60, observer=observer)
        result = json.loads(frame["result"]["output"])
        if project and (not status or result["status"] != status):
            raise ValueError("Missing verified project outcome")
        write(result.pop("text", ""))
        return result


def bind_session(history, cwd, info, meta, *, restored=None):
    """Check owner-supplied paths against verified history before policy I/O or conversation append."""
    invocation = Path(cwd).resolve(strict=True)
    root = policy_root(invocation)
    if restored is None and root:
        meta.update(mlld_session=uuid.uuid4().hex, mlld_store=False)
    prior = None if restored is None else {k: restored.get(k) for k in ("project", "owner")}
    binding = history.pure("project-session.mld", "sessionBinding", id=history.directory.name, history=history.session,
                           workspace=str(root) if root else None, invocation=str(invocation), info=info, meta=meta,
                           resume=prior)
    if restored is not None:
        if root:
            return project_checkpoint(history, restored["project"])["data"]
        return None

    opened = None
    if root:
        key = dict(name="firmhand", host="firmhand", session=binding["session"], basePath=str(root))
        opened = history.request("tape:open", **key, forkedFrom=binding["parent"], lockWaitMs=0)
        history.request("tape:close", tape=opened["tape"])
    record = history.pure("project-session.mld", "projectRecord", binding=binding, opened=opened)
    if not history.tape:
        history.open()
    history.record([record])
    meta["native_owner"] = True
    return record["data"] if root else None


def project_checkpoint(history, recorded):
    binding = recorded["binding"]
    checked = history.request("tape:verify", name="firmhand", host="firmhand", session=binding["session"],
                              basePath=binding["workspace"])
    return history.pure("project-session.mld", "verifyProject", recorded=recorded, checked=checked)


def witness_checkpoint(history, recorded, records):
    record = project_checkpoint(history, recorded)
    records[:] = history.pure("project-session.mld", "witnessed", records=records, evidence=record)
    return record["data"]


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
