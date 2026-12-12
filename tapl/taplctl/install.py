"""Install tapl workflow hooks and repo-local state."""

from __future__ import annotations

import copy
from contextlib import nullcontext
import hashlib
import json
import re
import shlex
import shutil
import sys
import tomllib
from datetime import date, datetime, time
from importlib import resources
from pathlib import Path
from typing import Any

from . import __version__, config, config_editor, db
from .config_lock import config_write_lock
from .command_runtime import windows_hook_command, windows_hook_tokens


DEFAULT_HOOK_MODE = "observe"
VERSION_RELATIVE = Path(".tapl") / "version"
INSTALL_STATE_RELATIVE = Path(".tapl") / "install-state.json"
# Bump when migration behavior changes without a template change.
INSTALL_MIGRATION_REVISION = 2
WINDOWS = sys.platform == "win32"
TAPL_CONFIG_POLICY_PROMPT = "prompt"
TAPL_CONFIG_POLICY_OVERWRITE = "overwrite"
TAPL_CONFIG_POLICY_MERGE = "merge"
TAPL_CONFIG_POLICIES = (
    TAPL_CONFIG_POLICY_PROMPT,
    TAPL_CONFIG_POLICY_OVERWRITE,
    TAPL_CONFIG_POLICY_MERGE,
)
HOOK_EVENTS: tuple[dict[str, str | None], ...] = (
    {"event": "SessionStart", "matcher": "^compact$"},
    {"event": "UserPromptSubmit", "matcher": None},
    {"event": "PreToolUse", "matcher": "Bash|apply_patch|Edit|Write|MultiEdit"},
    {"event": "PermissionRequest", "matcher": "Bash|apply_patch|Edit|Write|MultiEdit"},
    {"event": "PostToolUse", "matcher": "Bash|apply_patch|Edit|Write|MultiEdit|web\\.run|WebSearch|WebFetch|Browser"},
    {"event": "PostCompact", "matcher": None},
    {"event": "Stop", "matcher": None},
)
CODEX_STATIC_TEMPLATE_FILES: tuple[Path, ...] = (
    Path("config.toml"),
)
DEPRECATED_CODEX_TEMPLATE_FILES: tuple[Path, ...] = (
    Path("agents/junior-worker.toml"),
    Path("agents/senior-worker.toml"),
    Path("agents/specialist-worker.toml"),
)
DEPRECATED_CODEX_CONFIG_PATHS = (
    ("features", "multi_agent"),
    # TAPL owns its launcher. Remove legacy launcher fields before merging so
    # upgrades cannot retain `taplctl mcp` beside the dedicated executable.
    ("mcp_servers", "tapl", "command"),
    ("mcp_servers", "tapl", "args"),
    # Let Codex launch TAPL in the session folder instead of a stale fixed cwd.
    ("mcp_servers", "tapl", "cwd"),
)
DEPRECATED_TAPL_CONFIG_KEYS = (
    "use_level_subagent",
    "use-level-subagent",
    "level_subagent_aggressiveness",
    "level-subagent-aggressiveness",
    "plan_detail",
    "plan-detail",
    "planning_approval_level",
    "planning-approval-level",
    "task_granularity",
    "task-granularity",
    "require_execution_approval",
    "require-execution-approval",
)
DEPRECATED_TAPL_CONFIG_PATHS = tuple(
    (table, key)
    for table in ("plan-task-execute", "plan_task_execute")
    for key in DEPRECATED_TAPL_CONFIG_KEYS
)


def install_user(
    *,
    codex_home: Path | None = None,
    claude_home: Path | None = None,
    client: str = "codex",
    taplctl_command: str | None = None,
    mode: str = DEFAULT_HOOK_MODE,
    force: bool = False,
    dry_run: bool = False,
    tapl_config_policy: str = TAPL_CONFIG_POLICY_PROMPT,
) -> dict[str, Any]:
    from .clients import resolve_client

    if resolve_client(client) == "claude-code":
        if codex_home is not None:
            raise ValueError("--codex-home is only supported with --client codex")
        from . import claude_install

        return claude_install.install_user(
            claude_home=claude_home, taplctl_command=taplctl_command, mode=mode,
            force=force, dry_run=dry_run, tapl_config_policy=tapl_config_policy,
        )
    if claude_home is not None:
        raise ValueError("--claude-home requires --client claude-code")
    target = (codex_home or Path.home() / ".codex").expanduser()
    tapl_config_path = config.user_config_path(target.parent)
    command = resolved_taplctl_command(taplctl_command)
    hooks_path = target / "hooks.json"
    version_path = tapl_config_path.parent / "version"
    previous_version = installed_version(version_path)
    files = [
        install_hooks(hooks_path, taplctl_command=command, mode=mode, dry_run=dry_run),
        *install_static_codex_templates(
            target,
            taplctl_command=command,
            force=force,
            dry_run=dry_run,
        ),
        *remove_deprecated_codex_templates(target, dry_run=dry_run),
        write_tapl_config(
            tapl_config_path,
            installation_config_text(tapl_config_path, client="codex"),
            force=force,
            dry_run=dry_run,
            previous_version=previous_version,
            tapl_config_policy=tapl_config_policy,
        ),
    ]
    completed = finish_install(version_path, files, dry_run=dry_run)
    return {
        "ok": completed,
        "install": "user",
        "codex_home": str(target),
        "tapl_config": str(tapl_config_path),
        "taplctl_command": command,
        "mode": mode,
        "force": force,
        "dry_run": dry_run,
        "previous_version": previous_version,
        "files": files,
    }


