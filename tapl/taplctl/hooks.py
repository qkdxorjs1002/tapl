"""Client hook event handling for tapl."""

from __future__ import annotations

from contextlib import nullcontext
import re
import shlex
import sqlite3
from typing import Any

from . import config as tapl_config, context as tapl_context, db, prompt as tapl_prompt, validation
from . import observations, requirements, workflow_engine, workflow_rules
from .clients import client_scope, current_client, resolve_client, session_key, validate_session_key
from .event_payloads import hook_event_payload, turn_digest


DURABLE_TOOLS = {"apply_patch", "Edit", "Write", "MultiEdit", "NotebookEdit"}
CLAUDE_EVENTS = {"SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop"}
FILE_WRITE_COMMANDS = {
    "apply_patch", "chmod", "chown", "cp", "install", "ln", "mkdir", "mv", "patch",
    "rm", "rmdir", "tee", "touch", "truncate",
}
GIT_WRITE_COMMANDS = {
    "add", "am", "apply", "checkout", "cherry-pick", "clean", "clone", "commit", "fetch",
    "gc", "init", "merge", "mv", "pull", "push", "rebase", "repack", "reset", "restore",
    "revert", "rm", "switch", "update-index", "update-ref",
}
GIT_GLOBAL_OPTIONS_WITH_VALUE = {"-C", "-c", "--config-env", "--git-dir", "--namespace", "--work-tree"}
GIT_BRANCH_WRITE_FLAGS = {
    "-c", "-C", "-d", "-D", "-f", "-m", "-M", "-t", "-u", "--copy", "--delete",
    "--edit-description", "--force", "--move", "--no-track", "--set-upstream-to",
    "--track", "--unset-upstream",
}
EXTERNAL_RESEARCH_HINTS = (
    "web.run",
    "search_query",
    "image_query",
    "websearch",
    "webfetch",
    "browser",
    "docs",
    "documentation",
)
EXTERNAL_BASH_HINTS = (
    "curl ",
    "wget ",
)


def handle_event(
    conn: sqlite3.Connection,
    *,
    event: str,
    mode: str,
    tool: str | None,
    payload: dict[str, Any],
    tapl_settings: tapl_config.TaplConfig | None = None,
    client: str | None = None,
) -> dict[str, Any]:
    with client_scope(resolve_client(client)):
        if current_client() == "claude-code":
            validate_claude_payload(payload, event=event, tool=tool)
        return _handle_scoped_event(conn, event=event, mode=mode, tool=tool, payload=payload, tapl_settings=tapl_settings)


def validate_claude_payload(payload: dict[str, Any], *, event: str, tool: str | None = None) -> None:
    """Reject incomplete identities before touching root workflow state."""
    if event not in CLAUDE_EVENTS:
        raise ValueError(f"Unsupported Claude Code hook event: {event}")
    if not isinstance(payload, dict) or not session_key(payload.get("session_id")):
        raise ValueError("Claude Code hook payload must include a nonempty session_id")
    if payload.get("hook_event_name", event) != event:
        raise ValueError("Claude Code hook_event_name does not match --event")
    if "agent_id" in payload and (not isinstance(payload["agent_id"], str) or not payload["agent_id"].strip()):
        raise ValueError("Claude Code agent_id must be a nonempty string when supplied")
    if "stop_hook_active" in payload and not isinstance(payload["stop_hook_active"], bool):
        raise ValueError("Claude Code stop_hook_active must be a boolean")
    if event in {"PreToolUse", "PostToolUse"}:
        if not (tool or infer_tool_name(payload)) or not isinstance(payload.get("tool_input"), dict):
            raise ValueError("Claude Code tool hook payload must include tool_name and object tool_input")


