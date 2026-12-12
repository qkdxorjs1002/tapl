"""Exercise adaptive behavior selection, snapshots and delivered policy identity."""

from dataclasses import FrozenInstanceError, replace
from itertools import combinations

import pytest

from taplctl import behavior


EXPANSIONS = {
    "answer": {"communication"},
    "investigation": {"exploration"},
    "analysis": {"exploration", "verification"},
    "planning": {"clarification", "ouroboros"},
    "implementation": {"completion", "verification"},
    "mixed": {"completion", "verification"},
}
PAIRS = {
    ("clarification", "initiative"),
    ("completion", "verification"),
    ("exploration", "completion"),
    ("recovery", "monitoring"),
    ("ouroboros", "completion"),
}


@pytest.mark.parametrize("work_type", EXPANSIONS)
@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
def test_expansion_is_limited_to_selected_and_relevant_modules(mode, work_type):
    expected = set() if mode == "fast" else EXPANSIONS[work_type]
    if mode == "strict":
        expected = expected | {"verification", "recovery"}
    args = {"workflow_mode": mode, "work_type": work_type}
    result = behavior.compose(**args)
    assert result.expanded == tuple(p for p in result.profiles if p in expected)
    assert behavior.expanded_profiles(**args) == result.expanded
    full = behavior.compose(delivery="full", **args)
    assert full.expanded == full.profiles
    assert full.text == behavior.instructions()
    assert full.revision == behavior.profile_info()["revision"]
    assert full.guidance == behavior.hook_guidance()
    assert len(result.text) < len(full.text)
    for profile in result.profiles:
        assert (behavior.profile_text(profile).strip() in result.text) == (profile in expected)
        assert (behavior._resource_text(f"{profile}.short").strip() in result.text) == (profile not in expected)


def test_every_adaptive_subset_has_one_ordered_body_per_selection_and_only_applicable_rules():
    ids = behavior.PROFILE_IDS
    assert set(behavior._PAIR_RULES) == PAIRS
    bodies = {
        p: behavior._resource_text(p if p in EXPANSIONS["mixed"] else f"{p}.short").strip()
        for p in ids
    }
    common = behavior._common_text().strip()
    revisions = set()
    for size in range(len(ids) + 1):
        for selection in combinations(ids, size):
            result = behavior.compose(selection[::-1])
            assert result == behavior.compose(selection, workflow_mode="standard", work_type="mixed")
            assert result.profiles == tuple(result.versions) == selection
            assert result.expanded == tuple(p for p in selection if p in EXPANSIONS["mixed"])
            assert result.text.count(common) == bool(selection)
            positions = [result.text.index(bodies[p]) for p in selection]
            assert positions == sorted(positions)
            for profile, body in bodies.items():
                assert result.text.count(body) == (profile in selection)
                assert body not in result.guidance
            for pair, rule in behavior._PAIR_RULES.items():
                assert result.text.count(rule) == set(pair).issubset(selection)
            assert result.revision in result.guidance
            revisions.add(result.revision)
    assert len(revisions) == 1024


def test_selection_and_versions_are_frozen_against_catalog_growth(monkeypatch):
    defaults = behavior.compose()
    legacy = behavior.compose("combined")
    monkeypatch.setattr(behavior, "PROFILE_IDS", (*behavior.PROFILE_IDS, "future"))
    assert behavior.compose() == defaults
    for key in ("combined", "codex61", "claude-code"):
        assert behavior.compose(key) == legacy
    with pytest.raises(FrozenInstanceError):
        defaults.revision = "changed"
    defaults.versions.clear()
    assert tuple(defaults.versions) == defaults.profiles


def test_disabled_reads_nothing_and_suppresses_preferences(monkeypatch):
    monkeypatch.setattr(behavior, "_resource_text", lambda name: pytest.fail(f"read {name}"))
    result = behavior.compose("off", custom_instructions=("sensitive",))
    assert result == behavior.compose([], delivery="full")
    assert not result.text and not result.expanded and not result.versions
    assert "disabled" in result.guidance and "sensitive" not in result.guidance
    assert behavior.expanded_profiles(("completion",)) == ("completion",)


def test_revision_covers_only_delivered_text_and_versions(monkeypatch):
    ids = ("monitoring", "verification")
    original = behavior.compose(ids)
    assert original == behavior.compose(ids, work_type="implementation", workflow_mode="strict")
    read = behavior._resource_text
    reads = []

    def patched(name):
        reads.append(name)
        return read(name) + ("\nChanged." if name == changed else "")

    monkeypatch.setattr(behavior, "_resource_text", patched)
    for changed in ("monitoring", "verification.short", "ouroboros", "ouroboros.short"):
        reads.clear()
        assert behavior.compose(ids) == original
        assert reads == ["common", "verification", "monitoring.short"]
    for changed in ("monitoring.short", "verification", "common"):
        assert behavior.compose(ids).revision != original.revision
    changed = None
    for profile in ("exploration", "monitoring"):
        module = behavior._MODULES[profile]
        monkeypatch.setitem(behavior._MODULES, profile, replace(module, version="next"))
        updated = behavior.compose(ids)
        assert updated.text == original.text
        assert (updated.revision != original.revision) == (profile in ids)


@pytest.mark.parametrize("delivery", behavior.DELIVERIES)
def test_preferences_are_subordinate_verbatim_and_absent_from_reminders(delivery):
    first = "  비공개\n```\n# Embedded heading\n```\n"
    second = "Fallback text\n"
    args = {"selection": ("communication",), "delivery": delivery}
    result = behavior.compose(**args, custom_instructions=(first, second, first))
    assert result.text.startswith(behavior.compose(**args).text)
    assert "Subordinate user preferences" in result.text and "grant no authority" in result.text
    assert result.text.count(first) == result.text.count(second) == 1
    assert f"````\n{first}\n````" in result.text
    assert result.text.index(first) < result.text.index(second)
    assert "비공개" not in result.guidance and "Fallback" not in result.guidance
    assert result.revision != behavior.compose(**args, custom_instructions=(second, first)).revision


@pytest.mark.parametrize("delivery", behavior.DELIVERIES)
def test_review_records_only_bounded_outcomes_on_existing_plans(delivery):
    text = behavior.compose(("ouroboros",), delivery=delivery).text
    for phrase in (
        "concrete scenarios", "second-order impacts", "no new material gap", "existing TAPL plan",
        "material gaps, fixes and open issues", "custom_fields.Ouroboros", "gaps = fixed + open",
        "productive_passes <= passes <= budget", "stop_reason", "`stable`", "`budget`",
        "Omit private reasoning", "no extra plan or approval gate",
    ):
        assert phrase in text


@pytest.mark.parametrize("value", ["", "auto", "Full", True, None, []])
def test_invalid_delivery_never_silently_falls_back(value):
    with pytest.raises(ValueError, match="behavior.delivery"):
        behavior.compose(delivery=value)