def install_repo(
    *,
    repo: Path | None = None,
    taplctl_command: str | None = None,
    mode: str = DEFAULT_HOOK_MODE,
    force: bool = False,
    dry_run: bool = False,
    tapl_config_policy: str = TAPL_CONFIG_POLICY_PROMPT,
    create_missing_config: bool = True,
    client: str = "codex",
) -> dict[str, Any]:
    from .clients import resolve_client

    if resolve_client(client) == "claude-code":
        from . import claude_install

        return claude_install.install_repo(
            repo=repo, taplctl_command=taplctl_command, mode=mode,
            force=force, dry_run=dry_run, tapl_config_policy=tapl_config_policy,
            create_missing_config=create_missing_config,
        )
    root = db.find_repo_root(repo)
    command = resolved_taplctl_command(taplctl_command)
    hooks_path = root / ".codex" / "hooks.json"
    config_path = root / config.CONFIG_RELATIVE
    db_path = (
        db.local_db_path(root) or root / ".tapl" / "tapl-<installation-uuid>.db"
        if dry_run else db.default_db_path(root)
    )
    version_path = root / VERSION_RELATIVE
    previous_version = installed_version(version_path)

    files = [
        install_hooks(hooks_path, taplctl_command=command, mode=mode, dry_run=dry_run),
        *install_static_codex_templates(
            root / ".codex",
            taplctl_command=command,
            force=force,
            dry_run=dry_run,
        ),
        *remove_deprecated_codex_templates(root / ".codex", dry_run=dry_run),
        (
            write_tapl_config(
                config_path,
                installation_config_text(config_path, client="codex"),
                force=force,
                dry_run=dry_run,
                previous_version=previous_version,
                tapl_config_policy=tapl_config_policy,
            )
            if create_missing_config or config_path.exists()
            else {"path": str(config_path), "action": "skipped_missing"}
        ),
        initialize_db(db_path, dry_run=dry_run),
    ]
    completed = finish_install(version_path, files, dry_run=dry_run)
    return {
        "ok": completed,
        "install": "repo",
        "repo": str(root),
        "taplctl_command": command,
        "mode": mode,
        "force": force,
        "dry_run": dry_run,
        "previous_version": previous_version,
        "files": files,
    }


def auto_install_if_needed(
    *,
    start: Path | None = None,
    taplctl_command: str | None = None,
    mode: str = DEFAULT_HOOK_MODE,
    home: Path | None = None,
    tapl_config_policy: str = TAPL_CONFIG_POLICY_PROMPT,
    client: str | None = None,
) -> list[dict[str, Any]]:
    """Noninteractively migrate opted-in scopes when managed defaults change.

    ``tapl_config_policy`` remains accepted for caller compatibility; automatic
    refresh always merges, regardless of the explicit installation preference.
    """
    from .clients import resolve_client

    if resolve_client(client) == "claude-code":
        from . import claude_install

        return claude_install.auto_install_if_needed(
            start=start, taplctl_command=taplctl_command, mode=mode, home=home,
        )
    results: list[dict[str, Any]] = []
    home_path = (home or Path.home()).expanduser()

    if user_scope_needs_install(home_path):
        validate_refresh_configs(home_path)
        results.append(
            install_user(
                codex_home=home_path / ".codex",
                taplctl_command=taplctl_command,
                mode=installed_hook_mode(home_path / ".codex" / "hooks.json", mode),
                tapl_config_policy=TAPL_CONFIG_POLICY_MERGE,
            )
        )

    root = db.find_repo_root(start)
    if repo_scope_needs_install(root):
        validate_refresh_configs(root)
        results.append(
            install_repo(
                repo=root,
                taplctl_command=taplctl_command,
                mode=installed_hook_mode(root / ".codex" / "hooks.json", mode),
                tapl_config_policy=TAPL_CONFIG_POLICY_MERGE,
                # A missing local config intentionally inherits user settings.
                create_missing_config=False,
            )
        )

    return results


def user_scope_needs_install(home: Path) -> bool:
    version_path = home / VERSION_RELATIVE
    return scope_has_user_install(home) and managed_install_is_stale(version_path)


def repo_scope_needs_install(root: Path) -> bool:
    version_path = root / VERSION_RELATIVE
    return (
        bool(db.discover_db_paths(root))
        and scope_has_repo_install(root)
        and managed_install_is_stale(version_path)
    )


