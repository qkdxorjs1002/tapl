"""MCP facade for the in-process TAPL workflow application."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp_types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import __version__, auto_reindex, db, history, install as tapl_install, prompt as tapl_prompt, run_references, sessions, settings
from . import viewer_runtime
from .application import WorkflowApplication
from .command_runtime import configure_stdio
from .clients import client_scope, resolve_client, validate_session_key
from .viewer import ViewerApplication, discard_viewer_run, installed_viewer_asset_root, workspace_run_url


SERVER_NAME = "tapl_mcp"
VIEWER_SHARED_TOOLS = frozenset({
    "tapl_get_settings", "tapl_save_settings", "tapl_get_run", "tapl_list_records", "tapl_get_item",
    "tapl_search_history", "tapl_list_archives", "tapl_get_archive", "tapl_recall", "tapl_get_memory",
})
PLAN_ID_PATTERN = r"^(?:PLAN|SPEC)-\d{3,}$"
TASK_ID_PATTERN = r"^TASK-\d{3,}$"

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)

DESTRUCTIVE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False,
)

PlanId = Annotated[
    str,
    Field(description=tapl_prompt.field_help("plan", "id"), pattern=PLAN_ID_PATTERN),
]
TaskId = Annotated[
    str,
    Field(description=tapl_prompt.field_help("task", "id"), pattern=TASK_ID_PATTERN),
]
CustomFields = Annotated[
    dict[str, Any] | None,
    Field(description=tapl_prompt.field_help("task", "custom_fields")),
]
SessionId = Annotated[
    str | None,
    Field(description="Current host hook session_id. Pass the exact TAPL identity on EVERY call, including reads. Claude Code requires its claude-code: namespaced hook identity; omission is supported only in Codex's isolated legacy namespace.", max_length=256),
]
ReaderSessionId = Annotated[
    str | None,
    Field(description="Agent connections use the exact host hook session_id. Viewer connections omit it.", max_length=256),
]
SourceDb = Annotated[
    str | None,
    Field(description="Exact source_db filename returned by history, archive, memory, or run results. Preserve it when following a source pointer; omission selects local history.", min_length=1),
]
ApprovalSource = Literal["explicit_user", "request_user_input"]
WorkType = Literal["answer", "investigation", "analysis", "planning", "implementation", "mixed"]
WorkflowMode = Literal["fast", "standard", "strict"]


class ViewerBundle(BaseModel):
    ok: Literal[True]
    protocol: Literal[1]
    asset_root: Annotated[str, Field(description="Absolute directory containing the installed TAPL Viewer assets.")]
    ctl_version: Annotated[str, Field(description="Version of the taplctl installation serving this bundle.")]


class MemoryCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot: int = Field(ge=1, le=2, strict=True)
    cue: list[str] = Field(description="3–5 distinct concepts after alias resolution. Inspect/reuse tapl_list_memory_cues labels; agents may merge equivalent labels with tapl_merge_memory_cues. Add labels only for new concepts.", min_length=3, max_length=5)
    note: str = Field(description="Reusable verified lesson that reduces future source exploration; at most 240 characters, with no sentence-count rule.", min_length=1, max_length=240)
    source_run_id: str = Field(min_length=1)
    source_item_id: int | None = Field(default=None, ge=1, strict=True)
    replaces_memory_id: str | None = None


class MemoryReview(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["capture", "skip"] = Field(description="Candidates imply capture. Choose skip when no eligible lesson remains or to acknowledge an abandoned failure.")
    reason: str | None = Field(default=None, min_length=1, max_length=240, description="Concise reason, required for skip; never include secrets.")


class MemoryUse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    memory_id: str = Field(min_length=1)
    revision: int = Field(ge=1, strict=True)
    source_checked: bool = Field(strict=True)
    usage: str = Field(min_length=1, max_length=500)
    source_db: SourceDb = None


class _ReferenceUse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_db: str = Field(description="Exact source_db filename from the observed original read.", min_length=1, max_length=256, pattern=r"^[^/\\]+$")
    usage: str = Field(description="Concrete actual use in this RUN; trimmed and nonempty, at most 500 characters.", min_length=1, max_length=500)

    @field_validator("usage", mode="before")
    @classmethod
    def trim_usage(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class MemoryReferenceUse(_ReferenceUse):
    kind: Literal["memory"]
    target_type: Literal["memory"]
    memory_id: str = Field(min_length=1, max_length=256)


class ItemReferenceUse(_ReferenceUse):
    kind: Literal["history"]
    target_type: Literal["item"]
    item_id: int = Field(ge=1, strict=True)


class RunReferenceUse(_ReferenceUse):
    kind: Literal["history"]
    target_type: Literal["run"]
    run_id: str = Field(min_length=1, max_length=256)


ReferenceUse = Annotated[MemoryReferenceUse | ItemReferenceUse | RunReferenceUse, Field(discriminator="target_type")]


class SplitRunRequest(BaseModel):
    """One independently deliverable request extracted from a user prompt."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(
        description="Unique stable key referenced by later depends_on entries.",
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    summary: str = Field(description="Standalone request summary.", min_length=1, max_length=2000)
    work_type: WorkType = Field(description="Work type for this request only.")
    workflow_mode: WorkflowMode = Field(description="Workflow rigor for this request only.")
    depends_on: list[str] = Field(
        default_factory=list,
        description="Keys of earlier requests that must finish before this run activates.",
    )


def resolve_workspace_root(start: Path | None = None) -> Path:
    """Bind one MCP process to its exact starting folder, without discovery."""

    return db.find_repo_root(start)


def compact_payload(**values: Any) -> dict[str, Any]:
    """Omit top-level ``None`` values while preserving nested JSON nulls."""

    return {name: value for name, value in values.items() if value is not None}


