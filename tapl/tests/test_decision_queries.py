"""Decision reads preserve workflow checks without hydrating status history."""

from contextlib import closing

from taplctl import context, db, execution_evidence, recommendations, validation
from taplctl.application import WorkflowApplication


def traced_status(conn, **options):
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        state = db.status_payload(conn, **options)
    finally:
        conn.set_trace_callback(None)
    return state, [" ".join(sql.lower().split()) for sql in statements if sql.lstrip().lower().startswith("select")]


def check_decisions(conn):
    full = db.status_payload(conn)
    decision = db.status_payload(conn, decision_only=True)
    for key in ("active_run", "queued_runs", "memory_review", "approvals", "active_batches", "active_executions"):
        assert decision[key] == full[key]
    assert WorkflowApplication._next_state_summary(decision) == WorkflowApplication._next_state_summary(full)
    for state in (full, decision):
        execution_evidence.annotate_readiness(conn, state)
    expected = validation.validate_workflow_state(full)
    assert validation.validate_workflow_state(decision) == expected
    assert recommendations.next_recommendations(decision, expected) == recommendations.next_recommendations(full, expected)
    actions = context.next_actions(full, expected, "UserPromptSubmit")
    assert context.next_actions(decision, expected, "UserPromptSubmit") == actions
    return decision


def test_status_query_count_is_independent_of_task_count(tmp_path):
    with closing(db.connect(tmp_path / "query.db")) as conn:
        db.ensure_active_run(conn, request_summary="Check status")
        db.upsert_plan(conn, plan_id="PLAN-001", title="Plan", status="Finalized")
        db.upsert_task(conn, task_id="TASK-001", title="First", status="In Progress", spec_id="PLAN-001")
        finding = db.add_finding(conn, title="Evidence", finding="Details")
        db.record_event(conn, event_type="SessionStart", payload={"source": "startup"})
        _, one_full = traced_status(conn)
        _, one_decision = traced_status(conn, decision_only=True)
        for i in range(2, 41):
            db.upsert_task(conn, task_id=f"TASK-{i:03}", title="Follow-up", status="Pending",
                           spec_id="PLAN-001", depends_on=["TASK-001"])
        full, many_full = traced_status(conn, events_limit=1)
        decision, many_decision = traced_status(conn, decision_only=True)
        assert len(many_full) == len(one_full)
        assert len(many_decision) == len(one_decision) < len(many_full)
        assert sum("task_timing" in sql for sql in many_full) == 1
        for fragment in ("task_timing", "from archives", "select * from events", "from meta", "run_references",
                         "from workflow_runs where status = 'active' order by"):
            assert not any(fragment in sql for sql in many_decision)
        assert full["recent_events"][0]["event_type"] == "SessionStart"
        assert full["findings"][0]["body"] == "Details"
        assert full["tasks"][0]["execution_timing"]["running_since"]
        assert full["tasks"][-1]["execution_timing"] is None
        assert decision["findings"] == [{"id": finding["id"]}]
        assert decision["tasks"][-1]["depends_on"] == ["TASK-001"]
        assert "execution_timing" not in decision["tasks"][0]
        check_decisions(conn)


def test_decisions_preserve_queue_execution_evidence_and_review(tmp_path, dispatch_options):
    with closing(db.connect(tmp_path / "decisions.db")) as conn:
        check_decisions(conn)
        db.ensure_active_run(conn)
        db.split_active_run(conn, [
            {"key": key, "summary": key, "work_type": "implementation", "workflow_mode": "strict",
             "depends_on": depends_on}
            for key, depends_on in (("first", []), ("second", []), ("last", ["second", "first"]))
        ])
        state, statements = traced_status(conn, decision_only=True)
        assert sum("workflow_run_dependencies" in sql for sql in statements) == 1
        second, last = state["queued_runs"]
        assert second["ready"] and not last["ready"]
        assert last["waiting_on"] == last["depends_on"] == ["first", "second"]
        db.upsert_plan(conn, plan_id="PLAN-001", title="Plan", status="Finalized",
                       requirements_trace="REQ-1", validation="Verify checks")
        keys = ["TASK-001", "TASK-002"]
        for key in keys:
            db.upsert_task(conn, task_id=key, title=key, status="Pending", spec_id="PLAN-001",
                           goal="Check", action="Run", verification="Inspect", owned_paths=[key],
                           execution_mode="parallel", executor_kind="subagent", parallel_group="workers")
        db.record_approval(conn, decision="approved")
        check_decisions(conn)
        db.dispatch_tasks(conn, keys, **dispatch_options(*keys))
        state = check_decisions(conn)
        assert len(state["active_executions"]) == 2
        assert state["approvals"]["execution"]["approved"]
        conn.execute("BEGIN")
        conn.execute("UPDATE plans SET validation = 'Changed'")
        assert check_decisions(conn)["approvals"]["execution"]["state"] == "stale"
        assert conn.in_transaction
        conn.rollback()
        db.record_event(conn, event_type="memory_review", payload={"status": "review_required"})
        assert check_decisions(conn)["memory_review"]["status"] == "review_required"
