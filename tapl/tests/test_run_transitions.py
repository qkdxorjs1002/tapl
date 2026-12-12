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
