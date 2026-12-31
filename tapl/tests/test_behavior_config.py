from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
import tomllib
from unittest import mock

import pytest

from taplctl import behavior, clients, config, config_editor, install, settings


SELECTIONS = ((), ("verification",), ("communication", "completion"), behavior.DEFAULT_PROFILES)


def test_missing_profiles_default_without_creating_config(tmp_path: Path) -> None:
    path = tmp_path / "missing.toml"
    loaded = config.load(path)
    assert loaded.behavior.profiles == behavior.DEFAULT_PROFILES == (
        "intent-continuity", "clarification", "verification", "recovery", "monitoring", "ouroboros",
    )
    assert len(behavior.PROFILE_IDS) == 10
    assert loaded.behavior.delivery == "adaptive"
    assert loaded.as_dict()["behavior"] == {"profiles": list(behavior.DEFAULT_PROFILES), "delivery": "adaptive"}
    assert config.BehaviorConfig().profiles == behavior.DEFAULT_PROFILES
    assert not path.exists()
    with pytest.raises(FrozenInstanceError):
        loaded.behavior.profiles = ()


def test_load_tracks_workspace_independently_of_config_location(tmp_path: Path, monkeypatch) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    home = tmp_path / "home"
    path = config.user_config_path(home)
    path.parent.mkdir(parents=True)
    path.write_text('[behavior]\ndelivery = "full"\n')
    monkeypatch.chdir(tmp_path)
    loaded = config.load(start=Path("workspace"), home=home)
    assert loaded.path == str(path)
    assert loaded.workspace_root == workspace.resolve()
    assert loaded.behavior.delivery == "full"
    assert "workspace_root" not in loaded.as_dict()
    explicit = config.load(path)
    assert explicit.workspace_root == tmp_path.resolve()
    assert explicit == loaded
    assert config.from_mapping({}, path=path).workspace_root is None


@pytest.mark.parametrize("client", ("codex", "claude-code"))
@pytest.mark.parametrize("selection", ('profile = "off"', 'profiles = ["verification"]'))
def test_delivery_roundtrip_preserves_profile_selection(tmp_path: Path, client: str, selection: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f'[behavior]\n{selection} # keep\n')
    profiles = config.load(path).behavior.profiles
    with clients.client_scope(client):
        assert config_editor.set_value(path, "behavior.delivery", "full").value == "full"
        assert config.load(path).behavior == config.BehaviorConfig(profiles, "full")
        assert not config_editor.set_value(path, "behavior.delivery", '"full"').changed
        assert config_editor.set_value(path, "behavior.delivery", "adaptive").changed
        assert config.load(path).behavior.delivery == "adaptive"
        assert config_editor.unset_value(path, "behavior.delivery").changed
        assert config.load(path).behavior == config.BehaviorConfig(profiles, "adaptive")
    assert f"{selection} # keep" in path.read_text()
    assert "delivery" not in tomllib.loads(path.read_text())["behavior"]


@pytest.mark.parametrize("value", ("", "summary", "off", False, 0, [], {}, None))
def test_invalid_delivery_rejected_in_config_and_constructor(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError, match=r"behavior\.delivery"):
        config.from_mapping({"behavior": {"delivery": value}}, path=tmp_path / "config.toml")
    with pytest.raises(ValueError, match=r"behavior\.delivery"):
        config.BehaviorConfig(delivery=value)


