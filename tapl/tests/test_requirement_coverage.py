"""Replay the same implementation with inline vs mid-task test instructions."""

import asyncio

import pytest
from mcp import Client

from taplctl import db, hooks, mcp_server
from taplctl.application import WorkflowApplication, WorkflowApplicationError


PANEL = {"id": "REQ-1", "text": "Route CLI questions to the panel and return after handoff"}
DELEGATE = {"id": "REQ-2", "text": "Delegate recovery and resume after approval", "method": "handoff"}
BROWSER = {"id": "REQ-3", "text": "Five browser scenarios", "verification_only": True}


def workspace(path, mode="strict", *, initial_prompt=True):
    path.mkdir(exist_ok=True)
    (path / ".git").mkdir()
    db.initialize_workspace(path)
    (path / ".tapl/config.toml").write_text("[recall]\nenabled=false\n")
    app = WorkflowApplication(path, session_id="scenario")
    if initial_prompt:
        submit(app)
    app.summarize_run("Panel and recovery", work_type="implementation", workflow_mode=mode)
    return app


def submit(app):
    with app._connection() as conn:
        return hooks.handle_event(conn, event="UserPromptSubmit", mode="observe", tool=None,
                                  payload={"session_id": "scenario", "turn_id": "same-turn"},
                                  tapl_settings=app._settings())


def approve(app):
    app.record_approval(decision="approved", prompt="Implement and test", source="explicit_user")


def create(app, n, ids, role="both", **kwargs):
    app.create_task(f"TASK-{n:03}", "Panel", "PLAN-001", "Implement", "Wire tools",
                    "check approved handoff", requirement_ids=ids, requirement_role=role, **kwargs)


def finish(app, n, checks):
    return app.settle_task(f"TASK-{n:03}", status="Completed", verification="observed results",
                           result="Work recorded", checks=checks)


def evidence(key, status="passed", method="browser"):
    return {"id": key, "status": status, "evidence": "trace-01", "method": method}


def replay(path, steer, mode="strict"):
    app = workspace(path, mode)
    app.apply_plan(status="Finalized", title="Build", requirements=[PANEL, DELEGATE] + ([] if steer else [BROWSER]))
    approve(app)
    create(app, 1, ["REQ-1", "REQ-2"])
    app.start_task("TASK-001")
    if steer:
        submit(app)
        app.apply_plan(requirements=[BROWSER], change={"id": "s1", "kind": "add", "summary": "Five screens"})
        assert not app.get_next_actions()["state_summary"]["execution_approval"]["approved"]
        approve(app)
        app.start_task("TASK-001")
    create(app, 2, ["REQ-2", "REQ-3"], role="verify")
    finish(app, 1, [evidence("REQ-1"), evidence("REQ-2", "implemented")])
    with app._connection() as conn:
        assert "REQ-2" in hooks.compact_resume_message(conn)
    app.start_task("TASK-002")
    finish(app, 2, [evidence("REQ-2", method="fixed-response"), evidence("REQ-3")])
    state = app.get_status(full=True)
    assert state["tasks"][0]["verification"] == "observed results"
    assert state["tasks"][0]["planned_verification"] == "check approved handoff"
    report = state["coverage"]
    assert [r["status"] for r in report["requirements"]] == ["verified", "unverified", "verified"]
    assert report["warnings"][0]["id"] == "REQ-2"
    return app, report


@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
def test_steering_preserves_initial_criteria_and_only_warns(tmp_path, mode):
    original, baseline = replay(tmp_path / "original", False, mode)
    app, report = replay(tmp_path / "steered", True, mode)
    assert baseline["requirements"] == report["requirements"]
    run_id = app.get_status()["active_run"]["id"]
    assert app.get_next_actions()["state_summary"]["coverage"]["open"] == 1
    result = app.finish_run("5/5", expected_run_id=run_id)
    assert result["ok"] and result["coverage"]["open"] == 1
    archive = app.finish_archive("panel", expected_run_id=run_id)
    assert archive["coverage"]["open"] == 1
    assert app.get_archive(archive["archive"]["id"])["coverage"]["open"] == 1
    assert not app.get_next_actions()["state_summary"].get("coverage")


