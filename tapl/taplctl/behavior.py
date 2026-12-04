"""Versioned behavior additions, independent of workflow and host permissions."""

from __future__ import annotations

import hashlib
from importlib import resources


PROFILES = ("combined", "codex61", "claude-code", "off")
DEFAULT_PROFILE = "combined"
PROFILE_VERSION = "1"

_SUMMARIES = {
    "combined": (
        "Preserve prior decisions and the untouched parts of a revision. Clarify material choices early "
        "and apply each answer to its question. Continue authorized work through recovery and verification. "
        "Check the user's actual workflow and each requested target. Deliver the requested format "
        "with evidence that matches the claim."
    ),
    "codex61": (
        "Carry the goal and accepted constraints across turns. Confirm material choices within their "
        "scope. Follow corrections through to the affected outputs, recover where authorized, and check "
        "the actual user path. Match the scope of reported measurements to the comparison requested."
    ),
    "claude-code": (
        "Use the existing artifact as the baseline for revisions. Clarify consequential uncertainty, "
        "respect the decision being asked, and continue independent work. Complete the authorized "
        "deliverable, verify the user's operation and present the result in the requested format."
    ),
}


def validate_profile(profile: str) -> str:
    if not isinstance(profile, str) or profile not in PROFILES:
        raise ValueError(f"Unknown behavior.profile: {profile!r}; choose {', '.join(PROFILES)}")
    return profile


def profile_text(profile: str = DEFAULT_PROFILE) -> str:
    """Read packaged text on demand so content changes participate in revision checks."""
    validate_profile(profile)
    if profile == "off":
        return ""
    return resources.files("taplctl").joinpath("_behavior", f"{profile}.md").read_text(encoding="utf-8")


def profile_info(profile: str = DEFAULT_PROFILE) -> dict[str, str]:
    text = profile_text(profile)
    digest = hashlib.sha256(f"{PROFILE_VERSION}\0{profile}\0{text}".encode("utf-8")).hexdigest()
    return {"profile": profile, "version": PROFILE_VERSION, "revision": digest}


def instructions(profile: str = DEFAULT_PROFILE) -> str:
    """Return the selected full addition; off preserves the base policy exactly."""
    text = profile_text(profile)
    if not text:
        return ""
    return (
        f"# TAPL behavior profile: {profile}\n\n"
        "These behavior additions apply within the user's requested scope and the host's instruction "
        "hierarchy, permissions and TAPL workflow. They do not grant new authority, replace approval "
        "requirements, or turn a request for a plan into an implementation request.\n\n"
        + text.strip()
    )


def hook_guidance(profile: str = DEFAULT_PROFILE) -> str:
    """Deliver a small current-selection reminder instead of repeating the full port."""
    info = profile_info(profile)
    selection = f"TAPL behavior profile: {profile}; revision: {info['revision']}. "
    refresh = (
        "This selection supersedes earlier TAPL behavior-profile additions only; retain host instructions "
        "and workflow requirements. If the selection or revision differs from retained context, call "
        "`tapl_get_next` without `known_policy_revision` to reload the complete current policy."
    )
    if profile == "off":
        return selection + "Additional behavior instructions are disabled. " + refresh
    return selection + _SUMMARIES[profile] + " " + refresh
