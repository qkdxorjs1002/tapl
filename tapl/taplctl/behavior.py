"""Composable behavior additions, independent of workflow and host permissions."""

from __future__ import annotations

import hashlib
from importlib import resources
import json
from typing import TypeAlias


PROFILE_IDS = (
    "intent-continuity",
    "clarification",
    "completion",
    "verification",
    "exploration",
    "initiative",
    "recovery",
    "monitoring",
    "communication",
    "ouroboros",
)
DEFAULT_PROFILES = PROFILE_IDS
LEGACY_PROFILES = ("combined", "codex61", "claude-code", "off")
PROFILE_VERSION = "2"

# Compatibility names describe the old scalar setting, never the new default.
PROFILES = LEGACY_PROFILES
DEFAULT_PROFILE = "combined"

ProfileSelection: TypeAlias = list[str] | tuple[str, ...]
SelectionInput: TypeAlias = ProfileSelection | str


def normalize_profiles(profiles: ProfileSelection) -> tuple[str, ...]:
    """Validate a feature list and return its unique IDs in catalog order."""
    if not isinstance(profiles, (list, tuple)):
        raise ValueError("behavior.profiles must be a list or tuple of feature IDs")
    selected: set[str] = set()
    for profile in profiles:
        if not isinstance(profile, str) or profile not in PROFILE_IDS:
            raise ValueError(
                f"Unknown behavior.profiles feature: {profile!r}; choose {', '.join(PROFILE_IDS)}"
            )
        if profile in selected:
            raise ValueError(f"Duplicate behavior.profiles feature: {profile!r}")
        selected.add(profile)
    return tuple(profile for profile in PROFILE_IDS if profile in selected)


def validate_profile(profile: str) -> str:
    """Validate the retired scalar setting for configuration migration."""
    if not isinstance(profile, str) or profile not in LEGACY_PROFILES:
        raise ValueError(
            f"Unknown behavior.profile: {profile!r}; choose {', '.join(LEGACY_PROFILES)}"
        )
    return profile


def legacy_profiles(profile: str) -> tuple[str, ...]:
    """Map an explicit historical selection without adding the new review loop."""
    validate_profile(profile)
    return () if profile == "off" else PROFILE_IDS[:-1]


def _selection(selection: SelectionInput) -> tuple[str, ...]:
    return legacy_profiles(selection) if isinstance(selection, str) else normalize_profiles(selection)


def _resource_text(name: str) -> str:
    return resources.files("taplctl").joinpath("_behavior", f"{name}.md").read_text(encoding="utf-8")


def _common_text() -> str:
    return _resource_text("common")


def profile_text(profile: str) -> str:
    """Read one packaged feature on demand; historical ports are inactive evidence."""
    normalize_profiles((profile,))
    return _resource_text(profile)


def profile_info(selection: SelectionInput = DEFAULT_PROFILES) -> dict[str, str | list[str]]:
    """Identify only delivered content; unselected resources cannot invalidate it."""
    selected = _selection(selection)
    payload = {
        "version": PROFILE_VERSION,
        "common": _common_text() if selected else "",
        "profiles": [[profile, profile_text(profile)] for profile in selected],
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return {
        "profiles": list(selected),
        "version": PROFILE_VERSION,
        "revision": hashlib.sha256(encoded).hexdigest(),
    }


def instructions(selection: SelectionInput = DEFAULT_PROFILES) -> str:
    """Compose selected additions once; an empty selection preserves the base policy."""
    selected = _selection(selection)
    if not selected:
        return ""
    sections = [
        f"# TAPL behavior profiles: {', '.join(selected)}",
        _common_text().strip(),
        *(profile_text(profile).strip() for profile in selected),
    ]
    return "\n\n".join(sections)


def hook_guidance(selection: SelectionInput = DEFAULT_PROFILES) -> str:
    """Remind the host of selection changes without repeating the feature bodies."""
    info = profile_info(selection)
    selected = info["profiles"]
    names = json.dumps(selected, ensure_ascii=False, separators=(",", ":"))
    status = "Apply only the selected additions. " if selected else "Additional behavior instructions are disabled. "
    return (
        f"TAPL behavior profiles: {names}; revision: {info['revision']}. "
        + status
        + "This selection supersedes earlier TAPL behavior-profile additions only; retain host instructions "
        "and workflow requirements. If the selection or revision differs from retained context, call "
        "`tapl_get_next` without `known_policy_revision` to reload the complete current policy."
    )