def test_follow_up_evidence_resolves_only_its_criterion(tmp_path):
    app, _ = replay(tmp_path, True)
    create(app, 3, ["REQ-2"], role="verify")
    app.start_task("TASK-003")
    with pytest.raises(WorkflowApplicationError, match="incomplete"):
        app.finish_run("early", expected_run_id=app.get_status()["active_run"]["id"])
    finish(app, 3, [evidence("REQ-2", method="handoff")])
    assert app.get_status()["coverage"]["open"] == 0
    app.apply_plan(requirements=[dict(DELEGATE, text="Delegate again")],
                   change={"id": "s2", "kind": "revise", "summary": "New criteria"})
    assert app.get_status()["coverage"]["open"] == 1


def test_migrate_v15_without_guessing_old_evidence(tmp_path):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", title="Old", requirements_trace="old text")
    approve(app)
    app.create_task("TASK-001", "Existing", "PLAN-001", "Goal", "Action", "Check")
    with app._connection() as conn:
        conn.executescript("DROP TABLE item_requirements; UPDATE meta SET value='15' WHERE key='schema_version';")
    with db.connect_readonly(app.db_path) as reader:
        assert "coverage" not in db.status_payload(reader)
    assert "coverage" not in app.get_status()
    assert app.db_path.with_name(app.db_path.name + ".pre-v16.bak").exists()


def test_partial_failure_skip_and_scope_omission(tmp_path):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", requirements=[PANEL, DELEGATE, BROWSER])
    approve(app)
    create(app, 1, ["REQ-1", "REQ-2"])
    app.start_task("TASK-001")
    finish(app, 1, [evidence("REQ-1", "partial"), evidence("REQ-2", "failed", "handoff")])
    create(app, 2, ["REQ-3"])
    app.settle_task("TASK-002", status="Skipped", result="unavailable")
    assert [x["status"] for x in app.get_status(full=True)["coverage"]["requirements"]] == [
        "partial", "failed", "unverified",
    ]
    app.apply_plan(requirements=[PANEL])
    assert [w["id"] for w in app.get_status()["coverage"]["warnings"] if w["reason"] == "omitted"] == [
        "REQ-2", "REQ-3",
    ]
    change = {"id": "c1", "kind": "cancel", "summary": "user cancelled UI", "exclude": ["REQ-3"]}
    app.apply_plan(change=change)
    app.apply_plan(change=change)
    assert app.get_status()["coverage"]["total"] == 2
    with pytest.raises(ValueError, match="already used"):
        app.apply_plan(change=dict(change, summary="different"))


@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
@pytest.mark.parametrize("hook_mode", ["observe", "enforce"])
def test_stop_still_archives_with_advisory_coverage(tmp_path, mode, hook_mode):
    app, _ = replay(tmp_path, True, mode)
    with app._connection() as conn:
        outcome = hooks.handle_event(
            conn, event="Stop", mode=hook_mode, tool=None, tapl_settings=app._settings(),
            payload={"turn_id": "same-turn", "session_id": "scenario", "last_assistant_message": "5/5"},
        )
        assert not outcome["block"]
        assert "REQ-2" in outcome["message"]
        assert not db.active_run(conn)
        archived = db.archive_detail(conn, conn.execute("SELECT id FROM archives").fetchone()[0])
        assert archived["coverage"]["open"] == 1