def _handle_scoped_event(
    conn: sqlite3.Connection, *, event: str, mode: str, tool: str | None,
    payload: dict[str, Any], tapl_settings: tapl_config.TaplConfig | None,
) -> dict[str, Any]:
    # A direct API caller may reuse an initially unscoped connection for
    # several hook payloads. Restore that caller's binding after each event.
    previous_session_id = db.connection_session_id(conn)
    if "session_id" in payload:
        db.bind_session(conn, validate_session_key(session_key(payload["session_id"])))
    try:
        # Match the latest prompt and settle its RUN under the same writer lock.
        lifecycle = event in {"UserPromptSubmit", "Stop", "Interrupt"}
        with db.write_transaction(conn) if lifecycle else nullcontext():
            if event == "Interrupt":
                result = {"ok": True, "event": event, "mode": mode, "block": False,
                          "session_id": db.connection_session_id(conn), "message": ""}
                target = workflow_engine.interrupt_target(conn, payload)
                if target and db.delete_empty_interrupted_run(conn, target):
                    result["deleted_run_id"] = target
                    db.record_event(conn, event_type=event, mode=mode, commit=False,
                                    payload={"deleted_run_id": target})
                return result
            return _handle_event(
                conn, event=event, mode=mode, tool=tool, payload=payload,
                tapl_settings=tapl_settings,
            )
    finally:
        if isinstance(conn, db.WorkflowConnection):
            conn.tapl_session_id = previous_session_id


