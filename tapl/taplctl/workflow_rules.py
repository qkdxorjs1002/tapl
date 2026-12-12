"""Execution decisions shared by the writer, MCP, validation and hooks."""

from __future__ import annotations

from pathlib import PureWindowsPath
import sys
from typing import Any

State = dict[str, Any]
Task = dict[str, Any]


def label(task: Task) -> str:
    return str(task.get("stable_id") or task.get("task_id") or "")


def normalize_owned_path(path: str) -> str:
    value = path.strip().replace("\\", "/")
    if value.startswith("/") or PureWindowsPath(value).drive or "\0" in value:
        return ""
    parts = []
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return ""
            parts.pop()
        else:
            parts.append(part)
    value = "/".join(parts)
    return value.casefold() if sys.platform in {"darwin", "win32"} else value


def owned_paths_overlap(left: str, right: str) -> bool:
    a, b = normalize_owned_path(left), normalize_owned_path(right)
    return not a or not b or a == b or a.startswith(b + "/") or b.startswith(a + "/")


def unmet_dependencies(task: Task, by_id: dict[str, Task]) -> list[str]:
    return [key for key in task.get("depends_on") or []
            if by_id.get(key, {}).get("status") != "Completed" or by_id[key].get("archived")]


def finalized(state: State, task: Task) -> bool:
    return any(label(plan) == task.get("spec_id") and not plan.get("archived")
               and str(plan.get("status")).lower() == "finalized" for plan in state.get("plans", []))


def earlier_unfinished(tasks: list[Task], task: Task) -> list[Task]:
    return [other for other in tasks if label(other) < label(task)
            and other.get("status") in ("Pending", "Blocked")]


def sequential_issue(state: State, task: Task) -> str:
    if task.get("status") not in ("Pending", "In Progress", "Blocked") or task.get("archived"):
        return "Start a Pending task or resume a Blocked task."
    if (task.get("execution_mode", "sequential") != "sequential"
            or task.get("executor_kind", "main") != "main" or task.get("parallel_group")):
        return "Use parallel dispatch for subagent tasks."
    if not finalized(state, task):
        return "Task start requires a finalized plan in the active RUN."
    tasks = state["tasks"]
    if (state.get("active_batches") or state.get("active_executions")
            or any(t.get("status") == "In Progress" and label(t) != label(task) for t in tasks)):
        return "Settle the active task or recover its batch before starting another task."
    if unmet_dependencies(task, {label(t): t for t in tasks}):
        return "Task start requires completed dependencies."
    if earlier_unfinished(tasks, task):
        return "Settle earlier tasks before starting this sequential task."
    return ""


def batch_issue(state: State, group: list[Task]) -> str:
    if len(group) < 2:
        return "parallel dispatch requires at least two tasks"
    if len({task.get("spec_id") for task in group}) != 1 or not finalized(state, group[0]):
        return "parallel dispatch tasks must belong to the same finalized plan"
    groups = {str(task.get("parallel_group") or "").strip() for task in group}
    if len(groups) != 1 or "" in groups:
        return "parallel dispatch tasks must have the same non-empty parallel_group"
    if any(t.get("status") != "Pending" or t.get("archived") for t in group):
        return "parallel dispatch requires Pending tasks"
    if any(t.get("execution_mode") != "parallel" or t.get("executor_kind") != "subagent" for t in group):
        return "parallel dispatch requires execution_mode=parallel and executor_kind=subagent"
    by_id = {label(t): t for t in state["tasks"]}
    if (state.get("active_batches") or state.get("active_executions")
            or any(t.get("status") == "In Progress" for t in by_id.values())):
        return "Settle the active task or recover its batch before dispatch."
    scopes: list[tuple[str, str]] = []
    for task in group:
        pending = unmet_dependencies(task, by_id)
        if pending:
            return f"{label(task)} has unmet dependencies: {', '.join(pending)}"
        if not task.get("owned_paths"):
            return f"{label(task)} needs non-empty owned_paths"
        for path in task["owned_paths"]:
            if not normalize_owned_path(path):
                return f"Invalid owned_paths for {label(task)}: use workspace-relative files or subdirectories."
            for key, previous in scopes:
                if key != label(task) and owned_paths_overlap(previous, path):
                    return f"owned path conflict: {key}:{previous} overlaps {label(task)}:{path}"
            scopes.append((label(task), path))
    return ""


def dispatchable_groups(state: State) -> list[list[Task]]:
    if not state.get("delegation_enabled", True):
        return []
    groups: dict[tuple[str, str], list[Task]] = {}
    for task in state.get("tasks", []):
        if task.get("status") == "Pending" and task.get("execution_mode") == "parallel":
            key = task.get("spec_id"), task.get("parallel_group")
            groups.setdefault(key, []).append(task)
    return [group for group in groups.values() if not batch_issue(state, group)]


REVIEW_PENDING = ("review_required", "failed", "partial")
REVIEW_GUIDANCE = (
    "Memory review pending. Inspect memory and call tapl_finish_run with expected_run_id and verified "
    "memory_candidates, retry a failed slot once, or submit memory_review={decision:'skip',reason:'concise reason'}."
)


def review_pending(state: State) -> bool:
    return (state.get("memory_review") or {}).get("status") in REVIEW_PENDING


def rejected(state: State) -> bool:
    return (state.get("approvals", {}).get("execution") or {}).get("state") == "rejected"


def next_pending(state: State) -> tuple[str, list[Task]]:
    """Return the first feasible action or the item that needs intervention."""
    tasks = state.get("tasks", [])
    first = next((t for t in tasks if t.get("status") in ("Pending", "Blocked")), None)
    if first is None:
        return "", []
    if first.get("status") == "Pending" and not sequential_issue(state, first):
        return "start-task", [first]
    groups = dispatchable_groups(state)
    if groups:
        return "dispatch-parallel-tasks", groups[0]
    return ("resolve-blocker" if first.get("status") == "Blocked" else "revise-task"), [first]


def require_settlement(status: str, *, verification=None, result=None, blocker=None, next_action=None) -> None:
    fields = {
        "Completed": {"verification": verification, "result": result},
        "Blocked": {"blocker": blocker, "next_action": next_action},
        "Skipped": {"result": result},
    }
    if status not in fields:
        raise ValueError("Invalid task settlement status.")
    for name, value in fields[status].items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{status} requires non-empty {name}.")
