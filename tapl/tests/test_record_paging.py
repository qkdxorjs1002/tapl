"""Bound record hydration and RUN labels without changing the public default."""

from contextlib import closing
import json
from unittest import mock

import pytest

from taplctl import db, history, viewer


def library(root, *, groups=3, per_group=6):
    local = db.default_db_path(root)
    with closing(db.connect(local)) as conn:
        for index in range(groups + 1):
            conn.execute("""
                INSERT INTO workflow_runs(id, session_id, slug, status, request_summary, result_summary, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, '2026-01-01', '2026-01-01')
            """, (f"run-{index:03}", f"session-{index}", f"slug-{index}", "active" if index == groups else "archived",
                  "요청" * 2048, "result" * 1024))
            if index != groups:
                conn.executemany("""
                    INSERT INTO items(run_id, stable_id, kind, title, body, created_at, updated_at)
                    VALUES (?, ?, 'finding', 'match %_', ?, '2026-01-01', ?)
                """, [(f"run-{index:03}", f"FIND-{n}", "body " * 500, f"2026-01-0{n % 2 + 1}")
                      for n in range(per_group)])
        conn.commit()
    return local, history.HistoryReader(root, local_db_path=local)


def test_compact_page_bounds_large_run_metadata_and_preserves_full_default(tmp_path):
    _, reader = library(tmp_path, groups=40)
    with mock.patch.object(db, "search_row", wraps=db.search_row) as hydrate:
        page = reader.list_records(offset=179, limit=3, compact=True)
        assert hydrate.call_count == 3
    full = reader.list_records(offset=179, limit=3)
    assert page["compact"] and "active_runs" not in page
    assert page["records"] == full["records"] and page["total"] == full["total"] == 240
    assert {r["id"] for r in page["runs"]} == {r["run_id"] for r in page["records"]}
    assert all(len(r["request_summary"]) == 160 and "result_summary" not in r
               and r["record_count"] == 6 for r in page["runs"])
    assert len(full["runs"]) == 41 and len(full["active_runs"]) == 1
    assert full["runs"][0]["result_summary"] == "result" * 1024
    assert len(json.dumps(page)) < len(json.dumps(full)) / 100
    assert reader.list_records(offset=1000000, compact=True)["runs"] == []
    selected = reader.list_records("absent", scope="run", run_id="run-040", compact=True)
    assert selected["records"] == [] and selected["total"] == 0
    assert [(r["id"], r["record_count"]) for r in selected["runs"]] == [("run-040", 0)]
    with pytest.raises(history.HistoryError, match="boolean"):
        reader.list_records(compact="true")


def test_federated_keys_merge_ties_before_reading_bodies(tmp_path):
    local, reader = library(tmp_path)
    peer = local.with_name("tapl-peer.db")
    peer.write_bytes(local.read_bytes())
    broken = local.with_name("tapl-broken.db")
    broken.write_bytes(b"not sqlite")
    rows = []
    with mock.patch.object(db, "search_row", wraps=db.search_row) as hydrate:
        for offset in range(0, 40, 5):
            page = reader.list_records("%_", compact=True, offset=offset, limit=5)
            assert page["total"] == 36
            assert [e["source_db"] for e in page["source_errors"]] == [broken.name]
            assert {(r["source_db"], r["id"]) for r in page["runs"]} == {
                (r["source_db"], r["run_id"]) for r in page["records"]}
            rows.extend(page["records"])
        assert hydrate.call_count == len(rows) == 36
    assert len({(r["source_db"], r["id"]) for r in rows}) == 36
    assert rows == sorted(rows, key=lambda r: (-int(r["updated_at"][-1]), r["source_db"], r["run_id"], r["id"]))
    assert reader.list_records(offset=19, limit=4)["records"] == rows[19:23]


def test_viewer_keeps_off_page_and_empty_groups_with_short_labels(tmp_path):
    local, _ = library(tmp_path)
    app = viewer.ViewerApplication(default_workspace=tmp_path)
    page = app.handle_message({"command": "records", "limit": 1, "offset": 7})["view"]
    assert len(page["records"]) == 1
    assert [(r["id"], r["record_count"]) for r in page["runs"]] == [
        ("run-000", 6), ("run-001", 6), ("run-002", 6), ("run-003", 0)]
    assert page["active_runs"][0]["id"] == "run-003"
    assert all(len(r["request_summary"]) == 160 and "result_summary" not in r
               for r in page["runs"] + page["active_runs"])
    exact = app.handle_message({"command": "openRun", "runId": "run-000", "source_db": local.name})["view"]
    assert exact["snapshot"]["run"]["result_summary"] == "result" * 1024


def test_failed_source_during_merge_does_not_consume_page_slots(tmp_path, monkeypatch):
    local, reader = library(tmp_path)
    expected = reader.list_records(offset=2, limit=4, compact=True)
    peer = local.with_name("tapl-peer.db")
    peer.write_bytes(local.read_bytes())
    keys = db.record_keys

    def interrupted(conn, query, limit):
        if conn.execute("PRAGMA database_list").fetchone()["file"] == str(peer.resolve()):
            yield {"updated_at": "2027-01-01", "id": 1}
            raise OSError("interrupted")
        yield from keys(conn, query, limit)

    monkeypatch.setattr(db, "record_keys", interrupted)
    page = reader.list_records(offset=2, limit=4, compact=True)
    assert page["records"] == expected["records"] and page["total"] == expected["total"]
    assert [error["source_db"] for error in page["source_errors"]] == [peer.name]
