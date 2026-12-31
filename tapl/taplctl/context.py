"""Lifecycle context packets for tapl hooks and CLI output."""

from __future__ import annotations

import sqlite3
from typing import Any

from .settings import profile_upgrade
from . import behavior, config as tapl_config, db, prompt as tapl_prompt, requirements, workflow_engine, workflow_rules


def external_findings_guidance() -> str:
    return tapl_prompt.external_findings_guidance()


def build_context(
    conn: sqlite3.Connection,
    *,
    event: str,
    settings: tapl_config.TaplConfig,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    decision = workflow_engine.decide(conn, settings)
    state, plan_task = decision.state, decision.check
    authoring_policy = state["authoring_policy"]
    prompt = prompt_summary(payload or {})
    helper = "agent_id" in (payload or {})
    confirmation = state["execution_confirmation"] if not helper and event in {"UserPromptSubmit", "Manual"} else None
    covered_issue_codes = covered_validation_issue_codes(state, plan_task)
    return {
        "ok": True,
        "event": event,
        "session_id": db.connection_session_id(conn),
        "active_run": active_run_summary(state),
        "queued_runs": state.get("queued_runs", []),
        "counts": {
            "plans": len(state.get("plans", [])),
            "tasks": len(state.get("tasks", [])),
            "incomplete_tasks": state.get("incomplete_tasks", 0),
            "active_batches": len(state.get("active_batches", [])),
            "active_executions": len(state.get("active_executions", [])),
            "queued_runs": len(state.get("queued_runs", [])),
        },
        "active_batches": state.get("active_batches", []),
        "active_executions": state.get("active_executions", []),
        "config": settings.as_dict(),
        "authoring_policy": authoring_policy,
        "plan_task_execute": plan_task,
        "instructions": [tapl_prompt.session_routing_guidance()] + (
            ["You are a helper in this parent session. Reuse its session_id for permitted TAPL reads; report your result to the parent. The parent owns run creation, workflow changes, approval, completion, and archival."]
            if helper else instructions(event=event)
        ),
        "workflow_guidance": [] if helper else workflow_guidance(
            event=event,
            state=state,
            subagents=settings.subagents,
            authoring_detail=settings.workflow.authoring_detail,
            settings=settings,
        ),
        "next_actions": [] if helper else (
            ["Call `tapl_get_next` and ask the first-use SubAgent preference question before delegating."]
            if event != "SessionStart" and event != "Stop" and not settings.subagents.setup_complete
            else []
        ) + (
            ["Check settings_upgrade in tapl_get_next. Ask once about the new default before changing settings."]
            if event == "UserPromptSubmit" and profile_upgrade(settings.behavior.legacy_profile) else []
        ) + next_actions(state, plan_task, event, confirmation=confirmation),
        "validation_issues": validation_issues(plan_task, covered_issue_codes),
        "coverage_reminder": requirements.reminder(state) if not helper else "",
        "prompt_summary": prompt,
    }


def format_context(packet: dict[str, Any]) -> str:
    run = packet["active_run"]
    counts = packet["counts"]
    lines = [
        "tapl context:",
        f"- session_id: {packet.get('session_id', '')!r}; pass this exact value on every TAPL tool call.",
    ]
    # A freshly opened root turn needs only the entry rule and owner identity.
    # Keep the full packet for structured clients, helpers and resumed work.
    if (packet["event"] == "UserPromptSubmit" and run.get("request_summary") == db.DEFAULT_REQUEST_SUMMARY
            and not run.get("split_group_id") and not any(counts.values())
            and packet.get("workflow_guidance") and not packet.get("validation_issues")
            and not packet.get("coverage_reminder")):
        return "\n".join([*lines, *packet.get("instructions", []), packet["workflow_guidance"][0]])
    if packet.get("coverage_reminder"):
        lines.append("- " + packet["coverage_reminder"])
    authoring_policy = packet.get("authoring_policy")
    if authoring_policy:
        lines.append(
            f"- PLAN/TASK authoring detail: {authoring_policy['effective']} "
            f"(configured: {authoring_policy['configured']}; workflow mode: {authoring_policy['workflow_mode'] or 'none'})."
        )
    if run["present"]:
        summary = f"active run: {run['request_summary']}" if run["request_summary"] else "active run present"
        lines.append(
            f"- State: {summary}; plans={counts['plans']}, tasks={counts['tasks']}, "
            f"incomplete={counts['incomplete_tasks']}."
        )
    else:
        lines.append("- State: no active run.")
    if counts.get("queued_runs"):
        queued_labels = ", ".join(
            str(item.get("split_key") or item.get("id") or "queued")
            for item in packet.get("queued_runs", [])
            if isinstance(item, dict)
        )
        lines.append(
            f"- Queue: {counts['queued_runs']} split run(s) waiting"
            f"{f' ({queued_labels})' if queued_labels else ''}."
        )

    for item in packet.get("instructions", []):
        lines.append(f"- {item}")
    guidance = [str(item).strip() for item in packet.get("workflow_guidance", []) if str(item).strip()]
    if guidance:
        lines.append("")
        lines.extend(guidance_lines(guidance))
    next_actions = [str(item).strip() for item in packet["next_actions"] if str(item).strip()]
    if next_actions:
        lines.append("")
        lines.append("## Next Actions")
        for item in next_actions:
            lines.append(f"- {item}")
    validation_items = [
        str(item).strip() for item in packet.get("validation_issues", []) if str(item).strip()
    ]
    if validation_items:
        lines.append("")
        lines.append("## Validation Issues")
        for item in validation_items:
            lines.append(f"- {item}")
    return "\n".join(lines)


def guidance_lines(items: list[str]) -> list[str]:
    lines: list[str] = []
    for index, item in enumerate(items):
        if index:
            lines.append("")
        if "\n" in item or item.lstrip().startswith("#"):
            lines.append(item)
        else:
            lines.append(f"- {item}")
    return lines


def active_run_summary(state: dict[str, Any]) -> dict[str, Any]:
    run = state.get("active_run")
    if not run:
        return {
            "present": False,
            "session_id": state.get("session_id", ""),
            "request_summary": "",
            "result_summary": "",
            "work_type": "",
            "workflow_mode": "",
            "record_mode": "",
            "split_group_id": "",
            "split_key": "",
            "split_position": 0,
            "created_at": "",
        }
    return {
        "present": True,
        "id": run.get("id"),
        "session_id": run.get("session_id", ""),
        "request_summary": run.get("request_summary") or "",
        "result_summary": run.get("result_summary") or "",
        "work_type": run.get("work_type") or db.DEFAULT_WORK_TYPE,
        "workflow_mode": run.get("workflow_mode") or db.DEFAULT_WORKFLOW_MODE,
        "record_mode": run.get("record_mode") or db.DEFAULT_RECORD_MODE,
        "split_group_id": run.get("split_group_id") or "",
        "split_key": run.get("split_key") or "",
        "split_position": run.get("split_position") or 0,
        "created_at": run.get("created_at") or "",
    }


def instructions(*, event: str) -> list[str]:
    return []


def workflow_guidance(
    *,
    event: str,
    state: dict[str, Any],
    subagents: tapl_config.SubagentsConfig | None = None,
    authoring_detail: str = tapl_config.DEFAULT_AUTHORING_DETAIL,
    behavior_profiles: tuple[str, ...] = behavior.DEFAULT_PROFILES,
    settings: tapl_config.TaplConfig | None = None,
) -> list[str]:
    return tapl_prompt.context_workflow_guidance(
        event=event,
        state=state,
        subagents=subagents,
        authoring_detail=authoring_detail,
        behavior_profiles=behavior_profiles,
        settings=settings,
    )


def next_actions(
    state: dict[str, Any],
    plan_task: dict[str, Any],
    event: str,
    *,
    confirmation: dict[str, Any] | None = None,
) -> list[str]:
    actions: list[str] = []
    if event == "SessionStart":
        if state.get("incomplete_tasks", 0):
            actions.append(tapl_prompt.session_start_incomplete_next_action())
            execution_action = task_execution_next_action(state)
            if state.get("active_batches") and execution_action:
                actions.append(execution_action)
        return actions

    if not state.get("active_run"):
        queued = state.get("queued_runs") if isinstance(state.get("queued_runs"), list) else []
        if queued:
            actions.append(
                "Queued split runs are waiting on unfinished dependencies; inspect their waiting_on fields before new durable work."
            )
        else:
            actions.append("Create an active workflow run before durable work.")
        return actions

    run = state.get("active_run") if isinstance(state.get("active_run"), dict) else {}
    if run.get("request_summary") == db.DEFAULT_REQUEST_SUMMARY:
        return [tapl_prompt.summarize_request_next_action()]
    if event == "UserPromptSubmit" and state.get("plans"):
        actions.append(requirements.FOLLOW_UP_GUIDANCE)
    primary = workflow_engine.Decision(state, plan_task).actions()[0]
    action = primary["name"]
    if action == "review-memory":
        return actions + [workflow_rules.REVIEW_GUIDANCE]
    if action == "await-user-confirmation":
        return actions + [tapl_prompt.approval_rejected_next_action()]
    if run.get("work_type") == "planning" and not state.get("tasks"):
        confirmation = None
    if event == "UserPromptSubmit":
        direction_action = active_run_direction_next_action(state)
        if direction_action:
            actions.append(direction_action)
    if action == "archive-run":
        return actions + [primary["reason"]]
    if action == "confirm-after-plan":
        return actions + [primary["reason"]]
    if action == "finish-run":
        return actions + [tapl_prompt.lightweight_run_next_action() if run.get("record_mode") == "lightweight"
                          else primary["reason"]]
    if action in {"recover-parallel-batch", "inspect-status"}:
        return actions + [primary["reason"]]
    if confirmation and (state.get("tasks") or state.get("plans")):
        actions.append(tapl_prompt.execution_confirmation_next_action(confirmation))
    if action == "apply-plan" and not state.get("plans"):
        actions.append(tapl_prompt.create_plan_next_action())
    elif action == "decide-after-plan":
        actions.append(tapl_prompt.decide_after_plan_next_action())
    if state.get("incomplete_tasks", 0) and not confirmation:
        approval_action = approval_next_action(plan_task)
        if approval_action:
            actions.append(approval_action)
        execution_action = task_execution_next_action(state)
        if execution_action:
            actions.append(execution_action)
        actions.append(tapl_prompt.stop_incomplete_tasks_next_action())
    return actions


def covered_validation_issue_codes(state: dict[str, Any], plan_task: dict[str, Any]) -> set[str]:
    codes: set[str] = set()
    if not state.get("active_run"):
        return codes
    run = state.get("active_run") if isinstance(state.get("active_run"), dict) else {}
    if (
        not state.get("plans")
        and str(run.get("record_mode") or db.DEFAULT_RECORD_MODE) != "lightweight"
    ):
        codes.add("missing_plan")
    if state.get("incomplete_tasks", 0):
        if approval_next_action(plan_task):
            codes.update({"execution_approval_missing", "execution_approval_rejected"})
        execution_action = task_execution_next_action(state)
        if execution_action:
            codes.add("multiple_tasks_in_progress")
    return codes


def validation_issues(
    plan_task: dict[str, Any],
    covered_issue_codes: set[str],
    *,
    max_items: int = 3,
) -> list[str]:
    items: list[str] = []
    for issue in plan_task.get("issues") or []:
        if not isinstance(issue, dict):
            continue
        if issue.get("code") in covered_issue_codes:
            continue
        message = str(issue.get("message") or "").strip()
        remediation = str(issue.get("remediation") or "").strip()
        if not message and not remediation:
            continue
        items.append(f"{message} {remediation}".strip())
        if len(items) >= max_items:
            break
    return items


def active_run_direction_next_action(state: dict[str, Any]) -> str:
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    in_progress = [task for task in tasks if str(task.get("status") or "") == "In Progress"]
    if in_progress:
        active_batches = state.get("active_batches")
        if isinstance(active_batches, list) and active_batches:
            labels = ", ".join(task_label(task) for task in in_progress)
            return tapl_prompt.run_stopped_during_batch_next_action(labels)
        label = task_label(in_progress[0])
        return tapl_prompt.run_stopped_during_task_next_action(label)

    if state.get("incomplete_tasks", 0):
        return tapl_prompt.incomplete_run_next_action()

    if state.get("plans") or state.get("tasks") or state.get("findings"):
        return tapl_prompt.active_run_request_next_action()

    return ""


def approval_next_action(plan_task: dict[str, Any]) -> str:
    issues = plan_task.get("issues") if isinstance(plan_task.get("issues"), list) else []
    codes = {str(issue.get("code") or "") for issue in issues if isinstance(issue, dict)}
    if "execution_approval_rejected" in codes:
        return tapl_prompt.approval_rejected_next_action()
    if "execution_approval_missing" in codes:
        return tapl_prompt.approval_missing_next_action()
    return ""


def task_execution_next_action(
    state: dict[str, Any],
) -> str:
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    if not tasks:
        return ""
    if workflow_rules.rejected(state):
        return tapl_prompt.approval_rejected_next_action()
    if not execution_approved(state):
        return ""
    if state.get("restart_required"):
        if state.get("active_batches"):
            return "Recover the previous batch with tapl_recover_batch before a new dispatch."
        return "Restart the current task with tapl_start_task under the new approval."

    active_batches = state.get("active_batches")
    if isinstance(active_batches, list) and active_batches:
        if len(active_batches) > 1:
            batch_ids = ", ".join(batch_id(payload) for payload in active_batches)
            return tapl_prompt.multiple_active_batches_next_action(batch_ids)
        payload = active_batches[0] if isinstance(active_batches[0], dict) else {}
        batch = payload.get("batch") if isinstance(payload.get("batch"), dict) else {}
        executions = payload.get("executions") if isinstance(payload.get("executions"), list) else []
        assignments = ", ".join(
            execution_assignment(execution)
            for execution in executions
            if isinstance(execution, dict)
        )
        return tapl_prompt.continue_parallel_batch_next_action(
            str(batch.get("batch_id") or batch.get("id") or "batch"),
            assignments or "no execution rows; recover this stale batch",
        )

    active_task_ids = {
        task_label(execution)
        for execution in (
            state.get("active_executions")
            if isinstance(state.get("active_executions"), list)
            else []
        )
        if isinstance(execution, dict)
    }
    missing_parallel_execution = [
        task
        for task in tasks
        if str(task.get("status") or "") == "In Progress"
        and str(task.get("execution_mode") or "sequential") == "parallel"
        and task_label(task) not in active_task_ids
    ]
    if missing_parallel_execution:
        labels = ", ".join(task_label(task) for task in missing_parallel_execution)
        return tapl_prompt.repair_missing_parallel_execution_next_action(labels)

    in_progress = [task for task in tasks if str(task.get("status") or "") == "In Progress"]
    if len(in_progress) > 1:
        labels = ", ".join(task_label(task) for task in in_progress)
        return tapl_prompt.multiple_in_progress_next_action(labels)
    if in_progress:
        task = in_progress[0]
        label = task_label(task)
        return tapl_prompt.continue_task_next_action(label)

    action, selected = workflow_rules.next_pending(state)
    if not selected:
        return ""
    label = task_label(selected[0])
    if action == "dispatch-parallel-tasks":
        return tapl_prompt.dispatch_parallel_tasks_next_action(" ".join(map(task_label, selected)))
    if action == "start-task":
        return tapl_prompt.start_task_next_action(label)
    if action == "resolve-blocker":
        return tapl_prompt.resolve_blocked_task_next_action(label)
    return f"Review {label} dependencies, plan, delegation setup and owned paths before executing."


def execution_approved(state: dict[str, Any]) -> bool:
    approval = (
        (state.get("approvals") or {}).get(db.DEFAULT_APPROVAL_KIND)
        if isinstance(state.get("approvals"), dict)
        else {}
    )
    return isinstance(approval, dict) and approval.get("state") == "approved"


def batch_id(payload: dict[str, Any]) -> str:
    batch = payload.get("batch") if isinstance(payload.get("batch"), dict) else {}
    return str(batch.get("batch_id") or batch.get("id") or "batch")


def execution_assignment(execution: dict[str, Any]) -> str:
    return (
        f"{task_label(execution)}={execution.get('execution_id') or 'missing-id'}"
        f"({execution.get('execution_state') or 'unknown'})"
    )


def task_label(task: dict[str, Any]) -> str:
    return str(task.get("stable_id") or task.get("task_id") or "task")


def prompt_summary(payload: dict[str, Any]) -> str:
    for key in ("prompt", "user_prompt", "message"):
        value = payload.get(key)
        if isinstance(value, str):
            return value.strip()[:240]
    return ""
