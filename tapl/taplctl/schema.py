"""SQLite schema creation, migrations and version-specific data repair."""

from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import uuid

from . import memory_cues, memory_search
from .storage_core import ACTIVE_EXECUTION_STATES, RECORD_MODES, _elapsed_seconds, utc_now


SCHEMA_VERSION = 16
READONLY_SCHEMA_VERSIONS = (14, 15, 16)


def schema_current(conn: sqlite3.Connection) -> bool:
    """Version is published last. Normal WAL readers need no writer lock."""
    # Older builds could publish the same version without the session proof
    # index. Both session indexes also witness their required owner columns.
    found = conn.execute(
        "SELECT count(*) FROM sqlite_master WHERE (type='table' AND name='meta') "
        "OR (type='index' AND name IN ('idx_events_session_type_id','idx_session_active_run'))"
    ).fetchone()[0]
    if found != 3:
        return False
    version = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    return version is not None and version[0] == str(SCHEMA_VERSION)


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
          key TEXT PRIMARY KEY,
          value TEXT NOT NULL
        )
        """
    )
    schema_version_row = conn.execute(
        "SELECT value FROM meta WHERE key = 'schema_version'"
    ).fetchone()
    if schema_version_row is not None:
        try:
            stored_schema_version = int(schema_version_row["value"])
        except (TypeError, ValueError) as exc:
            raise RuntimeError("database schema_version is not a valid integer") from exc
        if stored_schema_version > SCHEMA_VERSION:
            raise RuntimeError(
                "database schema version "
                f"{stored_schema_version} is newer than supported version {SCHEMA_VERSION}"
            )
        if stored_schema_version < 11:
            backup_before_memory_migration(conn)
        elif stored_schema_version < 12:
            backup_before_memory_migration(conn, target_version=12)
        if stored_schema_version < 14:
            backup_before_memory_migration(conn, target_version=14)
        if stored_schema_version < 15:
            backup_before_memory_migration(conn, target_version=15)
        elif stored_schema_version == 15:
            backup_before_memory_migration(conn, target_version=16)

    migrated_legacy_record_mode = migrate_legacy_workflow_mode(conn)

    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS workflow_runs (
          id TEXT PRIMARY KEY,
          session_id TEXT NOT NULL DEFAULT '',
          slug TEXT NOT NULL,
          status TEXT NOT NULL,
          request_summary TEXT NOT NULL DEFAULT '',
          result_summary TEXT NOT NULL DEFAULT '',
          work_type TEXT NOT NULL DEFAULT 'mixed'
            CHECK (work_type IN ('answer', 'investigation', 'analysis', 'planning', 'implementation', 'mixed')),
          workflow_mode TEXT NOT NULL DEFAULT 'standard'
            CHECK (workflow_mode IN ('fast', 'standard', 'strict')),
          record_mode TEXT NOT NULL DEFAULT 'planned'
            CHECK (record_mode IN ('lightweight', 'planned')),
          split_group_id TEXT NOT NULL DEFAULT '',
          split_key TEXT NOT NULL DEFAULT '',
          split_position INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          archived_at TEXT
        );

        CREATE TABLE IF NOT EXISTS items (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
          stable_id TEXT NOT NULL,
          kind TEXT NOT NULL,
          title TEXT NOT NULL,
          body TEXT NOT NULL DEFAULT '',
          raw_text TEXT NOT NULL DEFAULT '',
          custom_fields_json TEXT NOT NULL DEFAULT '{}',
          status TEXT,
          source TEXT,
          archived INTEGER NOT NULL DEFAULT 0,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          UNIQUE(run_id, kind, stable_id)
        );

        CREATE TABLE IF NOT EXISTS tasks (
          item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
          task_id TEXT NOT NULL,
          spec_id TEXT,
          goal TEXT NOT NULL DEFAULT '',
          action TEXT NOT NULL DEFAULT '',
          verification TEXT NOT NULL DEFAULT '',
          result TEXT NOT NULL DEFAULT '',
          blocker TEXT NOT NULL DEFAULT '',
          next_action TEXT NOT NULL DEFAULT '',
          execution_mode TEXT NOT NULL DEFAULT 'sequential'
            CHECK (execution_mode IN ('sequential', 'parallel')),
          executor_kind TEXT NOT NULL DEFAULT 'main'
            CHECK (executor_kind IN ('main', 'subagent')),
          parallel_group TEXT NOT NULL DEFAULT '',
          owned_paths_json TEXT NOT NULL DEFAULT '[]'
        );

        CREATE TABLE IF NOT EXISTS task_timing (
          task_item_id INTEGER PRIMARY KEY REFERENCES tasks(item_id) ON DELETE CASCADE,
          started_at TEXT NOT NULL,
          finished_at TEXT,
          elapsed_seconds REAL NOT NULL DEFAULT 0,
          running_since TEXT
        );

        CREATE TABLE IF NOT EXISTS plans (
          item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
          plan_id TEXT NOT NULL,
          summary TEXT NOT NULL DEFAULT '',
          objective TEXT NOT NULL DEFAULT '',
          requirements_trace TEXT NOT NULL DEFAULT '',
          selected_approach TEXT NOT NULL DEFAULT '',
          affected_files TEXT NOT NULL DEFAULT '',
          execution_order TEXT NOT NULL DEFAULT '',
          risks TEXT NOT NULL DEFAULT '',
          validation TEXT NOT NULL DEFAULT '',
          approval_needs TEXT NOT NULL DEFAULT '',
          notes TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS findings (
          item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
          related_ids TEXT NOT NULL DEFAULT '',
          impact TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS approvals (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT REFERENCES workflow_runs(id) ON DELETE SET NULL,
          kind TEXT NOT NULL,
          prompt TEXT NOT NULL DEFAULT '',
          decision TEXT NOT NULL DEFAULT '',
          source TEXT NOT NULL DEFAULT 'unspecified',
          decided_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS archives (
          id TEXT PRIMARY KEY,
          run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
          slug TEXT NOT NULL,
          summary TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          run_id TEXT REFERENCES workflow_runs(id) ON DELETE SET NULL,
          event_type TEXT NOT NULL,
          tool_name TEXT,
          mode TEXT NOT NULL DEFAULT 'observe',
          payload_json TEXT NOT NULL DEFAULT '{}',
          message TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS embedding_jobs (
          item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
          content_hash TEXT NOT NULL,
          state TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS task_dependencies (
          task_item_id INTEGER NOT NULL REFERENCES tasks(item_id) ON DELETE CASCADE,
          dependency_item_id INTEGER NOT NULL REFERENCES tasks(item_id) ON DELETE CASCADE,
          PRIMARY KEY(task_item_id, dependency_item_id),
          CHECK(task_item_id <> dependency_item_id)
        );

        CREATE TABLE IF NOT EXISTS workflow_run_dependencies (
          run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
          dependency_run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
          PRIMARY KEY(run_id, dependency_run_id),
          CHECK(run_id <> dependency_run_id)
        );

        CREATE TABLE IF NOT EXISTS execution_batches (
          id TEXT PRIMARY KEY,
          run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
          parallel_group TEXT NOT NULL,
          state TEXT NOT NULL,
          failure_policy TEXT NOT NULL DEFAULT 'continue',
          approval_id INTEGER REFERENCES approvals(id) ON DELETE SET NULL,
          created_at TEXT NOT NULL,
          finished_at TEXT
        );

        CREATE TABLE IF NOT EXISTS task_executions (
          id TEXT PRIMARY KEY,
          batch_id TEXT NOT NULL REFERENCES execution_batches(id) ON DELETE CASCADE,
          task_item_id INTEGER NOT NULL REFERENCES tasks(item_id) ON DELETE CASCADE,
          state TEXT NOT NULL,
          executor_ref TEXT NOT NULL DEFAULT '',
          model TEXT NOT NULL DEFAULT '',
          reasoning_effort TEXT NOT NULL DEFAULT '',
          result TEXT NOT NULL DEFAULT '',
          error TEXT NOT NULL DEFAULT '',
          started_at TEXT NOT NULL,
          finished_at TEXT,
          UNIQUE(batch_id, task_item_id)
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS items_fts
          USING fts5(stable_id, kind, title, body);

        CREATE TABLE IF NOT EXISTS memories (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          memory_id TEXT NOT NULL UNIQUE,
          created_run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
          slot INTEGER NOT NULL CHECK (slot IN (1, 2)),
          source_run_id TEXT NOT NULL REFERENCES workflow_runs(id) ON DELETE CASCADE,
          source_item_id INTEGER REFERENCES items(id) ON DELETE CASCADE,
          cues_json TEXT NOT NULL DEFAULT '[]',
          note TEXT NOT NULL,
          fingerprint TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'active'
            CHECK (state IN ('active', 'superseded', 'deleted')),
          revision INTEGER NOT NULL DEFAULT 1 CHECK (revision > 0),
          replaces_memory_id TEXT,
          created_at TEXT NOT NULL,
          content_updated_at TEXT NOT NULL,
          last_reinforced_at TEXT,
          half_life_days REAL NOT NULL DEFAULT 7
            CHECK (half_life_days >= 7 AND half_life_days <= 90),
          last_reinforced_run_id TEXT,
          UNIQUE(created_run_id, slot)
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(cue, note);
        CREATE TRIGGER IF NOT EXISTS memories_delete_fts
          AFTER DELETE ON memories BEGIN
            DELETE FROM memory_fts WHERE rowid = old.id;
          END;
        CREATE INDEX IF NOT EXISTS idx_memories_state ON memories(state, id);
        CREATE INDEX IF NOT EXISTS idx_memories_fingerprint ON memories(fingerprint);
        CREATE INDEX IF NOT EXISTS idx_memories_source ON memories(source_run_id, source_item_id);
        CREATE INDEX IF NOT EXISTS idx_events_run_type ON events(run_id, event_type);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_capture_slot
          ON events(run_id, json_extract(payload_json, '$.slot'))
          WHERE event_type = 'memory_capture';
        CREATE UNIQUE INDEX IF NOT EXISTS idx_memory_recall_attempt
          ON events(run_id) WHERE event_type = 'memory_recall_attempted';
        CREATE INDEX IF NOT EXISTS idx_memory_event_fingerprint
          ON events(json_extract(payload_json, '$.fingerprint'))
          WHERE event_type IN ('memory_capture', 'memory_deleted', 'memory_updated');

        CREATE INDEX IF NOT EXISTS idx_items_kind_status ON items(kind, status);
        CREATE INDEX IF NOT EXISTS idx_items_run_kind ON items(run_id, kind);
        CREATE INDEX IF NOT EXISTS idx_runs_status ON workflow_runs(status);
        CREATE INDEX IF NOT EXISTS idx_events_created_at ON events(created_at);
        CREATE INDEX IF NOT EXISTS idx_task_dependencies_dependency
          ON task_dependencies(dependency_item_id);
        CREATE INDEX IF NOT EXISTS idx_run_dependencies_dependency
          ON workflow_run_dependencies(dependency_run_id);
        CREATE INDEX IF NOT EXISTS idx_execution_batches_run_state
          ON execution_batches(run_id, state);
        CREATE INDEX IF NOT EXISTS idx_task_executions_batch_state
          ON task_executions(batch_id, state);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_task_executions_active_task
          ON task_executions(task_item_id)
          WHERE state IN ('dispatched', 'running');
        """
    )

    ensure_column(conn, "workflow_runs", "result_summary", "TEXT NOT NULL DEFAULT ''")
    ensure_column(
        conn,
        "workflow_runs",
        "work_type",
        "TEXT NOT NULL DEFAULT 'mixed' CHECK (work_type IN ('answer', 'investigation', 'analysis', 'planning', 'implementation', 'mixed'))",
    )
    ensure_column(
        conn,
        "workflow_runs",
        "workflow_mode",
        "TEXT NOT NULL DEFAULT 'standard' CHECK (workflow_mode IN ('fast', 'standard', 'strict'))",
    )
    ensure_column(
        conn,
        "workflow_runs",
        "record_mode",
        "TEXT NOT NULL DEFAULT 'planned' CHECK (record_mode IN ('lightweight', 'planned'))",
    )
    ensure_column(conn, "workflow_runs", "split_group_id", "TEXT NOT NULL DEFAULT ''")
    ensure_column(conn, "workflow_runs", "split_key", "TEXT NOT NULL DEFAULT ''")
    ensure_column(conn, "workflow_runs", "split_position", "INTEGER NOT NULL DEFAULT 0")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runs_split_queue "
        "ON workflow_runs(status, split_group_id, split_position)"
    )
    if migrated_legacy_record_mode:
        conn.execute(
            """
            UPDATE workflow_runs
            SET work_type = CASE record_mode WHEN 'lightweight' THEN 'answer' ELSE 'mixed' END,
                workflow_mode = CASE record_mode WHEN 'lightweight' THEN 'fast' ELSE 'standard' END
            """
        )
    ensure_column(conn, "approvals", "source", "TEXT NOT NULL DEFAULT 'unspecified'")
    ensure_column(conn, "items", "custom_fields_json", "TEXT NOT NULL DEFAULT '{}'")
    ensure_column(
        conn,
        "tasks",
        "execution_mode",
        "TEXT NOT NULL DEFAULT 'sequential' CHECK (execution_mode IN ('sequential', 'parallel'))",
    )
    ensure_column(
        conn,
        "tasks",
        "executor_kind",
        "TEXT NOT NULL DEFAULT 'main' CHECK (executor_kind IN ('main', 'subagent'))",
    )
    ensure_column(conn, "tasks", "parallel_group", "TEXT NOT NULL DEFAULT ''")
    ensure_column(conn, "tasks", "owned_paths_json", "TEXT NOT NULL DEFAULT '[]'")
    backfill_task_timing_from_executions(conn)
    drop_column(conn, "tasks", "required_subagent")
    backfill_plan_rows(conn)
    ensure_column(conn, "workflow_runs", "session_id", "TEXT NOT NULL DEFAULT ''")
    ensure_column(conn, "events", "session_id", "TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_session_type_id ON events(session_id, event_type, id)")
    dedupe_active_runs(conn)
    conn.execute("DROP INDEX IF EXISTS idx_single_active_run")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_session_active_run ON workflow_runs(session_id) WHERE status = 'active'"
    )
    try:
        # Acquire a writer lock before rechecking: another connection may have
        # migrated while this connection was executing the idempotent DDL.
        conn.execute("UPDATE meta SET value=value WHERE key='schema_version'")
        current = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        if current is not None and int(current["value"]) > SCHEMA_VERSION:
            raise RuntimeError("database schema version is newer than supported")
        if current is None or int(current["value"]) < 12:
            conn.execute("DELETE FROM memory_fts")
            for row in conn.execute("SELECT id,cues_json,note FROM memories WHERE state!='deleted'"):
                conn.execute("INSERT INTO memory_fts(rowid,cue,note) VALUES(?,?,?)",
                             (row["id"], memory_search.indexed_cues(json.loads(row["cues_json"])), row["note"]))
        memory_cues.ensure_catalog(conn, backfill=current is None or int(current["value"]) < 15)
        conn.execute(
            "CREATE TABLE IF NOT EXISTS item_requirements ("
            "item_id INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE, "
            "data TEXT NOT NULL CHECK(json_valid(data)))"
        )
        set_schema_version(conn, SCHEMA_VERSION)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def backup_before_memory_migration(conn: sqlite3.Connection, *, target_version: int = 11) -> Path | None:
    """Keep one consistent pre-migration backup, including committed WAL contents.

    Use an independent read snapshot: migrate() may also be called by a client
    with uncommitted changes, which must not be committed just for a backup.
    Publish only a complete backup, without replacing another migrator's copy.
    """
    main = next((row for row in conn.execute("PRAGMA database_list") if row["name"] == "main"), None)
    if main is None or not main["file"]:
        return None
    path = Path(main["file"])
    backup_path = path.with_name(f"{path.name}.pre-v{target_version}.bak")
    if backup_path.exists():
        return backup_path
    temporary = backup_path.with_name(f"{backup_path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as source:
            source.execute("BEGIN")
            version = source.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            if version is None or int(version[0]) >= target_version:
                return None
            with closing(sqlite3.connect(temporary)) as target:
                source.backup(target)
        try:
            os.link(temporary, backup_path)
        except FileExistsError:
            pass
        return backup_path
    finally:
        temporary.unlink(missing_ok=True)


def ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise


def migrate_legacy_workflow_mode(conn: sqlite3.Connection) -> bool:
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'workflow_runs'"
    ).fetchone()
    if table is None:
        return False
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(workflow_runs)")}
    if "record_mode" in columns or "workflow_mode" not in columns:
        return False
    values = {
        str(row["workflow_mode"])
        for row in conn.execute("SELECT DISTINCT workflow_mode FROM workflow_runs")
    }
    if not values.issubset(set(RECORD_MODES)):
        return False
    conn.execute("ALTER TABLE workflow_runs RENAME COLUMN workflow_mode TO record_mode")
    return True


