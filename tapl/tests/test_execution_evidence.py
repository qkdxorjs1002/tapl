import asyncio
from pathlib import Path

from mcp import Client
import pytest

from taplctl import clients, db, execution_evidence as evidence, mcp_server
from taplctl.application import WorkflowApplication


def application(root: Path, session: str = "thread-A") -> WorkflowApplication:
    (root / ".git").mkdir(exist_ok=True)
    db.initialize_workspace(root)
    return WorkflowApplication(root, session_id=session)


def observe_turn(app, turn_id):
    with app._connection() as conn:
        db.ensure_active_run(conn)
        db.record_event(conn, event_type="UserPromptSubmit", payload={"turn_id": turn_id})


def prepare(app, work_type="analysis", text="Inspect this change"):
    app.summarize_run(text, work_type=work_type)
    app.apply_plan("PLAN-001", title="Scope", status="Finalized", affected_files="a.py")
    app.create_task("TASK-001", "Work", "PLAN-001", "Goal", "Edit a.py", "Verify")


def approve(app, text="Work in the plan", source="explicit_user", *, approval_scope=None):
    return app.record_approval(decision="approved", prompt=text, source=source,
                               approval_scope=approval_scope)


def question_scope(app):
    return app.get_next()["state_summary"]["execution_confirmation"]["scope"]


def approve_from_question(app, scope=None):
    return approve(app, source="request_user_input",
                   approval_scope=question_scope(app) if scope is None else scope)


def test_question_approval_survives_turns_and_expires_when_plan_changes(tmp_path):
    app = application(tmp_path)
    prepare(app)
    original = question_scope(app)
    assert app.get_next()["state_summary"]["execution_confirmation"] == {
        "state": "awaiting_user", "scope": original,
    }
    app.summarize_run("Implement this change", work_type="implementation")
    assert question_scope(app) == original
    with pytest.raises(ValueError, match="approval_scope"):
        approve(app, source="request_user_input")
    with pytest.raises(ValueError, match="execution approval"):
        app.start_task("TASK-001")

    observe_turn(app, "explicit-question-answer")
    assert question_scope(app) == original
    assert app.get_next()["state_summary"]["execution_approval"]["state"] == "missing"
    receipt = approve_from_question(app, original)
    assert receipt["approval"]["source"] == "request_user_input"
    assert receipt["approval"]["prompt"] == "Work in the plan"
    assert approve_from_question(app, original) == receipt
    with app._connection() as conn, pytest.raises(ValueError, match="Start a task"):
        evidence.require_active_execution(conn)
    app.start_task("TASK-001")
    with app._connection() as conn:
        evidence.require_active_execution(conn)
    app.apply_plan("PLAN-001", affected_files="b.py")
    assert app.get_next()["state_summary"]["execution_approval"] == {"state": "stale", "approved": False}
    with app._connection() as conn, pytest.raises(ValueError, match="execution approval"):
        evidence.require_active_execution(conn)
    changed = question_scope(app)
    assert changed != original
    with pytest.raises(ValueError, match="approval_scope"):
        approve_from_question(app, original)
    approve_from_question(app, changed)
    app.record_approval(decision="rejected", prompt="Pause", source="explicit_user")
    assert question_scope(app) not in (original, changed)
    with pytest.raises(ValueError, match="approval_scope"):
        approve_from_question(app, changed)


@pytest.mark.parametrize("work_type", ["implementation", "analysis", "investigation"])
def test_agent_records_approval_without_a_verified_host_prompt(tmp_path, work_type):
    app = application(tmp_path)
    prepare(app, work_type=work_type, text="Verify change A")
    scope = "Run the requested verification for change A"
    receipt = approve(app, scope)
    assert receipt["approval"]["prompt"] == scope
    assert receipt["approval"]["source"] == "explicit_user"
    assert approve(app, scope) == receipt
    app.start_task("TASK-001")
    app.apply_plan("PLAN-001", objective="Different scope")
    with pytest.raises(ValueError, match="current execution approval"):
        app.start_task("TASK-001")


