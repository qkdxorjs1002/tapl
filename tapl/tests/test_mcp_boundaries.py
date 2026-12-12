"""Exercise the terminal MCP contracts independently of database transitions."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest import mock

import pytest
from mcp import Client

from taplctl import mcp_server


@pytest.mark.parametrize(("name", "arguments"), [
    ("tapl_finish_run", {"result": "Verified"}),
    ("tapl_finish_archive", {"slug": "verified"}),
])
def test_terminal_tools_reject_missing_or_invalid_target(tmp_path: Path, name: str, arguments: dict) -> None:
    with mock.patch.object(mcp_server, "WorkflowApplication") as factory:
        server = mcp_server.create_server(workspace_root=tmp_path, client="codex")

    async def exercise() -> None:
        schema = next(tool.input_schema for tool in await server.list_tools() if tool.name == name)
        assert set(schema["required"]) == {*arguments, "expected_run_id"}
        target = schema["properties"]["expected_run_id"]
        assert target["type"] == "string"
        assert target["minLength"] == 1
        async with Client(server) as client:
            for values in ({}, *({"expected_run_id": value} for value in (None, "", " ", 1))):
                response = await client.call_tool(name, {**arguments, **values, "session_id": "owner"})
                assert response.is_error
                assert "expected_run_id" in response.content[0].text

    asyncio.run(exercise())
    assert not factory.return_value.method_calls


def test_terminal_tools_forward_exact_target_and_keep_archive_identity(tmp_path: Path) -> None:
    with mock.patch.object(mcp_server, "WorkflowApplication") as factory:
        server = mcp_server.create_server(workspace_root=tmp_path, client="codex")
    app = factory.return_value
    active = {"id": "RUN-aB"}
    successor = {"id": "RUN-cD"}
    archive = {"id": "archive-1", "slug": "verified", "run_id": active["id"]}
    app.finish_run.return_value = {"active_run": active, "memory": {"status": "disabled"}}
    app.finish_archive.return_value = {"archive": {**archive, "summary": "Verified"}, "next_active_run": successor}
    app.get_next_actions.side_effect = [
        {"state_summary": {"active_run": active}, "recommendations": [{"name": "archive-run"}]},
        {"state_summary": {"active_run": successor}},
    ]

    async def exercise() -> None:
        target = {"expected_run_id": active["id"], "session_id": "owner"}
        async with Client(server) as client:
            result = await client.call_tool("tapl_finish_run", {**target, "result": "Verified"})
            assert not result.is_error, result.content
            finished = result.structured_content
            assert finished["active_run"] == active
            assert finished["memory"] == {"status": "disabled"}
            assert finished["recommendations"][0]["tool"] == "tapl_finish_archive"
            result = await client.call_tool("tapl_finish_archive", {**target, "slug": "verified", "summary": "Verified"})
            assert not result.is_error, result.content
            archived = result.structured_content
            assert archived["session_id"] == finished["session_id"] == "owner"
            assert archived["archive"] == archive
            assert archived["next_active_run"] == archived["state_summary"]["active_run"] == successor

    asyncio.run(exercise())
    app.finish_run.assert_called_once_with(
        "Verified", expected_run_id=active["id"], memory_candidates=None, memory_uses=None, memory_review=None,
    )
    app.finish_archive.assert_called_once_with("verified", expected_run_id=active["id"], summary="Verified")


def test_receipt_never_attaches_successor_actions_to_a_finished_run(tmp_path):
    app = mock.Mock()
    app.tapl_client = "codex"
    app.finish_run.return_value = {"ok": True, "active_run": {"id": "first"}}
    app.get_next_actions.return_value = {
        "state_summary": {"active_run": {"id": "second"}},
        "recommendations": [{"name": "archive-run"}],
    }
    receipt = asyncio.run(mcp_server.call_application_write(
        app, app.finish_run, "Done", operation="run_finish", session_id="owner", expected_run_id="first",
    ))
    assert receipt["ok"] and receipt["active_run"]["id"] == "first"
    assert "state_summary" not in receipt
    assert receipt["recommendations"][0]["tool"] == "tapl_get_status"
