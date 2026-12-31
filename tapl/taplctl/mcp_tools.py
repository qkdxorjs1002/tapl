"""MCP tool families and session-bound adapters for the workflow application."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp_types import ToolAnnotations
from pydantic import Field

from . import __version__, db, history, prompt as tapl_prompt, run_references, sessions, settings, viewer_runtime
from .application import WorkflowApplication
from .clients import client_scope, resolve_client, validate_session_key
from .mcp_models import (
    DESTRUCTIVE, READ_ONLY, WRITE, ApprovalSource, CustomFields, DispatchSelection, ExpectedRunId,
    MemoryCandidate, MemoryReview, MemoryUse, PlanId, ReaderSessionId, ReferenceUse,
    PlanSource, Requirement, RequirementChange, RequirementCheck, RequirementId,
    SessionId, SourceDb, SplitRunRequest, TaskId, ViewerBundle, WorkflowMode, WorkType,
)
from .mcp_receipts import (
    compact_item_payload, compact_payload, compact_read, compact_write_state, mcp_next_recommendations, mcp_write_receipt,
)
from .viewer import ViewerApplication, discard_viewer_run, installed_viewer_asset_root, workspace_run_url


VIEWER_SHARED_TOOLS = frozenset({
    "tapl_get_settings", "tapl_save_settings", "tapl_get_run", "tapl_list_records", "tapl_get_item",
    "tapl_search_history", "tapl_list_archives", "tapl_get_archive", "tapl_recall", "tapl_get_memory",
})

RegisterTool = Callable[..., Any]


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


def _reload_policy() -> dict[str, str]:
    return {"name": "refresh-behavior-policy", "tool": "tapl_get_next",
            "reason": "Policy continuity is uncertain. Call tapl_get_next without known_policy_revision."}


async def call_application_write(
    application: WorkflowApplication,
    method: Any,
    /,
    *args: Any,
    operation: str,
    session_id: str | None = None,
    known_policy_revision: str | None = None,
    workflow_policy: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Execute an application write and attach its latest safe MCP action."""

    transition = {}
    if operation in {"plan_apply", "task_start", "task_complete", "task_block", "task_skip",
                     "task_dispatch", "batch_cancel", "batch_recover", "run_summarize", "task_create"}:
        previous = await call_application(application.behavior_context, session_id=session_id)
        previous.pop("session_id", None)
        transition = dict(previous=previous, known_policy_revision=known_policy_revision, workflow_policy=workflow_policy)
    result = await call_application(method, *args, session_id=session_id, require_session=True, **kwargs)
    with client_scope(application_client(application)):
        receipt = mcp_write_receipt(result, operation=operation)
    refresh_actions = receipt.get("recommendations", []) if receipt.get("policy_refresh_required") else []
    try:
        next_payload = await call_application(application.get_next_actions, session_id=session_id, **transition)
        if next_payload.get("policy_update"):
            refresh_actions = []
            receipt.pop("policy_refresh_required", None)
            receipt.pop("behavior_update", None)
            receipt["policy_update"] = next_payload["policy_update"]
            receipt["policy_revision"] = next_payload["policy_revision"]
        if next_payload.get("policy_refresh_required"):
            receipt.pop("behavior_update", None)
            receipt["policy_refresh_required"] = True
            if not refresh_actions:
                refresh_actions = [_reload_policy()]
        if "behavior_update" in next_payload:
            receipt["behavior_update"] = next_payload["behavior_update"]
            if not receipt["behavior_update"]:
                del receipt["behavior_update"]
        # A concurrent archive/activation may have advanced the queue between
        # committing this transition and reading the advisory next action.
        if operation in {"archive_finish", "run_finish"} and "state_summary" in next_payload:
            expected = result.get("next_active_run" if operation == "archive_finish" else "active_run") or {}
            observed = next_payload["state_summary"].get("active_run") or {}
            if expected.get("id") != observed.get("id"):
                next_payload = {"recommendations": [{
                    "name": "inspect-status",
                    "reason": "The write succeeded and the active RUN changed. Inspect state before continuing.",
                }]}
        for key in ("authoring_policy", "state_summary"):
            if key in next_payload:
                receipt[key] = compact_write_state(next_payload[key]) if key == "state_summary" else next_payload[key]
        receipt["recommendations"] = mcp_next_recommendations(next_payload).get(
            "recommendations", []
        )
    except Exception:
        if transition and not refresh_actions:
            receipt.pop("behavior_update", None)
            receipt["policy_refresh_required"] = True
            refresh_actions = [_reload_policy()]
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