def _handle_event(
    conn: sqlite3.Connection,
    *,
    event: str,
    mode: str,
    tool: str | None,
    payload: dict[str, Any],
    tapl_settings: tapl_config.TaplConfig | None = None,
) -> dict[str, Any]:
    resolved_settings = tapl_settings or tapl_config.TaplConfig(path="", exists=False)
    authoring_detail = resolved_settings.workflow.authoring_detail
    authoring_policy: dict[str, Any] | None = None
    tool_name = tool or infer_tool_name(payload)
    message = ""
    block = False
    context_packet: dict[str, Any] | None = None
    record_run_id: str | None = None
    archive: sqlite3.Row | None = None
    policy_update: dict[str, Any] = {}
    claude = current_client() == "claude-code"
    helper = "agent_id" in payload

    prompt_event = None
    if event == "UserPromptSubmit" and workflow_engine.root_lifecycle_event(payload, event):
        fresh = db.active_run(conn) is None
        run = db.ensure_active_run(conn, request_summary=db.DEFAULT_REQUEST_SUMMARY)
        binding = hook_event_payload(event, payload)
        if (fresh and not run["split_group_id"] and payload.get("session_id")
                and isinstance(payload.get("turn_id"), str) and payload["turn_id"].strip()):
            binding["direct_reply"] = True
        # Bind the incoming turn before rendering any workflow guidance.
        # The event and final reminder share the lifecycle's writer transaction.
        prompt_event = db.record_event(
            conn, event_type=event, tool_name=tool_name, mode=mode,
            payload=binding, commit=False,
        )
    elif event in observations.TOOL_EVENTS:
        db.exclude_direct_reply(conn, turn_digest(payload))

    compact_start = event == "SessionStart" and payload.get("source") == "compact"
    if not claude and (event == "PostCompact" or compact_start):
        message = compact_resume_message(conn)
    elif event in {"SessionStart", "UserPromptSubmit"}:
        context_packet = tapl_context.build_context(
            conn,
            event=event,
            settings=resolved_settings,
            payload=payload,
        )
        authoring_policy = context_packet["authoring_policy"]
        message = combine_messages(message, tapl_context.format_context(context_packet))

    if event == "PreToolUse" and is_durable_tool(tool_name, payload):
        decision = workflow_engine.decide(conn, resolved_settings, for_edit=True)
        authoring_policy = decision.state["authoring_policy"]
        record_run_id = (decision.state["active_run"] or {}).get("id")
        message = decision.execution_error or ""
        if decision.state["tasks"]:
            message = combine_messages(message, validation.format_issues(decision.check))
        block = mode == "enforce" and not decision.edit_allowed

    if event == "PostToolUse" and is_external_research_tool(tool_name, payload):
        message = combine_messages(message, tapl_context.external_findings_guidance())

    target = workflow_engine.StopTarget.STALE
    if event == "Stop":
        target = workflow_engine.stop_target(conn, payload)
        if (target == workflow_engine.StopTarget.CURRENT and payload.get("session_id")
                and isinstance(payload.get("last_assistant_message"), str)
                and payload["last_assistant_message"].strip()
                and db.record_direct_reply(conn, turn_digest(payload))):
            return {
                "ok": True, "block": False, "event": event, "mode": mode,
                "session_id": db.connection_session_id(conn), "direct_answer_handled": True,
                "message": "", "authoring_policy": tapl_config.authoring_policy(authoring_detail, None),
                **({"client": "claude-code", "agent_role": "root"} if claude else {}),
            }
    ignore_event = (event == "UserPromptSubmit" and prompt_event is None) or (
        event == "Stop" and target == workflow_engine.StopTarget.STALE
    )
    if event == "Stop" and not ignore_event:
        decision = workflow_engine.decide(conn, resolved_settings, for_stop=True)
        state = decision.state
        active = state["active_run"]
        authoring_policy = state["authoring_policy"]
        record_run_id = active["id"]
        active_batches = state["active_batches"]
        active_executions = state["active_executions"]
        awaiting_user = decision.awaiting_user
        remaining = state.get("incomplete_tasks", 0)
        if remaining and not awaiting_user:
            message = tapl_prompt.stop_remaining_tasks_message(remaining)
            block = mode == "enforce"
        if active_batches:
            message = combine_messages(
                message,
                tapl_prompt.stop_active_executions_message(len(active_executions)),
            )
            block = mode == "enforce"
        check = decision.check
        issue_message = validation.format_issues(check)
        if issue_message:
            message = combine_messages(message, issue_message)
        if check["errors"] and mode == "enforce" and not awaiting_user:
            block = True
        if workflow_rules.review_pending(state):
            message = combine_messages(message, workflow_rules.REVIEW_GUIDANCE)
            block = mode == "enforce"
        if target == workflow_engine.StopTarget.CURRENT and should_auto_archive_on_stop(state, check, block, payload):
            archive = db.archive_active_run(
                conn,
                expected_run_id=active["id"], slug=auto_archive_slug(active),
                memory_review_enabled=resolved_settings.recall.enabled,
                summary=auto_archive_summary(state, final_result=stop_result_summary(payload)),
            )
            message = combine_messages(
                message,
                tapl_prompt.archived_completed_run_message(str(archive["slug"])),
            )
            next_run = db.active_run(conn)
            policy_update = tapl_prompt.run_policy_update(
                resolved_settings, active, db.workflow_run_to_dict(next_run),
            )
            authoring_policy = policy_update["authoring_policy"]
            if policy_update.get("policy_refresh_required"):
                message = combine_messages(message, policy_update["recommendations"][0]["reason"])

    if authoring_policy is None:
        active = db.active_run(conn)
        if active and not ignore_event:
            record_run_id = active["id"]
        authoring_policy = tapl_config.authoring_policy(
            authoring_detail, active["workflow_mode"] if active is not None else None,
        )
    if event in observations.TOOL_EVENTS or (event == "Stop" and ignore_event):
        observations.record(conn, run_id=record_run_id, event=event, tool=tool_name, mode=mode, message=message)
    elif prompt_event is not None:
        conn.execute("UPDATE events SET message=? WHERE id=?", (message, prompt_event))
    elif not ignore_event:
        db.record_event(
            conn, event_type=event, tool_name=tool_name, mode=mode,
            payload=hook_event_payload(event, payload), message=message, run_id=record_run_id,
            commit=event not in {"UserPromptSubmit", "Stop"},
        )
    outcome = {
        "ok": not block,
        "block": block,
        "event": event,
        "session_id": db.connection_session_id(conn),
        "mode": mode,
        "authoring_policy": authoring_policy,
        "tool": tool_name,
        "message": message,
        **policy_update,
    }
    if claude:
        outcome.update(client="claude-code", agent_role="helper" if helper else "root")
    if context_packet is not None:
        outcome["context"] = context_packet
    if archive is not None:
        outcome["archive"] = db.row_to_dict(archive)
    return outcome


def combine_messages(*messages: str) -> str:
    return "\n".join(message for message in messages if message)


def compact_resume_message(conn: sqlite3.Connection) -> str:
    state = db.status_payload(conn)
    active = state.get("active_run")
    lines = [tapl_prompt.post_compact_guidance(), f"Current session_id: {db.connection_session_id(conn)!r}."]
    if not active:
        return "\n".join([*lines, "No active RUN."])
    lines.append(f"Active RUN: {active['id']}.")
    if reminder := requirements.reminder(state):
        lines.append(reminder)
    execution_ids = {
        item["task_id"]: item["execution_id"] for item in state["active_executions"]
    }
    started = [
        task["stable_id"] for task in state["tasks"] if task["status"] == "In Progress"
    ]
    if started:
        listed = [
            f"{task_id} ({execution_ids[task_id]})" if task_id in execution_ids else task_id
            for task_id in started[:4]
        ]
        if len(started) > 4:
            listed.append(f"{len(started) - 4} more")
        lines.append(f"Started TASKs: {', '.join(listed)}.")
    return "\n".join(lines)


