"""End-to-end invariants for tasks under a host-managed execution approval."""

import asyncio

import pytest
from mcp import Client

from taplctl import context, db, hooks, mcp_server, validation
from taplctl.application import WorkflowApplication, WorkflowApplicationError

A, B, C = "TASK-001", "TASK-002", "TASK-003"
MODELS = {key: {"model": "model-A", "reasoning_effort": "high"} for key in (B, C)}
INVALID = (ValueError, WorkflowApplicationError)


@pytest.fixture
def app(tmp_path):
    (tmp_path / ".git").mkdir()
    db.initialize_workspace(tmp_path)
    (tmp_path / ".tapl/config.toml").write_text(
        '[subagents]\nenabled=true\nsetup_complete=true\n[subagents.models]\n"model-A"=["high"]\n'
    )
    app = WorkflowApplication(tmp_path, session_id="test")
    with app._connection() as conn:
        db.ensure_active_run(conn)
        db.record_event(conn, event_type="UserPromptSubmit", payload={"turn_id": "test"})
    app.summarize_run("Test workflow", work_type="implementation", workflow_mode="strict")
    app.apply_plan("PLAN-001", title="Plan", status="Finalized")
    return app


def approve(app):
    app.record_approval(decision="approved", prompt="Implement the plan", source="explicit_user")


def create(app, key, dependencies=None, paths=None):
    extra = {} if paths is None else dict(
        execution_mode="parallel", executor_kind="subagent", parallel_group="group", owned_paths=paths,
    )
    app.create_task(key, key, "PLAN-001", "Goal", "Action", "Check", depends_on=dependencies, **extra)


def complete(app, key, **kwargs):
    app.settle_task(key, status="Completed", result="Done", verification="Passed", **kwargs)


def test_failed_dependency_write_is_atomic(app):
    create(app, A)
    with pytest.raises(INVALID):
        create(app, B, [C])
    with app._connection() as conn:
        assert db.get_active_task(conn, B) is None
    create(app, B, [A])
    with pytest.raises(INVALID):
        create(app, A, [B])
    with app._connection() as conn:
        assert db.get_task_dependencies(conn, A) == []
        assert db.get_task_dependencies(conn, B) == [A]


def test_completion_requires_approved_active_task(app):
    create(app, A)
    create(app, B, [A])
    with pytest.raises(INVALID):
        complete(app, B)
    approve(app)
    with pytest.raises(INVALID):
        complete(app, A)
    with pytest.raises(INVALID):
        app.start_task(B)
    app.start_task(A)
    with pytest.raises(INVALID):
        create(app, A)
    complete(app, A)
    with pytest.raises(INVALID):
        create(app, A)
    app.start_task(B)
    complete(app, B)


def test_exclusive_sequential_start(app):
    approve(app)
    create(app, A)
    create(app, B)
    app.start_task(A)
    with pytest.raises(INVALID):
        app.start_task(B)


@pytest.mark.parametrize("paths", [[], ["."], ["../outside"], ["src"]])
def test_dispatch_requires_exclusive_paths(app, paths):
    approve(app)
    create(app, C, paths=["src/a.py"])
    with pytest.raises(INVALID):
        create(app, B, paths=paths)
        app.dispatch_tasks([B, C], execution_metadata=MODELS)


def test_mcp_dispatch_checks_selection_and_keeps_optional_fields_and_retries(app, tmp_path):
    approve(app)
    create(app, B, paths=["src"])
    create(app, C, paths=["tests"])

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=tmp_path)) as client:
            args = dict(session_id="test", task_ids=[B, C], batch_id="stable")
            for invalid in ({"execution_decision": MODELS[B]}, {"model": "model-A"},
                            {"model": "model-A", "reasoning_effort": "low"}):
                response = await client.call_tool(
                    "tapl_dispatch_tasks", {**args, "execution_metadata": {**MODELS, B: invalid}},
                )
                assert response.is_error
                assert not app.get_status()["active_batches"]

            metadata = {key: dict(value, profile="bounded", model_reason="Fits this task")
                        for key, value in MODELS.items()}
            result = await client.call_tool("tapl_dispatch_tasks", {**args, "execution_metadata": metadata})
            assert not result.is_error
            executions = result.structured_content["executions"]
            assert {entry["task_id"] for entry in executions} == {B, C}
            for entry in executions:
                fields = entry["custom_fields"]
                assert fields["SubAgent Model"] == "model-A (high)"
                assert fields["Execution Decision"]["model_reason"] == "Fits this task"
                assert fields["Task Profile"]["name"] == "bounded"
            retry = await client.call_tool("tapl_dispatch_tasks", args)
            assert not retry.is_error
            assert retry.structured_content["executions"] == executions

    asyncio.run(exercise())


