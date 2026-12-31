"""Only an activated, owned standalone installation may rebind connected clients."""

import json
import os
import stat
from pathlib import Path
import subprocess
import sys
import tomllib
from types import SimpleNamespace
from unittest import mock

import pytest

from taplctl import claude_install, cli, db, install, updater, upgrade_refresh


@pytest.fixture
def roots(tmp_path, monkeypatch):
    home, repo = tmp_path / "home", tmp_path / "workspace"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(repo)
    return home, repo


def managed(root, windows=False):
    versions = root / "standalone install" / "versions"
    scripts, exe = ("Scripts", "taplctl.exe") if windows else ("bin", "taplctl")
    return SimpleNamespace(
        versions_dir=versions, command=versions / "new" / scripts / exe,
        bin_dir=root / "public", method="powershell" if windows else "curl-sh",
    )


def client_command(root, scope, client):
    if client == "codex":
        return tomllib.loads((root / ".codex/config.toml").read_text())["mcp_servers"]["tapl"]["command"]
    config = root / (".claude.json" if scope == "user" else ".mcp.json")
    return json.loads(config.read_text())["mcpServers"]["tapl"]["command"]


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("reinstall", [False, True])
def test_doctor_retargets_active_standalone_clients_and_keeps_local_preferences(roots, monkeypatch, windows, reinstall):
    home, repo = roots
    active = managed(home, windows)
    old = active.versions_dir / "old" / active.command.parent.name / active.command.name
    monkeypatch.setattr(install, "WINDOWS", windows)
    monkeypatch.setattr(updater, "active_installation", lambda: active)
    assert install.resolved_taplctl_command(None) == str(active.command)
    assert install.resolved_taplctl_command("my-taplctl") == "my-taplctl"
    expected = install.sibling_tapl_command(str(active.command), "tapl-mcp")
    for scope, root in (("user", home), ("repo", repo)):
        connect = install.install_user if scope == "user" else install.install_repo
        for client in ("codex", "claude-code"):
            connect(client=client, taplctl_command=str(old), mode="enforce", tapl_config_policy="merge")
        if not reinstall:
            (root / install.VERSION_RELATIVE).write_text("3.7.0\n")
            (root / claude_install.VERSION_RELATIVE).write_text("3.7.0\n")
        (root / ".tapl/config.toml").write_text('[search]\nmax_results = 7\n')
    skill = repo / install.SUBAGENT_SKILL_RELATIVE
    skill.write_text("User-authored skill")
    database = db.local_db_path(repo)
    assert database and database.is_file()
    cli.auto_install_before_handler(cli.build_parser().parse_args(["doctor"]))
    for scope, root in (("user", home), ("repo", repo)):
        for client in ("codex", "claude-code"):
            assert client_command(root, scope, client) == expected
        assert install.installed_hook_mode(root / ".codex/hooks.json", "observe") == "enforce"
        assert claude_install._installed_mode(root / ".claude/settings.json", "observe") == "enforce"
        assert tomllib.loads((root / ".tapl/config.toml").read_text())["search"]["max_results"] == 7
    assert db.local_db_path(repo) == database
    assert skill.read_text() == "User-authored skill"
    with mock.patch.object(install, "install_user") as user, mock.patch.object(install, "install_repo") as local:
        upgrade_refresh.refresh_connected(active)
        user.assert_not_called()
        local.assert_not_called()


