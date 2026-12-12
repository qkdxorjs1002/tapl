"""Tool diagnostics cannot dirty archived workflow state or decide access."""

from contextlib import closing
import sqlite3

import pytest

from taplctl import db, hooks, observations
from taplctl.application import WorkflowApplication


def handle(conn, event, command="git status --short"):
    return hooks.handle_event(conn, event=event, mode="enforce", tool="Bash",
                              payload={"tool_input": {"command": command}})


def test_read_verification_leaves_archived_database_unchanged(tmp_path):
    app = WorkflowApplication(tmp_path, session_id="owner")
    first = app.summarize_run("Verify", work_type="answer", workflow_mode="fast")["active_run"]["id"]
    app.finish_run("Complete", expected_run_id=first, memory_review={"decision": "skip", "reason": "Test"})
    app.finish_archive("first", expected_run_id=first)
    before = app.db_path.read_bytes()
    with app._connection() as conn:
        baseline = conn.total_changes
        for event in ("PreToolUse", "PermissionRequest", "PostToolUse", "Stop"):
            assert not handle(conn, event)["block"]
        assert handle(conn, "PreToolUse", "git add -- .tapl/example.db")["block"]
        assert conn.total_changes == baseline
        assert all(row["event_type"] not in observations.TOOL_EVENTS for row in db.recent_events(conn, run_id=first))
    assert before == app.db_path.read_bytes()
    recent = app.get_status(include_events=True, events_limit=5)["recent_events"]
    assert [row["event_type"] for row in recent] == [
        "PreToolUse", "Stop", "PostToolUse", "PermissionRequest", "PreToolUse",
    ]
    assert all(row["run_id"] is None for row in recent)
    assert "git add" not in str(recent)


def test_local_diagnostics_are_bounded_scoped_and_not_exported(tmp_path, monkeypatch):
    monkeypatch.setattr(observations, "LIMIT", 3)
    path = tmp_path / "first.db"
    with closing(db.connect(path, session_id="a")) as conn:
        first = db.ensure_active_run(conn)["id"]
        db.record_event(conn, event_type="UserPromptSubmit")
        for i in range(5):
            handle(conn, "PostToolUse", f"echo private-{i}")
        db.record_event(conn, event_type="PostCompact")
        assert [row["event_type"] for row in db.recent_events(conn, run_id=first)] == [
            "PostCompact", "PostToolUse", "PostToolUse", "PostToolUse", "UserPromptSubmit",
        ]
        assert not db.recent_events(conn, run_id="another")
        assert not db.recent_events(conn, limit=0)
        assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 2
        with closing(sqlite3.connect(tmp_path / "copy.db")) as copy:
            conn.backup(copy)
    assert b"private-" not in observations._path().read_bytes()
    with closing(db.connect_readonly(path, session_id="b")) as conn:
        assert not db.recent_events(conn)
    with closing(db.connect_readonly(tmp_path / "copy.db", session_id="a")) as conn:
        assert [r["event_type"] for r in db.recent_events(conn)] == ["PostCompact", "UserPromptSubmit"]


@pytest.mark.parametrize("failure", ["unavailable", "corrupt"])
def test_diagnostic_failure_preserves_gate_and_never_writes_workflow_fallback(tmp_path, failure):
    with closing(db.connect(tmp_path / "history.db", session_id="owner")) as conn:
        path = observations._path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if failure == "unavailable":
            path.mkdir()
        else:
            path.write_bytes(b"unreadable diagnostic file")
        assert handle(conn, "PreToolUse", "git add .")["block"]
        assert not handle(conn, "PreToolUse")["block"]
        assert not db.recent_events(conn)
        assert not conn.execute("SELECT 1 FROM events").fetchone()


def test_gate_reads_one_snapshot_without_timing_history_or_inventory(tmp_path):
    with closing(db.connect(tmp_path / "history.db", session_id="owner")) as conn:
        db.ensure_active_run(conn, request_summary="Work")
        db.upsert_plan(conn, plan_id="PLAN-001", title="Plan", status="Finalized")
        def trace():
            queries = []
            conn.set_trace_callback(queries.append)
            try:
                assert handle(conn, "PreToolUse", "git add .")["block"]
            finally:
                conn.set_trace_callback(None)
            statements = [" ".join(query.lower().split()) for query in queries]
            assert statements.count("begin") == statements.count("commit") == 1
            assert all("task_timing" not in query and "from archives" not in query for query in statements)
            return len(statements)
        db.upsert_task(conn, task_id="TASK-001", title="First", status="Pending", spec_id="PLAN-001")
        cost = trace()
        for i in range(2, 52):
            db.upsert_task(conn, task_id=f"TASK-{i:03}", title="Next", status="Pending", spec_id="PLAN-001")
        assert trace() == cost
