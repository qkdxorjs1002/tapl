"""Bounded, best-effort diagnostic events. Never used for workflow decisions."""

from __future__ import annotations

from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
from typing import Any

from .storage_core import connection_session_id, utc_now


LIMIT = 2048
TOOL_EVENTS = {"PreToolUse", "PostToolUse", "PermissionRequest"}


def _path() -> Path:
    path = Path.home() / ".tapl" / "observations.sqlite3"
    if path.parent.is_symlink() or any(Path(str(path) + ext).is_symlink()
                                       for ext in ("", "-journal", "-wal", "-shm")):
        raise OSError("Unsafe diagnostic database path")
    return path


def _source(conn: sqlite3.Connection) -> str:
    filename = conn.execute("PRAGMA database_list").fetchone()[2]
    if not filename:
        raise OSError("No on-disk source for diagnostics")
    return hashlib.sha256(filename.encode()).hexdigest()


def record(conn: sqlite3.Connection, *, run_id: str | None, event: str,
           tool: str | None, mode: str, message: str) -> None:
    """Keep tool observations out of a tracked DB, including after archive."""
    try:
        source = _source(conn)
        owner = connection_session_id(conn)
        # Order observations relative to durable events even within one second.
        anchor = conn.execute("SELECT coalesce(max(id), 0) FROM events").fetchone()[0]
        path = _path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.exists():
            path.touch(mode=0o600, exist_ok=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0.05)) as log, log:
            log.execute("""CREATE TABLE IF NOT EXISTS observations (
                id INTEGER PRIMARY KEY, source TEXT, session_id TEXT, run_id TEXT, anchor INTEGER,
                event_type TEXT, tool_name TEXT, mode TEXT, message TEXT, created_at TEXT
            )""")
            log.execute(
                "INSERT INTO observations VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                (source, owner, run_id, anchor, event, tool[:200] if tool else None, mode, message[:2000], utc_now()),
            )
            log.execute("DELETE FROM observations WHERE id <= last_insert_rowid() - ?", (LIMIT,))
    except (OSError, sqlite3.Error):
        # An unavailable diagnostic sink must never change a permission decision.
        return


def recent(conn: sqlite3.Connection, durable: list[dict[str, Any]], *,
           run_id: str | None, limit: int) -> list[dict[str, Any]]:
    """Merge display-only rows with the exact same database, session and RUN scope."""
    if limit <= 0:
        return []
    try:
        path = _path()
        if not path.is_file():
            return durable
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as log:
            log.row_factory = sqlite3.Row
            rows = log.execute(
                "SELECT -id AS id, run_id, session_id, event_type, tool_name, mode, '{}' AS payload_json, "
                "message, created_at, anchor FROM observations WHERE source=? AND session_id=? "
                "AND (? IS NULL OR run_id=?) ORDER BY observations.id DESC LIMIT ?",
                (_source(conn), connection_session_id(conn), run_id, run_id, limit),
            ).fetchall()
        # Stable sorting keeps the newest observation first at each anchor.
        merged = [dict(row) for row in rows] + durable
        merged.sort(key=lambda row: row.get("anchor", row["id"]), reverse=True)
        for row in merged:
            row.pop("anchor", None)
        return merged[:limit]
    except (OSError, sqlite3.Error):
        return durable
