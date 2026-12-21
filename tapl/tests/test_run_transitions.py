"""End-to-end ordering regressions for MCP and host lifecycle events."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from mcp import Client
import pytest

from taplctl import db, hooks, mcp_server
from taplctl.application import WorkflowApplication, WorkflowApplicationError


@pytest.fixture
def app(tmp_path):
    db.initialize_workspace(tmp_path)
    (tmp_path / ".tapl/config.toml").write_text("[recall]\nenabled=false\n[subagents]\nenabled=false\nsetup_complete=true\n")
    return WorkflowApplication(tmp_path, session_id="owner")


def event(app, name, mode="observe", **payload):
    with app._connection() as conn:
        return hooks.handle_event(conn, event=name, mode=mode, tool=None,
                                  payload={"session_id": "owner", **payload}, tapl_settings=app._settings())


def split(app, work_type="answer"):
    event(app, "UserPromptSubmit", turn_id="a")
    return app.split_run([
        dict(key="a", summary="First", work_type="answer", workflow_mode="fast"),
        dict(key="b", summary="Second", work_type=work_type,
             workflow_mode="fast" if work_type == "answer" else "strict"),
        dict(key="c", summary="Third", work_type="analysis", workflow_mode="standard", depends_on=["b"]),
    ])["active_run"]["id"]


@pytest.mark.parametrize("mode", ["observe", "enforce"])
@pytest.mark.parametrize("kind", ["answer", "implementation"])
def test_stop_after_mcp_archive_does_not_consume_next_run(app, mode, kind):
    first = split(app, kind)
    app.finish_run("First result", expected_run_id=first)
    second = app.finish_archive("first", expected_run_id=first)["next_active_run"]
    stopped = event(app, "Stop", mode, last_assistant_message="First response")
    assert "archive" not in stopped
    state = app.get_status()
    assert state["active_run"]["id"] == second["id"]
    assert not state["active_run"]["result_summary"]
    assert state["queued_runs"][0]["waiting_on"] == ["b"]


def test_repeated_mcp_archive_cannot_move_the_queue(app):
    first = split(app)

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=app.workspace_root)) as client:
            owner = {"session_id": "owner", "expected_run_id": first}
            finished = await client.call_tool("tapl_finish_run", {**owner, "result": "First result"})
            assert not finished.is_error
            request = {**owner, "slug": "first"}
            ok = await client.call_tool("tapl_finish_archive", request)
            assert not ok.is_error, ok.content
            second = ok.structured_content["next_active_run"]["id"]
            stale = await client.call_tool("tapl_finish_archive", request)
            assert stale.is_error and "stale_run" in str(stale.content)
            assert app.get_status()["active_run"]["id"] == second

    asyncio.run(exercise())


def test_concurrent_archive_has_one_winner_and_never_skips_a_child(app):
    first = split(app)
    app.finish_run("Confirmed", expected_run_id=first)
    barrier = Barrier(2)

    def archive():
        barrier.wait(timeout=5)
        try:
            return app.finish_archive("same", expected_run_id=first)["archive"]["run_id"]
        except WorkflowApplicationError as exc:
            assert "stale_run" in str(exc)
            return "stale"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: archive(), range(2)))
    assert set(results) == {first, "stale"}
    state = app.get_status()
    assert state["active_run"]["split_key"] == "b"
    assert state["counts"]["archives"] == 1
    assert state["queued_runs"][0]["waiting_on"] == ["b"]


def test_wrong_owner_and_invalid_targets_cannot_finish_or_archive(app):
    first = split(app)
    other = WorkflowApplication(app.workspace_root, session_id="other")
    foreign = other.summarize_run("Unrelated")["active_run"]["id"]
    for operation in (app.finish_run, app.finish_archive):
        with pytest.raises(TypeError, match="expected_run_id"):
            operation("missing")
        for target in ("", "  ", None, foreign):
            with pytest.raises(WorkflowApplicationError, match="stale_run"):
                operation("wrong", expected_run_id=target)
    for owner, run_id in ((app, first), (other, foreign)):
        run = owner.get_status()["active_run"]
        assert run["id"] == run_id and not run["result_summary"]


def test_rollback_covers_archive_and_queued_activation(app):
    first = split(app)
    with app._connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        db.archive_active_run(conn, expected_run_id=first, slug="nested")
        assert db.active_run(conn)["split_key"] == "b"
        conn.rollback()
        assert db.active_run(conn)["id"] == first
        assert not db.list_archives(conn)


def test_old_stop_after_new_turn_and_helper_cannot_close_child(app):
    first = split(app)
    app.finish_run("Confirmed", expected_run_id=first)
    second = app.finish_archive("first", expected_run_id=first)["next_active_run"]["id"]
    event(app, "UserPromptSubmit", turn_id="b")
    event(app, "UserPromptSubmit", turn_id="sub", agent_id="worker")
    for extra in ({"agent_id": "worker", "turn_id": "b"}, {"turn_id": "a"}, {},
                  {"turn_id": "b", "run_id": first}):
        assert "archive" not in event(app, "Stop", last_assistant_message="Wrong answer", **extra)
    assert app.get_status()["active_run"]["id"] == second
    assert "archive" not in event(app, "Stop", turn_id="b", last_assistant_message="Reply alone")
    app.finish_run("Right answer", expected_run_id=second)
    assert "archive" not in event(app, "Stop", turn_id="a", last_assistant_message="Late")
    assert "archive" not in event(app, "Stop", last_assistant_message="Unbound")
    closed = event(app, "Stop", turn_id="b", last_assistant_message="Right answer")
    assert app.get_status()["active_run"]["split_key"] == "c"
    assert closed["archive"]["run_id"] == second
    assert "Right answer" in closed["archive"]["summary"]


def test_missing_turn_id_does_not_suppress_enforcement(app):
    event(app, "UserPromptSubmit", turn_id="pending")
    app.summarize_run("Work", work_type="implementation")
    app.apply_plan("PLAN-001", status="Finalized")
    app.create_task("TASK-001", "Work", "PLAN-001", "Goal", "Act", "Verify")
    app.record_approval(decision="approved", source="explicit_user", prompt="Do it")
    assert event(app, "Stop", "enforce", last_assistant_message="Incomplete")["block"]


def test_prompt_and_mcp_agree_on_ready_archive_and_result_wins(app):
    first = split(app)
    app.finish_run("Persisted", expected_run_id=first)
    assert app.get_next_actions()["recommendations"][0]["name"] == "archive-run"
    assert "tapl_finish_archive" in " ".join(app.get_context()["next_actions"])
    archive = event(app, "Stop", turn_id="a", last_assistant_message="Unrelated")["archive"]
    assert "Persisted" in archive["summary"] and "Unrelated" not in archive["summary"]
    assert "archive" not in event(app, "Stop", turn_id="a", last_assistant_message="Late")


def test_stop_event_and_archive_are_atomic(app, monkeypatch):
    first = split(app)
    app.finish_run("Confirmed", expected_run_id=first)

    def interrupt(*args, **kwargs):
        raise RuntimeError("event interrupted")

    monkeypatch.setattr(db, "record_event", interrupt)
    with pytest.raises(RuntimeError, match="event interrupted"):
        event(app, "Stop", turn_id="a")
    state = app.get_status()
    assert state["active_run"]["id"] == first
    assert state["counts"]["archives"] == 0


@pytest.mark.parametrize("mode", ["observe", "enforce"])
@pytest.mark.parametrize("kind", [None, "answer", "analysis", "planning", "implementation"])
def test_interrupt_cleans_only_the_current_empty_run(app, mode, kind):
    (app.workspace_root / ".tapl/config.toml").write_text("[recall]\nenabled=true\n")
    event(app, "UserPromptSubmit", mode, turn_id="cancel-me")
    if kind:
        app.summarize_run("Just a title", work_type=kind)
    run_id = app.get_status()["active_run"]["id"]
    outcome = event(app, "Interrupt", mode, turn_id="cancel-me", prompt="not stored")
    assert outcome["deleted_run_id"] == run_id and not outcome["block"]
    assert "archive" not in outcome and app.get_status()["active_run"] is None
    assert "deleted_run_id" not in event(app, "Interrupt", mode, turn_id="cancel-me")
    with app._connection() as conn:
        assert not conn.execute("SELECT 1 FROM workflow_runs").fetchone()
        assert not db.list_archives(conn) and not conn.execute("PRAGMA foreign_key_check").fetchall()
        evidence = conn.execute("SELECT * FROM events WHERE event_type='Interrupt'").fetchall()
        assert len(evidence) == 1 and evidence[0]["run_id"] is None
        assert "not stored" not in evidence[0]["payload_json"] and "cancel-me" not in evidence[0]["payload_json"]
    event(app, "UserPromptSubmit", mode, turn_id="new")
    assert app.get_status()["active_run"]["id"] != run_id


def test_interrupt_needs_strict_latest_turn_owner_and_active_run(app):
    event(app, "UserPromptSubmit", turn_id="old")
    event(app, "UserPromptSubmit", turn_id="current")
    before = app.get_status()["active_run"]
    for extra in ({}, {"turn_id": ""}, {"turn_id": "old"}, {"turn_id": "current", "run_id": "other"},
                  {"turn_id": "current", "agent_id": "helper"}, {"turn_id": "current", "hook_event_name": "Stop"}):
        assert "deleted_run_id" not in event(app, "Interrupt", **extra)
    with pytest.raises(ValueError, match="another session"):
        event(app, "Interrupt", turn_id="current", session_id="other")
    other = WorkflowApplication(app.workspace_root, session_id="other")
    with other._connection() as conn:
        outcome = hooks.handle_event(conn, event="Interrupt", mode="observe", tool=None,
                                     payload={"session_id": "other", "turn_id": "current"})
        assert "deleted_run_id" not in outcome
    with app._connection() as conn:
        for payload in ({}, {"turn_id": "current"}):
            result = hooks.handle_event(conn, event="Interrupt", mode="observe", payload=payload, tool=None)
            assert "deleted_run_id" not in result
        conn.execute("UPDATE events SET payload_json='{}' WHERE event_type='UserPromptSubmit'")
        conn.commit()
    assert "deleted_run_id" not in event(app, "Interrupt", turn_id="current")
    assert app.get_status()["active_run"] == before


@pytest.mark.parametrize("reason", ["plan", "finding", "result", "approval", "references", "memory",
                                     "batch", "unknown", "split", "unbound"])
def test_interrupt_preserves_nonempty_or_unbound_work(app, reason):
    if reason == "split":
        split(app)
    else:
        if reason != "unbound":
            event(app, "UserPromptSubmit", turn_id="a")
        app.summarize_run("Keep it", work_type="implementation")
    run_id = app.get_status()["active_run"]["id"]
    if reason == "plan":
        app.apply_plan(title="Draft work")
    elif reason == "finding":
        app.add_finding("Actual observation")
    elif reason == "result":
        app.finish_run("Saved", expected_run_id=run_id)
    elif reason == "approval":
        # Legacy approvals can predate a plan. New clients require a finalized plan.
        with app._connection() as conn:
            conn.execute("INSERT INTO approvals(run_id,kind,decided_at) VALUES(?,'execution',?)",
                         (run_id, db.utc_now()))
            conn.commit()
    elif reason == "batch":
        with app._connection() as conn:
            conn.execute("INSERT INTO execution_batches(id,run_id,parallel_group,state,created_at) VALUES('b',?,'g','active',?)",
                         (run_id, db.utc_now()))
            conn.commit()
    elif reason in {"references", "memory", "unknown"}:
        with app._connection() as conn:
            db.record_event(conn, event_type={"references": "run_references_used", "memory": "memory_reviewed",
                                              "unknown": "future_evidence"}[reason], mode="write")
    assert "deleted_run_id" not in event(app, "Interrupt", turn_id="a")
    assert app.get_status()["active_run"]["id"] == run_id


def test_interrupt_cleanup_and_audit_roll_back_together(app, monkeypatch):
    event(app, "UserPromptSubmit", turn_id="a")
    before = app.get_status()["active_run"]
    with monkeypatch.context() as patch:
        def fail(*args, **kwargs):
            raise RuntimeError("audit failed")
        patch.setattr(db, "record_event", fail)
        with pytest.raises(RuntimeError, match="audit failed"):
            event(app, "Interrupt", turn_id="a")
    assert app.get_status()["active_run"] == before
    assert event(app, "Interrupt", turn_id="a")["deleted_run_id"] == before["id"]


def test_duplicate_interrupt_racing_new_prompt_cannot_delete_new_turn(app):
    event(app, "UserPromptSubmit", turn_id="a")
    barrier = Barrier(3)

    def invoke(kind, turn_id):
        barrier.wait(timeout=5)
        return event(app, kind, turn_id=turn_id)

    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(invoke, "Interrupt", "a")
        duplicate = pool.submit(invoke, "Interrupt", "a")
        successor = pool.submit(invoke, "UserPromptSubmit", "b")
        successor.result()
        assert sum("deleted_run_id" in f.result() for f in (first, duplicate)) <= 1
    assert app.get_status()["active_run"]
    assert event(app, "Interrupt", turn_id="b")["deleted_run_id"]