def test_unapproved_investigation_does_not_hold_new_run_or_transfer_scope(tmp_path):
    app = application(tmp_path)
    observe_turn(app, "initial-investigation")
    run = app.summarize_run("Inspect", work_type="investigation", workflow_mode="strict")["active_run"]
    app.apply_plan("PLAN-001", title="Investigation", status="Finalized")
    previous_scope = question_scope(app)
    app.finish_run("Investigation delivered", expected_run_id=run["id"],
                   memory_review={"decision": "skip", "reason": "Fixture."})
    app.finish_archive("findings", expected_run_id=run['id'])
    observe_turn(app, "explicitly-requested-fix")
    app.split_run([dict(key=k, summary=k, work_type="implementation", workflow_mode="standard")
                   for k in ("one", "two")])
    app.apply_plan("PLAN-001", title="Current plan", status="Draft")
    with pytest.raises(ValueError, match="Finalize"):
        approve(app, "Fix the bug")
    app.apply_plan("PLAN-001", status="Finalized")
    with pytest.raises(ValueError, match="approval_scope"):
        approve_from_question(app, previous_scope)
    current_scope = question_scope(app)
    with app._connection() as conn:
        assert not any(evidence.is_held(conn, row) for row in conn.execute(
            "SELECT * FROM workflow_runs WHERE session_id='thread-A' AND status IN ('active','queued')"))
    assert approve(app, "Fix the bug")["approval"]["decision"] == "approved"
    other = application(tmp_path, "thread-B")
    prepare(other, "implementation", "Implement B")
    with pytest.raises(ValueError, match="approval_scope"):
        approve_from_question(other, current_scope)


def test_recording_again_binds_an_older_unscoped_approval_to_the_plan(tmp_path):
    app = application(tmp_path)
    app.summarize_run("Verify change A", work_type="implementation")
    prompt = "Run the requested verification"
    older = approve(app, prompt)["approval"]
    app.apply_plan("PLAN-001", title="Verification", status="Finalized")
    current = approve(app, prompt)["approval"]
    assert current["id"] != older["id"]
    app.apply_plan("PLAN-001", affected_files="b.py")
    assert app.get_next()["state_summary"]["execution_approval"]["state"] == "stale"


def test_dispatch_idempotent_retry_revalidates_approval(tmp_path, dispatch_options):
    app = application(tmp_path)
    prepare(app)
    with app._connection() as conn:
        for task in ("TASK-001", "TASK-002"):
            db.upsert_task(conn, task_id=task, title=task, status="Pending", spec_id="PLAN-001",
                           execution_mode="parallel", executor_kind="subagent", parallel_group="pair",
                           owned_paths=[task + ".py"])
    approve_from_question(app)
    with app._connection() as conn:
        db.dispatch_tasks(conn, ["TASK-001", "TASK-002"], batch_id="pair-1",
            **dispatch_options("TASK-001", "TASK-002"))
    app.apply_plan("PLAN-001", selected_approach="Changed")
    with app._connection() as conn:
        for batch_id in ("pair-1", "new"):
            with pytest.raises(ValueError):
                db.dispatch_tasks(conn, ["TASK-001", "TASK-002"], batch_id=batch_id,
                    **dispatch_options("TASK-001", "TASK-002"))


def test_postcompact_invalidates_older_policy_even_when_event_scrolls_off(tmp_path):
    app = application(tmp_path)
    before = app.get_next()["policy_revision"]
    with app._connection() as conn:
        db.record_event(conn, event_type="PostCompact")
        for _ in range(16):
            db.record_event(conn, event_type="PostToolUse")
    after = app.get_next(known_policy_revision=before)
    assert after["policy_revision"] != before
    assert not after["policy_unchanged"] and "workflow_policy" in after
    assert app.get_next(known_policy_revision=after["policy_revision"])["policy_unchanged"]


def test_agent_can_record_scoped_question_answer_without_a_host_hook(tmp_path):
    app = application(tmp_path)
    app.summarize_run("Plan only", work_type="planning")
    app.apply_plan("PLAN-001", title="Planned work", status="Finalized")
    assert approve_from_question(app)["ok"]


