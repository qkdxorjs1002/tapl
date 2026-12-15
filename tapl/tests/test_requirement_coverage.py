"""Replay the same implementation with inline vs mid-task test instructions."""

import asyncio

import pytest
from mcp import Client

from taplctl import db, hooks, mcp_server
from taplctl.application import WorkflowApplication, WorkflowApplicationError


PANEL = {"id": "REQ-1", "text": "Route CLI questions to the panel and return after handoff"}
DELEGATE = {"id": "REQ-2", "text": "Delegate recovery and resume after approval", "method": "handoff"}
BROWSER = {"id": "REQ-3", "text": "Five browser scenarios", "verification_only": True}


def workspace(path, mode="strict"):
    path.mkdir(exist_ok=True)
    (path / ".git").mkdir()
    db.initialize_workspace(path)
    (path / ".tapl/config.toml").write_text("[recall]\nenabled=false\n")
    app = WorkflowApplication(path, session_id="scenario")
    submit(app)
    app.summarize_run("Panel and recovery", work_type="implementation", workflow_mode=mode)
    return app


def submit(app):
    with app._connection() as conn:
        hooks.handle_event(conn, event="UserPromptSubmit", mode="observe", tool=None,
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
    submit(app)
    assert app.get_status()["coverage"]["review_input"]
    inquiry = {"kind": "inquiry", "id": "q1", "summary": "Status?"}
    app.apply_plan(change=inquiry)
    assert "review_input" not in app.get_status()["coverage"]
    assert app.get_next_actions()["state_summary"]["execution_approval"]["approved"]
    submit(app)
    app.apply_plan(change=inquiry)
    assert app.get_status()["coverage"]["review_input"]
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


def test_five_simulated_browser_passes_do_not_prove_real_delegation(tmp_path):
    outcomes = []
    for steer in (False, True):
        app = workspace(tmp_path / str(steer))
        initial = [PANEL, dict(DELEGATE, text="Delegate to reviewer"),
                   {"id": "REQ-4", "text": "Separate chat"}, {"id": "REQ-5", "text": "Choose tool"},
                   {"id": "REQ-6", "text": "Apply after approval and resume", "method": "resume"}]
        app.apply_plan(status="Finalized", requirements=initial + ([] if steer else [BROWSER]))
        approve(app)
        create(app, 1, [r["id"] for r in initial])
        app.start_task("TASK-001")
        if steer:
            submit(app)
            app.apply_plan(requirements=[BROWSER], change={"id": "add", "kind": "add", "summary": "Test 5 screens"})
            approve(app)
            app.start_task("TASK-001")
        create(app, 2, ["REQ-2", "REQ-3", "REQ-6"], role="verify")
        finish(app, 1, [evidence("REQ-1"), evidence("REQ-2", "partial"), evidence("REQ-4"),
                        evidence("REQ-5"), evidence("REQ-6", "implemented")])
        app.start_task("TASK-002")
        finish(app, 2, [evidence("REQ-2", method="stub"), dict(evidence("REQ-3"), evidence="5/5"),
                        evidence("REQ-6", method="stub")])
        report = app.get_status(full=True)["coverage"]
        assert (report["total"], report["open"]) == (6, 2)
        assert [(w["id"], w["reason"]) for w in report["warnings"]] == [
            ("REQ-2", "partial"), ("REQ-6", "unverified"),
        ]
        outcomes.append(report["requirements"])
    assert outcomes[0] == outcomes[1]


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