@pytest.mark.parametrize("selection", SELECTIONS)
@pytest.mark.parametrize("client", ("codex", "claude-code"))
def test_profiles_read_write_and_unset_roundtrip(tmp_path: Path, selection: tuple[str, ...], client: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text('# user settings\n[user]\nkeep = true\n[clients.claude-code]\ncustom = "keep"\n')
    expected = list(behavior.normalize_profiles(selection))
    raw = config_editor._render_value(list(selection))
    with clients.client_scope(client):
        result = config_editor.set_value(path, "behavior.profiles", raw)
        assert result.value == expected
        assert list(config.load(path).behavior.profiles) == expected
        assert config.load(path).as_dict()["behavior"] == {"profiles": expected, "delivery": "adaptive"}
        assert config.parse_editable_value("behavior.profiles", raw) == expected
        assert config_editor.set_value(path, "behavior.profiles", raw).changed is False
        assert config_editor.unset_value(path, "behavior.profiles").changed is True
        assert config.load(path).behavior.profiles == behavior.DEFAULT_PROFILES
    rendered = path.read_text()
    assert "# user settings" in rendered
    data = tomllib.loads(rendered)
    assert data["user"] == {"keep": True}
    assert data["clients"]["claude-code"] == {"custom": "keep"}


@pytest.mark.parametrize("value", ("combined", "verification", False, 0, {}, None, ["unknown"],
                                   ["completion", "completion"], ["completion", 1]))
def test_invalid_profiles_rejected_in_config_and_constructor(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError, match=r"behavior\.profiles"):
        config.from_mapping({"behavior": {"profiles": value}}, path=tmp_path / "config.toml")
    with pytest.raises(ValueError, match=r"behavior\.profiles"):
        config.BehaviorConfig(profiles=value)


@pytest.mark.parametrize("raw", ('"combined"', '"verification"', 'false', '0', '{}',
                                 '["unknown"]', '["completion", "completion"]', '[1]'))
def test_invalid_profiles_edits_leave_original_unchanged(tmp_path: Path, raw: str) -> None:
    path = tmp_path / "config.toml"
    original = '[behavior]\nprofiles = [] # intentional\n'
    path.write_text(original)
    with pytest.raises(ValueError):
        config_editor.set_value(path, "behavior.profiles", raw)
    assert path.read_text() == original


@pytest.mark.parametrize("profile", behavior.LEGACY_PROFILES)
def test_legacy_read_is_pure_and_set_migrates_to_profiles(tmp_path: Path, profile: str) -> None:
    path = tmp_path / "config.toml"
    original = f'[behavior]\nprofile = "{profile}" # legacy choice\ncustom = "keep"\n'
    path.write_text(original)
    expected = behavior.legacy_profiles(profile)
    assert config.load(path).behavior.profiles == expected
    assert path.read_text() == original
    result = config_editor.set_value(path, "behavior.profile", profile)
    assert result.value == list(expected)
    assert tomllib.loads(path.read_text())["behavior"] == {"profiles": list(expected), "custom": "keep"}
    assert "# legacy choice" in path.read_text()
    assert config_editor.set_value(path, "behavior.profile", profile).changed is False
    assert config_editor.unset_value(path, "behavior.profile").changed is True
    assert config.load(path).behavior.profiles == behavior.DEFAULT_PROFILES


@pytest.mark.parametrize("value", ("unknown", "COMBINED", "claude_code", "", False, 0, [], {}))
def test_invalid_legacy_input_is_rejected(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError, match=r"behavior\.profile"):
        config.from_mapping({"behavior": {"profile": value}}, path=tmp_path / "config.toml")


@pytest.mark.parametrize("original", (
    'behavior = { profile = "off", custom = "keep" } # inline\n',
    'behavior.profile = "off" # dotted\nbehavior.custom = "keep"\n',
    '[behavior]\nprofile = "off" # table\ncustom = "keep"\n',
))
def test_canonical_save_migrates_legacy_preserving_comments_and_unrelated_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original: str,
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(original + '\n[clients.claude-code]\ncustom = "host setting"\n')
    monkeypatch.setattr(settings.auto_reindex, "schedule", lambda *args, **kwargs: None)
    service = settings.SettingsService(tmp_path, config_path=path)
    first = service.get()
    assert path.read_text().startswith(original)
    field = next(item for item in first["fields"] if item["key"] == "behavior.profiles")
    assert field["section"] == "behavior"
    assert field["type"] == "multi-select"
    assert field["allowed"] == list(behavior.PROFILE_IDS)
    assert "behavior.profile" not in {item["key"] for item in first["fields"]}
    assert first["values"]["behavior.profiles"] == []
    assert first["defaults"]["behavior.profiles"] == list(behavior.DEFAULT_PROFILES)
    assert "behavior.profiles" in first["overrides"]
    migrated = service.save({"behavior.profiles": []}, first["revision"])
    assert migrated["changed"] is True
    assert tomllib.loads(path.read_text())["behavior"] == {"profiles": [], "custom": "keep"}
    assert "# " in path.read_text()
    current = migrated["settings"]
    assert service.save({"behavior.profiles": []}, current["revision"])["changed"] is False
    for selection in SELECTIONS:
        result = service.save({"behavior.profiles": list(selection)}, current["revision"])
        current = result["settings"]
        assert current["values"]["behavior.profiles"] == list(behavior.normalize_profiles(selection))
        assert config.load(path).behavior.profiles == behavior.normalize_profiles(selection)
    reset = service.save({}, current["revision"], reset_all=True)["settings"]
    assert reset["values"]["behavior.profiles"] == list(behavior.DEFAULT_PROFILES)
    assert "behavior.profiles" not in reset["overrides"]
    data = tomllib.loads(path.read_text())
    assert data["behavior"] == {"custom": "keep"}
    assert data["clients"]["claude-code"] == {"custom": "host setting"}


@pytest.mark.parametrize("key", ("behavior.profiles", "behavior.profile"))
def test_unset_removes_legacy_alias_and_restores_current_default(tmp_path: Path, key: str) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[behavior]\nprofile = "off" # disable\ncustom = 1\n')
    assert config_editor.unset_value(path, key).changed
    assert config.load(path).behavior.profiles == behavior.DEFAULT_PROFILES
    assert tomllib.loads(path.read_text())["behavior"] == {"custom": 1}
    assert "# disable" in path.read_text()


def test_settings_reset_removes_legacy_alias_without_migrating_first(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[behavior]\nprofile = "off" # disable\ncustom = 1\n')
    monkeypatch.setattr(settings.auto_reindex, "schedule", lambda *args, **kwargs: None)
    service = settings.SettingsService(tmp_path, config_path=path)
    reset = service.save({}, service.get()["revision"], reset_all=True)["settings"]
    assert reset["values"]["behavior.profiles"] == list(behavior.DEFAULT_PROFILES)
    assert "behavior.profiles" not in reset["overrides"]
    assert tomllib.loads(path.read_text())["behavior"] == {"custom": 1}


def test_saving_unrelated_setting_leaves_legacy_key_in_place(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "config.toml"
    path.write_text('[behavior]\nprofile = "combined" # legacy\n')
    monkeypatch.setattr(settings.auto_reindex, "schedule", lambda *args, **kwargs: None)
    service = settings.SettingsService(tmp_path, config_path=path)
    service.save({"search.max_results": 24}, service.get()["revision"])
    assert tomllib.loads(path.read_text())["behavior"] == {"profile": "combined"}


def test_both_keys_are_ambiguous_without_any_read_side_effects(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    original = '[behavior]\nprofile = "off"\nprofiles = []\n'
    path.write_text(original)
    with pytest.raises(ValueError, match="cannot both"):
        config.load(path)
    with pytest.raises(ValueError, match="cannot both"):
        settings.SettingsService(tmp_path, config_path=path).get()
    assert path.read_text() == original


def test_migration_write_failure_is_atomic(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "config.toml"
    original = '[behavior]\nprofile = "off" # preserve\n'
    path.write_text(original)
    monkeypatch.setattr(settings.auto_reindex, "schedule", lambda *args, **kwargs: None)
    service = settings.SettingsService(tmp_path, config_path=path)
    revision = service.get()["revision"]
    with mock.patch("taplctl.config_editor.os.replace", side_effect=OSError("write failed")):
        with pytest.raises(OSError):
            config_editor.set_value(path, "behavior.profiles", '["completion"]')
        assert path.read_text() == original
        with pytest.raises(OSError):
            service.save({"behavior.profiles": []}, revision)
    assert path.read_text() == original
    assert list(tmp_path.iterdir()) == [path]


def test_install_merge_preserves_legacy_and_explicit_empty_selections(tmp_path: Path) -> None:
    for selection in ('profile = "off"', 'profile = "combined"', 'profiles = []'):
        path = tmp_path / "config.toml"
        path.write_text(f'[behavior]\n{selection} # explicit\n')
        install.merge_tapl_config(path, install.default_config_text(), dry_run=False)
        assert selection in path.read_text()
        assert "# explicit" in path.read_text()
        expected = () if selection != 'profile = "combined"' else behavior.legacy_profiles("combined")
        assert config.load(path).behavior.profiles == expected