def managed_install_state() -> dict[str, Any]:
    """Hash shipped inputs only; local preferences never cause refresh loops."""
    inputs = {
        "migration_revision": INSTALL_MIGRATION_REVISION,
        "tapl_config": default_config_text(),
        "codex_templates": {
            str(path): codex_template_text(*path.parts)
            for path in CODEX_STATIC_TEMPLATE_FILES
        },
        "hooks": build_hooks_config(taplctl_command="taplctl", mode=DEFAULT_HOOK_MODE),
        "deprecated_codex_files": [str(path) for path in DEPRECATED_CODEX_TEMPLATE_FILES],
        "deprecated_codex_paths": DEPRECATED_CODEX_CONFIG_PATHS,
        "deprecated_tapl_paths": DEPRECATED_TAPL_CONFIG_PATHS,
    }
    fingerprint = hashlib.sha256(
        json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {"schema_version": 1, "version": __version__, "fingerprint": fingerprint}


def managed_install_is_stale(version_path: Path) -> bool:
    if installed_version(version_path) != __version__:
        return True
    try:
        state = read_json(version_path.parent / INSTALL_STATE_RELATIVE.name)
    except (ValueError, UnicodeError):
        return True
    return state != managed_install_state()


def finish_install(
    version_path: Path, files: list[dict[str, str]], *, dry_run: bool,
) -> bool:
    """Commit completion markers only after all installation steps succeed."""
    failed = [item for item in files if item.get("reason") == "invalid_toml"]
    if failed:
        for item in failed:
            item["error"] = f"Repair invalid TOML in {item['path']} and retry TAPL installation."
        return False
    files.append(write_version_marker(version_path, dry_run=dry_run))
    files.append(write_text_if_needed(
        version_path.parent / INSTALL_STATE_RELATIVE.name,
        json.dumps(managed_install_state(), sort_keys=True, indent=2) + "\n",
        force=True, dry_run=dry_run,
    ))
    return True


def validate_refresh_configs(root: Path) -> None:
    # Parse every existing config before any automatic migration can write.
    for path in (root / config.CONFIG_RELATIVE, root / ".codex" / "config.toml"):
        if path.exists():
            try:
                tomllib.loads(path.read_text(encoding="utf-8"))
            except (tomllib.TOMLDecodeError, UnicodeError) as exc:
                raise ValueError(f"Cannot refresh TAPL: repair invalid TOML in {path}: {exc}") from exc
    read_json(root / ".codex" / "hooks.json")


def installed_hook_mode(path: Path, fallback: str) -> str:
    """Keep an existing installation's enforce/observe choice on refresh."""
    def find(value: Any) -> str | None:
        if isinstance(value, dict):
            if is_tapl_hook_command_entry(value):
                try:
                    args = windows_hook_tokens(value["command"]) or shlex.split(value["command"])
                except ValueError:
                    args = []
                for index, token in enumerate(args):
                    candidate = (
                        args[index + 1] if token == "--mode" and index + 1 < len(args)
                        else token.removeprefix("--mode=") if token.startswith("--mode=")
                        else None
                    )
                    if candidate in {"enforce", "observe"}:
                        return candidate
            values = value.values()
        elif isinstance(value, list):
            values = value
        else:
            return None
        return next((mode for child in values if (mode := find(child)) is not None), None)

    return find(read_json(path)) or fallback


def scope_has_user_install(home: Path) -> bool:
    # Preserved settings after uninstall must not reactivate the integration.
    # Only explicit installation creates the marker used for automatic refresh.
    return (home / VERSION_RELATIVE).is_file()


def scope_has_repo_install(root: Path) -> bool:
    # Config overrides and leftover hooks do not opt a workspace into repo
    # installation. Only an existing install marker permits automatic refresh;
    # recreating a missing marker requires an explicit `taplctl install repo`.
    return (root / VERSION_RELATIVE).is_file()


def installed_version(path: Path) -> str | None:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return value or None


def write_version_marker(path: Path, *, dry_run: bool) -> dict[str, str]:
    return write_text_if_needed(path, f"{__version__}\n", force=True, dry_run=dry_run)


def hooks_file_has_tapl_command(path: Path) -> bool:
    try:
        hooks = read_json(path)
    except (FileNotFoundError, json.JSONDecodeError, ValueError):
        return False
    return hooks_config_has_tapl_command(hooks)


def hooks_config_has_tapl_command(value: Any) -> bool:
    if isinstance(value, dict):
        command = value.get("command")
        if isinstance(command, str) and is_tapl_hook_command(command):
            return True
        return any(hooks_config_has_tapl_command(child) for child in value.values())
    if isinstance(value, list):
        return any(hooks_config_has_tapl_command(item) for item in value)
    return False


def install_hooks(path: Path, *, taplctl_command: str, mode: str, dry_run: bool) -> dict[str, str]:
    existing = read_json(path)
    updated = merge_hooks(existing, build_hooks_config(taplctl_command=taplctl_command, mode=mode))
    text = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
    return write_text_if_needed(path, text, force=True, dry_run=dry_run)


def resolved_taplctl_command(command: str | None) -> str:
    if command:
        return command
    if WINDOWS:
        # The public installer launcher is a .cmd file. MCP uses direct process
        # spawning, so register the actual executable in this wheel's venv.
        native = Path(sys.executable).parent / "taplctl.exe"
        if native.is_file():
            return str(native)
    found = shutil.which("taplctl")
    if found:
        return found
    argv0 = Path(sys.argv[0])
    if argv0.name == "taplctl" and (argv0.is_absolute() or argv0.parent != Path(".")):
        return str(argv0.expanduser().resolve())
    return "taplctl"


def sibling_tapl_command(taplctl_command: str, sibling: str) -> str:
    """Derive an installed sibling executable from a taplctl command/path."""

    suffix = ".exe" if taplctl_command.lower().endswith("taplctl.exe") else ""
    taplctl_name = f"taplctl{suffix}"
    if taplctl_command == taplctl_name:
        return f"{sibling}{suffix}"
    for separator in ("/", "\\"):
        marker = f"{separator}{taplctl_name}"
        if taplctl_command.endswith(marker):
            return f"{taplctl_command[:-len(taplctl_name)]}{sibling}{suffix}"
    # Compound compatibility launchers such as `python -m taplctl` do not
    # identify a sibling bin directory. Prefer the dedicated command on PATH.
    return sibling


def build_hooks_config(*, taplctl_command: str, mode: str) -> dict[str, Any]:
    template = template_hooks_config(taplctl_command=taplctl_command, mode=mode)
    if template is not None:
        return template

    hooks: dict[str, list[dict[str, Any]]] = {}
    for spec in HOOK_EVENTS:
        event = str(spec["event"])
        entry: dict[str, Any] = {
            "hooks": [
                {
                    "type": "command",
                    "command": hook_command(taplctl_command=taplctl_command, event=event, mode=mode),
                }
            ]
        }
        if spec["matcher"]:
            entry["matcher"] = spec["matcher"]
        hooks[event] = [entry]
    return {"hooks": hooks}


def hook_command(*, taplctl_command: str, event: str, mode: str) -> str:
    hook = sibling_tapl_command(taplctl_command, "tapl-hook")
    if WINDOWS:
        return windows_hook_command(hook, event, mode)
    return f"{shlex.quote(hook)} --event {shlex.quote(event)} --mode {shlex.quote(mode)}"


def template_hooks_config(*, taplctl_command: str, mode: str) -> dict[str, Any] | None:
    text = codex_template_text("hooks.json")
    if text is None:
        return None
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("tapl hooks template must be a JSON object")
    return retarget_hooks_config(data, taplctl_command=taplctl_command, mode=mode)


def retarget_hooks_config(template: dict[str, Any], *, taplctl_command: str, mode: str) -> dict[str, Any]:
    updated = json.loads(json.dumps(template))
    hooks_by_event = updated.get("hooks")
    if not isinstance(hooks_by_event, dict):
        raise ValueError("tapl hooks template must contain a hooks object")

    for event, entries in hooks_by_event.items():
        if not isinstance(event, str) or not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            hook_entries = entry.get("hooks")
            if not isinstance(hook_entries, list):
                continue
            for hook in hook_entries:
                if not isinstance(hook, dict):
                    continue
                command = hook.get("command")
                if isinstance(command, str) and is_tapl_hook_command(command):
                    hook["command"] = hook_command(taplctl_command=taplctl_command, event=event, mode=mode)
    return updated


def is_tapl_hook_command(command: str) -> bool:
    # Share the uninstall ownership check so references in unrelated commands
    # (for example, echo "tapl-hook") are never removed during refresh.
    from .uninstall import is_tapl_hook_command as is_owned_command

    return is_owned_command(command)


def merge_hooks(existing: dict[str, Any], managed: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    existing_hooks = existing.get("hooks")
    if not isinstance(existing_hooks, dict):
        existing_hooks = {}

    hooks: dict[str, Any] = {}
    for event, current_entries in existing_hooks.items():
        if not isinstance(current_entries, list):
            hooks[event] = current_entries
            continue
        preserved = [
            stripped
            for entry in current_entries
            if (stripped := strip_tapl_hooks_from_entry(entry)) is not None
        ]
        if preserved:
            hooks[event] = preserved

    for event, managed_entries in managed["hooks"].items():
        current_entries = hooks.get(event, [])
        if not isinstance(current_entries, list):
            current_entries = []
        hooks[event] = [*current_entries, *managed_entries]

    merged["hooks"] = hooks
    return merged


def strip_tapl_hooks_from_entry(entry: Any) -> Any | None:
    if not isinstance(entry, dict):
        return entry
    hooks = entry.get("hooks")
    if not isinstance(hooks, list):
        return entry

    preserved_hooks = [hook for hook in hooks if not is_tapl_hook_command_entry(hook)]
    if len(preserved_hooks) == len(hooks):
        return entry
    if not preserved_hooks:
        return None

    updated = dict(entry)
    updated["hooks"] = preserved_hooks
    return updated


def is_tapl_hook_command_entry(hook: Any) -> bool:
    if not isinstance(hook, dict):
        return False
    command = hook.get("command")
    return isinstance(command, str) and is_tapl_hook_command(command)


def read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"expected JSON object: {path}")
    return data


def write_text_if_needed(path: Path, content: str, *, force: bool, dry_run: bool) -> dict[str, str]:
    existed = path.exists()
    if existed and path.read_text(encoding="utf-8") == content:
        action = "unchanged"
    elif existed and not force:
        action = "skipped"
    else:
        action = "updated" if existed else "created"

    if dry_run:
        action = f"would_{action}" if action != "unchanged" else "unchanged"
    elif action in {"created", "updated"}:
        config_editor._atomic_write(path, content)

    return {"path": str(path), "action": action}


def initialize_db(path: Path, *, dry_run: bool) -> dict[str, str]:
    existed = path.exists()
    if dry_run:
        return {"path": str(path), "action": "unchanged" if existed else "would_create"}
    conn = db.connect(path)
    conn.close()
    return {"path": str(path), "action": "unchanged" if existed else "created"}


def write_tapl_config(
    path: Path,
    template: str,
    *,
    force: bool,
    dry_run: bool,
    previous_version: str | None,
    tapl_config_policy: str,
) -> dict[str, str]:
    with nullcontext() if dry_run else config_write_lock(path):
        if force:
            result = write_text_if_needed(path, template, force=True, dry_run=dry_run)
            result["policy"] = TAPL_CONFIG_POLICY_OVERWRITE
            return result

        if not path.exists():
            return write_text_if_needed(path, template, force=False, dry_run=dry_run)

        existing_text = path.read_text(encoding="utf-8")
        if existing_text == template:
            return {"path": str(path), "action": "unchanged"}

        if previous_version == __version__ and tapl_config_policy == TAPL_CONFIG_POLICY_PROMPT:
            try:
                tomllib.loads(existing_text)
            except tomllib.TOMLDecodeError:
                return {"path": str(path), "action": "skipped", "reason": "invalid_toml"}
            if remove_toml_assignments(existing_text, DEPRECATED_TAPL_CONFIG_PATHS) != existing_text:
                result = merge_tapl_config(path, template, dry_run=dry_run)
                result["policy"] = TAPL_CONFIG_POLICY_MERGE
                return result
            return write_text_if_needed(path, template, force=False, dry_run=dry_run)

        policy = resolve_tapl_config_policy(
            path,
            requested=tapl_config_policy,
            previous_version=previous_version,
        )
        if policy == TAPL_CONFIG_POLICY_OVERWRITE:
            result = write_text_if_needed(path, template, force=True, dry_run=dry_run)
        else:
            result = merge_tapl_config(path, template, dry_run=dry_run)
        result["policy"] = policy
        return result


def resolve_tapl_config_policy(path: Path, *, requested: str, previous_version: str | None) -> str:
    if requested not in TAPL_CONFIG_POLICIES:
        choices = ", ".join(TAPL_CONFIG_POLICIES)
        raise ValueError(f"tapl_config_policy must be one of: {choices}")
    if requested != TAPL_CONFIG_POLICY_PROMPT:
        return requested
    return prompt_tapl_config_policy(path, previous_version=previous_version)


def prompt_tapl_config_policy(path: Path, *, previous_version: str | None) -> str:
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return TAPL_CONFIG_POLICY_MERGE

    old_version = previous_version or "unknown"
    while True:
        sys.stderr.write(
            "\n"
            f"tapl config.toml exists at {path}\n"
            f"Installed tapl version: {old_version}; current taplctl version: {__version__}.\n"
            "Choose how to update tapl config.toml:\n"
            "  [m] keep existing values and add new defaults\n"
            "  [o] overwrite with updated defaults\n"
            "Select [m/o] (default: m): "
        )
        sys.stderr.flush()
        answer = sys.stdin.readline()
        if answer == "":
            sys.stderr.write("\n")
            return TAPL_CONFIG_POLICY_MERGE
        normalized = answer.strip().lower()
        if normalized in {"", "m", "merge", "keep", "preserve"}:
            return TAPL_CONFIG_POLICY_MERGE
        if normalized in {"o", "overwrite", "replace"}:
            return TAPL_CONFIG_POLICY_OVERWRITE
        sys.stderr.write("Please enter 'm' to merge or 'o' to overwrite.\n")


def merge_tapl_config(path: Path, template: str, *, dry_run: bool) -> dict[str, str]:
    original_text = path.read_text(encoding="utf-8")
    existing_text = remove_toml_assignments(original_text, DEPRECATED_TAPL_CONFIG_PATHS)
    if existing_text == template:
        if original_text == existing_text:
            return {"path": str(path), "action": "unchanged"}
        return write_text_if_needed(path, existing_text, force=True, dry_run=dry_run)

    try:
        existing = tomllib.loads(existing_text)
        managed = tomllib.loads(template)
    except tomllib.TOMLDecodeError:
        return {"path": str(path), "action": "skipped", "reason": "invalid_toml"}

    missing = missing_toml_values(existing, managed)
    behavior_values = existing.get("behavior", {})
    if isinstance(behavior_values, dict) and "profile" in behavior_values:
        # Keep legacy selections readable without adding the conflicting new
        # spelling. Explicit settings saves perform the canonical migration.
        missing = [item for item in missing if item[0] != ("behavior", "profiles")]
    if legacy_subagent_setup_is_complete(existing):
        # A pre-onboarding configuration with an explicit choice must remain
        # complete by inference. Adding false would re-prompt configured users.
        missing = [
            item for item in missing if item[0] != ("subagents", "setup_complete")
        ]
    if not missing:
        if original_text == existing_text:
            return {"path": str(path), "action": "unchanged"}
        return write_text_if_needed(path, existing_text, force=True, dry_run=dry_run)

    merged_text = insert_missing_toml_values(existing_text, existing, missing)
    action = "merged" if original_text != merged_text else "unchanged"
    if dry_run:
        action = f"would_{action}" if action != "unchanged" else "unchanged"
    elif action == "merged":
        config_editor._atomic_write(path, merged_text)

    return {"path": str(path), "action": action}


def legacy_subagent_setup_is_complete(existing: dict[str, Any]) -> bool:
    """Recognize pre-onboarding configs that already express a user choice."""

    subagents = existing.get("subagents")
    if not isinstance(subagents, dict) or "setup_complete" in subagents:
        return False
    if subagents.get("enabled") is False:
        return True
    models = subagents.get("models")
    return isinstance(models, dict) and bool(models)


def default_subagent_profile_text() -> str:
    blocks: list[str] = []
    for name, description, characteristics, delegation_bias, candidates in (
        config.DEFAULT_SUBAGENT_PROFILE_SPECS
    ):
        lines = [
            "[[subagents.profiles]]",
            format_toml_assignment(("name",), name).rstrip(),
            format_toml_assignment(("description",), description).rstrip(),
            format_toml_assignment(("characteristics",), characteristics).rstrip(),
            format_toml_assignment(("delegation_bias",), delegation_bias).rstrip(),
        ]
        if candidates:
            lines.append("candidates = [")
            lines.extend(
                "  { model = "
                f"{format_toml_value(model)}, reasoning_effort = "
                f"{format_toml_value(reasoning_effort)} }},"
                for model, reasoning_effort in candidates
            )
            lines.append("]")
        else:
            lines.append("candidates = []")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def default_config_text() -> str:
    template = template_text(".tapl", "config.toml")
    if template is not None:
        return template
    profile_lines = default_subagent_profile_text()
    return f"""[workflow]
# PLAN/TASK authoring detail: auto (default), precise, normal, or minimal.
# Auto follows RUN mode: Fast=minimal, Standard=normal, Strict=precise; no RUN=normal.
authoring_detail = "{config.DEFAULT_AUTHORING_DETAIL}"

[behavior]
# Additional behavior profiles; all are enabled by default. [] disables additions.
profiles = {format_toml_value(list(config.BehaviorConfig().profiles))}

[recall]
# Automatic capture, recall, and reinforcement. Manual memory management stays available.
enabled = true

[viewer]
# Display language: auto follows the host; explicit choices are ko and en.
language = "auto"
# Layout size: auto adapts to the available width; small, medium, or large fixes it.
layout = "auto"
# One MCP executable path or name, without shell arguments. Empty uses discovery.
mcp_path = ""

# Additional browser origins allowed to call the viewer API through a trusted proxy.
# Type: array of unique strings. Each value must be an exact http:// or https://
# origin (scheme + host + optional port) without credentials, a path, query, or fragment.
# Keep [] for direct localhost use only. Example: ["https://tapl.example.com"]
allowed_origins = []

[search]
# Search backend. Allowed values:
# - "semantic": embedding similarity for conceptually related results.
# - "bm25": ranked lexical matching.
# - "word": simple word matching.
# - "hybrid": blend semantic and BM25 rankings.
mode = "{config.DEFAULT_SEARCH_MODE}"

# Embedding model for semantic and hybrid search. Run taplctl reindex after switching.
# Choices: koen-e5-tiny-int8 (Korean/English), multilingual-e5-small-int8.
model = "{config.DEFAULT_SEARCH_MODEL}"

# Default maximum number of workflow search results.
# Type: integer greater than or equal to 1.
max_results = {config.DEFAULT_SEARCH_MAX_RESULTS}

# Semantic weight used only by hybrid search.
# Type: number from 0.0 to 1.0. The BM25 weight is derived as 1.0 minus this
# value and is not configured separately. 0.65 favors concept search while
# preserving exact keyword matches.
hybrid_semantic_ratio = {config.DEFAULT_HYBRID_SEMANTIC_RATIO}

# Semantic model provider. Allowed values:
# - "auto": use searchd when it is running, otherwise load the model locally.
# - "daemon": prefer searchd, use local if unavailable, or BM25 after a daemon error.
# - "local": load the model in the current taplctl process.
semantic_provider = "{config.DEFAULT_SEMANTIC_PROVIDER}"

# Seconds searchd keeps an idle semantic model loaded.
# Type: integer greater than or equal to 0. 0 disables automatic model unload;
# 1800 keeps the model warm for 30 minutes after the last search.
searchd_model_idle_timeout_seconds = {config.DEFAULT_SEARCHD_MODEL_IDLE_TIMEOUT_SECONDS}

[subagents]
# TAPL asks for SubAgent preferences on first use. Until setup is complete,
# SubAgent delegation remains inactive even when enabled is true.
setup_complete = false

# Whether eligible tasks may be delegated after setup. Type: true or false.
enabled = {str(config.DEFAULT_SUBAGENTS_ENABLED).lower()}

# Free-form preference captured during setup. It guides the agent's choices
# without naming provider models in TAPL defaults.
preference = ""

# Delegation strategy. Allowed values:
# - "conservative": delegate only when net efficiency is clearly established.
# - "balanced": prefer eligible non-trivial task groups.
# - "aggressive": delegate every eligible group, including small tasks, unless there is a clear, material downside.
strategy = "{config.DEFAULT_SUBAGENT_STRATEGY}"

# Four model-neutral advisory task profiles are written explicitly below in
# priority order. The first applicable profile has priority, but profiles
# remain guidance that the agent can override.

[subagents.models]
# Delegation allowlist. Each key is a runtime-supported model ID and each value
# is a non-empty array of unique reasoning-effort strings supported by that model.
# It is empty until first-use setup records models available in the current
# runtime. TAPL does not advertise a provider model list.

# Edit, reorder, or replace these blocks to customize task routing after setup.
# `delegation_bias` is one of "inherit", "prefer", "neutral", or "avoid".
# Candidates are ordered preferences and every candidate must appear in the
# model allowlist above. Empty candidates let the runtime select from that list.

{profile_lines}
"""


def installation_config_text(path: Path, *, client: str) -> str:
    """An explicit overwrite can reset only the selected client's preferences."""
    template = default_config_text()
    if not path.is_file():
        return template
    try:
        existing = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        return template
    peer_path = ("subagents",) if client == "claude-code" else ("clients", "claude-code", "subagents")
    value: Any = existing
    for key in peer_path:
        if not isinstance(value, dict) or key not in value:
            return template
        value = value[key]
    managed = tomllib.loads(template)
    current = managed
    for key in peer_path[:-1]:
        current = current.setdefault(key, {})
    if current.get(peer_path[-1]) == value:
        return template
    current[peer_path[-1]] = value
    return dump_toml(managed)


def install_static_codex_templates(
    target: Path,
    *,
    taplctl_command: str,
    force: bool,
    dry_run: bool,
) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for relative in CODEX_STATIC_TEMPLATE_FILES:
        text = codex_template_text(*relative.parts)
        if text is None:
            continue
        path = target / relative
        if relative == Path("config.toml"):
            text = retarget_codex_mcp_config(text, taplctl_command=taplctl_command)
            results.append(merge_codex_config(path, text, force=force, dry_run=dry_run))
        else:
            results.append(write_text_if_needed(path, text, force=force, dry_run=dry_run))
    return results


def retarget_codex_mcp_config(template: str, *, taplctl_command: str) -> str:
    """Retarget the managed MCP server to the dedicated sibling executable."""

    data = tomllib.loads(template)
    mcp_servers = data.get("mcp_servers")
    if not isinstance(mcp_servers, dict):
        raise ValueError("tapl Codex config template must contain an mcp_servers table")
    tapl = mcp_servers.get("tapl")
    if not isinstance(tapl, dict):
        raise ValueError("tapl Codex config template must contain mcp_servers.tapl")
    tapl["command"] = sibling_tapl_command(taplctl_command, "tapl-mcp")
    tapl.pop("args", None)
    tapl.pop("cwd", None)
    return dump_toml(data)


def remove_deprecated_codex_templates(target: Path, *, dry_run: bool) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    for relative in DEPRECATED_CODEX_TEMPLATE_FILES:
        path = target / relative
        if not path.exists():
            continue
        if dry_run:
            action = "would_remove"
        else:
            path.unlink()
            action = "removed"
        results.append({"path": str(path), "action": action})
    return results


def merge_codex_config(path: Path, template: str, *, force: bool, dry_run: bool) -> dict[str, str]:
    if not path.exists():
        return write_text_if_needed(path, template, force=force, dry_run=dry_run)

    original_text = path.read_text(encoding="utf-8")
    existing_text = remove_toml_assignments(original_text, DEPRECATED_CODEX_CONFIG_PATHS)
    if existing_text == template:
        if original_text == existing_text:
            return {"path": str(path), "action": "unchanged"}
        return write_text_if_needed(path, existing_text, force=True, dry_run=dry_run)

    try:
        existing = tomllib.loads(existing_text)
        managed = tomllib.loads(template)
    except tomllib.TOMLDecodeError:
        if not force:
            return {"path": str(path), "action": "skipped", "reason": "invalid_toml"}
        return write_text_if_needed(path, template, force=True, dry_run=dry_run)

    if force:
        merged_text = dump_toml(merge_toml_values(existing, managed, managed_wins=True))
        action = "updated" if original_text != merged_text else "unchanged"
    else:
        missing = missing_toml_values(existing, managed)
        if not missing:
            action = "updated" if original_text != existing_text else "unchanged"
            merged_text = existing_text
        else:
            merged_text = insert_missing_toml_values(existing_text, existing, missing)
            action = "merged" if original_text != merged_text else "unchanged"

    if dry_run:
        action = f"would_{action}" if action != "unchanged" else "unchanged"
    elif action in {"merged", "updated"}:
        config_editor._atomic_write(path, merged_text)

    return {"path": str(path), "action": action}


def merge_toml_values(existing: dict[str, Any], managed: dict[str, Any], *, managed_wins: bool) -> dict[str, Any]:
    merged = dict(existing)
    for key, managed_value in managed.items():
        existing_value = merged.get(key)
        if isinstance(existing_value, dict) and isinstance(managed_value, dict):
            merged[key] = merge_toml_values(existing_value, managed_value, managed_wins=managed_wins)
        elif managed_wins or key not in merged:
            merged[key] = managed_value
    return merged


def missing_toml_values(
    existing: dict[str, Any],
    managed: dict[str, Any],
    prefix: tuple[str, ...] = (),
) -> list[tuple[tuple[str, ...], Any]]:
    missing: list[tuple[tuple[str, ...], Any]] = []
    for key, managed_value in managed.items():
        path = (*prefix, key)
        if key not in existing:
            collect_toml_leaf_values(path, managed_value, missing)
            continue
        existing_value = existing[key]
        if isinstance(existing_value, dict) and isinstance(managed_value, dict):
            missing.extend(missing_toml_values(existing_value, managed_value, path))
    return missing


def collect_toml_leaf_values(
    path: tuple[str, ...],
    value: Any,
    output: list[tuple[tuple[str, ...], Any]],
) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            collect_toml_leaf_values((*path, key), child, output)
    else:
        output.append((path, value))


def insert_missing_toml_values(
    existing_text: str,
    existing: dict[str, Any],
    missing: list[tuple[tuple[str, ...], Any]],
) -> str:
    lines = existing_text.splitlines(keepends=True)
    if existing_text and not existing_text.endswith(("\n", "\r")):
        lines[-1] = f"{lines[-1]}\n"

    ranges = toml_table_ranges(lines)
    explicit_tables = {table: (start, end) for table, start, end in ranges}
    first_table_index = min((start for _, start, _ in ranges), default=len(lines))

    top_level: list[str] = []
    table_insertions: dict[tuple[str, ...], list[str]] = {}
    appended_tables: dict[tuple[str, ...], list[str]] = {}

    for path, value in missing:
        table_path = path[:-1]
        key = path[-1]
        if not table_path:
            top_level.append(format_toml_assignment((key,), value))
        elif table_path in explicit_tables:
            table_insertions.setdefault(table_path, []).append(format_toml_assignment((key,), value))
        elif lookup_toml_table(existing, table_path) is not None:
            top_level.append(format_toml_assignment(path, value))
        else:
            appended_tables.setdefault(table_path, []).append(format_toml_assignment((key,), value))

    inserts: list[tuple[int, list[str]]] = []
    if top_level:
        inserts.append((first_table_index, ensure_leading_gap(lines, first_table_index, top_level)))

    for table_path, assignments in table_insertions.items():
        start, end = explicit_tables[table_path]
        insert_at = end
        while insert_at > start + 1 and lines[insert_at - 1].strip() == "":
            insert_at -= 1
        inserts.append((insert_at, ensure_trailing_gap(lines, insert_at, assignments)))

    for index, block in sorted(inserts, key=lambda item: item[0], reverse=True):
        lines[index:index] = block

    if appended_tables:
        if lines and lines[-1].strip():
            lines.append("\n")
        for table_path, assignments in appended_tables.items():
            if lines and lines[-1].strip():
                lines.append("\n")
            lines.append(f"[{format_toml_dotted_key(table_path)}]\n")
            lines.extend(assignments)

    candidate = "".join(lines)
    expected = copy.deepcopy(existing)
    for path, value in missing:
        table = expected
        for part in path[:-1]:
            table = table.setdefault(part, {})
        table[path[-1]] = value
    try:
        if tomllib.loads(candidate) == expected:
            return candidate
    except tomllib.TOMLDecodeError:
        pass
    # Inline tables and arrays of tables may not permit textual insertion.
    # Preserve their values with a validated serialization in that case.
    candidate = dump_toml(expected)
    tomllib.loads(candidate)
    return candidate


def toml_table_ranges(lines: list[str]) -> list[tuple[tuple[str, ...], int, int]]:
    headers: list[tuple[tuple[str, ...], int]] = []
    for index, line in enumerate(lines):
        parsed = parse_toml_table_header(line)
        if parsed is not None:
            headers.append((parsed, index))

    ranges: list[tuple[tuple[str, ...], int, int]] = []
    for index, (table, start) in enumerate(headers):
        end = headers[index + 1][1] if index + 1 < len(headers) else len(lines)
        ranges.append((table, start, end))
    return ranges


def parse_toml_table_header(line: str) -> tuple[str, ...] | None:
    if re.match(r"^\s*\[\[", line):
        return None
    match = re.match(r"^\s*\[([^\[\]\n]+)\]\s*(?:#.*)?$", line)
    if not match:
        return None
    try:
        parsed = tomllib.loads(f"[{match.group(1)}]\n__tapl_table_marker__ = true\n")
    except tomllib.TOMLDecodeError:
        return None
    return find_toml_marker_path(parsed)


def remove_toml_assignments(text: str, paths: tuple[tuple[str, ...], ...]) -> str:
    deprecated = set(paths)
    table: tuple[str, ...] = ()
    kept: list[str] = []
    for line in text.splitlines(keepends=True):
        header = parse_toml_table_header(line)
        if header is not None:
            table = header
            kept.append(line)
            continue
        match = re.match(r"^\s*([A-Za-z0-9_-]+)\s*=", line)
        if match and (*table, match.group(1)) in deprecated:
            continue
        kept.append(line)
    candidate = "".join(kept)
    try:
        expected = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return candidate
    changed = False
    for path in paths:
        table = expected
        for part in path[:-1]:
            table = table.get(part, {}) if isinstance(table, dict) else {}
        if isinstance(table, dict) and path[-1] in table:
            del table[path[-1]]
            changed = True
    if not changed:
        return text
    try:
        if tomllib.loads(candidate) == expected:
            return candidate
    except tomllib.TOMLDecodeError:
        pass
    return dump_toml(expected)


def find_toml_marker_path(data: dict[str, Any], prefix: tuple[str, ...] = ()) -> tuple[str, ...] | None:
    if data.get("__tapl_table_marker__") is True:
        return prefix
    for key, value in data.items():
        if isinstance(value, dict):
            found = find_toml_marker_path(value, (*prefix, key))
            if found is not None:
                return found
    return None


def lookup_toml_table(data: dict[str, Any], path: tuple[str, ...]) -> dict[str, Any] | None:
    current: Any = data
    for key in path:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current if isinstance(current, dict) else None


def ensure_leading_gap(lines: list[str], index: int, block: list[str]) -> list[str]:
    if index > 0 and lines[index - 1].strip():
        return ["\n", *block]
    return block


def ensure_trailing_gap(lines: list[str], index: int, block: list[str]) -> list[str]:
    if index < len(lines) and lines[index].strip():
        return [*block, "\n"]
    return block


def dump_toml(data: dict[str, Any]) -> str:
    lines: list[str] = []
    dump_toml_table(data, (), lines)
    return "".join(lines).rstrip() + "\n"


def dump_toml_table(data: dict[str, Any], path: tuple[str, ...], lines: list[str]) -> None:
    scalars = [(key, value) for key, value in data.items() if not isinstance(value, dict)]
    tables = [(key, value) for key, value in data.items() if isinstance(value, dict)]

    if path:
        if lines and lines[-1] != "\n":
            lines.append("\n")
        lines.append(f"[{format_toml_dotted_key(path)}]\n")

    for key, value in scalars:
        lines.append(format_toml_assignment((key,), value))

    for key, value in tables:
        dump_toml_table(value, (*path, key), lines)


def format_toml_assignment(path: tuple[str, ...], value: Any) -> str:
    return f"{format_toml_dotted_key(path)} = {format_toml_value(value)}\n"


def format_toml_dotted_key(path: tuple[str, ...]) -> str:
    return ".".join(format_toml_key(part) for part in path)


def format_toml_key(key: str) -> str:
    if re.match(r"^[A-Za-z0-9_-]+$", key):
        return key
    return json.dumps(key)


def format_toml_value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value).lower()
    if isinstance(value, list):
        return "[" + ", ".join(format_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        assignments = ", ".join(
            f"{format_toml_key(key)} = {format_toml_value(item)}"
            for key, item in value.items()
        )
        return "{ " + assignments + " }"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    raise TypeError(f"unsupported TOML value for Codex config merge: {type(value).__name__}")


def codex_template_text(*parts: str) -> str | None:
    return template_text(".codex", *parts)


def template_text(*parts: str) -> str | None:
    resource_text = packaged_template_text(*parts)
    if resource_text is not None:
        return resource_text

    source_path = Path(__file__).resolve().parents[1] / Path(*parts)
    if source_path.is_file():
        return source_path.read_text(encoding="utf-8")
    return None


def packaged_template_text(*parts: str) -> str | None:
    try:
        target = resources.files(__package__).joinpath("_templates", *parts)
    except (AttributeError, ModuleNotFoundError, FileNotFoundError):
        return None
    if not target.is_file():
        return None
    return target.read_text(encoding="utf-8")
