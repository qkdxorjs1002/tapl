"""Storage policy for verbose host hook event payloads."""

from __future__ import annotations

from typing import Any


COMPACTABLE_HOOK_EVENTS = (
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "Stop",
    "UserPromptSubmit",
    "PostCompact",
    "SessionStart",
)


def hook_event_payload(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Select stored fields without changing the payload used by hook handling."""
    if event == "SessionStart":
        return {"source": payload["source"]} if "source" in payload else {}
    if event in COMPACTABLE_HOOK_EVENTS:
        return {}
    return payload
