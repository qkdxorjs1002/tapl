"""Owner-scoped workflow decisions shared by MCP, prompt context and tool hooks."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum, auto
import json
import sqlite3
from typing import Any, Iterator

from .event_payloads import turn_digest
from . import config, db, execution_evidence, prompt, recommendations, validation, workflow_rules


@dataclass(frozen=True)
class Decision:
    state: dict[str, Any]
    check: dict[str, Any]
    execution_error: str | None = None

    @property
    def awaiting_user(self) -> bool:
        state = self.state
        return (
            (state.get("execution_confirmation") or {}).get("state") in {"finalize_plan", "awaiting_user", "rejected"}
            and not state["active_batches"] and not state["active_executions"]
            and not any(task["status"] == "In Progress" for task in state["tasks"])
        )

    @property
    def edit_allowed(self) -> bool:
        return self.execution_error == "" and not self.check["errors"] and not any(
            item["code"] in {"execution_approval_missing", "execution_approval_rejected"}
            for item in self.check["issues"]
        )

    def actions(self) -> list[dict[str, str]]:
        actions = recommendations.next_recommendations(self.state, self.check)
        confirmation = self.state.get("execution_confirmation") or {}
        if actions and actions[0]["name"] == "approve-execution":
            if confirmation.get("state") == "awaiting_user":
                actions[0]["reason"] = prompt.execution_confirmation_next_action(confirmation)
            elif confirmation.get("state") == "finalize_plan":
                actions[0] = {"name": "apply-plan",
                              "reason": "Finalize the requested plans before recording execution approval."}
        return actions


@contextmanager
def read_snapshot(conn: sqlite3.Connection) -> Iterator[None]:
    """Leave a surrounding writer or an existing reader in charge of its transaction."""
    if conn.in_transaction:
        yield
    else:
        with conn:
            conn.execute("BEGIN")
            yield


def decide(conn: sqlite3.Connection, settings: config.TaplConfig, *, for_edit: bool = False,
           for_stop: bool = False, include_epoch: bool = False) -> Decision:
    """Bind approval, readiness and task validation to the same SQLite snapshot."""
    error = None
    with read_snapshot(conn):
        state = db.status_payload(conn, decision_only=not for_stop, events_limit=0)
        if for_edit:
            try:
                execution_evidence.require_active_execution(conn)
                error = ""
            except ValueError as exc:
                error = str(exc) if state["tasks"] else prompt.durable_edit_requires_plan_message()
        else:
            state["execution_confirmation"] = execution_evidence.confirmation_state(conn)
            execution_evidence.annotate_readiness(conn, state)
        if include_epoch:
            state["compaction_epoch"] = conn.execute(
                "SELECT max(id) FROM events WHERE session_id=? AND (event_type='PostCompact' "
                "OR (event_type='SessionStart' AND json_extract(payload_json,'$.source')='compact'))",
                (state["session_id"],),
            ).fetchone()[0]
    if not settings.recall.enabled:
        state["memory_review"] = {"status": "disabled"}
    state["delegation_enabled"] = settings.subagents.setup_complete and settings.subagents.enabled
    check = validation.validate_workflow_state(state, authoring_detail=settings.workflow.authoring_detail)
    state["authoring_policy"] = check["authoring_policy"]
    return Decision(state, check, error)


def can_auto_archive(state: dict[str, Any], check: dict[str, Any], *, blocked: bool, has_reply: bool) -> bool:
    """Automatic closure needs positive evidence of completion on this RUN."""
    run = state.get("active_run")
    if (not run or blocked or run.get("work_type") == "planning" or workflow_rules.review_pending(state)
            or workflow_rules.rejected(state) or state.get("incomplete_tasks")
            or state.get("active_batches") or state.get("active_executions")):
        return False
    # Split dependencies are released by a recorded result, never the text of
    # a Stop event. Keep the child available for an explicit finish instead.
    if run.get("split_group_id") and not str(run.get("result_summary") or "").strip():
        return False
    if not (state.get("plans") or state.get("tasks") or state.get("findings")):
        if str(run.get("result_summary") or "").strip():
            return True
        request = str(run.get("request_summary") or "").strip()
        if request in {"", db.DEFAULT_REQUEST_SUMMARY} and not state.get("references"):
            return False
        # An assistant reply alone cannot settle unplanned implementation work.
        return has_reply and run.get("work_type") in db.LIGHTWEIGHT_WORK_TYPES
    return not check.get("errors") and any(t["status"] == "Completed" for t in state.get("tasks", []))


class StopTarget(Enum):
    STALE = auto()       # Another turn or RUN. Do not attribute this event.
    VERIFY = auto()      # Check open work, but no proof for automatic archival.
    CURRENT = auto()


def root_lifecycle_event(payload: dict[str, Any], event: str) -> bool:
    """Only a matching first root event may create, retire or archive a RUN."""
    return (
        "agent_id" not in payload
        and payload.get("hook_event_name", event) == event
        and payload.get("stop_hook_active", False) is False
    )


def stop_target(conn: sqlite3.Connection, payload: dict[str, Any]) -> StopTarget:
    """Resolve the event under the writer lock, never from a current RUN ID alone."""
    if not root_lifecycle_event(payload, "Stop"):
        return StopTarget.STALE
    run = db.active_run(conn)
    return _turn_target(conn, payload, run, require_turn=False)


def interrupt_target(conn: sqlite3.Connection, payload: dict[str, Any]) -> str | None:
    """Deletion needs a positive root turn match, including for legacy clients."""
    if (not payload.get("session_id") or payload["session_id"] != db.connection_session_id(conn)
            or not root_lifecycle_event(payload, "Interrupt")
            or not isinstance(payload.get("turn_id"), str) or not payload["turn_id"].strip()):
        return None
    run = db.active_run(conn)
    if run and _turn_target(conn, payload, run, require_turn=True) == StopTarget.CURRENT:
        return str(run["id"])
    return None


def _turn_target(
    conn: sqlite3.Connection, payload: dict[str, Any], run: sqlite3.Row | None, *, require_turn: bool,
) -> StopTarget:
    if not run or ("run_id" in payload and payload["run_id"] != run["id"]):
        return StopTarget.STALE
    latest = conn.execute(
        # A handled direct answer remains a detached turn boundary for delayed events.
        "SELECT run_id, payload_json FROM events WHERE session_id=? "
        "AND event_type IN ('UserPromptSubmit','direct_answer_handled') "
        "AND mode IN ('observe','enforce') ORDER BY id DESC LIMIT 1", (db.connection_session_id(conn),),
    ).fetchone()
    if not latest:
        # Legacy/direct clients may never submit prompt events. A queued child
        # cannot inherit that fallback simply by becoming active.
        return StopTarget.VERIFY if require_turn or run["split_position"] else StopTarget.CURRENT
    if latest["run_id"] != run["id"]:
        return StopTarget.STALE
    try:
        binding = json.loads(latest["payload_json"])
    except (TypeError, ValueError):
        return StopTarget.VERIFY
    if not isinstance(binding, dict):
        return StopTarget.VERIFY
    expected, observed = binding.get("turn_hash"), turn_digest(payload)
    if expected and observed:
        return StopTarget.CURRENT if expected == observed else StopTarget.STALE
    # Missing identity must not suppress enforcement or allow a delayed
    # answer to consume a successor, even if it has since been finished.
    if require_turn or expected or observed or run["split_position"]:
        return StopTarget.VERIFY
    return StopTarget.CURRENT
