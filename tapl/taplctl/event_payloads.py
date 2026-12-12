"""Storage policy for verbose host hook event payloads."""

from __future__ import annotations

import hashlib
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


def turn_digest(payload: dict[str, Any]) -> str:
    value = payload.get("turn_id")
    return hashlib.sha256(value.encode()).hexdigest() if isinstance(value, str) and value else ""


def hook_event_payload(event: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Select stored fields without changing the payload used by hook handling."""
    if event == "UserPromptSubmit" and (digest := turn_digest(payload)):
        return {"turn_hash": digest}
    if event == "SessionStart":
        return {"source": payload["source"]} if "source" in payload else {}
    if event in COMPACTABLE_HOOK_EVENTS:
        return {}
    return payload
