"""The runtime must ship the reviewed ports and keep off/selection unambiguous."""

import json
from importlib import resources
from pathlib import Path

import pytest

from taplctl import behavior


@pytest.mark.parametrize("profile", behavior.PROFILES)
def test_profile_selection_has_distinct_identity(profile):
    info = behavior.profile_info(profile)
    assert info["profile"] == profile
    assert len(info["revision"]) == 64
    assert len({behavior.profile_info(value)["revision"] for value in behavior.PROFILES}) == 4
    assert f"profile: {profile};" in behavior.hook_guidance(profile)


@pytest.mark.parametrize("profile", ["combined", "codex61", "claude-code"])
def test_installed_resources_match_reviewed_ports(profile):
    source_root = Path(__file__).resolve().parents[2] / "prompts" / "behavior"
    source = source_root / ("combined.md" if profile == "combined" else f"{profile}/prompt.md")
    packaged = resources.files("taplctl").joinpath("_behavior", f"{profile}.md").read_bytes()
    assert packaged and behavior.profile_text(profile).encode("utf-8") == packaged
    if not source.exists():
        pytest.skip("Reviewed draft tree is present only in the repository checkout")
    assert packaged == source.read_bytes(), "Update the reviewed source and packaged port together"


@pytest.mark.parametrize("profile", ["codex61", "claude-code"])
def test_source_mapping_ids_and_references_resolve(profile):
    source = Path(__file__).resolve().parents[2] / "prompts" / "behavior" / profile
    if not source.is_dir():
        pytest.skip("Source mappings are maintained in the repository checkout")
    artifacts = json.loads((source / "provenance.json").read_text(encoding="utf-8"))["artifacts"]
    items = json.loads((source / "mapping.json").read_text(encoding="utf-8"))["items"]
    artifact_ids = {artifact["id"] for artifact in artifacts}
    assert len(artifact_ids) == len(artifacts)
    assert len({item["id"] for item in items}) == len(items)
    headings = {
        line.lstrip("# ").strip()
        for line in behavior.profile_text(profile).splitlines() if line.startswith("#")
    }
    for item in items:
        assert item["source_refs"], item["id"]
        for ref in item["source_refs"]:
            assert ref["artifact_id"] in artifact_ids, item["id"]
        if item["port_section"]:
            assert item["port_section"].lstrip("# ").strip() in headings, item["id"]


def test_off_removes_additions_and_supersedes_retained_selection():
    assert behavior.profile_text("off") == behavior.instructions("off") == ""
    guidance = behavior.hook_guidance("off")
    assert "disabled" in guidance
    assert "supersedes earlier TAPL behavior-profile additions only" in guidance
    assert "known_policy_revision" in guidance
    assert "Clarify early" not in guidance


@pytest.mark.parametrize("value", ["", "unknown", "Combined", "../combined", None, 1])
def test_invalid_profile_never_falls_back_or_reads_arbitrary_files(value):
    with pytest.raises(ValueError, match=r"behavior\.profile"):
        behavior.profile_text(value)


def test_content_changes_change_revision(monkeypatch):
    original = behavior.profile_info()
    original_text = behavior.profile_text()
    monkeypatch.setattr(behavior, "profile_text", lambda profile=behavior.DEFAULT_PROFILE: original_text + "\nChanged")
    assert behavior.profile_info()["revision"] != original["revision"]


def test_full_port_is_not_repeated_in_hook():
    for profile in ("combined", "codex61", "claude-code"):
        assert len(behavior.hook_guidance(profile).split()) < 140
        assert behavior.profile_text(profile).strip() in behavior.instructions(profile)
        assert behavior.profile_text(profile).strip() not in behavior.hook_guidance(profile)