def should_auto_archive_on_stop(
    state: dict[str, Any], check: dict[str, Any], block: bool, payload: dict[str, Any] | None = None,
) -> bool:
    return workflow_engine.can_auto_archive(
        state, check, blocked=block, has_reply=bool(stop_result_summary(payload or {})),
    )


def auto_archive_slug(active_run: dict[str, Any] | None) -> str:
    source = ""
    if active_run:
        source = str(active_run.get("request_summary") or active_run.get("slug") or "")
    slug = re.sub(r"[^a-zA-Z0-9가-힣_-]+", "-", source.strip()).strip("-").lower()
    return slug[:80].strip("-") or "completed-run"


def auto_archive_summary(state: dict[str, Any], *, final_result: str = "") -> str:
    active_run = state.get("active_run") if isinstance(state.get("active_run"), dict) else None
    request = str(active_run.get("request_summary") or "").strip() if active_run else ""
    run_result = str(active_run.get("result_summary") or "").strip() if active_run else ""
    result = run_result or final_result.strip()
    plans = state.get("plans") if isinstance(state.get("plans"), list) else []
    tasks = state.get("tasks") if isinstance(state.get("tasks"), list) else []
    completed_tasks = [task for task in tasks if task.get("status") == "Completed"]
    remaining = int(state.get("incomplete_tasks") or 0)

    return compact_text(
        tapl_prompt.archive_summary(
            request=request,
            result=result,
            selected_plan=summarize_items(plans, fallback="None"),
            completed_tasks=summarize_items(completed_tasks, fallback="None", include_result=True),
            verification=summarize_verification(completed_tasks),
            remaining=remaining,
        ),
        limit=1000,
    )


def summarize_items(items: list[dict[str, Any]], *, fallback: str, include_result: bool = False) -> str:
    if not items:
        return fallback
    summaries: list[str] = []
    for item in items[:4]:
        label = " ".join(str(part) for part in (item.get("stable_id"), item.get("title")) if part).strip()
        result = str(item.get("result") or "").strip() if include_result else ""
        summaries.append(f"{label}: {result}" if result else label)
    if len(items) > 4:
        summaries.append(f"+{len(items) - 4} more")
    return ", ".join(summaries)


def summarize_verification(tasks: list[dict[str, Any]]) -> str:
    values = []
    for task in tasks:
        verification = str(task.get("verification") or "").strip()
        if verification and verification not in values:
            values.append(verification)
    return ", ".join(values[:4]) if values else "Not recorded"


def stop_result_summary(payload: dict[str, Any]) -> str:
    for key in (
        "last_assistant_message",
        "result",
        "final_result",
        "final_message",
        "assistant_response",
        "response",
        "output",
        "summary",
    ):
        if key in payload:
            text = payload_text(payload.get(key))
            if text:
                return compact_text(text, limit=500)
    return ""

def payload_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        for item in reversed(value):
            text = payload_text(item)
            if text:
                return text
    if isinstance(value, dict):
        for key in ("content", "text", "message", "result", "summary", "output"):
            if key in value:
                text = payload_text(value.get(key))
                if text:
                    return text
    return ""


def compact_text(text: str, *, limit: int) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3].rstrip() + "..."