def test_inherit_definitions_without_execution_or_approval(tmp_path):
    app, _ = replay(tmp_path, True)
    state = app.get_status()
    run_id = state["active_run"]["id"]
    origin = dict(item_id=state["plans"][0]["id"], run_id=run_id, source_db=state["source_db"])
    app.finish_run("Summary", expected_run_id=run_id)
    app.finish_archive("original", expected_run_id=run_id)
    submit(app)
    app.summarize_run("Continue", work_type="implementation", workflow_mode="standard")
    app.apply_plan(status="Finalized", inherit_from=origin, requirements=[PANEL])
    state = app.get_status(full=True)
    assert not state["tasks"]
    assert state["coverage"]["open"] == 3
    assert [r["id"] for r in state["coverage"]["requirements"] if r.get("omitted")] == ["REQ-2", "REQ-3"]
    assert state["plans"][0]["requirement_history"]["source"]["run_id"] == run_id
    assert not app.get_next_actions()["state_summary"]["execution_approval"]["approved"]


def test_same_turn_inquiries_retries_and_stale_changes(tmp_path):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", requirements=[PANEL])
    approve(app)
    create(app, 1, ["REQ-1"])
    app.start_task("TASK-001")
    prior = app.get_status(full=True)
    outcome = submit(app)
    assert outcome["message"].count("unchanged scope") == 1
    assert "tapl_get_status(full=true)" not in outcome["message"]
    assert not app.get_status()["coverage"]["warnings"]
    assert app.get_status(full=True)["plans"] == prior["plans"]
    with app._connection() as conn:
        conn.execute("""CREATE TRIGGER ensure_no_rewrite BEFORE UPDATE ON items WHEN old.kind='plan'
                        BEGIN SELECT RAISE(ABORT, 'Unexpected plan rewrite'); END""")
    inquiry = {"kind": "inquiry", "id": "q1", "summary": "Status?"}
    app.apply_plan(change=inquiry)
    assert "review_input" not in app.get_status()["coverage"]
    assert app.get_next_actions()["state_summary"]["execution_approval"]["approved"]
    submit(app)
    app.apply_plan(change=inquiry)
    assert not app.get_status()["coverage"]["warnings"]
    assert len(app.get_status(full=True)["plans"][0]["requirement_history"]["changes"]) == 1
    with pytest.raises(ValueError, match="Stale"):
        app.apply_plan(change=dict(inquiry, run_id="unrelated"))
    app.apply_plan(change=dict(inquiry, id="q2"))
    finish(app, 1, [evidence("REQ-1")])
    assert app.get_status()["coverage"]["open"] == 0


def test_parallel_recovery_and_plan_scoped_checks(tmp_path):
    app = workspace(tmp_path)
    (tmp_path / ".tapl/config.toml").write_text(
        '[subagents]\nenabled=true\nsetup_complete=true\n[subagents.models]\n"model-A"=["high"]\n'
    )
    app.apply_plan(status="Finalized", requirements=[PANEL, DELEGATE])
    app.apply_plan("PLAN-002", status="Finalized", requirements=[PANEL])
    approve(app)
    for n in (1, 2):
        create(app, n, [f"REQ-{n}"], execution_mode="parallel", executor_kind="subagent",
               parallel_group="build", owned_paths=[f"module-{n}"])
    metadata = {key: {"model": "model-A", "reasoning_effort": "high"} for key in ("TASK-001", "TASK-002")}
    first = app.dispatch_tasks(list(metadata), execution_metadata=metadata)
    app.recover_batch(first["batch"]["batch_id"], reason="interruption")
    for n in (1, 2):
        create(app, n, [f"REQ-{n}"], execution_mode="parallel", executor_kind="subagent",
               parallel_group="build", owned_paths=[f"module-{n}"])
    manifest = app.dispatch_tasks(list(metadata), execution_metadata=metadata)
    for execution in reversed(manifest["executions"]):
        task_id = execution["task_id"]
        app.settle_task(task_id, execution_id=execution["execution_id"], status="Completed", result="Done",
                        verification="Passed", checks=[evidence(f"REQ-{int(task_id[-1])}", method="handoff")])
        assert "parallel_group_has_single_executable_task" not in {
            issue["code"] for issue in app.get_status()["plan_task_execute"]["issues"]
        }
    assert [r["status"] for r in app.get_status(full=True)["coverage"]["requirements"]] == [
        "verified", "verified", "unlinked",
    ]


