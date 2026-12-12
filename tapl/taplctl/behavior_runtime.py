"""Bind behavior selection to a workspace and an owner-scoped RUN snapshot."""

from __future__ import annotations

from typing import Any

from . import behavior, config, custom_behavior


def _selection(settings: config.TaplConfig) -> custom_behavior.Selection:
    profiles = settings.behavior.profiles
    if settings.workspace_root is None:
        # An unbound config cannot identify a trusted repository.
        return custom_behavior.Selection(profiles, (), {})
    return custom_behavior.resolve(settings.workspace_root, profiles)


def render(
    settings: config.TaplConfig, run: dict[str, Any] | None,
) -> tuple[behavior.Composition, dict[str, Any]]:
    """Render once. The hook and public metadata never contain preference bodies."""
    selected = _selection(settings)
    run = run or {}
    result = behavior.compose(
        selected.profiles, delivery=settings.behavior.delivery,
        workflow_mode=run.get("workflow_mode"), work_type=run.get("work_type"),
        custom_instructions=selected.instructions,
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
    """Send only changed built-in modules for a work type change within one mode."""
    mode = after.get("workflow_mode")
    if before.get("work_type") == after.get("work_type") or settings.behavior.delivery == "full" or mode == "fast":
        return None
    selected = _selection(settings)

    def snapshot(run: dict[str, Any]) -> behavior.Composition:
        return behavior.compose(
            selected.profiles, workflow_mode=mode, work_type=run.get("work_type"),
            custom_instructions=selected.instructions,
        )

    previous, current = snapshot(before), snapshot(after)
    if previous.revision == current.revision:
        return None
    original = dict(previous.modules)
    return {
        "previous_revision": previous.revision, "revision": current.revision,
        "expanded": list(current.expanded),
        "modules": {name: body for name, body in current.modules if original[name] != body},
        "guidance": (
            "If the complete policy is retained and config.behavior.revision matches previous_revision, "
            "replace only these behavior modules and update expanded and revision. Preserve all other rules "
            "and preferences. Otherwise reload tapl_get_next without known_policy_revision. "
            "Do not reuse the old policy_revision."
        ),
    }