@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_mcp_describes_question_capabilities_and_records_scope(tmp_path, host):
    with clients.client_scope(host):
        app = application(tmp_path, clients.session_key("thread-A"))
        prepare(app)
    args = {"session_id": app.session_id}

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=tmp_path, client=host)) as client:
            next_result = (await client.call_tool("tapl_get_next", args)).structured_content
            policy = next_result["workflow_policy"]
            assert "live tool descriptions and schemas" in policy
            assert "Use an asynchronous question if independent work can continue" in policy
            assert "A delivery acknowledgment leaves the question pending" in policy
            assert "source `explicit_user` and summarize scope in `prompt`" in policy
            assert "For a clear instruction to proceed" in policy
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert "'deploy it' after discussing a deployment" in tools["tapl_approve_execution"].description
            assert "Ask when the next stage, intent, or a material choice is unresolved" in policy
            assert "source `request_user_input`" in policy
            assert "AskUserQuestion" not in policy
            assert "request_user_input" not in policy.replace("source `request_user_input`", "")
            approval_action = next(action for action in next_result["recommendations"]
                                   if action["name"] == "approve-execution")
            assert approval_action["tool"] == "tapl_approve_execution"
            assert "Record a clear instruction to proceed with `tapl_approve_execution`" in approval_action["reason"]
            assert "If execution is still undecided" in approval_action["reason"]
            question = next_result["state_summary"]["execution_confirmation"]
            assert question["state"] == "awaiting_user" and "command" not in question
            approval = {"prompt": "Update only a.py as approved", "source": "request_user_input", **args}
            missing = await client.call_tool("tapl_approve_execution", approval)
            assert missing.is_error
            assert "Capture the current scope and ask again for the updated plans" in str(missing.content)
            recorded = await client.call_tool("tapl_approve_execution", {**approval, "approval_scope": question["scope"]})
            assert not recorded.is_error
            state = recorded.structured_content["state_summary"]
            assert state["execution_approval"]["approved"]
            assert "execution_confirmation" not in state
            assert not (await client.call_tool("tapl_start_task", {"task_id": "TASK-001", **args})).is_error
            app.apply_plan("PLAN-001", objective="Deploy the API to staging")
            chat_approval = await client.call_tool("tapl_approve_execution", {
                "prompt": "Deploy the API to staging", "source": "explicit_user", **args,
            })
            assert not chat_approval.is_error
            assert chat_approval.structured_content["approval"]["source"] == "explicit_user"
            assert chat_approval.structured_content["state_summary"]["execution_approval"]["approved"]

    asyncio.run(exercise())


@pytest.mark.parametrize("archived_type,approved", [("answer", False), ("investigation", False), ("planning", True)])
def test_completed_non_durable_answer_and_confirmed_planning_allow_next_direct_request(tmp_path, archived_type, approved):
    app = application(tmp_path)
    observe_turn(app, "earlier-request")
    run = app.summarize_run("Earlier request", work_type=archived_type, workflow_mode="fast")["active_run"]
    if approved:
        app.apply_plan("PLAN-001", title="Proceed", status="Finalized")
        approve_from_question(app)
    app.finish_run("Done", expected_run_id=run["id"], memory_review={"decision": "skip", "reason": "Fixture."})
    app.finish_archive("done", expected_run_id=run['id'])
    prepare(app, "implementation", "Implement unrelated task B")
    approve(app, "Implement unrelated task B")


@pytest.mark.parametrize("host_hook", [False, True])
def test_scoped_approval_requires_valid_task_and_current_start_proof(tmp_path, host_hook):
    app = application(tmp_path)
    if host_hook:
        observe_turn(app, "implementation-request")
    prepare(app, "implementation", "Implement A")
    app.create_task("TASK-002", "Dependent", "PLAN-001", "Goal", "Edit", "Check", depends_on=["TASK-001"])
    app.create_task("TASK-003", "Invalid plan", "PLAN-999", "Goal", "Edit", "Check")
    app.create_task("TASK-004", "Parallel", "PLAN-001", "Goal", "Edit", "Check",
                    execution_mode="parallel", executor_kind="subagent", parallel_group="pair")
    approve(app, "Implement A")
    for task_id in ("TASK-002", "TASK-003", "TASK-004"):
        with pytest.raises(ValueError):
            app.start_task(task_id)
    app.start_task("TASK-001")
    with app._connection() as conn:
        evidence.require_active_execution(conn)
    app.record_approval(decision="rejected", prompt="Stop", source="explicit_user")
    approve_from_question(app)
    with app._connection() as conn, pytest.raises(ValueError, match="Start a task"):
        evidence.require_active_execution(conn)
    app.start_task("TASK-001")
    with app._connection() as conn:
        evidence.require_active_execution(conn)
        conn.execute("UPDATE items SET archived=1 WHERE kind='task'")
        with pytest.raises(ValueError, match="Start a task"):
            evidence.require_active_execution(conn)