def test_mcp_large_plan_bounded_receipts_and_detail(tmp_path):
    app = workspace(tmp_path)

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=tmp_path)) as client:
            async def call(name, **args):
                response = await client.call_tool("tapl_" + name, dict(args, session_id="scenario"))
                assert not response.is_error, response.content
                return response.structured_content

            criteria = [dict(id=f"REQ-{i}", text="X" * 400) for i in range(100)]
            receipt = await call("apply_plan", status="Finalized", requirements=criteria)
            assert len(receipt["state_summary"]["coverage"]["remaining"]) == 4
            await call("approve_execution", source="explicit_user", prompt="Build it")
            await call("create_task", task_id="TASK-001", title="Build", spec_id="PLAN-001", goal="Build",
                       action="Work", verification="Test", requirement_ids=["REQ-0"])
            await call("start_task", task_id="TASK-001")
            receipt = await call("complete_task", task_id="TASK-001", result="Done",
                                 verification="Passed", checks=[evidence("REQ-0")])
            coverage = receipt["state_summary"]["coverage"]
            assert coverage["warning_count"] == 99 and len(coverage["warnings"]) == 4
            assert len(str(coverage)) < 1800
            detail = await call("get_status", full=True)
            assert len(detail["coverage"]["requirements"]) == 100
            assert detail["tasks"][0]["checks"][0]["evidence"] == "trace-01"

    asyncio.run(exercise())
    assert app.get_status()["coverage"]["open"] == 99


@pytest.mark.parametrize("mixed_block", [False, True])
def test_five_simulated_browser_passes_do_not_prove_real_delegation(tmp_path, mixed_block):
    outcomes = []
    for timing in ("inline", "early", "late"):
        app = workspace(tmp_path / timing)
        initial = [PANEL, dict(DELEGATE, text="Delegate to reviewer"),
                   {"id": "REQ-4", "text": "Separate chat"}, {"id": "REQ-5", "text": "Choose tool"},
                   {"id": "REQ-6", "text": "Apply after approval and resume", "method": "resume"}]
        app.apply_plan(status="Finalized", requirements=initial + ([BROWSER] if timing == "inline" else []))
        change = {"id": "add", "kind": "add", "summary": "Test 5 screens"}
        if timing == "early":
            submit(app)
            app.apply_plan(requirements=[BROWSER], change=change)
        approve(app)
        create(app, 1, [r["id"] for r in initial])
        app.start_task("TASK-001")
        if timing == "late":
            submit(app)
            app.apply_plan(requirements=[BROWSER], change=change)
            approve(app)
            app.start_task("TASK-001")
        create(app, 2, ["REQ-2", "REQ-3", "REQ-6"], role="verify")
        finish(app, 1, [evidence("REQ-1"), evidence("REQ-2", "partial"), evidence("REQ-4"),
                        evidence("REQ-5"), evidence("REQ-6", "implemented")])
        app.start_task("TASK-002")
        checks = [evidence("REQ-2", method="stub"), dict(evidence("REQ-3"), evidence="5/5"),
                  evidence("REQ-6", method="stub")]
        if mixed_block:
            block(app, "TASK-002", checks)
        else:
            finish(app, 2, checks)
        report = app.get_status(full=True)["coverage"]
        assert (report["total"], report["open"]) == (6, 2)
        assert [(w["id"], w["reason"]) for w in report["warnings"]] == [
            ("REQ-2", "partial"), ("REQ-6", "unverified"),
        ]
        outcomes.append(report["requirements"])
    assert outcomes[0] == outcomes[1] == outcomes[2]


def test_free_text_survives_test_addition_and_stays_untracked(tmp_path):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", requirements_trace="Original handoff behavior")
    submit(app)
    app.apply_plan(requirements=[BROWSER], change={"id": "more", "kind": "add", "summary": "Screens"})
    approve(app)
    create(app, 1, ["REQ-3"], role="verify")
    app.start_task("TASK-001")
    finish(app, 1, [evidence("REQ-3")])
    state = app.get_status(full=True)
    assert "Original handoff behavior" in state["plans"][0]["requirements_trace"]
    assert state["plans"][0]["coverage_untracked"]
    assert state["coverage"]["warnings"][0]["reason"] == "untracked"


