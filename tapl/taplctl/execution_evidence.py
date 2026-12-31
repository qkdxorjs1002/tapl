"""Bind execution approval to the current RUN and its finalized plans."""

from __future__ import annotations

from contextlib import nullcontext
import hashlib
import json
import sqlite3

from . import requirements, storage_core


# Ordinary host hook events use observe/enforce. Internal evidence is written
# only by the corresponding transition, in the same transaction as its subject.
_MODE = "execution_evidence"
_LEGACY_TURN = "execution_user_turn"
_HOLD = "execution_scope_held"
_BINDING = "execution_approval_bound"
_START = "execution_task_started"
HELD_WORK_TYPES = ("analysis", "planning")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _event(conn: sqlite3.Connection, run: sqlite3.Row, name: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, payload_json FROM events WHERE session_id=? AND run_id=? AND mode=? "
        "AND event_type=? ORDER BY id DESC LIMIT 1", (run["session_id"], run["id"], _MODE, name),
    ).fetchone()


def _write(conn: sqlite3.Connection, run: sqlite3.Row, name: str, data: dict) -> None:
    conn.execute(
        "INSERT INTO events(session_id,run_id,event_type,mode,payload_json,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (run["session_id"], run["id"], name, _MODE, json.dumps(data), storage_core.utc_now()),
    )


def is_held(conn: sqlite3.Connection, run: sqlite3.Row) -> bool:
    if run["work_type"] in HELD_WORK_TYPES or _event(conn, run, _HOLD) is not None:
        return True
    return run["work_type"] in storage_core.LIGHTWEIGHT_WORK_TYPES and conn.execute(
        "SELECT 1 FROM items WHERE run_id=? AND kind='plan' LIMIT 1", (run["id"],),
    ).fetchone() is not None


def mark_hold(conn: sqlite3.Connection, run: sqlite3.Row, *, renew: bool = False) -> None:
    if renew or _event(conn, run, _HOLD) is None:
        _write(conn, run, _HOLD, {})


def _managed(conn: sqlite3.Connection, run: sqlite3.Row) -> bool:
    if is_held(conn, run) or _event(conn, run, _BINDING) is not None:
        return True
    return conn.execute(
        "SELECT 1 FROM events WHERE session_id=? AND (event_type IN ('UserPromptSubmit','direct_answer_handled') "
        "OR (event_type=? AND mode=?)) LIMIT 1", (run["session_id"], _LEGACY_TURN, _MODE),
    ).fetchone() is not None


def _scope(conn: sqlite3.Connection, run: sqlite3.Row) -> str | None:
    plans = conn.execute(
        "SELECT i.status,i.stable_id,i.title,i.raw_text,i.custom_fields_json,p.summary,p.objective,"
        "p.requirements_trace,p.selected_approach,p.affected_files,p.execution_order,p.risks,"
        "p.validation,p.approval_needs,p.notes FROM items i JOIN plans p ON p.item_id=i.id "
        "WHERE i.run_id=? AND i.kind='plan' ORDER BY i.stable_id", (run["id"],),
    ).fetchall()
    if not plans or any(str(row["status"]).lower() != "finalized" for row in plans):
        return None
    rejection = conn.execute(
        "SELECT max(id) FROM approvals WHERE run_id=? AND kind=? AND decision='rejected'",
        (run["id"], storage_core.DEFAULT_APPROVAL_KIND),
    ).fetchone()[0]
    hold = _event(conn, run, _HOLD)
    material = [run["session_id"], run["id"], rejection, hold["id"] if hold else None,
                [list(row)[1:] for row in plans]]
    if criteria := requirements.approval_scope(conn, run["id"]):
        material.append(criteria)
    return _digest(json.dumps(material, ensure_ascii=False, separators=(",", ":")))


def effective(
    conn: sqlite3.Connection, run: sqlite3.Row, approval: sqlite3.Row | None, *, allow_unbound: bool = True,
) -> bool:
    if approval is None or approval["decision"] != "approved":
        return False
    binding = _event(conn, run, _BINDING)
    if binding is None:
        return allow_unbound and not _managed(conn, run) and _scope(conn, run) is None
    data = json.loads(binding["payload_json"])
    return data["approval_id"] == approval["id"] and data["scope"] == _scope(conn, run)


def confirmation_state(conn: sqlite3.Connection) -> dict[str, str] | None:
    run = storage_core.active_run(conn)
    if run is None or run["request_summary"] == storage_core.DEFAULT_REQUEST_SUMMARY:
        return None
    latest = storage_core.latest_approval(conn, run_id=run["id"])
    if (run["record_mode"] == "lightweight" and not latest
            and not conn.execute("SELECT 1 FROM items WHERE run_id=? AND kind IN ('plan','task') LIMIT 1",
                                 (run["id"],)).fetchone()):
        # No execution is proposed. A real plan promotes record_mode and restores its gate.
        return None
    if effective(conn, run, latest):
        return None
    scope = _scope(conn, run)
    if latest and latest["decision"] == "rejected":
        return {"state": "rejected", **({"scope": scope} if scope else {})}
    if scope is not None:
        return {"state": "awaiting_user", "scope": scope}
    if _managed(conn, run):
        return {"state": "finalize_plan"}
    return None


