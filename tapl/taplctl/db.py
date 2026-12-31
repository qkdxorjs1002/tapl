"""SQLite storage for tapl workflow state."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from . import execution_evidence, observations, requirements, workflow_rules
from .batch_selection import _dispatch_custom_fields_patch, clear_selection, validate_selection
from .workflow_rules import normalize_owned_path as _normalize_owned_path, owned_paths_overlap as _owned_paths_overlap
from . import embedding_model, identity, sessions
from .record_fields import markdown_body_fields
from .schema import (
    READONLY_SCHEMA_VERSIONS, SCHEMA_VERSION, backfill_plan_rows, backfill_task_timing_from_executions,
    backup_before_memory_migration, dedupe_active_runs, drop_column, ensure_column, migrate,
    migrate_legacy_workflow_mode, schema_current, set_schema_version,
)
from .storage_core import (
    ACTIVE_EXECUTION_STATES, DEFAULT_APPROVAL_KIND, DEFAULT_REQUEST_SUMMARY, LIGHTWEIGHT_WORK_TYPES,
    RECORD_MODES, _elapsed_seconds, active_run, connection_session_id, latest_approval, utc_now,
)


DEFAULT_DB_RELATIVE = Path(".tapl") / "tapl.db"  # Legacy filename only.
DEFAULT_EMBEDDING_MODEL = embedding_model.DEFAULT_MODEL
DEFAULT_EMBEDDING_DIMENSION = embedding_model.DIMENSION
TASK_STATUSES = ("Pending", "In Progress", "Completed", "Blocked", "Skipped")
EXECUTION_MODES = ("sequential", "parallel")
EXECUTOR_KINDS = ("main", "subagent")

TERMINAL_TASK_STATUSES = ("Completed", "Blocked", "Skipped")
DEFAULT_FAILURE_POLICY = "continue"
DEFAULT_CANCELLED_NEXT_ACTION = (
    "Review the cancelled batch, then replan or dispatch the task again."
)
SQLITE_BUSY_TIMEOUT_MS = 5_000

APPROVAL_DECISIONS = ("approved", "rejected")
APPROVAL_SOURCES = ("explicit_user", "request_user_input", "unspecified")
DEFAULT_APPROVAL_SOURCE = "explicit_user"

WORK_TYPES = ("answer", "investigation", "analysis", "planning", "implementation", "mixed")
DEFAULT_WORK_TYPE = "mixed"
WORKFLOW_MODES = ("fast", "standard", "strict")
DEFAULT_WORKFLOW_MODE = "standard"

DEFAULT_RECORD_MODE = "planned"

WORKFLOW_RUN_OUTPUT_FIELDS = (
    "id",
    "session_id",
    "slug",
    "status",
    "request_summary",
    "result_summary",
    "work_type",
    "workflow_mode",
    "record_mode",
    "split_group_id",
    "split_key",
    "split_position",
    "created_at",
    "updated_at",
    "archived_at",
)


def derive_record_mode(work_type: str, workflow_mode: str) -> str:
    if work_type not in WORK_TYPES:
        raise ValueError(f"invalid work_type: {work_type}")
    if workflow_mode not in WORKFLOW_MODES:
        raise ValueError(f"invalid workflow_mode: {workflow_mode}")
    if work_type in LIGHTWEIGHT_WORK_TYPES and (
        workflow_mode == "fast" or (workflow_mode == "standard" and work_type != "planning")
    ):
        return "lightweight"
    return "planned"


def find_workspace_root(start: Path | None = None) -> Path | None:
    """Return the selected folder only when it contains a TAPL database."""

    root = find_repo_root(start)
    return root if discover_db_paths(root) else None


def find_repo_root(start: Path | None = None) -> Path:
    """Resolve the working folder itself, never a parent DB or repository."""

    root = (start if start is not None else Path.cwd()).expanduser().resolve()
    if root.exists() and not root.is_dir():
        raise NotADirectoryError(f"TAPL working directory is not a directory: {root}")
    return root


def initialize_workspace(root: Path | str) -> dict[str, Any]:
    workspace_root = find_repo_root(Path(root))
    workspace_root.mkdir(parents=True, exist_ok=True)
    db_path = default_db_path(workspace_root)
    db_existed = db_path.exists()
    conn = connect(db_path)
    conn.close()
    return {
        "workspace_root": str(workspace_root),
        "db": str(db_path),
        "db_action": "unchanged" if db_existed else "created",
    }


def default_db_path(start: Path | None = None) -> Path:
    """Resolve the writable local database, adopting legacy history safely."""
    path = local_db_path(start, create_identity=True)
    assert path is not None
    legacy = path.parent / "tapl.db"
    if legacy.exists():
        _migrate_legacy_database(legacy, path)
    return path


def local_db_path(start: Path | None = None, *, create_identity: bool = False) -> Path | None:
    root = find_repo_root(start)
    if (root / ".tapl").is_symlink():
        raise ValueError(f"Refusing symlink TAPL database directory: {root / '.tapl'}")
    installation = identity.installation_id(create=create_identity)
    path = root / ".tapl" / f"tapl-{installation}.db" if installation else None
    if path is not None and path.is_symlink():
        raise ValueError(f"Refusing symlink local TAPL database: {path}")
    return path


def discover_db_paths(start: Path | None = None) -> list[Path]:
    """Discover history without creating an identity, database, or directory."""
    directory = find_repo_root(start) / ".tapl"
    if directory.is_symlink():
        raise ValueError(f"Refusing symlink TAPL database directory: {directory}")
    paths = []
    for path in [directory / "tapl.db", *directory.glob("tapl-*.db")]:
        if not path.is_file() or path.is_symlink():
            continue
        paths.append(path)
    return sorted(paths)


def _migrate_legacy_database(legacy: Path, target: Path) -> None:
    """Checkpoint and exclusively validate legacy state before publishing it.

    SQLite journal-mode conversion rejects existing WAL connections, and the
    exclusive transaction rejects active rollback-mode readers and writers.
    Old processes must be stopped: they do not participate in our publication
    lock and could reopen the old filename after connections are closed.
    """
    # A directory lock is portable and deliberately never stolen: a process
    # interrupted mid-migration needs operator inspection before retrying.
    lock = legacy.parent / ".legacy-migration.lock"
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise RuntimeError(
            f"Legacy TAPL migration is busy: {lock}. Stop old TAPL processes and "
            "retry; after a crashed migration, inspect both databases before removing the lock."
        ) from exc
    try:
        if not legacy.exists():
            return
        if legacy.is_symlink():
            raise ValueError(f"Refusing symlink legacy database: {legacy}")
        targets = [Path(str(target) + suffix) for suffix in ("", "-wal", "-shm", "-journal")]
        if any(path.exists() or path.is_symlink() for path in targets):
            raise FileExistsError(
                f"Cannot migrate {legacy}: local database {target} already exists. "
                "Preserve both files and resolve the collision before retrying."
            )
        conn = sqlite3.connect(legacy.as_uri() + "?mode=rw", uri=True, timeout=0)
        try:
            conn.execute("PRAGMA busy_timeout = 0")
            if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError(f"Legacy database failed integrity check: {legacy}")
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"meta", "workflow_runs"} <= tables:
                raise sqlite3.DatabaseError(f"Legacy database is not a TAPL database: {legacy}")
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            if row is None or not str(row[0]).isdigit() or int(row[0]) > SCHEMA_VERSION:
                raise sqlite3.DatabaseError(f"Unsupported legacy TAPL schema in {legacy}")
            checkpoint = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if checkpoint and checkpoint[0]:
                raise sqlite3.OperationalError("legacy WAL checkpoint is busy")
            if conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0].lower() != "delete":
                raise sqlite3.OperationalError("legacy journal mode is busy")
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise sqlite3.OperationalError(
                f"Cannot migrate legacy database {legacy}: {exc}. "
                "Stop old TAPL processes and retry; the legacy database was retained."
            ) from exc
        finally:
            conn.close()
        # link+unlink is a no-clobber rename on the same filesystem. The source
        # remains intact if publication fails, including a late target collision.
        os.link(legacy, target)
        try:
            legacy.unlink()
        except BaseException:
            target.unlink()
            raise
    finally:
        lock.rmdir()


class WorkflowConnection(sqlite3.Connection):
    """Connection-local owner scope; never shared between MCP calls."""

    tapl_session_id: str = ""


def bind_session(conn: sqlite3.Connection, session_id: str | None) -> None:
    owner = sessions.normalize_session_id(session_id)
    existing = connection_session_id(conn)
    if existing and existing != owner:
        raise ValueError("connection belongs to another session")
    if not isinstance(conn, WorkflowConnection):
        raise ValueError("session scope requires a TAPL database connection")
    conn.tapl_session_id = owner


def require_run_owner(conn: sqlite3.Connection, run_id: str) -> sqlite3.Row:
    run = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
    if run is None:
        raise ValueError(f"workflow run not found: {run_id}")
    if str(run["session_id"]) != connection_session_id(conn):
        raise ValueError("workflow run belongs to another session")
    return run


def connect(path: Path | str | None = None, *, session_id: str | None = None,
            existing_only: bool = False) -> sqlite3.Connection:
    owner = sessions.normalize_session_id(session_id) if session_id is not None else sessions.current_session_id()
    db_path = Path(path) if path else default_db_path()
    if existing_only:
        target = db_path.absolute().as_uri() + "?mode=rw"
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        target = db_path
    conn = sqlite3.connect(target, uri=existing_only, timeout=SQLITE_BUSY_TIMEOUT_MS / 1_000,
                           factory=WorkflowConnection)
    conn.tapl_session_id = owner
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout = {SQLITE_BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        if existing_only:
            # A Viewer discard uses existing RUN/archive tables. Opening the
            # handle must not migrate history before the transaction checks ownership.
            _check_viewer_schema(conn)
        else:
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                conn.execute("PRAGMA journal_mode = WAL")
            if not schema_current(conn):
                migrate(conn)
    except BaseException:
        conn.close()
        raise
    return conn


class ReadOnlySchemaError(sqlite3.DatabaseError):
    """A database needs initialization, migration, or a different TAPL version."""


def connect_readonly(
    path: Path | str, *, session_id: str | None = None,
) -> sqlite3.Connection:
    """Read an existing, current-schema database in one WAL-aware snapshot.

    Never initialize, migrate, change journal mode, or update metadata. SQLite
    still needs readable WAL/SHM sidecars (or permission to create them). Do not
    use immutable=1 here: another process may be committing to this database.
    Closing the connection releases the read transaction.
    """
    owner = sessions.normalize_session_id(session_id) if session_id is not None else sessions.current_session_id()
    uri = Path(path).expanduser().resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(
        uri, uri=True, timeout=SQLITE_BUSY_TIMEOUT_MS / 1_000, factory=WorkflowConnection,
    )
    conn.tapl_session_id = owner
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        conn.execute("BEGIN")
        _check_viewer_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _check_viewer_schema(conn: sqlite3.Connection) -> None:
    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
    ).fetchone()
    row = conn.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'"
    ).fetchone() if has_meta else None
    guidance = "Run `taplctl --db <database-path> init` with write access before viewing."
    if row is None:
        raise ReadOnlySchemaError(f"Database has no TAPL schema version. {guidance}")
    try:
        version = int(row["value"])
    except (TypeError, ValueError) as exc:
        raise ReadOnlySchemaError("Database schema_version is not a valid integer.") from exc
    if version < min(READONLY_SCHEMA_VERSIONS):
        raise ReadOnlySchemaError(
            f"Database schema version {version} requires migration to {SCHEMA_VERSION}. {guidance}"
        )
    if version > SCHEMA_VERSION:
        raise ReadOnlySchemaError(
            f"Database schema version {version} is newer than supported version {SCHEMA_VERSION}. "
            "Upgrade TAPL before viewing this database."
        )


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """
        INSERT INTO meta(key, value) VALUES(?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def get_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}


# Library rows need a label, never the full request and result text of every RUN.
_RECORD_RUN_COLUMNS = """id, session_id, slug, status, substr(request_summary, 1, 160) AS request_summary,
                         created_at, updated_at, archived_at"""


def active_runs(conn: sqlite3.Connection, *, brief: bool = False) -> list[dict[str, Any]]:
    """Read-only workspace inventory; mutations still require owner scope."""
    return [workflow_run_to_dict(row) for row in conn.execute(
        f"SELECT {_RECORD_RUN_COLUMNS if brief else '*'} FROM workflow_runs WHERE status = 'active' ORDER BY created_at, id"
    )]


