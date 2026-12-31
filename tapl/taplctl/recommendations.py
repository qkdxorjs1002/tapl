"""Pure state-to-recommendation helpers for TAPL workflow clients."""

from __future__ import annotations

from typing import Any

from . import db, requirements, workflow_rules


def next_recommendations(
    state: dict[str, Any], plan_task_execute: dict[str, Any]
) -> list[dict[str, str]]:
    """Return the next safe workflow actions for a status payload.

    ``plan_task_execute`` remains part of the public function contract so all
    callers can supply the validation receipt alongside the state snapshot.
    Recommendations currently derive from the snapshot itself.
    """

    advisory_recommendations = advisory_selection_recommendations(plan_task_execute)
    run = state.get("active_run") if isinstance(state.get("active_run"), dict) else None
    if not run:
        queued = state.get("queued_runs") if isinstance(state.get("queued_runs"), list) else []
        if queued:
            return [
                recommendation(
                    "inspect-status",
                    "Queued split runs exist but none has satisfied dependencies; inspect waiting_on before continuing.",
                )
            ]
        return [
            recommendation(
                "classify-request",
                "Summarize the whole request and identify topics for separate plans in one run; split runs only when requested.",
            )
        ]

    if str(run.get("request_summary") or "") == db.DEFAULT_REQUEST_SUMMARY:
        return [
            recommendation(
                "classify-request",
                "The active run is fresh; summarize the whole request and plan independent topics separately in this run.",
            )
        ]

    if workflow_rules.review_pending(state):
        return [recommendation("review-memory", workflow_rules.REVIEW_GUIDANCE)] + advisory_recommendations
    if workflow_rules.rejected(state):
        return [recommendation("await-user-confirmation",
                               "Execution was rejected. Wait for new explicit authorization before executing.")]
    if (run.get("work_type") != "planning" and str(run.get("result_summary") or "").strip()
            and not state.get("incomplete_tasks") and not state.get("active_batches")):
        if (run.get("record_mode") == "lightweight" and not run.get("split_group_id")
                and not state.get("plans") and not state.get("tasks") and not state.get("findings")):
            return [recommendation(
                "archive-run", "Result saved. Reply now if the Stop hook will archive this RUN. "
                "Otherwise use tapl_finish_archive with the same expected_run_id.",
            )]
        return [recommendation("archive-run", "The result is recorded. Use `tapl_finish_archive` with the original `expected_run_id`.")]

    plans = state.get("plans") if isinstance(state.get("plans"), list) else []
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    is_planning_scope = str(run.get("work_type") or "") == "planning"
    if not plans:
        if str(run.get("record_mode") or db.DEFAULT_RECORD_MODE) == "lightweight":
            if is_planning_scope:
                return [planning_confirmation_recommendation()]
            return [
                recommendation(
                    "finish-run",
                    (
                        "Complete this read-only RUN without plan/task records. Save the verified result with "
                        "tapl_finish_run. Reclassify and plan before any durable change."
                    ),
                )
            ]
        return [
            recommendation(
                "apply-plan",
                "Create a separate plan with a distinct plan_id for every independent topic in the active run before task design.",
            )
        ]
    if not tasks:
        if is_planning_scope:
            return [planning_confirmation_recommendation()]
        return [
            recommendation(
                "decide-after-plan",
                (
                    "Ensure all topic plans are stored before task design. Finish the run for analysis or reporting scope; "
                    "create a task when the user clearly asks to proceed. Ask if the next stage is undecided."
                ),
            )
        ]

    approval = (state.get("approvals") or {}).get(db.DEFAULT_APPROVAL_KIND) or {}
    if state.get("incomplete_tasks", 0) and approval.get("state") != "approved":
        if state.get("active_batches"):
            return [recommendation("recover-parallel-batch", "Recover the batch before restarting under a new approval.")]
        if any(str(plan.get("status")).lower() != "finalized" for plan in plans):
            return [recommendation("apply-plan", "Finalize the current plans before recording execution approval.")]
        return [
            recommendation(
                "approve-execution",
                "Executable tasks exist but execution approval is not recorded.",
            )
        ] + advisory_recommendations

    in_progress = first_task_with_status(tasks, ("In Progress",))
    if in_progress:
        if state.get("restart_required"):
            if state.get("active_batches"):
                return [recommendation("recover-parallel-batch", "Recover executions from the earlier approval.")]
            return [recommendation("start-task", f"Restart {workflow_rules.label(in_progress)} under the current approval.")]
        parallel_in_progress = [
            task
            for task in tasks
            if task.get("status") == "In Progress"
            and task.get("execution_mode") == "parallel"
            and task.get("executor_kind") == "subagent"
        ]
        if parallel_in_progress:
            return [
                recommendation(
                    "settle-parallel-task",
                    (
                        "One or more parallel subagent tasks are active; use the exact "
                        "execution id from the dispatch manifest to prevent stale settlement."
                    ),
                ),
                recommendation(
                    "recover-parallel-batch",
                    "Use the dispatch manifest batch id if an interrupted batch must return to Pending.",
                ),
            ] + advisory_recommendations
        return [
            recommendation(
                "complete-or-block-task",
                "A task is in progress; complete or block it before starting another.",
            ),
            recommendation(
                "block-task",
                "Use this if the current task cannot proceed.",
            ),
        ] + advisory_recommendations

    action, selected = workflow_rules.next_pending(state)
    if action:
        ids = ", ".join(map(workflow_rules.label, selected))
        reasons = {
            "start-task": f"Start {ids} immediately before execution.",
            "dispatch-parallel-tasks": (
                f"Dispatch {ids}. Set execution_metadata[task_id] directly to {{model, reasoning_effort}} "
                "from the saved allowlist and live tool for each task."
            ),
            "resolve-blocker": (
                f"{ids} is blocked. Resolve and resume when possible. Otherwise report gaps and leave the RUN open. "
                "Do not skip a blocker to advance, finish or archive."
            ),
            "revise-task": f"Check the plan, dependencies, delegation setup and owned paths for {ids} before execution.",
        }
        return [recommendation(action, reasons[action])] + advisory_recommendations
    if any(issue.get("code") == "execution_approval_missing" for issue in plan_task_execute.get("errors", [])):
        return [recommendation("inspect-status", "Review completed tasks with missing execution approval.")]

    if int(state.get("incomplete_tasks") or 0) == 0:
        return [
            recommendation(
                "finish-run",
                requirements.notice(state.get("coverage")) or
                "All tasks are complete; record the final result before archiving.",
            ),
        ] + advisory_recommendations

    return [
        recommendation(
            "inspect-status",
            "No single safe lifecycle command was inferred; inspect current state.",
        )
    ] + advisory_recommendations