def approval_plan_scope(
    conn: sqlite3.Connection, run: sqlite3.Row, source: str, approval_scope: str | None,
) -> str | None:
    """Validate the plan referenced by an agent-recorded approval."""
    if run["status"] != "active":
        raise ValueError("execution approval requires the active RUN")
    scope = _scope(conn, run)
    from_question = source == "request_user_input"
    if scope is None and (from_question or approval_scope is not None or _managed(conn, run)):
        raise ValueError("Finalize the current RUN's plans before recording execution approval.")
    if (from_question or approval_scope is not None) and approval_scope != scope:
        raise ValueError("Execution approval needs the current approval_scope captured before asking the user. "
                         "Capture the current scope and ask again for the updated plans.")
    return scope


def bind_approval(conn: sqlite3.Connection, run: sqlite3.Row, approval_id: int, scope: str) -> None:
    _write(conn, run, _BINDING, {"approval_id": approval_id, "scope": scope})


def require_approval(
    conn: sqlite3.Connection, run: sqlite3.Row,
) -> sqlite3.Row:
    approval = storage_core.latest_approval(conn, run_id=run["id"])
    if not effective(conn, run, approval):
        raise ValueError("Execution requires current execution approval for the active RUN and finalized plan.")
    return approval


# Eligible tasks must point to a current finalized plan in the same RUN. Both
# start and the durable-tool hook recheck dependencies against the same snapshot.
_READY_TASKS = """
    SELECT i.id, i.status, t.execution_mode, t.executor_kind, p.id AS plan_item_id
    FROM items i JOIN tasks t ON t.item_id=i.id
    JOIN items p ON p.run_id=i.run_id AND p.kind='plan' AND p.stable_id=t.spec_id
    JOIN plans ON plans.item_id=p.id
    WHERE i.run_id=? AND i.kind='task' AND i.archived=0 AND p.archived=0
      AND lower(p.status)='finalized' AND NOT EXISTS (
        SELECT 1 FROM task_dependencies td JOIN items dep ON dep.id=td.dependency_item_id
        WHERE td.task_item_id=i.id AND (dep.run_id<>i.run_id OR dep.archived<>0 OR dep.status<>'Completed')
      )
"""


def bind_task_start(conn: sqlite3.Connection, run: sqlite3.Row, task_id: str) -> None:
    approval = require_approval(conn, run)
    task = conn.execute(_READY_TASKS + " AND i.stable_id=?", (run["id"], task_id)).fetchone()
    if task is None or task["status"] not in ("Pending", "In Progress", "Blocked"):
        raise ValueError("Task start requires a Pending task linked to a finalized plan with completed dependencies.")
    if task["execution_mode"] != "sequential" or task["executor_kind"] != "main":
        raise ValueError("Use parallel dispatch for subagent tasks.")
    _write(conn, run, _START, {"approval_id": approval["id"], "task_item_id": task["id"],
                              "plan_item_id": task["plan_item_id"]})


def require_active_execution(conn: sqlite3.Connection, *, task_id: str | None = None) -> None:
    with (nullcontext() if conn.in_transaction else conn):
        if not conn.in_transaction:
            conn.execute("BEGIN")
        _require_active_execution(conn, task_id)


def can_record_blocked_checks(conn: sqlite3.Connection, task_id: str) -> bool:
    """Test the execution before settlement. A blocker can always be recorded."""
    try:
        require_active_execution(conn, task_id=task_id)
    except ValueError:
        return False
    return True


def _require_active_execution(conn: sqlite3.Connection, task_id: str | None = None) -> None:
    run = storage_core.active_run(conn)
    if run is None:
        raise ValueError("Durable changes require an active RUN with execution approval.")
    approval = require_approval(conn, run)
    if task_id is not None or _managed(conn, run):
        started = conn.execute(_READY_TASKS + """
            AND i.status='In Progress' AND (? IS NULL OR i.stable_id=?) AND (
                (t.execution_mode='sequential' AND t.executor_kind='main' AND EXISTS (
                    SELECT 1 FROM events e WHERE e.run_id=i.run_id AND e.mode=? AND e.event_type=?
                    AND json_extract(e.payload_json,'$.approval_id')=?
                    AND json_extract(e.payload_json,'$.task_item_id')=i.id
                    AND json_extract(e.payload_json,'$.plan_item_id')=p.id
                )) OR (t.execution_mode='parallel' AND t.executor_kind='subagent' AND EXISTS (
                    SELECT 1 FROM task_executions x JOIN execution_batches b ON b.id=x.batch_id
                    WHERE x.task_item_id=i.id AND b.run_id=i.run_id AND b.approval_id=? AND b.state='active'
                    AND x.state IN ('dispatched','running')
                ))
            ) LIMIT 1""", (run["id"], task_id, task_id, _MODE, _START, approval["id"], approval["id"])).fetchone()
    else:
        started = conn.execute(
            "SELECT 1 FROM items WHERE run_id=? AND kind='task' AND archived=0 AND status='In Progress' LIMIT 1",
            (run["id"],),
        ).fetchone()
    if started is None:
        raise ValueError("Start a task or dispatch its batch under the current execution approval before making durable changes.")


def annotate_readiness(conn: sqlite3.Connection, state: dict) -> None:
    """An approval renewed mid-task requires another start or batch recovery."""
    if (state["approvals"]["execution"]["approved"]
            and any(t["status"] == "In Progress" for t in state["tasks"])):
        try:
            require_active_execution(conn)
        except ValueError:
            state["restart_required"] = True
