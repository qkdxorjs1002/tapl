"""Export a complete local database snapshot gated by a committed archive."""

from __future__ import annotations

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Any

from . import db, event_cleanup


_SIDECARS = ("-wal", "-shm", "-journal")


def _check_destination(path: Path) -> None:
    name = path.name.casefold()
    if path.parent.name.casefold() == ".tapl" and name.endswith(".db"):
        raise ValueError("Do not export to .tapl/*.db. Use a separate .bak path.")
    if name.endswith(_SIDECARS):
        raise ValueError("The export path must not be a SQLite sidecar.")
    for suffix in ("", *_SIDECARS):
        candidate = Path(str(path) + suffix)
        if os.path.lexists(candidate):
            raise FileExistsError(f"Export path or SQLite sidecar already exists: {candidate}")


def _archive_id(conn: sqlite3.Connection, run_id: str) -> str:
    row = conn.execute(
        """SELECT a.id FROM archives a JOIN workflow_runs r ON r.id = a.run_id
           WHERE r.id = ? AND r.status = 'archived'""",
        (run_id,),
    ).fetchone()
    if not row or not row[0]:
        raise ValueError(f"No committed archive for run ID {run_id!r} in the local database.")
    return row[0]


def export_archive(*, run_id: str, output: Path, explicit: Path | None = None) -> dict[str, Any]:
    if not run_id.strip():
        raise ValueError("--run-id must be non-empty.")
    path = event_cleanup.local_database()
    if explicit is not None:
        explicit = explicit.expanduser()
        if explicit.is_symlink() or explicit.resolve() != path:
            raise ValueError("Refusing symlink or foreign --db. Use the installation-local database.")
    if any(Path(str(path) + suffix).is_symlink() for suffix in _SIDECARS):
        raise ValueError("Refusing symlink SQLite sidecars for the local database.")

    output = output.expanduser().absolute()
    # Resolve the directory only. Following a dangling destination symlink
    # would turn a collision into a write at an unrelated path.
    output = output.parent.resolve(strict=True) / output.name
    _check_destination(output)
    with tempfile.TemporaryDirectory(prefix=".tapl-export-", dir=output.parent) as staging:
        snapshot = Path(staging) / "snapshot"
        with closing(db.connect_readonly(path)) as source:
            archive_id = _archive_id(source, run_id)
            snapshot.touch(mode=0o600, exist_ok=False)
            with closing(sqlite3.connect(snapshot)) as target:
                source.backup(target)
                # Keep the copy usable as a single file in a read-only directory.
                if target.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
                    raise sqlite3.DatabaseError("Could not make a standalone snapshot.")
                if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise sqlite3.DatabaseError("Snapshot quick_check failed.")
                if _archive_id(target, run_id) != archive_id:
                    raise sqlite3.DatabaseError("Snapshot archive does not match the source.")
        with snapshot.open("r+b") as handle:
            os.fsync(handle.fileno())
        _check_destination(output)
        # Atomic no-clobber publication, including concurrent exporters.
        os.link(snapshot, output)
    return {
        "ok": True, "operation": "export-archive", "db": str(path),
        "run_id": run_id, "archive_id": archive_id, "output": str(output),
    }