def queued_runs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return queued split runs with their dependency readiness."""

    queued: list[dict[str, Any]] = []
    rows = conn.execute(
        """
        SELECT *
        FROM workflow_runs
        WHERE status = 'queued' AND session_id = ?
        ORDER BY created_at, split_group_id, split_position, id
        """,
        (connection_session_id(conn),),
    ).fetchall()
    if not rows:
        return queued
    dependencies_by_run: dict[str, list[sqlite3.Row]] = {}
    for dependency in conn.execute(
        """
        SELECT rd.run_id, dependency.id, dependency.split_key, dependency.status, dependency.result_summary
        FROM workflow_runs queued
        JOIN workflow_run_dependencies rd ON rd.run_id = queued.id
        JOIN workflow_runs dependency ON dependency.id = rd.dependency_run_id
        WHERE queued.status = 'queued' AND queued.session_id = ?
        ORDER BY rd.run_id, dependency.split_position, dependency.created_at, dependency.id
        """,
        (connection_session_id(conn),),
    ):
        dependencies_by_run.setdefault(dependency["run_id"], []).append(dependency)
    for row in rows:
        dependencies = dependencies_by_run.get(row["id"], [])
        data = workflow_run_to_dict(row) or {}
        data["depends_on"] = [
            dependency["split_key"] or dependency["id"] for dependency in dependencies
        ]
        data["waiting_on"] = [
            dependency["split_key"] or dependency["id"]
            for dependency in dependencies
            if dependency["status"] != "archived"
            or not str(dependency["result_summary"] or "").strip()
        ]
        data["ready"] = not data["waiting_on"]
        queued.append(data)
    return queued


def activate_next_queued_run(
    conn: sqlite3.Connection,
    *,
    preferred_group_id: str = "",
) -> sqlite3.Row | None:
    """Activate the earliest dependency-ready queued run when no run is active."""

    current = active_run(conn)
    if current is not None:
        return current
    candidate = conn.execute(
        """
        SELECT queued.*
        FROM workflow_runs queued
        WHERE queued.status = 'queued' AND queued.session_id = ?
          AND NOT EXISTS (
            SELECT 1
            FROM workflow_run_dependencies rd
            JOIN workflow_runs dependency ON dependency.id = rd.dependency_run_id
            WHERE rd.run_id = queued.id
              AND (
                dependency.status <> 'archived'
                OR TRIM(dependency.result_summary) = ''
              )
          )
        ORDER BY
          CASE WHEN ? <> '' AND queued.split_group_id = ? THEN 0 ELSE 1 END,
          queued.created_at,
          queued.split_group_id,
          queued.split_position,
          queued.id
        LIMIT 1
        """,
        (connection_session_id(conn), preferred_group_id, preferred_group_id),
    ).fetchone()
    if candidate is None:
        return None
    now = utc_now()
    conn.execute(
        """
        UPDATE workflow_runs
        SET status = 'active', updated_at = ?
        WHERE id = ? AND status = 'queued'
        """,
        (now, candidate["id"]),
    )
    return active_run(conn)


def split_active_run(
    conn: sqlite3.Connection,
    requests: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Atomically partition an empty active run into queued sibling runs."""

    request_rows = [dict(request) for request in requests]
    if len(request_rows) < 2:
        raise ValueError("split run requires at least two independent requests")
    if len(request_rows) > 20:
        raise ValueError("split run supports at most 20 independent requests")

    keys: list[str] = []
    for index, request in enumerate(request_rows):
        key = str(request.get("key") or "").strip()
        summary = str(request.get("summary") or "").strip()
        work_type = str(request.get("work_type") or "").strip()
        workflow_mode = str(request.get("workflow_mode") or "").strip()
        if not key:
            raise ValueError(f"split request {index + 1} key must not be empty")
        if len(key) > 100 or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", key) is None:
            raise ValueError(
                f"split request {index + 1} key must be an ASCII identifier up to 100 characters"
            )
        if key in keys:
            raise ValueError(f"duplicate split request key: {key}")
        if not summary:
            raise ValueError(f"split request {key} summary must not be empty")
        if work_type not in WORK_TYPES:
            raise ValueError(f"invalid work_type for {key}: {work_type}")
        if workflow_mode not in WORKFLOW_MODES:
            raise ValueError(f"invalid workflow_mode for {key}: {workflow_mode}")
        dependencies = request.get("depends_on") or []
        if not isinstance(dependencies, list) or any(
            not isinstance(dependency, str) or not dependency.strip()
            for dependency in dependencies
        ):
            raise ValueError(f"split request {key} depends_on must contain non-empty keys")
        normalized_dependencies = list(dict.fromkeys(dependency.strip() for dependency in dependencies))
        unknown_or_later = [dependency for dependency in normalized_dependencies if dependency not in keys]
        if unknown_or_later:
            raise ValueError(
                f"split request {key} dependencies must reference earlier requests: "
                f"{', '.join(unknown_or_later)}"
            )
        request["key"] = key
        request["summary"] = summary
        request["work_type"] = work_type
        request["workflow_mode"] = workflow_mode
        request["depends_on"] = normalized_dependencies
        keys.append(key)

    _begin_immediate(conn)
    try:
        run = active_run(conn)
        if run is None:
            raise ValueError("no active workflow run to split")
        if str(run["split_group_id"] or "").strip():
            raise ValueError("active workflow run was already split")
        item_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM items WHERE run_id = ?",
                (run["id"],),
            ).fetchone()[0]
        )
        approval_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM approvals WHERE run_id = ?",
                (run["id"],),
            ).fetchone()[0]
        )
        if item_count or approval_count or str(run["result_summary"] or "").strip():
            raise ValueError(
                "active workflow run must be split before plans, tasks, approvals, or results exist"
            )

        inherit_hold = execution_evidence.is_held(conn, run)
        if inherit_hold:
            execution_evidence.mark_hold(conn, run)
        group_id = str(uuid.uuid4())
        now = utc_now()
        first = request_rows[0]
        conn.execute(
            """
            UPDATE workflow_runs
            SET slug = ?, request_summary = ?, work_type = ?, workflow_mode = ?,
                record_mode = ?, split_group_id = ?, split_key = ?, split_position = 0,
                updated_at = ?
            WHERE id = ?
            """,
            (
                first["key"],
                first["summary"],
                first["work_type"],
                first["workflow_mode"],
                derive_record_mode(first["work_type"], first["workflow_mode"]),
                group_id,
                first["key"],
                now,
                run["id"],
            ),
        )
        run_ids = {first["key"]: str(run["id"])}
        for position, request in enumerate(request_rows[1:], start=1):
            run_id = str(uuid.uuid4())
            run_ids[request["key"]] = run_id
            conn.execute(
                """
                INSERT INTO workflow_runs(
                  id, session_id, slug, status, request_summary, work_type, workflow_mode, record_mode,
                  split_group_id, split_key, split_position, created_at, updated_at
                )
                VALUES(?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    connection_session_id(conn),
                    request["key"],
                    request["summary"],
                    request["work_type"],
                    request["workflow_mode"],
                    derive_record_mode(request["work_type"], request["workflow_mode"]),
                    group_id,
                    request["key"],
                    position,
                    now,
                    now,
                ),
            )
        if first["work_type"] in execution_evidence.HELD_WORK_TYPES:
            execution_evidence.mark_hold(conn, run)
        if inherit_hold:
            for child_id in list(run_ids.values())[1:]:
                execution_evidence.mark_hold(conn, require_run_owner(conn, child_id))
        for request in request_rows:
            conn.executemany(
                """
                INSERT INTO workflow_run_dependencies(run_id, dependency_run_id)
                VALUES(?, ?)
                """,
                [
                    (run_ids[request["key"]], run_ids[dependency])
                    for dependency in request["depends_on"]
                ],
            )
        conn.commit()
        return {
            "split_group_id": group_id,
            "active_run": workflow_run_to_dict(active_run(conn)),
            "queued_runs": [
                queued
                for queued in queued_runs(conn)
                if queued.get("split_group_id") == group_id
            ],
        }
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def ensure_active_run(
    conn: sqlite3.Connection,
    *,
    slug: str = "active",
    request_summary: str = DEFAULT_REQUEST_SUMMARY,
    work_type: str = DEFAULT_WORK_TYPE,
    workflow_mode: str = DEFAULT_WORKFLOW_MODE,
) -> sqlite3.Row:
    # Queue activation and fresh creation must share one writer lock: two
    # reconnects for the same owner must not activate/create competing runs.
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    try:
        run = _ensure_active_run(
            conn, slug=slug, request_summary=request_summary,
            work_type=work_type, workflow_mode=workflow_mode,
        )
        if owns_transaction:
            conn.commit()
        return run
    except BaseException:
        if owns_transaction:
            conn.rollback()
        raise


def _ensure_active_run(
    conn: sqlite3.Connection,
    *,
    slug: str,
    request_summary: str,
    work_type: str,
    workflow_mode: str,
) -> sqlite3.Row:
    if work_type not in WORK_TYPES:
        raise ValueError(f"invalid work_type: {work_type}")
    if workflow_mode not in WORKFLOW_MODES:
        raise ValueError(f"invalid workflow_mode: {workflow_mode}")
    record_mode = derive_record_mode(work_type, workflow_mode)
    existing = active_run(conn)
    if existing:
        if request_summary and not existing["request_summary"]:
            conn.execute(
                "UPDATE workflow_runs SET request_summary = ?, updated_at = ? WHERE id = ?",
                (request_summary, utc_now(), existing["id"]),
            )
            return active_run(conn)  # type: ignore[return-value]
        return existing

    queued = activate_next_queued_run(conn)
    if queued is not None:
        return queued

    now = utc_now()
    run_id = str(uuid.uuid4())
    try:
        conn.execute(
            """
            INSERT INTO workflow_runs(
              id, session_id, slug, status, request_summary, work_type, workflow_mode, record_mode,
              created_at, updated_at
            )
            VALUES(?, ?, ?, 'active', ?, ?, ?, ?, ?, ?)
            """,
            (run_id, connection_session_id(conn), slug, request_summary, work_type, workflow_mode, record_mode, now, now),
        )
    except sqlite3.IntegrityError:
        existing = active_run(conn)
        if existing:
            return existing
        raise
    return require_run_owner(conn, run_id)


def update_active_run_summary(
    conn: sqlite3.Connection,
    *,
    request_summary: str | None = None,
    result_summary: str | None = None,
    work_type: str | None = None,
    workflow_mode: str | None = None,
    commit: bool = True,
) -> sqlite3.Row:
    run = active_run(conn)
    if not run:
        raise ValueError("no active workflow run to update")
    if result_summary is not None:
        execution_state = active_execution_state(conn, run_id=str(run["id"]))
        if execution_state["active_batches"]:
            raise ValueError(
                "cannot finish workflow run while an execution batch is active; "
                "settle every execution or recover/cancel the batch first"
            )
    if work_type is not None and work_type not in WORK_TYPES:
        raise ValueError(f"invalid work_type: {work_type}")
    if workflow_mode is not None and workflow_mode not in WORKFLOW_MODES:
        raise ValueError(f"invalid workflow_mode: {workflow_mode}")

    if work_type is not None and (work_type in execution_evidence.HELD_WORK_TYPES or execution_evidence.is_held(conn, run)):
        entering_hold = work_type in execution_evidence.HELD_WORK_TYPES and run["work_type"] not in execution_evidence.HELD_WORK_TYPES
        execution_evidence.mark_hold(conn, run, renew=entering_hold)

    updates: list[str] = []
    params: list[Any] = []
    if request_summary is not None:
        updates.append("request_summary = ?")
        params.append(request_summary.strip())
    if result_summary is not None:
        updates.append("result_summary = ?")
        params.append(result_summary.strip())
    if work_type is not None:
        updates.append("work_type = ?")
        params.append(work_type)
    if workflow_mode is not None:
        updates.append("workflow_mode = ?")
        params.append(workflow_mode)
    if work_type is not None or workflow_mode is not None:
        next_work_type = work_type or str(run["work_type"])
        next_workflow_mode = workflow_mode or str(run["workflow_mode"])
        updates.append("record_mode = ?")
        record_mode = derive_record_mode(next_work_type, next_workflow_mode)
        # Applying a plan is a one-way promotion, even if a later question is read-only.
        if record_mode == "lightweight" and conn.execute(
            "SELECT 1 FROM items WHERE run_id=? AND kind='plan' LIMIT 1", (run["id"],),
        ).fetchone():
            record_mode = "planned"
        params.append(record_mode)
    if not updates:
        return run

    updates.append("updated_at = ?")
    params.append(utc_now())
    params.append(run["id"])
    conn.execute(
        f"UPDATE workflow_runs SET {', '.join(updates)} WHERE id = ?",
        tuple(params),
    )
    if run["request_summary"] == DEFAULT_REQUEST_SUMMARY:
        # Even a classification matching the defaults is an explicit workflow update.
        exclude_direct_reply(conn)
    if commit:
        conn.commit()
    return active_run(conn)  # type: ignore[return-value]


def upsert_item(
    conn: sqlite3.Connection,
    *,
    kind: str,
    stable_id: str,
    title: str,
    body: str = "",
    raw_text: str = "",
    custom_fields: dict[str, Any] | None = None,
    status: str | None = None,
    source: str | None = None,
    run_id: str | None = None,
    archived: bool = False,
    commit: bool = True,
) -> sqlite3.Row:
    run = require_run_owner(conn, run_id) if run_id else ensure_active_run(conn)
    existing = conn.execute(
        "SELECT custom_fields_json FROM items WHERE run_id = ? AND kind = ? AND stable_id = ?",
        (run["id"], kind, stable_id),
    ).fetchone()
    merged_custom_fields = merge_custom_fields(
        existing["custom_fields_json"] if existing is not None else None,
        custom_fields,
    )
    now = utc_now()
    conn.execute(
        """
        INSERT INTO items(
          run_id, stable_id, kind, title, body, raw_text, custom_fields_json,
          status, source, archived, created_at, updated_at
        )
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(run_id, kind, stable_id) DO UPDATE SET
          title = excluded.title,
          body = excluded.body,
          raw_text = excluded.raw_text,
          custom_fields_json = excluded.custom_fields_json,
          status = excluded.status,
          source = excluded.source,
          archived = excluded.archived,
          updated_at = excluded.updated_at
        """,
        (
            run["id"],
            stable_id,
            kind,
            title,
            body,
            raw_text,
            serialize_custom_fields(merged_custom_fields),
            status,
            source,
            1 if archived else 0,
            now,
            now,
        ),
    )
    item = conn.execute(
        "SELECT * FROM items WHERE run_id = ? AND kind = ? AND stable_id = ?",
        (run["id"], kind, stable_id),
    ).fetchone()
    refresh_item_fts(conn, item)
    if commit:
        conn.commit()
    return item


def get_active_task(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    run = active_run(conn)
    if not run:
        return None
    return conn.execute(
        """
        SELECT
          i.*,
          t.spec_id,
          t.goal,
          t.action,
          t.verification,
          t.result,
          t.blocker,
          t.next_action,
          t.execution_mode,
          t.executor_kind,
          t.parallel_group,
          t.owned_paths_json
        FROM items i
        LEFT JOIN tasks t ON t.item_id = i.id
        WHERE i.run_id = ? AND i.kind = 'task' AND i.stable_id = ?
        LIMIT 1
        """,
        (run["id"], task_id),
    ).fetchone()


def get_active_plan(conn: sqlite3.Connection, plan_id: str) -> sqlite3.Row | None:
    run = active_run(conn)
    if not run:
        return None
    return conn.execute(
        """
        SELECT
          i.*,
          p.plan_id,
          p.summary,
          p.objective,
          p.requirements_trace,
          p.selected_approach,
          p.affected_files,
          p.execution_order,
          p.risks,
          p.validation,
          p.approval_needs,
          p.notes
        FROM items i
        LEFT JOIN plans p ON p.item_id = i.id
        WHERE i.run_id = ? AND i.kind = 'plan' AND i.stable_id = ?
        LIMIT 1
        """,
        (run["id"], plan_id),
    ).fetchone()


def render_markdown_sections(fields: Iterable[tuple[str, str]]) -> str:
    parts = []
    for label, value in fields:
        text = str(value or "").strip()
        if text:
            parts.append(f"### {label}\n{text}")
    return "\n\n".join(parts)


def parse_custom_fields(value: Any) -> dict[str, Any]:
    if value is None or value == "":
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid custom_fields JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("custom_fields must be a JSON object")

    normalized: dict[str, Any] = {}
    for key, field_value in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("custom_fields keys must be non-empty strings")
        normalized[key] = field_value
    try:
        json.dumps(normalized, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"custom_fields contains a non-JSON value: {exc}") from exc
    return normalized


def merge_custom_fields(existing: Any, patch: Any) -> dict[str, Any]:
    current = parse_custom_fields(existing)
    if patch is None:
        return current
    for key, value in parse_custom_fields(patch).items():
        if value is None:
            current.pop(key, None)
        else:
            current[key] = value
    return current


def serialize_custom_fields(value: Any) -> str:
    return json.dumps(
        parse_custom_fields(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def parse_owned_paths(value: Any) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid owned_paths JSON: {exc}") from exc
    if not isinstance(value, list) or any(
        not isinstance(path, str) or not path.strip() for path in value
    ):
        raise ValueError("owned_paths must be an array of non-empty strings")
    return value


def serialize_owned_paths(value: Any) -> str:
    return json.dumps(
        parse_owned_paths(value),
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def render_plan_body(
    *,
    summary: str = "",
    objective: str = "",
    requirements_trace: str = "",
    selected_approach: str = "",
    affected_files: str = "",
    execution_order: str = "",
    risks: str = "",
    validation: str = "",
    approval_needs: str = "",
    notes: str = "",
) -> str:
    values = {
        "summary": summary,
        "objective": objective,
        "requirements_trace": requirements_trace,
        "selected_approach": selected_approach,
        "affected_files": affected_files,
        "execution_order": execution_order,
        "risks": risks,
        "validation": validation,
        "approval_needs": approval_needs,
        "notes": notes,
    }
    return render_markdown_sections((label, values[key]) for label, key in markdown_body_fields("plan"))


def render_task_body(
    *,
    goal: str = "",
    action: str = "",
    verification: str = "",
    result: str = "",
    blocker: str = "",
    next_action: str = "",
) -> str:
    values = {
        "goal": goal,
        "action": action,
        "verification": verification,
        "result": result,
        "blocker": blocker,
        "next_action": next_action,
    }
    return render_markdown_sections((label, values[key]) for label, key in markdown_body_fields("task"))


def upsert_plan(
    conn: sqlite3.Connection,
    *,
    commit: bool = True,
    plan_id: str,
    title: str,
    status: str,
    summary: str = "",
    objective: str = "",
    requirements_trace: str = "",
    selected_approach: str = "",
    affected_files: str = "",
    execution_order: str = "",
    risks: str = "",
    validation: str = "",
    approval_needs: str = "",
    notes: str = "",
    custom_fields: dict[str, Any] | None = None,
    raw_text: str = "",
    source: str | None = None,
    run_id: str | None = None,
    archived: bool = False,
) -> sqlite3.Row:
    body = render_plan_body(
        summary=summary,
        objective=objective,
        requirements_trace=requirements_trace,
        selected_approach=selected_approach,
        affected_files=affected_files,
        execution_order=execution_order,
        risks=risks,
        validation=validation,
        approval_needs=approval_needs,
        notes=notes,
    )
    item = upsert_item(
        conn,
        kind="plan",
        stable_id=plan_id,
        title=title,
        body=body,
        raw_text=raw_text,
        custom_fields=custom_fields,
        status=status,
        source=source,
        run_id=run_id,
        archived=archived,
        commit=False,
    )
    conn.execute(
        """
        INSERT INTO plans(
          item_id,
          plan_id,
          summary,
          objective,
          requirements_trace,
          selected_approach,
          affected_files,
          execution_order,
          risks,
          validation,
          approval_needs,
          notes
        )
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(item_id) DO UPDATE SET
          plan_id = excluded.plan_id,
          summary = excluded.summary,
          objective = excluded.objective,
          requirements_trace = excluded.requirements_trace,
          selected_approach = excluded.selected_approach,
          affected_files = excluded.affected_files,
          execution_order = excluded.execution_order,
          risks = excluded.risks,
          validation = excluded.validation,
          approval_needs = excluded.approval_needs,
          notes = excluded.notes
        """,
        (
            item["id"],
            plan_id,
            summary,
            objective,
            requirements_trace,
            selected_approach,
            affected_files,
            execution_order,
            risks,
            validation,
            approval_needs,
            notes,
        ),
    )
    conn.execute(
        "UPDATE workflow_runs SET record_mode = 'planned', updated_at = ? WHERE id = ?",
        (utc_now(), item["run_id"]),
    )
    if commit:
        conn.commit()
    return item


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """Own the writer lock or isolate a nested workflow change from its caller."""
    if not conn.in_transaction:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            yield
        return

    conn.execute("SAVEPOINT workflow_change")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK TO workflow_change")
        raise
    finally:
        conn.execute("RELEASE workflow_change")


def upsert_task(
    conn: sqlite3.Connection,
    *,
    task_id: str,
    title: str,
    status: str,
    spec_id: str = "",
    goal: str = "",
    action: str = "",
    verification: str = "",
    result: str = "",
    blocker: str = "",
    next_action: str = "",
    custom_fields: dict[str, Any] | None = None,
    execution_mode: str | None = None,
    executor_kind: str | None = None,
    parallel_group: str | None = None,
    owned_paths: Iterable[str] | None = None,
    depends_on: Iterable[str] | None = None,
) -> sqlite3.Row:
    with write_transaction(conn):
        if status not in TASK_STATUSES:
            raise ValueError(f"invalid task status: {status}")

        existing_task = get_active_task(conn, task_id)
        resolved_execution_mode = (
            execution_mode
            if execution_mode is not None
            else (existing_task["execution_mode"] if existing_task is not None else "sequential")
        )
        resolved_executor_kind = (
            executor_kind
            if executor_kind is not None
            else (existing_task["executor_kind"] if existing_task is not None else "main")
        )
        resolved_parallel_group = (
            parallel_group
            if parallel_group is not None
            else (existing_task["parallel_group"] if existing_task is not None else "")
        )
        resolved_owned_paths = (
            parse_owned_paths(list(owned_paths))
            if owned_paths is not None
            else parse_owned_paths(
                existing_task["owned_paths_json"] if existing_task is not None else []
            )
        )
        if resolved_execution_mode not in EXECUTION_MODES:
            raise ValueError(f"invalid execution_mode: {resolved_execution_mode}")
        if resolved_executor_kind not in EXECUTOR_KINDS:
            raise ValueError(f"invalid executor_kind: {resolved_executor_kind}")
        if resolved_execution_mode == "parallel" and not str(resolved_parallel_group).strip():
            raise ValueError("parallel tasks require a non-empty parallel_group")

        body = render_task_body(
            goal=goal,
            action=action,
            verification=verification,
            result=result,
            blocker=blocker,
            next_action=next_action,
        )
        item = upsert_item(
            conn,
            kind="task",
            stable_id=task_id,
            title=title,
            body=body,
            custom_fields=custom_fields,
            status=status,
            commit=False,
        )
        conn.execute(
            """
            INSERT INTO tasks(
              item_id, task_id, spec_id, goal, action, verification, result, blocker, next_action,
              execution_mode, executor_kind, parallel_group, owned_paths_json
            )
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
              spec_id = excluded.spec_id,
              goal = excluded.goal,
              action = excluded.action,
              verification = excluded.verification,
              result = excluded.result,
              blocker = excluded.blocker,
              next_action = excluded.next_action,
              execution_mode = excluded.execution_mode,
              executor_kind = excluded.executor_kind,
              parallel_group = excluded.parallel_group,
              owned_paths_json = excluded.owned_paths_json
            """,
            (
                item["id"],
                task_id,
                spec_id,
                goal,
                action,
                verification,
                result,
                blocker,
                next_action,
                resolved_execution_mode,
                resolved_executor_kind,
                str(resolved_parallel_group),
                serialize_owned_paths(resolved_owned_paths),
            ),
        )
        update_task_timing(conn, int(item["id"]), existing_task["status"] if existing_task else None, status)
        if depends_on is not None:
            _replace_task_dependencies(conn, task_id, depends_on)
        return item


def task_execution_timing(conn: sqlite3.Connection, item_id: int, *, as_of: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM task_timing WHERE task_item_id = ?", (item_id,)).fetchone()
    return _execution_timing(row, as_of=as_of)


def _execution_timing(row: sqlite3.Row | None, *, as_of: str) -> dict[str, Any] | None:
    if row is None:
        return None
    running_since = row["running_since"]
    elapsed = float(row["elapsed_seconds"]) + (
        _elapsed_seconds(str(running_since), as_of) if running_since else 0.0
    )
    return {
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "elapsed_seconds": elapsed,
        "running_since": running_since,
        "as_of": as_of,
    }


def update_task_timing(
    conn: sqlite3.Connection, item_id: int, previous_status: str | None,
    status: str, *, now: str | None = None,
) -> None:
    """Account only for transitions into or out of active execution."""
    if previous_status == status:
        return
    now = now or utc_now()
    timing = conn.execute(
        "SELECT * FROM task_timing WHERE task_item_id = ?", (item_id,)
    ).fetchone()
    if status == "In Progress":
        if timing is None:
            conn.execute(
                "INSERT INTO task_timing(task_item_id, started_at, running_since) VALUES(?, ?, ?)",
                (item_id, now, now),
            )
        else:
            conn.execute(
                "UPDATE task_timing SET running_since = ?, finished_at = NULL WHERE task_item_id = ?",
                (now, item_id),
            )
    elif previous_status == "In Progress" and timing is not None:
        stop_task_timing(conn, item_id, now=now)


def stop_task_timing(conn: sqlite3.Connection, item_id: int, *, now: str) -> None:
    timing = conn.execute("SELECT * FROM task_timing WHERE task_item_id = ?", (item_id,)).fetchone()
    if timing is None or not timing["running_since"]:
        return
    elapsed = float(timing["elapsed_seconds"]) + _elapsed_seconds(str(timing["running_since"]), now)
    conn.execute(
        "UPDATE task_timing SET elapsed_seconds = ?, running_since = NULL, finished_at = ? WHERE task_item_id = ?",
        (elapsed, now, item_id),
    )


def _begin_immediate(conn: sqlite3.Connection) -> None:
    if conn.in_transaction:
        raise RuntimeError("cannot start an atomic workflow operation inside an open transaction")
    conn.execute("BEGIN IMMEDIATE")


def get_task_dependencies(conn: sqlite3.Connection, task_id: str) -> list[str]:
    run = active_run(conn)
    if not run:
        raise ValueError("no active workflow run")
    task = conn.execute(
        """
        SELECT i.id
        FROM items i
        JOIN tasks t ON t.item_id = i.id
        WHERE i.run_id = ? AND i.kind = 'task' AND i.stable_id = ?
        """,
        (run["id"], task_id),
    ).fetchone()
    if task is None:
        raise ValueError(f"unknown task in active run: {task_id}")
    return [
        row["stable_id"]
        for row in conn.execute(
            """
            SELECT dependency.stable_id
            FROM task_dependencies td
            JOIN items dependency ON dependency.id = td.dependency_item_id
            WHERE td.task_item_id = ?
            ORDER BY dependency.stable_id
            """,
            (task["id"],),
        )
    ]


def replace_task_dependencies(
    conn: sqlite3.Connection,
    task_id: str,
    dependency_task_ids: Iterable[str],
) -> list[str]:
    with write_transaction(conn):
        _replace_task_dependencies(conn, task_id, dependency_task_ids)
        return get_task_dependencies(conn, task_id)


def _replace_task_dependencies(
    conn: sqlite3.Connection, task_id: str, dependency_task_ids: Iterable[str],
) -> None:
    dependencies = list(dict.fromkeys(str(value).strip() for value in dependency_task_ids))
    if any(not dependency for dependency in dependencies):
        raise ValueError("dependency task ids must be non-empty")
    if task_id in dependencies:
        raise ValueError(f"task cannot depend on itself: {task_id}")

    run = active_run(conn)
    if not run:
        raise ValueError("no active workflow run")
    task = conn.execute(
        """
        SELECT i.id
        FROM items i
        JOIN tasks t ON t.item_id = i.id
        WHERE i.run_id = ? AND i.kind = 'task' AND i.stable_id = ?
        """,
        (run["id"], task_id),
    ).fetchone()
    if task is None:
        raise ValueError(f"unknown task in active run: {task_id}")

    dependency_rows: dict[str, sqlite3.Row] = {}
    if dependencies:
        placeholders = ", ".join("?" for _ in dependencies)
        rows = conn.execute(
            f"""
            SELECT i.id, i.stable_id
            FROM items i
            JOIN tasks t ON t.item_id = i.id
            WHERE i.run_id = ?
              AND i.kind = 'task'
              AND i.stable_id IN ({placeholders})
            """,
            (run["id"], *dependencies),
        ).fetchall()
        dependency_rows = {row["stable_id"]: row for row in rows}
        unknown = [dependency for dependency in dependencies if dependency not in dependency_rows]
        if unknown:
            raise ValueError(f"unknown dependency task(s) in active run: {', '.join(unknown)}")

    conn.execute("DELETE FROM task_dependencies WHERE task_item_id = ?", (task["id"],))
    conn.executemany(
        """
        INSERT INTO task_dependencies(task_item_id, dependency_item_id)
        VALUES(?, ?)
        """,
        [(task["id"], dependency_rows[dependency]["id"]) for dependency in dependencies],
    )
    cycle = conn.execute(
        """
        WITH RECURSIVE reachable(item_id) AS (
          SELECT dependency_item_id
          FROM task_dependencies
          WHERE task_item_id = ?
          UNION
          SELECT td.dependency_item_id
          FROM task_dependencies td
          JOIN reachable r ON td.task_item_id = r.item_id
        )
        SELECT 1 FROM reachable WHERE item_id = ? LIMIT 1
        """,
        (task["id"], task["id"]),
    ).fetchone()
    if cycle is not None:
        raise ValueError(f"dependency cycle detected for task: {task_id}")


def execution_batch_payload(conn: sqlite3.Connection, batch_id: str) -> dict[str, Any] | None:
    batch = conn.execute(
        "SELECT * FROM execution_batches WHERE id = ?",
        (batch_id,),
    ).fetchone()
    if batch is None:
        return None
    executions: list[dict[str, Any]] = []
    for row in conn.execute(
        """
        SELECT
          te.id AS execution_id,
          te.batch_id,
          te.state AS execution_state,
          te.executor_ref,
          te.model,
          te.reasoning_effort,
          te.result AS execution_result,
          te.error AS execution_error,
          te.started_at,
          te.finished_at,
          i.id AS task_item_id,
          i.stable_id AS task_id,
          i.title,
          i.status AS task_status,
          t.spec_id,
          t.goal,
          t.action,
          t.verification,
          t.execution_mode,
          t.executor_kind,
          t.parallel_group,
          t.owned_paths_json,
          i.custom_fields_json
        FROM task_executions te
        JOIN tasks t ON t.item_id = te.task_item_id
        JOIN items i ON i.id = t.item_id
        WHERE te.batch_id = ?
        ORDER BY i.stable_id
        """,
        (batch_id,),
    ):
        executions.append(row_to_dict(row))
    batch_data = row_to_dict(batch)
    batch_data["batch_id"] = batch_data["id"]
    return {"batch": batch_data, "executions": executions}


def dispatch_tasks(
    conn: sqlite3.Connection,
    task_ids: Iterable[str],
    *,
    batch_id: str | None = None,
    failure_policy: str = DEFAULT_FAILURE_POLICY,
    execution_metadata: dict[str, dict[str, Any]] | None = None,
    allowed_models: dict[str, list[str]],
) -> dict[str, Any]:
    requested_task_ids = [str(task_id).strip() for task_id in task_ids]
    if len(requested_task_ids) < 2:
        raise ValueError("parallel dispatch requires at least two tasks")
    if any(not task_id for task_id in requested_task_ids):
        raise ValueError("task ids must be non-empty")
    if len(set(requested_task_ids)) != len(requested_task_ids):
        raise ValueError("parallel dispatch task ids must be unique")
    if batch_id is not None and not batch_id.strip():
        raise ValueError("batch_id must be non-empty")
    if not failure_policy.strip():
        raise ValueError("failure_policy must be non-empty")
    metadata = execution_metadata or {}
    if not isinstance(metadata, dict) or any(
        not isinstance(task_metadata, dict) for task_metadata in metadata.values()
    ):
        raise ValueError("execution_metadata must map task ids to JSON objects")

    resolved_batch_id = batch_id.strip() if batch_id is not None else str(uuid.uuid4())
    _begin_immediate(conn)
    try:
        run = active_run(conn)
        if not run:
            raise ValueError("no active workflow run")

        existing_batch = execution_batch_payload(conn, resolved_batch_id)
        if existing_batch is not None:
            approval = execution_evidence.require_approval(conn, run)
            if existing_batch["batch"]["run_id"] != run["id"]:
                raise ValueError(f"batch_id belongs to another workflow run: {resolved_batch_id}")
            if existing_batch["batch"]["approval_id"] != approval["id"]:
                raise ValueError("The batch belongs to an earlier execution approval.")
            existing_task_ids = {
                execution["task_id"] for execution in existing_batch["executions"]
            }
            if existing_task_ids != set(requested_task_ids):
                raise ValueError(
                    f"batch_id was already used for a different task set: {resolved_batch_id}"
                )
            if existing_batch["batch"]["state"] != "active":
                raise ValueError("This batch is no longer active. Use a new batch_id after recovery.")
            saved = {row["task_id"]: row for row in existing_batch["executions"]}
            validate_selection(requested_task_ids, saved, allowed_models)
            if metadata:
                validate_selection(requested_task_ids, metadata, allowed_models)
                if any(metadata[key].get(field, "") != saved[key][field]
                       for key in requested_task_ids for field in ("model", "reasoning_effort")):
                    raise ValueError("batch_id was already used with a different model selection")
            conn.commit()
            return existing_batch

        approval = execution_evidence.require_approval(conn, run)
        validate_selection(requested_task_ids, metadata, allowed_models)
        state = status_payload(conn, decision_only=True)
        by_id = {task["stable_id"]: task for task in state["tasks"]}
        unknown = [key for key in requested_task_ids if key not in by_id]
        if unknown:
            raise ValueError(f"unknown task(s) in active run: {', '.join(unknown)}")
        ordered_rows = [by_id[key] for key in requested_task_ids]
        issue = workflow_rules.batch_issue(state, ordered_rows)
        if issue:
            raise ValueError(issue)
        parallel_group = ordered_rows[0]["parallel_group"].strip()

        now = utc_now()
        conn.execute(
            """
            INSERT INTO execution_batches(
              id, run_id, parallel_group, state, failure_policy, approval_id, created_at
            )
            VALUES(?, ?, ?, 'active', ?, ?, ?)
            """,
            (
                resolved_batch_id,
                run["id"],
                parallel_group,
                failure_policy,
                approval["id"],
                now,
            ),
        )
        for row in ordered_rows:
            task_metadata = metadata.get(row["stable_id"], {})
            custom_fields, custom_fields_changed = _dispatch_custom_fields_patch(
                row["custom_fields"], task_metadata
            )
            if custom_fields_changed:
                updated = conn.execute(
                    """
                    UPDATE items
                    SET status = 'In Progress', custom_fields_json = ?, updated_at = ?
                    WHERE id = ? AND status = 'Pending'
                    """,
                    (serialize_custom_fields(custom_fields), now, row["id"]),
                )
            else:
                updated = conn.execute(
                    """
                    UPDATE items
                    SET status = 'In Progress', updated_at = ?
                    WHERE id = ? AND status = 'Pending'
                    """,
                    (now, row["id"]),
                )
            if updated.rowcount != 1:
                raise RuntimeError(f"task status changed during dispatch: {row['stable_id']}")
            update_task_timing(conn, int(row["id"]), "Pending", "In Progress", now=now)
            if custom_fields_changed:
                refreshed_item = conn.execute(
                    "SELECT * FROM items WHERE id = ?",
                    (row["id"],),
                ).fetchone()
                refresh_item_fts(conn, refreshed_item)
            conn.execute(
                """
                INSERT INTO task_executions(
                  id, batch_id, task_item_id, state, executor_ref, model,
                  reasoning_effort, started_at
                )
                VALUES(?, ?, ?, 'dispatched', ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    resolved_batch_id,
                    row["id"],
                    str(task_metadata.get("executor_ref") or ""),
                    str(task_metadata.get("model") or ""),
                    str(task_metadata.get("reasoning_effort") or ""),
                    now,
                ),
            )
        conn.execute(
            "UPDATE workflow_runs SET updated_at = ? WHERE id = ?",
            (now, run["id"]),
        )
        payload = execution_batch_payload(conn, resolved_batch_id)
        conn.commit()
        return payload  # type: ignore[return-value]
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def _recompute_execution_batch(
    conn: sqlite3.Connection,
    batch_id: str,
    *,
    now: str,
) -> str:
    states = [
        row["state"]
        for row in conn.execute(
            "SELECT state FROM task_executions WHERE batch_id = ?",
            (batch_id,),
        )
    ]
    if any(state in ACTIVE_EXECUTION_STATES for state in states):
        batch_state = "active"
        finished_at = None
    elif any(state == "blocked" for state in states):
        batch_state = "blocked"
        finished_at = now
    elif any(state == "cancelled" for state in states):
        batch_state = "cancelled"
        finished_at = now
    else:
        batch_state = "completed"
        finished_at = now
    conn.execute(
        "UPDATE execution_batches SET state = ?, finished_at = ? WHERE id = ?",
        (batch_state, finished_at, batch_id),
    )
    return batch_state