def test_dispatch_requires_current_selection_and_execution(app):
    approve(app)
    create(app, B, paths=["src"])
    create(app, C, paths=["tests"])
    for models in (None, {**MODELS, B: dict(model="model-Z", reasoning_effort="high")}):
        with pytest.raises(INVALID):
            app.dispatch_tasks([B, C], execution_metadata=models)
    manifest = app.dispatch_tasks([B, C], execution_metadata=MODELS)
    with pytest.raises(INVALID):
        create(app, B)
    app.recover_batch(manifest["batch"]["batch_id"], reason="Simulated interruption")
    with pytest.raises(INVALID):
        complete(app, B)


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("dependency", [A, B, C])
def test_failed_rewrite_preserves_items_fts_timing_and_graph(app, nested, dependency):
    create(app, A)
    create(app, B, [A])
    with app._connection() as conn:
        def snapshot():
            tables = ("items", "items_fts", "tasks", "task_dependencies", "task_timing")
            return {name: conn.execute(f"SELECT * FROM {name}").fetchall() for name in tables}

        if nested:
            conn.execute("BEGIN IMMEDIATE")
        before = snapshot()
        with pytest.raises(ValueError, match="itself|cycle|unknown"):
            db.upsert_task(conn, task_id=A, title="Uncommitted", status="In Progress",
                           custom_fields={"extra": "test"}, depends_on=[dependency])
        assert conn.in_transaction == nested
        assert snapshot() == before


def test_create_cannot_replace_running_or_completed_work(app):
    approve(app)
    create(app, A)
    app.start_task(A)
    for state in ("In Progress", "Completed"):
        with pytest.raises(WorkflowApplicationError, match="Cannot recreate"):
            create(app, A)
        with app._connection() as conn:
            item = db.get_active_task(conn, A)
            assert item["status"] == state
            if state == "Completed":
                assert item["result"] == "Done"
        if state == "In Progress":
            complete(app, A)


def test_resume_requires_current_start_evidence_and_clears_blocker(app):
    approve(app)
    create(app, A)
    create(app, B)
    with pytest.raises(INVALID, match="earlier"):
        app.start_task(B)
    app.start_task(A)
    app.settle_task(A, status="Blocked", blocker="Wait", next_action="Retry")
    app.start_task(A)
    for key in ("verification", "result"):
        values = {"verification": "Tests passed", "result": "Fixed", key: " "}
        with pytest.raises(INVALID, match=key):
            app.settle_task(A, status="Completed", **values)
    app.apply_plan("PLAN-001", objective="New requirement")
    with pytest.raises(ValueError, match="execution approval"):
        complete(app, A)
    approve(app)
    with pytest.raises(ValueError, match="Start a task"):
        complete(app, A)
    app.start_task(A)
    complete(app, A)
    with app._connection() as conn:
        task = db.get_active_task(conn, A)
        assert not task["blocker"] and not task["next_action"]


def test_parallel_approval_change_requires_recovery(app):
    approve(app)
    create(app, B, paths=["src"])
    create(app, C, paths=["docs"])
    dispatch = app.dispatch_tasks([B, C], execution_metadata=MODELS, batch_id="first")
    execution_id = dispatch["executions"][0]["execution_id"]
    assert app.dispatch_tasks([B, C], batch_id="first") == dispatch
    app.apply_plan("PLAN-001", objective="Changed")
    approve(app)
    with pytest.raises(ValueError, match="Start a task"):
        complete(app, B, execution_id=execution_id)
    app.recover_batch("first", reason="Scope changed")
    tasks = app.get_status(full=True)["tasks"]
    assert all("SubAgent Model" not in task["custom_fields"] for task in tasks)
    with pytest.raises(INVALID):
        app.dispatch_tasks([B, C])
    for key in (B, C):
        app.create_task(key, key, "PLAN-001", "Goal", "Action", "Check",
                        execution_mode="sequential", executor_kind="main")
        app.start_task(key)
        complete(app, key)


def test_batch_cannot_mix_with_sequential_task(app):
    approve(app)
    create(app, A)
    create(app, B, paths=["src"])
    create(app, C, paths=["tests"])
    app.start_task(A)
    with pytest.raises(INVALID, match="active task"):
        app.dispatch_tasks([B, C], execution_metadata=MODELS)
    complete(app, A)
    with pytest.raises(INVALID, match="reasoning_effort"):
        app.dispatch_tasks([B, C], execution_metadata={**MODELS, C: dict(model="model-A", reasoning_effort="low")})
    assert not app.get_status()["active_batches"]