def register_tools(
    server: MCPServer[None], application: WorkflowApplication, *, root: Path, viewer_mode: bool,
    instructions: str | None, agent_viewer: viewer_runtime.AgentViewer | viewer_runtime.SharedBrowser | None,
) -> None:
    """Bind the host and workspace once and apply the Viewer allowlist to every shared tool."""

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
        _register_viewer(server, root)
    _register_settings(register_tool, root, application.tapl_client, viewer_mode)
    _register_status(register_tool, application, call_history, viewer_mode)
    if not viewer_mode:
        _register_workflow(register_tool, application, instructions)
    _register_history(register_tool, application, call_history, viewer_mode)
    if not viewer_mode:
        _register_runs(register_tool, application, agent_viewer, instructions)
        _register_planning(register_tool, application)
        _register_execution(register_tool, application)
        _register_decisions(register_tool, application)
        _register_finish(register_tool, application)


def _register_viewer(server: MCPServer[None], root: Path) -> None:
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


def _register_settings(register_tool: RegisterTool, root: Path, selected_client: str, viewer_mode: bool) -> None:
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
    async def get_settings(
        compact: Annotated[bool, Field(strict=True, description="Set false for field definitions and defaults.")] = not viewer_mode,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read effective CLI preferences, overrides and revision for this workspace's effective config. Independent of RUNs and workflow state; never writes files."""
        result = await call_settings(session_id)
        return compact_read(result) if compact else result

    @register_tool(name="tapl_save_settings", title="Save TAPL settings", annotations=WRITE)
    async def save_settings(
        values: Annotated[dict[str, Any], Field(description="Canonical settings keys and structured values from tapl_get_settings. Use $inherit with an array of keys to remove overrides or $upgrade alone with follow, add or keep after an explicit choice. Use {} for reset_all.")],
        expected_revision: Annotated[str, Field(min_length=1, description="Exact revision from the settings document being edited; rejects changed files or targets.")],
        compact: Annotated[bool, Field(strict=True, description="Set false for field definitions and defaults.")] = not viewer_mode,
        reset_all: Annotated[bool, Field(strict=True, description="True only for an explicitly user-confirmed reset of all supported Codex and Claude settings overrides.")] = False,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Atomically save or reset preferences only as an explicit user settings action. Never call during ordinary workflow entry. A changed configuration may schedule a rebuild of the workspace's local semantic search index. Workflow approvals, RUNs and tasks are unaffected. Reject stale revisions; reload after conflicts instead of retrying writes."""
        result = await call_settings(session_id, values=values, expected_revision=expected_revision, reset_all=reset_all)
        return compact_read(result) if compact else result


def _register_status(
    register_tool: RegisterTool, application: WorkflowApplication, call_history: Callable[..., Any], viewer_mode: bool,
) -> None:
    @register_tool(
        name="tapl_get_status",
        title="Inspect TAPL workflow status",
        annotations=READ_ONLY,
    )
    async def get_status(
        full: Annotated[bool, Field(description="Include complete typed fields and raw content. Set compact=false too for rendered duplicates.")] = False,
        include_events: Annotated[bool, Field(description="Include recent hook event summaries.")] = False,
        events_limit: Annotated[int, Field(description="Maximum recent events to include.", ge=0, le=100)] = 12,
        source_db: SourceDb = None,
        compact: Annotated[bool, Field(strict=True, description="Set false for full references, configuration, schema diagnostics and duplicate fields.")] = True,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Inspect run/task/approval/batch details missing from get_next's state_summary or a write receipt, especially for resume/recovery. Conditional detail lookup, not a mandatory entry or pre-write check; no follow-up get_next is needed solely because this read ran."""

        result = await call_application(
            application.get_status, session_id=session_id,
            full=full,
            include_events=include_events,
            events_limit=events_limit,
            **compact_payload(source_db=source_db),
        )

        return compact_read(result) if compact else result

    @register_tool(name="tapl_get_run", title="Read an exact TAPL RUN", annotations=READ_ONLY)
    async def get_run(
        run_id: Annotated[str, Field(min_length=1, max_length=256)],
        source_db: SourceDb = None,
        compact: Annotated[bool, Field(strict=True, description="Set false for full references and rendered duplicates.")] = not viewer_mode,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read the specified active or historical RUN without changing session selection or ownership."""
        result = await call_history(application.get_run, history.HistoryReader.get_run, run_id,
                                    session_id=session_id, **compact_payload(source_db=source_db))
        if viewer_mode:
            result["readonly"] = not result["run"]["writable"]
        return compact_read(result) if compact else result

    @register_tool(name="tapl_list_records", title="Browse TAPL records", annotations=READ_ONLY)
    async def list_records(
        query: Annotated[str, Field(max_length=500)] = "",
        scope: Literal["all", "run"] = "all",
        run_id: Annotated[str | None, Field(min_length=1, max_length=256)] = None,
        source_db: SourceDb = None,
        offset: Annotated[int, Field(ge=0, le=1000000, strict=True)] = 0,
        limit: Annotated[int, Field(ge=1, le=50, strict=True)] = 50,
        compact: Annotated[bool, Field(strict=True, description=(
            "Limit RUNs to this page and the scoped RUN. Keep 160 request characters and omit result_summary and active_runs."
        ))] = not viewer_mode,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Paginate literal title/body/stable-ID matches. All scope federates sources; run scope requires an exact RUN ID."""
        return await call_history(application.list_records, history.HistoryReader.list_records, query, session_id=session_id,
                                      scope=scope, run_id=run_id, offset=offset, limit=limit, compact=compact,
                                      **compact_payload(source_db=source_db))


def _register_workflow(
    register_tool: RegisterTool, application: WorkflowApplication, instructions: str | None,
) -> None:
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
    async def validate_state(
        compact: Annotated[bool, Field(strict=True, description="Set false to include configuration.")] = True,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Validate plan detail, task contracts, dependencies, execution order, and approval state after updates."""

        result = await call_application(application.validate_state, session_id=session_id)
        return compact_read(result) if compact else result

    @register_tool(name="tapl_get_context", title="Get TAPL lifecycle context", annotations=READ_ONLY)
    async def get_context(
        event: Annotated[str, Field(description="Lifecycle event name used to select contextual workflow guidance.")] = "Manual",
        compact: Annotated[bool, Field(strict=True, description="Set false to include configuration.")] = True,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Return the current lifecycle context, guidance, next actions, and validation issues."""

        result = await call_application(application.get_context, session_id=session_id, event=event)
        return compact_read(result) if compact else result


def _register_history(
    register_tool: RegisterTool, application: WorkflowApplication, call_history: Callable[..., Any], viewer_mode: bool,
) -> None:
    @register_tool(name="tapl_search_history", title="Search TAPL history", annotations=READ_ONLY)
    async def search_history(
        query: Annotated[str, Field(description="Compact task-specific query with likely files, features, or errors.", min_length=1, max_length=500)],
        limit: Annotated[int | None, Field(description="Maximum summarized matches.", ge=1, le=50)] = None,
        compact: Annotated[bool, Field(strict=True, description="Set false for search configuration.")] = not viewer_mode,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Search original active and archived records when emitted memory cues are insufficient or prior evidence is needed."""

        result = await call_history(application.search_history, history.HistoryReader.search, query, session_id=session_id, limit=limit)
        return compact_read(result) if compact else result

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
        compact: Annotated[bool, Field(strict=True, description="Omit generated body only when exactly reconstructible from retained canonical fields; preserve custom and raw content.")] = not viewer_mode,
        source_db: SourceDb = None,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read one complete plan, task, or finding when a search snippet is insufficient."""

        payload = await call_history(application.get_item, history.HistoryReader.get_item, item_id, session_id=session_id, **compact_payload(source_db=source_db))
        return compact_item_payload(payload) if compact else payload

    @register_tool(name="tapl_list_archives", title="List TAPL archives", annotations=READ_ONLY)
    async def list_archives(
        offset: Annotated[int, Field(ge=0, le=1000000, strict=True)] = 0,
        limit: Annotated[int | None, Field(description="Maximum recent archives to return.", ge=1, le=100)] = None,
        compact: Annotated[bool, Field(strict=True, description="Return pages of 10 by default with summary previews. Set false for full rows and no implicit limit.")] = not viewer_mode,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """List recent archived workflow runs for native clients and viewers."""

        size = 10 if compact and limit is None else limit
        # Fetch one extra record per page so the last page needs no extra round trip.
        end = offset + size if size is not None else None
        result = await call_history(application.list_archives, history.HistoryReader.list_archives,
                                    session_id=session_id, limit=end + int(compact) if end is not None else None)
        rows = result["archives"]
        result = {**result, "archives": rows[offset:end]}
        if compact and end is not None:
            result.update(offset=offset, limit=size, has_more=len(rows) > end)
            previews = []
            for row in result["archives"]:
                text = row.get("summary") or ""
                preview = {k: v for k, v in row.items() if k not in {"request_summary", "result_summary"}}
                preview["summary"] = text[:160] + ("…" if len(text) > 160 else "")
                previews.append(preview)
            result["archives"] = previews
        return result

    @register_tool(name="tapl_get_archive", title="Read one TAPL archive", annotations=READ_ONLY)
    async def get_archive(
        archive_id: Annotated[str, Field(description="Archive numeric id or stable slug.", min_length=1)],
        source_db: SourceDb = None,
        include_events: Annotated[bool, Field(strict=True)] = False,
        compact: Annotated[bool, Field(strict=True, description="Set false for rendered bodies and events.")] = not viewer_mode,
        session_id: ReaderSessionId = None,
    ) -> dict[str, Any]:
        """Read archived items. Events are counted unless requested."""

        result = await call_history(application.get_archive, history.HistoryReader.get_archive, archive_id, session_id=session_id, **compact_payload(source_db=source_db))

        return compact_read(result, include_events=include_events) if compact else result


def _register_runs(
    register_tool: RegisterTool, application: WorkflowApplication,
    agent_viewer: viewer_runtime.AgentViewer | viewer_runtime.SharedBrowser | None, instructions: str | None,
) -> None:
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
        known_policy_revision: Annotated[str | None, Field(description="Pass the latest retained policy revision for verified rule updates. Omit after compaction or uncertainty. Read all policy_update and behavior_update text.")] = None,
        recall_query: Annotated[str | None, Field(description="Optional focused terms/identifiers for one recall per RUN; uses the first eight lexical tokens. Omitted or empty uses the request summary with the same limit.", max_length=500)] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Classify the RUN. Pass known_policy_revision when the complete matching policy, guidance and config remain available. Use the returned record_mode. Share viewer_url when helpful."""

        receipt = await call_application_write(
            application,
            application.summarize_run,
            summary, session_id=session_id,
            work_type=work_type,
            workflow_mode=workflow_mode,
            recall_query=recall_query,
            operation="run_summarize", known_policy_revision=known_policy_revision, workflow_policy=instructions,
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


def _register_planning(register_tool: RegisterTool, application: WorkflowApplication) -> None:
    @register_tool(name="tapl_apply_plan", title="Create or update TAPL plan", annotations=WRITE)
    async def apply_plan(
        plan_id: PlanId = "PLAN-001",
        title: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "title"))] = None,
        summary: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "summary"))] = None,
        objective: Annotated[str | None, Field(description=tapl_prompt.field_help("plan", "objective"))] = None,
        requirements: Annotated[list[Requirement] | None, Field(max_length=200, description="Plan-scoped acceptance criteria (e.g. id=REQ-001). Full snapshot unless change is supplied.")] = None,
        change: RequirementChange | None = None,
        inherit_from: PlanSource | None = None,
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
        """Create or update one topic's plan. Use a distinct plan_id per topic in the same run before task design; reuse it only to update that topic. Omitted fields are preserved. A Draft can set custom_fields["Behavior Signals"] to a list of comparison, diagnosis or correction labels.

        Use status="Finalized" before execution approval. Give each criterion an id such as
        REQ-001, text and optional method. Add test requests
        with change(kind=add) and verification_only. Use revise for corrections, replace or
        cancel with explicit exclude ids for withdrawals. Questions and unchanged scope need
        no plan write (legacy inquiry/confirm remain optional). For new test requests add a
        verification_only criterion, then renew scope approval and restart any active task.
        Extend a Pending check with tapl_create_task and all relevant requirement_ids, keeping
        independent tests before tasks with unavailable dependencies.
        Use inherit_from only for explicit continuation after inspecting the archived original."""

        return await call_application_write(
            application,
            application.apply_plan,
            plan_id, session_id=session_id,
            **compact_payload(
                title=title,
                summary=summary,
                objective=objective,
                requirements_trace=requirements_trace,
                requirements=[r.model_dump() for r in requirements] if requirements is not None else None,
                change=change.model_dump() if change else None,
                inherit_from=inherit_from.model_dump() if inherit_from else None,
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
        requirement_ids: Annotated[list[RequirementId] | None, Field(max_length=200, description="Criteria owned by this task in spec_id.")] = None,
        requirement_role: Literal["implement", "verify", "both"] | None = None,
        execution_mode: Annotated[Literal["sequential", "parallel"], Field(description="Sequential or explicitly parallel execution.")] = "sequential",
        executor_kind: Annotated[Literal["main", "subagent"], Field(description="Main agent or actual delegated subagent executor.")] = "main",
        parallel_group: Annotated[str | None, Field(description="Shared non-empty group for compatible parallel tasks.")] = None,
        owned_paths: Annotated[list[str] | None, Field(description="Exclusive file or directory paths owned by this task.")] = None,
        depends_on: Annotated[list[str] | None, Field(description="Task ids that must be Completed before this task starts.")] = None,
        custom_fields: CustomFields = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Create or revise one Pending task in a stored plan. Combine related edits and checks. Split by ownership, dependency or risk. Link requirement_ids and use requirement_role=verify for extra tests.
        Only for delegation or overrides, record Task Profile {name, match_reason}, Task Characteristics
        and Execution Decision {executor, delegation_reason, override, model, reasoning_effort, model_reason}
        in custom_fields. Optional Behavior Signals are comparison, diagnosis, correction, monitoring (active
        waits) and external (actions or costs). Finish independent checks before external dependencies."""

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
                requirement_ids=requirement_ids,
                requirement_role=requirement_role,
                execution_mode=execution_mode,
                executor_kind=executor_kind,
                parallel_group=parallel_group,
                owned_paths=owned_paths,
                depends_on=depends_on,
                custom_fields=custom_fields,
            ),
            operation="task_create",
        )


def _register_execution(register_tool: RegisterTool, application: WorkflowApplication) -> None:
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
        execution_metadata: Annotated[dict[str, DispatchSelection] | None, Field(description="Required for a new batch. Map each exact task_id to {model, reasoning_effort} directly from config.subagents.models and live host support. Records SubAgent Model and merges supplied profile, characteristics, rationale and overrides before callers spawn.")] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Atomically dispatch tasks from the same plan and parallel_group. Include execution_metadata keyed by task_id. Verify the manifest before spawning. Never batch tasks from different plans."""

        return await call_application_write(
            application,
            application.dispatch_tasks,
            task_ids, session_id=session_id,
            **compact_payload(
                batch_id=batch_id,
                failure_policy=failure_policy,
                execution_metadata={
                    key: selection.model_dump(exclude_unset=True) for key, selection in execution_metadata.items()
                } if execution_metadata is not None else None,
            ),
            operation="task_dispatch",
        )

    @register_tool(name="tapl_complete_task", title="Complete TAPL task", annotations=WRITE)
    async def complete_task(
        task_id: TaskId,
        verification: Annotated[str, Field(description=tapl_prompt.field_help("task", "verification"), min_length=1)],
        result: Annotated[str, Field(description=tapl_prompt.field_help("task", "result"), min_length=1)],
        checks: Annotated[list[RequirementCheck] | None, Field(max_length=200)] = None,
        execution_id: Annotated[str | None, Field(description="Exact execution id required for a dispatched parallel task.")] = None,
        custom_fields: CustomFields = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Mark a task Completed only after implementation and verification; settle parallel work with its exact execution id. Report checks per requirement with evidence, actual method and environment. Only use passed for observed behavior."""

        return await call_application_write(
            application,
            application.settle_task,
            task_id, session_id=session_id,
            status="Completed",
            **compact_payload(
                verification=verification,
                result=result,
                checks=[c.model_dump() for c in checks] if checks else None,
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
        checks: Annotated[list[RequirementCheck] | None, Field(max_length=200)] = None,
        execution_id: Annotated[str | None, Field(description="Exact execution id required for a dispatched parallel task.")] = None,
        verification: Annotated[str | None, Field(description=f"Current verification evidence, if changed. {tapl_prompt.RECORD_TEXT_HELP}")] = None,
        custom_fields: CustomFields = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Record the blocker and next action. Preserve valid checks per ID, even on mixed outcomes.
        A Blocked task stays incomplete. Do not finish or archive the RUN while blocked.
        """

        return await call_application_write(
            application,
            application.settle_task,
            task_id, session_id=session_id,
            status="Blocked",
            **compact_payload(
                blocker=blocker,
                next_action=next_action,
                checks=[c.model_dump() for c in checks] if checks else None,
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
        """Skip only out-of-scope or superseded work. Never skip an unresolved dependency to advance or finish."""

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


def _register_decisions(register_tool: RegisterTool, application: WorkflowApplication) -> None:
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


def _register_finish(register_tool: RegisterTool, application: WorkflowApplication) -> None:
    @register_tool(name="tapl_finish_run", title="Finish TAPL run", annotations=WRITE)
    async def finish_run(
        result: Annotated[str, Field(description=tapl_prompt.field_help("run", "result"), min_length=1)],
        expected_run_id: ExpectedRunId,
        memory_candidates: Annotated[list[MemoryCandidate] | None, Field(description="At most two lessons meeting all three checks: recurring cues, reduced future search, verified source; implies capture.", max_length=2)] = None,
        memory_uses: Annotated[list[MemoryUse] | None, Field(description="Only memories actually used after checking their original source.", max_length=50)] = None,
        memory_review: Annotated[MemoryReview | None, Field(description="Omit when no candidates remain. An ordinary finish skips automatically. An explicit skip needs a reason, including after failed attempts.")] = None,
        session_id: SessionId = None,
    ) -> dict[str, Any]:
        """Record the final result before archiving only when incomplete_tasks=0. Blocked tasks prevent finishing.

        Omit memory_review when there is nothing to capture. Only capture reusable, verified lessons.
        Use tapl_list_memory_cues to reuse existing labels. Failed slots keep the result and need one
        corrected retry or explicit skip with a reason. A pending capture is never silently skipped.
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
        expected_run_id: ExpectedRunId,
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
            expected_run_id=expected_run_id,
            summary=summary,
            operation="archive_finish",
        )
