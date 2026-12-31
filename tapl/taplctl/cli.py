"""Management-only command line interface for TAPL.

Workflow operations are exposed by the dedicated ``tapl-mcp`` server and hook
events by ``tapl-hook``.  This module intentionally contains only installation,
configuration, health, viewer, update, database maintenance, and semantic-index
management commands.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import (
    __version__,
    archive_export,
    auto_reindex,
    config as tapl_config,
    config_editor,
    custom_behavior,
    db,
    embeddings,
    event_cleanup,
    searchd,
    sessions,
    updater,
    viewer,
    viewer_runtime,
)
from . import install as tapl_install
from . import uninstall as tapl_uninstall
from .command_runtime import configure_stdio


JSON_HELP = "Print JSON output."
AGENT_HELP = "Print agent-optimized XML-like output."
DRY_RUN_HELP = "Preview changes without writing files."

_AGENT_SKIP_KEYS = frozenset(
    {
        "archived",
        "archived_at",
        "archive_created_at",
        "body",
        "config",
        "created_at",
        "errors",
        "payload_json",
        "raw_text",
        "run_id",
        "schema",
        "search_config",
        "source_scores",
        "updated_at",
        "warnings",
    }
)
_AGENT_LIST_ITEM_TAGS = {
    "dependencies": "dependency",
    "files": "file",
    "issues": "issue",
    "results": "result",
}


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    arguments = list(sys.argv[1:] if argv is None else argv)
    # Old installed launchers must reach the native startup migration before
    # their config can be rewritten to tapl-mcp/tapl-hook.
    if arguments == ["mcp"]:
        from . import mcp_proxy

        mcp_proxy.main()
        return 0
    if arguments and arguments[0] == "hook-event":
        from . import hook_cli

        return hook_cli.main(arguments[1:])
    parser = build_parser()
    args = parser.parse_args(arguments)
    if not hasattr(args, "handler"):
        parser.print_help()
        return 2
    try:
        with sessions.session_scope(args.session_id):
            auto_install_before_handler(args)
            return int(args.handler(args) or 0)
    except updater.UpdateError as exc:
        emit_update_error(args, exc)
        return 1
    except Exception as exc:
        if getattr(args, "json", False):
            print_json({"ok": False, "error": str(exc)})
        elif getattr(args, "agent", False):
            print(agent_error(str(exc)))
        else:
            print(f"taplctl: {exc}", file=sys.stderr)
        return 1


def auto_install_before_handler(args: argparse.Namespace) -> None:
    if not should_skip_auto_install(args):
        if args.command == "doctor" and (active := updater.active_installation()):
            from .upgrade_refresh import refresh_connected

            refresh_connected(active)
            return
        tapl_install.auto_install_if_needed()


def should_skip_auto_install(args: argparse.Namespace) -> bool:
    command = getattr(args, "command", None)
    if args.db is not None or args.config is not None:
        return True
    if command in {
        None, "behavior", "config", "init", "install", "uninstall", "update", "upgrade", "viewer",
        "compact-events", "export-archive",
    }:
        return True
    return command == "searchd" and getattr(args, "searchd_command", None) == "run"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="taplctl",
        description=(
            "Manage TAPL installation, configuration, health, indexing, database maintenance, and local services."
        ),
        epilog="Agent workflow operations are available through the dedicated `tapl-mcp` server.",
    )
    parser.add_argument("--session-id", default=os.environ.get("TAPL_SESSION_ID", ""),
                        help="Explicit Codex session identity (default: TAPL_SESSION_ID or isolated legacy scope).")
    parser.add_argument("--db", type=Path, default=None, help="Path to TAPL SQLite DB.")
    parser.add_argument("--config", type=Path, default=None, help="Path to TAPL TOML config.")
    parser.add_argument(
        "--version",
        action="version",
        version=f"taplctl {__version__}",
        help="Show version and exit.",
    )
    sub = parser.add_subparsers(dest="command")

    init = sub.add_parser("init", help="Initialize the TAPL database.")
    init.add_argument(
        "--workspace-root",
        type=Path,
        default=None,
        help="Explicit workspace root where .tapl/tapl-<installation-uuid>.db is initialized.",
    )
    add_agent_output_args(init)
    init.set_defaults(handler=cmd_init)

    doctor = sub.add_parser("doctor", help="Check TAPL runtime dependencies.")
    add_agent_output_args(doctor)
    doctor.set_defaults(handler=cmd_doctor)

    compact = sub.add_parser(
        "compact-events", help="Preview or compact archived local hook payloads with a backup."
    )
    compact_mode = compact.add_mutually_exclusive_group()
    compact_mode.add_argument("--dry-run", action="store_true", help="Preview without changing database contents (default).")
    compact_mode.add_argument("--apply", action="store_true", help="Back up, compact payloads, and reclaim database space.")
    compact.add_argument("--backup", type=Path, help="New backup path, required with --apply (use a .bak suffix).")
    add_agent_output_args(compact)
    compact.set_defaults(handler=cmd_compact_events)

    export = sub.add_parser(
        "export-archive",
        help="Export a local database snapshot containing a committed archive.",
        description=(
            "Export the entire installation-local workflow database, including other runs and memory. "
            "Review sensitive data before sharing. No Git commands are run."
        ),
    )
    export.add_argument("--run-id", required=True, help="Exact ID of an archived run required in the snapshot.")
    export.add_argument("--output", type=Path, required=True, help="New file in an existing directory, e.g. history.bak.")
    add_agent_output_args(export)
    export.set_defaults(handler=cmd_export_archive)

    update = sub.add_parser(
        "update",
        help="Check for a newer release without installing it.",
        description=(
            "Check for a newer taplctl release without changing the installation. "
            "Pinned installations check the latest stable release. Run taplctl upgrade to install it."
        ),
    )
    update.add_argument("--check", action="store_true", help="Kept for compatibility. Checking is the default.")
    add_agent_output_args(update)
    update.set_defaults(handler=cmd_update)

    upgrade = sub.add_parser(
        "upgrade",
        help="Install a newer release of standalone taplctl.",
        description=(
            "Install a newer taplctl release for curl | sh or PowerShell installations. "
            "Pinned installations move to the latest stable release and stay pinned to it."
        ),
    )
    add_agent_output_args(upgrade)
    upgrade.set_defaults(handler=cmd_upgrade)

    install = sub.add_parser("install", help="Install TAPL hooks and repo-local state.")
    install_sub = install.add_subparsers(dest="install_command")
    install_user = install_sub.add_parser("user", help="Install user-global client hooks and MCP.")
    install_user.add_argument("--codex-home", type=Path, default=None)
    install_user.add_argument("--claude-home", type=Path, default=None)
    add_install_common_args(install_user)
    install_user.set_defaults(handler=cmd_install_user)
    install_repo = install_sub.add_parser("repo", help="Install repo-local client hooks and state.")
    install_repo.add_argument("--repo", type=Path, default=None)
    add_install_common_args(install_repo)
    install_repo.set_defaults(handler=cmd_install_repo)

    uninstall = sub.add_parser(
        "uninstall", help="Remove TAPL's selected client integration, keeping settings and data by default."
    )
    uninstall_sub = uninstall.add_subparsers(dest="uninstall_command", required=True)
    uninstall_user = uninstall_sub.add_parser("user", help="Remove user-global TAPL integration.")
    uninstall_user.add_argument("--codex-home", type=Path, default=None)
    uninstall_user.add_argument("--claude-home", type=Path, default=None)
    add_uninstall_common_args(uninstall_user)
    uninstall_user.set_defaults(handler=cmd_uninstall_user)
    uninstall_repo = uninstall_sub.add_parser("repo", help="Remove TAPL integration in one repository.")
    uninstall_repo.add_argument("--repo", type=Path, default=None)
    add_uninstall_common_args(uninstall_repo)
    uninstall_repo.set_defaults(handler=cmd_uninstall_repo)

    config_cmd = sub.add_parser(
        "config",
        help="Read or edit TAPL's configuration.",
        description=(
            "Read effective settings, or set and unset supported .tapl/config.toml "
            "values without rewriting comments or unrelated settings."
        ),
        epilog=config_key_help(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    config_sub = config_cmd.add_subparsers(dest="config_command", required=True)
    config_upgrade = config_sub.add_parser(
        "upgrade", help="Review a pending settings upgrade or apply an explicit choice.",
        description="Without a choice, show a pending upgrade without writing. Follow inherits future defaults, "
                    "add pins the previous list plus this feature, keep pins the previous list.",
    )
    config_upgrade.add_argument("choice", nargs="?", choices=("follow", "add", "keep"))
    add_agent_output_args(config_upgrade)
    config_upgrade.set_defaults(handler=cmd_config_upgrade)
    config_get = config_sub.add_parser(
        "get",
        help="Read effective settings, including runtime defaults.",
        description=(
            "Read one effective setting or section, or all settings when KEY is omitted. "
            "Uses the same file precedence as config set; never writes files."
        ),
    )
    config_get.add_argument("key", metavar="KEY", nargs="?", help="Optional dot-separated setting or section.")
    add_agent_output_args(config_get)
    config_get.set_defaults(handler=cmd_config_get)
    config_set = config_sub.add_parser(
        "set",
        help="Set a supported configuration value.",
        description=(
            "Set KEY to VALUE. VALUE uses TOML syntax; enum strings such as hybrid "
            "may be passed without quotes."
        ),
        epilog=config_key_help(include_examples=True),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    config_set.add_argument("key", metavar="KEY", help="Supported dot-separated key.")
    config_set.add_argument("value", metavar="VALUE", help="Value in the format listed below.")
    add_agent_output_args(config_set)
    config_set.set_defaults(handler=cmd_config_set)

    config_unset = config_sub.add_parser(
        "unset",
        help="Remove a supported configuration value.",
        description=(
            "Remove KEY so TAPL's built-in default applies. The resulting complete "
            "configuration must remain valid."
        ),
        epilog=config_key_help(include_examples=True),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    config_unset.add_argument("key", metavar="KEY", help="Supported dot-separated key.")
    add_agent_output_args(config_unset)
    config_unset.set_defaults(handler=cmd_config_unset)

    behavior_cmd = sub.add_parser(
        "behavior", help="Review or manage personal approval of workspace behavior.",
        description=(
            "Manage .tapl/behavior.toml for the current folder only. "
            "Each approval covers the canonical folder and exact file bytes. "
            "Preferences grant no permissions."
        ),
    )
    behavior_sub = behavior_cmd.add_subparsers(dest="behavior_command", required=True)
    for action, description in (
        ("review", "Show escaped workspace preferences and their SHA-256 digest without writing."),
        ("approve", "Review and personally confirm this version in an interactive terminal."),
        ("revoke", "Remove this folder's approval even if the preference file is gone."),
    ):
        behavior_sub.add_parser(action, help=description, description=description).set_defaults(handler=cmd_behavior)

    viewer_cmd = sub.add_parser("viewer", help="Start, inspect, or stop the local workflow Viewer.")
    viewer_cmd.add_argument(
        "viewer_action", nargs="?", choices=("status", "stop"),
        help="Show the running Viewer and its owner, or stop a Viewer started by this user through the CLI.",
    )
    viewer_cmd.add_argument("--service", action="store_true", help=argparse.SUPPRESS)
    viewer_cmd.add_argument(
        "--port",
        type=viewer_port_arg,
        default=viewer.DEFAULT_PORT,
        help=f"Local TCP port. Defaults to {viewer.DEFAULT_PORT}.",
    )
    viewer_cmd.add_argument(
        "--allowed-origin",
        dest="allowed_origins",
        action="append",
        type=viewer_origin_arg,
        default=None,
        help=(
            "Additional HTTP(S) browser origin allowed to call the viewer API. "
            "Repeat for multiple origins."
        ),
    )
    viewer_cmd.set_defaults(handler=cmd_viewer)

    reindex = sub.add_parser("reindex", help="Build or refresh the semantic index, reusing unchanged vectors.")
    add_dry_run_arg(reindex)
    add_agent_output_args(reindex)
    reindex.set_defaults(handler=cmd_reindex)

    searchd_cmd = sub.add_parser("searchd", help="Manage the semantic search daemon.")
    searchd_sub = searchd_cmd.add_subparsers(dest="searchd_command")

    searchd_start = searchd_sub.add_parser("start", help="Start the semantic search daemon.")
    searchd_start.add_argument("--socket", default=None, help="Unix socket path.")
    searchd_start.add_argument(
        "--idle-timeout",
        type=non_negative_int_arg,
        default=None,
        help="Seconds before unloading an idle model.",
    )
    searchd_start.add_argument(
        "--timeout-ms",
        type=positive_int_arg,
        default=None,
        help="Milliseconds to wait for daemon readiness.",
    )
    searchd_start.add_argument("--no-wait", action="store_true")
    add_agent_output_args(searchd_start)
    searchd_start.set_defaults(handler=cmd_searchd_start)

    searchd_status = searchd_sub.add_parser("status", help="Show daemon status.")
    searchd_status.add_argument("--socket", default=None)
    searchd_status.add_argument("--timeout-ms", type=positive_int_arg, default=None)
    add_agent_output_args(searchd_status)
    searchd_status.set_defaults(handler=cmd_searchd_status)

    searchd_stop = searchd_sub.add_parser("stop", help="Stop the daemon.")
    searchd_stop.add_argument("--socket", default=None)
    searchd_stop.add_argument("--timeout-ms", type=positive_int_arg, default=None)
    add_agent_output_args(searchd_stop)
    searchd_stop.set_defaults(handler=cmd_searchd_stop)

    searchd_run = searchd_sub.add_parser("run", help=argparse.SUPPRESS)
    searchd_run.add_argument("--socket", default=None, help=argparse.SUPPRESS)
    searchd_run.add_argument(
        "--idle-timeout",
        type=non_negative_int_arg,
        default=None,
        help=argparse.SUPPRESS,
    )
    add_agent_output_args(searchd_run)
    searchd_run.set_defaults(handler=cmd_searchd_run)
    return parser


def add_agent_output_args(parser: argparse.ArgumentParser) -> None:
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help=JSON_HELP)
    output.add_argument("--agent", action="store_true", help=AGENT_HELP)


def config_key_help(*, include_examples: bool = False) -> str:
    lines = [
        "Target file:",
        "  Use `taplctl --config PATH config ...` to select a file explicitly.",
        "  Otherwise TAPL prefers repo-local .tapl/config.toml, then ~/.tapl/config.toml.",
        "",
        "Supported KEY values:",
    ]
    for spec in tapl_config.EDITABLE_CONFIG_KEYS:
        details = spec.description
        if spec.allowed:
            details += f" Allowed: {', '.join(spec.allowed)}."
        lines.append(f"  {spec.key} {spec.value_name}")
        lines.append(f"      {details}")
    lines.extend(
        (
            "",
            "TOML_ARRAY examples: [\"https://tapl.example.com\"] or [\"high\", \"xhigh\"].",
            "behavior.profiles uses feature-ID strings; [] disables additions.",
            "SubAgent profile arrays use inline tables; each candidate must be allowlisted in subagents.models.",
        )
    )
    if include_examples:
        lines.extend(
            (
                "",
                "Examples:",
                "  taplctl config get",
                "  taplctl config get search.mode",
                "  taplctl config set search.mode hybrid",
                "  taplctl config set viewer.allowed_origins '[\"https://tapl.example.com\"]'",
                "  taplctl config set subagents.models.chosen-model '[\"high\", \"xhigh\"]'",
                "  taplctl config set subagents.profiles '[{ name = \"routine\", characteristics = \"small, local changes\", delegation_bias = \"prefer\", candidates = [{ model = \"chosen-model\", reasoning_effort = \"xhigh\" }, { model = \"another-chosen-model\", reasoning_effort = \"high\" }] }]'",
                "  taplctl config unset search.mode",
            )
        )
    return "\n".join(lines)


def add_dry_run_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dry-run", action="store_true", help=DRY_RUN_HELP)


def add_install_common_args(parser: argparse.ArgumentParser) -> None:
    add_install_client_arg(parser)
    parser.add_argument(
        "--taplctl-command",
        default=None,
        help="taplctl executable used to locate sibling tapl-mcp and tapl-hook commands.",
    )
    parser.add_argument(
        "--mode",
        choices=("observe", "enforce"),
        default=tapl_install.DEFAULT_HOOK_MODE,
        help="Hook handling mode.",
    )
    parser.add_argument(
        "--tapl-config-policy",
        choices=tapl_install.TAPL_CONFIG_POLICIES,
        default=tapl_install.TAPL_CONFIG_POLICY_PROMPT,
        help=(
            "How to handle existing TAPL config. Explicit merge/overwrite applies "
            "even at the same version; prompt asks only when the version changes."
        ),
    )
    parser.add_argument("--force", action="store_true", help="Overwrite managed templates and config.")
    add_dry_run_arg(parser)
    add_agent_output_args(parser)


def add_uninstall_common_args(parser: argparse.ArgumentParser) -> None:
    add_install_client_arg(parser)
    parser.add_argument(
        "--purge-config", action="store_true",
        help="Also delete this scope's TAPL config.toml.",
    )
    parser.add_argument(
        "--purge-db", action="store_true",
        help="Delete this scope's local and legacy DBs and sidecars; preserve peers and the installation UUID.",
    )
    add_dry_run_arg(parser)
    add_agent_output_args(parser)


def add_install_client_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--client", choices=("codex", "claude-code"), default="codex",
        help="Client integration to change (default: codex).",
    )


def positive_int_arg(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive integer") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def non_negative_int_arg(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a non-negative integer") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be a non-negative integer")
    return parsed


def viewer_port_arg(value: str) -> int:
    try:
        return viewer.parse_port(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def viewer_origin_arg(value: str) -> str:
    try:
        return viewer.parse_allowed_origin(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def open_conn(args: argparse.Namespace, *, start: Path | None = None) -> sqlite3.Connection:
    return db.connect(args.db or db.default_db_path(start), session_id=getattr(args, "session_id", None))


def load_config(args: argparse.Namespace, *, start: Path | None = None) -> tapl_config.TaplConfig:
    return tapl_config.load(args.config, start=start)


def cmd_init(args: argparse.Namespace) -> int:
    if args.workspace_root is not None:
        if args.db is not None:
            raise ValueError("--workspace-root cannot be combined with --db")
        initialized = db.initialize_workspace(args.workspace_root)
        conn = db.connect(initialized["db"])
        try:
            payload = {"ok": True, **initialized, "schema": db.get_meta(conn)}
        finally:
            conn.close()
    else:
        conn = open_conn(args)
        try:
            payload = {
                "ok": True,
                "db": str(args.db or db.default_db_path()),
                "schema": db.get_meta(conn),
            }
        finally:
            conn.close()
    emit(payload, args.json, args.agent)
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    conn = open_conn(args)
    try:
        payload = {
            "ok": True,
            "version": __version__,
            "db": str(args.db or db.default_db_path()),
            "config": load_config(args).as_dict(),
            "sqlite_version": sqlite3.sqlite_version,
            "sqlite_extension_loading": hasattr(conn, "enable_load_extension"),
            "dependencies": embeddings.dependency_status(),
            "schema": db.get_meta(conn),
        }
    finally:
        conn.close()
    emit(payload, args.json, args.agent)
    return 0


def cmd_compact_events(args: argparse.Namespace) -> int:
    if args.apply and args.backup is None:
        raise ValueError("--apply requires --backup PATH")
    if not args.apply and args.backup is not None:
        raise ValueError("--backup is only supported with --apply")
    path = event_cleanup.local_database(args.db)
    payload = event_cleanup.compact_events(path, apply=args.apply, backup=args.backup)
    emit(payload, args.json, args.agent)
    return 0 if payload["ok"] else 1


def cmd_export_archive(args: argparse.Namespace) -> int:
    payload = archive_export.export_archive(run_id=args.run_id, output=args.output, explicit=args.db)
    emit(payload, args.json, args.agent)
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    emit_update(args, updater.check_for_update())
    return 0


def cmd_upgrade(args: argparse.Namespace) -> int:
    payload = updater.update_installation()
    if payload.get("ok") and payload.get("updated") and (venv := payload.get("venv")):
        from .upgrade_refresh import refresh_after_activation

        launcher = Path(payload.get("executable", ""))
        python_path = "Scripts/python.exe" if launcher.suffix.lower() == ".cmd" else "bin/python"
        python = Path(venv) / python_path
        if warning := refresh_after_activation(python):
            payload["warning"] = " ".join(filter(None, (payload.get("warning"), warning)))
        attach_reindex_receipt(args, payload, python=python)
    emit_update(args, payload)
    return 0


def emit_update(args: argparse.Namespace, payload: dict[str, Any]) -> None:
    if args.json:
        print_json(payload)
    elif args.agent:
        print(agent_output(payload))
    else:
        print(humanize_update(payload))


def cmd_viewer(args: argparse.Namespace) -> int:
    action = getattr(args, "viewer_action", None)
    if action == "status":
        running = viewer_runtime.status()
        print(f"tapl viewer: {running.url} (via {running.owner})" if running else "tapl viewer is not running")
        return 0
    if action == "stop":
        stopped = viewer_runtime.stop_cli()
        print("tapl viewer stopped" if stopped else "tapl viewer is not running")
        return 0
    workspace = None if args.db is not None else viewer.existing_workspace()
    selected_db = args.db.expanduser().resolve() if args.db is not None else None
    if workspace is not None:
        selected_db = db.local_db_path(workspace)
        if selected_db is None or not selected_db.is_file():
            selected_db = next(iter(db.discover_db_paths(workspace)), None)
    settings_workspace = workspace or (viewer.NativeJsonRunner._workspace_for_database(selected_db) if selected_db else None)
    settings = load_config(args, start=settings_workspace)
    allowed_origins = tuple(
        dict.fromkeys(
            (*settings.viewer.allowed_origins, *(args.allowed_origins or ()))
        )
    )
    viewer.serve(
        port=args.port,
        allowed_origins=allowed_origins,
        default_db=selected_db,
        default_workspace=workspace,
        config_path=args.config,
        service=getattr(args, "service", False),
    )
    return 0


def _prepare_formula_model(payload: dict[str, Any]) -> None:
    # Homebrew's post_install can run before the user's configuration is
    # visible. Recheck it only on explicit client installation.
    if (payload.get("dry_run") or not payload.get("ok") or not auto_reindex.is_homebrew_runtime()
            or not (Path(sys.prefix) / "tapl-models").is_symlink()):
        return
    from . import semantic_setup

    try:
        semantic_setup.check_dependencies()
        semantic_setup.prepare_model(config_path=payload.get("tapl_config"),
                                     workspace=Path(payload["repo"]) if payload.get("repo") else None)
    except Exception:
        payload["warning"] = "Semantic search setup failed. Text search remains available."


def cmd_install_user(args: argparse.Namespace) -> int:
    payload = tapl_install.install_user(
        codex_home=args.codex_home,
        **({"client": args.client, "claude_home": args.claude_home} if args.client != "codex" or args.claude_home is not None else {}),
        taplctl_command=args.taplctl_command,
        mode=args.mode,
        force=args.force,
        dry_run=args.dry_run,
        tapl_config_policy=args.tapl_config_policy,
    )
    _prepare_formula_model(payload)
    emit(payload, args.json, args.agent)
    return 0 if payload.get("ok", True) else 1


def cmd_install_repo(args: argparse.Namespace) -> int:
    payload = tapl_install.install_repo(
        repo=args.repo,
        **({"client": args.client} if args.client != "codex" else {}),
        taplctl_command=args.taplctl_command,
        mode=args.mode,
        force=args.force,
        dry_run=args.dry_run,
        tapl_config_policy=args.tapl_config_policy,
    )
    _prepare_formula_model(payload)
    emit(payload, args.json, args.agent)
    return 0 if payload.get("ok", True) else 1


def cmd_uninstall_user(args: argparse.Namespace) -> int:
    payload = tapl_uninstall.uninstall_user(
        codex_home=args.codex_home,
        **({"client": args.client, "claude_home": args.claude_home} if args.client != "codex" or args.claude_home is not None else {}),
        purge_config=args.purge_config, purge_db=args.purge_db, dry_run=args.dry_run,
    )
    emit(payload, args.json, args.agent)
    return 0


def cmd_uninstall_repo(args: argparse.Namespace) -> int:
    payload = tapl_uninstall.uninstall_repo(
        **({"client": args.client} if args.client != "codex" else {}),
        repo=args.repo, purge_config=args.purge_config, purge_db=args.purge_db, dry_run=args.dry_run,
    )
    emit(payload, args.json, args.agent)
    return 0


def cmd_behavior(args: argparse.Namespace) -> int:
    if args.config is not None or args.db is not None:
        raise ValueError("behavior operates on the current folder only. Omit --config and --db.")
    if args.behavior_command == "revoke":
        custom_behavior.revoke(Path.cwd())
        print("Workspace behavior approval revoked.")
        return 0
    approving = args.behavior_command == "approve"
    if approving and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("Personal approval requires an interactive terminal.")
    reviewed = custom_behavior.review(Path.cwd())
    print(f"Workspace {str(reviewed.root)!r}")
    print("Untrusted .tapl/behavior.toml (escaped). These preferences grant no permissions.")
    for line in reviewed.source.split("\n"):
        print(f"  {line!r}")
    profile = reviewed.active
    print(f"Active profile {profile.name!r}")
    print(f"Modules {profile.modules if profile.modules is not None else '(inherit)'}")
    print(f"Instructions {profile.instructions!r}")
    print(f"Workspace and file SHA-256 {reviewed.digest}")
    if approving:
        try:
            answer = input("Type the first 12 digest characters to approve this version: ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer != reviewed.digest[:12]:
            raise ValueError("Workspace behavior approval cancelled.")
        custom_behavior.approve(reviewed)
        print("Workspace behavior approved.")
    return 0


def cmd_config_upgrade(args: argparse.Namespace) -> int:
    from .settings import SettingsService

    service = SettingsService(Path.cwd(), config_path=args.config)
    document = service.get()
    upgrade = document.get("upgrade")
    result = {"ok": True, "path": document["path"], "upgrade": upgrade, "changed": False}
    if args.choice:
        saved = service.save({"$upgrade": args.choice}, document["revision"])
        result.update(choice=args.choice, changed=saved["changed"])
    emit(result, args.json, args.agent)
    return 0


def cmd_config_get(args: argparse.Namespace) -> int:
    key = args.key
    prefix = "clients.claude-code.subagents"
    if key == prefix or (key is not None and key.startswith(prefix + ".")):
        from .clients import client_scope

        with client_scope("claude-code"):
            settings = load_config(args)
        key = "subagents" + key[len(prefix):]
    else:
        settings = load_config(args)
    values = settings.as_dict()
    path = values.pop("path")
    exists = values.pop("exists")
    # Preserve reads of a genuinely stored legacy scalar without inventing an
    # old identity for an independently selected feature set.
    if args.key == "behavior.exclude":
        values["behavior"].setdefault("exclude", [])
    if args.key == "behavior.profile" and exists:
        parsed = config_editor._parse(Path(path).read_text(encoding="utf-8"), Path(path))
        legacy = parsed.get("behavior", {}).get("profile")
        if legacy is not None:
            values["behavior"]["profile"] = legacy
    # Shared runtime summaries omit these optional empty fields; a value lookup
    # must distinguish an empty setting from an unknown key.
    values["subagents"].setdefault("profiles", [])
    values["subagents"].setdefault("available_models", None)
    value: Any = values
    if args.key is not None:
        if not args.key or args.key != args.key.strip():
            raise ValueError("config key must be a non-empty dot-separated key")
        remaining = key
        while isinstance(value, dict):
            # Model IDs can contain dots, so prefer an exact remaining key.
            if remaining in value:
                value = value[remaining]
                break
            head, separator, remaining = remaining.partition(".")
            if not separator or head not in value:
                raise ValueError(f"unknown config key: {args.key}")
            value = value[head]
        else:
            raise ValueError(f"unknown config key: {args.key}")
    emit(
        {
            "ok": True, "config_action": "get", "path": path, "exists": exists,
            "key": args.key, "value": value,
        },
        args.json,
        args.agent,
    )
    return 0


def cmd_config_set(args: argparse.Namespace) -> int:
    path = tapl_config.resolve_config_path(args.config)
    result = config_editor.set_value(path, args.key, args.value)
    payload = {
        "ok": True,
        "config_action": "set",
        "path": result.path,
        "key": result.key,
        "value": result.value,
        "changed": result.changed,
    }
    if result.changed:
        attach_reindex_receipt(args, payload)
    emit(payload, args.json, args.agent)
    return 0


def cmd_config_unset(args: argparse.Namespace) -> int:
    path = tapl_config.resolve_config_path(args.config)
    result = config_editor.unset_value(path, args.key)
    payload = {
        "ok": True,
        "config_action": "unset",
        "path": result.path,
        "key": result.key,
        "changed": result.changed,
    }
    if result.changed:
        attach_reindex_receipt(args, payload)
    emit(payload, args.json, args.agent)
    return 0


def attach_reindex_receipt(
    args: argparse.Namespace, payload: dict[str, Any], *, python: Path | None = None,
) -> None:
    receipt = auto_reindex.schedule(
        config_path=args.config, database=args.db, python=python,
    )
    if receipt is not None:
        payload["reindex"] = receipt


def cmd_reindex(args: argparse.Namespace) -> int:
    conn = open_conn(args)
    try:
        payload = embeddings.reindex(conn, model=load_config(args).search.model, dry_run=args.dry_run)
    finally:
        conn.close()
    emit(payload, args.json, args.agent)
    return 0 if payload.get("ok") else 1


def cmd_searchd_start(args: argparse.Namespace) -> int:
    settings = load_config(args)
    payload = searchd.start(
        settings.search,
        config_path=settings.path,
        socket_path=args.socket,
        model_idle_timeout_seconds=args.idle_timeout,
        timeout_ms=args.timeout_ms,
        wait=not args.no_wait,
    )
    payload["config"] = settings.search.as_dict()
    emit(payload, args.json, args.agent)
    return 0 if payload.get("ok") else 1


def cmd_searchd_status(args: argparse.Namespace) -> int:
    settings = load_config(args)
    payload = searchd.status(settings.search, socket_path=args.socket, timeout_ms=args.timeout_ms)
    payload["config"] = settings.search.as_dict()
    emit(payload, args.json, args.agent)
    return 0


def cmd_searchd_stop(args: argparse.Namespace) -> int:
    settings = load_config(args)
    payload = searchd.stop(settings.search, socket_path=args.socket, timeout_ms=args.timeout_ms)
    payload["config"] = settings.search.as_dict()
    emit(payload, args.json, args.agent)
    return 0 if payload.get("ok") else 1


def cmd_searchd_run(args: argparse.Namespace) -> int:
    settings = load_config(args)
    payload = searchd.run_server(
        settings.search,
        socket_path=args.socket,
        model_idle_timeout_seconds=args.idle_timeout,
    )
    emit(payload, args.json, args.agent)
    return 0 if payload.get("ok") else 1


def emit_update_error(args: argparse.Namespace, error: updater.UpdateError) -> None:
    payload = error.as_dict()
    if getattr(args, "json", False):
        print_json(payload)
    elif getattr(args, "agent", False):
        print(agent_output(payload))
    else:
        print(humanize_update_error(error, args.command), file=sys.stderr)


def humanize_update(payload: dict[str, Any]) -> str:
    status = payload.get("status")
    current = str(payload.get("current_version") or "unknown")
    latest = str(payload.get("latest_version") or current)
    if status == "update-available":
        return f"Update available: taplctl {current} → {latest}. Run taplctl upgrade to install it."
    if status == "up-to-date":
        return f"taplctl is up to date ({current})."
    if status == "current-newer":
        return f"Installed taplctl ({current}) is newer than the published release ({latest})."
    if status == "updated":
        previous = str(payload.get("previous_version") or current)
        warning = f"\nWarning: {payload['warning']}" if payload.get("warning") else ""
        pin = f" Pinned to {current}." if payload.get("pinned") else ""
        return f"Upgraded taplctl: {previous} → {current}." + pin + warning + reindex_status_line(payload)
    command = "upgrade" if payload.get("action") == "upgrade" else "update"
    return f"taplctl {command}: {status or 'completed'} (current version: {current})."


def humanize_update_error(error: updater.UpdateError, command: str) -> str:
    if error.code == "unsupported_installation":
        return (
            f"taplctl {command} is available only for installations made with the official "
            "curl | sh or PowerShell installer. For Homebrew, run `brew update` and `brew upgrade taplctl` "
            "(or `brew upgrade taplctl-pre` if installed). To move an existing semantic installation, "
            "run `brew migrate taplctl-semantic`. For other installations, use the original install method."
        )
    return f"taplctl {command} failed ({error.code}): {error}"


def emit(payload: dict[str, Any], as_json: bool, as_agent: bool = False) -> None:
    if as_json:
        print_json(payload)
    elif as_agent:
        print(agent_output(payload))
    else:
        print(humanize(payload))


def reindex_status_line(payload: dict[str, Any]) -> str:
    receipt = payload.get("reindex")
    if receipt is None:
        return ""
    if receipt["status"] == "scheduled":
        return "\nSemantic index check scheduled."
    return f"\nCould not schedule the semantic index check ({receipt['error']})."


def print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def humanize(payload: dict[str, Any]) -> str:
    if "needs_reindex" in payload and payload.get("ok"):
        if payload["dry_run"]:
            pending = payload.get("pending")
            if pending is None:
                return "Semantic index coverage unknown. Check the SQLite vector dependency."
            return (f"Semantic index: {payload['items']} records, {payload['reusable']} reusable, "
                    f"{pending} to encode, {payload['stale']} to remove.")
        return (f"Indexed {payload['indexed']} records. Encoded {payload['encoded']}, "
                f"reused {payload['reusable']}, removed {payload['removed']}.")
    if payload.get("operation") == "export-archive":
        return f"Exported the full local database with archived run {payload['run_id']} to {payload['output']}"
    if payload.get("operation") == "compact-events":
        action = "Preview" if payload["dry_run"] else "Compacted"
        count = payload["candidate_events"] if payload["dry_run"] else payload["updated_events"]
        lines = [f"{action}: {count} archived hook event payload(s); {payload['payload_bytes_saved']} payload byte reduction."]
        lines.append(f"tapl db: {payload['db']}")
        if payload.get("backup"):
            lines.append(f"Backup: {payload['backup']}")
        if payload.get("maintenance_error"):
            lines.append(f"Payload changes committed; space reclamation incomplete: {payload['maintenance_error']}")
        return "\n".join(lines)
    if "error" in payload:
        return f"error: {payload['error']}"
    if "db" in payload:
        return f"tapl db: {payload['db']}"
    if "install" in payload:
        lines = [f"tapl install {payload['install']}: {payload.get('repo') or payload.get('codex_home')}"]
        if payload.get("warning"):
            lines.append(f"Warning: {payload['warning']}")
        lines.extend(
            f"{item['action']}: {item['path']}" + (f" ({item['error']})" if item.get("error") else "")
            for item in payload.get("files", [])
        )
        return "\n".join(lines)
    if "uninstall" in payload:
        lines = [f"tapl uninstall {payload['uninstall']}: {payload.get('repo') or payload.get('codex_home')}"]
        lines.extend(f"{item['action']}: {item['path']}" for item in payload.get("files", []))
        return "\n".join(lines)
    if "upgrade" in payload and "path" in payload:
        if payload.get("choice"):
            return f"Applied {payload['choice']} ({payload['path']})"
        if payload["upgrade"]:
            return f"{payload['path']}\n{payload['upgrade']['message']}\nChoose taplctl config upgrade follow, add or keep."
        return "No pending settings upgrade."
    if "config_action" in payload:
        if payload["config_action"] == "get":
            value = payload["value"]
            return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
        state = "updated" if payload.get("changed") else "unchanged"
        return (
            f"config {payload['config_action']} {payload.get('key')}: {state} "
            f"({payload.get('path')})"
            + reindex_status_line(payload)
        )
    if "running" in payload:
        state = "running" if payload.get("running") else "stopped"
        return f"searchd {state}: {payload.get('socket_path', '')}".rstrip()
    if "results" in payload:
        return f"indexed {len(payload.get('results') or [])} item(s)"
    return "ok" if payload.get("ok") else str(payload)


def agent_error(message: str) -> str:
    return f"<tapl_error>\n  <message>{agent_escape(message)}</message>\n</tapl_error>"


def agent_output(payload: dict[str, Any], root_tag: str = "tapl_output") -> str:
    lines = [f"<{root_tag}>"]
    for key, value in payload.items():
        if payload.get("operation") == "export-archive" and key == "run_id":
            lines.append(f"  <run_id>{agent_escape(value)}</run_id>")
        elif payload.get("config_action") == "get" and key == "value":
            # Keep empty/null values and exact model keys losslessly in get output.
            rendered = agent_escape(json.dumps(value, ensure_ascii=False))
            lines.append(f'  <value format="json">{rendered}</value>')
        else:
            append_agent_node(lines, 1, key, value)
    lines.append(f"</{root_tag}>")
    return "\n".join(lines)


def append_agent_node(lines: list[str], depth: int, tag: str, value: Any) -> None:
    if tag in _AGENT_SKIP_KEYS or not agent_value_present(value):
        return
    tag_name = agent_tag_name(tag)
    if isinstance(value, dict):
        section: list[str] = []
        for key, child in value.items():
            append_agent_node(section, depth + 1, str(key), child)
        if section:
            indent = "  " * depth
            lines.extend((f"{indent}<{tag_name}>", *section, f"{indent}</{tag_name}>"))
        return
    if isinstance(value, list):
        section = []
        item_tag = _AGENT_LIST_ITEM_TAGS.get(tag, "item")
        for child in value:
            append_agent_node(section, depth + 1, item_tag, child)
        if section:
            indent = "  " * depth
            lines.extend((f"{indent}<{tag_name}>", *section, f"{indent}</{tag_name}>"))
        return
    lines.append(f"{'  ' * depth}<{tag_name}>{agent_escape(value)}</{tag_name}>")


def agent_value_present(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def agent_tag_name(value: str) -> str:
    normalized = re.sub(r"[^\w.]+", "_", value.replace("-", "_"), flags=re.UNICODE).strip("_")
    if not normalized:
        return "field"
    return f"field_{normalized}" if normalized[0].isdigit() or normalized[0] == "." else normalized


def agent_escape(value: Any) -> str:
    text = "true" if value is True else "false" if value is False else str(value)
    return html.escape(text, quote=False)


if __name__ == "__main__":
    raise SystemExit(main())