def test_split_keeps_original_warnings_and_releases_next_run(tmp_path):
    (tmp_path / ".git").mkdir()
    db.initialize_workspace(tmp_path)
    (tmp_path / ".tapl/config.toml").write_text("[recall]\nenabled=false\n")
    app = WorkflowApplication(tmp_path, session_id="scenario")
    submit(app)
    run = app.split_run([
        dict(key="first", summary="Build", work_type="implementation", workflow_mode="standard"),
        dict(key="next", summary="Review", work_type="analysis", workflow_mode="standard", depends_on=["first"]),
    ])["active_run"]
    app.apply_plan(status="Finalized", requirements=[PANEL, DELEGATE])
    approve(app)
    create(app, 1, ["REQ-1"])
    app.start_task("TASK-001")
    finish(app, 1, [evidence("REQ-1")])
    app.finish_run("Partial", expected_run_id=run["id"])
    receipt = app.finish_archive("first", expected_run_id=run["id"])
    assert receipt["next_active_run"]["id"] != run["id"]
    assert receipt["coverage"]["warnings"][0]["id"] == "REQ-2"
    assert "coverage" not in app.get_status()


def test_replacement_is_explicit_and_old_evidence_cannot_resurface(tmp_path):
    app, _ = replay(tmp_path, True)
    change = dict(id="replace", kind="replace", summary="Change the review path")
    with pytest.raises(ValueError, match="must name"):
        app.apply_plan(change=change)
    app.apply_plan(change=dict(change, exclude=["REQ-2"]), requirements=[dict(DELEGATE, id="REQ-4")])
    report = app.get_status(full=True)["coverage"]
    assert [r["status"] for r in report["requirements"]] == ["verified", "excluded", "verified", "unlinked"]
    assert report["total"] == 3 and report["open"] == 1
    app.apply_plan(change=dict(change, id="restore", kind="revise"), requirements=[DELEGATE])
    assert app.get_status(full=True)["coverage"]["requirements"][1]["status"] == "unlinked"


def block(app, task_id, checks, **kwargs):
    return app.settle_task(task_id, status="Blocked", blocker="No external service",
                           next_action="Retry the integration", checks=checks, **kwargs)


@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
def test_block_keeps_independent_results_and_open_work(tmp_path, mode):
    app = workspace(tmp_path, mode)
    app.apply_plan(status="Finalized", requirements=[PANEL, DELEGATE, BROWSER])
    approve(app)
    create(app, 1, ["REQ-1", "REQ-2"], role="implement")
    app.start_task("TASK-001")
    finish(app, 1, [evidence("REQ-1", "implemented"), evidence("REQ-2", "partial")])
    create(app, 2, ["REQ-1", "REQ-2", "REQ-3"], role="verify")
    app.start_task("TASK-002")
    block(app, "TASK-002", [evidence("REQ-1"), evidence("REQ-2", method="stub"), evidence("REQ-3")])
    state = app.get_status(full=True)
    assert [r["status"] for r in state["coverage"]["requirements"]] == ["verified", "partial", "verified"]
    assert state["coverage"]["warnings"] == [{"id": "REQ-2", "plan_id": "PLAN-001", "reason": "partial"}]
    assert state["incomplete_tasks"] == 1
    assert all(not c["completed"] and c["eligible"] for c in state["tasks"][1]["checks"])
    assert app.get_next_actions()["state_summary"]["coverage"]["open"] == 1
    with pytest.raises(WorkflowApplicationError, match="incomplete"):
        app.finish_run("Premature", expected_run_id=state["active_run"]["id"])
    app.start_task("TASK-002")
    finish(app, 2, [evidence("REQ-1", "failed")])
    assert [r["status"] for r in app.get_status(full=True)["coverage"]["requirements"]] == [
        "failed", "partial", "verified",
    ]


