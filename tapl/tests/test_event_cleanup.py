from __future__ import annotations

import json
import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

import pytest

from taplctl import cli, db, event_cleanup
from taplctl.event_payloads import COMPACTABLE_HOOK_EVENTS


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "history.db"
    with closing(db.connect(path)) as conn:
        for run_id, owner, status in (
            ("old", "owner", "archived"),
            ("other-old", "other-owner", "archived"),
            ("current", "owner", "active"),
            ("queued", "owner", "queued"),
        ):
            conn.execute(
                "INSERT INTO workflow_runs(id,session_id,slug,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (run_id, owner, run_id, status, "created", "updated"),
            )
        conn.commit()
    return path


def insert(path, *, event_type="PreToolUse", payload='{"verbose":"text"}', mode="observe", run_id="old", owner="owner"):
    with closing(sqlite3.connect(path)) as conn:
        row = conn.execute(
            "INSERT INTO events(run_id,session_id,event_type,tool_name,mode,payload_json,message,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (run_id, owner, event_type, "tool", mode, payload, "keep message", "keep timestamp"),
        )
        conn.commit()
        return row.lastrowid


def rows(path, table="events"):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()


def test_preview_apply_backup_and_idempotence_preserve_history(database, tmp_path):
    for event in COMPACTABLE_HOOK_EVENTS:
        insert(database, event_type=event, payload=json.dumps({"source": None, "data": "x" * 20000}))
    before = rows(database)
    runs_before = rows(database, "workflow_runs")
    preview = event_cleanup.compact_events(database)
    assert preview["candidate_events"] == 7
    assert preview["updated_events"] == 0
    assert preview["payload_bytes_saved"] > 130000
    assert rows(database) == before
    backup = tmp_path / "before.bak"
    applied = event_cleanup.compact_events(database, apply=True, backup=backup)
    assert applied["ok"] and applied["committed"]
    assert applied["updated_events"] == 7
    assert applied["backup"] == str(backup)
    assert rows(backup) == before
    assert rows(database, "workflow_runs") == runs_before
    if os.name != "nt":
        assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    after = rows(database)
    with closing(sqlite3.connect(database)) as conn:
        columns = [row[1] for row in conn.execute("PRAGMA table_info(events)")]
        payload_column = columns.index("payload_json")
    for old, new in zip(before, after):
        assert old[:payload_column] + old[payload_column + 1:] == new[:payload_column] + new[payload_column + 1:]
        expected = {"source": None} if new[columns.index("event_type")] == "SessionStart" else {}
        assert json.loads(new[payload_column]) == expected
    repeated = event_cleanup.compact_events(database, apply=True, backup=backup)
    assert repeated["ok"] and repeated["updated_events"] == 0
    assert rows(backup) == before
    assert rows(database) == after


@pytest.mark.parametrize("source", [None, False, 12, 1.25, "resume", [1, "x"], {"nested": [True, None]}])
def test_session_start_keeps_exact_source_value(database, tmp_path, source):
    insert(database, event_type="SessionStart", payload=json.dumps({"source": source, "transcript": "remove"}), mode="enforce")
    event_cleanup.compact_events(database, apply=True, backup=tmp_path / "before.bak")
    with closing(sqlite3.connect(database)) as conn:
        payload = json.loads(conn.execute("SELECT payload_json FROM events").fetchone()[0])
    assert json.dumps(payload, sort_keys=True) == json.dumps({"source": source}, sort_keys=True)


def test_only_exact_hook_mode_owner_and_archived_object_payloads_are_compacted(database, tmp_path):
    insert(database, mode="enforce")
    insert(database, run_id="other-old", owner="other-owner", event_type="PostToolUse")
    untouched = []
    for kwargs in (
        {"run_id": "current"}, {"run_id": "queued"}, {"run_id": None},
        {"owner": "other-owner"}, {"event_type": "pretooluse"},
        {"event_type": "execution_start"}, {"event_type": "SessionEnd"},
        {"event_type": "UnknownFutureHook"}, {"mode": "record"}, {"mode": "bad"},
        {"payload": "[1,2]"}, {"payload": "null"}, {"payload": "broken"},
        {"payload": '{"x":NaN}'}, {"payload": '"text"'},
    ):
        untouched.append(insert(database, **kwargs))
    before = {row[0]: row for row in rows(database)}
    result = event_cleanup.compact_events(database, apply=True, backup=tmp_path / "before.bak")
    assert result["candidate_events"] == 2
    assert result["skipped_invalid_payloads"] == 5
    after = {row[0]: row for row in rows(database)}
    assert all(after[event_id] == before[event_id] for event_id in untouched)


