"""Lifecycle of the Codex skill that carries the saved delegation request."""

import json
from pathlib import Path
from zipfile import ZipFile

import pytest
import yaml

from taplctl import install, uninstall, updater


SKILL = Path(".agents/skills/tapl-subagents/SKILL.md")


def action(result):
    return next(item["action"] for item in result["files"] if Path(item["path"]).name == "SKILL.md")


@pytest.mark.parametrize("scope", ["user", "repo"])
def test_install_refresh_and_remove_only_the_managed_skill(tmp_path, monkeypatch, scope):
    home, repo = tmp_path / "home", tmp_path / "workspace"
    root = home if scope == "user" else repo
    root.mkdir()
    if scope == "user":
        options = {"codex_home": home / "custom-codex"}
        add, remove = install.install_user, uninstall.uninstall_user
    else:
        options = {"repo": repo}
        add, remove = install.install_repo, uninstall.uninstall_repo
    path = root / SKILL
    agents = root / "AGENTS.md"
    agents.write_bytes(b"# User instructions\r\n")
    assert action(add(**options, dry_run=True)) == "would_created"
    assert not (root / ".agents").exists()
    assert action(add(**options)) == "created"
    text = path.read_text(encoding="utf-8")
    _, header, body = text.split("---", 2)
    assert yaml.safe_load(header)["name"] == path.parent.name
    assert "subagents.setup_complete" in body and "subagents.enabled" in body
    assert "tapl_get_next" in body and "tapl_configure_subagents" in body
    assert "delegate eligible work to subagents" in " ".join(body.split())
    assert "execution approval" in body
    assert action(add(**options)) == "unchanged"
    updated = text + "\nUpdated guidance.\n"
    monkeypatch.setattr(install, "subagent_skill_text", lambda: updated)
    assert action(install.auto_install_if_needed(start=repo, home=home)[0]) == "updated"
    assert path.read_text(encoding="utf-8") == updated
    assert install.auto_install_if_needed(start=repo, home=home) == []
    assert action(remove(**options, dry_run=True)) == "would_removed"
    assert path.exists()
    assert action(remove(**options)) == "removed"
    assert not path.parent.exists()
    assert agents.read_bytes() == b"# User instructions\r\n"


@pytest.mark.parametrize("existing", [True, False])
def test_custom_skill_survives_install_force_refresh_and_uninstall(tmp_path, existing):
    path = tmp_path / SKILL
    if existing:
        path.parent.mkdir(parents=True)
    else:
        install.install_repo(repo=tmp_path)
    path.write_bytes(b"custom skill")
    (tmp_path / ".tapl").mkdir(exist_ok=True)
    (tmp_path / ".tapl/version").write_text("0.0.0\n")
    if existing:
        # Existing TAPL installations may predate skill management.
        install.install_repo(repo=tmp_path, tapl_config_policy="merge")
    else:
        refreshed = install.auto_install_if_needed(start=tmp_path, home=tmp_path / "home")
        assert action(refreshed[0]) == "preserved_unmanaged"
    assert path.read_bytes() == b"custom skill"
    assert action(install.install_repo(repo=tmp_path, force=True)) == "preserved_unmanaged"
    assert not install.repo_scope_needs_install(tmp_path)
    assert action(uninstall.uninstall_repo(repo=tmp_path)) == "preserved_unmanaged"
    assert path.read_bytes() == b"custom skill"
    assert not (tmp_path / "AGENTS.md").exists()


@pytest.mark.parametrize("relative", [".agents", ".agents/skills", str(SKILL.parent), str(SKILL)])
def test_linked_skills_are_never_modified(tmp_path, relative):
    repo = tmp_path / "repo"
    node = repo / relative
    node.parent.mkdir(parents=True)
    other = tmp_path / "other"
    directory = Path(relative) != SKILL
    if directory:
        other.mkdir()
    else:
        other.write_bytes(b"other")
    try:
        node.symlink_to(other, target_is_directory=directory)
    except OSError:
        pytest.skip("symlink creation unavailable")
    assert action(install.install_repo(repo=repo)) == "preserved_unmanaged"
    assert action(uninstall.uninstall_repo(repo=repo)) == "preserved_unmanaged"
    assert node.is_symlink()
    if directory:
        assert not list(other.iterdir())
    else:
        assert other.read_bytes() == b"other"


