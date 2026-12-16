"""Pure projections from application payloads to MCP responses."""

from __future__ import annotations

from collections import Counter
import json
from typing import Any

from . import db


def compact_payload(**values: Any) -> dict[str, Any]:
    """Omit top-level ``None`` values while preserving nested JSON nulls."""

    return {name: value for name, value in values.items() if value is not None}


def compact_item_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Omit only a generated body exactly reproducible from retained fields."""

    item = payload.get("item")
    if payload.get("ok") is not True or not isinstance(item, dict):
        return payload
    kind = item.get("kind")
    if kind == "plan":
        renderer = db.render_plan_body
    elif kind == "task":
        renderer = db.render_task_body
    else:
        # A finding's body is its primary content, not a generated duplicate.
        return payload
    fields = [name for _, name in db.markdown_body_fields(kind)]
    if not isinstance(item.get("body"), str) or any(
        not isinstance(item.get(name), str) for name in fields
    ):
        return payload
    if item["body"] != renderer(**{name: item[name] for name in fields}):
        return payload
    return {**payload, "item": {key: value for key, value in item.items() if key != "body"}}


def compact_read(payload: dict[str, Any], *, include_events: bool = False) -> dict[str, Any]:
    """Project agent reads after evidence collection. Never alter the stored or Viewer data."""
    result = {key: value for key, value in payload.items() if key not in {
        "config", "viewer_capabilities", "reference_limits", "search_config",
    }}
    if "schema" in result:
        result["schema"] = select_receipt_fields(result["schema"], ("schema_version",))
    if "settings" in result:
        result["settings"] = {key: value for key, value in result["settings"].items()
                              if key not in {"fields", "defaults"}}
    if "references" in result:
        refs = result.pop("references")
        result["reference_counts"] = dict(Counter(row["stage"] for row in refs))
    if "active_runs" in result and result["active_runs"] == [result.get("active_run") or result.get("run")]:
        del result["active_runs"]
    if "events" in result and not include_events:
        result["event_count"] = len(result.pop("events"))
    criteria = result.get("coverage", {}).get("requirements")

    def project(item: dict[str, Any]) -> dict[str, Any]:
        row = compact_item_payload({"ok": True, "item": item})["item"]
        if row.get("kind") == "plan" and criteria is not None and "coverage" in row:
            if row["coverage"] == [r for r in criteria if r["plan_id"] == row.get("plan_id")]:
                row = {k: v for k, v in row.items() if k != "coverage"}
        return row

    for key in ("plans", "tasks", "items"):
        if key in result:
            result[key] = [project(item) for item in result[key]]
    return result


def compact_write_state(state: dict[str, Any]) -> dict[str, Any]:
    """Keep actionable state and pending approvals. The receipt already names the session."""
    result = {key: value for key, value in state.items() if key != "session_id"}
    if "counts" in result:
        result["counts"] = {key: count for key, count in result["counts"].items()
                            if count or key in {"plans", "tasks"}}
    if "task_counts" in result:
        result["task_counts"] = {key: count for key, count in result["task_counts"].items() if count}
    return result


def mcp_next_recommendations(payload: dict[str, Any]) -> dict[str, Any]:
    """Name TAPL tools for MCP actions and leave host interactions to the agent."""

    tool_map: dict[str, str | list[str] | None] = {
        "configure-subagents": None,
        "review-settings-upgrade": None,
        "review-subagent-models": None,
        "classify-request": ["tapl_summarize_run", "tapl_split_run"],
        "summarize-request": "tapl_summarize_run",
        "apply-plan": "tapl_apply_plan",
        "create-task": "tapl_create_task",
        "decide-after-plan": ["tapl_create_task", "tapl_finish_run"],
        "confirm-after-plan": None,
        "approve-execution": "tapl_approve_execution",
        "await-user-confirmation": None,
        "settle-parallel-task": ["tapl_complete_task", "tapl_block_task", "tapl_skip_task"],
        "recover-parallel-batch": "tapl_recover_batch",
        "complete-or-block-task": ["tapl_complete_task", "tapl_block_task"],
        "block-task": "tapl_block_task",
        "dispatch-parallel-tasks": "tapl_dispatch_tasks",
        "review-advisory-selection-context": "tapl_get_status",
        "start-task": "tapl_start_task",
        "resolve-blocker": "tapl_get_status",
        "revise-task": "tapl_get_status",
        "finish-run": "tapl_finish_run",
        "review-memory": "tapl_finish_run",
        "archive-run": "tapl_finish_archive",
        "inspect-status": "tapl_get_status",
        "refresh-authoring-policy": "tapl_get_next",
        "refresh-behavior-policy": "tapl_get_next",
    }
    recommendations: list[dict[str, Any]] = []
    for recommendation in payload.get("recommendations") or []:
        if not isinstance(recommendation, dict):
            continue
        item = dict(recommendation)
        tool = tool_map.get(str(item.get("name") or ""), "tapl_get_status")
        if tool is None:
            item.pop("tool", None)
        else:
            item["tool"] = tool
        recommendations.append(item)
    return {**payload, "recommendations": recommendations}


def select_receipt_fields(value: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    """Keep only model-actionable identity and state fields from one application object."""

    if not isinstance(value, dict):
        return {}
    return {
        field: value[field]
        for field in fields
        if field in value and value[field] not in (None, "", [], {})
    }


def compact_validation_receipt(value: Any) -> dict[str, Any]:
    """Summarize validation without repeating full error and warning collections."""

    if not isinstance(value, dict):
        return {}
    issues = value.get("issues") if isinstance(value.get("issues"), list) else []
    # Warnings can precede blockers in validation order. Never hide an error
    # (or an unfamiliar issue) behind a short warning-only preview.
    required = [issue for issue in issues if not isinstance(issue, dict) or issue.get("severity") != "warning"]
    warnings = [issue for issue in issues if isinstance(issue, dict) and issue.get("severity") == "warning"]
    selected = required + warnings[:max(0, 3 - len(required))]
    selected_issues = [
        select_receipt_fields(
            issue,
            ("severity", "code", "stable_id", "message", "remediation"),
        )
        for issue in selected
        if isinstance(issue, dict)
    ]
    receipt: dict[str, Any] = {"ok": bool(value.get("ok", not issues))}
    if issues:
        receipt["issue_count"] = len(issues)
        receipt["issues"] = selected_issues
        if len(issues) > len(selected_issues):
            receipt["omitted_issue_count"] = len(issues) - len(selected_issues)
    return receipt


def compact_batch_receipt(payload: dict[str, Any], *, include_contract: bool) -> dict[str, Any]:
    """Preserve settlement ids and, for dispatch, the contract needed to launch workers."""

    receipt: dict[str, Any] = {}
    batch = select_receipt_fields(
        payload.get("batch"),
        ("batch_id", "id", "state", "parallel_group", "failure_policy"),
    )
    if batch:
        # ``batch_id`` is the public identifier; avoid returning the same value twice.
        if batch.get("batch_id") == batch.get("id"):
            batch.pop("id", None)
        receipt["batch"] = batch

    base_fields = (
        "execution_id",
        "task_id",
        "execution_state",
        "task_status",
        "executor_ref",
        "model",
        "reasoning_effort",
        "execution_error",
    )
    contract_fields = (
        "title",
        "spec_id",
        "goal",
        "action",
        "verification",
        "execution_mode",
        "executor_kind",
        "parallel_group",
        "owned_paths",
        "owned_paths_json",
        "custom_fields",
    )
    executions = []
    for execution in payload.get("executions") or []:
        selected = select_receipt_fields(
            execution,
            base_fields + (contract_fields if include_contract else ()),
        )
        owned_paths_json = selected.pop("owned_paths_json", None)
        if owned_paths_json:
            try:
                selected["owned_paths"] = json.loads(owned_paths_json)
            except (TypeError, json.JSONDecodeError):
                selected["owned_paths"] = owned_paths_json
        if selected:
            executions.append(selected)
    if executions:
        receipt["executions"] = executions
    return receipt


_RUN_FIELDS = (
    "id", "session_id", "slug", "status", "work_type", "workflow_mode", "record_mode",
    "split_group_id", "split_key", "split_position",
)
_OBJECT_FIELDS = {
    "active_run": _RUN_FIELDS,
    "next_active_run": _RUN_FIELDS,
    "item": ("id", "stable_id", "kind", "status"),
    "approval": ("id", "kind", "decision", "source"),
    "archive": ("id", "slug", "run_id"),
}
_OPERATION_FIELDS = {
    "run_summarize": ("recall",),
    "run_finish": ("memory",),
    "references_use": ("run_id", "outcomes", "counts"),
}


def _compact_queued_runs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    fields = (
        "id", "session_id", "status", "work_type", "workflow_mode", "record_mode",
        "split_group_id", "split_key", "split_position", "depends_on", "waiting_on", "ready",
    )
    return [
        selected for queued in payload.get("queued_runs") or []
        if (selected := select_receipt_fields(queued, fields))
    ]


def mcp_write_receipt(payload: dict[str, Any], *, operation: str) -> dict[str, Any]:
    """Convert application JSON into a compact MCP-facing write receipt."""

    receipt: dict[str, Any] = {
        "ok": bool(payload.get("ok", True)),
        "operation": str(payload.get("operation") or operation),
    }
    if payload.get("session_id"):
        receipt["session_id"] = payload["session_id"]
    for key in ("authoring_policy", "policy_refresh_required", "behavior_update", "coverage"):
        if key in payload:
            receipt[key] = payload[key]
    if payload.get("recommendations"):
        receipt["recommendations"] = mcp_next_recommendations(payload)["recommendations"]
    if receipt["operation"] == "subagents_configure":
        for key in ("path", "client", "subagents_config_key", "changed", "subagents", "subagent_guidance"):
            if key in payload:
                receipt[key] = payload[key]
    for key in _OPERATION_FIELDS.get(operation, ()):
        if key in payload:
            receipt[key] = payload[key]
    for key, fields in _OBJECT_FIELDS.items():
        selected = select_receipt_fields(payload.get(key), fields)
        if selected:
            receipt[key] = selected

    if payload.get("split_group_id"):
        receipt["split_group_id"] = payload["split_group_id"]
    if queued_runs := _compact_queued_runs(payload):
        receipt["queued_runs"] = queued_runs

    if payload.get("settled_execution_id"):
        receipt["settled_execution_id"] = payload["settled_execution_id"]
    receipt.update(
        compact_batch_receipt(
            payload,
            include_contract=receipt["operation"] == "task_dispatch",
        )
    )
    validation_receipt = compact_validation_receipt(payload.get("plan_task_execute"))
    if validation_receipt:
        receipt["plan_task_execute"] = validation_receipt
    return receipt
