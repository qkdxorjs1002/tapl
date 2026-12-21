"""Dedicated, self-contained command-line entry point for TAPL hook events."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any

from . import config as tapl_config
from . import auto_reindex, db, hooks
from . import install as tapl_install
from .command_runtime import configure_stdio
from .clients import CLIENTS, client_scope, current_client, session_key, validate_session_key
from .session_workspace import resolve_hook_workspace


JSON_HELP = "Print JSON output."
AGENT_HELP = "Print agent-optimized XML-like output."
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
    "active_batches": "batch",
    "active_executions": "execution",
    "approvals": "approval",
    "archives": "archive",
    "executions": "execution",
    "files": "file",
    "findings": "finding",
    "instructions": "instruction",
    "issues": "issue",
    "items": "item",
    "next_actions": "next_action",
    "plans": "plan",
    "recipes": "recipe",
    "recommendations": "recommendation",
    "results": "result",
    "tasks": "task",
    "updated_fields": "field",
    "validation_issues": "validation_issue",
    "workflow_guidance": "guidance",
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tapl-hook",
        description="Handle one client hook event through TAPL.",
    )
    parser.add_argument("--client", choices=CLIENTS, default=None, help="Host client (default: TAPL_CLIENT or codex).")
    parser.add_argument("--event", required=True, help="Client hook event name.")
    parser.add_argument(
        "--mode",
        choices=("observe", "enforce"),
        default="observe",
        help="Hook handling mode.",
    )
    parser.add_argument("--tool", default=None, help="Tool name for tool hook events.")
    parser.add_argument(
        "--db", type=Path, default=None,
        help="Optional DB path; must match this installation's local DB in the selected workspace.",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to tapl TOML config.")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help=JSON_HELP)
    output.add_argument("--agent", action="store_true", help=AGENT_HELP)
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        with client_scope(args.client or current_client()):
            args.resolved_client = current_client()
            return _handle_hook(args)
    except Exception as exc:
        if getattr(args, "resolved_client", args.client) == "claude-code":
            return _emit_claude_error(args, str(exc))
        payload = getattr(args, "hook_payload", {})
        if args.event == "PreToolUse" and args.mode == "enforce" and not (args.json or args.agent):
            if hooks.is_durable_tool(args.tool or hooks.infer_tool_name(payload), payload):
                outcome = {"event": args.event, "block": True, "message": f"TAPL could not verify execution: {exc}"}
                _emit_outcome(outcome, as_json=False, as_agent=False)
                return 0
        _emit_error(str(exc), as_json=args.json, as_agent=args.agent)
        return 1


def _handle_hook(args: argparse.Namespace) -> int:
    payload = _read_stdin_payload()
    args.hook_payload = payload
    args.stop_hook_active = payload.get("stop_hook_active") is True
    if current_client() == "claude-code":
        hooks.validate_claude_payload(payload, event=args.event, tool=args.tool)
    owner = validate_session_key(session_key(payload.get("session_id", "")))
    start = resolve_hook_workspace(payload, client=current_client(), fallback=_payload_cwd(payload))
    # An interrupt has a short deadline and can only clean up existing work.
    # Do not initialize a workspace, migrate old state or refresh an install.
    interrupt = args.event == "Interrupt"
    db_path = db.local_db_path(start, create_identity=not interrupt)
    if args.db is not None and (db_path is None or args.db.expanduser().resolve() != db_path.resolve()):
        raise ValueError(f"Hook --db must match the selected workspace database: {db_path}")
    workspace: dict[str, Any] | None = None
    if interrupt:
        if not owner or db_path is None or not db_path.is_file():
            _emit_outcome({"ok": True, "event": args.event, "block": False, "session_id": owner},
                          as_json=args.json, as_agent=args.agent)
            return 0
        settings = None
        conn = db.connect(db_path, session_id=owner, existing_only=True)
    else:
        db_path = db.default_db_path(start)
        if args.db is None and args.config is None:
            start, workspace = _initialize_workspace(start)
            refresh_options = {"client": "claude-code"} if current_client() == "claude-code" else {}
            tapl_install.auto_install_if_needed(start=start, mode=args.mode, **refresh_options)
        settings = tapl_config.load(args.config, start=start)
        conn = db.connect(db_path, session_id=owner)
    try:
        if interrupt:
            conn.execute("PRAGMA busy_timeout = 1000")
        outcome = hooks.handle_event(
            conn,
            event=args.event,
            mode=args.mode,
            tool=args.tool,
            payload=payload,
            tapl_settings=settings,
        )
    finally:
        conn.close()

    if outcome.get("archive"):
        auto_reindex.after_archive(start, db_path, config_path=args.config)
    if workspace is not None:
        outcome["workspace"] = workspace
    _emit_outcome(outcome, as_json=args.json, as_agent=args.agent)
    if current_client() == "claude-code" and not (args.json or args.agent):
        # Claude's JSON hook protocol is parsed only for a successful command.
        return 0
    if args.event == "PreToolUse" and not (args.json or args.agent):
        # Codex parses native permission decisions when the hook exits zero.
        return 0
    # Codex may launch hooks through PowerShell -Command, which converts native
    # exit code 2 to 1. Windows Stop hooks use Codex's supported JSON block
    # protocol with exit 0 instead. Explicit diagnostic output keeps its CLI API.
    if sys.platform == "win32" and not (args.json or args.agent):
        return 0
    return 2 if outcome.get("block") else 0


def _read_stdin_payload() -> dict[str, Any]:
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}
    return parsed if isinstance(parsed, dict) else {}


def _payload_cwd(payload: dict[str, Any]) -> Path:
    value = payload.get("cwd")
    if not isinstance(value, str) or not value.strip() or not Path(value).is_absolute():
        raise ValueError("Hook payload must include an absolute working directory in cwd")
    start = Path(value).resolve()
    if not start.is_dir():
        raise ValueError(f"Hook cwd must be an existing directory: {start}")
    return start


def _initialize_workspace(start: Path) -> tuple[Path, dict[str, Any]]:
    initialized = db.initialize_workspace(start)
    return Path(initialized["workspace_root"]), initialized


def _emit_outcome(outcome: dict[str, Any], *, as_json: bool, as_agent: bool) -> None:
    if as_json:
        _print_json(outcome)
        return
    if as_agent:
        print(_agent_output(outcome, "tapl_hook_event"))
        return
    if current_client() == "claude-code":
        native = claude_hook_output(outcome)
        if native:
            _print_json(native)
        return
    event = outcome.get("event")
    if event in {"PreToolUse", "SessionStart"}:
        message = outcome.get("message")
        specific = {"hookEventName": event}
        if outcome.get("block"):
            specific.update(permissionDecision="deny", permissionDecisionReason=message or "TAPL blocked this tool.")
        elif message:
            specific["additionalContext"] = message
        if len(specific) > 1:
            _print_json({"hookSpecificOutput": specific})
        return
    if event == "PostCompact":
        # Its native output schema has no additionalContext. The compact-only
        # SessionStart hook delivers the recorded guidance to the model.
        return
    if sys.platform == "win32" and outcome.get("block"):
        _print_json({"decision": "block", "reason": outcome.get("message") or "tapl blocked this hook."})
        return
    if event == "Stop":
        if outcome.get("block"):
            _print_json(
                {
                    "decision": "block",
                    "reason": outcome.get("message") or "tapl blocked Stop hook.",
                }
            )
        return
    if outcome.get("message"):
        print(outcome["message"], file=sys.stderr if outcome.get("block") else sys.stdout)


def claude_hook_output(outcome: dict[str, Any]) -> dict[str, Any]:
    """Translate workflow advice to Claude's event-specific hook protocol."""
    event = outcome.get("event")
    message = outcome.get("message") or ""
    if event == "Stop":
        return {"decision": "block", "reason": message or "TAPL work remains."} if outcome.get("block") else {}
    specific: dict[str, Any] = {"hookEventName": event}
    if message:
        specific["additionalContext"] = message
    if outcome.get("block"):
        if event == "PreToolUse":
            # TAPL never grants permissions: successful validation leaves the
            # host's normal permission checks in control.
            specific.update(permissionDecision="deny", permissionDecisionReason=message or "TAPL blocked this tool.")
        elif event == "UserPromptSubmit":
            return {"decision": "block", "reason": message or "TAPL blocked this prompt."}
    return {"hookSpecificOutput": specific} if len(specific) > 1 else {}


