"""Feature additions must compose predictably and retain their reviewed evidence."""

import itertools
import json
from importlib import resources
from pathlib import Path

import pytest

from taplctl import behavior


SOURCE_ROOT = Path(__file__).resolve().parents[2] / "prompts" / "behavior"
EXPECTED_IDS = (
    "intent-continuity", "clarification", "completion", "verification", "exploration",
    "initiative", "recovery", "monitoring", "communication", "ouroboros",
)
SUBSETS = [
    tuple(profile for profile, enabled in zip(EXPECTED_IDS, flags) if enabled)
    for flags in itertools.product((False, True), repeat=len(EXPECTED_IDS))
]


def _packaged_text(name):
    return resources.files("taplctl").joinpath("_behavior", f"{name}.md").read_text(encoding="utf-8")


def test_default_selection_includes_six_of_ten_independent_features():
    assert behavior.PROFILE_IDS == EXPECTED_IDS
    assert len(behavior.DEFAULT_PROFILES) == 6
    assert behavior.profile_info()["profiles"] == list(behavior.DEFAULT_PROFILES)
    assert "# Close material gaps in the plan recursively" in behavior.instructions()


@pytest.mark.parametrize("selection", SUBSETS)
def test_all_1024_subsets_compose_only_selected_modules_in_canonical_order(selection):
    full = behavior.instructions(selection)
    info = behavior.profile_info(selection)
    guidance = behavior.hook_guidance(selection)
    assert info.keys() == {"profiles", "version", "revision"}
    assert info["profiles"] == list(selection)
    assert len(info["revision"]) == 64
    assert info["revision"] in guidance
    assert json.dumps(list(selection), separators=(",", ":")) in guidance
    assert "known_policy_revision" in guidance
    assert len(guidance.split()) <= 140
    assert full.count(behavior._common_text().strip()) == bool(selection)
    if not selection:
        assert full == ""
        assert "disabled" in guidance
    for profile in EXPECTED_IDS:
        body = behavior.profile_text(profile).strip()
        assert full.count(body) == (profile in selection)
        assert body not in guidance
    if selection:
        positions = [full.index(behavior.profile_text(profile).strip()) for profile in selection]
        assert positions == sorted(positions)
    reordered = list(reversed(selection))
    assert behavior.normalize_profiles(reordered) == selection
    assert behavior.profile_info(reordered) == info
    assert behavior.instructions(reordered) == full
    assert behavior.hook_guidance(reordered) == guidance


def test_different_feature_subsets_have_distinct_revisions():
    assert len({behavior.profile_info(selection)["revision"] for selection in SUBSETS}) == 1024


@pytest.mark.parametrize("value", [
    "", "combined", "intent-continuity", None, 1, True, {"completion"},
    {"completion": True}, iter(["completion"]),
    ["unknown"], ["Combined"], ["../combined"], ["off"], [None], [1], [True],
    [["completion"]], ["completion", "completion"], ("ouroboros", "ouroboros"),
])
def test_invalid_feature_selection_is_rejected_without_fallback(value):
    with pytest.raises(ValueError, match=r"behavior\.profiles"):
        behavior.normalize_profiles(value)


@pytest.mark.parametrize("value", ["", "unknown", "combined", "off", "../combined", None, 1, True])
def test_feature_text_cannot_read_retired_or_arbitrary_resources(value):
    with pytest.raises(ValueError, match=r"behavior\.profiles"):
        behavior.profile_text(value)


@pytest.mark.parametrize("legacy", behavior.LEGACY_PROFILES)
def test_legacy_selections_have_explicit_migration_without_ouroboros(legacy):
    expected = () if legacy == "off" else EXPECTED_IDS[:-1]
    assert behavior.legacy_profiles(legacy) == expected
    assert behavior.profile_info(legacy) == behavior.profile_info(expected)
    assert behavior.instructions(legacy) == behavior.instructions(expected)
    assert behavior.hook_guidance(legacy) == behavior.hook_guidance(expected)


@pytest.mark.parametrize("value", ["", "unknown", "Combined", "completion", None, 1])
def test_unknown_legacy_selection_is_rejected(value):
    with pytest.raises(ValueError, match=r"behavior\.profile"):
        behavior.legacy_profiles(value)


def test_revision_changes_only_for_selected_feature_contents(monkeypatch):
    selected = ("completion",)
    original = behavior.profile_info(selected)
    empty = behavior.profile_info(())
    read_text = behavior.profile_text
    changed = "ouroboros"

    def updated(profile):
        text = read_text(profile)
        return text + "\nChanged feature contents\n" if profile == changed else text

    monkeypatch.setattr(behavior, "profile_text", updated)
    assert behavior.profile_info(selected) == original
    assert behavior.profile_info(()) == empty
    changed = "completion"
    assert behavior.profile_info(selected)["revision"] != original["revision"]
    assert behavior.profile_info(()) == empty


def test_common_boundary_changes_only_invalidate_nonempty_selection(monkeypatch):
    selected = behavior.profile_info(("communication",))
    empty = behavior.profile_info(())
    monkeypatch.setattr(behavior, "_common_text", lambda: "Revised common boundary\n")
    assert behavior.profile_info(("communication",))["revision"] != selected["revision"]
    assert behavior.profile_info(()) == empty
    assert behavior.instructions(()) == ""


