"""Local browser viewer for workspace-scoped tapl state."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import socket
import sqlite3
from contextlib import closing
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any, Callable, Iterable
from urllib.parse import quote, unquote, urlencode, urlsplit

from . import auto_reindex, config, db, embeddings, recall, sessions, settings, validation


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
MAX_REQUEST_BYTES = 64 * 1024
ASSET_ROOT = Path(__file__).with_name("_viewer")
INDEX_PATH = Path("src/webview/index.html")
SETTINGS_ACTIONS = {"getSettings": "get", "saveSettings": "save", "resetSettings": "reset"}
WORKSPACE_VIEWER_READS = frozenset({
    "ready", "revision", "refresh", "selectWorkspace", "selectRun", "openRun", "records", "debug",
    "openArchive", "archiveEvents", "search", "openSearchResult", "memories", "openMemory",
    "openMemorySource", "getSettings",
})
WORKSPACE_VIEWER_WRITES = frozenset({"discardRun", "saveSettings", "resetSettings"})
DEFAULT_STATUS: dict[str, Any] = {
    "active_run": None,
    "task_counts": {},
    "incomplete_tasks": 0,
    "plans": [],
    "tasks": [],
    "findings": [],
    "active_batches": [],
    "active_executions": [],
    "recent_events": [],
    "schema": {},
}


def workspace_run_url(workspace: Path, run_id: str, source_db: str, *, port: int = DEFAULT_PORT) -> str:
    """Create a loopback link whose initial HTTP request omits local paths."""
    target = urlencode({"workspace": str(workspace), "run": run_id, "source_db": source_db}, quote_via=quote)
    return f"http://{DEFAULT_HOST}:{port}/#{target}"


class ViewerError(RuntimeError):
    """Raised when the local viewer cannot be started or queried."""


class WorkspaceRequired(ViewerError):
    """Raised when a browser request has no usable tapl workspace."""


def installed_viewer_asset_root() -> Path:
    """Locate and validate both fixed entry points in this taplctl installation."""
    root = Path(__file__).resolve().with_name("_viewer")
    entry = Path(".")
    try:
        if root.resolve(strict=True) != root or not root.is_dir():
            raise ValueError("Invalid Viewer directory.")
        for entry in (Path("assets/index.js"), Path("assets/index.css")):
            asset = (root / entry).resolve(strict=True)
            if not asset.is_relative_to(root) or not asset.is_file():
                raise ValueError("Invalid Viewer asset.")
    except (OSError, RuntimeError, ValueError) as exc:
        raise ViewerError(
            f"Installed TAPL Viewer assets are missing or invalid at {root / entry}. "
            "Reinstall or update taplctl, then reload the Viewer."
        ) from exc
    return root


JsonRunner = Callable[[Path, list[str]], dict[str, Any]]


def database_revision(db_path: Path) -> str:
    """Return an opaque revision for the SQLite database and its WAL sidecars.

    The viewer only needs to know whether the on-disk state changed, so hash
    deterministic file metadata rather than exposing paths or timestamps to
    the browser.  SQLite may create or remove WAL sidecars between requests;
    that race is represented as a normal missing file.
    """

    files: list[dict[str, object]] = []
    paths = (
        db_path,
        db_path.with_name(f"{db_path.name}-wal"),
        db_path.with_name(f"{db_path.name}-shm"),
    )
    for path in paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            files.append(
                {"name": path.name, "exists": False, "mtime_ns": None, "size": None}
            )
        except OSError as exc:
            raise ViewerError(f"Could not read TAPL database revision: {exc}") from exc
        else:
            files.append(
                {
                    "name": path.name,
                    "exists": True,
                    "mtime_ns": stat.st_mtime_ns,
                    "size": stat.st_size,
                }
            )
    serialized = json.dumps(files, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def parse_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise ValueError("port must be an integer between 1 and 65535") from exc
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    return port


def parse_allowed_origin(value: str) -> str:
    return config.http_origin(value)


def existing_workspace(start: Path | None = None) -> Path | None:
    """Return the selected folder if initialized, without searching parents."""

    return db.find_workspace_root(start)


def workspace_database(workspace: str | Path) -> tuple[Path, Path]:
    path = Path(workspace)
    # Browser links and native hosts carry exact absolute paths, which may end
    # in whitespace. Relative paths entered in the browser may be padded.
    if isinstance(workspace, str) and not path.is_absolute():
        path = Path(workspace.strip())
    root = path.expanduser().resolve()
    if not root.is_dir():
        raise WorkspaceRequired(f"Workspace directory does not exist: {root}")
    paths = db.discover_db_paths(root)
    local = db.local_db_path(root, create_identity=False)
    db_path = local if local in paths else (paths[0] if paths else root / db.DEFAULT_DB_RELATIVE)
    if not paths:
        raise WorkspaceRequired(
            f"No tapl database found at {db_path}. Run `taplctl init --workspace-root {root}` first."
        )
    return root, db_path


def discard_viewer_run(workspace: Path, *, source_db: str, run_id: str, target_session_id: str,
                       confirmed: bool, confirmation_run_id: str) -> dict[str, Any]:
    db.validate_discard_confirmation(run_id=run_id, confirmed=confirmed, confirmation_run_id=confirmation_run_id)
    if not isinstance(target_session_id, str):
        raise ViewerError("Missing target session ID.")
    owner = sessions.normalize_session_id(target_session_id)
    local = db.local_db_path(workspace, create_identity=False)
    if local is None or source_db != local.name or not local.is_file():
        raise ViewerError("Only the local installation database can discard a RUN.")
    with closing(db.connect(local, session_id=owner, existing_only=True)) as conn:
        result = db.discard_run(conn, run_id=run_id, confirmed=confirmed, confirmation_run_id=confirmation_run_id)
    return {**result, "session_id": owner, "source_db": local.name}


class NativeJsonRunner:
    """Run the viewer's small, read-only protocol directly against a database.

    ``ViewerApplication`` retains the command-shaped ``JsonRunner`` seam so its
    browser protocol remains straightforward to test.  This implementation maps
    those commands to the application/database read APIs rather than starting a
    second ``taplctl`` process for every browser request.
    """

    def __call__(self, db_path: Path, args: list[str]) -> dict[str, Any]:
        try:
            return self._run(db_path, args)
        except ViewerError:
            raise
        except (OSError, sqlite3.Error, ValueError) as exc:
            message = f"Could not read TAPL state: {exc}"
            code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
            if code in {sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_READONLY}:
                message += (
                    ". Check database and directory read permissions. WAL databases require "
                    "readable -wal and -shm sidecars, or directory write access to create them."
                )
            raise ViewerError(message) from exc

    def _run(self, db_path: Path, args: list[str]) -> dict[str, Any]:
        if not args:
            raise ViewerError("Missing viewer data request.")

        command = args[0]
        if command == "status":
            return self._status(
                db_path,
                full="--full" in args,
                include_events="--include-events" in args,
                run_id=self._option(args, "--run-id"),
                events_limit=int(self._option(args, "--events-limit") or 12),
            )
        if args[:2] == ["run", "show"]:
            from .history import annotate_records
            conn = self._connection(db_path)
            try:
                snapshot = db.run_snapshot(conn, self._option(args, "--id") or "")
                if snapshot is None:
                    raise ViewerError("RUN not found.")
                snapshot["run"].update(source_db=db_path.name, writable=False)
                for key in ("plans", "tasks", "findings", "active_batches", "active_executions", "active_runs"):
                    snapshot[key] = annotate_records(snapshot[key], db_path.name)
                for run in snapshot["active_runs"]:
                    run["writable"] = False
                return {**snapshot, "readonly": True}
            finally:
                conn.close()
        if args[:2] == ["records", "list"]:
            conn = self._connection(db_path)
            try:
                options = self._record_options(args)
                query, scope = options.get("--query", ""), options.get("--scope", "all")
                run_id = options.get("--run-id") if scope == "run" else None
                offset, limit = int(options.get("--offset", "0")), int(options.get("--limit", "50"))
                if run_id and conn.execute("SELECT 1 FROM workflow_runs WHERE id=?", (run_id,)).fetchone() is None:
                    raise ViewerError("RUN not found.")
                result = db.record_library(conn, query=query, run_id=run_id, limit=limit, offset=offset, viewer_groups=True)
                result["records"] = [{**record, "source_db": db_path.name} for record in result["records"]]
                result["runs"] = [{**run, "source_db": db_path.name, "writable": False} for run in result["runs"]]
                return {**result, "query": query, "scope": scope, "offset": offset, "limit": limit,
                        **({"run_id": run_id, "source_db": db_path.name} if run_id else {})}
            finally:
                conn.close()
        if args[:2] == ["archive", "list"]:
            return self._archive_list(db_path, args)
        if args[:2] == ["archive", "show"]:
            archive_id = self._option(args, "--id")
            if not archive_id:
                raise ViewerError("Missing archive id.")
            return self._archive_show(db_path, archive_id)
        if args[:2] == ["item", "show"]:
            raw_item_id = self._option(args, "--id")
            try:
                item_id = int(raw_item_id) if raw_item_id is not None else None
            except ValueError as exc:
                raise ViewerError("Invalid item id.") from exc
            if item_id is None:
                raise ViewerError("Missing item id.")
            return self._item_show(db_path, item_id)
        if command == "search" and len(args) >= 2:
            return self._search(db_path, args[1])
        if args[:2] == ["memory", "list"]:
            return self._memories(db_path, args)
        if args[:2] == ["memory", "show"]:
            memory_id = self._option(args, "--id")
            if not memory_id:
                raise ViewerError("Missing memory id.")
            return self._memory(db_path, memory_id)
        raise ViewerError(f"Unsupported viewer data request: {' '.join(args)}")

    @staticmethod
    def _record_options(args: list[str]) -> dict[str, str]:
        """Internal records commands contain fixed option/value pairs.

        Values are literal user text, including strings that resemble options.
        """
        if len(args[2:]) % 2:
            raise ViewerError("Invalid record request options.")
        return dict(zip(args[2::2], args[3::2]))

    @staticmethod
    def _option(args: list[str], name: str) -> str | None:
        try:
            return args[args.index(name) + 1]
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _workspace_for_database(db_path: Path) -> Path | None:
        resolved = db_path.expanduser().resolve()
        if resolved.parent.name == db.DEFAULT_DB_RELATIVE.parent.name:
            workspace = resolved.parent.parent
            if resolved in db.discover_db_paths(workspace):
                return workspace
        return None

    def _settings(self, db_path: Path) -> config.TaplConfig:
        # A bare --db path is supported by the viewer even when it is not below
        # a workspace.  In that case use the normal config discovery fallback.
        return config.load(start=self._workspace_for_database(db_path))

    def _connection(self, db_path: Path) -> sqlite3.Connection:
        return db.connect_readonly(db_path)

    def _status(self, db_path: Path, *, full: bool, include_events: bool, run_id: str | None,
                events_limit: int) -> dict[str, Any]:
        settings = self._settings(db_path)
        conn = db.connect_readonly(db_path, session_id="" if run_id is not None else None)
        try:
            if run_id is not None:
                row = conn.execute("SELECT session_id FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
                if row is None:
                    raise ViewerError(f"RUN not found: {run_id}")
                db.bind_session(conn, row["session_id"])
            state = db.status_payload(conn, run_id=run_id, events_limit=events_limit if include_events else 0)
            if run_id is None and not state["active_run"] and not db.connection_session_id(conn) and state["active_runs"]:
                db.bind_session(conn, state["active_runs"][0]["session_id"])
                state = db.status_payload(conn, events_limit=events_limit if include_events else 0)
            run = state["active_run"] or {}
            state["authoring_policy"] = config.authoring_policy(
                settings.workflow.authoring_detail, run.get("workflow_mode"),
            )
            state["plan_task_execute"] = validation.validate_workflow_state(
                state, authoring_detail=settings.workflow.authoring_detail,
            )
        finally:
            conn.close()
        state["config"] = settings.as_dict()
        if not settings.recall.enabled:
            state["memory_review"] = {"status": "disabled"}
        return self._status_output(state, full=full, include_events=include_events, events_limit=events_limit)

    @staticmethod
    def _status_output(
        state: dict[str, Any], *, full: bool, include_events: bool, events_limit: int = 12
    ) -> dict[str, Any]:
        """Match the workflow status payload returned by the application."""

        plans = list(state.get("plans") or [])
        tasks = list(state.get("tasks") or [])
        findings = list(state.get("findings") or [])
        item_fields = (
            "id",
            "stable_id",
            "kind",
            "title",
            "status",
            "source",
            "archived", "created_at", "updated_at", "custom_fields", "execution_timing",
        )
        event_fields = (
            "id",
            "run_id",
            "session_id",
            "event_type",
            "tool_name",
            "mode",
            "message",
            "created_at",
        )

        def compact(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [{key: item[key] for key in item_fields if key in item} for item in items]

        payload: dict[str, Any] = {
            "ok": True,
            "schema": state.get("schema") or {},
            "viewer_capabilities": {"associativeMemory": True, "discardRun": True},
            "session_id": state.get("session_id", ""),
            "active_runs": state.get("active_runs") or [],
            "active_run": state.get("active_run"),
            "references": state.get("references") or [],
            "reference_limits": state.get("reference_limits") or {},
            "task_counts": state.get("task_counts") or {},
            "incomplete_tasks": state.get("incomplete_tasks", 0),
            "counts": {
                "plans": len(plans),
                "tasks": len(tasks),
                "findings": len(findings),
                "archives": int(
                    state.get("archive_count") or len(state.get("archives") or [])
                ),
                "active_batches": len(state.get("active_batches") or []),
                "active_executions": len(state.get("active_executions") or []),
                "queued_runs": len(state.get("queued_runs") or []),
            },
            "plans": plans if full else compact(plans),
            "tasks": tasks if full else compact(tasks),
            "findings": findings if full else compact(findings),
            "active_batches": list(state.get("active_batches") or []),
            "active_executions": list(state.get("active_executions") or []),
            "queued_runs": list(state.get("queued_runs") or []),
        }
        for key in ("config", "authoring_policy", "plan_task_execute", "approvals", "memory_review"):
            if key in state:
                payload[key] = state[key]
        if include_events:
            payload["recent_events"] = [
                {key: event[key] for key in event_fields if key in event}
                for event in list(state.get("recent_events") or [])[:max(events_limit, 0)]
            ]
        return payload

    def _archive_list(self, db_path: Path, args: list[str]) -> dict[str, Any]:
        raw_limit = self._option(args, "--limit")
        try:
            limit = int(raw_limit) if raw_limit is not None else None
        except ValueError as exc:
            raise ViewerError("Invalid archive limit.") from exc
        conn = self._connection(db_path)
        try:
            return {"ok": True, "archives": db.list_archives(conn, limit=limit)}
        finally:
            conn.close()

    def _archive_show(self, db_path: Path, archive_id: str) -> dict[str, Any]:
        conn = self._connection(db_path)
        try:
            detail = db.archive_detail(conn, archive_id)
        finally:
            conn.close()
        if detail is None:
            raise ViewerError(f"archive not found: {archive_id}")
        return {"ok": True, **detail}

    def _item_show(self, db_path: Path, item_id: int) -> dict[str, Any]:
        conn = self._connection(db_path)
        try:
            item = db.item_detail(conn, item_id)
        finally:
            conn.close()
        if item is None:
            raise ViewerError(f"item not found: {item_id}")
        return {"ok": True, "item": item}

    def _search(self, db_path: Path, query: str) -> dict[str, Any]:
        settings = self._settings(db_path)
        conn = self._connection(db_path)
        try:
            payload = embeddings.search(
                conn,
                query,
                limit=settings.search.max_results,
                search_config=settings.search,
            )
        finally:
            conn.close()
        return {"ok": True, **payload}

    def _memories(self, db_path: Path, args: list[str]) -> dict[str, Any]:
        conn = self._connection(db_path)
        try:
            return {"ok": True, **recall.recall_memories(
                conn, query=self._option(args, "--query") or "", limit=50,
                offset=int(self._option(args, "--offset") or "0"),
            )}
        finally:
            conn.close()

    def _memory(self, db_path: Path, memory_id: str) -> dict[str, Any]:
        conn = self._connection(db_path)
        try:
            try:
                memory = recall.get_memory(conn, memory_id)
            except recall.MemoryError as exc:
                if exc.code != "not_found":
                    raise
                memory = None
            return {"ok": True, "memory": memory}
        finally:
            conn.close()


def run_native_json(db_path: Path, args: list[str]) -> dict[str, Any]:
    """Compatibility-friendly function form of :class:`NativeJsonRunner`."""

    return NativeJsonRunner()(db_path, args)


class ViewerApplication:
    """Map browser reads and explicit, confirmed RUN discard to native operations."""

    def __init__(
        self,
        *,
        default_db: Path | None = None,
        default_workspace: Path | None = None,
        asset_root: Path | None = None,
        json_runner: JsonRunner | None = None,
        config_path: Path | None = None,
    ) -> None:
        self.default_db = default_db.expanduser().resolve() if default_db else None
        self.default_workspace = default_workspace.expanduser().resolve() if default_workspace else None
        self.asset_root = (asset_root or ASSET_ROOT).resolve()
        self.json_runner = json_runner or run_native_json
        self.config_path = config_path.expanduser().resolve() if config_path is not None else None

    def resolve_database(self, raw_workspace: object) -> tuple[Path | None, Path]:
        if isinstance(raw_workspace, str) and raw_workspace.strip():
            return workspace_database(raw_workspace)
        if self.default_db is not None:
            if not self.default_db.is_file():
                raise WorkspaceRequired(f"tapl database does not exist: {self.default_db}")
            return self.default_workspace or NativeJsonRunner._workspace_for_database(self.default_db), self.default_db
        if self.default_workspace is not None:
            workspace, db_path = workspace_database(self.default_workspace)
            return workspace, db_path
        raise WorkspaceRequired("Choose a workspace that contains a TAPL database in .tapl/.")

    def handle_workspace_message(self, workspace: Path, payload: dict[str, Any]) -> dict[str, Any]:
        """Dispatch the native protocol with file access bound to the host's workspace."""
        command = payload.get("command")
        locale = "ko" if str(payload.get("locale") or "").lower().startswith("ko") else "en"
        layout = payload.get("layout")
        if layout not in ("small", "medium", "large"):
            layout = "auto"
        if command == "browseWorkspace":
            return {"type": "workspace:directory", "requestId": payload.get("requestId"), "ok": False,
                    "message": "Choose a workspace through the Viewer host."}
        if not isinstance(command, str) or (
            command not in WORKSPACE_VIEWER_READS and command not in WORKSPACE_VIEWER_WRITES
        ):
            return self._error_message("Unsupported Viewer command.", locale=locale, layout=layout)

        if command in WORKSPACE_VIEWER_WRITES:
            captured = payload.get("workspace")
            if not isinstance(captured, str) or Path(captured) != workspace:
                message = "This action requires the current Viewer workspace."
                if command in SETTINGS_ACTIONS:
                    return {"type": "settings:result", "requestId": payload.get("requestId"),
                            "workspace": captured if isinstance(captured, str) else "",
                            "action": SETTINGS_ACTIONS[command], "ok": False,
                            "code": "workspace_mismatch", "message": message}
                run_id = payload.get("runId")
                return {**self._error_message(message, locale=locale, layout=layout),
                        "discardResult": {"runId": run_id if isinstance(run_id, str) else "",
                                          "ok": False, "message": message}}

        return self.handle_message({**payload, "workspace": str(workspace), "layout": layout})

    def handle_message(self, payload: object) -> dict[str, Any]:
        if isinstance(payload, dict) and payload.get("command") == "browseWorkspace":
            return self._browse_workspace(payload)
        if isinstance(payload, dict) and payload.get("command") in SETTINGS_ACTIONS:
            return self._settings_message(payload)
        identity = payload.get("sessionId") if isinstance(payload, dict) else None
        try:
            if isinstance(payload, dict) and payload.get("command") == "discardRun":
                return self._discard_run(payload)
            if (isinstance(payload, dict) and payload.get("command") == "selectRun"
                    and "runId" not in payload and not isinstance(identity, str)):
                raise ValueError("Missing sessionId.")
            with sessions.session_scope(identity):
                return self._handle_message(payload)
        except ValueError as exc:
            locale = "ko" if isinstance(payload, dict) and str(payload.get("locale", "")).startswith("ko") else "en"
            return self._error_message(str(exc), locale=locale, layout="auto")

    def _settings_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Handle user preferences independently of page, RUN, and read owner."""
        action = SETTINGS_ACTIONS[payload["command"]]
        response: dict[str, Any] = {
            "type": "settings:result", "requestId": payload.get("requestId"),
            "workspace": payload.get("workspace") if isinstance(payload.get("workspace"), str) else "",
            "action": action, "ok": False,
        }
        try:
            if not isinstance(payload.get("requestId"), str) or not payload["requestId"].strip():
                raise ValueError("Missing requestId.")
            raw_workspace = payload.get("workspace")
            if action != "get" and (not isinstance(raw_workspace, str) or not raw_workspace.strip()):
                raise WorkspaceRequired("An explicit workspace is required to save or reset settings.")
            workspace, _ = self.resolve_database(raw_workspace)
            if workspace is None:
                raise WorkspaceRequired("Choose an initialized workspace to edit settings.")
            response["workspace"] = str(workspace)
            service = settings.SettingsService(workspace, config_path=self.config_path)
            if action == "get":
                document = service.get()
                return {**response, "ok": True, "settings": document,
                        **self._display_metadata(workspace, payload, values=document["values"])}
            if action == "reset" and payload.get("confirmed") is not True:
                raise ValueError("Explicit confirmation is required to reset settings.")
            result = service.save({} if action == "reset" else payload.get("values"),
                                  payload.get("revision"), reset_all=action == "reset")
            return {**response, **result,
                    **self._display_metadata(workspace, payload, values=result["settings"]["values"])}
        except settings.SettingsConflict as exc:
            return {**response, "message": str(exc), "code": "settings_conflict"}
        except WorkspaceRequired as exc:
            return {**response, "message": str(exc), "code": "workspace_required"}
        except (OSError, ValueError, TypeError) as exc:
            return {**response, "message": str(exc), "code": "invalid_settings"}

    def _discard_run(self, payload: dict[str, Any]) -> dict[str, Any]:
        locale = "ko" if str(payload.get("locale", "")).lower().startswith("ko") else "en"
        layout = payload.get("layout") if payload.get("layout") in {"small", "medium", "large"} else "auto"
        run_id = payload.get("runId")
        result = {"runId": run_id if isinstance(run_id, str) else "", "ok": False}
        try:
            if payload.get("confirmed") is not True:
                raise ViewerError("Explicit confirmation is required to discard a RUN.")
            if not isinstance(run_id, str) or not run_id.strip():
                raise ViewerError("Missing runId.")
            confirmation_run_id = payload.get("confirmationRunId")
            if not isinstance(confirmation_run_id, str) or confirmation_run_id != run_id:
                raise ViewerError("Enter the complete RUN ID exactly to confirm discard.")
            target = payload.get("targetSessionId")
            if not isinstance(target, str):
                raise ViewerError("Missing targetSessionId.")
            target = sessions.normalize_session_id(target)
            selected = sessions.normalize_session_id(payload.get("sessionId"))
            raw_workspace = payload.get("workspace")
            if not isinstance(raw_workspace, str) or not raw_workspace.strip():
                raise ViewerError("Missing workspace.")
            # Each browser captures its own workspace in the confirmation. The
            # stateless server resolves that explicit target without a default.
            workspace, db_path = workspace_database(raw_workspace)
            metadata = self._display_metadata(workspace, payload)
            locale, layout = metadata["locale"], metadata["layout"]
            source = payload.get("source_db")
            discard_viewer_run(workspace, source_db=source if source is not None else db_path.name,
                               run_id=run_id, target_session_id=target, confirmed=True,
                               confirmation_run_id=confirmation_run_id)
            if selected == target:
                conn = db.connect_readonly(db_path, session_id="")
                try:
                    remaining = db.active_runs(conn)
                    selected = str(remaining[0]["session_id"]) if remaining else ""
                finally:
                    conn.close()
            with sessions.session_scope(selected):
                view = self._overview(db_path, search_query="")
            view["workspace"] = str(workspace)
            return {"type": "view:update", "view": view, **metadata,
                    "workspace": str(workspace), "capabilities": {"associativeMemory": True, "discardRun": True, "settings": True},
                    "discardResult": {"runId": run_id, "ok": True}}
        except (ViewerError, OSError, sqlite3.Error, ValueError) as exc:
            message = str(exc)
            return {**self._error_message(message, locale=locale, layout=layout),
                    "discardResult": {**result, "message": message}}

    def _browse_workspace(self, payload: dict[str, Any]) -> dict[str, Any]:
        response: dict[str, Any] = {"type": "workspace:directory", "requestId": payload.get("requestId"), "ok": False}
        raw = payload.get("path")
        try:
            if raw is not None and (not isinstance(raw, str) or len(raw) > 4096 or "\x00" in raw):
                raise ValueError("Invalid directory path.")
            start = self.default_workspace
            if start is None and self.default_db is not None:
                start = NativeJsonRunner._workspace_for_database(self.default_db) or self.default_db.parent
            start = start or Path.cwd()
            directory = Path(raw).expanduser().resolve() if raw else start.resolve()
            children = []
            for child in directory.iterdir():
                try:
                    if child.is_dir():
                        children.append({"name": child.name, "path": str(child)})
                except OSError:
                    continue  # An unreadable or disappearing child must not hide its siblings.
            children.sort(key=lambda child: (child["name"].casefold(), child["name"]))
            return {**response, "ok": True, "path": str(directory),
                    "parent": str(directory.parent) if directory.parent != directory else None,
                    "directories": children}
        except (OSError, ValueError, RuntimeError) as exc:
            return {**response, "message": str(exc)}

    def _handle_message(self, payload: object) -> dict[str, Any]:
        locale = "en"
        layout = "auto"
        if isinstance(payload, dict):
            locale = "ko" if str(payload.get("locale") or "").lower().startswith("ko") else "en"
            if payload.get("layout") in {"small", "medium", "large"}:
                layout = str(payload["layout"])
        if not isinstance(payload, dict) or not isinstance(payload.get("command"), str):
            return self._error_message("Invalid viewer message.", locale=locale, layout=layout)

        raw_workspace = payload.get("workspace")
        workspace: Path | None = None
        metadata = {"preferences": config.ViewerConfig().preferences(), "locale": locale, "layout": "auto"}
        try:
            workspace, db_path = self.resolve_database(raw_workspace)
            if payload["command"] == "revision":
                return {
                    "type": "revision",
                    "revision": self._revision(db_path, workspace=workspace),
                    "workspace": str(workspace) if workspace else "",
                    "workspaceValid": True,
                    "message": "",
                }
            metadata = self._display_metadata(workspace, payload)
            locale, layout = metadata["locale"], metadata["layout"]
            view = self._build_view(payload, db_path)
            if workspace is not None and view.get("type") in {"overview", "run"}:
                view["workspace"] = str(workspace)
        except WorkspaceRequired as exc:
            if payload["command"] == "revision":
                return {
                    "type": "revision",
                    "revision": "",
                    "workspace": raw_workspace if isinstance(raw_workspace, str) else "",
                    "workspaceValid": False,
                    "message": str(exc),
                }
            metadata = self._display_metadata(None, payload)
            view = {
                "type": "workspace",
                "workspace": raw_workspace if isinstance(raw_workspace, str) else "",
                "message": str(exc),
            }
        except ViewerError as exc:
            return self._error_message(str(exc), locale=locale, layout=layout)

        return {
            "type": "hydrate" if payload["command"] == "ready" else "view:update",
            "view": view,
            **metadata,
            "workspace": str(workspace) if workspace else "",
            "capabilities": {"associativeMemory": True, "discardRun": True, "settings": True},
        }

    def _sources(self, db_path: Path) -> list[Path]:
        workspace = NativeJsonRunner._workspace_for_database(db_path)
        return db.discover_db_paths(workspace) if workspace else [db_path]

    def _display_metadata(
        self, workspace: Path | None, payload: dict[str, Any], *, values: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        notice = {}
        if values is None:
            selected_workspace = workspace or self.default_workspace
            if selected_workspace is None and self.default_db is not None:
                selected_workspace = NativeJsonRunner._workspace_for_database(self.default_db)
            loaded = config.load(self.config_path, start=selected_workspace)
            preferences = loaded.viewer.preferences()
            if workspace and settings.profile_upgrade(loaded.behavior.legacy_profile):
                notice["settingsUpgrade"] = "ouroboros"
        else:
            preferences = {key: values[f"viewer.{key}"] for key in ("language", "layout", "mcp_path")}
        locale = preferences["language"]
        if locale == "auto":
            locale = "ko" if str(payload.get("locale") or "").lower().startswith("ko") else "en"
        return {"preferences": preferences, "locale": locale, "layout": preferences["layout"], **notice}

    def _revision(self, db_path: Path, *, workspace: Path | None = None) -> str:
        revisions = [(path.name, database_revision(path)) for path in self._sources(db_path)]
        selected_workspace = workspace or self.default_workspace or NativeJsonRunner._workspace_for_database(db_path)
        path = config.resolve_config_path(self.config_path, start=selected_workspace).resolve()
        try:
            content = path.read_bytes()
            exists = True
        except FileNotFoundError:
            content, exists = b"", False
        except OSError as exc:
            raise ViewerError(f"Could not read TAPL configuration revision: {exc}") from exc
        identity = [str(selected_workspace or ""), str(path), exists]
        return hashlib.sha256(json.dumps([revisions, identity]).encode() + b"\0" + content).hexdigest()

    def get_status(self, *, run_id: str | None = None, source_db: str | None = None, full: bool = False,
                   include_events: bool = False, events_limit: int = 12) -> dict[str, Any]:
        """Read workspace status for a Viewer stdio client without initializing agent state."""
        try:
            _, db_path = self.resolve_database(None)
        except WorkspaceRequired:
            if run_id is not None or source_db is not None:
                raise
            return {**NativeJsonRunner._status_output({}, full=full, include_events=include_events),
                    "source_errors": [], "local_db": None, "writable": False}
        with sessions.session_scope(""):
            return self._read_status(db_path, run_id=run_id, source_db=source_db, full=full,
                                     include_events=include_events, events_limit=events_limit)

    def _read_status(self, db_path: Path, *, run_id: str | None, source_db: object, full: bool = False,
                     include_events: bool = False, events_limit: int = 12) -> dict[str, Any]:
        args = ["status", "--json"]
        if full:
            args.append("--full")
        if include_events:
            args.append("--include-events")
        if events_limit != 12:
            args.extend(["--events-limit", str(events_limit)])
        if run_id is not None:
            args.extend(["--run-id", run_id])
        return self._read(db_path, args, source_db)

    def _read(self, db_path: Path, args: list[str], source_db: object = None) -> dict[str, Any]:
        sources = self._sources(db_path)
        if source_db is not None:
            if not isinstance(source_db, str) or not source_db or Path(source_db).name != source_db:
                raise ViewerError("Invalid source_db; use an exact discovered database filename.")
            selected = next((path for path in sources if path.name == source_db and not path.is_symlink()), None)
            if selected is None:
                raise ViewerError("Unknown source_db; use an exact discovered database filename.")
        else:
            selected = db_path
        if self.json_runner is not run_native_json:
            return self.json_runner(selected, args)
        workspace = NativeJsonRunner._workspace_for_database(db_path)
        if args[0] == "status":
            statuses, errors = [], []
            local = db.local_db_path(workspace, create_identity=False) if workspace else None
            exact_run = "--run-id" in args
            for path in sources:
                try:
                    if exact_run and path != selected:
                        with closing(db.connect_readonly(path, session_id="")) as conn:
                            status = {"active_runs": db.active_runs(conn), "counts": {
                                "archives": conn.execute("SELECT count(*) FROM archives").fetchone()[0]}}
                    else:
                        status = self.json_runner(path, args)
                    for key in ("plans", "tasks", "findings", "active_runs", "recent_events", "active_batches", "active_executions", "queued_runs"):
                        for item in status.get(key, []):
                            item["source_db"] = path.name
                            if key == "active_runs":
                                item["writable"] = path == local
                    if status.get("active_run"):
                        status["active_run"]["source_db"] = path.name
                        status["active_run"]["writable"] = path == local and status["active_run"]["status"] == "active"
                    status["source_db"] = path.name
                    status["writable"] = path == local
                    statuses.append(status)
                except (ViewerError, ValueError, sqlite3.Error, OSError) as exc:
                    if path == selected and (source_db is not None or exact_run):
                        raise ViewerError(str(exc)) from exc
                    errors.append({"source_db": path.name, "error": str(exc)})
            if not statuses:
                raise ViewerError(errors[0]["error"] if errors else "No readable TAPL database found.")
            status = dict(next((entry for entry in statuses if entry["source_db"] == selected.name), statuses[0]))
            if source_db is None and not exact_run and not status["active_run"] and not sessions.current_session_id():
                status = dict(next((entry for entry in statuses if entry.get("active_run")), status))
            status["active_runs"] = [run for entry in statuses for run in entry.get("active_runs", [])]
            status["source_errors"] = errors
            status["local_db"] = local.name if local else None
            status["counts"] = {**status.get("counts", {}), "archives": sum(entry.get("counts", {}).get("archives", 0) for entry in statuses)}
            if "--include-events" in args and not exact_run:
                limit = int(NativeJsonRunner._option(args, "--events-limit") or 12)
                status["recent_events"] = sorted([event for entry in statuses for event in entry.get("recent_events", [])], key=lambda event: str(event.get("created_at", "")), reverse=True)[:limit]
            return status
        if workspace is None:
            return self.json_runner(selected, args)
        from .history import HistoryReader
        reader = HistoryReader(workspace, local_db_path=db.local_db_path(workspace, create_identity=False))
        try:
            if args[:2] == ["run", "show"]:
                return reader.get_run(NativeJsonRunner._option(args, "--id"), source_db=selected.name)
            if args[:2] == ["records", "list"]:
                options = NativeJsonRunner._record_options(args)
                return reader.list_records(options.get("--query", ""),
                                           scope=options.get("--scope", "all"),
                                           run_id=options.get("--run-id"),
                                           source_db=selected.name,
                                           offset=int(options.get("--offset", "0")),
                                           limit=int(options.get("--limit", "50")), viewer_groups=True)
            if args[:2] == ["archive", "list"]:
                limit = NativeJsonRunner._option(args, "--limit")
                return reader.list_archives(limit=int(limit) if limit else None)
            if args[:2] == ["archive", "show"]:
                return reader.get_archive(NativeJsonRunner._option(args, "--id"), source_db=selected.name)
            if args[:2] == ["item", "show"]:
                return reader.get_item(int(NativeJsonRunner._option(args, "--id")), source_db=selected.name)
            if args[0] == "search":
                return reader.search(args[1])
            if args[:2] == ["memory", "list"]:
                return reader.recall(query=NativeJsonRunner._option(args, "--query") or "", limit=50,
                                     offset=int(NativeJsonRunner._option(args, "--offset") or "0"))
            if args[:2] == ["memory", "show"]:
                return reader.get_memory(NativeJsonRunner._option(args, "--id"), source_db=selected.name)
        except (ValueError, sqlite3.Error, OSError) as exc:
            raise ViewerError(str(exc)) from exc
        return self.json_runner(selected, args)

    def _build_view(self, payload: dict[str, Any], db_path: Path) -> dict[str, Any]:
        command = str(payload["command"])
        if command == "openRun":
            run_id = self._required_string(payload, "runId")
            if len(run_id) > 256:
                raise ViewerError("Invalid RUN id.")
            return {"type": "run", "snapshot": self._read(db_path, ["run", "show", "--id", run_id], payload.get("source_db"))}
        if command == "records":
            query, scope = payload.get("query", ""), payload.get("scope", "all")
            offset, limit = payload.get("offset", 0), payload.get("limit", 50)
            if not isinstance(query, str) or len(query) > 500 or scope not in ("all", "run"):
                raise ViewerError("Invalid record query or scope.")
            if type(offset) is not int or not 0 <= offset <= 1000000 or type(limit) is not int or not 1 <= limit <= 50:
                raise ViewerError("Invalid record pagination.")
            args = ["records", "list", "--query", query, "--scope", scope, "--offset", str(offset), "--limit", str(limit)]
            if scope == "run":
                run_id = self._required_string(payload, "runId")
                if len(run_id) > 256:
                    raise ViewerError("Invalid RUN id.")
                args += ["--run-id", run_id]
            result = self._read(db_path, args, payload.get("source_db"))
            view = {"type": "records", **{key: result[key] for key in (
                "query", "scope", "offset", "limit", "total", "records", "runs", "source_errors", "active_runs", "source_db",
            ) if key in result}}
            if scope == "run":
                view["runId"] = run_id
                view.update(self._run_context(db_path, run_id, result.get("source_db", payload.get("source_db"))))
            return view
        if command == "ready" and payload.get("workspace") and payload.get("runId"):
            try:
                return self._build_view({**payload, "command": "openRun"}, db_path)
            except ViewerError:
                # A bookmark can outlive its RUN. Keep the workspace and avoid
                # looking for that ID in another source.
                return self._overview(db_path, search_query="")
        if command in {"ready", "selectWorkspace", "selectRun"}:
            return self._overview(db_path, search_query="", source_db=payload.get("source_db"),
                                  run_id=self._selected_run(payload) if command == "selectRun" else None)
        if command == "refresh":
            return self._refresh_view(payload, db_path)
        if command == "debug":
            status = self._read_status(db_path, run_id=self._selected_run(payload),
                                       source_db=payload.get("source_db"), include_events=True)
            return {"type": "debug", "status": {**DEFAULT_STATUS, **status}}
        if command in {"openArchive", "archiveEvents"}:
            archive_id = self._required_string(payload, "archiveId")
            detail = self._read(db_path, ["archive", "show", "--id", archive_id, "--json"], payload.get("source_db"))
            archive = detail.get("archive")
            if not isinstance(archive, dict):
                raise ViewerError("Archive details are unavailable.")
            return {
                "type": "archiveEvents" if command == "archiveEvents" else "archive",
                "archive": archive,
                "detail": {
                    "archive": archive,
                    "items": detail.get("items") if isinstance(detail.get("items"), list) else [],
                    "events": detail.get("events") if isinstance(detail.get("events"), list) else [],
                },
                **self._run_context(db_path, archive.get("run_id"), archive.get("source_db", payload.get("source_db"))),
            }
        if command == "search":
            query = self._required_string(payload, "query").strip()
            if not query:
                raise ViewerError("Enter a search query.")
            return {"type": "search", "search": self._read(db_path, ["search", query, "--json"])}
        if command == "memories":
            query, offset = payload.get("query", ""), payload.get("offset", 0)
            if not isinstance(query, str) or len(query) > 500:
                raise ViewerError("Memory query must be a string of at most 500 characters.")
            if type(offset) is not int or not 0 <= offset <= 1000000:
                raise ViewerError("Invalid memory offset.")
            result = self._read(db_path, ["memory", "list", "--query", query, "--offset", str(offset)])
            return {"type": "memories", **{key: result[key] for key in ("memories", "total", "query", "offset", "limit", "diagnostics", "source_errors") if key in result}}
        if command in {"openMemory", "openMemorySource"}:
            memory_id = self._required_string(payload, "memoryId")
            memory_payload = self._read(db_path, ["memory", "show", "--id", memory_id], payload.get("source_db"))
            memory = memory_payload.get("memory")
            if command == "openMemorySource" and isinstance(memory, dict) and memory.get("source_available"):
                record = memory.get("source_record") or {}
                if record.get("kind") == "item" and isinstance(record.get("item"), dict):
                    return self._build_view({"command": "openSearchResult", "itemId": record["item"]["id"], "source_db": memory.get("source_db")}, db_path)
                if isinstance(record.get("run"), dict):
                    return {"type": "memorySource", "memoryId": memory_id, "run": record["run"], "source_db": memory.get("source_db"),
                            **self._run_context(db_path, record["run"].get("id"), memory.get("source_db"))}
            return {"type": "memory", "memoryId": memory_id, "memory": memory, "source_db": memory.get("source_db") if isinstance(memory, dict) else memory_payload.get("source_db", payload.get("source_db"))}
        if command == "openSearchResult":
            raw_item_id = payload.get("itemId")
            if isinstance(raw_item_id, bool):
                raise ViewerError("Invalid item id.")
            try:
                item_id = int(raw_item_id)
            except (TypeError, ValueError) as exc:
                raise ViewerError("Invalid item id.") from exc
            detail_payload = self._read(db_path, ["item", "show", "--id", str(item_id), "--json"], payload.get("source_db"))
            detail = detail_payload.get("item")
            if not isinstance(detail, dict):
                raise ViewerError("Item details are unavailable.")
            context = self._run_context(db_path, detail.get("run_id"), detail.get("source_db", payload.get("source_db")))
            if detail.get("kind") == "task" and (context or not detail.get("run_id")):
                status = context.get("context") or self._read(db_path, ["status", "--json", "--full"], detail.get("source_db"))
                matching = next(
                    (
                        item for item in status.get("tasks", [])
                        if isinstance(item, dict) and item.get("id") == detail.get("id")
                        and item.get("source_db") == detail.get("source_db")
                        and (not detail.get("run_id") or item.get("run_id") == detail["run_id"])
                    ),
                    None,
                )
                if matching:
                    detail = {**matching, **detail}
            result = {
                "id": item_id,
                "stable_id": str(detail.get("stable_id") or item_id),
                "kind": str(detail.get("kind") or "item"),
                "title": str(detail.get("title") or detail.get("stable_id") or item_id),
                "status": detail.get("status"),
                "source": detail.get("source"),
                "search_source": "native",
                "source_db": detail.get("source_db"),
                **({"run_id": detail["run_id"]} if detail.get("run_id") else {}),
            }
            return {"type": "searchItem", "result": result, "detail": detail, **context}
        raise ViewerError(f"Unsupported viewer command: {command}")

    def _refresh_view(self, payload: dict[str, Any], db_path: Path) -> dict[str, Any]:
        view_type = str(payload.get("viewType") or "overview")
        if view_type in {"run", "records"}:
            return self._build_view({**payload, "command": "openRun" if view_type == "run" else "records"}, db_path)
        if view_type == "debug":
            return self._build_view({**payload, "command": "debug"}, db_path)
        if view_type in {"archive", "archiveEvents"}:
            return self._build_view(
                {**payload, "command": "archiveEvents" if view_type == "archiveEvents" else "openArchive"},
                db_path,
            )
        if view_type == "search" and isinstance(payload.get("query"), str):
            return self._build_view({**payload, "command": "search"}, db_path)
        if view_type == "searchItem" and payload.get("itemId") is not None:
            return self._build_view({**payload, "command": "openSearchResult"}, db_path)
        if view_type in {"memories", "memory", "memorySource"}:
            command = {"memories": "memories", "memory": "openMemory", "memorySource": "openMemorySource"}[view_type]
            return self._build_view({**payload, "command": command}, db_path)
        return self._overview(db_path, search_query=str(payload.get("query") or ""), source_db=payload.get("source_db"),
                              run_id=self._selected_run(payload))

    def _run_context(self, db_path: Path, run_id: Any, source_db: Any) -> dict[str, Any]:
        if not isinstance(run_id, str) or not run_id:
            return {}
        try:
            return {"context": self._read(db_path, ["run", "show", "--id", run_id], source_db)}
        except ViewerError:
            # A concurrently removed source must not hide an already-read item.
            return {}
        except (AssertionError, NotImplementedError):
            if self.json_runner is run_native_json:
                raise
            # Older injected JsonRunner implementations may only implement the
            # original item/archive/status protocol. Context is additive.
            return {}

    @staticmethod
    def _selected_run(payload: dict[str, Any]) -> str | None:
        if "runId" not in payload:
            return None
        run_id = payload["runId"]
        if not isinstance(run_id, str) or not run_id or len(run_id) > 256:
            raise ViewerError("Invalid RUN id.")
        return run_id

    def _overview(self, db_path: Path, *, search_query: str, source_db: object = None,
                  run_id: str | None = None) -> dict[str, Any]:
        status = self._read_status(db_path, run_id=run_id, source_db=source_db, full=True)
        archives_payload = self._read(db_path, ["archive", "list", "--json", "--limit", "8"])
        archives = archives_payload.get("archives")
        return {
            "type": "overview",
            "status": {**DEFAULT_STATUS, **status},
            "archives": archives if isinstance(archives, list) else [],
            "searchQuery": search_query,
        }

    @staticmethod
    def _required_string(payload: dict[str, Any], key: str) -> str:
        value = payload.get(key)
        if not isinstance(value, str) or not value:
            raise ViewerError(f"Missing {key}.")
        return value

    @staticmethod
    def _error_message(message: str, *, locale: str, layout: str) -> dict[str, Any]:
        return {"type": "error", "message": message, "locale": locale, "layout": layout}


class ViewerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        if os.name == "nt":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(
        self,
        server_address: tuple[str, int],
        app: ViewerApplication,
        *,
        allowed_origins: Iterable[str] = (),
    ) -> None:
        configured_origins = {parse_allowed_origin(origin) for origin in allowed_origins}
        self.app = app
        self._opened_workspaces: set[Path] = set()
        self._workspace_lock = Lock()
        self.embedded = False
        self._requests = 0
        self._activity = float("-inf")
        super().__init__(server_address, ViewerRequestHandler)
        host, port = self.server_address[:2]
        local_origins = {f"http://{host}:{port}"}
        if host == DEFAULT_HOST:
            local_origins.add(f"http://localhost:{port}")
        self.allowed_origins = frozenset(local_origins | configured_origins)

    @property
    def browser_origin(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"

    def process_request_thread(self, request, client_address) -> None:
        if not self.embedded:
            return super().process_request_thread(request, client_address)
        with self._workspace_lock:
            self._requests += 1
        try:
            request.settimeout(30)
            super().process_request_thread(request, client_address)
        finally:
            with self._workspace_lock:
                self._requests -= 1

    def browser_active(self) -> bool:
        # Visible browser tabs already poll the revision API. Allow the
        # longest polling backoff (30s) plus a margin for scheduling delays.
        with self._workspace_lock:
            return bool(self._requests or monotonic() - self._activity < 45)

    def observe_browser(self) -> None:
        with self._workspace_lock:
            self._activity = monotonic()

    def schedule_reindex_on_open(self, workspace: Path) -> None:
        if not auto_reindex.is_homebrew_runtime():
            return
        with self._workspace_lock:
            if workspace in self._opened_workspaces:
                return
            self._opened_workspaces.add(workspace)
        receipt = auto_reindex.schedule(workspace, config_path=self.app.config_path)
        if receipt is not None and receipt.get("status") == "failed":
            with self._workspace_lock:
                self._opened_workspaces.remove(workspace)


class ViewerRequestHandler(BaseHTTPRequestHandler):
    server: ViewerHTTPServer

    def do_GET(self) -> None:  # noqa: N802
        path = unquote(urlsplit(self.path).path)
        if path.startswith("/api/") or path == "/api":
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"ok": False, "error": "Use POST /api/message."})
            return
        relative = INDEX_PATH if path in {"", "/"} else Path(path.lstrip("/"))
        if relative == INDEX_PATH:
            self.server.observe_browser()
        self._serve_asset(relative)

    def do_POST(self) -> None:  # noqa: N802
        if urlsplit(self.path).path != "/api/message":
            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found."})
            return
        if not self._origin_allowed():
            self._send_json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "Origin is not allowed."})
            return
        if self.headers.get_content_type() != "application/json":
            self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"ok": False, "error": "Expected application/json."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_REQUEST_BYTES:
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"ok": False, "error": "Request is too large."})
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "Invalid JSON."})
            return
        if isinstance(payload, dict) and payload.get("command") == "revision":
            self.server.observe_browser()
        if isinstance(payload, dict) and payload.get("command") == "browseWorkspace" and not self.headers.get("Origin"):
            self._send_json(HTTPStatus.FORBIDDEN, {"type": "workspace:directory", "requestId": payload.get("requestId"),
                "ok": False, "message": "An allowed Origin is required to browse directories."})
            return
        if isinstance(payload, dict) and payload.get("command") == "discardRun" and not self.headers.get("Origin"):
            self._send_json(HTTPStatus.FORBIDDEN, {"type": "error", "message": "An allowed Origin is required to discard a RUN.",
                "discardResult": {"runId": payload.get("runId", ""), "ok": False}})
            return
        if isinstance(payload, dict) and payload.get("command") in {"getSettings", "saveSettings", "resetSettings"} and not self.headers.get("Origin"):
            self._send_json(HTTPStatus.FORBIDDEN, {
                "type": "settings:result", "requestId": payload.get("requestId"),
                "workspace": payload.get("workspace", ""), "ok": False,
                "message": "An allowed Origin is required for settings.", "code": "origin_required",
                "action": {"getSettings": "get", "saveSettings": "save", "resetSettings": "reset"}[payload["command"]],
            })
            return
        result = self.server.app.handle_message(payload)
        if (self.headers.get("Origin") and isinstance(payload, dict)
                and payload.get("command") in ("ready", "selectWorkspace")
                and result.get("view", {}).get("type") in {"overview", "run"}
                and (workspace := result.get("workspace"))):
            self.server.schedule_reindex_on_open(Path(workspace))
        self._send_json(HTTPStatus.OK, result)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {"ok": False, "error": "CORS is not enabled."})

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        try:
            normalized = parse_allowed_origin(origin)
        except ValueError:
            return False
        return normalized in self.server.allowed_origins

    def _serve_asset(self, relative: Path) -> None:
        root = self.server.app.asset_root
        candidate = (root / relative).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        content = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8" if content_type.startswith("text/") else content_type)
        self.send_header("Content-Length", str(len(content)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(content)

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self._security_headers()
        self.end_headers()
        self.wfile.write(content)

    def _security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; font-src 'self'; connect-src 'self' https://api.github.com; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")

    def log_message(self, _format: str, *_args: object) -> None:
        return


def create_server(
    app: ViewerApplication,
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    allowed_origins: Iterable[str] = (),
) -> ViewerHTTPServer:
    try:
        return ViewerHTTPServer((host, port), app, allowed_origins=allowed_origins)
    except OSError as exc:
        if getattr(exc, "errno", None) in {48, 98, 10048} or getattr(exc, "winerror", None) in {10013, 10048}:
            raise ViewerError(
                f"Port {port} is already in use on {host}. Choose another port with `taplctl viewer --port PORT`."
            ) from exc
        raise ViewerError(f"Could not start viewer on {host}:{port}: {exc}") from exc


def serve(
    *,
    port: int = DEFAULT_PORT,
    allowed_origins: Iterable[str] = (),
    default_db: Path | None = None,
    default_workspace: Path | None = None,
    asset_root: Path | None = None,
    config_path: Path | None = None,
    service: bool = False,
) -> None:
    from . import viewer_runtime

    app = ViewerApplication(
        default_db=default_db,
        default_workspace=default_workspace,
        asset_root=asset_root,
        config_path=config_path,
    )
    viewer_runtime.serve(app, owner="service" if service else "cli", port=port, allowed_origins=tuple(allowed_origins))