def _emit_claude_error(args: argparse.Namespace, message: str) -> int:
    if args.json or args.agent:
        _emit_error(message, as_json=args.json, as_agent=args.agent)
        return 1
    print(f"tapl-hook: {message}", file=sys.stderr)
    if args.mode == "enforce" and args.event in {"PreToolUse", "UserPromptSubmit", "Stop"}:
        if args.event == "Stop" and getattr(args, "stop_hook_active", False):
            return 0
        _print_json(claude_hook_output({"event": args.event, "block": True, "message": f"TAPL hook failed: {message}"}))
        return 0
    # Observe failures do not veto a host operation. A non-blocking failure is
    # still visible through the hook's stderr diagnostics.
    return 1


def _emit_error(message: str, *, as_json: bool, as_agent: bool) -> None:
    if as_json:
        _print_json({"ok": False, "error": message})
    elif as_agent:
        print(f"<tapl_error>\n  <message>{_agent_escape(message)}</message>\n</tapl_error>")
    else:
        print(f"tapl-hook: {message}", file=sys.stderr)


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _agent_output(payload: dict[str, Any], root_tag: str) -> str:
    lines = [f"<{root_tag}>"]
    for key, value in payload.items():
        _append_agent_node(lines, 1, key, value)
    lines.append(f"</{root_tag}>")
    return "\n".join(lines)


def _append_agent_node(lines: list[str], depth: int, tag: str, value: Any) -> None:
    if tag in _AGENT_SKIP_KEYS or not _agent_value_present(value):
        return
    tag_name = _agent_tag_name(tag)
    if isinstance(value, dict):
        section: list[str] = []
        for key, child in value.items():
            _append_agent_node(section, depth + 1, str(key), child)
        if section:
            indent = "  " * depth
            lines.extend((f"{indent}<{tag_name}>", *section, f"{indent}</{tag_name}>"))
        return
    if isinstance(value, list):
        section = []
        item_tag = _AGENT_LIST_ITEM_TAGS.get(tag, "item")
        for child in value:
            _append_agent_node(section, depth + 1, item_tag, child)
        if section:
            indent = "  " * depth
            lines.extend((f"{indent}<{tag_name}>", *section, f"{indent}</{tag_name}>"))
        return
    lines.append(f"{'  ' * depth}<{tag_name}>{_agent_escape(value)}</{tag_name}>")


def _agent_value_present(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def _agent_tag_name(value: str) -> str:
    normalized = re.sub(r"[^\w.]+", "_", value.replace("-", "_"), flags=re.UNICODE).strip("_")
    if not normalized:
        return "field"
    return f"field_{normalized}" if normalized[0].isdigit() or normalized[0] == "." else normalized


def _agent_escape(value: Any) -> str:
    text = "true" if value is True else "false" if value is False else str(value)
    return html.escape(text, quote=False)


if __name__ == "__main__":
    raise SystemExit(main())
