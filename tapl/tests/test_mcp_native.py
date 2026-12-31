from __future__ import annotations

import asyncio
import inspect
import sqlite3
import tempfile
from contextlib import closing
import pytest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from mcp import Client

from taplctl import behavior, config, db, prompt
from taplctl import mcp_server


def _workspace(tmp: str) -> Path:
    root = Path(tmp) / "workspace"
    (root / ".git").mkdir(parents=True)
    db.initialize_workspace(root)
    (root / ".tapl/config.toml").write_text("[subagents]\nenabled = false\n", encoding="utf-8")
    return root


def test_mcp_module_has_no_cli_subprocess_data_plane() -> None:
    source = inspect.getsource(mcp_server)
    assert "create_subprocess_exec" not in source
    assert "run_taplctl" not in source
    assert "TaplCliError" not in source
    assert not hasattr(mcp_server, "run_taplctl")
    assert not hasattr(mcp_server, "run_taplctl_write")


def test_mcp_pins_starting_cwd_and_explicit_root_to_distinct_databases(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = mcp_server.viewer_runtime
    monkeypatch.setattr(runtime, "status", lambda: runtime.Status("service", 9123, "viewer-instance"))
    with tempfile.TemporaryDirectory() as tmp:
        parent = Path(tmp) / "parent"
        child = parent / "한글 child # (branch)"
        sibling = parent / "sibling"
        child.mkdir(parents=True)
        sibling.mkdir()
        (parent / ".git").mkdir()
        (child / ".git").mkdir()
        db.initialize_workspace(parent)
        db.initialize_workspace(sibling)

        with mock.patch.object(Path, "cwd", return_value=child):
            implicit = mcp_server.create_server()
        with mock.patch.object(Path, "cwd", return_value=parent):
            explicit = mcp_server.create_server(workspace_root=sibling)

        async def exercise() -> None:
            for server, summary, workspace in ((implicit, "child session", child), (explicit, "sibling session", sibling)):
                async with Client(server) as client:
                    result = await client.call_tool(
                        "tapl_summarize_run",
                        {"summary": summary, "work_type": "analysis", "workflow_mode": "standard"},
                    )
                    assert not result.is_error
                    receipt = result.structured_content
                    assert receipt["operation"] == "run_summarize"
                    address = urlsplit(receipt["viewer_url"])
                    assert (address.scheme, address.hostname, address.port, address.path, address.query) == (
                        "http", "127.0.0.1", 9123, "/", ""
                    )
                    assert parse_qs(address.fragment) == {
                        "workspace": [str(workspace.resolve())],
                        "run": [receipt["active_run"]["id"]],
                        "source_db": [db.default_db_path(workspace).name],
                    }
                    assert not any(character in str(receipt["viewer_url"]) for character in " ()")

        asyncio.run(exercise())

        def summaries(root: Path) -> list[str]:
            with closing(sqlite3.connect(db.default_db_path(root))) as conn:
                return [row[0] for row in conn.execute("SELECT request_summary FROM workflow_runs")]

        assert summaries(parent) == []
        assert summaries(child) == ["child session"]
        assert summaries(sibling) == ["sibling session"]


def test_mcp_bootstrap_loads_full_policy_and_supports_explicit_retention() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = _workspace(tmp)
        with mock.patch.object(mcp_server, "MCPServer", wraps=mcp_server.MCPServer) as factory:
            server = mcp_server.create_server(workspace_root=root)
        assert factory.call_args.kwargs["instructions"] == prompt.mcp_entry_instructions()

        async def exercise() -> None:
            async with Client(server) as client:
                full = (await client.call_tool("tapl_get_next", {})).structured_content
                expected = (prompt.mcp_server_instructions(subagents=config.load(start=root).subagents)
                            + "\n\n" + behavior.compose().text)
                assert full["workflow_policy"] == expected
                assert full["policy_unchanged"] is False
                assert full["state_summary"]["active_run"] is None
                assert "config" in full and "subagent_guidance" in full
                assert "model_changes" not in full
                cached = (await client.call_tool("tapl_get_next", {"known_policy_revision": full["policy_revision"]})).structured_content
                assert cached["policy_unchanged"] is True
                assert "workflow_policy" not in cached
                assert cached["recommendations"] == full["recommendations"]
                assert cached["state_summary"] == full["state_summary"]
                reloaded = (await client.call_tool("tapl_get_next", {})).structured_content
                assert reloaded["workflow_policy"] == expected
            async with Client(server) as fresh_client:
                fresh = (await fresh_client.call_tool("tapl_get_next", {})).structured_content
                assert fresh["workflow_policy"] == expected

        asyncio.run(exercise())


@pytest.mark.parametrize("custom", ["Custom host policy", ""])
@pytest.mark.parametrize("profile", ["combined", "off"])
def test_mcp_custom_base_is_preserved_with_selected_behavior(custom: str, profile: str) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = _workspace(tmp)
        with (root / ".tapl/config.toml").open("a", encoding="utf-8") as config_file:
            config_file.write(f'\n[behavior]\nprofile="{profile}"\n')
        with mock.patch.object(mcp_server, "MCPServer", wraps=mcp_server.MCPServer) as factory:
            server = mcp_server.create_server(workspace_root=root, instructions=custom)
        assert factory.call_args.kwargs["instructions"] == custom

        async def exercise() -> None:
            async with Client(server) as client:
                full = (await client.call_tool("tapl_get_next", {})).structured_content
                expected = custom + "\n\n" + behavior.compose(profile).text if profile != "off" else custom
                assert full["workflow_policy"] == expected

        asyncio.run(exercise())


def test_mcp_exposes_native_application_tools() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tools = asyncio.run(mcp_server.create_server(workspace_root=_workspace(tmp)).list_tools())

    by_name = {tool.name: tool for tool in tools}
    assert len(tools) == 37
    assert not any(name.startswith("tapl_viewer_") for name in by_name)
    assert "tapl_discard_run" in by_name
    assert by_name["tapl_discard_run"].annotations.destructive_hint
    assert set(by_name["tapl_discard_run"].input_schema["required"]) == {
        "run_id", "confirmation_run_id", "confirmed", "session_id",
    }
    assert "tapl_get_context" in by_name
    assert "tapl_list_archives" in by_name
    assert "tapl_get_archive" in by_name
    assert "tapl_split_run" in by_name
    assert by_name["tapl_get_context"].annotations.read_only_hint
    assert set(by_name["tapl_create_task"].input_schema["required"]) == {
        "task_id",
        "title",
        "spec_id",
        "goal",
        "action",
        "verification",
    }
    plan = by_name["tapl_apply_plan"]
    assert "Finalized" in plan.description
    criterion_id = plan.input_schema["$defs"]["Requirement"]["properties"]["id"]
    assert "REQ-001" in criterion_id["description"]
    assert criterion_id["pattern"].startswith("^REQ-")
    dispatch = by_name["tapl_dispatch_tasks"].input_schema
    metadata = dispatch["properties"]["execution_metadata"]
    assert all(key in metadata["description"] for key in ("task_id", "model", "reasoning_effort"))
    selection = dispatch["$defs"]["DispatchSelection"]
    assert selection["required"] == ["model"]
    assert selection["additionalProperties"] is True
    assert "Required for Codex" in selection["properties"]["reasoning_effort"]["description"]
    split_schema = by_name["tapl_split_run"].input_schema
    assert split_schema["required"] == ["requests"]
    assert split_schema["properties"]["requests"]["minItems"] == 2
    assert set(split_schema["$defs"]["SplitRunRequest"]["required"]) == {
        "key",
        "summary",
        "work_type",
        "workflow_mode",
    }


def test_mcp_record_page_compacts_by_default(tmp_path: Path) -> None:
    with closing(db.connect(db.default_db_path(tmp_path))) as conn:
        db.ensure_active_run(conn, request_summary="Run " * 100, work_type="analysis", workflow_mode="fast")
        db.upsert_item(conn, kind="finding", stable_id="FIND-001", title="Original")

    async def exercise() -> None:
        async with Client(mcp_server.create_server(workspace_root=tmp_path)) as client:
            full = (await client.call_tool("tapl_list_records", {"compact": False})).structured_content
            brief = (await client.call_tool("tapl_list_records", {})).structured_content
            assert full["records"] == brief["records"] and len(brief["records"]) == 1
            assert "active_runs" in full and "active_runs" not in brief
            assert len(full["runs"][0]["request_summary"]) > 160
            assert len(brief["runs"][0]["request_summary"]) == 160

    asyncio.run(exercise())


def test_mcp_split_run_queues_and_activates_dependent_request() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        server = mcp_server.create_server(workspace_root=_workspace(tmp))

        async def exercise() -> list[object]:
            async with Client(server) as client:
                split = await client.call_tool(
                    "tapl_split_run",
                    {
                        "requests": [
                            {
                                "key": "conversation-title",
                                "summary": "Generate conversation titles asynchronously",
                                "work_type": "implementation",
                                "workflow_mode": "standard",
                            },
                            {
                                "key": "suggestion-chips",
                                "summary": "Build suggestion chips from conversation titles",
                                "work_type": "implementation",
                                "workflow_mode": "standard",
                                "depends_on": ["conversation-title"],
                            },
                        ]
                    },
                )
                finished = await client.call_tool(
                    "tapl_finish_run",
                    {"result": "Conversation title generation is complete.", "expected_run_id": split.structured_content["active_run"]["id"], "memory_review": {"decision": "skip", "reason": "Synthetic lifecycle fixture only."}},
                )
                archived = await client.call_tool(
                    "tapl_finish_archive",
                    {"slug": "conversation-title", "expected_run_id": split.structured_content["active_run"]["id"]},
                )
                return [split, finished, archived]

        split, finished, archived = asyncio.run(exercise())

    assert not split.is_error
    assert split.structured_content["operation"] == "run_split"
    assert split.structured_content["active_run"]["split_key"] == "conversation-title"
    assert split.structured_content["queued_runs"][0]["waiting_on"] == [
        "conversation-title"
    ]
    assert finished.structured_content["operation"] == "run_finish"
    assert archived.structured_content["next_active_run"]["split_key"] == "suggestion-chips"
    assert "request_summary" not in archived.structured_content["next_active_run"]


def test_mcp_topic_plans_keep_distinct_ids_and_references() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        server = mcp_server.create_server(workspace_root=_workspace(tmp))

        async def exercise() -> None:
            async with Client(server) as client:
                summarized = await client.call_tool(
                    "tapl_summarize_run",
                    {"summary": "Host patterns and reasoning settings", "work_type": "implementation", "workflow_mode": "standard"},
                )
                run_id = summarized.structured_content["active_run"]["id"]
                for number, topic in enumerate(("Host patterns", "Reasoning settings"), start=1):
                    applied = await client.call_tool(
                        "tapl_apply_plan",
                        {"plan_id": f"PLAN-{number:03d}", "title": topic, "summary": f"REQ-{number:03d}: {topic}", "validation": "Focused regression"},
                    )
                    assert not applied.is_error
                    assert applied.structured_content["item"]["stable_id"] == f"PLAN-{number:03d}"
                    assert "title" not in applied.structured_content["item"]

                status = (await client.call_tool("tapl_get_status", {"full": True})).structured_content
                assert status["active_run"]["id"] == run_id
                assert status["queued_runs"] == []
                assert status["tasks"] == []
                assert [plan["title"] for plan in status["plans"]] == ["Host patterns", "Reasoning settings"]

                created = await client.call_tool(
                    "tapl_create_task",
                    {"task_id": "TASK-001", "title": "Configure reasoning", "spec_id": "PLAN-002", "goal": "Expose reasoning settings", "action": "Implement settings", "verification": "Settings round trip"},
                )
                assert not created.is_error
                status = (await client.call_tool("tapl_get_status", {"full": True})).structured_content
                assert status["tasks"][0]["spec_id"] == "PLAN-002"
                assert {plan["run_id"] for plan in status["plans"]} == {run_id}

        asyncio.run(exercise())


def test_mcp_native_sequential_lifecycle_never_spawns_cli() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        server = mcp_server.create_server(workspace_root=_workspace(tmp))

        async def exercise() -> list[object]:
            async with Client(server) as client:
                return [
                    await client.call_tool(
                        "tapl_summarize_run",
                        {
                            "summary": "Native MCP lifecycle",
                            "work_type": "implementation",
                            "workflow_mode": "standard",
                        },
                    ),
                    await client.call_tool(
                        "tapl_apply_plan",
                        {
                            "plan_id": "PLAN-001",
                            "title": "Native application plan",
                            "summary": "REQ-001: use the direct application boundary.",
                            "objective": "Exercise MCP without a CLI process.",
                            "requirements_trace": "REQ-001 maps to the native lifecycle.",
                            "selected_approach": "Call WorkflowApplication from worker threads.",
                            "affected_files": "Temporary TAPL database only.",
                            "execution_order": "Create, approve, start, complete, archive.",
                            "risks": "Adapter fields could drift from the application API.",
                            "validation": "Run focused native MCP tests.",
                            "status": "Finalized",
                        },
                    ),
                    await client.call_tool(
                        "tapl_create_task",
                        {
                            "task_id": "TASK-001",
                            "title": "Exercise native MCP lifecycle",
                            "spec_id": "PLAN-001",
                            "goal": "Prove the direct MCP data plane.",
                            "action": "Invoke every representative lifecycle adapter.",
                            "verification": "Native MCP calls succeed without subprocesses.",
                            "custom_fields": {"adapter": "native"},
                        },
                    ),
                    await client.call_tool(
                        "tapl_approve_execution",
                        {"prompt": "Execute TASK-001", "source": "explicit_user"},
                    ),
                    await client.call_tool("tapl_start_task", {"task_id": "TASK-001"}),
                    await client.call_tool(
                        "tapl_add_finding",
                        {
                            "title": "Native adapter reached",
                            "finding": "MCP called the application boundary directly.",
                            "related_ids": "TASK-001",
                        },
                    ),
                    await client.call_tool(
                        "tapl_complete_task",
                        {
                            "task_id": "TASK-001",
                            "verification": "Focused native tests passed.",
                            "result": "Direct lifecycle completed.",
                        },
                    ),
                    await client.call_tool("tapl_get_context", {"event": "Manual"}),
                    await client.call_tool("tapl_validate_state", {}),
                    await client.call_tool(
                        "tapl_finish_run",
                        {"result": "Native MCP lifecycle verified.", "expected_run_id": (run_id := (await client.call_tool("tapl_get_status", {})).structured_content["active_run"]["id"]), "memory_review": {"decision": "skip", "reason": "Synthetic lifecycle fixture only."}},
                    ),
                    await client.call_tool(
                        "tapl_finish_archive",
                        {"slug": "native-mcp-lifecycle", "expected_run_id": run_id, "summary": "Direct MCP data plane."},
                    ),
                    await client.call_tool("tapl_get_status", {}),
                ]

        with mock.patch.object(
            asyncio,
            "create_subprocess_exec",
            side_effect=AssertionError("MCP must not spawn taplctl"),
        ):
            calls = asyncio.run(exercise())

    failures = [call.content[0].text for call in calls if call.is_error]
    assert failures == []
    assert calls[0].structured_content["operation"] == "run_summarize"
    assert calls[2].structured_content["operation"] == "task_create"
    assert calls[6].structured_content["operation"] == "task_complete"
    assert calls[7].structured_content["active_run"]["present"] is True
    assert calls[-1].structured_content["active_run"] is None

def test_agent_read_defaults_preserve_originals_and_viewer(tmp_path: Path) -> None:
    root = _workspace(str(tmp_path))

    async def exercise() -> None:
        async with Client(mcp_server.create_server(workspace_root=root)) as client:
            async def call(name, **args):
                result = await client.call_tool("tapl_" + name, args)
                assert not result.is_error, result.content
                return result.structured_content

            run = await call("summarize_run", summary="Inspect", work_type="analysis", workflow_mode="standard")
            run_id = run["active_run"]["id"]
            plan = await call("apply_plan", title="Read", status="Finalized", objective="Inspect the data",
                              requirements=[{"id": "REQ-1", "text": "Check the original"}])
            await call("get_item", item_id=plan["item"]["id"])
            for name, args in [("get_status", {"full": True}), ("get_run", {"run_id": run_id})]:
                short = await call(name, **args)
                original = await call(name, **args, compact=False)
                assert sum(short["reference_counts"].values()) == len(original["references"])
                assert "references" not in short and "body" not in short["plans"][0]
                assert original["plans"][0]["body"] and original["plans"][0]["coverage"]
                assert "coverage" not in short["plans"][0] and short["coverage"] == original["coverage"]
                assert short["plans"][0]["objective"] == "Inspect the data"
                assert short["plans"][0]["source_db"] == original["plans"][0]["source_db"]
                if name == "get_status":
                    assert set(short["schema"]) == {"schema_version"}
                    assert "config" not in short and "active_runs" not in short
                    assert original["active_runs"] and original["config"]
            for name in ("validate_state", "get_context"):
                full = await call(name, compact=False)
                assert full.pop("config")
                assert (await call(name)) == full
            settings = (await call("get_settings"))["settings"]
            detailed = (await call("get_settings", compact=False))["settings"]
            assert detailed.pop("fields") and detailed.pop("defaults")
            assert settings == detailed and settings["revision"] and settings["values"]
            assert (await call("save_settings", expected_revision="stale", values={}))["code"] == "settings_conflict"
        async with Client(mcp_server.create_server(workspace_root=root, viewer_mode=True)) as viewer:
            for tool in (await viewer.list_tools()).tools:
                flag = tool.input_schema["properties"].get("compact")
                if flag:
                    assert flag["default"] is False
            full = (await viewer.call_tool("tapl_get_run", {"run_id": run_id})).structured_content
            assert "references" in full and full["plans"][0]["body"]
            assert (await viewer.call_tool("tapl_get_settings", {})).structured_content["settings"]["fields"]

    asyncio.run(exercise())


def test_archive_default_pages_and_explicit_events(tmp_path: Path) -> None:
    root = _workspace(str(tmp_path))
    with closing(db.connect(db.default_db_path(root))) as conn:
        for i in range(13):
            run = db.ensure_active_run(conn, request_summary=f"Request {i}")
            db.upsert_item(conn, kind="finding", stable_id="FIND-001", title="Original", body="Evidence")
            db.archive_active_run(conn, expected_run_id=run["id"], slug=f"archive-{i}",
                                  summary="Text" * 60, memory_review_enabled=False)

    async def exercise() -> None:
        async with Client(mcp_server.create_server(workspace_root=root)) as client:
            async def call(name="list_archives", **args):
                result = await client.call_tool("tapl_" + name, args)
                assert not result.is_error, result.content
                return result.structured_content

            first, last, full = await call(), await call(offset=10), await call(compact=False)
            assert first["has_more"] and not last["has_more"]
            assert len(first["archives"]) == 10 and len(last["archives"]) == 3
            assert [r["id"] for r in first["archives"] + last["archives"]] == [r["id"] for r in full["archives"]]
            assert len(first["archives"][0]["summary"]) <= 161 and "request_summary" in full["archives"][0]
            archive = dict(archive_id="archive-1")
            brief = await call("get_archive", **archive)
            original = await call("get_archive", **archive, compact=False)
            assert "events" not in brief and brief["event_count"] == len(original["events"])
            assert brief["items"][0]["body"] == "Evidence"
            assert (await call("get_archive", **archive, include_events=True))["events"] == original["events"]

    asyncio.run(exercise())

def test_compact_projection_keeps_foreign_runs_and_counts_reference_stages():
    from taplctl.mcp_receipts import compact_read

    run = {"id": "x", "writable": True, "source_db": "local"}
    other = {**run, "writable": False, "source_db": "other"}
    payload = {"active_run": run, "active_runs": [run, other], "references": [
        {"stage": stage} for stage in ["retrieved", "retrieved", "opened", "used"]
    ]}
    brief = compact_read(payload)
    assert brief["reference_counts"] == {"retrieved": 2, "opened": 1, "used": 1}
    assert brief["active_runs"] == [run, other] and len(payload["references"]) == 4
