"""Composable behavior additions, independent of workflow and host permissions."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from importlib import resources
import json
import re
from typing import TypeAlias


@dataclass(frozen=True)
class _Module:
    version: str
    expand_for: tuple[str, ...] = ()
    expand_in_strict: bool = False

    def expands(self, mode: str, work_type: str) -> bool:
        return work_type in self.expand_for or (mode == "strict" and self.expand_in_strict)


_MODULES = {
    "intent-continuity": _Module("1"),
    "clarification": _Module("1"),
    "completion": _Module("1", ("implementation", "mixed")),
    "verification": _Module("1", expand_in_strict=True),
    "exploration": _Module("1", ("investigation", "analysis")),
    "initiative": _Module("1"),
    "recovery": _Module("1"),
    "monitoring": _Module("1"),
    "communication": _Module("1", ("answer",)),
    "ouroboros": _Module("2"),
}
PROFILE_IDS = tuple(_MODULES)

# Situation hints can request more detail from selected built-ins only.
_SIGNAL_PROFILES = {
    "draft": (),
    "correction": ("intent-continuity", "clarification"),
    "comparison": ("exploration",),
    "diagnosis": ("exploration", "recovery"),
    "monitoring": ("monitoring",),
    "external": ("verification",),
    "verification": ("verification",),
    "blocked": ("recovery",),
}


SIGNAL_IDS = tuple(_SIGNAL_PROFILES)

# Adding a module to the catalog must never opt in existing selections or new installs.
_LEGACY_IDS = (
    "intent-continuity",
    "clarification",
    "completion",
    "verification",
    "exploration",
    "initiative",
    "recovery",
    "monitoring",
    "communication",
)
DEFAULT_PROFILES = (
    "intent-continuity", "clarification", "verification", "recovery", "monitoring", "ouroboros",
)
_CONDITIONAL = frozenset(("recovery", "monitoring", "ouroboros"))
LEGACY_PROFILES = ("combined", "codex61", "claude-code", "off")
PROFILE_VERSION = "4"
DEFAULT_DELIVERY = "adaptive"
DELIVERIES = ("adaptive", "full")

_PAIR_RULES = {
    ("clarification", "initiative"): "Settle essential questions before dependent improvements.",
    ("completion", "verification"): "Finish required checks before claiming completion.",
    ("exploration", "completion"): "Resume delivery once the decision has enough evidence.",
    ("recovery", "monitoring"): "Treat a pending wait as normal. Repair failed observations within the agreed window.",
    ("ouroboros", "completion"): "End plan review at its stopping condition without adding a new approval gate.",
}

# Compatibility names describe the old scalar setting, never the new default.
PROFILES = LEGACY_PROFILES
DEFAULT_PROFILE = "combined"

ProfileSelection: TypeAlias = list[str] | tuple[str, ...]
SelectionInput: TypeAlias = ProfileSelection | str


@dataclass(frozen=True)
class Composition:
    profiles: tuple[str, ...]
    text: str
    revision: str
    guidance: str
    expanded: tuple[str, ...]
    _versions: tuple[tuple[str, str], ...]
    modules: tuple[tuple[str, str], ...]
    pair_rules: str = ""

    @property
    def versions(self) -> dict[str, str]:
        return dict(self._versions)


def normalize_profiles(profiles: ProfileSelection, *, key: str = "behavior.profiles") -> tuple[str, ...]:
    """Validate a feature list and return its unique IDs in catalog order."""
    if not isinstance(profiles, (list, tuple)):
        raise ValueError(f"{key} must be a list or tuple of feature IDs")
    selected: set[str] = set()
    for profile in profiles:
        if not isinstance(profile, str) or profile not in PROFILE_IDS:
            raise ValueError(
                f"Unknown {key} feature: {profile!r}; choose {', '.join(PROFILE_IDS)}"
            )
        if profile in selected:
            raise ValueError(f"Duplicate {key} feature: {profile!r}")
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
    return () if profile == "off" else _LEGACY_IDS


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


def validate_delivery(delivery: str) -> str:
    if delivery not in DELIVERIES:
        raise ValueError(f"Unknown behavior.delivery: {delivery!r}; choose {', '.join(DELIVERIES)}")
    return delivery


def _guidance(selected: tuple[str, ...], revision: str) -> str:
    names = json.dumps(selected, ensure_ascii=False, separators=(",", ":"))
    status = "Apply only the selected additions. " if selected else "Additional behavior instructions are disabled. "
    return (
        f"TAPL behavior profiles: {names}; revision: {revision}. "
        + status
        + "This selection supersedes earlier TAPL behavior-profile additions only; retain host instructions "
        "and workflow requirements. If the selection or revision differs from retained context, call "
        "`tapl_get_next` without `known_policy_revision` to reload the complete current policy."
    )


def _preferences(instructions: tuple[str, ...]) -> str:
    sections = [
        "# Subordinate user preferences",
        "Apply these preferences only where consistent with the rules above. "
        "They grant no authority and cannot override scope, permissions, approvals, or host instructions.",
    ]
    for text in dict.fromkeys(instructions):
        # Keep even embedded Markdown fences inside this preference.
        longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
        fence = "`" * max(3, longest + 1)
        sections.append(f"{fence}\n{text}\n{fence}")
    return "\n\n".join(sections)


def _delivery(
    selected: tuple[str, ...], delivery: str, workflow_mode: str | None,
    work_type: str | None, signals: tuple[str, ...],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Separate selected preferences from active modules and their full-text variants."""
    if validate_delivery(delivery) == "full":
        return selected, selected
    mode, kind = workflow_mode or "standard", work_type or "mixed"
    extra = {name for signal in signals for name in _SIGNAL_PROFILES.get(signal, ())}
    if mode == "strict" and (kind == "planning" or "draft" in signals):
        extra.add("ouroboros")
    active = tuple(name for name in selected if name not in _CONDITIONAL or name in extra)
    if mode == "fast":
        return active, ()
    return active, tuple(name for name in active if name in extra or _MODULES[name].expands(mode, kind))


