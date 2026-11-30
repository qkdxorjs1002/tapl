from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path
import tomllib

import pytest

from taplctl import behavior, clients, config, config_editor, settings


def test_missing_profile_defaults_without_creating_config(tmp_path: Path) -> None:
    path = tmp_path / "missing.toml"
    loaded = config.load(path)
    assert loaded.behavior.profile == "combined"
    assert loaded.as_dict()["behavior"] == {"profile": "combined"}
    assert config.BehaviorConfig().profile == behavior.DEFAULT_PROFILE
    assert not path.exists()
    with pytest.raises(FrozenInstanceError):
        loaded.behavior.profile = "off"


@pytest.mark.parametrize("profile", behavior.PROFILES)
@pytest.mark.parametrize("client", ("codex", "claude-code"))
def test_profile_read_write_and_unset_roundtrip(tmp_path: Path, profile: str, client: str) -> None:
    path = tmp_path / "config.toml"
    original = '# user settings\n[user]\nkeep = true\n[clients.claude-code]\ncustom = "keep"\n'
    path.write_text(original)
    with clients.client_scope(client):
        result = config_editor.set_value(path, "behavior.profile", profile)
        assert result.value == profile
        assert config.load(path).behavior.profile == profile
        assert config.load(path).as_dict()["behavior"] == {"profile": profile}
        assert config.parse_editable_value("behavior.profile", f'"{profile}"') == profile
        assert config_editor.set_value(path, "behavior.profile", profile).changed is False
        assert config_editor.unset_value(path, "behavior.profile").changed is True
        assert config.load(path).behavior.profile == "combined"
    rendered = path.read_text()
    assert "# user settings" in rendered
    data = tomllib.loads(rendered)
    assert data["user"] == {"keep": True}
    assert data["clients"]["claude-code"] == {"custom": "keep"}


@pytest.mark.parametrize("value", ("unknown", "COMBINED", "claude_code", "", False, 0, [], {}))
def test_invalid_profiles_rejected_in_config_and_constructor(tmp_path: Path, value: object) -> None:
    with pytest.raises(ValueError, match=r"behavior\.profile"):
        config.from_mapping({"behavior": {"profile": value}}, path=tmp_path / "config.toml")
    with pytest.raises(ValueError, match=r"behavior\.profile"):
        config.BehaviorConfig(profile=value)


@pytest.mark.parametrize("raw", ('"unknown"', '"COMBINED"', '"claude_code"', '""', "false", "0", "[]", "{}"))
def test_invalid_profile_edits_leave_original_unchanged(tmp_path: Path, raw: str) -> None:
    path = tmp_path / "config.toml"
    original = '[behavior]\nprofile = "off" # intentional\n'
    path.write_text(original)
    with pytest.raises(ValueError):
        config_editor.set_value(path, "behavior.profile", raw)
    assert path.read_text() == original


@pytest.mark.parametrize("original", (
    'behavior = { profile = "off", custom = "keep" } # inline\n',
    'behavior.profile = "off" # dotted\nbehavior.custom = "keep"\n',
    '[behavior]\nprofile = "off" # table\ncustom = "keep"\n',
))
def test_settings_profile_selection_reset_and_unrelated_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, original: str,
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(original + '\n[clients.claude-code]\ncustom = "host setting"\n')
    monkeypatch.setattr(settings.auto_reindex, "schedule", lambda *args, **kwargs: None)
    service = settings.SettingsService(tmp_path, config_path=path)
    first = service.get()
    field = next(item for item in first["fields"] if item["key"] == "behavior.profile")
    assert field["section"] == "behavior"
    assert field["type"] == "select"
    assert field["allowed"] == ["combined", "codex61", "claude-code", "off"]
    assert first["values"]["behavior.profile"] == "off"
    assert first["defaults"]["behavior.profile"] == "combined"
    assert "behavior.profile" in first["overrides"]
    unchanged = service.save(first["values"], first["revision"])
    assert unchanged["changed"] is False
    assert config.load(path).behavior.profile == "off"
    current = first
    for profile in behavior.PROFILES:
        result = service.save({"behavior.profile": profile}, current["revision"])
        current = result["settings"]
        assert current["values"]["behavior.profile"] == profile
        assert config.load(path).behavior.profile == profile
    before = path.read_bytes()
    for invalid in ("unknown", "COMBINED", "claude_code", False, None):
        with pytest.raises(ValueError):
            service.save({"behavior.profile": invalid}, current["revision"])
        assert path.read_bytes() == before
    reset = service.save({}, current["revision"], reset_all=True)["settings"]
    assert reset["values"]["behavior.profile"] == "combined"
    assert "behavior.profile" not in reset["overrides"]
    data = tomllib.loads(path.read_text())
    assert data["behavior"] == {"custom": "keep"}
    assert data["clients"]["claude-code"] == {"custom": "host setting"}
    assert "# " in path.read_text()