def settle_task_execution(
    conn: sqlite3.Connection,
    execution_id: str,
    *,
    task_status: str,
    task_id: str | None = None,
    verification: str | None = None,
    result: str | None = None,
    blocker: str | None = None,
    next_action: str | None = None,
    error: str = "",
    checks: list[dict] | None = None,
    custom_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if task_status not in TERMINAL_TASK_STATUSES:
        raise ValueError(
            "parallel execution settlement status must be Completed, Blocked, or Skipped"
        )
    execution_state = task_status.lower()
    _begin_immediate(conn)
    try:
        row = conn.execute(
            """
            SELECT
              te.id AS execution_id,
              te.batch_id,
              te.state AS execution_state,
              te.task_item_id,
              b.run_id,
              i.status AS task_status,
              i.stable_id AS task_id,
              i.custom_fields_json,
              t.goal,
              t.action,
              t.verification,
              t.result,
              t.blocker,
              t.next_action
            FROM task_executions te
            JOIN execution_batches b ON b.id = te.batch_id
            JOIN tasks t ON t.item_id = te.task_item_id
            JOIN items i ON i.id = t.item_id
            WHERE te.id = ?
            """,
            (execution_id,),
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown execution_id: {execution_id}")
        run = active_run(conn)
        if run is None or row["run_id"] != run["id"]:
            raise ValueError("execution does not belong to the active workflow run")
        if task_id is not None and row["task_id"] != task_id:
            raise ValueError(
                f"execution_id belongs to {row['task_id']}, not expected task {task_id}"
            )
        if row["execution_state"] not in ACTIVE_EXECUTION_STATES:
            raise ValueError(
                f"execution is no longer active: {execution_id}={row['execution_state']}"
            )
        if row["task_status"] != "In Progress":
            raise ValueError(
                f"execution task is not In Progress: {row['task_id']}={row['task_status']}"
            )

        workflow_rules.require_settlement(task_status, verification=verification, result=result,
                                          blocker=blocker, next_action=next_action)
        if task_status == "Completed":
            execution_evidence.require_active_execution(conn, task_id=row["task_id"])
        eligible_block = bool(
            task_status == "Blocked" and checks
            and execution_evidence.can_record_blocked_checks(conn, row["task_id"])
        )
        resolved_verification = row["verification"] if verification is None else verification
        resolved_result = row["result"] if result is None else result
        resolved_blocker = row["blocker"] if blocker is None else blocker
        resolved_next_action = row["next_action"] if next_action is None else next_action
        resolved_custom_fields = merge_custom_fields(
            row["custom_fields_json"],
            custom_fields,
        )
        if custom_fields and "SubAgent Model" in custom_fields:
            current = parse_custom_fields(row["custom_fields_json"]).get("SubAgent Model")
            if custom_fields["SubAgent Model"] != current:
                raise ValueError("SubAgent Model is bound to the dispatched execution.")
        if task_status in ("Completed", "Skipped") and blocker is None:
            resolved_blocker = ""
        if task_status == "Completed" and next_action is None:
            resolved_next_action = ""
        now = utc_now()
        execution_update = conn.execute(
            """
            UPDATE task_executions
            SET state = ?, result = ?, error = ?, finished_at = ?
            WHERE id = ? AND state IN ('dispatched', 'running')
            """,
            (execution_state, resolved_result, error, now, execution_id),
        )
        if execution_update.rowcount != 1:
            raise RuntimeError(f"execution changed during settlement: {execution_id}")
        conn.execute(
            """
            UPDATE tasks
            SET verification = ?, result = ?, blocker = ?, next_action = ?
            WHERE item_id = ?
            """,
            (
                resolved_verification,
                resolved_result,
                resolved_blocker,
                resolved_next_action,
                row["task_item_id"],
            ),
        )
        body = render_task_body(
            goal=row["goal"],
            action=row["action"],
            verification=resolved_verification,
            result=resolved_result,
            blocker=resolved_blocker,
            next_action=resolved_next_action,
        )
        task_update = conn.execute(
            """
            UPDATE items
            SET status = ?, body = ?, custom_fields_json = ?, updated_at = ?
            WHERE id = ? AND status = 'In Progress'
            """,
            (
                task_status,
                body,
                serialize_custom_fields(resolved_custom_fields),
                now,
                row["task_item_id"],
            ),
        )
        if task_update.rowcount != 1:
            raise RuntimeError(f"task changed during settlement: {row['task_id']}")
        update_task_timing(conn, int(row["task_item_id"]), "In Progress", task_status, now=now)
        refreshed_item = conn.execute(
            "SELECT * FROM items WHERE id = ?",
            (row["task_item_id"],),
        ).fetchone()
        refresh_item_fts(conn, refreshed_item)
        if checks:
            requirements.task_data(conn, row["task_item_id"], "", "", None, None, checks, task_status,
                                   eligible_block=eligible_block)
        _recompute_execution_batch(conn, row["batch_id"], now=now)
        conn.execute(
            "UPDATE workflow_runs SET updated_at = ? WHERE id = ?",
            (now, run["id"]),
        )
        payload = execution_batch_payload(conn, row["batch_id"])
        conn.commit()
        return payload  # type: ignore[return-value]
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def cancel_execution_batch(
    conn: sqlite3.Connection,
    batch_id: str,
    *,
    reason: str = "",
    recover_pending: bool = True,
) -> dict[str, Any]:
    _begin_immediate(conn)
    try:
        batch = conn.execute(
            "SELECT * FROM execution_batches WHERE id = ?",
            (batch_id,),
        ).fetchone()
        if batch is None:
            raise ValueError(f"unknown execution batch: {batch_id}")
        run = active_run(conn)
        if run is None or batch["run_id"] != run["id"]:
            raise ValueError("execution batch does not belong to the active workflow run")
        active_rows = conn.execute(
            """
            SELECT
              te.id AS execution_id,
              te.task_item_id,
              i.stable_id AS task_id,
              i.status AS task_status,
              i.custom_fields_json,
              t.goal,
              t.action,
              t.verification,
              t.result,
              t.blocker,
              t.next_action
            FROM task_executions te
            JOIN tasks t ON t.item_id = te.task_item_id
            JOIN items i ON i.id = t.item_id
            WHERE te.batch_id = ?
              AND te.state IN ('dispatched', 'running')
            ORDER BY i.stable_id
            """,
            (batch_id,),
        ).fetchall()
        if not active_rows:
            if batch["state"] == "cancelled":
                payload = execution_batch_payload(conn, batch_id)
                conn.commit()
                return payload  # type: ignore[return-value]
            raise ValueError(f"execution batch has no active executions: {batch_id}")
        invalid_tasks = [
            f"{row['task_id']}={row['task_status']}"
            for row in active_rows
            if row["task_status"] != "In Progress"
        ]
        if invalid_tasks:
            raise ValueError(
                "cannot recover executions whose tasks are not In Progress: "
                + ", ".join(invalid_tasks)
            )

        now = utc_now()
        cancellation_reason = reason.strip() or "Execution batch cancelled"
        for row in active_rows:
            execution_update = conn.execute(
                """
                UPDATE task_executions
                SET state = 'cancelled', error = ?, finished_at = ?
                WHERE id = ? AND state IN ('dispatched', 'running')
                """,
                (cancellation_reason, now, row["execution_id"]),
            )
            if execution_update.rowcount != 1:
                raise RuntimeError(
                    f"execution changed during batch cancellation: {row['execution_id']}"
                )
            task_status = "Pending" if recover_pending else "Blocked"
            task_blocker = "" if recover_pending else cancellation_reason
            existing_next_action = str(row["next_action"] or "")
            task_next_action = (
                ""
                if recover_pending
                else (
                    existing_next_action
                    if existing_next_action.strip()
                    else DEFAULT_CANCELLED_NEXT_ACTION
                )
            )
            conn.execute(
                """
                UPDATE tasks
                SET blocker = ?, next_action = ?
                WHERE item_id = ?
                """,
                (task_blocker, task_next_action, row["task_item_id"]),
            )
            body = render_task_body(
                goal=row["goal"],
                action=row["action"],
                verification=row["verification"],
                result=row["result"],
                blocker=task_blocker,
                next_action=task_next_action,
            )
            fields = parse_custom_fields(row["custom_fields_json"])
            clear_selection(fields)
            task_update = conn.execute(
                """
                UPDATE items
                SET status = ?, body = ?, updated_at = ?, custom_fields_json = ?
                WHERE id = ? AND status = 'In Progress'
                """,
                (task_status, body, now, serialize_custom_fields(fields), row["task_item_id"]),
            )
            if task_update.rowcount != 1:
                raise RuntimeError(f"task changed during batch cancellation: {row['task_id']}")
            update_task_timing(conn, int(row["task_item_id"]), "In Progress", task_status, now=now)
            refreshed_item = conn.execute(
                "SELECT * FROM items WHERE id = ?",
                (row["task_item_id"],),
            ).fetchone()
            refresh_item_fts(conn, refreshed_item)
        conn.execute(
            """
            UPDATE execution_batches
            SET state = 'cancelled', finished_at = ?
            WHERE id = ?
            """,
            (now, batch_id),
        )
        conn.execute(
            "UPDATE workflow_runs SET updated_at = ? WHERE id = ?",
            (now, run["id"]),
        )
        payload = execution_batch_payload(conn, batch_id)
        conn.commit()
        return payload  # type: ignore[return-value]
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise


def recover_execution_batch(
    conn: sqlite3.Connection,
    batch_id: str,
    *,
    reason: str = "",
) -> dict[str, Any]:
    return cancel_execution_batch(
        conn,
        batch_id,
        reason=reason or "Recovered stale execution batch",
        recover_pending=True,
    )


def add_finding(
    conn: sqlite3.Connection,
    *,
    title: str,
    source: str = "",
    finding: str = "",
    impact: str = "",
    related_ids: str = "",
) -> sqlite3.Row:
    stable_id = next_stable_id(conn, "finding", "FINDING")
    body = finding
    item = upsert_item(
        conn,
        kind="finding",
        stable_id=stable_id,
        title=title,
        body=body,
        source=source,
    )
    conn.execute(
        """
        INSERT INTO findings(item_id, related_ids, impact)
        VALUES(?, ?, ?)
        ON CONFLICT(item_id) DO UPDATE SET
          related_ids = excluded.related_ids,
          impact = excluded.impact
        """,
        (item["id"], related_ids, impact),
    )
    conn.commit()
    return item


def record_approval(
    conn: sqlite3.Connection,
    *,
    kind: str = DEFAULT_APPROVAL_KIND,
    decision: str,
    prompt: str = "",
    source: str = DEFAULT_APPROVAL_SOURCE,
    run_id: str | None = None,
    approval_scope: str | None = None,
) -> sqlite3.Row:
    if decision not in APPROVAL_DECISIONS:
        raise ValueError(f"invalid approval decision: {decision}")
    if source not in APPROVAL_SOURCES:
        raise ValueError(f"invalid approval source: {source}")

    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        run = require_run_owner(conn, run_id) if run_id else active_run(conn)
        if not run:
            raise ValueError("no active workflow run for approval")
        scope = None
        if kind == DEFAULT_APPROVAL_KIND and decision == "approved":
            scope = execution_evidence.approval_plan_scope(conn, run, source, approval_scope)
            if scope is not None:
                previous = latest_approval(conn, kind=kind, run_id=run["id"])
                if execution_evidence.effective(conn, run, previous, allow_unbound=False):
                    return previous
        cursor = conn.execute(
            "INSERT INTO approvals(run_id, kind, prompt, decision, source, decided_at) VALUES(?,?,?,?,?,?)",
            (run["id"], kind, prompt, decision, source, utc_now()),
        )
        approval_id = cursor.lastrowid
        if scope is not None:
            execution_evidence.bind_approval(conn, run, approval_id, scope)
        return conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()



def approval_status(
    conn: sqlite3.Connection,
    *,
    kind: str = DEFAULT_APPROVAL_KIND,
    run_id: str | None = None,
) -> dict[str, Any]:
    run = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone() if run_id else active_run(conn)
    if not run:
        return {
            "kind": kind,
            "state": "not_applicable",
            "approved": False,
            "decision": "",
            "prompt": "",
            "source": "",
            "decided_at": "",
        }

    row = latest_approval(conn, kind=kind, run_id=run["id"])
    if row is None:
        return {
            "kind": kind,
            "state": "missing",
            "approved": False,
            "decision": "",
            "prompt": "",
            "source": "",
            "decided_at": "",
        }

    decision = row["decision"]
    approved = decision == "approved" and (kind != DEFAULT_APPROVAL_KIND or execution_evidence.effective(conn, run, row))
    return {
        "id": row["id"],
        "kind": row["kind"],
        "state": "stale" if decision == "approved" and not approved else decision,
        "approved": approved,
        "decision": decision,
        "prompt": row["prompt"],
        "source": row["source"],
        "decided_at": row["decided_at"],
    }


def list_approvals(
    conn: sqlite3.Connection,
    *,
    kind: str | None = None,
    run_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    run = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone() if run_id else active_run(conn)
    if not run:
        return []

    sql = """
        SELECT *
        FROM approvals
        WHERE run_id = ?
    """
    params: list[Any] = [run["id"]]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    sql += " ORDER BY decided_at DESC, id DESC"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    return [row_to_dict(row) for row in conn.execute(sql, tuple(params))]


def next_stable_id(conn: sqlite3.Connection, kind: str, prefix: str) -> str:
    rows = conn.execute(
        "SELECT stable_id FROM items WHERE kind = ? AND stable_id LIKE ?",
        (kind, f"{prefix}-%"),
    ).fetchall()
    highest = 0
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)$")
    for row in rows:
        match = pattern.match(row["stable_id"])
        if match:
            highest = max(highest, int(match.group(1)))
    return f"{prefix}-{highest + 1:03d}"


def refresh_item_fts(conn: sqlite3.Connection, item: sqlite3.Row) -> None:
    # Invalidate just the generation stamp in the same transaction as the
    # searchable text. Per-item hashes remain available for incremental reuse.
    conn.execute("DELETE FROM meta WHERE key='onnx_embedding_source_hash'")
    conn.execute("DELETE FROM items_fts WHERE rowid = ?", (item["id"],))
    conn.execute(
        "INSERT INTO items_fts(rowid, stable_id, kind, title, body) VALUES(?, ?, ?, ?, ?)",
        (
            item["id"],
            item["stable_id"],
            item["kind"],
            item["title"],
            "\n".join(
                part
                for part in [item["body"], item["raw_text"], custom_fields_search_text(item["custom_fields_json"])]
                if part
            ),
        ),
    )


def record_event(
    conn: sqlite3.Connection,
    *,
    event_type: str,
    tool_name: str | None = None,
    mode: str = "observe",
    payload: dict[str, Any] | None = None,
    message: str = "",
    run_id: str | None = None,
    commit: bool = True,
) -> int:
    run = require_run_owner(conn, run_id) if run_id else active_run(conn)
    cursor = conn.execute(
        """
        INSERT INTO events(run_id, session_id, event_type, tool_name, mode, payload_json, message, created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id or (run["id"] if run else None),
            connection_session_id(conn),
            event_type,
            tool_name,
            mode,
            json.dumps(payload or {}, ensure_ascii=False, sort_keys=True),
            message,
            utc_now(),
        ),
    )
    if commit:
        conn.commit()
    return int(cursor.lastrowid)


def exclude_direct_reply(conn: sqlite3.Connection, turn_hash: str = "") -> None:
    """Withdraw eligibility once, without recording the tool, its input or its output."""
    owner = connection_session_id(conn)
    if not owner:
        return
    row = conn.execute(
        "SELECT e.id, e.payload_json FROM events e JOIN workflow_runs r ON e.run_id=r.id "
        "WHERE r.status='active' AND r.session_id=? AND e.session_id=r.session_id "
        "AND e.event_type='UserPromptSubmit' AND e.mode IN ('observe','enforce') "
        "ORDER BY e.id DESC LIMIT 1", (owner,),
    ).fetchone()
    if not row or '"direct_reply"' not in row["payload_json"]:
        return
    try:
        data = json.loads(row["payload_json"])
    except ValueError:
        return
    if not isinstance(data, dict) or data.get("direct_reply") is not True:
        return
    if turn_hash and data.get("turn_hash") != turn_hash:
        return
    # A late tool event may race a Stop or a newer turn. Never rewrite archived history.
    with write_transaction(conn):
        conn.execute(
            "UPDATE events SET payload_json=json_remove(payload_json, '$.direct_reply') "
            "WHERE id=? AND payload_json=? AND run_id IN "
            "(SELECT id FROM workflow_runs WHERE session_id=? AND status='active')",
            (row["id"], row["payload_json"], owner),
        )


def record_direct_reply(conn: sqlite3.Connection, turn_hash: str) -> bool:
    """Replace a single, untouched prompt and its temporary RUN with a content-free receipt."""
    if not conn.in_transaction:
        raise RuntimeError("Direct replies require the hook writer lock")
    owner = connection_session_id(conn)
    if not owner or not turn_hash:
        return False
    # Only the prompt that created the placeholder can retire it. Any intervening
    # event, including a reference, compaction or a different prompt, disqualifies it.
    row = conn.execute(
        """
        SELECT r.id, e.id AS prompt_id, e.payload_json FROM workflow_runs r
        JOIN events e ON e.run_id=r.id AND e.session_id=r.session_id
        WHERE r.session_id=? AND r.status='active' AND r.request_summary=?
          AND r.work_type=? AND r.workflow_mode=? AND r.record_mode=? AND r.slug='active'
          AND e.event_type='UserPromptSubmit' AND e.mode IN ('observe','enforce')
          AND NOT EXISTS (SELECT 1 FROM events other WHERE other.run_id=r.id AND other.id<>e.id)
          AND NOT EXISTS (SELECT 1 FROM workflow_runs q WHERE q.session_id=r.session_id AND q.status='queued')
        """,
        (owner, DEFAULT_REQUEST_SUMMARY, DEFAULT_WORK_TYPE, DEFAULT_WORKFLOW_MODE, DEFAULT_RECORD_MODE),
    ).fetchone()
    if not row:
        return False
    try:
        binding = json.loads(row["payload_json"])
    except ValueError:
        return False
    if binding != {"turn_hash": turn_hash, "direct_reply": True} or not _delete_empty_run(conn, row["id"]):
        return False
    # ON DELETE SET NULL detaches the prompt. Keep only the event kind and
    # completion time under the session, with no prompt, turn digest or answer.
    changed = conn.execute(
        "UPDATE events SET event_type='direct_answer_handled', tool_name=NULL, payload_json='{}', "
        "message='', created_at=? WHERE id=? AND session_id=? AND run_id IS NULL",
        (utc_now(), row["prompt_id"], owner),
    )
    if changed.rowcount != 1:
        raise RuntimeError("Could not replace the direct reply placeholder")
    return True


def delete_empty_interrupted_run(conn: sqlite3.Connection, run_id: str) -> bool:
    """Remove only an empty, already turn-matched RUN under the hook's writer lock.

    Request classification, an automatic recall attempt and the planning
    hold are bookkeeping. Explicit references, approvals, unknown events and
    all work survive. Never cancel a batch, archive or activate a successor.
    """
    if not conn.in_transaction:
        raise RuntimeError("Interrupt cleanup requires a transaction")
    return _delete_empty_run(conn, run_id)


def _delete_empty_run(conn: sqlite3.Connection, run_id: str) -> bool:
    """Shared last check for transient prompt cleanup under an existing writer lock."""
    owner = connection_session_id(conn)
    if not owner:
        return False
    deleted = conn.execute(
        """
        DELETE FROM workflow_runs
        WHERE id = :run AND session_id = :owner AND status = 'active'
          AND result_summary = '' AND archived_at IS NULL
          AND split_group_id = '' AND split_key = '' AND split_position = 0
          AND NOT EXISTS (SELECT 1 FROM workflow_run_dependencies
                          WHERE run_id = :run OR dependency_run_id = :run)
          AND NOT EXISTS (SELECT 1 FROM items WHERE run_id = :run)
          AND NOT EXISTS (SELECT 1 FROM approvals WHERE run_id = :run)
          AND NOT EXISTS (SELECT 1 FROM execution_batches WHERE run_id = :run)
          AND NOT EXISTS (SELECT 1 FROM archives WHERE run_id = :run)
          AND NOT EXISTS (SELECT 1 FROM memories WHERE created_run_id = :run
                          OR source_run_id = :run OR last_reinforced_run_id = :run)
          AND NOT EXISTS (SELECT 1 FROM events WHERE run_id = :run AND (
              session_id <> :owner OR event_type NOT IN (
                  'UserPromptSubmit', 'SessionStart', 'PostCompact',
                  'execution_scope_held', 'memory_recall_attempted'
              )
          ))
        """,
        {"run": run_id, "owner": owner},
    )
    # The events FK detaches session context (including the compaction
    # epoch) without exposing it as part of a different RUN.
    return deleted.rowcount == 1


def validate_discard_confirmation(*, run_id: str, confirmed: bool, confirmation_run_id: str) -> None:
    """Validate the user's exact typed target before opening a write connection."""
    if confirmed is not True:
        raise ValueError("discard requires explicit confirmation: confirmed must be true")
    if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 256:
        raise ValueError("run_id must be a nonempty string of at most 256 characters")
    if not isinstance(confirmation_run_id, str) or confirmation_run_id != run_id:
        raise ValueError("confirmation_run_id must exactly match the full run_id")


def discard_run(
    conn: sqlite3.Connection, *, run_id: str, confirmed: bool, confirmation_run_id: str,
) -> dict[str, Any]:
    """Delete empty runs and force-archive retained work in one owned transaction.

    Normal archive/cancel helpers commit independently and may activate queued
    work. This operation never does so and preserves substantive references.
    """
    validate_discard_confirmation(run_id=run_id, confirmed=confirmed, confirmation_run_id=confirmation_run_id)
    _begin_immediate(conn)
    try:
        run = require_run_owner(conn, run_id)
        current = active_run(conn)
        if run["status"] != "active" or current is None or current["id"] != run_id:
            raise ValueError("stale_run: run_id must match the exact active run")
        owner = connection_session_id(conn)
        runs = [run]
        if run["split_group_id"]:
            runs.extend(conn.execute(
                "SELECT * FROM workflow_runs WHERE session_id = ? AND split_group_id = ? "
                "AND status = 'queued' ORDER BY split_position, created_at, id",
                (owner, run["split_group_id"]),
            ).fetchall())
        run_ids = [str(row["id"]) for row in runs]
        # Decide before any mutation: cascades must never erase memory, results,
        # execution history, or references belonging to a retained run.
        deletable: set[str] = set()
        neighbors: dict[str, set[str]] = {}
        for target in runs:
            target_id = str(target["id"])
            substantive = conn.execute(
                "SELECT EXISTS(SELECT 1 FROM items WHERE run_id = :run) "
                "OR EXISTS(SELECT 1 FROM execution_batches WHERE run_id = :run) "
                "OR EXISTS(SELECT 1 FROM archives WHERE run_id = :run) "
                "OR EXISTS(SELECT 1 FROM memories WHERE created_run_id = :run "
                "OR source_run_id = :run OR last_reinforced_run_id = :run) "
                "OR EXISTS(SELECT 1 FROM events WHERE run_id = :run AND "
                "(session_id <> :owner OR (event_type LIKE 'memory\\_%' ESCAPE '\\' "
                "AND event_type <> 'memory_recall_attempted'))) "
                "OR EXISTS(SELECT 1 FROM approvals a JOIN execution_batches b ON b.approval_id = a.id "
                "WHERE a.run_id = :run)",
                {"run": target_id, "owner": owner},
            ).fetchone()[0]
            if not str(target["result_summary"] or "").strip() and not substantive:
                deletable.add(target_id)
            neighbors[target_id] = {str(row[0]) for row in conn.execute(
                "SELECT dependency_run_id FROM workflow_run_dependencies WHERE run_id = ? "
                "UNION SELECT run_id FROM workflow_run_dependencies WHERE dependency_run_id = ?",
                (target_id, target_id),
            )}
        while True:
            referenced = {value for value in deletable if neighbors[value] - deletable}
            if not referenced:
                break
            deletable -= referenced
        deleted_run_ids = [value for value in run_ids if value in deletable]
        archived_run_ids = [value for value in run_ids if value not in deletable]
        now = utc_now()
        reason = "Run discarded by user confirmation in Viewer"
        execution_ids: list[str] = []
        batch_ids: list[str] = []
        archives: list[dict[str, Any]] = []
        for target in runs:
            target_id = str(target["id"])
            if target_id in deletable:
                conn.execute("DELETE FROM events WHERE run_id = ? AND session_id = ?", (target_id, owner))
                conn.execute("DELETE FROM approvals WHERE run_id = ?", (target_id,))
                conn.execute("DELETE FROM workflow_runs WHERE id = ? AND session_id = ?", (target_id, owner))
                continue
            executions = conn.execute(
                "SELECT te.id, te.task_item_id, te.batch_id FROM task_executions te "
                "JOIN execution_batches b ON b.id = te.batch_id "
                "WHERE b.run_id = ? AND te.state IN ('dispatched', 'running') ORDER BY te.id",
                (target_id,),
            ).fetchall()
            target_execution_ids = [str(row["id"]) for row in executions]
            live_task_ids = {row["task_item_id"] for row in executions}
            target_batch_ids = [str(row["id"]) for row in conn.execute(
                "SELECT b.id FROM execution_batches b WHERE b.run_id = ? "
                "AND (b.state = 'active' OR EXISTS (SELECT 1 FROM task_executions te "
                "WHERE te.batch_id = b.id AND te.state IN ('dispatched', 'running'))) ORDER BY b.id",
                (target_id,),
            )]
            conn.executemany(
                "UPDATE task_executions SET state = 'cancelled', error = ?, finished_at = ? WHERE id = ?",
                [(reason, now, value) for value in target_execution_ids],
            )
            conn.executemany(
                "UPDATE execution_batches SET state = 'cancelled', finished_at = ? WHERE id = ?",
                [(now, value) for value in target_batch_ids],
            )
            for task in conn.execute(
                "SELECT i.id, i.status, t.* FROM items i JOIN tasks t ON t.item_id = i.id WHERE i.run_id = ?",
                (target_id,),
            ).fetchall():
                if task["status"] != "In Progress" and (
                    task["id"] not in live_task_ids or task["status"] in TERMINAL_TASK_STATUSES
                ):
                    continue
                next_action = "Run archived after user discard; no further execution is scheduled."
                body = render_task_body(
                    goal=task["goal"], action=task["action"], verification=task["verification"],
                    result=task["result"], blocker=reason, next_action=next_action,
                )
                conn.execute("UPDATE tasks SET blocker = ?, next_action = ? WHERE item_id = ?",
                             (reason, next_action, task["id"]))
                conn.execute("UPDATE items SET status = 'Blocked', body = ?, updated_at = ? WHERE id = ?",
                             (body, now, task["id"]))
                refresh_item_fts(conn, conn.execute("SELECT * FROM items WHERE id = ?", (task["id"],)).fetchone())
            for timing in conn.execute(
                "SELECT tt.task_item_id FROM task_timing tt JOIN items i ON i.id = tt.task_item_id "
                "WHERE i.run_id = ? AND tt.running_since IS NOT NULL", (target_id,),
            ).fetchall():
                stop_task_timing(conn, int(timing["task_item_id"]), now=now)
            conn.execute(
                "UPDATE workflow_runs SET status = 'archived', archived_at = ?, updated_at = ? WHERE id = ?",
                (now, now, target_id),
            )
            conn.execute("UPDATE items SET archived = 1, updated_at = ? WHERE run_id = ?", (now, target_id))
            archive_id = f"discard-{target_id}"
            if conn.execute("SELECT 1 FROM archives WHERE id = ?", (archive_id,)).fetchone():
                archive_id += "-" + uuid.uuid4().hex
            conn.execute(
                "INSERT INTO archives(id, run_id, slug, summary, created_at) VALUES(?, ?, ?, ?, ?)",
                (archive_id, target_id, target["slug"] or "discarded-run", reason, now),
            )
            archives.append(dict(conn.execute("SELECT * FROM archives WHERE id = ?", (archive_id,)).fetchone()))
            execution_ids.extend(target_execution_ids)
            batch_ids.extend(target_batch_ids)
        # One owner-scoped audit survives physical deletion. Keep all retained
        # review checkpoints and memories without fabricating review success.
        payload = {
            "source": "viewer_user", "confirmed": True, "reason": reason,
            "requested_run_id": run_id, "confirmation_run_id": confirmation_run_id,
            "deleted_run_ids": deleted_run_ids, "archived_run_ids": archived_run_ids,
            "cancelled_execution_ids": execution_ids,
            "cancelled_batch_ids": batch_ids, "memory_review_bypassed": bool(archived_run_ids),
        }
        conn.execute(
            "INSERT INTO events(run_id, session_id, event_type, tool_name, mode, payload_json, message, created_at) "
            "VALUES(NULL, ?, 'run_discarded', 'tapl_discard_run', 'write', ?, ?, ?)",
            (owner, json.dumps(payload, ensure_ascii=False, sort_keys=True), reason, now),
        )
        conn.commit()
        return {"ok": True, "operation": "run_discard", "archived_run_ids": archived_run_ids,
                "deleted_run_ids": deleted_run_ids,
                "archives": archives, "cancelled_execution_ids": execution_ids,
                "cancelled_batch_ids": batch_ids}
    except BaseException:
        conn.rollback()
        raise


class StaleRunError(ValueError):
    """The requested RUN is no longer active for this connection's owner."""


def require_expected_run(conn: sqlite3.Connection, expected_run_id: str) -> sqlite3.Row:
    """Check identity under the same lock as the transition, including retries."""
    if not conn.in_transaction:
        raise RuntimeError("RUN transitions require a transaction")
    run = active_run(conn)
    if not isinstance(expected_run_id, str) or not expected_run_id.strip() or not run or run["id"] != expected_run_id:
        raise StaleRunError("stale_run: expected_run_id must match the active run")
    return run


def archive_active_run(
    conn: sqlite3.Connection, *, expected_run_id: str, slug: str, summary: str = "",
    memory_review_enabled: bool = True,
) -> sqlite3.Row:
    with write_transaction(conn):
        run = require_expected_run(conn, expected_run_id)
        return _archive_run(conn, run, slug=slug, summary=summary, memory_review_enabled=memory_review_enabled)


def _archive_run(conn: sqlite3.Connection, run: sqlite3.Row, *, slug: str, summary: str,
                 memory_review_enabled: bool) -> sqlite3.Row:
    execution_state = active_execution_state(conn, run_id=str(run["id"]))
    if execution_state["active_batches"]:
        raise ValueError(
            "cannot archive workflow run while an execution batch is active; "
            "settle every execution or recover/cancel the batch first"
        )

    if memory_review_enabled:
        from . import recall
        review = recall.review_state(conn, str(run["id"]))
        if review["status"] in workflow_rules.REVIEW_PENDING:
            raise ValueError("memory review pending: call tapl_finish_run with expected_run_id and corrected memory_candidates for the same slot (one retry), or memory_review={decision:'skip',reason:'concise reason'}; inspect memory before archiving")

    archive_id = utc_now().replace(":", "").replace("+0000", "Z") + "-" + slug + "-" + str(run["id"])
    now = utc_now()
    for timing in conn.execute(
        "SELECT tt.task_item_id FROM task_timing tt JOIN items i ON i.id = tt.task_item_id "
        "WHERE i.run_id = ? AND tt.running_since IS NOT NULL",
        (run["id"],),
    ).fetchall():
        stop_task_timing(conn, int(timing["task_item_id"]), now=now)
    conn.execute(
        "UPDATE workflow_runs SET status = 'archived', archived_at = ?, updated_at = ? WHERE id = ?",
        (now, now, run["id"]),
    )
    conn.execute("UPDATE items SET archived = 1, updated_at = ? WHERE run_id = ?", (now, run["id"]))
    conn.execute(
        "INSERT INTO archives(id, run_id, slug, summary, created_at) VALUES(?, ?, ?, ?, ?)",
        (archive_id, run["id"], slug, summary, now),
    )
    activate_next_queued_run(
        conn,
        preferred_group_id=str(run["split_group_id"] or ""),
    )
    return conn.execute("SELECT * FROM archives WHERE id = ?", (archive_id,)).fetchone()


def active_execution_state(
    conn: sqlite3.Connection,
    *,
    run_id: str | None,
) -> dict[str, list[dict[str, Any]]]:
    """Return active or internally inconsistent execution state for one run."""
    if not run_id:
        return {"active_batches": [], "active_executions": []}

    batch_ids = [
        row["id"]
        for row in conn.execute(
            """
            SELECT DISTINCT b.id, b.created_at
            FROM execution_batches b
            LEFT JOIN task_executions te ON te.batch_id = b.id
            WHERE b.run_id = ?
              AND (
                b.state = 'active'
                OR te.state IN ('dispatched', 'running')
              )
            ORDER BY b.created_at, b.id
            """,
            (run_id,),
        )
    ]
    batches: list[dict[str, Any]] = []
    active_executions: list[dict[str, Any]] = []
    for batch_id in batch_ids:
        payload = execution_batch_payload(conn, batch_id)
        if payload is None:
            continue
        batches.append(payload)
        for execution in payload["executions"]:
            if execution.get("execution_state") in ACTIVE_EXECUTION_STATES:
                active_executions.append(
                    {
                        **execution,
                        "batch_state": payload["batch"].get("state"),
                        "parallel_group": payload["batch"].get("parallel_group"),
                    }
                )
    return {
        "active_batches": batches,
        "active_executions": active_executions,
    }


def status_payload(conn: sqlite3.Connection, *, run_id: str | None = None,
                   events_limit: int = 12, decision_only: bool = False) -> dict[str, Any]:
    """Read one consistent snapshot without committing a caller's transaction.

    Decision snapshots retain validation and routing inputs, with ID-only
    findings and no timing, history, references or workspace inventory.
    """

    if conn.in_transaction:
        return _status_payload(conn, run_id=run_id, events_limit=events_limit, decision_only=decision_only)
    conn.execute("BEGIN")
    try:
        state = _status_payload(conn, run_id=run_id, events_limit=events_limit, decision_only=decision_only)
        conn.commit()
        return state
    except BaseException:
        conn.rollback()
        raise


def _status_payload(conn: sqlite3.Connection, *, run_id: str | None = None,
                    events_limit: int = 12, decision_only: bool = False) -> dict[str, Any]:
    exact_run = run_id is not None
    run = (conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
           if run_id is not None else active_run(conn))
    as_of = utc_now()
    run_id = run["id"] if run else None
    task_counts = {status: 0 for status in TASK_STATUSES}
    tasks: list[dict[str, Any]] = []
    plans: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    dependency_ids: dict[int, list[str]] = {}

    if run_id:
        for row in conn.execute(
            """
            SELECT td.task_item_id, dependency.stable_id AS dependency_id
            FROM task_dependencies td
            JOIN items target ON target.id = td.task_item_id
            JOIN items dependency ON dependency.id = td.dependency_item_id
            WHERE target.run_id = ?
            ORDER BY target.stable_id, dependency.stable_id
            """,
            (run_id,),
        ):
            dependency_ids.setdefault(int(row["task_item_id"]), []).append(
                str(row["dependency_id"])
            )
        timings = {} if decision_only else {
            row["task_item_id"]: row for row in conn.execute(
                "SELECT tt.* FROM task_timing tt JOIN items i ON i.id = tt.task_item_id "
                "WHERE i.run_id = ? AND i.kind = 'task'", (run_id,),
            )
        }
        # Plan validation also checks the rendered body. Task validation uses
        # the structured fields and custom selection metadata.
        item_fields = "i.id, i.stable_id, i.title, i.status, i.archived, i.custom_fields_json"
        for row in conn.execute(
            f"""
            SELECT
              {item_fields if decision_only else 'i.*'},
              t.spec_id,
              t.goal,
              t.action,
              t.verification,
              t.result,
              t.blocker,
              t.next_action,
              t.execution_mode,
              t.executor_kind,
              t.parallel_group,
              t.owned_paths_json
            FROM items i
            LEFT JOIN tasks t ON t.item_id = i.id
            WHERE i.run_id = ? AND i.kind = 'task'
            ORDER BY i.stable_id
            """,
            (run_id,),
        ):
            task_counts[row["status"]] = task_counts.get(row["status"], 0) + 1
            task = row_to_dict(row)
            task["depends_on"] = dependency_ids.get(int(row["id"]), [])
            if not decision_only:
                task["execution_timing"] = _execution_timing(timings.get(row["id"]), as_of=as_of)
            tasks.append(task)

        plans = [
            row_to_dict(row)
            for row in conn.execute(
                f"""
                SELECT
                  {item_fields + ', i.body' if decision_only else 'i.*'},
                  p.plan_id,
                  p.summary,
                  p.objective,
                  p.requirements_trace,
                  p.selected_approach,
                  p.affected_files,
                  p.execution_order,
                  p.risks,
                  p.validation,
                  p.approval_needs,
                  p.notes
                FROM items i
                LEFT JOIN plans p ON p.item_id = i.id
                WHERE i.run_id = ? AND i.kind = 'plan'
                ORDER BY i.stable_id
                """,
                (run_id,),
            )
        ]
        findings = [
            row_to_dict(row)
            for row in conn.execute(
                f"SELECT {'id' if decision_only else '*'} FROM items "
                "WHERE run_id = ? AND kind = 'finding' ORDER BY stable_id",
                (run_id,),
            )
        ]

    queued = queued_runs(conn)
    if exact_run:
        queued = [other for other in queued if run and run["split_group_id"]
                  and other["split_group_id"] == run["split_group_id"]]
    incomplete = sum(task_counts[status] for status in ("Pending", "In Progress", "Blocked"))
    execution_state = active_execution_state(conn, run_id=run_id)
    executions_by_task = {
        str(execution["task_id"]): execution
        for execution in execution_state["active_executions"]
    }
    for task in tasks:
        task["active_execution"] = executions_by_task.get(str(task.get("stable_id") or ""))

    from . import recall, run_references
    state = {
        "session_id": connection_session_id(conn),
        "memory_review": recall.review_state(conn, run_id),
        "active_run": workflow_run_to_dict(run),
        "queued_runs": queued,
        "approvals": {
            DEFAULT_APPROVAL_KIND: approval_status(conn, kind=DEFAULT_APPROVAL_KIND, run_id=run_id),
        },
        "task_counts": task_counts,
        "incomplete_tasks": incomplete,
        "plans": plans,
        "tasks": tasks,
        **execution_state,
        "findings": findings,
    }
    coverage = requirements.project(conn, run, plans, tasks)
    if coverage:
        state["coverage"] = coverage
    if decision_only:
        return state
    return {
        **state,
        "schema": get_meta(conn),
        "references": run_references.read(conn, run_id),
        "reference_limits": run_references.limits(),
        "active_runs": active_runs(conn),
        "archives": list_archives(conn, limit=8),
        "archive_count": int(conn.execute("SELECT COUNT(*) FROM archives").fetchone()[0]),
        "recent_events": recent_events(conn, run_id=run_id if exact_run else None, limit=events_limit),
    }


def recent_events(conn: sqlite3.Connection, *, run_id: str | None = None, limit: int = 12) -> list[dict[str, Any]]:
    if limit <= 0:
        return []
    owner = connection_session_id(conn)
    rows = conn.execute(
        "SELECT * FROM events WHERE session_id = ?" + (" AND run_id = ?" if run_id else "")
        + " ORDER BY id DESC LIMIT ?",
        (owner, run_id, limit) if run_id else (owner, limit),
    )
    return observations.recent(conn, [dict(row) for row in rows], run_id=run_id, limit=limit)


def run_snapshot(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """Read an exact RUN, independent of the connection's selected owner."""
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN")
    try:
        if conn.execute("SELECT 1 FROM workflow_runs WHERE id = ?", (run_id,)).fetchone() is None:
            return None
        state = _status_payload(conn, run_id=run_id)
        coverage = {"coverage": state["coverage"]} if "coverage" in state else {}
        return {"run": state["active_run"], **coverage, **{key: state[key] for key in (
            "plans", "tasks", "findings", "task_counts", "active_batches", "active_executions", "active_runs",
            "references", "reference_limits",
        )}}
    finally:
        if owns_transaction:
            conn.rollback()


def _record_filter(query: str, run_id: str | None) -> tuple[str, list[str]]:
    """LIKE metacharacters in record searches are literal text."""
    clauses, params = [], []
    if run_id is not None:
        clauses.append("i.run_id = ?")
        params.append(run_id)
    if query:
        literal = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("(i.title LIKE ? ESCAPE '\\' OR i.body LIKE ? ESCAPE '\\' OR i.stable_id LIKE ? ESCAPE '\\')")
        params.extend([f"%{literal}%"] * 3)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    return where, params


def record_keys(conn: sqlite3.Connection, query: str, limit: int) -> sqlite3.Cursor:
    """Stream only sort keys and IDs for a federated page in this read snapshot."""
    where, params = _record_filter(query, None)
    return conn.execute("SELECT i.updated_at, i.id FROM items i" + where
                        + " ORDER BY i.updated_at DESC, i.run_id, i.id LIMIT ?", [*params, limit])


def record_library(conn: sqlite3.Connection, *, query: str, run_id: str | None,
                   limit: int, offset: int = 0, compact: bool = False, viewer_groups: bool = False,
                   page_ids: list[int] | None = None) -> dict[str, Any]:
    """Hydrate only the requested records, but count matches before pagination."""
    where, params = _record_filter(query, run_id)
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN")
    try:
        # Keep large bodies and custom fields out of the sort. Federated callers
        # have already merged keys across sources in the same read transactions.
        if page_ids is None:
            page_ids = [row["id"] for row in conn.execute(
                "SELECT i.id FROM items i" + where
                + " ORDER BY i.updated_at DESC, i.run_id, i.id LIMIT ? OFFSET ?", [*params, limit, offset])]
        records = []
        if page_ids:
            rows = conn.execute("SELECT i.*, 0.0 AS score FROM items i WHERE i.id IN ("
                                + ",".join("?" for _ in page_ids) + ") ORDER BY i.updated_at DESC, i.run_id, i.id", page_ids)
            records = [{**search_row(row, "text"), "updated_at": row["updated_at"]} for row in rows]

        # A compact client only needs counts for groups on its page. The Viewer
        # also needs off-page and empty groups so users can open their source RUNs.
        group_ids = {run_id} if run_id is not None else {record["run_id"] for record in records}
        if compact:
            total = conn.execute("SELECT COUNT(*) FROM items i" + where, params).fetchone()[0]
            if not group_ids:
                return {"records": records, "runs": [], "total": total}
            where += (" AND " if where else " WHERE ") + "i.run_id IN (" + ",".join("?" for _ in group_ids) + ")"
            params.extend(group_ids)
        counts = {row["run_id"]: int(row["count"]) for row in conn.execute(
            "SELECT i.run_id, COUNT(*) AS count FROM items i" + where + " GROUP BY i.run_id", params)}
        if not compact:
            total = sum(counts.values())
        columns = _RECORD_RUN_COLUMNS if compact or viewer_groups else "*"
        sql = f"SELECT {columns} FROM workflow_runs"
        selectors = list(group_ids) if compact or run_id is not None else []
        if selectors:
            sql += " WHERE id IN (" + ",".join("?" for _ in selectors) + ")"
        runs = [{**workflow_run_to_dict(row), "record_count": counts.get(row["id"], 0)}
                for row in conn.execute(sql + " ORDER BY created_at DESC, id", selectors)
                if compact or not query or row["id"] in counts]
        return {"records": records, "runs": runs, "total": total}
    finally:
        if owns_transaction:
            conn.rollback()


def list_archives(conn: sqlite3.Connection, limit: int | None = None) -> list[dict[str, Any]]:
    sql = """
        SELECT a.*, r.request_summary, r.result_summary
        FROM archives a
        JOIN workflow_runs r ON r.id = a.run_id
        ORDER BY a.created_at DESC, a.id DESC
    """
    params: tuple[Any, ...] = ()
    if limit is not None:
        sql += " LIMIT ?"
        params = (limit,)
    return [row_to_dict(row) for row in conn.execute(sql, params)]


def archive_detail(conn: sqlite3.Connection, archive_id_or_slug: str) -> dict[str, Any] | None:
    archive = conn.execute(
        """
        SELECT
          a.id,
          a.run_id,
          a.slug,
          a.summary,
          a.created_at,
          r.request_summary,
          r.result_summary,
          r.slug AS run_slug,
          r.created_at AS run_created_at,
          r.updated_at AS run_updated_at,
          r.archived_at AS run_archived_at
        FROM archives a
        JOIN workflow_runs r ON r.id = a.run_id
        WHERE a.id = ? OR a.slug = ?
        ORDER BY a.created_at DESC
        LIMIT 1
        """,
        (archive_id_or_slug, archive_id_or_slug),
    ).fetchone()
    if archive is None:
        return None

    run_id = archive["run_id"]
    items = [
        row_to_dict(row)
        for row in conn.execute(
            """
            SELECT
              i.*,
              t.spec_id,
              t.goal,
              t.action,
              t.verification,
              t.result,
              t.blocker,
              t.next_action,
              t.execution_mode,
              t.executor_kind,
              t.parallel_group,
              t.owned_paths_json,
              p.plan_id,
              p.summary,
              p.objective,
              p.requirements_trace,
              p.selected_approach,
              p.affected_files,
              p.execution_order,
              p.risks,
              p.validation,
              p.approval_needs,
              p.notes,
              f.related_ids,
              f.impact
            FROM items i
            LEFT JOIN tasks t ON t.item_id = i.id
            LEFT JOIN plans p ON p.item_id = i.id
            LEFT JOIN findings f ON f.item_id = i.id
            WHERE i.run_id = ?
            ORDER BY
              CASE i.kind
                WHEN 'plan' THEN 0
                WHEN 'task' THEN 1
                WHEN 'finding' THEN 2
                ELSE 3
              END,
              i.stable_id
            """,
            (run_id,),
        )
    ]
    as_of = utc_now()
    for item in items:
        if item["kind"] == "task":
            item["execution_timing"] = task_execution_timing(conn, int(item["id"]), as_of=as_of)
    events = [
        row_to_dict(row)
        for row in conn.execute(
            """
            SELECT id, run_id, event_type, tool_name, mode, message, created_at
            FROM events
            WHERE run_id = ?
            ORDER BY id
            """,
            (run_id,),
        )
    ]
    run = conn.execute("SELECT * FROM workflow_runs WHERE id=?", (run_id,)).fetchone()
    coverage = requirements.project(conn, run, [i for i in items if i["kind"] == "plan"],
                                     [i for i in items if i["kind"] == "task"])
    return {
        **({"coverage": coverage} if coverage else {}),
        "archive": row_to_dict(archive),
        "items": items,
        "events": events,
    }


def item_detail(conn: sqlite3.Connection, item_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT
          i.*,
          r.slug AS run_slug,
          r.status AS run_status,
          r.work_type,
          r.request_summary,
          a.id AS archive_id,
          a.slug AS archive_slug,
          a.created_at AS archive_created_at,
          t.spec_id,
          t.goal,
          t.action,
          t.verification,
          t.result,
          t.blocker,
          t.next_action,
          t.execution_mode,
          t.executor_kind,
          t.parallel_group,
          t.owned_paths_json,
          p.plan_id,
          p.summary,
          p.objective,
          p.requirements_trace,
          p.selected_approach,
          p.affected_files,
          p.execution_order,
          p.risks,
          p.validation,
          p.approval_needs,
          p.notes,
          f.related_ids,
          f.impact
        FROM items i
        JOIN workflow_runs r ON r.id = i.run_id
        LEFT JOIN archives a ON a.run_id = i.run_id
        LEFT JOIN tasks t ON t.item_id = i.id
        LEFT JOIN plans p ON p.item_id = i.id
        LEFT JOIN findings f ON f.item_id = i.id
        WHERE i.id = ?
        LIMIT 1
        """,
        (item_id,),
    ).fetchone()
    item = row_to_dict(row)
    if item is not None and item["kind"] == "task":
        item["execution_timing"] = task_execution_timing(conn, int(item_id), as_of=utc_now())
        requirements.project(conn, {"id": item["run_id"]}, [], [item])
    elif item is not None and item["kind"] == "plan":
        # Load sibling task links only, without recursing into history or search.
        tasks = [dict(r) for r in conn.execute(
            "SELECT i.id,i.stable_id,i.status,t.spec_id FROM items i JOIN tasks t ON i.id=t.item_id "
            "WHERE i.run_id=? ORDER BY i.stable_id", (item["run_id"],),
        )]
        run = {"id": item["run_id"], "work_type": item["work_type"], "status": item["run_status"]}
        requirements.project(conn, run, [item], tasks)
    return item


def incomplete_task_count(conn: sqlite3.Connection) -> int:
    run = active_run(conn)
    if not run:
        return 0
    row = conn.execute(
        """
        SELECT COUNT(*) AS count
        FROM items
        WHERE run_id = ? AND kind = 'task' AND status IN ('Pending', 'In Progress', 'Blocked')
        """,
        (run["id"],),
    ).fetchone()
    return int(row["count"])


def active_task_count(conn: sqlite3.Connection) -> int:
    run = active_run(conn)
    if not run:
        return 0
    row = conn.execute(
        "SELECT COUNT(*) AS count FROM items WHERE run_id = ? AND kind = 'task'",
        (run["id"],),
    ).fetchone()
    return int(row["count"])


def _identifier_pattern(query: str) -> re.Pattern[str] | None:
    if not re.fullmatch(r"(?:--[A-Za-z0-9]+|[A-Za-z0-9]+[._-][A-Za-z0-9]+)(?:[._-][A-Za-z0-9]+)*", query):
        return None
    return re.compile(r"(?<![\w-])" + re.escape(query) + r"(?![\w-])", re.ASCII | re.IGNORECASE)


def _matches_identifier(row: sqlite3.Row, pattern: re.Pattern[str]) -> bool:
    return any(pattern.search(row[field] or "") for field in ("stable_id", "title", "body", "raw_text")) or bool(
        pattern.search(custom_fields_search_text(row["custom_fields_json"]))
    )


def search_bm25(conn: sqlite3.Connection, query: str, limit: int = 10) -> list[dict[str, Any]]:
    fts_queries = build_fts_queries(query)
    if not fts_queries:
        return search_word(conn, query, limit=limit)

    results: list[dict[str, Any]] = []
    seen_ids: set[int] = set()
    # FTS tokenization loses punctuation. Check the literal phrase before
    # truncating so a higher-scoring "export archive" cannot hide "export-archive".
    literal = query.strip()
    identifier = _identifier_pattern(literal)
    tiers: list[tuple[str, re.Pattern[str] | None]] = [(fts_query, None) for fts_query in fts_queries]
    if identifier:
        # Keep a final Korean particle (e.g. expected_run_id를) in the candidate set.
        tiers.insert(0, (f'"{literal}"*', identifier))
    for fts_query, pattern in tiers:
        rows = conn.execute(
            """
            -- items_fts columns: stable_id, kind, title, body
            SELECT i.*, bm25(items_fts, 6.0, 1.0, 4.0, 1.0) AS score
            FROM items_fts
            JOIN items i ON i.id = items_fts.rowid
            WHERE items_fts MATCH ?
            ORDER BY score, i.id
            LIMIT ?
            """,
            (fts_query, -1 if pattern and limit > 0 else limit),
        )
        for row in rows:
            if row["id"] in seen_ids or (pattern and not _matches_identifier(row, pattern)):
                continue
            seen_ids.add(row["id"])
            results.append(search_row(row, "bm25"))
            if pattern:
                results[-1]["exact_identifier"] = True
            if len(results) == limit:
                return results
    return results


def search_word(conn: sqlite3.Connection, query: str, limit: int = 10) -> list[dict[str, Any]]:
    identifier = _identifier_pattern(query.strip())
    like = "%" + (query.strip().replace("_", "!_") if identifier else query.replace("!", "!!")) + "%"
    rows = conn.execute(
        """
        SELECT *, 0.0 AS score
        FROM items
        WHERE title LIKE ? ESCAPE '!' OR body LIKE ? ESCAPE '!' OR raw_text LIKE ? ESCAPE '!'
           OR custom_fields_json LIKE ? ESCAPE '!' OR stable_id LIKE ? ESCAPE '!'
        ORDER BY updated_at DESC
        LIMIT ?
        """,
        (like, like, like, like, like, -1 if identifier and limit > 0 else limit),
    )
    exact, partial = [], []
    for row in rows:
        if identifier and _matches_identifier(row, identifier):
            exact.append({**search_row(row, "word"), "exact_identifier": True})
            if len(exact) == limit:
                break
        elif len(partial) < limit:
            partial.append(search_row(row, "word"))
    return (exact + partial)[:limit]


def build_fts_query(query: str) -> str:
    terms = re.findall(r"[\w가-힣]+", query, flags=re.UNICODE)
    return " OR ".join(f'"{term}"*' for term in terms[:8])


def build_fts_queries(query: str) -> list[str]:
    terms = re.findall(r"[\w가-힣]+", query, flags=re.UNICODE)[:8]
    if not terms:
        return []

    exact_terms = [f'"{term}"' for term in terms]
    prefix_terms = [f'"{term}"*' for term in terms]
    candidates = []
    if len(terms) > 1:
        candidates.append(f'"{" ".join(terms)}"')
    candidates.extend(
        [
            " AND ".join(exact_terms),
            " AND ".join(prefix_terms),
            build_fts_query(query),
        ]
    )
    return list(dict.fromkeys(candidates))


def search_row(row: sqlite3.Row, source: str) -> dict[str, Any]:
    data = row_to_dict(row)
    custom_fields_text = custom_fields_search_text(data.get("custom_fields"))
    snippet_source = "\n".join(
        part for part in [data.get("body") or data.get("raw_text") or "", custom_fields_text] if part
    )
    return {
        "id": data.get("id"),
        **({"run_id": data["run_id"]} if data.get("run_id") is not None else {}),
        "stable_id": data.get("stable_id"),
        "kind": data.get("kind"),
        "title": data.get("title"),
        "status": data.get("status"),
        "source": data.get("source"),
        "score": data.get("score"),
        "search_source": source,
        "snippet": make_snippet(snippet_source),
    }


def make_snippet(text: str, length: int = 180) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    return compact[:length] + ("..." if len(compact) > length else "")


def content_hash(parts: Iterable[str]) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.encode("utf-8", errors="replace"))
        digest.update(b"\0")
    return digest.hexdigest()


def custom_fields_search_text(value: Any) -> str:
    custom_fields = parse_custom_fields(value)
    if not custom_fields:
        return ""
    return json.dumps(custom_fields, ensure_ascii=False, sort_keys=True, allow_nan=False)


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = {key: row[key] for key in row.keys()}
    if "custom_fields_json" in data:
        data["custom_fields"] = parse_custom_fields(data.pop("custom_fields_json"))
    if "owned_paths_json" in data:
        data["owned_paths"] = parse_owned_paths(data.pop("owned_paths_json"))
    return data


def workflow_run_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    data = row_to_dict(row)
    if data is None:
        return None
    return {field: data.get(field) for field in WORKFLOW_RUN_OUTPUT_FIELDS if field in data}