def test_pre_skill_install_is_upgraded_without_changing_preferences(tmp_path):
    install.install_repo(repo=tmp_path)
    path = tmp_path / SKILL
    path.unlink()
    config = tmp_path / ".tapl/config.toml"
    before = b'[subagents.models]\nfixture = ["high"]\n'
    config.write_bytes(before)
    marker = tmp_path / install.INSTALL_STATE_RELATIVE
    state = json.loads(marker.read_text())
    del state["subagent_skill_sha256"]
    marker.write_text(json.dumps(state))
    result = install.auto_install_if_needed(start=tmp_path, home=tmp_path / "home")
    assert action(result[0]) == "created"
    assert path.is_file()
    assert config.read_bytes() == before
    assert not (tmp_path / "AGENTS.md").exists()


def test_upgrade_only_refreshes_unmodified_connected_scopes(tmp_path, monkeypatch):
    repo, home = tmp_path / "repo", Path.home()
    repo.mkdir()
    monkeypatch.chdir(repo)
    wheel = tmp_path / "new.whl"
    text = install.subagent_skill_text() + "\nUpgrade fixture.\n"
    with ZipFile(wheel, "w") as package:
        package.writestr("taplctl/_skills/tapl-subagents/SKILL.md", text)
    assert updater._refresh_codex_skill(wheel, "4.0.0") is None
    assert not (repo / ".agents").exists() and not (home / ".agents").exists()
    install.install_user()
    install.install_repo(repo=repo)
    (home / SKILL).write_text("custom")
    assert updater._refresh_codex_skill(wheel, "4.0.0") is None
    assert (home / SKILL).read_text() == "custom"
    assert (repo / SKILL).read_text() == text
    uninstall.uninstall_repo(repo=repo)
    assert not (repo / SKILL).exists()


def test_failed_user_skill_refresh_does_not_prevent_repository_upgrade(tmp_path, monkeypatch):
    install.install_user()
    install.install_repo(repo=tmp_path)
    monkeypatch.chdir(tmp_path)
    old = (Path.home() / SKILL).read_bytes()
    wheel = tmp_path / "new.whl"
    text = install.subagent_skill_text() + "\nUpgrade fixture.\n"
    with ZipFile(wheel, "w") as package:
        package.writestr("taplctl/_skills/tapl-subagents/SKILL.md", text)
    write = install.config_editor._atomic_write

    def fail_user_skill(path, content):
        if path == Path.home() / SKILL:
            raise OSError("fixture failure")
        write(path, content)

    monkeypatch.setattr(install.config_editor, "_atomic_write", fail_user_skill)
    assert "Could not update" in updater._refresh_codex_skill(wheel, "4.0.0")
    assert (Path.home() / SKILL).read_bytes() == old
    assert (tmp_path / SKILL).read_text() == text
    monkeypatch.setattr(install.config_editor, "_atomic_write", write)
    monkeypatch.setattr(install, "subagent_skill_text", lambda: text)
    monkeypatch.setattr(install, "__version__", "4.0.0")
    install.auto_install_if_needed()
    assert (Path.home() / SKILL).read_text() == text
    assert (tmp_path / SKILL).read_text() == text


def test_claude_does_not_manage_codex_skill(tmp_path):
    install.install_repo(repo=tmp_path, client="claude-code")
    assert not (tmp_path / SKILL).exists()
    install.install_repo(repo=tmp_path)
    uninstall.uninstall_repo(repo=tmp_path, client="claude-code")
    assert (tmp_path / SKILL).read_text(encoding="utf-8") == install.subagent_skill_text()