def test_canonical_noop_does_not_rewrite_json_or_create_backup(database, tmp_path):
    insert(database, payload="{  }")
    insert(database, event_type="SessionStart", payload='{ "source": { "b": 1, "a": false } }')
    before = rows(database)
    backup = tmp_path / "not-created.bak"
    result = event_cleanup.compact_events(database, apply=True, backup=backup)
    assert result["candidate_events"] == 0
    assert rows(database) == before
    assert not backup.exists()


@pytest.mark.parametrize("existing_kind", ["file", "symlink"])
def test_existing_backup_is_never_overwritten(database, tmp_path, existing_kind):
    insert(database)
    before = rows(database)
    backup = tmp_path / "existing.bak"
    if existing_kind == "file":
        backup.write_text("keep")
    else:
        backup.symlink_to(tmp_path / "absent")
    with pytest.raises(FileExistsError):
        event_cleanup.compact_events(database, apply=True, backup=backup)
    assert rows(database) == before
    if existing_kind == "file":
        assert backup.read_text() == "keep"
    else:
        assert backup.is_symlink() and not backup.exists()
    assert not list(tmp_path.glob(".tapl-event-backup-*"))


def test_backup_failure_rolls_back_without_touching_events(database, tmp_path, monkeypatch):
    insert(database)
    before = rows(database)
    def fail(*args):
        raise OSError("backup failed")
    monkeypatch.setattr(event_cleanup.os, "link", fail)
    with pytest.raises(OSError, match="backup failed"):
        event_cleanup.compact_events(database, apply=True, backup=tmp_path / "before.bak")
    assert rows(database) == before
    assert not list(tmp_path.glob(".tapl-event-backup-*"))


def test_backup_includes_committed_wal_snapshot(database, tmp_path):
    with closing(db.connect(database, existing_only=True)):
        insert(database, payload='{"committed_in_wal":"keep in backup"}')
        assert Path(str(database) + "-wal").stat().st_size > 0
        before = rows(database)
        backup = tmp_path / "wal-snapshot.bak"
        result = event_cleanup.compact_events(database, apply=True, backup=backup)
        assert result["ok"] and rows(backup) == before


def test_writer_lock_failure_is_bounded_and_creates_no_backup(database, tmp_path, monkeypatch):
    insert(database)
    before = rows(database)
    original = db.connect
    def short_timeout(*args, **kwargs):
        conn = original(*args, **kwargs)
        conn.execute("PRAGMA busy_timeout = 30")
        return conn
    monkeypatch.setattr(db, "connect", short_timeout)
    backup = tmp_path / "locked.bak"
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            event_cleanup.compact_events(database, apply=True, backup=backup)
    assert not backup.exists()
    assert rows(database) == before


def test_update_failure_rolls_back_all_rows_and_preserves_backup(database, tmp_path):
    insert(database)
    failing_id = insert(database, event_type="PostToolUse")
    before = rows(database)
    with closing(sqlite3.connect(database)) as conn:
        conn.execute(f"CREATE TRIGGER refuse_cleanup BEFORE UPDATE ON events WHEN old.id={failing_id} BEGIN SELECT RAISE(ABORT,'injected failure'); END")
        conn.commit()
    backup = tmp_path / "before.bak"
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        event_cleanup.compact_events(database, apply=True, backup=backup)
    assert rows(database) == before
    assert rows(backup) == before


def test_maintenance_failure_reports_committed_changes_and_retry_reclaims(database, tmp_path, monkeypatch):
    insert(database, payload=json.dumps({"large": "x" * 1_000_000}))
    backup = tmp_path / "before.bak"
    original = event_cleanup._maintenance
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("injected vacuum failure")
    monkeypatch.setattr(event_cleanup, "_maintenance", fail)
    result = event_cleanup.compact_events(database, apply=True, backup=backup)
    assert not result["ok"] and result["committed"] and result["updated_events"] == 1
    assert result["status"] == "committed-maintenance-pending"
    assert result["backup"] == str(backup)
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] > 0
    monkeypatch.setattr(event_cleanup, "_maintenance", original)
    result = event_cleanup.compact_events(database, apply=True, backup=backup)
    assert result["ok"] and result["updated_events"] == 0 and result["reclaimed_space"]
    assert database.stat().st_size < backup.stat().st_size / 2