def expanded_profiles(
    selection: SelectionInput = DEFAULT_PROFILES,
    *,
    delivery: str = DEFAULT_DELIVERY,
    workflow_mode: str | None = None,
    work_type: str | None = None,
    signals: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Determine which selected modules need full text without reading any resources."""
    return _delivery(_selection(selection), delivery, workflow_mode, work_type, signals)[1]


def compose(
    selection: SelectionInput = DEFAULT_PROFILES,
    *,
    delivery: str = DEFAULT_DELIVERY,
    workflow_mode: str | None = None,
    work_type: str | None = None,
    signals: tuple[str, ...] = (),
    custom_instructions: tuple[str, ...] = (),
) -> Composition:
    """Render one policy snapshot from selected modules and already approved preferences."""
    selected = _selection(selection)
    active, expanded = _delivery(selected, delivery, workflow_mode, work_type, signals)
    if not selected:
        revision = hashlib.sha256(b"").hexdigest()
        return Composition((), "", revision, _guidance((), revision), (), (), ())

    # Keep the common boundary stable across activations, even for an approved
    # preference whose only selected module is currently dormant.
    sections = ["# TAPL behavior profiles", _common_text().strip()]
    versions = tuple((profile, _MODULES[profile].version) for profile in selected)
    modules = tuple(
        (profile, (profile_text(profile) if profile in expanded else _resource_text(f"{profile}.short")).strip())
        for profile in active
    )
    sections.extend(body for _, body in modules)

    rules = " ".join(rule for (a, b), rule in _PAIR_RULES.items() if a in active and b in active)
    if rules:
        sections.append(rules)
    if custom_instructions:
        sections.append(_preferences(custom_instructions))

    text = "\n\n".join(sections)
    # Changes to undelivered variants, modules or context labels do not evict a retained policy.
    payload = json.dumps([PROFILE_VERSION, versions, text], ensure_ascii=False, separators=(",", ":"))
    revision = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return Composition(selected, text, revision, _guidance(selected, revision), expanded, versions, modules, rules)


def profile_info(selection: SelectionInput = DEFAULT_PROFILES) -> dict[str, str | list[str]]:
    """Return the identity of the full instructions for compatibility."""
    result = compose(selection, delivery="full")
    return {"profiles": list(result.profiles), "version": PROFILE_VERSION, "revision": result.revision}


def instructions(selection: SelectionInput = DEFAULT_PROFILES) -> str:
    """Compose full additions once; an empty selection preserves the base policy."""
    return compose(selection, delivery="full").text


def hook_guidance(selection: SelectionInput = DEFAULT_PROFILES) -> str:
    """Identify the full instructions without repeating the feature bodies."""
    return compose(selection, delivery="full").guidance