def compact_item_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Omit only a generated body exactly reproducible from retained fields."""

    item = payload.get("item")
    if payload.get("ok") is not True or not isinstance(item, dict):
        return payload
    kind = item.get("kind")
    if kind == "plan":
        renderer = db.render_plan_body
    elif kind == "task":
        renderer = db.render_task_body
    else:
        # A finding's body is its primary content, not a generated duplicate.
        return payload
    fields = [name for _, name in db.markdown_body_fields(kind)]
    if not isinstance(item.get("body"), str) or any(
        not isinstance(item.get(name), str) for name in fields
    ):
        return payload
    if item["body"] != renderer(**{name: item[name] for name in fields}):
        return payload
    return {**payload, "item": {key: value for key, value in item.items() if key != "body"}}


async def call_application(
    method: Any, /, *args: Any, session_id: str | None = None,
    require_session: bool = False, **kwargs: Any,
) -> dict[str, Any]:
    """Run one synchronous application use case without blocking the MCP loop."""

    application = getattr(method, "__self__", None)
    client = application_client(application)
    owner = validate_session_key(session_id, client)
    if client == "claude-code" and not owner:
        raise ValueError("session_id is required for every Claude Code TAPL call; pass the exact claude-code: identity from this session's hook")

    def invoke() -> dict[str, Any]:
        if require_session and isinstance(application, WorkflowApplication) and not sessions.current_session_id():
            with application._connection() as conn:
                identified = conn.execute(
                    "SELECT EXISTS(SELECT 1 FROM workflow_runs WHERE session_id <> '') "
                    "OR EXISTS(SELECT 1 FROM events WHERE session_id <> '')"
                ).fetchone()[0]
            if identified:
                raise ValueError(
                    "session_id is required for writes in this session-aware workspace; "
                    "pass the current host hook session_id on every TAPL call"
                )
        return method(*args, **kwargs)

    with client_scope(client), sessions.session_scope(owner):
        result = await asyncio.to_thread(invoke)
        owner = sessions.current_session_id()
        return {**result, "session_id": owner} if owner else result


def application_client(application: Any) -> str:
    """Use a factory-bound host, while preserving unbound callable adapters."""
    selected = getattr(application, "tapl_client", None)
    return resolve_client(selected if isinstance(selected, str) else None)


def mcp_next_recommendations(payload: dict[str, Any]) -> dict[str, Any]:
    """Name TAPL tools for MCP actions and leave host interactions to the agent."""

    tool_map: dict[str, str | list[str] | None] = {
        "configure-subagents": None,
        "review-subagent-models": None,
        "classify-request": ["tapl_summarize_run", "tapl_split_run"],
        "summarize-request": "tapl_summarize_run",
        "apply-plan": "tapl_apply_plan",
        "create-task": "tapl_create_task",
        "decide-after-plan": ["tapl_create_task", "tapl_finish_run"],
        "confirm-after-plan": None,
        "approve-execution": "tapl_approve_execution",
        "await-user-confirmation": None,
        "settle-parallel-task": ["tapl_complete_task", "tapl_block_task", "tapl_skip_task"],
        "recover-parallel-batch": "tapl_recover_batch",
        "complete-or-block-task": ["tapl_complete_task", "tapl_block_task"],
        "block-task": "tapl_block_task",
        "dispatch-parallel-tasks": "tapl_dispatch_tasks",
        "review-advisory-selection-context": "tapl_get_status",
        "start-task": "tapl_start_task",
        "finish-run": "tapl_finish_run",
        "review-memory": "tapl_finish_run",
        "archive-run": "tapl_finish_archive",
        "inspect-status": "tapl_get_status",
        "refresh-authoring-policy": "tapl_get_next",
    }
    recommendations: list[dict[str, Any]] = []
    for recommendation in payload.get("recommendations") or []:
        if not isinstance(recommendation, dict):
            continue
        item = dict(recommendation)
        tool = tool_map.get(str(item.get("name") or ""), "tapl_get_status")
        if tool is None:
            item.pop("tool", None)
        else:
            item["tool"] = tool
        recommendations.append(item)
    return {**payload, "recommendations": recommendations}


def select_receipt_fields(value: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    """Keep only model-actionable identity and state fields from one application object."""

    if not isinstance(value, dict):
        return {}
    return {
        field: value[field]
        for field in fields
        if field in value and value[field] not in (None, "", [], {})
    }


def compact_validation_receipt(value: Any) -> dict[str, Any]:
    """Summarize validation without repeating full error and warning collections."""

    if not isinstance(value, dict):
        return {}
    issues = value.get("issues") if isinstance(value.get("issues"), list) else []
    # Warnings can precede blockers in validation order. Never hide an error
    # (or an unfamiliar issue) behind a short warning-only preview.
    required = [issue for issue in issues if not isinstance(issue, dict) or issue.get("severity") != "warning"]
    warnings = [issue for issue in issues if isinstance(issue, dict) and issue.get("severity") == "warning"]
    selected = required + warnings[:max(0, 3 - len(required))]
    selected_issues = [
        select_receipt_fields(
            issue,
            ("severity", "code", "stable_id", "message", "remediation"),
        )
        for issue in selected
        if isinstance(issue, dict)
    ]
    receipt: dict[str, Any] = {"ok": bool(value.get("ok", not issues))}
    if issues:
        receipt["issue_count"] = len(issues)
        receipt["issues"] = selected_issues
        if len(issues) > len(selected_issues):
            receipt["omitted_issue_count"] = len(issues) - len(selected_issues)
    return receipt


def compact_batch_receipt(payload: dict[str, Any], *, include_contract: bool) -> dict[str, Any]:
    """Preserve settlement ids and, for dispatch, the contract needed to launch workers."""

    receipt: dict[str, Any] = {}
    batch = select_receipt_fields(
        payload.get("batch"),
        ("batch_id", "id", "state", "parallel_group", "failure_policy"),
    )
    if batch:
        # ``batch_id`` is the public identifier; avoid returning the same value twice.
        if batch.get("batch_id") == batch.get("id"):
            batch.pop("id", None)
        receipt["batch"] = batch

    base_fields = (
        "execution_id",
        "task_id",
        "execution_state",
        "task_status",
        "executor_ref",
        "model",
        "reasoning_effort",
        "execution_error",
    )
    contract_fields = (
        "title",
        "spec_id",
        "goal",
        "action",
        "verification",
        "execution_mode",
        "executor_kind",
        "parallel_group",
        "owned_paths",
        "owned_paths_json",
        "custom_fields",
    )
    executions = []
    for execution in payload.get("executions") or []:
        selected = select_receipt_fields(
            execution,
            base_fields + (contract_fields if include_contract else ()),
        )
        owned_paths_json = selected.pop("owned_paths_json", None)
        if owned_paths_json:
            try:
                selected["owned_paths"] = json.loads(owned_paths_json)
            except (TypeError, json.JSONDecodeError):
                selected["owned_paths"] = owned_paths_json
        if selected:
            executions.append(selected)
    if executions:
        receipt["executions"] = executions
    return receipt


def mcp_write_receipt(payload: dict[str, Any], *, operation: str) -> dict[str, Any]:
    """Convert application JSON into a compact MCP-facing write receipt."""

    receipt: dict[str, Any] = {
        "ok": bool(payload.get("ok", True)),
        "operation": str(payload.get("operation") or operation),
    }
    if payload.get("session_id"):
        receipt["session_id"] = payload["session_id"]
    for key in ("authoring_policy", "policy_refresh_required"):
        if key in payload:
            receipt[key] = payload[key]
    if payload.get("recommendations"):
        receipt["recommendations"] = mcp_next_recommendations(payload)["recommendations"]
    if receipt["operation"] == "subagents_configure":
        for key in ("path", "client", "subagents_config_key", "changed", "subagents", "subagent_guidance"):
            if key in payload:
                receipt[key] = payload[key]
    if operation == "run_summarize" and "recall" in payload:
        receipt["recall"] = payload["recall"]
    if operation == "run_finish" and "memory" in payload:
        receipt["memory"] = payload["memory"]
    if operation == "references_use":
        for key in ("run_id", "outcomes", "counts"):
            if key in payload:
                receipt[key] = payload[key]
    object_fields = (
        (
            "active_run",
            (
                "id", "session_id", "slug", "status", "work_type", "workflow_mode", "record_mode",
                "split_group_id", "split_key", "split_position",
            ),
        ),
        (
            "next_active_run",
            (
                "id", "session_id", "slug", "status", "work_type", "workflow_mode", "record_mode",
                "split_group_id", "split_key", "split_position",
            ),
        ),
        ("item", ("id", "stable_id", "kind", "status")),
        ("approval", ("id", "kind", "decision", "source")),
        ("archive", ("id", "slug")),
    )
    for key, fields in object_fields:
        selected = select_receipt_fields(payload.get(key), fields)
        if selected:
            receipt[key] = selected

    if payload.get("split_group_id"):
        receipt["split_group_id"] = payload["split_group_id"]
    queued_runs = []
    for queued in payload.get("queued_runs") or []:
        selected = select_receipt_fields(
            queued,
            (
                "id", "session_id", "status", "work_type", "workflow_mode", "record_mode",
                "split_group_id", "split_key", "split_position", "depends_on",
                "waiting_on", "ready",
            ),
        )
        if selected:
            queued_runs.append(selected)
    if queued_runs:
        receipt["queued_runs"] = queued_runs

    if payload.get("settled_execution_id"):
        receipt["settled_execution_id"] = payload["settled_execution_id"]
    receipt.update(
        compact_batch_receipt(
            payload,
            include_contract=receipt["operation"] == "task_dispatch",
        )
    )
    validation_receipt = compact_validation_receipt(payload.get("plan_task_execute"))
    if validation_receipt:
        receipt["plan_task_execute"] = validation_receipt
    return receipt


async def call_application_write(
    application: WorkflowApplication,
    method: Any,
    /,
    *args: Any,
    operation: str,
    session_id: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute an application write and attach its latest safe MCP action."""

    result = await call_application(method, *args, session_id=session_id, require_session=True, **kwargs)
    with client_scope(application_client(application)):
        receipt = mcp_write_receipt(result, operation=operation)
    refresh_actions = receipt.get("recommendations", []) if receipt.get("policy_refresh_required") else []
    try:
        next_payload = await call_application(application.get_next_actions, session_id=session_id)
        for key in ("authoring_policy", "state_summary"):
            if key in next_payload:
                receipt[key] = next_payload[key]
        receipt["recommendations"] = mcp_next_recommendations(next_payload).get(
            "recommendations", []
        )
    except Exception:
        # The write already succeeded; a transient advisory failure must not report it as failed.
        receipt["recommendations"] = [
            {
                "name": "inspect-status",
                "reason": "The write succeeded but the next-action lookup failed; inspect current state.",
                "tool": "tapl_get_status",
            }
        ]
    if refresh_actions:
        receipt["recommendations"] = refresh_actions + [
            item for item in receipt["recommendations"]
            if item.get("name") not in {action.get("name") for action in refresh_actions}
        ]
    return receipt