def test_busy_wal_checkpoint_can_be_retried_after_vacuum(database, tmp_path, monkeypatch):
    insert(database, payload=json.dumps({"large": "x" * 100000}))
    original = db.connect
    def short_timeout(*args, **kwargs):
        conn = original(*args, **kwargs)
        conn.execute("PRAGMA busy_timeout = 30")
        return conn
    monkeypatch.setattr(db, "connect", short_timeout)
    backup = tmp_path / "before.bak"
    with closing(sqlite3.connect(database)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM events").fetchall()
        result = event_cleanup.compact_events(database, apply=True, backup=backup)
        assert result["committed"] and not result["ok"]
        assert "checkpoint is busy" in result["maintenance_error"]
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("PRAGMA freelist_count").fetchone()[0] == 0
    result = event_cleanup.compact_events(database, apply=True, backup=backup)
    assert result["ok"] and result["candidate_events"] == 0
    wal = Path(str(database) + "-wal")
    assert not wal.exists() or wal.stat().st_size == 0


def test_missing_or_old_database_is_not_initialized_or_migrated(tmp_path):
    absent = tmp_path / "absent.db"
    with pytest.raises(sqlite3.Error):
        event_cleanup.compact_events(absent, apply=True, backup=tmp_path / "backup.bak")
    assert not absent.exists()
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)")
        conn.execute("INSERT INTO meta VALUES('schema_version','1')")
        conn.commit()
    before = path.read_bytes()
    for apply in (False, True):
        with pytest.raises(db.ReadOnlySchemaError):
            event_cleanup.compact_events(path, apply=apply, backup=tmp_path / "backup.bak")
    assert path.read_bytes() == before


def test_local_selection_rejects_foreign_and_never_initializes(database, tmp_path, monkeypatch):
    monkeypatch.setattr(db, "local_db_path", lambda: database)
    assert event_cleanup.local_database(database) == database.resolve()
    with pytest.raises(ValueError, match="foreign --db"):
        event_cleanup.local_database(tmp_path / "foreign.db")
    monkeypatch.setattr(db, "local_db_path", lambda: None)
    with pytest.raises(ValueError, match="No existing"):
        event_cleanup.local_database()


def test_source_sidecars_and_discoverable_backups_are_rejected(database):
    for backup in (database, Path(str(database) + "-wal"), database.parent / "tapl.db", database.parent / "tapl-other.db"):
        with pytest.raises(ValueError, match="Backup must"):
            event_cleanup.compact_events(database, apply=True, backup=backup)


def test_cli_defaults_to_preview_and_skips_install(database, tmp_path, monkeypatch, capsys):
    insert(database)
    monkeypatch.setattr(db, "local_db_path", lambda: database)
    def fail_install():
        pytest.fail("compact-events must not auto-install")
    monkeypatch.setattr(cli.tapl_install, "auto_install_if_needed", fail_install)
    assert cli.main(["compact-events", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"]
    assert cli.main(["compact-events", "--apply", "--json"]) == 1
    assert "--backup" in json.loads(capsys.readouterr().out)["error"]
    assert cli.main(["--db", str(tmp_path / "foreign.db"), "compact-events", "--json"]) == 1
    assert "foreign --db" in json.loads(capsys.readouterr().out)["error"]
    backup = tmp_path / "before.bak"
    assert cli.main(["--db", str(database), "compact-events", "--apply", "--backup", str(backup), "--agent"]) == 0
    assert "<updated_events>1</updated_events>" in capsys.readouterr().out


def test_cli_maintenance_failure_is_nonzero_with_counts(database, tmp_path, monkeypatch, capsys):
    insert(database)
    monkeypatch.setattr(db, "local_db_path", lambda: database)
    def fail(*args, **kwargs):
        raise sqlite3.OperationalError("busy")
    monkeypatch.setattr(event_cleanup, "_maintenance", fail)
    backup = tmp_path / "before.bak"
    assert cli.main(["compact-events", "--apply", "--backup", str(backup), "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["committed"] and result["updated_events"] == 1
    assert result["backup"] == str(backup)