@pytest.mark.parametrize("case", ["disconnected", "other-tree", "custom", "missing-db", "linked"])
def test_refresh_skips_unowned_connections(roots, case):
    home, repo = roots
    active = managed(home)
    old = active.versions_dir / "old/bin/taplctl"
    if case == "other-tree":
        old = managed(repo).command
    elif case == "custom":
        old = home / "custom/bin/taplctl"
    install.install_repo(taplctl_command=str(old))
    marker = repo / install.VERSION_RELATIVE
    marker.write_text("3.7.0\n")
    if case == "disconnected":
        marker.unlink()
    if case == "missing-db":
        db.local_db_path(repo).unlink()
    if case == "linked":
        target = repo / ".codex/config.toml"
        target.rename(repo / "owned-by-user.toml")
        try:
            target.symlink_to(repo / "owned-by-user.toml")
        except OSError:
            pytest.skip("No symlinks on this system")
    before = client_command(repo, "repo", "codex")
    if case == "linked":
        with pytest.raises(ValueError, match="codex/repo"):
            upgrade_refresh.refresh_connected(active)
    else:
        upgrade_refresh.refresh_connected(active)
    assert client_command(repo, "repo", "codex") == before
    assert not (home / install.VERSION_RELATIVE).exists()
    assert not (repo / claude_install.VERSION_RELATIVE).exists()
    if case == "disconnected":
        assert not marker.exists()
    else:
        assert marker.read_text().strip() == "3.7.0"


def test_refresh_repairs_unusable_public_sibling_path(roots):
    home, repo = roots
    active = managed(home)
    install.install_repo(taplctl_command=str(active.bin_dir / "taplctl"))
    (repo / install.VERSION_RELATIVE).write_text("3.7.0\n")
    upgrade_refresh.refresh_connected(active)
    assert client_command(repo, "repo", "codex") == str(active.command.with_name("tapl-mcp"))


def test_activation_launches_isolated_new_interpreter_and_reports_failure_without_rollback():
    python = Path(sys.executable)
    with mock.patch.object(subprocess, "run") as run:
        assert upgrade_refresh.refresh_after_activation(python) is None
        assert run.call_args.args[0] == [str(python), "-I", "-m", "taplctl.upgrade_refresh"]
        assert run.call_args.kwargs["check"]
        run.side_effect = subprocess.TimeoutExpired(["private-path"], 60)
        warning = upgrade_refresh.refresh_after_activation(python)
        assert "taplctl doctor" in warning and "private-path" not in warning


@pytest.mark.parametrize("windows", [False, True])
def test_cli_upgrade_refresh_only_after_activation_and_preserves_warnings(roots, monkeypatch, capsys, windows):
    home, _ = roots
    active = managed(home, windows)
    launcher = active.bin_dir / ("taplctl.cmd" if windows else "taplctl")
    payload = dict(ok=True, updated=False, executable=str(launcher),
                   venv=str(active.command.parent.parent), warning="Search setup skipped.")
    monkeypatch.setattr(updater, "update_installation", lambda: dict(payload))
    with mock.patch.object(upgrade_refresh, "refresh_after_activation", return_value="Check clients.") as refresh, \
         mock.patch.object(cli.auto_reindex, "schedule", return_value=None):
        assert cli.main(["upgrade", "--json"]) == 0
        refresh.assert_not_called()
        capsys.readouterr()
        payload["updated"] = True
        assert cli.main(["upgrade", "--json"]) == 0
        refresh.assert_called_once_with(active.command.with_name("python.exe" if windows else "python"))
        result = json.loads(capsys.readouterr().out)
        assert result["updated"] and result["warning"] == "Search setup skipped. Check clients."


def test_skill_and_client_refresh_detect_windows_reparse_points():
    target = mock.Mock()
    target.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFDIR,
                                                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
    assert install.linked_path(target)


@pytest.mark.skipif(os.name != "nt", reason="Requires native Windows directory junctions")
def test_doctor_refuses_linked_windows_client_directory(roots):
    home, repo = roots
    active = managed(home, windows=True)
    old = active.versions_dir / "old/Scripts/taplctl.exe"
    install.install_repo(taplctl_command=str(old))
    origin = repo / ".codex"
    external = home / "external"
    origin.rename(external)
    before = (external / "config.toml").read_bytes()
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(origin), str(external)],
                   check=True, capture_output=True)
    try:
        with pytest.raises(ValueError, match="codex/repo"):
            upgrade_refresh.refresh_connected(active)
        assert (external / "config.toml").read_bytes() == before
    finally:
        origin.rmdir()