def drop_column(conn: sqlite3.Connection, table: str, column: str) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column in existing:
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")


def backfill_plan_rows(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        INSERT INTO plans(item_id, plan_id, notes)
        SELECT i.id, i.stable_id, i.body
        FROM items i
        LEFT JOIN plans p ON p.item_id = i.id
        WHERE i.kind = 'plan'
          AND p.item_id IS NULL
        """
    )


def set_schema_version(conn: sqlite3.Connection, version: int) -> None:
    conn.execute(
        """
        INSERT INTO meta(key, value) VALUES('schema_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        WHERE CAST(meta.value AS INTEGER) < CAST(excluded.value AS INTEGER)
        """,
        (str(version),),
    )


def dedupe_active_runs(conn: sqlite3.Connection) -> None:
    rows = conn.execute(
        """
        SELECT r.*,
          (SELECT COUNT(*) FROM items i WHERE i.run_id = r.id) AS item_count
        FROM workflow_runs r
        WHERE r.status = 'active'
        ORDER BY item_count DESC, r.updated_at DESC, r.created_at DESC
        """
    ).fetchall()
    seen: set[str] = set()
    now = utc_now()
    for row in rows:
        owner = str(row["session_id"])
        if owner not in seen:
            seen.add(owner)
            continue
        conn.execute(
            "UPDATE workflow_runs SET status = 'archived', archived_at = ?, updated_at = ? WHERE id = ?",
            (now, now, row["id"]),
        )


def backfill_task_timing_from_executions(conn: sqlite3.Connection) -> None:
    """Recover only intervals documented by existing parallel executions."""
    for item in conn.execute(
        "SELECT DISTINCT task_item_id FROM task_executions WHERE task_item_id NOT IN "
        "(SELECT task_item_id FROM task_timing)"
    ):
        executions = conn.execute(
            "SELECT state, started_at, finished_at FROM task_executions WHERE task_item_id = ? ORDER BY started_at, id",
            (item["task_item_id"],),
        ).fetchall()
        task = conn.execute("SELECT status FROM items WHERE id = ?", (item["task_item_id"],)).fetchone()
        if not task or not executions:
            continue
        closed = [row for row in executions if row["finished_at"]]
        active = [row for row in executions if not row["finished_at"] and row["state"] in ACTIVE_EXECUTION_STATES]
        if not closed and not (task["status"] == "In Progress" and active):
            continue
        elapsed = sum(_elapsed_seconds(row["started_at"], row["finished_at"]) for row in closed)
        running_since = active[-1]["started_at"] if task["status"] == "In Progress" and active else None
        finished_at = closed[-1]["finished_at"] if not running_since and closed else None
        conn.execute(
            "INSERT INTO task_timing(task_item_id, started_at, finished_at, elapsed_seconds, running_since) "
            "VALUES(?, ?, ?, ?, ?)",
            (item["task_item_id"], executions[0]["started_at"], finished_at, elapsed, running_since),
        )
