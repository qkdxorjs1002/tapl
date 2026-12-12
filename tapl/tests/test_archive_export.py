from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat

import pytest

from taplctl import archive_export, cli, db, identity


@pytest.fixture(autouse=True)
def forbid_install(monkeypatch):
    def fail():
        pytest.fail("export-archive must not auto-install")

    monkeypatch.setattr(cli.tapl_install, "auto_install_if_needed", fail)


@pytest.fixture
def database():
    path = db.default_db_path()
    with closing(db.connect(path)) as conn:
        conn.executemany(
            "INSERT INTO workflow_runs(id,slug,status,created_at,updated_at) VALUES(?, 'shared', ?, 't', 't')",
            [("done", "archived"), ("missing-row", "archived"), ("next", "active"), ("waiting", "queued")],
        )
        conn.execute("INSERT INTO archives VALUES('archive-done', 'done', 'shared', 'saved', 't')")
        conn.commit()
    return path


def args(output, run_id="done"):
    return ["export-archive", "--run-id", run_id, "--output", str(output)]


def test_full_snapshot_includes_committed_wal_and_excludes_in_flight_changes(database, tmp_path, capsys):
    output = tmp_path / "private copy.bak"
    with closing(db.connect(database, existing_only=True)) as writer:
        writer.execute("UPDATE archives SET summary='in WAL'")
        writer.commit()
        assert Path(str(database) + "-wal").stat().st_size > 0
        writer.execute("UPDATE archives SET summary='uncommitted'")
        assert cli.main([*args(output), "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == {
            "ok": True, "operation": "export-archive", "db": str(database),
            "run_id": "done", "archive_id": "archive-done", "output": str(output),
        }
        assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert writer.execute("SELECT summary FROM archives").fetchone()[0] == "uncommitted"
    with closing(db.connect_readonly(output)) as snapshot:
        assert snapshot.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert snapshot.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert snapshot.execute("SELECT summary FROM archives").fetchone()[0] == "in WAL"
        assert snapshot.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 4
    assert list(tmp_path.iterdir()) == [output]
    if os.name != "nt":
        assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_local_override_and_output_formats(database, tmp_path, capsys):
    output = tmp_path / "a&b.db"
    assert cli.main(["--db", str(database), *args(output), "--agent"]) == 0
    text = capsys.readouterr().out
    assert "<run_id>done</run_id>" in text and "a&amp;b.db</output>" in text
    assert cli.main(args(tmp_path / "full.db")) == 0
    assert "full local database" in capsys.readouterr().out


@pytest.mark.parametrize("run_id", [" ", "absent", "shared", "archive-done", "next", "waiting", "missing-row"])
def test_requires_exact_archived_run_and_committed_archive_row(database, tmp_path, run_id, capsys):
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("INSERT INTO archives VALUES('bad', 'next', 'shared', '', 't')")
        writer.commit()
        writer.execute("INSERT INTO archives VALUES('pending', 'missing-row', 'shared', '', 't')")
        assert cli.main([*args(tmp_path / "out", run_id), "--json"]) == 1
        assert not json.loads(capsys.readouterr().out)["ok"]
    assert not list(tmp_path.iterdir())


def test_never_initializes_or_adopts_legacy_database(tmp_path):
    assert cli.main(args(tmp_path / "out")) == 1
    assert not identity.installation_id_path().exists()
    assert not Path(".tapl").exists()
    legacy = Path(".tapl/tapl.db")
    legacy.parent.mkdir()
    legacy.write_bytes(b"legacy")
    local = db.local_db_path(create_identity=True)
    assert cli.main(args(tmp_path / "out")) == 1
    assert legacy.read_bytes() == b"legacy" and not local.exists()
    with closing(sqlite3.connect(local)) as conn:
        conn.executescript("CREATE TABLE meta(key,value); INSERT INTO meta VALUES('schema_version','1');")
    before = local.read_bytes()
    assert cli.main(args(tmp_path / "out")) == 1
    assert local.read_bytes() == before
    assert not list(tmp_path.iterdir())


def test_refuses_foreign_db_and_symlink_source(database, tmp_path):
    peer = database.with_name("tapl-peer.db")
    peer.write_bytes(database.read_bytes())
    assert cli.main(["--db", str(peer), *args(tmp_path / "out")]) == 1
    database.unlink()
    database.symlink_to(peer)
    assert cli.main(args(tmp_path / "out")) == 1
    assert not list(tmp_path.iterdir())


def test_rejects_symlink_db_override_and_source_sidecars(database, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(database)
    assert cli.main(["--db", str(alias), *args(tmp_path / "out")]) == 1
    sidecar = Path(str(database) + "-shm")
    sidecar.symlink_to(tmp_path / "absent")
    assert cli.main(args(tmp_path / "out")) == 1
    assert sidecar.is_symlink() and list(tmp_path.iterdir()) == [alias]


@pytest.mark.parametrize("suffix", ["", "-wal", "-shm", "-journal"])
def test_rejects_existing_output_sidecars_and_dangling_links(database, tmp_path, suffix):
    output = tmp_path / "private.bak"
    occupied = Path(str(output) + suffix)
    occupied.write_text("keep")
    assert cli.main(args(output)) == 1
    assert occupied.read_text() == "keep"
    occupied.unlink()
    occupied.symlink_to(tmp_path / "absent")
    assert cli.main(args(output)) == 1
    assert occupied.is_symlink() and list(tmp_path.iterdir()) == [occupied]


def test_rejects_live_db_paths_and_sidecar_names(database, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(database.parent, target_is_directory=True)
    for output in (
        database, database.parent / "tapl.db", alias / "tapl-other.db",
        Path(str(database) + "-wal"), tmp_path / "elsewhere.db-shm", tmp_path / "foreign.db-journal",
    ):
        assert cli.main(args(output)) == 1
    assert list(database.parent.iterdir()) == [database]
    assert list(tmp_path.iterdir()) == [alias]


def test_verifies_staged_archive_before_publication(database, tmp_path, monkeypatch):
    original = db.WorkflowConnection.backup

    def inconsistent(self, target):
        original(self, target)
        target.execute("DELETE FROM archives")
        target.commit()

    monkeypatch.setattr(db.WorkflowConnection, "backup", inconsistent)
    assert cli.main(args(tmp_path / "out")) == 1
    assert not list(tmp_path.iterdir())


def test_late_collision_preserved_and_staging_cleaned(database, tmp_path, monkeypatch):
    output = tmp_path / "out"
    link = os.link

    def race(snapshot, destination):
        output.write_bytes(b"first")
        link(snapshot, destination)

    monkeypatch.setattr(archive_export.os, "link", race)
    assert cli.main(args(output)) == 1
    assert list(tmp_path.iterdir()) == [output] and output.read_bytes() == b"first"