def test_version_changes_invalidate_catalog_revision(monkeypatch):
    original = behavior.profile_info(("verification",))
    monkeypatch.setattr(behavior, "PROFILE_VERSION", "next")
    assert behavior.profile_info(("verification",))["revision"] != original["revision"]


@pytest.mark.parametrize("profile", (*EXPECTED_IDS, "common"))
def test_installed_feature_resources_match_reviewed_sources(profile):
    if not SOURCE_ROOT.is_dir():
        pytest.skip("Reviewed sources are present only in the repository checkout")
    source = SOURCE_ROOT / ("common.md" if profile == "common" else f"features/{profile}.md")
    packaged = resources.files("taplctl").joinpath("_behavior", f"{profile}.md").read_bytes()
    assert packaged
    assert packaged == source.read_bytes(), "Update the reviewed source and packaged feature together"


@pytest.mark.parametrize("profile", ["combined", "codex61", "claude-code"])
def test_historical_ports_are_preserved_as_evidence(profile):
    if not SOURCE_ROOT.is_dir():
        pytest.skip("Historical ports are present only in the repository checkout")
    source = SOURCE_ROOT / ("combined.md" if profile == "combined" else f"{profile}/prompt.md")
    packaged = resources.files("taplctl").joinpath("_behavior", f"{profile}.md").read_bytes()
    assert packaged == source.read_bytes()
    assert profile not in behavior.PROFILE_IDS


@pytest.mark.parametrize("profile", ["codex61", "claude-code"])
def test_historical_source_mapping_ids_and_references_resolve(profile):
    source = SOURCE_ROOT / profile
    if not source.is_dir():
        pytest.skip("Source mappings are maintained in the repository checkout")
    artifacts = json.loads((source / "provenance.json").read_text(encoding="utf-8"))["artifacts"]
    items = json.loads((source / "mapping.json").read_text(encoding="utf-8"))["items"]
    artifact_ids = {artifact["id"] for artifact in artifacts}
    assert len(artifact_ids) == len(artifacts)
    assert len({item["id"] for item in items}) == len(items)
    headings = {
        line.lstrip("# ").strip() for line in _packaged_text(profile).splitlines() if line.startswith("#")
    }
    for item in items:
        assert item["source_refs"], item["id"]
        for ref in item["source_refs"]:
            assert ref["artifact_id"] in artifact_ids, item["id"]
        if item["port_section"]:
            assert item["port_section"].lstrip("# ").strip() in headings, item["id"]


def test_feature_mapping_covers_catalog_and_resolves_historical_references():
    if not SOURCE_ROOT.is_dir():
        pytest.skip("Feature mapping is maintained in the repository checkout")
    mapping = json.loads((SOURCE_ROOT / "feature-mapping.json").read_text(encoding="utf-8"))
    assert mapping["canonical_order"] == list(EXPECTED_IDS)
    assert mapping["default_profiles"] == list(behavior.DEFAULT_PROFILES)
    assert [item["id"] for item in mapping["items"]] == list(EXPECTED_IDS)
    assert mapping["legacy_migration"] == {
        legacy: list(behavior.legacy_profiles(legacy)) for legacy in behavior.LEGACY_PROFILES
    }
    for item in [mapping["common_boundary"], *mapping["items"]]:
        assert (SOURCE_ROOT / item["source_path"]).is_file()
        expected = resources.files("taplctl").joinpath("_behavior", Path(item["packaged_path"]).name)
        assert expected.read_bytes() == (SOURCE_ROOT / item["source_path"]).read_bytes()
        if "id" in item:
            filename = f"{item['id']}.short.md"
            assert item["short_source_path"] == f"features/{filename}"
            assert item["short_packaged_path"] == f"tapl/taplctl/_behavior/{filename}"
            summary = (SOURCE_ROOT / item["short_source_path"]).read_bytes()
            assert 0 < len(summary) < len(expected.read_bytes())
            assert resources.files("taplctl").joinpath("_behavior", filename).read_bytes() == summary
        assert item["source_refs"]
        for ref in item["source_refs"]:
            source = SOURCE_ROOT / ref["path"]
            assert source.is_file()
            if "mapping_ids" in ref:
                ids = {entry["id"] for entry in json.loads(source.read_text())["items"]}
                assert set(ref["mapping_ids"]) <= ids
            if "headings" in ref:
                headings = {line.lstrip("# ").strip() for line in source.read_text().splitlines() if line.startswith("#")}
                assert set(ref["headings"]) <= headings
    ouroboros = mapping["items"][-1]
    assert "User-requested extension" in ouroboros["adaptation"]
    assert "not recovered source instructions" in ouroboros["adaptation"]


def test_ouroboros_has_bounded_plan_gap_review_without_expanding_authority():
    text = behavior.profile_text("ouroboros")
    for required in [
        "plan", "concrete scenarios", "omitted conditions", "second-order impacts",
        "no new material gap", "finite, productive review budget", "unresolved gaps",
        "does not authorize implementation", "bypass approval", "model performance improvement",
    ]:
        assert required in text
