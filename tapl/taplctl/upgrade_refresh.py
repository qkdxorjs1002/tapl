"""Refresh existing client launchers using the newly activated standalone wheel."""

from __future__ import annotations

from pathlib import Path
import subprocess
import tomllib

from . import claude_install, db, install, updater
from .clients import CLIENTS, client_scope


def _registered_mcp(root: Path, scope: str, client: str) -> Path | None:
    """Look only at explicitly connected scopes. Never refresh through linked configuration."""
    claude = client == "claude-code"
    integration = claude_install if claude else install
    marker = root / integration.VERSION_RELATIVE
    if not marker.is_file() or (scope == "repo" and not db.discover_db_paths(root)):
        return None
    if claude:
        directory = root / ".claude"
        config = root / (".claude.json" if scope == "user" else ".mcp.json")
        managed = (directory / "settings.json",)
    else:
        directory = root / ".codex"
        config = directory / "config.toml"
        managed = (directory / "hooks.json", directory / "agents")
    paths = (root, root / ".tapl", directory, marker, config, root / integration.INSTALL_STATE_RELATIVE,
             root / ".tapl/config.toml", *managed)
    if any(install.linked_path(p) for p in paths):
        raise ValueError("Cannot refresh a linked TAPL client configuration.")
    if not config.is_file():
        return None
    if claude:
        servers = install.read_json(config).get("mcpServers")
    else:
        servers = tomllib.loads(config.read_text(encoding="utf-8")).get("mcp_servers")
    server = servers.get("tapl") if isinstance(servers, dict) else None
    command = server.get("command") if isinstance(server, dict) else None
    return Path(command) if isinstance(command, str) and command else None


def _owned(active: updater._Installation, path: Path, expected: Path) -> bool:
    # Older Linux entries can incorrectly point beside the public taplctl symlink.
    if active.method == "curl-sh" and path == active.bin_dir / "tapl-mcp" and not path.exists():
        return True
    return (
        path.name == expected.name and path.parent.name == expected.parent.name
        and path.parent.parent.parent == active.versions_dir
        and ".." not in path.parts
    )


def refresh_connected(active: updater._Installation) -> None:
    """Apply the normal opt-in, version, hook-mode and merge rules independently per scope."""
    home, workspace = Path.home(), Path.cwd()
    expected = Path(install.sibling_tapl_command(str(active.command), "tapl-mcp"))
    failed = []
    for client in CLIENTS:
        for scope, root in (("user", home), ("repo", workspace)):
            if scope == "repo" and workspace == home:
                continue
            try:
                registered = _registered_mcp(root, scope, client)
                if registered is None or not _owned(active, registered, expected):
                    continue
                with client_scope(client):
                    results = install.auto_install_if_needed(
                        client=client, scopes=(scope,), taplctl_command=str(active.command),
                        launcher_changed=registered != expected,
                    )
                if any(not result["ok"] for result in results):
                    failed.append(f"{client}/{scope}")
            except (ValueError, OSError, RuntimeError):
                failed.append(f"{client}/{scope}")
    if failed:
        raise ValueError("Check TAPL configuration and launcher paths for " + ", ".join(failed))


def refresh_after_activation(python: Path) -> str | None:
    """The updating process still imports the old wheel. Never undo a successful activation."""
    try:
        subprocess.run(
            [str(python), "-I", "-m", "taplctl.upgrade_refresh"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=60, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return "Client refresh was incomplete. Run taplctl doctor in the connected workspace before restarting."
    return None


if __name__ == "__main__":
    installation = updater.active_installation()
    if installation is None:
        raise SystemExit(1)
    refresh_connected(installation)