@pytest.mark.parametrize("start", [True, False])
def test_stale_or_unstarted_block_cannot_claim_a_pass(tmp_path, start):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", requirements=[PANEL])
    approve(app)
    create(app, 1, ["REQ-1"])
    if start:
        app.start_task("TASK-001")
        app.apply_plan(title="Changed approval scope")
        approve(app)
    block(app, "TASK-001", [evidence("REQ-1")])
    state = app.get_status(full=True)
    assert not state["tasks"][0]["checks"][0]["eligible"]
    assert state["coverage"]["open"] == 1
    assert state["tasks"][0]["status"] == "Blocked"


@pytest.mark.parametrize("initial_prompt", [True, False])
def test_follow_up_hint_only_on_incoming_prompt_and_actual_change_invalidates_scope(tmp_path, initial_prompt):
    app = workspace(tmp_path, initial_prompt=initial_prompt)
    app.apply_plan(status="Finalized", requirements=[PANEL])
    approve(app)
    first = submit(app)
    assert "tapl_apply_plan" in first["message"] and "unchanged scope" in first["message"]
    state = app.get_next_actions()["state_summary"]
    assert state["execution_approval"]["approved"]
    assert "guidance" not in state["coverage"] and not state["coverage"]["warnings"]
    assert not app.get_status()["coverage"].get("review_input")
    app.apply_plan(requirements=[BROWSER], change=dict(id="s1", kind="add", summary="Screens"))
    assert not app.get_next_actions()["state_summary"]["execution_approval"]["approved"]
    approve(app)
    submit(app)
    app.apply_plan(requirements=[BROWSER], change=dict(id="s1", kind="add", summary="Screens"))
    assert app.get_status()["coverage"]["total"] == 2
    app.apply_plan(change=dict(id="ack", kind="confirm", summary="No scope change"))
    assert app.get_next_actions()["state_summary"]["execution_approval"]["approved"]
    with pytest.raises(ValueError, match="cannot modify"):
        app.apply_plan(title="Unexpected", change=dict(id="ack2", kind="confirm", summary="Change title"))


def test_parallel_block_binds_evidence_to_current_execution(tmp_path):
    app = workspace(tmp_path)
    (tmp_path / ".tapl/config.toml").write_text(
        '[subagents]\nenabled=true\nsetup_complete=true\n[subagents.models]\n"model-A"=["high"]\n'
    )
    app.apply_plan(status="Finalized", requirements=[PANEL, DELEGATE])
    approve(app)
    for n in (1, 2):
        create(app, n, [f"REQ-{n}"], execution_mode="parallel", executor_kind="subagent",
               parallel_group="build", owned_paths=[f"module-{n}"])
    metadata = {key: {"model": "model-A", "reasoning_effort": "high"} for key in ("TASK-001", "TASK-002")}
    manifest = app.dispatch_tasks(list(metadata), execution_metadata=metadata)
    executions = {row["task_id"]: row["execution_id"] for row in manifest["executions"]}
    with pytest.raises(ValueError):
        block(app, "TASK-001", [evidence("REQ-1")], execution_id=executions["TASK-002"])
    block(app, "TASK-001", [evidence("REQ-1")], execution_id=executions["TASK-001"])
    block(app, "TASK-002", [evidence("REQ-2", method="stub")], execution_id=executions["TASK-002"])
    assert app.get_status()["coverage"]["open"] == 1
    assert app.get_status()["coverage"]["warnings"][0]["id"] == "REQ-2"


def test_blocked_outcomes_follow_current_version_method_and_role(tmp_path):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", requirements=[PANEL, DELEGATE, BROWSER])
    approve(app)
    create(app, 1, ["REQ-1", "REQ-2", "REQ-3"], role="verify")
    app.start_task("TASK-001")
    block(app, "TASK-001", [evidence("REQ-1"), evidence("REQ-2", method="stub"),
                             evidence("REQ-3", "failed")])
    assert [r["status"] for r in app.get_status(full=True)["coverage"]["requirements"]] == [
        "not_implemented", "not_implemented", "failed",
    ]
    app.start_task("TASK-001")
    block(app, "TASK-001", [evidence("REQ-3")])
    assert app.get_status()["coverage"]["open"] == 2
    app.apply_plan(requirements=[PANEL, DELEGATE, dict(BROWSER, text="Different screens")])
    assert app.get_status()["coverage"]["open"] == 3