def infer_tool_name(payload: dict[str, Any]) -> str | None:
    for key in ("tool_name", "toolName", "tool", "name"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            nested = value.get("name")
            if isinstance(nested, str):
                return nested
    return None


def is_durable_tool(tool_name: str | None, payload: dict[str, Any]) -> bool:
    if tool_name in DURABLE_TOOLS:
        return True
    return tool_name == "Bash" and shell_writes(payload_command(payload))


def shell_writes(command: str) -> bool:
    """Identify direct writes in ordinary shell commands; this is not a shell sandbox."""
    separators = "\n;|&()"
    lexer = shlex.shlex(command, posix=False, punctuation_chars=separators + "<>")
    lexer.whitespace = " \r\t"
    lexer.whitespace_split = True
    lexer.commenters = ""
    argv: list[str] = []
    in_comment = False
    try:
        for token in lexer:
            if all(char in separators for char in token):
                if shell_argv_writes(argv):
                    return True
                argv = []
                in_comment = in_comment and "\n" not in token
            elif token.startswith("#") or in_comment:
                in_comment = True
            elif ">" in token and all(char in "<>&|" for char in token):
                target = next(lexer, "")
                if target not in {"/dev/null", "NUL"} and not (
                    token == ">&" and (target.isdigit() or target == "-")
                ):
                    return True
            else:
                argv.append(token)
    except ValueError:
        # A malformed shell command cannot be reliably split into arguments.
        return False
    return shell_argv_writes(argv)


def shell_argv_writes(argv: list[str]) -> bool:
    for index, word in enumerate(argv):
        word = word.strip("\"'")
        if word in {"command", "env", "exec", "--"} or re.match(r"[A-Za-z_][A-Za-z0-9_]*=", word):
            continue
        executable = re.split(r"[/\\]", word)[-1]
        arguments = [arg.strip("\"'") for arg in argv[index + 1:]]
        if executable in {"git", "git.exe"}:
            return git_writes(arguments)
        if executable == "sed":
            for arg in arguments:
                if arg == "--":
                    break
                if arg.startswith(("-i", "--in-place")):
                    return True
            return False
        if executable in {"node", "npm", "python"} or re.fullmatch(r"python3(?:\.\d+)?", executable):
            # Shell hooks cannot determine the effects of an arbitrary script.
            return not arguments or arguments[0] not in {"-h", "--help", "-V", "--version"}
        return executable in FILE_WRITE_COMMANDS
    return False


def git_writes(argv: list[str]) -> bool:
    # Git options are case-sensitive: -C changes directories, -c sets config,
    # and branch flags such as -D and -M are mutating even in upper case.
    options = iter(argv)
    for subcommand in options:
        if not subcommand.startswith("-"):
            break
        if subcommand in GIT_GLOBAL_OPTIONS_WITH_VALUE:
            next(options, None)
    else:
        return False
    args = list(options)
    if args[:1] == ["--help"]:
        return False
    if subcommand in GIT_WRITE_COMMANDS:
        return True
    if subcommand == "branch":
        return any(arg.partition("=")[0] in GIT_BRANCH_WRITE_FLAGS for arg in args) or bool(
            args and all(not arg.startswith("-") for arg in args)
        )
    commands = {
        "remote": {"add", "prune", "remove", "rename", "set-branches", "set-head", "set-url", "update"},
        "stash": {"apply", "branch", "clear", "create", "drop", "pop", "push", "save", "store"},
        "submodule": {"add", "deinit", "init", "sync", "update"},
        "worktree": {"add", "lock", "move", "prune", "remove", "repair", "unlock"},
    }
    if subcommand == "stash" and not args:
        return True
    if subcommand == "tag":
        return bool(args and not args[0].startswith("-")) or any(
            arg.partition("=")[0] in {"-a", "-d", "-f", "-m", "-s", "-u", "--annotate", "--delete", "--force", "--message", "--sign"}
            for arg in args
        )
    return bool(args and args[0] in commands.get(subcommand, ()))


def is_external_research_tool(tool_name: str | None, payload: dict[str, Any]) -> bool:
    name = (tool_name or "").lower()
    if any(hint in name for hint in EXTERNAL_RESEARCH_HINTS):
        return True
    if name == "bash":
        command = payload_command(payload).lower()
        return any(hint in command for hint in EXTERNAL_BASH_HINTS)
    blob = str(payload).lower()
    return any(hint in blob for hint in EXTERNAL_RESEARCH_HINTS)


def payload_command(payload: dict[str, Any]) -> str:
    for key in ("command", "cmd"):
        value = payload.get(key)
        if isinstance(value, str):
            return value
    params = payload.get("parameters")
    if isinstance(params, dict):
        for key in ("command", "cmd"):
            value = params.get(key)
            if isinstance(value, str):
                return value
    tool_input = payload.get("tool_input")
    if isinstance(tool_input, dict):
        for key in ("command", "cmd"):
            value = tool_input.get(key)
            if isinstance(value, str):
                return value
    return ""