def create_server(
    *,
    workspace_root: Path | None = None,
    instructions: str | None = None,
    refresh_install: bool = False,
    client: str | None = None,
    viewer_mode: bool | None = None,
    agent_viewer: viewer_runtime.AgentViewer | None = None,
) -> MCPServer[None]:
    """Create a workspace-bound stdio MCP server."""

    if viewer_mode is None:
        viewer_mode = os.environ.get("TAPL_MCP_MODE") == "viewer"
    with client_scope(resolve_client(client)):
        return _create_server(workspace_root=workspace_root, instructions=instructions,
                              refresh_install=refresh_install, viewer_mode=viewer_mode, agent_viewer=agent_viewer)


def _create_server(
    *, workspace_root: Path | None, instructions: str | None, refresh_install: bool, viewer_mode: bool,
    agent_viewer: viewer_runtime.AgentViewer | None,
) -> MCPServer[None]:
    """Keep host policy active while registering tool schemas and help."""
    selected_client = resolve_client()
    root = resolve_workspace_root(workspace_root)
    if refresh_install and not viewer_mode:
        refresh_options = {"client": selected_client} if selected_client != "codex" else {}
        tapl_install.auto_install_if_needed(start=root, **refresh_options)
        if auto_reindex.is_homebrew_runtime():
            auto_reindex.schedule(root)
    application = WorkflowApplication(root)
    application.tapl_client = selected_client
    server_instructions = instructions
    if server_instructions is None:
        server_instructions = ("Workspace Viewer. Select RUNs by their source_db and run_id."
                               if viewer_mode else tapl_prompt.mcp_entry_instructions())
    server: MCPServer[None] = MCPServer(
        SERVER_NAME,
        title="TAPL Viewer" if viewer_mode else "TAPL workflow tools",
        description=("Read workspace histories and manage explicit Viewer actions." if viewer_mode else
                     "Structured agent workflow tools backed directly by the repo-local TAPL application and SQLite state."),
        instructions=server_instructions,
        version=__version__,
    )

    def register_tool(*, name: str, **options: Any) -> Any:
        # Viewer is an explicit allowlist. Future workflow tools remain agent-only.
        if viewer_mode and name not in VIEWER_SHARED_TOOLS:
            return lambda fn: fn
        return server.tool(name=name, **options)

    async def call_history(method: Any, viewer_read: Any, /, *args: Any,
                           session_id: str | None, **kwargs: Any) -> dict[str, Any]:
        if not viewer_mode:
            return await call_application(method, *args, session_id=session_id, **kwargs)

        # Viewer reads must not record evidence, even for an active legacy RUN.
        def read() -> dict[str, Any]:
            return viewer_read(history.HistoryReader(root, session_id=""), *args, **kwargs)

        return await asyncio.to_thread(read)

    if viewer_mode:
        viewer = ViewerApplication(default_workspace=root)

        @server.tool(name="tapl_viewer_get_bundle", title="Locate the installed TAPL Viewer bundle", annotations=READ_ONLY)
        async def viewer_get_bundle() -> ViewerBundle:
            """Locate the packaged Viewer assets and report their native message protocol."""
            asset_root = await asyncio.to_thread(installed_viewer_asset_root)
            return ViewerBundle(ok=True, protocol=1, asset_root=str(asset_root), ctl_version=__version__)

        @server.tool(name="tapl_viewer_dispatch", title="Dispatch a workspace Viewer message", annotations=DESTRUCTIVE)
        async def viewer_dispatch(
            protocol: Annotated[int, Field(strict=True, ge=1, le=1, description="Native Viewer protocol version (1).")],
            message: Annotated[dict[str, Any], Field(description="Native Viewer command and arguments.")],
        ) -> dict[str, Any]:
            """Handle a Viewer message, including explicit writes, within the current MCP workspace."""
            return await asyncio.to_thread(viewer.handle_workspace_message, root, message)

        @server.tool(name="tapl_viewer_get_status", title="Read TAPL Viewer status", annotations=READ_ONLY)
        async def viewer_get_status(
            run_id: Annotated[str | None, Field(min_length=1, max_length=256)] = None,
            source_db: SourceDb = None,
            full: bool = False,
            include_events: bool = False,
            events_limit: Annotated[int, Field(ge=0, le=100)] = 12,
        ) -> dict[str, Any]:
            """Read a selected RUN and its owner from an exact source, or show the active workspace inventory."""
            return await asyncio.to_thread(viewer.get_status, run_id=run_id, source_db=source_db,
                                           full=full, include_events=include_events, events_limit=events_limit)

        @server.tool(name="tapl_viewer_discard_run", title="Discard a confirmed Viewer RUN", annotations=DESTRUCTIVE)
        async def viewer_discard_run(
            source_db: Annotated[str, Field(min_length=1, strict=True)],
            run_id: Annotated[str, Field(min_length=1, max_length=256, strict=True)],
            target_session_id: Annotated[str, Field(max_length=256, strict=True)],
            confirmed: Annotated[bool, Field(strict=True)],
            confirmation_run_id: Annotated[str, Field(min_length=1, max_length=256, strict=True)],
        ) -> dict[str, Any]:
            """Discard the local active RUN after the user confirms its complete ID and its recorded owner matches."""
            return await asyncio.to_thread(discard_viewer_run, root, source_db=source_db, run_id=run_id,
                                           target_session_id=target_session_id, confirmed=confirmed,
                                           confirmation_run_id=confirmation_run_id)

    async def call_settings(session_id: str | None, *, values: dict[str, Any] | None = None,
                            expected_revision: str = "", reset_all: bool = False) -> dict[str, Any]:
        # Configuration actions are independent of RUN ownership.
        try:
            if not viewer_mode:
                owner = validate_session_key(session_id, selected_client)
                if selected_client == "claude-code" and not owner:
                    raise ValueError("session_id is required for every Claude Code TAPL call; pass the exact claude-code: identity from this session's hook")
            service = settings.SettingsService(root)
            if values is None:
                return {"ok": True, "settings": await asyncio.to_thread(service.get)}
            return await asyncio.to_thread(service.save, values, expected_revision, reset_all=reset_all)
        except settings.SettingsConflict as exc:
            return {"ok": False, "error": str(exc), "code": "settings_conflict"}
        except (OSError, ValueError, TypeError) as exc:
            return {"ok": False, "error": str(exc), "code": "invalid_settings"}

    @register_tool(name="tapl_get_settings", title="Read TAPL settings", annotations=READ_ONLY)
    async def get_settings(session_id: ReaderSessionId = None) -> dict[str, Any]:
        """Read all CLI-editable preferences, defaults, overrides and revision for this workspace's effective config. Independent of RUNs and workflow state; never writes files."""
        return await call_settings(session_id)

    @register_tool(name="tapl_save_settings", title="Save TAPL settings", annotations=WRITE)
    async def save_settings(
        values: Annotated[dict[str, Any], Field(description="Canonical settings keys and structured values from tapl_get_settings. Save only changes explicitly requested by the user. Use {} for reset_all.")],
        expected_revision: Annotated[str, Field(min_length=1, description="Exact revision from the settings document being edited; rejects changed files or targets.")],
        reset_all: Annotated[bool, Field(strict=True, description="True only for an explicitly user-confirmed reset of all supported Codex and Claude settings overrides.")] = False,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Atomically save or reset preferences only as an explicit user settings action. Never call during ordinary workflow entry. A changed configuration may schedule a rebuild of the workspace's local semantic search index. Workflow approvals, RUNs and tasks are unaffected. Reject stale revisions; reload after conflicts instead of retrying writes."""
        return await call_settings(session_id, values=values, expected_revision=expected_revision, reset_all=reset_all)

    @register_tool(
        name="tapl_get_status",
        title="Inspect TAPL workflow status",
        annotations=READ_ONLY,
    )
    async def get_status(
        full: Annotated[bool, Field(description="Include full plan, task, and finding bodies.")] = False,
        include_events: Annotated[bool, Field(description="Include recent hook event summaries.")] = False,
        events_limit: Annotated[int, Field(description="Maximum recent events to include.", ge=0, le=100)] = 12,
        source_db: SourceDb = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Inspect run/task/approval/batch details missing from get_next's state_summary or a write receipt, especially for resume/recovery. Conditional detail lookup, not a mandatory entry or pre-write check; no follow-up get_next is needed solely because this read ran."""

        return await call_application(
            application.get_status, session_id=session_id,
            full=full,
            include_events=include_events,
            events_limit=events_limit,
            **compact_payload(source_db=source_db),
        )

    @register_tool(name="tapl_get_run", title="Read an exact TAPL RUN", annotations=READ_ONLY)
    async def get_run(
        run_id: Annotated[str, Field(min_length=1, max_length=256)],
        source_db: SourceDb = None,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read the specified active or historical RUN without changing session selection or ownership."""
        result = await call_history(application.get_run, history.HistoryReader.get_run, run_id,
                                    session_id=session_id, **compact_payload(source_db=source_db))
        if viewer_mode:
            result["readonly"] = not result["run"]["writable"]
        return result

    @register_tool(name="tapl_list_records", title="Browse TAPL records", annotations=READ_ONLY)
    async def list_records(
        query: Annotated[str, Field(max_length=500)] = "",
        scope: Literal["all", "run"] = "all",
        run_id: Annotated[str | None, Field(min_length=1, max_length=256)] = None,
        source_db: SourceDb = None,
        offset: Annotated[int, Field(ge=0, le=1000000, strict=True)] = 0,
        limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 50,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Paginate literal title/body/stable-ID matches. All scope federates sources; run scope requires an exact RUN ID."""
        return await call_history(application.list_records, history.HistoryReader.list_records, query, session_id=session_id,
                                      scope=scope, run_id=run_id, offset=offset, limit=limit,
                                      **compact_payload(source_db=source_db))

    @register_tool(name="tapl_get_next", title="Get safest TAPL action", annotations=READ_ONLY)
    async def get_next(
        available_models: Annotated[dict[str, list[str]] | None, Field(description="Optional live delegation-tool catalog for setup or a user-requested settings check. Omit during ordinary workflow entry. Include every exposed model/effort, including fixed agent-role models, before asserting catalog_complete. Never guess or fill missing entries from saved settings.")] = None,
        catalog_complete: Annotated[bool, Field(description="True only after verifying available_models covers the entire live delegation-tool catalog for an explicit settings check. Default false: supplied entries are incomplete observations and cause no change/removal inference or reconfiguration prompt. Requires available_models; a verified empty catalog is allowed.")] = False,
        known_policy_revision: Annotated[str | None, Field(description="Only supply a returned revision when its complete workflow_policy, subagent_guidance and config remain in the current context. Omit after compaction, in a new session, or whenever uncertain; summaries are insufficient.")] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Single entry for authoritative policy, execution config, state_summary and safe actions; omit model-catalog arguments for ordinary work. Complete catalog comparisons are optional settings checks, not session initialization; model_changes.changes contains before/after efforts or null for an absent model. Read status only for missing details and reuse write recommendations. A retained revision omits unchanged policy/config; state and requested complete comparisons stay fresh. Revisions are not approval evidence."""

        return mcp_next_recommendations(await call_application(
            application.get_next, session_id=session_id,
            available_models=available_models,
            catalog_complete=catalog_complete,
            known_policy_revision=known_policy_revision,
            workflow_policy=instructions,
        ))

    @register_tool(name="tapl_configure_subagents", title="Save SubAgent preferences", annotations=WRITE)
    async def configure_subagents(
        user_confirmed: Annotated[bool, Field(description="True only after the user actually answers the setup question or requests these exact changes; no answer or timeout is not confirmation.")],
        enabled: Annotated[bool, Field(description="Whether the user wants SubAgent delegation enabled.")],
        strategy: Annotated[Literal["conservative", "balanced", "aggressive"], Field(description="Delegation bias selected from the user's preference.")],
        models: Annotated[dict[str, list[str]], Field(description="Chosen model IDs and reasoning efforts verified against the current session's delegation tool. Empty is allowed only when disabled.")],
        available_models: Annotated[dict[str, list[str]], Field(description="Full current delegation-tool catalog, including unselected models, saved as the last user-confirmed snapshot for change detection.")],
        preference: Annotated[str, Field(description="Concise English summary prepared by the calling agent from the confirmed user preferences. Preserve priorities, constraints, and exact model IDs; do not copy the reply verbatim or invent preferences. Catalog-only keep preserves existing text.")] = "",
        profiles: Annotated[list[dict[str, Any]] | None, Field(description="Optional ordered task profiles with allowlisted model/effort candidates. Omit for model-neutral profiles; [] disables profiles.")] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Save confirmed SubAgent preferences atomically to the effective .tapl/config.toml.

        Use the entry response's exact config path. Ask about SubAgent use and preferences first;
        the answer authorizes this config write without a separate workflow or approval prompt. For setup or
        requested preference updates, the calling agent summarizes preference in concise English, preserving
        priorities, constraints, and exact model IDs instead of copying the reply verbatim. TAPL stores the supplied
        text without translating it; catalog-only keep preserves existing text. Keep the conversation in the user's language.
        Use only models and
        efforts exposed by the current delegation tool, never a provider API catalog or guesses.
        If that catalog is unavailable, keep setup pending and work on the root agent. Preserve
        existing choices unless the user requests an update. The receipt's top-level subagents contains
        the complete confirmed settings, including explicit profiles=[]; subagent_guidance refers to it.
        Apply both immediately without another get_next; they supersede the MCP initialization snapshot.
        """

        return await call_application_write(
            application, application.configure_subagents, session_id=session_id, operation="subagents_configure",
            user_confirmed=user_confirmed, enabled=enabled, strategy=strategy,
            models=models, preference=preference, profiles=profiles,
            available_models=available_models,
        )

    @register_tool(name="tapl_validate_state", title="Validate TAPL state", annotations=READ_ONLY)
    async def validate_state(session_id: SessionId = None) -> dict[str, Any]:
        """Validate plan detail, task contracts, dependencies, execution order, and approval state after updates."""

        return await call_application(application.validate_state, session_id=session_id)

    @register_tool(name="tapl_get_context", title="Get TAPL lifecycle context", annotations=READ_ONLY)
    async def get_context(
        event: Annotated[str, Field(description="Lifecycle event name used to select contextual workflow guidance.")] = "Manual",
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Return the current lifecycle context, guidance, next actions, and validation issues."""

        return await call_application(application.get_context, session_id=session_id, event=event)

    @register_tool(name="tapl_search_history", title="Search TAPL history", annotations=READ_ONLY)
    async def search_history(
        query: Annotated[str, Field(description="Compact task-specific query with likely files, features, or errors.", min_length=1, max_length=500)],
        limit: Annotated[int | None, Field(description="Maximum summarized matches.", ge=1, le=50)] = None,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Search original active and archived records when emitted memory cues are insufficient or prior evidence is needed."""

        return await call_history(application.search_history, history.HistoryReader.search, query, session_id=session_id, limit=limit)

    @register_tool(name="tapl_recall", title="Recall TAPL memories", annotations=READ_ONLY)
    async def recall(
        query: Annotated[str, Field(description="Cue query; empty lists memories for manual inspection.", max_length=500)] = "",
        limit: Annotated[int, Field(ge=1, le=50)] = 3,
        offset: Annotated[int, Field(ge=0)] = 0,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read associative hints without capture or reinforcement. Verify original sources before relying on a hint."""
        return await call_history(application.recall, history.HistoryReader.recall, query, session_id=session_id, limit=limit, offset=offset)

    @register_tool(name="tapl_list_memory_cues", title="List reusable TAPL memory cues", annotations=READ_ONLY)
    async def list_memory_cues(
        query: Annotated[str, Field(description="Literal label fragment; spacing differences also return suggestions.", max_length=200)] = "",
        limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 20,
        offset: Annotated[int, Field(ge=0, strict=True)] = 0,
        source_db: SourceDb = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Before capture or cue edits, inspect/reuse existing labels; agents may merge equivalent labels with tapl_merge_memory_cues. New concepts may use new labels. Reuse labels checked this session. Searches canonical labels and retained aliases; returns canonical labels and usage counts, not source evidence. Defaults to local; source_db reads another catalog. New labels register on successful storage; no model calls or synonym expansion."""
        return await call_application(application.list_memory_cues, query, session_id=session_id,
                                      limit=limit, offset=offset, **compact_payload(source_db=source_db))

    @register_tool(name="tapl_merge_memory_cues", title="Merge equivalent TAPL memory cues", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False,
    ))
    async def merge_memory_cues(
        target_cue: Annotated[str, Field(description="Existing representative label or alias; retains its current canonical label.", min_length=1, max_length=80, strict=True)],
        cues: Annotated[list[Annotated[str, Field(min_length=1, max_length=80, strict=True)]], Field(description="1–20 existing equivalent labels or aliases to absorb.", min_length=1, max_length=20)],
        source_db: SourceDb = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Agents may explicitly merge equivalent catalog concepts during storage after inspecting tapl_list_memory_cues; no per-merge approval needed. All labels must exist in the local database. Validates atomically, combines associations, and retains former labels as aliases. Preserves stored memories, revisions and search indexes; future storage resolves aliases and requires distinct cues. Never fuzzy auto-merge or query synonym expansion. Returns canonical target_cue, actual merged_cues, distinct affected_memories and merged/unchanged status."""
        return await call_application(application.merge_memory_cues, target_cue, cues, session_id=session_id,
                                      require_session=True, **compact_payload(source_db=source_db))

    @register_tool(name="tapl_get_memory", title="Read one TAPL memory", annotations=READ_ONLY)
    async def get_memory(
        memory_id: Annotated[str, Field(description="Memory id returned by tapl_recall.", min_length=1)],
        source_db: SourceDb = None,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read a memory and its original source without capture or reinforcement. Deleted or missing memories return null."""
        return await call_history(application.get_memory, history.HistoryReader.get_memory, memory_id, session_id=session_id, **compact_payload(source_db=source_db))

    @register_tool(name="tapl_use_references", title="Record actual TAPL reference usage", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False,
    ))
    async def use_references(
        expected_run_id: Annotated[str, Field(description="Exact active RUN owned by this session.", min_length=1, max_length=256)],
        references: Annotated[list[ReferenceUse], Field(description="Only sources actually used now, with surviving read evidence in this exact session. History must have been opened; memory needs its returned note and exact opened original.", min_length=1, max_length=run_references.MAX_USES)],
        session_id: Annotated[str, Field(description="Required exact nonempty host hook conversation session_id; legacy omission is not supported for usage claims.", min_length=1, max_length=256, strict=True)],
    ) -> dict[str, Any]:
        """Connect actually used evidence read in this or an earlier RUN of the same session, without re-fetching. Returned memory hints qualify only with their exact opened original; search/list exposure alone, other sessions and discarded evidence do not. Validate atomically; return compact recorded/unchanged outcomes and preserve the first usage reason. At most 200 used references including memory originals per RUN. Does not reinforce memories or change foreign sources."""
        return await call_application_write(
            application, application.use_references, session_id=session_id, operation="references_use",
            expected_run_id=expected_run_id, references=[entry.model_dump() for entry in references],
        )

    @register_tool(name="tapl_update_memory", title="Update TAPL memory", annotations=DESTRUCTIVE)
    async def update_memory(
        memory_id: str,
        expected_revision: Annotated[int, Field(ge=1, strict=True)],
        note: Annotated[str | None, Field(min_length=1, max_length=240)] = None,
        cue: Annotated[list[str] | None, Field(description="Inspect/reuse tapl_list_memory_cues labels; agents may merge equivalent labels. Must remain distinct after alias resolution.", min_length=3, max_length=5)] = None,
        state: Literal["active", "superseded"] | None = None,
        source_db: SourceDb = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Edit a memory only on an explicit user request. Use its current revision; surface conflicts for fresh review."""
        return await call_application(application.update_memory, memory_id, session_id=session_id, require_session=True, expected_revision=expected_revision,
                                      note=note, cue=cue, state=state, **compact_payload(source_db=source_db))

    @register_tool(name="tapl_delete_memory", title="Delete TAPL memory", annotations=DESTRUCTIVE)
    async def delete_memory(
        memory_id: str,
        expected_revision: Annotated[int, Field(ge=1, strict=True)],
        source_db: SourceDb = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Tombstone a memory only on an explicit user request. Deleted memories cannot be recalled or reinforced."""
        return await call_application(application.delete_memory, memory_id, session_id=session_id, require_session=True, expected_revision=expected_revision, **compact_payload(source_db=source_db))

    @register_tool(name="tapl_get_item", title="Read one TAPL item", annotations=READ_ONLY)
    async def get_item(
        item_id: Annotated[int, Field(description="Numeric item id returned by tapl_search_history.", ge=1)],
        compact: Annotated[bool, Field(description="Omit generated body only when exactly reconstructible from retained canonical fields; preserve custom and raw content.")] = False,
        source_db: SourceDb = None,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read one complete plan, task, or finding when a search snippet is insufficient."""

        payload = await call_history(application.get_item, history.HistoryReader.get_item, item_id, session_id=session_id, **compact_payload(source_db=source_db))
        return compact_item_payload(payload) if compact else payload

    @register_tool(name="tapl_list_archives", title="List TAPL archives", annotations=READ_ONLY)
    async def list_archives(
        limit: Annotated[int | None, Field(description="Maximum recent archives to return.", ge=1, le=100)] = None,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """List recent archived workflow runs for native clients and viewers."""

        return await call_history(application.list_archives, history.HistoryReader.list_archives, session_id=session_id, limit=limit)

    @register_tool(name="tapl_get_archive", title="Read one TAPL archive", annotations=READ_ONLY)
    async def get_archive(
        archive_id: Annotated[str, Field(description="Archive numeric id or stable slug.", min_length=1)],
        source_db: SourceDb = None,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read an archive with its workflow items and events."""

        return await call_history(application.get_archive, history.HistoryReader.get_archive, archive_id, session_id=session_id, **compact_payload(source_db=source_db))

    @register_tool(name="tapl_summarize_run", title="Summarize active TAPL run", annotations=WRITE)
    async def summarize_run(
        summary: Annotated[str, Field(description=tapl_prompt.field_help("run", "summary"), min_length=1, max_length=2000)],
        work_type: Annotated[
            WorkType,
            Field(description=tapl_prompt.field_help("run", "work_type")),
        ],
        workflow_mode: Annotated[
            WorkflowMode,
            Field(description=tapl_prompt.field_help("run", "workflow_mode")),
        ],
        recall_query: Annotated[str | None, Field(description="Optional focused terms/identifiers for one recall per RUN; uses the first eight lexical tokens. Omitted or empty uses the request summary with the same limit.", max_length=500)] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Classify the RUN. If viewer_url is returned, append it verbatim as a localized Markdown link."""

        receipt = await call_application_write(
            application,
            application.summarize_run,
            summary, session_id=session_id,
            work_type=work_type,
            workflow_mode=workflow_mode,
            recall_query=recall_query,
            operation="run_summarize",
        )
        run = receipt.get("active_run")
        if receipt.get("ok") and isinstance(run, dict) and run.get("id"):
            running = await asyncio.to_thread(agent_viewer.status if agent_viewer else viewer_runtime.status)
            if running is not None:
                receipt["viewer_url"] = workspace_run_url(
                    application.workspace_root, run["id"], application.db_path.name, port=running.port,
                )
        return receipt

    @register_tool(name="tapl_discard_run", title="Discard confirmed TAPL run", annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False,
    ))
    async def discard_run(
        run_id: Annotated[str, Field(description="Exact active run id selected for discard.", min_length=1, max_length=256, strict=True)],
        confirmed: Annotated[bool, Field(description="Literal true only after the user confirms discard.", strict=True)],
        confirmation_run_id: Annotated[str, Field(description="Full run id typed by the user; must exactly match run_id, including case.", min_length=1, max_length=256, strict=True)],
        session_id: Annotated[str, Field(description="Required explicit owner session; empty string selects a legacy run.", max_length=256, strict=True)],
        source_db: SourceDb = None,
    ) -> dict[str, Any]:
        """Discard after exact typed confirmation: delete empty runs, archive retained work, and never activate another run."""

        # Explicit owner identity (including legacy '') is mandatory here. The
        # atomic use case checks exact ownership; ordinary write guards stay intact.
        return await call_application(
            application.discard_run, run_id=run_id, confirmed=confirmed,
            confirmation_run_id=confirmation_run_id,
            session_id=session_id, require_session=False,
            **compact_payload(source_db=source_db),
        )

    @register_tool(name="tapl_split_run", title="Split independent TAPL runs", annotations=WRITE)
    async def split_run(
        requests: Annotated[
            list[SplitRunRequest],
            Field(
                description="Independent requests in input order; dependencies may reference earlier keys.",
                min_length=2,
                max_length=20,
            ),
        ],
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Split explicitly requested separate run lifecycles before planning. For multiple topics, prefer distinct PLANs in one run."""

        return await call_application_write(
            application,
            application.split_run,
            [request.model_dump() for request in requests], session_id=session_id,
            operation="run_split",
        )

    @register_tool(name="tapl_apply_plan", title="Create or update TAPL plan", annotations=WRITE)
    async def apply_plan(
        plan_id: PlanId = "PLAN-001",
        title: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "title"))] = None,
        summary: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "summary"))] = None,
        objective: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "objective"))] = None,
        requirements_trace: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "requirements_trace"))] = None,
        selected_approach: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "selected_approach"))] = None,
        affected_files: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "affected_files"))] = None,
        execution_order: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "execution_order"))] = None,
        risks: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "risks"))] = None,
        validation: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "validation"))] = None,
        approval_needs: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "approval_needs"))] = None,
        notes: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "notes"))] = None,
        custom_fields: CustomFields = None,
        status: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "status"))] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Create or update one topic's plan. Use a distinct plan_id per topic in the same run before task design; reuse it only to update that topic. Omitted fields are preserved."""

        return await call_application_write(
            application,
            application.apply_plan,
            plan_id, session_id=session_id,
            **compact_payload(
                title=title,
                summary=summary,
                objective=objective,
                requirements_trace=requirements_trace,
                selected_approach=selected_approach,
                affected_files=affected_files,
                execution_order=execution_order,
                risks=risks,
                validation=validation,
                approval_needs=approval_needs,
                notes=notes,
                custom_fields=custom_fields,
                status=status,
            ),
            operation="plan_apply",
        )

    @register_tool(name="tapl_create_task", title="Create TAPL task", annotations=WRITE)
    async def create_task(
        task_id: TaskId,
        title: Annotated[str, Field(description=tapl_prompt.field_help("task", "title"), min_length=1)],
        spec_id: PlanId,
        goal: Annotated[str, Field(description=tapl_prompt.field_help("task", "goal"), min_length=1)],
        action: Annotated[str, Field(description=tapl_prompt.field_help("task", "action"), min_length=1)],
        verification: Annotated[str, Field(description=tapl_prompt.field_help("task", "verification"), min_length=1)],
        execution_mode: Annotated[Literal["sequential", "parallel"], Field(description="Sequential or explicitly parallel execution.")] = "sequential",
        executor_kind: Annotated[Literal["main", "subagent"], Field(description="Main agent or actual delegated subagent executor.")] = "main",
        parallel_group: Annotated[str | None, Field(description="Shared non-empty group for compatible parallel tasks.")] = None,
        owned_paths: Annotated[list[str] | None, Field(description="Exclusive file or directory paths owned by this task.")] = None,
        depends_on: Annotated[list[str] | None, Field(description="Task ids that must be Completed before this task starts.")] = None,
        custom_fields: CustomFields = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Create one Pending executable task derived from an existing plan. Split independent edit and verification work."""

        return await call_application_write(
            application,
            application.create_task,
            task_id, session_id=session_id,
            title=title,
            spec_id=spec_id,
            goal=goal,
            action=action,
            verification_text=verification,
            **compact_payload(
                execution_mode=execution_mode,
                executor_kind=executor_kind,
                parallel_group=parallel_group,
                owned_paths=owned_paths,
                depends_on=depends_on,
                custom_fields=custom_fields,
            ),
            operation="task_create",
        )

    @register_tool(name="tapl_start_task", title="Start TAPL task", annotations=WRITE)
    async def start_task(task_id: TaskId, custom_fields: CustomFields = None, session_id: SessionId = None) -> dict[str, Any]:
        """Mark one dependency-ready sequential task In Progress immediately before its implementation begins."""

        return await call_application_write(
            application,
            application.start_task,
            task_id, session_id=session_id,
            **compact_payload(custom_fields=custom_fields),
            operation="task_start",
        )

    @register_tool(name="tapl_dispatch_tasks", title="Dispatch parallel TAPL tasks", annotations=WRITE)
    async def dispatch_tasks(
        task_ids: Annotated[list[TaskId], Field(description="At least two compatible Pending subagent task ids.", min_length=2)],
        batch_id: Annotated[str | None, Field(description="Optional stable batch id for idempotent retry.")] = None,
        failure_policy: Annotated[str, Field(description="Non-empty batch failure policy.", min_length=1)] = db.DEFAULT_FAILURE_POLICY,
        execution_metadata: Annotated[dict[str, dict[str, Any]] | None, Field(description="Per-task runtime selection metadata. Complete model/reasoning pairs record legacy SubAgent Model before callers spawn; advisory profile, characteristics, delegation/model rationale, and override fields are merged into canonical task custom fields before the manifest returns.")] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Atomically dispatch tasks from the same plan and parallel_group, recording compatible legacy plus advisory selection context before returning its spawn manifest. Never batch tasks from different plans."""

        return await call_application_write(
            application,
            application.dispatch_tasks,
            task_ids, session_id=session_id,
            **compact_payload(
                batch_id=batch_id,
                failure_policy=failure_policy,
                execution_metadata=execution_metadata,
            ),
            operation="task_dispatch",
        )

    @register_tool(name="tapl_complete_task", title="Complete TAPL task", annotations=WRITE)
    async def complete_task(
        task_id: TaskId,
        verification: Annotated[str, Field(description=tapl_prompt.field_help("task", "verification"), min_length=1)],
        result: Annotated[str, Field(description=tapl_prompt.field_help("task", "result"), min_length=1)],
        execution_id: Annotated[str | None, Field(description="Exact execution id required for a dispatched parallel task.")] = None,
        custom_fields: CustomFields = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Mark a task Completed only after implementation and verification; settle parallel work with its exact execution id."""

        return await call_application_write(
            application,
            application.settle_task,
            task_id, session_id=session_id,
            status="Completed",
            **compact_payload(
                verification=verification,
                result=result,
                execution_id=execution_id,
                custom_fields=custom_fields,
            ),
            operation="task_complete",
        )

    @register_tool(name="tapl_block_task", title="Block TAPL task", annotations=WRITE)
    async def block_task(
        task_id: TaskId,
        blocker: Annotated[str, Field(description=tapl_prompt.field_help("task", "blocker"), min_length=1)],
        next_action: Annotated[str, Field(description=tapl_prompt.field_help("task", "next_action"), min_length=1)],
        execution_id: Annotated[str | None, Field(description="Exact execution id required for a dispatched parallel task.")] = None,
        verification: Annotated[str | None, Field(description=f"Current verification evidence, if changed. {tapl_prompt.RECORD_TEXT_HELP}")] = None,
        custom_fields: CustomFields = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Mark a task Blocked with a concrete blocker and next action; use instead of leaving inactive work In Progress."""

        return await call_application_write(
            application,
            application.settle_task,
            task_id, session_id=session_id,
            status="Blocked",
            **compact_payload(
                blocker=blocker,
                next_action=next_action,
                execution_id=execution_id,
                verification=verification,
                custom_fields=custom_fields,
            ),
            operation="task_block",
        )

    @register_tool(name="tapl_skip_task", title="Skip TAPL task", annotations=WRITE)
    async def skip_task(
        task_id: TaskId,
        result: Annotated[str, Field(description=f"Reason the task is intentionally skipped. {tapl_prompt.RECORD_TEXT_HELP}", min_length=1)],
        execution_id: Annotated[str | None, Field(description="Exact execution id required for a dispatched parallel task.")] = None,
        custom_fields: CustomFields = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Mark work Skipped when it is intentionally out of scope or superseded, preserving the reason."""

        return await call_application_write(
            application,
            application.settle_task,
            task_id, session_id=session_id,
            status="Skipped",
            **compact_payload(result=result, execution_id=execution_id, custom_fields=custom_fields),
            operation="task_skip",
        )

    @register_tool(name="tapl_cancel_batch", title="Cancel TAPL batch", annotations=WRITE)
    async def cancel_batch(
        batch_id: Annotated[str, Field(description="Active execution batch id.", min_length=1)],
        reason: Annotated[str, Field(description="Why the batch is being cancelled.", min_length=1)],
        block_tasks: Annotated[bool, Field(description="Block tasks instead of returning them to Pending.")] = True,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Cancel an active batch after spawn failure or intentional stop and settle every active execution."""

        return await call_application_write(
            application,
            application.cancel_batch,
            batch_id, session_id=session_id,
            reason=reason,
            block_tasks=block_tasks,
            operation="batch_cancel",
        )

    @register_tool(name="tapl_recover_batch", title="Recover TAPL batch", annotations=WRITE)
    async def recover_batch(
        batch_id: Annotated[str, Field(description="Interrupted execution batch id.", min_length=1)],
        reason: Annotated[str, Field(description="Why recovery is required.", min_length=1)],
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Recover an interrupted batch and return its active tasks to Pending before a safe retry."""

        return await call_application_write(
            application,
            application.recover_batch,
            batch_id, session_id=session_id,
            reason=reason,
            operation="batch_recover",
        )

    @register_tool(name="tapl_add_finding", title="Record TAPL finding", annotations=WRITE)
    async def add_finding(
        title: Annotated[str, Field(description=tapl_prompt.field_help("finding", "title"), min_length=1)],
        source: Annotated[str, Field(description=tapl_prompt.field_help("finding", "source"))] = "",
        finding: Annotated[str, Field(description=tapl_prompt.field_help("finding", "finding"))] = "",
        impact: Annotated[str, Field(description=tapl_prompt.field_help("finding", "impact"))] = "",
        related_ids: Annotated[str, Field(description=tapl_prompt.field_help("finding", "related_ids"))] = "",
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Record only a decision-relevant external or implementation finding with its source and impact."""

        return await call_application_write(
            application,
            application.add_finding,
            title, session_id=session_id,
            source=source,
            finding=finding,
            impact=impact,
            related_ids=related_ids,
            operation="finding_add",
        )

    @register_tool(name="tapl_approve_execution", title="Approve TAPL execution", annotations=WRITE)
    async def approve_execution(
        prompt: Annotated[str, Field(description=tapl_prompt.field_help("approval", "prompt"), min_length=1)],
        source: Annotated[ApprovalSource, Field(description=tapl_prompt.field_help("approval", "source"))] = "explicit_user",
        session_id: SessionId = None,
        approval_scope: Annotated[str | None, Field(
            description="Required for source=request_user_input. Copy execution_confirmation.scope before asking "
            "and pass it after the user's explicit approval. The scope identifies the current RUN and plans.",
            min_length=1, max_length=64,
        )] = None,
    ) -> dict[str, Any]:
        """Record the user's authorization to execute. Use source=explicit_user when the conversation makes the instruction and scope clear, such as 'deploy it' after discussing a deployment. For an affirmative host question answer, use source=request_user_input and the approval_scope captured before asking."""

        return await call_application_write(
            application,
            application.record_approval, session_id=session_id,
            decision="approved",
            prompt=prompt,
            source=source,
            approval_scope=approval_scope,
            operation="approval_approve",
        )

    @register_tool(name="tapl_reject_execution", title="Reject TAPL execution", annotations=WRITE)
    async def reject_execution(
        prompt: Annotated[str, Field(description="Rejected execution scope.", min_length=1)],
        source: Annotated[ApprovalSource, Field(description=tapl_prompt.field_help("approval", "source"))] = "explicit_user",
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Record an explicit execution rejection and keep executable work pending or blocked."""

        return await call_application_write(
            application,
            application.record_approval, session_id=session_id,
            decision="rejected",
            prompt=prompt,
            source=source,
            operation="approval_reject",
        )

    @register_tool(name="tapl_finish_run", title="Finish TAPL run", annotations=WRITE)
    async def finish_run(
        result: Annotated[str, Field(description=tapl_prompt.field_help("run", "result"), min_length=1)],
        expected_run_id: Annotated[str | None, Field(description="Required with memory arguments; must identify the active run.", min_length=1)] = None,
        memory_candidates: Annotated[list[MemoryCandidate] | None, Field(description="At most two lessons meeting all three checks: recurring cues, reduced future search, verified source; implies capture.", max_length=2)] = None,
        memory_uses: Annotated[list[MemoryUse] | None, Field(description="Only memories actually used after checking their original source.", max_length=50)] = None,
        memory_review: Annotated[MemoryReview | None, Field(description="Explicit capture or skip review; skip requires a concise reason. Omission without candidates leaves review_required.")] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Record the verified final result after no actionable tasks remain and before archiving.

        For planning-only scope, call this only after the user explicitly chooses to finish or archive the run.
        """

        return await call_application_write(
            application,
            application.finish_run,
            result, session_id=session_id,
            expected_run_id=expected_run_id,
            memory_candidates=[entry.model_dump(exclude_none=True) for entry in memory_candidates] if memory_candidates is not None else None,
            memory_uses=[entry.model_dump(exclude_none=True) for entry in memory_uses] if memory_uses is not None else None,
            memory_review=memory_review.model_dump(exclude_none=True) if memory_review is not None else None,
            operation="run_finish",
        )

    @register_tool(name="tapl_finish_archive", title="Archive TAPL run", annotations=WRITE)
    async def finish_archive(
        slug: Annotated[str, Field(description="Stable timestamped archive slug.", min_length=1, max_length=120)],
        summary: Annotated[str, Field(description="Concise archive summary.", max_length=2000)] = "",
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Archive a completed, superseded, or intentionally deferred run after every task and batch is settled.

        For planning-only scope, call this only after the user explicitly chooses to archive the run.
        """

        return await call_application_write(
            application,
            application.finish_archive,
            slug, session_id=session_id,
            summary=summary,
            operation="archive_finish",
        )

    return server


def main() -> None:
    """Run the local TAPL MCP server over stdio."""
    configure_stdio()
    try:
        viewer_mode = os.environ.get("TAPL_MCP_MODE") == "viewer"
        viewer_context = nullcontext() if viewer_mode else viewer_runtime.AgentViewer()
        with viewer_context as agent_viewer:
            create_server(refresh_install=True, viewer_mode=viewer_mode, agent_viewer=agent_viewer).run()
    except Exception as exc:
        print(f"tapl-mcp startup failed: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
