"""MCP facade for the in-process TAPL workflow application."""

from __future__ import annotations

import os
import sys
from contextlib import nullcontext
from pathlib import Path

from mcp.server import MCPServer

from . import __version__, auto_reindex, db, install as tapl_install, prompt as tapl_prompt, viewer_runtime
from .application import WorkflowApplication
from .clients import client_scope, resolve_client
from .command_runtime import configure_stdio

# Retain direct imports from the original facade for in-process consumers.
from .mcp_models import (
    PLAN_ID_PATTERN, TASK_ID_PATTERN, ItemReferenceUse, MemoryReferenceUse, RunReferenceUse,
    DESTRUCTIVE, READ_ONLY, WRITE, ApprovalSource, CustomFields, ExpectedRunId,
    MemoryCandidate, MemoryReview, MemoryUse, PlanId, ReaderSessionId, ReferenceUse,
    SessionId, SourceDb, SplitRunRequest, TaskId, ViewerBundle, WorkflowMode, WorkType,
)
from .mcp_receipts import (
    compact_batch_receipt, compact_item_payload, compact_payload, compact_validation_receipt,
    mcp_next_recommendations, mcp_write_receipt, select_receipt_fields,
)
from .mcp_tools import VIEWER_SHARED_TOOLS, application_client, call_application, call_application_write, register_tools


SERVER_NAME = "tapl_mcp"


def resolve_workspace_root(start: Path | None = None) -> Path:
    """Bind one MCP application to its exact starting folder, without discovery."""

    return db.find_repo_root(start)


def create_server(
    *,
    workspace_root: Path | None = None,
    instructions: str | None = None,
    refresh_install: bool = False,
    client: str | None = None,
    viewer_mode: bool | None = None,
    agent_viewer: viewer_runtime.AgentViewer | viewer_runtime.SharedBrowser | None = None,
) -> MCPServer[None]:
    """Create a workspace-bound stdio MCP server."""

    if viewer_mode is None:
        viewer_mode = os.environ.get("TAPL_MCP_MODE") == "viewer"
    with client_scope(resolve_client(client)):
        return _create_server(workspace_root=workspace_root, instructions=instructions,
                              refresh_install=refresh_install, viewer_mode=viewer_mode, agent_viewer=agent_viewer)


def _create_server(
    *, workspace_root: Path | None, instructions: str | None, refresh_install: bool, viewer_mode: bool,
    agent_viewer: viewer_runtime.AgentViewer | viewer_runtime.SharedBrowser | None,
) -> MCPServer[None]:
    """Keep host policy active while registering tool schemas and help."""
    selected_client = resolve_client()
    root = resolve_workspace_root(workspace_root)
    if refresh_install and not viewer_mode:
        refresh_options = {"client": selected_client} if selected_client != "codex" else {}
        tapl_install.auto_install_if_needed(start=root, **refresh_options)
        if auto_reindex.is_homebrew_runtime():
            auto_reindex.schedule(root)
        else:
            auto_reindex.schedule(root, cached_only=True)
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

    register_tools(
        server, application, root=root, viewer_mode=viewer_mode,
        instructions=instructions, agent_viewer=agent_viewer,
    )
    return server


def continue_stdio(first: bytes, initialize: dict | None) -> None:
    """Complete an unsent proxy request locally, retaining the launcher role and cwd."""
    import asyncio
    from contextlib import redirect_stdout

    from .mcp_streams import BufferedStdio, Wire

    stdio = BufferedStdio(first)
    # A Viewer handoff has not acknowledged initialize yet. For an Agent,
    # Wire restores only the handshake already served from packaged metadata.
    wire = Wire(stdio, stdio, initialize, lambda: None)
    viewer_mode = os.environ.get("TAPL_MCP_MODE") == "viewer"
    browser = None if viewer_mode else viewer_runtime.SharedBrowser()
    with redirect_stdout(sys.stderr):
        try:
            server = create_server(refresh_install=True, viewer_mode=viewer_mode, agent_viewer=browser)
            asyncio.run(wire.serve(server))
        finally:
            if browser is not None:
                browser.release()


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
