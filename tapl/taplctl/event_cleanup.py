"""Explicit, backup-first maintenance of archived local hook payloads."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any, Iterator

from . import db
from .event_payloads import COMPACTABLE_HOOK_EVENTS


def local_database(explicit: Path | None = None) -> Path:
    """Select this installation's existing local DB without creating identity."""
    path = db.local_db_path()
    if path is None or not path.is_file():
        raise ValueError("No existing installation-local TAPL database was found.")
    path = path.resolve()
    if explicit is not None and explicit.expanduser().resolve() != path:
        raise ValueError("compact-events only supports the installation-local database; foreign --db is refused.")
    return path


def _validate_schema(conn: sqlite3.Connection) -> None:
    for table, required in {
        "events": {"id", "run_id", "session_id", "event_type", "mode", "payload_json"},
        "workflow_runs": {"id", "session_id", "status"},
    }.items():
        columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not required <= columns:
            raise ValueError(f"Existing {table} schema does not support compact-events; no migration was performed.")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _candidates(conn: sqlite3.Connection, stats: dict[str, Any]) -> Iterator[tuple[str, int]]:
    # Keep the run lookup on its primary key. A join on both ownership columns
    # can produce a quadratic query plan on large event histories.
    names = ",".join("?" for _ in COMPACTABLE_HOOK_EVENTS)
    cursor = conn.execute(
        f"""SELECT e.id, e.event_type, e.payload_json FROM events e
        WHERE e.mode IN ('observe', 'enforce') AND e.event_type IN ({names})
        AND EXISTS (SELECT 1 FROM workflow_runs r WHERE r.id = e.run_id
                    AND r.status = 'archived' AND r.session_id = e.session_id)""",
        COMPACTABLE_HOOK_EVENTS,
    )
    try:
        for row in cursor:
            stats["eligible_events"] += 1
            raw = row["payload_json"]
            try:
                if not isinstance(raw, str):
                    raise ValueError("payload must be JSON text")
                payload = json.loads(raw, parse_constant=_reject_constant)
                if not isinstance(payload, dict):
                    raise ValueError("payload must be a JSON object")
                replacement = {"source": payload["source"]} if row["event_type"] == "SessionStart" and "source" in payload else {}
                # replacement reuses the exact parsed source object, so this
                # is canonical equality without reserializing verbose fields.
                if payload == replacement:
                    continue
                encoded = _canonical(replacement)
            except (ValueError, TypeError, OverflowError, RecursionError):
                stats["skipped_invalid_payloads"] += 1
                continue
            stats["candidate_events"] += 1
            stats["payload_bytes_before"] += len(raw.encode("utf-8"))
            stats["payload_bytes_after"] += len(encoded.encode("utf-8"))
            yield encoded, row["id"]
    finally:
        cursor.close()


def _backup(path: Path, destination: Path) -> None:
    # mkstemp's 0600 mode is retained when the complete backup is hard-linked
    # into place. Publication must fail even for dangling destination symlinks.
    if os.path.lexists(destination):
        raise FileExistsError(f"Backup already exists: {destination}")
    fd, name = tempfile.mkstemp(prefix=".tapl-event-backup-", suffix=".tmp", dir=destination.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        with closing(db.connect_readonly(path)) as source:
            with closing(sqlite3.connect(temporary)) as target:
                source.backup(target)
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise sqlite3.DatabaseError("Backup quick_check failed")
        with temporary.open("rb") as snapshot:
            os.fsync(snapshot.fileno())
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
        for suffix in ("-wal", "-shm", "-journal"):
            Path(str(temporary) + suffix).unlink(missing_ok=True)


def _maintenance(conn: sqlite3.Connection, *, changed: bool) -> bool:
    reclaimed = False
    if changed or conn.execute("PRAGMA freelist_count").fetchone()[0]:
        conn.execute("VACUUM")
        reclaimed = True
    if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal":
        result = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        if result[0]:
            raise sqlite3.OperationalError("WAL checkpoint is busy; retry compact-events --apply with the same backup path.")
    return reclaimed


def _file_sizes(path: Path) -> dict[str, int]:
    wal = Path(str(path) + "-wal")
    try:
        wal_bytes = wal.stat().st_size
    except FileNotFoundError:
        wal_bytes = 0
    return {"database_bytes": path.stat().st_size, "wal_bytes": wal_bytes}


def compact_events(path: Path, *, apply: bool = False, backup: Path | None = None) -> dict[str, Any]:
    """Compact an existing DB; callers enforce installation-local selection."""
    path = path.expanduser().resolve()
    if apply and backup is None:
        raise ValueError("--apply requires --backup PATH")
    destination = backup.expanduser().absolute() if backup is not None else None
    if destination is not None and destination.parent.resolve() == path.parent and (
        destination.name == "tapl.db" or (destination.name.startswith("tapl-") and destination.name.endswith(".db"))
    ):
        raise ValueError("Backup must not use a discoverable TAPL database filename; use a .bak path.")
    if destination is not None and (destination.resolve() == path or destination.resolve() in {
        Path(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")
    }):
        raise ValueError("Backup must be separate from the source database and its sidecars.")
    payload: dict[str, Any] = {
        "ok": True, "operation": "compact-events", "db": str(path), "dry_run": not apply,
        "eligible_events": 0, "candidate_events": 0, "skipped_invalid_payloads": 0,
        "payload_bytes_before": 0, "payload_bytes_after": 0, "updated_events": 0,
        "committed": False, "reclaimed_space": False, "backup": None,
    }
    connector = db.connect if apply else db.connect_readonly
    with closing(connector(path, **({"existing_only": True} if apply else {}))) as conn:
        _validate_schema(conn)
        payload["files_before"] = _file_sizes(path)
        if apply:
            conn.execute("BEGIN IMMEDIATE")
        try:
            # Count first so a no-op/reclamation retry never replaces or
            # unnecessarily creates a new backup.
            replacements = list(_candidates(conn, payload)) if apply else None
            if not apply:
                for _ in _candidates(conn, payload):
                    pass
            if apply and payload["candidate_events"]:
                assert destination is not None
                _backup(path, destination)
                payload["backup"] = str(destination)
                conn.executemany("UPDATE events SET payload_json = ? WHERE id = ?", replacements)
                payload["updated_events"] = payload["candidate_events"]
            if apply:
                conn.commit()
                payload["committed"] = True
        except BaseException:
            conn.rollback()
            raise
        if apply:
            try:
                payload["reclaimed_space"] = _maintenance(conn, changed=bool(payload["updated_events"]))
            except (sqlite3.Error, OSError) as exc:
                payload.update(ok=False, maintenance_error=str(exc), status="committed-maintenance-pending")
                if destination is not None and destination.is_file():
                    payload["backup"] = str(destination)
        payload["files_after"] = _file_sizes(path)
    payload["payload_bytes_saved"] = payload["payload_bytes_before"] - payload["payload_bytes_after"]
    return payload
