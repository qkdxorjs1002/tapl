"""Exercise upgrade semantics using disposable configurations only."""
from pathlib import Path
import tomllib

import pytest

from taplctl import behavior, config, config_editor, install, settings


@pytest.fixture
def path(tmp_path, monkeypatch):
    monkeypatch.setattr(settings.auto_reindex, "schedule", lambda *args, **kwargs: None)
    path = tmp_path / ".tapl/config.toml"
    path.parent.mkdir()
    return path


def test_old_install_and_repeated_merge(path: Path):
    path.write_text('[behavior]\nprofile = "combined"\n[viewer]\nlanguage = "ko"\n')
    template = install.default_config_text()
    install.merge_tapl_config(path, template, dry_run=False)
    assert "ouroboros" not in config.load(path).behavior.profiles
    config_editor.unset_value(path, "behavior.profiles")
    for _ in range(2):
        install.merge_tapl_config(path, template, dry_run=False)
        assert not tomllib.loads(path.read_text())["behavior"]
        assert config.load(path).behavior.profiles == behavior.DEFAULT_PROFILES
        assert config.load(path).viewer.language == "ko"


def test_exclude_inherits_defaults_and_switches_atomically(path, monkeypatch):
    path.write_text('behavior = { profile = "combined", delivery = "full" }\n')
    monkeypatch.setattr(behavior, "DEFAULT_PROFILES", behavior.legacy_profiles("combined"))
    config_editor.set_value(path, "behavior.exclude", '["communication"]')
    assert "ouroboros" not in config.load(path).behavior.profiles
    monkeypatch.setattr(behavior, "DEFAULT_PROFILES", behavior.PROFILE_IDS)
    install.merge_tapl_config(path, install.default_config_text(), dry_run=False)
    selected = config.load(path).behavior
    assert selected.profiles == tuple(p for p in behavior.DEFAULT_PROFILES if p != "communication")
    assert selected.delivery == "full"
    assert selected.as_dict()["exclude"] == ["communication"]
    original = path.read_bytes()
    for invalid in ('["unknown"]', '["completion", "completion"]', 'false'):
        with pytest.raises(ValueError, match="behavior.exclude"):
            config_editor.set_value(path, "behavior.exclude", invalid)
        assert path.read_bytes() == original
    config_editor.set_value(path, "behavior.profiles", "[]")
    assert config.load(path).behavior.profiles == ()
    assert "exclude" not in tomllib.loads(path.read_text())["behavior"]


@pytest.mark.parametrize("key", ["profile", "profiles"])
def test_ambiguous_selection_is_rejected(path, key):
    with pytest.raises(ValueError, match="behavior.exclude"):
        config.from_mapping({"behavior": {key: [], "exclude": []}}, path=path)


@pytest.mark.parametrize("choice,count,pinned", [("follow", 6, False), ("add", 10, True), ("keep", 9, True)])
def test_decision_preserves_other_settings_and_is_not_repeated(path, choice, count, pinned):
    original = '[behavior]\nprofile = "combined" # user\n[viewer]\nlanguage = "ko"\n[subagents]\nenabled = false\n'
    path.write_text(original)
    service = settings.SettingsService(path.parent.parent, config_path=path)
    doc = service.get()
    upgrade = doc["upgrade"]
    assert not upgrade["automatic"] and upgrade["added"] == ["ouroboros"]
    assert upgrade["previous"] == list(behavior.legacy_profiles("combined"))
    assert upgrade["defaults"] == list(behavior.DEFAULT_PROFILES)
    assert path.read_text() == original
    result = service.save({"$upgrade": choice}, doc["revision"])["settings"]
    assert "upgrade" not in result
    assert len(result["values"]["behavior.profiles"]) == count
    expected = {"follow": behavior.DEFAULT_PROFILES, "keep": behavior.legacy_profiles("combined"),
                "add": behavior.PROFILE_IDS}
    assert result["values"]["behavior.profiles"] == list(expected[choice])
    assert ("behavior.profiles" in result["overrides"]) == pinned
    assert result["values"]["viewer.language"] == "ko"
    assert result["values"]["subagents.enabled"] is False
    assert "# user" in path.read_text()
    with pytest.raises(settings.SettingsConflict):
        service.save({"$upgrade": choice}, doc["revision"])
    with pytest.raises(ValueError):
        service.save({"$upgrade": "follow"}, result["revision"])


