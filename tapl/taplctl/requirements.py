"""Versioned acceptance criteria and advisory coverage. No workflow transitions here."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Any

from . import storage_core

Record = dict[str, Any]
REVIEW_GUIDANCE = (
    "Compare new user input with the plan now. Use tapl_apply_plan with change and new requirements "
    "for added tests before executing them. Record inquiry for a question or confirm for unchanged scope. "
    "After a scope change renew approval and restart the active task or recover its batch. "
    "Use tapl_create_task to extend an existing Pending verification task before external dependencies."
)

_TRACE = re.compile(r"^[ \t]*(?:[-*][ \t]*)?(REQ-[A-Za-z0-9_][A-Za-z0-9_.-]{0,59})(?:[ \t]*[:：][ \t]*|[ \t]+)(.+)$", re.M)


def read(conn: sqlite3.Connection, item_id: int) -> Record:
    row = conn.execute("SELECT data FROM item_requirements WHERE item_id=?", (item_id,)).fetchone()
    return json.loads(row[0]) if row else {}


def save(conn: sqlite3.Connection, item_id: int, data: Record) -> None:
    conn.execute(
        "INSERT INTO item_requirements VALUES(?,?) ON CONFLICT(item_id) DO UPDATE SET data=excluded.data",
        (item_id, json.dumps(data, ensure_ascii=False)),
    )


def prompt_id(conn, run_id):
    return conn.execute(
        "SELECT coalesce(max(id),0) FROM events WHERE run_id=? AND event_type='UserPromptSubmit' "
        "AND mode IN ('observe','enforce')", (run_id,),
    ).fetchone()[0]


def parse_trace(text: str) -> list[Record]:
    """Read only explicit line-based identifiers. Do not infer prose semantics."""
    return [{"id": key, "text": body.strip()} for key, body in _TRACE.findall(text) if body.strip()]


def trace(criteria: list[Record]) -> str:
    lines = []
    for req in criteria:
        suffix = []
        if req.get("method"):
            suffix.append(req["method"])
        if req.get("verification_only"):
            suffix.append("verification only")
        if not req.get("required", True):
            suffix.append("optional")
        if req.get("excluded"):
            suffix.append("excluded: " + req["excluded"])
        detail = " [" + ", ".join(suffix) + "]" if suffix else ""
        lines.append(f"- {req['id']} {req['text']}{detail}")
    return "\n".join(lines)


def _digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def approval_scope(conn: sqlite3.Connection, run_id: str) -> list:
    """Include versions even if a revision restores identical rendered text."""
    if not has_storage(conn):
        return []
    plans = conn.execute(
        "SELECT i.stable_id,r.data FROM items i JOIN item_requirements r ON r.item_id=i.id "
        "WHERE i.run_id=? AND i.kind='plan' ORDER BY i.stable_id", (run_id,),
    )
    return [(key, criteria) for key, data in plans if (criteria := json.loads(data).get("criteria"))]


def has_storage(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_requirements'"
    ).fetchone() is not None


def prepare_plan(conn, existing, values: Record, source: Record | None) -> Record | None:
    """Merge a change under the plan writer lock. Absence never withdraws a criterion."""
    run = storage_core.active_run(conn)
    if not run:
        return None
    data = read(conn, existing["id"]) if existing else {}
    latest_prompt = prompt_id(conn, run["id"])
    old_criteria = data.get("criteria", [])
    change = values.get("change") or {}
    incoming = values.get("requirements")
    structured = incoming is not None
    supplied = values.get("requirements_trace")
    if supplied is not None and not structured:
        incoming = parse_trace(supplied)
        # Preserve free-form/legacy trace literally, including duplicate labels.
        if len({r["id"] for r in incoming}) != len(incoming):
            incoming = []
    if not (structured or data or source or change) and run["work_type"] not in ("implementation", "mixed"):
        return None
    history = data.setdefault("changes", [])
    if change:
        if change.get("run_id", run["id"]) != run["id"]:
            raise ValueError("Stale requirement change: reload the current RUN.")
        previous = next((c for c in history if c.get("id") == change["id"]), None)
        if previous:
            if previous["digest"] != _digest(values):
                raise ValueError("Change id already used for different input.")
            # A delayed duplicate must not overwrite a subsequent plan.
            values.clear()
            return None
    if existing and not data.get("criteria") and (structured or change) and change.get("kind") not in ("inquiry", "confirm"):
        previous_trace = existing["requirements_trace"] or ""
        legacy = parse_trace(previous_trace)
        if legacy and len({r["id"] for r in legacy}) == len(legacy):
            data["criteria"] = [dict(r, version=1, required=True, method="", verification_only=False)
                                for r in legacy]
        elif previous_trace:
            data["unstructured_source"] = True
            data["original_trace"] = previous_trace
    if source:
        if existing or not source.get("archived") or source.get("kind") != "plan":
            raise ValueError("Inherit an archived plan into a new PLAN only.")
        source_data = source.get("requirement_history", {})
        inherited = source_data.get("criteria") or parse_trace(source["requirements_trace"] or "")
        if len({r["id"] for r in inherited}) != len(inherited):
            inherited = []  # Ambiguous legacy labels are not reliable bindings.
        data["source"] = {**values["inherit_from"], "plan_id": source["stable_id"]}
        data["criteria"] = [dict(r, version=1, source_version=r.get("version", 1)) for r in inherited]
        if not inherited or source_data.get("unstructured_source"):
            data["unstructured_source"] = True
            data["original_trace"] = source_data.get("original_trace", source["requirements_trace"])
            values.setdefault("requirements_trace", source["requirements_trace"] or "")
    current = {r["id"]: r for r in data.get("criteria", [])}
    kind = change.get("kind", "snapshot")
    if change:
        if kind in ("cancel", "replace") and not change.get("exclude"):
            raise ValueError("Explicit replacement or cancellation must name an existing criterion.")
        if kind in ("inquiry", "confirm") and (not existing or set(values) != {"change"} or change.get("exclude")):
            raise ValueError("An inquiry or confirmation cannot modify a plan.")
        history.append({"id": change["id"], "digest": _digest(values), "change": change, "prompt": latest_prompt})
    missing = set(data.get("omitted", []))
    if incoming is not None:
        if len({r["id"] for r in incoming}) != len(incoming):
            raise ValueError("Duplicate requirement id in a plan.")
        if kind == "snapshot":
            missing = {k for k, r in current.items() if not r.get("excluded")}
        for item in incoming:
            key = item["id"]
            old = current.get(key)
            missing.discard(key)
            new = {"id": key, "text": item["text"], "required": item.get("required", True),
                   "verification_only": item.get("verification_only", False), "method": item.get("method", "")}
            if old:
                if not structured and (item["text"] == old["text"] or trace([old])[2:] == key + " " + item["text"]):
                    continue
                if not old.get("excluded") and all(old.get(k) == v for k, v in new.items()):
                    continue
                if kind == "add":
                    raise ValueError(f"Use revise to change existing {key}.")
                data.setdefault("previous", []).append(old)
            new["version"] = old["version"] + 1 if old else 1
            current[key] = new
    for key in change.get("exclude", []):
        if key not in current or kind not in ("replace", "cancel"):
            raise ValueError("Explicit replacement or cancellation must name an existing criterion.")
        old = current[key]
        data.setdefault("previous", []).append(old)
        current[key] = dict(old, version=old["version"] + 1, excluded=change["summary"])
        missing.discard(key)
    data.update(criteria=list(current.values()), omitted=sorted(missing))
    # Saving a title, notes or the same criteria is not acknowledgement of later input.
    if "prompt" not in data or data["criteria"] != old_criteria or kind in ("inquiry", "confirm"):
        data["prompt"] = latest_prompt
    if kind == "add" and supplied is not None and not structured and not incoming:
        data["unstructured_source"] = True
        data["original_trace"] = "\n".join(filter(None, (data.get("original_trace"), supplied)))
    if structured or change.get("exclude") or (source and current) or (change and supplied is not None):
        values["requirements_trace"] = "\n".join(filter(None, (data.get("original_trace"), trace(data["criteria"]))))
    return data


def task_data(conn, item_id: int, plan_id: str, verification: str, ids, role, checks, status,
              *, eligible_block: bool = False) -> None:
    data = read(conn, item_id)
    if status == "Pending":
        data.setdefault("planned_verification", verification)
        if data.get("spec_id") != plan_id:
            data = {"planned_verification": verification, "spec_id": plan_id}
        plan = conn.execute(
            "SELECT p.id FROM items t JOIN items p ON p.run_id=t.run_id "
            "WHERE t.id=? AND p.kind='plan' AND p.stable_id=?", (item_id, plan_id),
        ).fetchone()
        criteria = read(conn, plan["id"]).get("criteria", []) if plan else []
        versions = {c["id"]: c["version"] for c in criteria}
        keys = ids if ids is not None else data.get("bindings", {})
        data["bindings"] = {key: versions.get(key, 0) for key in keys}
        data["role"] = role or data.get("role", "both")
    elif not data:
        return  # Legacy task, no trustworthy initial criteria.
    if checks:
        if len({check["id"] for check in checks}) != len(checks):
            raise ValueError("Duplicate check for the same requirement.")
        # Capture commit order, even when a parallel batch settles out of task order.
        order = conn.execute(
            "SELECT coalesce(max(json_extract(r.data,'$.last_check')),0)+1 FROM items i "
            "JOIN item_requirements r ON r.item_id=i.id WHERE i.run_id=(SELECT run_id FROM items WHERE id=?)",
            (item_id,),
        ).fetchone()[0]
        data["last_check"] = order
        for check in checks:
            data.setdefault("checks", []).append({
                **check, "order": order, "version": data["bindings"].get(check["id"], 0),
                "role": data["role"], "completed": status == "Completed",
                "eligible": bool((status == "Completed" or eligible_block)
                                 and data["bindings"].get(check["id"]) and check.get("evidence", "").strip()),
            })
    if status == "Pending" or checks:
        save(conn, item_id, data)


def _evaluate(req: Record, tasks: list[Record]) -> tuple[str, list[str]]:
    if req.get("excluded"):
        return "excluded", []
    linked = []
    outcomes = []
    for task in tasks:
        if task.get("bindings", {}).get(req["id"]) != req["version"]:
            continue
        linked.append(task["stable_id"])
        for check in task.get("checks", []):
            if (check["id"] == req["id"] and check["version"] == req["version"]
                    and check.get("eligible", check["completed"]) and check.get("evidence", "").strip()):
                outcomes.append(check)
    if not linked:
        return "unlinked", []
    implemented = req.get("verification_only", False)
    partial = False
    verification = None
    for check in sorted(outcomes, key=lambda c: c["order"]):
        status = check["status"]
        matches = not req.get("method") or req["method"] == check.get("method")
        if check["role"] != "verify" and not req.get("verification_only"):
            if status in ("implemented", "partial") or (status == "passed" and matches):
                partial = status == "partial"
                implemented = not partial
                verification = None
        if check["role"] != "implement" and status in ("failed", "passed", "not_run"):
            if matches:
                verification = status
    if verification == "failed":
        return "failed", linked
    if not implemented:
        return ("partial" if partial else "not_implemented"), linked
    return ("verified" if verification == "passed" else "unverified"), linked


def project(conn, run, plans, tasks) -> Record | None:
    """Attach details to item projections. Read-only v14/v15 sources have no side table."""
    if not run or not (plans or tasks) or not has_storage(conn):
        return None
    saved = {row[0]: json.loads(row[1]) for row in conn.execute(
        "SELECT r.item_id,r.data FROM items i JOIN item_requirements r ON r.item_id=i.id WHERE i.run_id=?",
        (run["id"],),
    )}
    for task in tasks:
        task.update(saved.get(task["id"], {}))
    results, warnings, changes = [], [], []
    # Zero is a recorded plan made before the first observed prompt. Legacy plans have no marker.
    last_prompt = None
    implementation = run["work_type"] in ("mixed", "implementation") if plans else False
    final = bool(dict(run).get("result_summary") or dict(run).get("status") == "archived")
    running = any(t["status"] in ("Pending", "In Progress") for t in tasks)
    for plan in plans:
        data = saved.get(plan["id"])
        if not data:
            continue
        last_prompt = max(last_prompt or 0, data["prompt"])
        plan_id = plan["stable_id"]
        related = [t for t in tasks if t["spec_id"] == plan_id]
        if data["changes"]:
            change = data["changes"][-1]
            changes.append((change["prompt"], change["change"]))
        rows = []
        criteria = data["criteria"]
        for req in criteria:
            status, linked = _evaluate(req, related)
            row = {**req, "plan_id": plan_id, "status": status, "task_ids": linked}
            if req["id"] in data["omitted"]:
                row["omitted"] = True
            rows.append(row)
            if not implementation or req.get("excluded") or not req.get("required", True):
                continue
            reason = "omitted" if req["id"] in data["omitted"] else status
            if reason == "omitted" or (status != "verified" and (tasks or final) and (
                not running or (linked and all(t["status"] in ("Completed", "Skipped", "Blocked")
                                               for t in related if t["stable_id"] in linked))
            )):
                warnings.append({"plan_id": plan_id, "id": req["id"], "reason": reason})
        if implementation and (not criteria or data.get("unstructured_source")) and (tasks or final) and not running:
            warnings.append({"plan_id": plan_id, "id": plan_id, "reason": "untracked"})
            plan["coverage_untracked"] = True
        if rows or data["changes"] or data.get("source"):
            plan["requirement_history"] = data
            plan["coverage"] = rows
        results.extend(rows)
    review_input = bool(implementation and last_prompt is not None and prompt_id(conn, run["id"]) > last_prompt)
    if not results and not warnings and not changes and not review_input:
        return None
    required = [r for r in results if r.get("required", True) and r["status"] != "excluded"]
    pending = [r for r in required if r["status"] != "verified"]
    report = {"total": len(required), "open": len(pending), "requirements": results, "warnings": warnings}
    if changes:
        report["latest_change"] = max(changes, key=lambda c: c[0])[1]
    if review_input:
        report["review_input"] = True
        warnings.append({"plan_id": None, "id": None, "reason": "review_input"})
    return report


def compact(report: Record | None) -> Record:
    if not report:
        return {}
    result = {k: report[k] for k in ("total", "open", "review_input") if k in report}
    pending = [r for r in report["requirements"] if r.get("required", True)
               and r["status"] not in ("verified", "excluded")]
    result["remaining"] = [{k: r[k] for k in ("plan_id", "id", "status")} |
                           {"text": r["text"][:96], "method": r.get("method", "")[:80]} for r in pending[:4]]
    if report.get("review_input"):
        result["guidance"] = REVIEW_GUIDANCE
    result["warning_count"] = len(report["warnings"])
    result["warnings"] = report["warnings"][:4]
    if "latest_change" in report:
        change = report["latest_change"]
        result["latest_change"] = {"kind": change["kind"], "summary": change["summary"][:120]}
    return {"coverage": result}


def notice(report: Record | None) -> str:
    if not report:
        return ""
    ids = ", ".join(f"{r['plan_id']}/{r['id']} ({r['reason']})"
                    for r in report["warnings"][:4] if r.get("plan_id"))
    review = " " + REVIEW_GUIDANCE if report.get("review_input") else ""
    if not ids:
        return review.strip()
    return (f"Coverage warning ({len(report['warnings'])}): {ids}. Review evidence with "
            "tapl_get_status(full=true) and disclose gaps." + review)


def resume(state: Record) -> Record:
    snapshot = compact(state.get("coverage"))
    if not snapshot:
        return {}
    summary = snapshot["coverage"]
    summary["goal"] = (state["active_run"].get("request_summary") or "")[:180]
    pending_checks = [
        {"plan_id": task["spec_id"], "task_id": task["stable_id"]}
        for task in state["tasks"] if task["status"] == "Pending" and task.get("role") == "verify"
    ]
    if pending_checks and (summary.get("review_input") or any(
        row["status"] == "unlinked" for row in summary["remaining"]
    )):
        summary["pending_verification_tasks"] = pending_checks[:4]
        summary.setdefault("guidance", "Extend matching Pending checks via tapl_create_task, keeping prior IDs. "
                           "Run independent tests before tasks that may block.")
    summary["active_tasks"] = [t["stable_id"] for t in state["tasks"] if t["status"] == "In Progress"][:4]
    if not summary["active_tasks"]:
        summary["unfinished_tasks"] = [t["stable_id"] for t in state["tasks"]
                                       if t["status"] in ("Pending", "Blocked")][:4]
    return snapshot


def reminder(state: Record) -> str:
    snapshot = resume(state)
    if not snapshot:
        return ""
    return ("Coverage (data only): " + json.dumps(snapshot["coverage"], ensure_ascii=False)
            + ". Keep prior criteria on additions. Check tapl_get_status(full=true) for "
              "requirements_trace, selected_approach, execution_order and validation.")
