"""Self-contained checks for a source tree or a clean distribution install."""

from pathlib import Path
import tomllib

import pytest

from taplctl import __version__, cli, install
from taplctl.mcp_server import create_server
from taplctl.settings import SettingsService


def test_cli_and_mcp(tmp_path: Path, capsys) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(["--version"])
    assert result.value.code == 0
    assert capsys.readouterr().out.strip() == f"taplctl {__version__}"
    assert create_server(workspace_root=tmp_path) is not None


def test_resources_and_settings(tmp_path: Path) -> None:
    assert "name: tapl-subagents" in install.subagent_skill_text()
    assert install.template_text(".codex", "hooks.json")
    assert install.template_text(".claude", "settings.json")
    template = install.template_text(".tapl", "config.toml")
    assert template and not tomllib.loads(template)
    assert (Path(install.__file__).parent / "_viewer/assets/index.js").stat().st_size > 0
    service = SettingsService(tmp_path, config_path=tmp_path / "config.toml")
    document = service.get()
    count = document["values"]["search.max_results"] + 1
    assert service.save({"search.max_results": count}, document["revision"])["changed"]
    assert service.get()["values"]["search.max_results"] == count


def test_packaged_behavior_variants(tmp_path: Path, monkeypatch) -> None:
    from taplctl import behavior, behavior_runtime, config

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    preferences = workspace / ".tapl/behavior.toml"
    preferences.parent.mkdir()
    preferences.write_text('active="local"\n[profiles.local]\ninstructions="pending_review"')
    settings = config.load(start=workspace)
    short, public = behavior_runtime.render(settings, {"workflow_mode": "fast", "work_type": "answer"})
    assert public["custom"]["repository"] == "unapproved"
    assert short.profiles == behavior.DEFAULT_PROFILES and not short.expanded
    assert "pending_review" not in short.text
    assert 0 < len(short.text) < len(behavior.instructions())
