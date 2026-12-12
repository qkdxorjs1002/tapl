"""Host selections for a single parallel dispatch attempt."""

from __future__ import annotations

from typing import Any

from .clients import current_client


def validate_selection(task_ids: list[str], metadata: dict, allowed: dict[str, list[str]]) -> None:
    if set(metadata) != set(task_ids):
        raise ValueError("execution_metadata must provide a model selection for every dispatched task")
    for key in task_ids:
        model = metadata[key].get("model")
        effort = metadata[key].get("reasoning_effort", "")
        if not isinstance(model, str) or model not in allowed or not isinstance(effort, str):
            raise ValueError(f"{key} requires an allowed model and reasoning_effort")
        efforts = allowed[model]
        if effort not in efforts and not (current_client() == "claude-code" and not efforts and not effort):
            raise ValueError(f"{key} requires an allowed model and reasoning_effort")


def clear_selection(fields: dict) -> None:
    # Historical model/effort remain on task_executions, never on a retry.
    fields.pop("SubAgent Model", None)
    decision = fields.get("Execution Decision")
    if isinstance(decision, dict):
        for key in ("model", "reasoning_effort", "model_reason", "model_rationale"):
            decision.pop(key, None)


def _merge_nested_custom_field(
    custom_fields: dict[str, Any],
    key: str,
    patch: dict[str, Any],
) -> None:
    """Merge one canonical advisory object without discarding design-time values."""

    if not patch:
        return
    current = custom_fields.get(key)
    merged = dict(current) if isinstance(current, dict) else {}
    merged.update(patch)
    custom_fields[key] = merged


def _dispatch_custom_fields_patch(
    existing: Any,
    task_metadata: dict[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Return custom fields enriched with compatible runtime selection context."""

    custom_fields = dict(existing)
    changed = False
    model = str(task_metadata.get("model") or "").strip()
    reasoning_effort = str(task_metadata.get("reasoning_effort") or "").strip()
    claude_selection = current_client() == "claude-code"
    if model and (reasoning_effort or claude_selection):
        selection = reasoning_effort or (
            "model/effort inherited" if model == "inherit" else "effort unspecified"
        )
        custom_fields["SubAgent Model"] = f"{model} ({selection})"
        changed = True

    task_profile = task_metadata.get("task_profile")
    profile_patch = dict(task_profile) if isinstance(task_profile, dict) else {}
    supplied_decision = task_metadata.get("execution_decision")
    decision_patch = dict(supplied_decision) if isinstance(supplied_decision, dict) else {}
    profile = str(
        task_metadata.get("profile")
        or profile_patch.get("name")
        or decision_patch.get("profile")
        or ""
    ).strip()
    if profile:
        profile_patch["name"] = profile
    profile_match_reason = str(
        task_metadata.get("profile_match_reason")
        or task_metadata.get("match_reason")
        or ""
    ).strip()
    if profile_match_reason:
        profile_patch["match_reason"] = profile_match_reason

    characteristics = task_metadata.get("task_characteristics")
    if not isinstance(characteristics, dict):
        characteristics = task_metadata.get("characteristics")
    characteristics_patch = dict(characteristics) if isinstance(characteristics, dict) else {}

    delegation_reason = str(
        task_metadata.get("delegation_reason")
        or task_metadata.get("execution_reason")
        or task_metadata.get("delegation_rationale")
        or ""
    ).strip()
    model_reason = str(
        task_metadata.get("model_reason")
        or task_metadata.get("model_rationale")
        or ""
    ).strip()
    if delegation_reason:
        decision_patch["delegation_reason"] = delegation_reason
    if model_reason:
        decision_patch["model_reason"] = model_reason
    if profile:
        decision_patch["profile"] = profile

    advisory_keys = {
        "task_profile",
        "profile",
        "profile_match_reason",
        "match_reason",
        "task_characteristics",
        "characteristics",
        "execution_decision",
        "delegation_reason",
        "execution_reason",
        "delegation_rationale",
        "model_reason",
        "model_rationale",
        "profile_overridden",
        "profile_override",
        "profile_override_reason",
        "override_reason",
    }
    has_advisory_context = any(key in task_metadata for key in advisory_keys)
    if has_advisory_context or (model and "Execution Decision" in custom_fields):
        decision_patch["executor"] = "subagent"
        if model:
            decision_patch["model"] = model
        if reasoning_effort or (model and claude_selection):
            # A Claude model-only selection clears any prior effort.
            decision_patch["reasoning_effort"] = reasoning_effort
    if "profile_overridden" in task_metadata or "profile_override" in task_metadata:
        decision_patch["profile_overridden"] = task_metadata.get(
            "profile_overridden", task_metadata.get("profile_override")
        )
    override_reason = str(
        task_metadata.get("profile_override_reason")
        or task_metadata.get("override_reason")
        or ""
    ).strip()
    if override_reason:
        decision_patch["profile_override_reason"] = override_reason

    for key, patch in (
        ("Task Profile", profile_patch),
        ("Task Characteristics", characteristics_patch),
        ("Execution Decision", decision_patch),
    ):
        if patch:
            _merge_nested_custom_field(custom_fields, key, patch)
            changed = True
    return custom_fields, changed
