"""Small storage primitives shared by persistence and execution evidence."""

from __future__ import annotations

from datetime import datetime, timezone
import sqlite3


ACTIVE_EXECUTION_STATES = ("dispatched", "running")
DEFAULT_APPROVAL_KIND = "execution"
DEFAULT_REQUEST_SUMMARY = "New request"
RECORD_MODES = ("lightweight", "planned")
LIGHTWEIGHT_WORK_TYPES = ("answer", "investigation", "analysis", "planning")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connection_session_id(conn: sqlite3.Connection) -> str:
    return getattr(conn, "tapl_session_id", "")


def active_run(conn: sqlite3.Connection) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT * FROM workflow_runs
        WHERE status = 'active' AND session_id = ?
        ORDER BY updated_at DESC, created_at DESC
        LIMIT 1
        """,
        (connection_session_id(conn),),
    ).fetchone()


def latest_approval(
    conn: sqlite3.Connection,
    *,
    kind: str = DEFAULT_APPROVAL_KIND,
    run_id: str | None = None,
) -> sqlite3.Row | None:
    run = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone() if run_id else active_run(conn)
    if not run:
        return None
    return conn.execute(
        """
        SELECT *
        FROM approvals
        WHERE run_id = ? AND kind = ?
        ORDER BY decided_at DESC, id DESC
        LIMIT 1
        """,
        (run["id"], kind),
    ).fetchone()


def _elapsed_seconds(started_at: str, finished_at: str) -> float:
    return max(0.0, (datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)).total_seconds())