def advisory_selection_recommendations(
    plan_task_execute: dict[str, Any],
) -> list[dict[str, str]]:
    """Surface advisory record gaps without changing the primary safe action."""

    issues = (
        plan_task_execute.get("issues")
        if isinstance(plan_task_execute, dict)
        and isinstance(plan_task_execute.get("issues"), list)
        else []
    )
    if not any(
        isinstance(item, dict)
        and str(item.get("severity") or "") == "warning"
        and str(item.get("code") or "").startswith("advisory_")
        for item in issues
    ):
        return []
    return [
        recommendation(
            "review-advisory-selection-context",
            (
                "Advisory profile or model-selection context has gaps; review validation warnings and record "
                "the missing rationale or profile details without treating them as execution blockers."
            ),
        )
    ]


def recommendation(name: str, reason: str) -> dict[str, str]:
    """Create the stable recommendation shape used by MCP adapters."""

    return {"name": name, "reason": reason}


def planning_confirmation_recommendation() -> dict[str, str]:
    """Keep planning-only work open until the user chooses its disposition."""

    return recommendation(
        "confirm-after-plan",
        (
            "Report the plan and keep it active for planning-only work. Follow a clear instruction to proceed with "
            "the next stage. If that choice is unresolved, ask with a host question tool and wait. "
            "Do not finish or archive before the user chooses closure."
        ),
    )


def first_task_with_status(
    tasks: list[dict[str, Any]], statuses: tuple[str, ...]
) -> dict[str, Any] | None:
    """Return the first task matching any requested workflow status."""

    for task in tasks:
        if str(task.get("status") or "") in statuses:
            return task
    return None