@pytest.mark.parametrize("assignment", [
    'profile = "off"', 'profile = "codex61"', 'profiles = []', 'profiles = ["completion"]',
    'exclude = ["ouroboros"]', "profiles = " + str(list(behavior.legacy_profiles("combined"))),
    "profiles = " + str(list(behavior.DEFAULT_PROFILES)), "profiles = " + str(list(behavior.PROFILE_IDS)),
])
def test_no_prompt_for_explicit_choices(path, assignment):
    path.write_text("[behavior]\n" + assignment)
    service = settings.SettingsService(path.parent.parent, config_path=path)
    assert "upgrade" not in service.get()


def test_inherit_removes_alias_and_equal_pin_atomically(path):
    path.write_text('[viewer]\nlanguage = "auto" # my note\nlayout = "large"\n[search]\nlimit = 4\n')
    service = settings.SettingsService(path.parent.parent, config_path=path)
    doc = service.get()
    for edits in ({"$inherit": ["unknown"]}, {"$inherit": "viewer.layout"},
                  {"$inherit": ["viewer.language"], "viewer.language": "ko"},
                  {"$upgrade": "keep", "viewer.language": "ko"}):
        with pytest.raises(ValueError):
            service.save(edits, doc["revision"])
        assert service.get() == doc
    new = service.save({"$inherit": ["search.max_results", "viewer.language"], "viewer.layout": "small"},
                       doc["revision"])["settings"]
    assert new["overrides"] == ["viewer.layout"]
    assert new["values"]["viewer.layout"] == "small"
    assert "# my note" in path.read_text()


def test_cli_review_and_decision(path, capsys):
    import json
    from taplctl import cli
    path.write_text('[behavior]\nprofile = "combined"\n')
    argv = ["--config", str(path), "config", "upgrade"]
    assert cli.main([*argv, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["upgrade"]["id"] == "ouroboros"
    assert cli.main([*argv, "follow", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"]
    assert config.load(path).behavior.profiles == behavior.DEFAULT_PROFILES


@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_upgrade_over_mcp(path, host):
    import asyncio
    from mcp import Client
    from taplctl import db, mcp_server

    root = path.parent.parent
    (root / ".git").mkdir()
    db.initialize_workspace(root)
    path.write_text('[behavior]\nprofile = "combined"\n')

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=root, client=host)) as client:
            args = {"session_id": "claude-code:review" if host == "claude-code" else "review"}
            current = (await client.call_tool("tapl_get_next", args)).structured_content
            assert current["settings_upgrade"]["path"] == str(path.resolve())
            assert any(item["name"] == "review-settings-upgrade" for item in current["recommendations"])
            result = (await client.call_tool("tapl_save_settings", {
                **args, "expected_revision": current["settings_upgrade"]["revision"],
                "values": {"$upgrade": "follow"},
            })).structured_content
            assert result["ok"] and result["changed"]
            after = (await client.call_tool("tapl_get_next", args)).structured_content
            assert "settings_upgrade" not in after
            assert after["config"]["behavior"]["profiles"] == list(behavior.DEFAULT_PROFILES)

    asyncio.run(exercise())


def test_pinning_current_six_survives_default_changes_and_exclude_stays_inherited(path, monkeypatch):
    service = settings.SettingsService(path.parent.parent, config_path=path)
    fixed = list(behavior.DEFAULT_PROFILES)
    doc = service.save({"behavior.profiles": fixed}, service.get()["revision"])["settings"]
    assert doc["overrides"] == ["behavior.profiles"]
    monkeypatch.setattr(behavior, "DEFAULT_PROFILES", behavior.PROFILE_IDS)
    assert service.get()["values"]["behavior.profiles"] == fixed
    inherited = service.save({"behavior.exclude": ["completion"]}, doc["revision"])["settings"]
    assert inherited["overrides"] == ["behavior.exclude"]
    assert inherited["values"]["behavior.profiles"] == [p for p in behavior.PROFILE_IDS if p != "completion"]
    monkeypatch.setattr(behavior, "DEFAULT_PROFILES", tuple(fixed))
    assert service.get()["values"]["behavior.profiles"] == fixed
    assert service.get()["values"]["behavior.exclude"] == ["completion"]
