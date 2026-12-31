"""Bind behavior selection to a workspace and an owner-scoped RUN snapshot."""

from __future__ import annotations

from typing import Any

from . import behavior, config, custom_behavior


def resolve_selection(settings: config.TaplConfig) -> custom_behavior.Selection:
    profiles = settings.behavior.profiles
    if settings.workspace_root is None:
        # An unbound config cannot identify a trusted repository.
        return custom_behavior.Selection(profiles, (), {})
    return custom_behavior.resolve(settings.workspace_root, profiles)


def run_context(state: dict[str, Any]) -> dict[str, Any]:
    """Use owner-scoped lifecycle facts, never keywords in user text, logs or historical tasks."""
    run = state.get("active_run") or {}
    context = {key: run.get(key) for key in ("id", "workflow_mode", "work_type")}
    if not run or run.get("result_summary"):
        return context
    signals: set[str] = set()
    active = [task for task in state.get("tasks", []) if task.get("status") == "In Progress"]
    drafts = [plan for plan in state.get("plans", []) if plan.get("status") == "Draft"]
    if drafts:
        signals.add("draft")
    if not active and state.get("task_counts", {}).get("Blocked"):
        signals.add("blocked")
    for row in active + drafts:
        fields = row.get("custom_fields") or {}
        hints = fields.get("Behavior Signals") if isinstance(fields, dict) else None
        if isinstance(hints, list):
            allowed = {"comparison", "diagnosis", "correction"}
            if row.get("status") == "In Progress":
                allowed.update(("monitoring", "external"))
            signals.update(hint for hint in hints if isinstance(hint, str) and hint in allowed)
    if any(task.get("role") == "verify" for task in active):
        signals.add("verification")
    if run.get("workflow_mode") == "fast":
        signals.intersection_update(("monitoring", "diagnosis", "blocked"))
    if signals:
        context["signals"] = tuple(sorted(signals))
    return context


def render(
    settings: config.TaplConfig, run: dict[str, Any] | None, *, selection: custom_behavior.Selection | None = None,
) -> tuple[behavior.Composition, dict[str, Any]]:
    """Render once. The hook and public metadata never contain preference bodies."""
    selected = selection or resolve_selection(settings)
    run = run or {}
    result = behavior.compose(
        selected.profiles, delivery=settings.behavior.delivery,
        workflow_mode=run.get("workflow_mode"), work_type=run.get("work_type"),
        signals=run.get("signals", ()), custom_instructions=selected.instructions,
    )
    metadata = {
        "profiles": list(result.profiles), "delivery": settings.behavior.delivery,
        "expanded": list(result.expanded), "versions": result.versions, "revision": result.revision,
    }
    if selected.status:
        metadata["custom"] = selected.status
    return result, metadata


def detail_update(
    settings: config.TaplConfig, before: dict[str, Any], after: dict[str, Any],
) -> dict[str, Any] | None:
    """Send only changed built-in modules within one mode."""
    mode = after.get("workflow_mode")
    if settings.behavior.delivery == "full":
        return None
    if all(before.get(key) == after.get(key) for key in ("work_type", "signals")):
        return None
    selected = resolve_selection(settings)

    def snapshot(run: dict[str, Any]) -> behavior.Composition:
        return behavior.compose(
            selected.profiles, workflow_mode=mode, work_type=run.get("work_type"),
            signals=run.get("signals", ()), custom_instructions=selected.instructions,
        )

    previous, current = snapshot(before), snapshot(after)
    return module_update(previous, current)


def module_update(previous: behavior.Composition, current: behavior.Composition) -> dict[str, Any] | None:
    if previous.revision == current.revision:
        return None
    original = dict(previous.modules)
    active = dict(current.modules)
    removed = [name for name in original if name not in active]
    return {
        "previous_revision": previous.revision, "revision": current.revision,
        "expanded": list(current.expanded),
        "modules": {name: body for name, body in current.modules if original.get(name) != body},
        **({"removed": removed} if removed else {}),
        **({"pair_rules": current.pair_rules} if current.pair_rules != previous.pair_rules else {}),
        "guidance": (
            "Only with the complete policy retained and config.behavior.revision matching previous_revision, "
            "drop removed modules, insert or replace modules verbatim in profiles order, replace pair rules "
            "if supplied (empty clears), and update expanded and revision. Preserve all other rules and "
            "preferences. Otherwise reload tapl_get_next without known_policy_revision. "
            "Do not reuse the old policy_revision."
        ),
    }