@pytest.mark.parametrize("status", ["Pending", "Blocked", "Completed"])
@pytest.mark.parametrize("overlap", [True, False])
def test_mcp_hook_and_dispatch_agree_on_readiness(app, status, overlap):
    approve(app)
    create(app, A)
    create(app, B, [A], ["src"])
    create(app, C, [A], ["src/a" if overlap else "tests"])
    if status != "Pending":
        app.start_task(A)
        if status == "Completed":
            complete(app, A)
        else:
            app.settle_task(A, status="Blocked", blocker="Unavailable", next_action="Retry")
    with app._connection() as conn:
        state = db.status_payload(conn)
        issues = validation.validate_workflow_state(state)["issues"]
        assert not any(issue["code"] == "unmet_task_dependency" for issue in issues)
        action = context.task_execution_next_action(state)
    name = app.get_next_actions()["recommendations"][0]["name"]
    expected = status == "Completed" and not overlap
    assert (name == "dispatch-parallel-tasks") == expected
    assert ("tapl_dispatch_tasks" in action) == expected
    assert (name == "start-task") == (status == "Pending")
    if expected:
        assert app.dispatch_tasks([B, C], execution_metadata=MODELS)["ok"]
    else:
        with pytest.raises(INVALID):
            app.dispatch_tasks([B, C], execution_metadata=MODELS)


def test_rejection_holds_mcp_and_hook(app):
    create(app, A)
    app.record_approval(decision="rejected", prompt="Do not run", source="explicit_user")
    assert app.get_next_actions()["recommendations"][0]["name"] == "await-user-confirmation"
    actions = " ".join(app.get_context(event="UserPromptSubmit")["next_actions"])
    assert "rejected" in actions and "tapl_approve_execution" not in actions


@pytest.mark.parametrize("mode", ["observe", "enforce"])
def test_stop_waits_for_memory_review_without_archive(app, mode):
    approve(app)
    for key in (A, B):
        create(app, key)
        app.start_task(key)
        complete(app, key)
    run_id = app.get_status()["active_run"]["id"]
    app.finish_run("Finished", expected_run_id=run_id, memory_review={"decision": "capture"})
    assert app.get_next_actions()["recommendations"][0]["name"] == "review-memory"
    with app._connection() as conn:
        stop = hooks.handle_event(conn, event="Stop", mode=mode, tool=None, payload={}, tapl_settings=app._settings())
        assert stop["block"] == (mode == "enforce")
        assert "memory_review" in stop["message"]
        assert "archive" not in stop
        assert db.active_run(conn)["id"] == run_id
    app.finish_run("Finished", expected_run_id=run_id, memory_review={"decision": "skip", "reason": "Fixture"})
    assert app.get_next_actions()["recommendations"][0]["name"] == "archive-run"
    assert app.finish_archive("reviewed", expected_run_id=run_id)["ok"]


def test_completed_only_missing_approval_is_an_error(app):
    with app._connection() as conn:
        db.upsert_task(conn, task_id=A, status="Completed", title="Legacy")
        errors = validation.validate_plan_task_execute(conn)["errors"]
    assert "execution_approval_missing" in {issue["code"] for issue in errors}


def test_current_schema_get_next_reads_during_wal_write(app, monkeypatch):
    create(app, A)
    monkeypatch.setattr(db, "SQLITE_BUSY_TIMEOUT_MS", 50)
    with app._connection() as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE items SET status='Completed' WHERE kind='task'")
        state = app.get_next_actions()["state_summary"]
        assert state["task_counts"]["Pending"] == 1
        assert writer.in_transaction
        writer.rollback()


def test_unfinished_tasks_cannot_be_reported_as_a_finished_run(app):
    approve(app)
    create(app, A)
    for status in ("Pending", "In Progress", "Blocked"):
        if status == "In Progress":
            app.start_task(A)
        if status == "Blocked":
            app.settle_task(A, status="Blocked", blocker="Unavailable", next_action="Retry")
        with pytest.raises(WorkflowApplicationError, match="incomplete tasks"):
            app.finish_run("Premature", expected_run_id=app.get_status()['active_run']['id'])
        assert not app.get_next_actions()["state_summary"]["active_run"]["result_recorded"]


def test_retry_after_recovery_cannot_return_cancelled_manifest(app):
    approve(app)
    create(app, B, paths=["src"])
    create(app, C, paths=["tests"])
    app.dispatch_tasks([B, C], execution_metadata=MODELS, batch_id="initial")
    app.recover_batch("initial", reason="Interrupted")
    with pytest.raises(ValueError, match="no longer active"):
        app.dispatch_tasks([B, C], batch_id="initial")
    current = app.dispatch_tasks([B, C], execution_metadata=MODELS, batch_id="retry")
    execution = current["executions"][0]
    with pytest.raises(ValueError, match="SubAgent Model"):
        complete(app, B, execution_id=execution["execution_id"], custom_fields={"SubAgent Model": "stale"})
    complete(app, B, execution_id=execution["execution_id"])


def test_unbound_approval_cannot_start_a_later_finalized_plan(tmp_path):
    db.initialize_workspace(tmp_path)
    app = WorkflowApplication(tmp_path)
    app.summarize_run("Request", work_type="implementation")
    approve(app)
    app.apply_plan("PLAN-001", title="New scope", status="Finalized")
    create(app, A)
    with pytest.raises(ValueError, match="current execution approval"):
        app.start_task(A)
    approve(app)
    app.start_task(A)