def test_unchanged_question_does_not_leave_false_review_warnings_after_archive(tmp_path):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", requirements=[PANEL])
    approve(app)
    create(app, 1, ["REQ-1"])
    app.start_task("TASK-001")
    submit(app)
    finish(app, 1, [evidence("REQ-1")])
    state = app.get_status()
    assert state["coverage"]["open"] == 0
    assert not state["coverage"]["warnings"]
    run_id = state["active_run"]["id"]
    assert not app.finish_run("Result", expected_run_id=run_id)["coverage"]["warnings"]
    receipt = app.finish_archive("verified-plan", expected_run_id=run_id)
    archived = app.get_archive(receipt["archive"]["id"])["coverage"]
    assert not archived["warnings"] and "review_input" not in archived


def test_steering_can_extend_pending_checks_before_external_block(tmp_path):
    app = workspace(tmp_path)
    app.apply_plan(status="Finalized", requirements=[PANEL, DELEGATE])
    approve(app)
    create(app, 1, ["REQ-1", "REQ-2"], role="implement")
    create(app, 2, ["REQ-1"], role="verify")
    create(app, 3, ["REQ-2"], role="verify")
    app.start_task("TASK-001")
    submit(app)
    report = app.get_next_actions()["state_summary"]["coverage"]
    assert "pending_verification_tasks" not in report
    app.apply_plan(requirements=[BROWSER], change=dict(id="steer", kind="add", summary="Screens"))
    report = app.get_next_actions()["state_summary"]["coverage"]
    assert [row["task_id"] for row in report["pending_verification_tasks"]] == ["TASK-002", "TASK-003"]
    assert "tapl_create_task" in report["guidance"]
    approve(app)
    app.start_task("TASK-001")
    create(app, 2, ["REQ-1", "REQ-3"], role="verify")
    finish(app, 1, [evidence("REQ-1", "implemented"), evidence("REQ-2", "partial")])
    app.start_task("TASK-002")
    finish(app, 2, [evidence("REQ-1"), evidence("REQ-3")])
    app.start_task("TASK-003")
    block(app, "TASK-003", [evidence("REQ-2", "not_run", "handoff")])
    receipt = app.get_next_actions()
    assert receipt["state_summary"]["coverage"]["open"] == 1
    assert receipt["state_summary"]["coverage"]["warning_count"] == 1
    assert any(r["name"] == "resolve-blocker" for r in receipt["recommendations"])


def test_new_input_hook_and_next_share_current_behavior_revision(tmp_path):
    app = workspace(tmp_path, mode="standard")
    app.apply_plan(status="Finalized", requirements=[PANEL])
    base = app.get_next()
    with app._connection() as conn:
        outcome = hooks.handle_event(conn, event="UserPromptSubmit", mode="observe", tool=None,
                                     payload={"session_id": "scenario", "turn_id": "new-turn"},
                                     tapl_settings=app._settings())
        events = conn.execute("SELECT message FROM events WHERE event_type='UserPromptSubmit' ORDER BY id").fetchall()
        assert len(events) == 2 and events[-1][0] == outcome["message"]
    updated = app.get_next(known_policy_revision=base["policy_revision"])
    assert updated["policy_unchanged"]
    assert "behavior_signals" not in updated["state_summary"]
    assert base["config"]["behavior"]["revision"] in outcome["message"]
    app.apply_plan(status="Draft", custom_fields={"Behavior Signals": ["correction"]})
    corrected = app.get_next(known_policy_revision=base["policy_revision"])
    assert not corrected["policy_unchanged"]
    assert {"intent-continuity", "clarification"} <= set(corrected["config"]["behavior"]["expanded"])
