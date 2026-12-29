from __future__ import annotations

import contextlib
import concurrent.futures
import hashlib
import io
import argparse
import asyncio
import base64
import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
import warnings
import zipfile
from pathlib import Path
from unittest import mock

from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from taplctl import (
    __version__,
    cli as tapl_cli,
    config as tapl_config,
    config_editor as tapl_config_editor,
    db as tapl_db,
    embeddings as tapl_embeddings,
    hooks as tapl_hooks,
    install as tapl_install,
    mcp_server as tapl_mcp,
    mcp_tools,
    prompt as tapl_prompt,
    updater as tapl_updater,
    validation as tapl_validation,
)


class TaplRuntimeTests(unittest.TestCase):
    def tapl_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        return env

    def run_management_cli(
        self, db_path: Path, *args: str, input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "taplctl", "--db", str(db_path), *args],
            input=input_text,
            text=True,
            capture_output=True,
            check=False,
            env=self.tapl_env(),
        )

    def run_taplctl(
        self,
        *args: str,
        input_text: str | None = None,
        cwd: Path | None = None,
        env_overrides: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = self.tapl_env()
        if env_overrides:
            env.update(env_overrides)
        return subprocess.run(
            [sys.executable, "-m", "taplctl", *args],
            input=input_text,
            text=True,
            capture_output=True,
            check=False,
            env=env,
            cwd=str(cwd) if cwd else None,
        )

    def test_version_comes_from_pyproject(self) -> None:
        with (ROOT / "pyproject.toml").open("rb") as pyproject_file:
            pyproject = tomllib.load(pyproject_file)
        expected_version = pyproject["project"]["version"]

        self.assertEqual(__version__, expected_version)

        version = self.run_taplctl("--version")
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertEqual(version.stdout.strip(), f"taplctl {expected_version}")

    def test_stop_auto_archive_keeps_planning_run_active(self) -> None:
        planning_state = {
            "active_run": {"work_type": "planning", "result_summary": ""},
            "plans": [],
            "tasks": [],
            "findings": [],
            "active_batches": [],
            "active_executions": [],
            "incomplete_tasks": 0,
        }
        check = {"errors": []}

        self.assertFalse(
            tapl_hooks.should_auto_archive_on_stop(
                planning_state,
                check,
                False,
                {"assistant_response": "The requested plan was reported."},
            )
        )

        completed_planning_state = {
            **planning_state,
            "tasks": [{"status": "Completed"}],
        }
        self.assertFalse(
            tapl_hooks.should_auto_archive_on_stop(
                completed_planning_state,
                check,
                False,
            )
        )

        answer_state = {
            **planning_state,
            "active_run": {"work_type": "answer", "request_summary": "A short question", "result_summary": ""},
        }
        self.assertTrue(
            tapl_hooks.should_auto_archive_on_stop(
                answer_state,
                check,
                False,
                {"assistant_response": "The requested answer was reported."},
            )
        )
        referenced_state = {
            **answer_state,
            "active_run": {**answer_state["active_run"], "request_summary": tapl_db.DEFAULT_REQUEST_SUMMARY},
            "references": [{"kind": "history", "stage": "opened"}],
        }
        self.assertTrue(tapl_hooks.should_auto_archive_on_stop(
            referenced_state, check, False, {"assistant_response": "The referenced answer was reported."},
        ))

    def test_stop_keeps_untitled_empty_run_available_for_the_next_request(self) -> None:
        session_id = "codex-stop-placeholder"
        with tempfile.TemporaryDirectory() as directory, contextlib.closing(
            tapl_db.connect(Path(directory) / "tapl.db", session_id=session_id)
        ) as conn:
            def hook(event: str, **payload: object) -> dict:
                return tapl_hooks.handle_event(
                    conn, event=event, mode="observe", tool=None,
                    payload={"session_id": session_id, **payload}, client="codex",
                )

            hook("UserPromptSubmit", prompt="Thanks")
            placeholder = tapl_db.active_run(conn)
            self.assertEqual(placeholder["request_summary"], tapl_db.DEFAULT_REQUEST_SUMMARY)
            stopped = hook("Stop", last_assistant_message="You're welcome.")
            self.assertTrue(stopped["ok"])
            self.assertNotIn("archive", stopped)
            self.assertEqual(tapl_db.list_archives(conn), [])
            self.assertEqual(tapl_db.active_run(conn)["id"], placeholder["id"])

            hook("UserPromptSubmit", prompt="What is the workflow mode?")
            self.assertEqual(tapl_db.active_run(conn)["id"], placeholder["id"])
            tapl_db.update_active_run_summary(
                conn, request_summary="Explain workflow modes", work_type="answer", workflow_mode="fast",
            )
            stopped = hook("Stop", last_assistant_message="Fast, Standard, and Strict are workflow modes.")
            self.assertEqual(stopped["archive"]["run_id"], placeholder["id"])
            self.assertIn("Fast, Standard, and Strict are workflow modes.", stopped["archive"]["summary"])
            self.assertIsNone(tapl_db.active_run(conn))

    def test_mcp_tools_expose_typed_high_level_contracts(self) -> None:
        server = tapl_mcp.create_server(workspace_root=Path.cwd())
        tools = asyncio.run(server.list_tools())
        by_name = {tool.name: tool for tool in tools}

        self.assertEqual(len(tools), 37)
        self.assertIn("tapl_get_status", by_name)
        self.assertIn("tapl_get_context", by_name)
        self.assertIn("tapl_list_archives", by_name)
        self.assertIn("tapl_get_archive", by_name)
        self.assertIn("tapl_apply_plan", by_name)
        self.assertIn("tapl_split_run", by_name)
        self.assertIn("tapl_create_task", by_name)
        self.assertIn("tapl_finish_archive", by_name)
        self.assertTrue(by_name["tapl_get_status"].annotations.read_only_hint)
        self.assertFalse(by_name["tapl_create_task"].annotations.read_only_hint)
        self.assertFalse(by_name["tapl_create_task"].annotations.open_world_hint)

        task_schema = by_name["tapl_create_task"].input_schema
        self.assertEqual(
            set(task_schema["required"]),
            {"task_id", "title", "spec_id", "goal", "action", "verification"},
        )
        self.assertEqual(task_schema["properties"]["task_id"]["pattern"], r"^TASK-\d{3,}$")
        self.assertEqual(
            task_schema["properties"]["execution_mode"]["enum"],
            ["sequential", "parallel"],
        )
        self.assertNotIn("workspace", task_schema["properties"])
        dispatch_tool = by_name["tapl_dispatch_tasks"]
        self.assertIn(
            "before callers spawn",
            dispatch_tool.input_schema["properties"]["execution_metadata"]["description"],
        )
        self.assertIn("before returning its spawn manifest", dispatch_tool.description)
        summarize_schema = by_name["tapl_summarize_run"].input_schema
        self.assertEqual(
            set(summarize_schema["required"]),
            {"summary", "work_type", "workflow_mode"},
        )
        self.assertEqual(
            summarize_schema["properties"]["work_type"]["enum"],
            ["answer", "investigation", "analysis", "planning", "implementation", "mixed"],
        )
        self.assertEqual(
            summarize_schema["properties"]["workflow_mode"]["enum"],
            ["fast", "standard", "strict"],
        )

    def test_every_mcp_write_tool_routes_through_compact_receipt_with_next(self) -> None:
        server = tapl_mcp.create_server(workspace_root=Path.cwd())
        calls = (
            (
                "tapl_split_run",
                {
                    "requests": [
                        {
                            "key": "first",
                            "summary": "First request",
                            "work_type": "analysis",
                            "workflow_mode": "standard",
                        },
                        {
                            "key": "second",
                            "summary": "Second request",
                            "work_type": "analysis",
                            "workflow_mode": "standard",
                        },
                    ]
                },
            ),
            (
                "tapl_summarize_run",
                {"summary": "Receipt routing", "work_type": "analysis", "workflow_mode": "standard"},
            ),
            ("tapl_apply_plan", {}),
            (
                "tapl_create_task",
                {
                    "task_id": "TASK-001",
                    "title": "Route task write",
                    "spec_id": "PLAN-001",
                    "goal": "Exercise the write facade.",
                    "action": "Call the tool.",
                    "verification": "The compact helper is invoked.",
                },
            ),
            ("tapl_start_task", {"task_id": "TASK-001"}),
            ("tapl_dispatch_tasks", {"task_ids": ["TASK-001", "TASK-002"]}),
            (
                "tapl_complete_task",
                {"task_id": "TASK-001", "verification": "Verified", "result": "Done"},
            ),
            (
                "tapl_block_task",
                {"task_id": "TASK-001", "blocker": "Blocked", "next_action": "Resolve"},
            ),
            ("tapl_skip_task", {"task_id": "TASK-001", "result": "Superseded"}),
            ("tapl_cancel_batch", {"batch_id": "BATCH-001", "reason": "Cancelled"}),
            ("tapl_recover_batch", {"batch_id": "BATCH-001", "reason": "Recover"}),
            ("tapl_add_finding", {"title": "Finding"}),
            ("tapl_approve_execution", {"prompt": "Approve"}),
            ("tapl_reject_execution", {"prompt": "Reject"}),
            ("tapl_finish_run", {"result": "Finished", "expected_run_id": "current"}),
            ("tapl_finish_archive", {"slug": "receipt-routing", "expected_run_id": "current"}),
        )

        async def fake_write(
            application: object,
            method: object,
            *args: object,
            operation: str,
            **kwargs: object,
        ) -> dict[str, object]:
            del application, method, args, kwargs
            return {
                "ok": True,
                "operation": operation,
                "recommendations": [{"tool": "tapl_get_status"}],
            }

        async def exercise() -> list[object]:
            async with Client(server) as client:
                return [await client.call_tool(name, arguments) for name, arguments in calls]

        with mock.patch.object(
            mcp_tools,
            "call_application_write",
            new=mock.AsyncMock(side_effect=fake_write),
        ) as write:
            results = asyncio.run(exercise())

        self.assertEqual(write.await_count, len(calls))
        self.assertEqual(len(calls), 16)
        for result in results:
            self.assertFalse(result.is_error)
            self.assertIn("operation", result.structured_content)
            self.assertIn("recommendations", result.structured_content)

    def test_mcp_successful_write_keeps_receipt_when_next_lookup_fails(self) -> None:
        raw_write = {
            "ok": True,
            "active_run": {
                "id": "run-id",
                "slug": "active",
                "status": "active",
                "work_type": "implementation",
                "workflow_mode": "strict",
                "record_mode": "planned",
                "request_summary": "Do not echo this body",
            },
        }
        application = mock.Mock()
        application.get_next_actions.side_effect = RuntimeError("next unavailable")
        receipt = asyncio.run(
            tapl_mcp.call_application_write(
                application,
                lambda: raw_write,
                operation="run_summarize",
            )
        )

        self.assertTrue(receipt["ok"])
        self.assertNotIn("request_summary", receipt["active_run"])
        self.assertTrue(receipt["policy_refresh_required"])
        self.assertEqual([r["tool"] for r in receipt["recommendations"]], ["tapl_get_next", "tapl_get_status"])

    def test_tapl_mcp_stdio_entrypoint_negotiates_and_calls_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".git").mkdir(parents=True)
            tapl_db.initialize_workspace(workspace)
            (workspace / ".tapl/config.toml").write_text(
                "[subagents]\nenabled = false\n", encoding="utf-8",
            )
            params = StdioServerParameters(
                command=sys.executable,
                # Exercise the real module entrypoint without refreshing the
                # developer's user-global installation during a unit test.
                args=["-c", (
                    "import runpy\nfrom pathlib import Path\nfrom unittest.mock import patch\n"
                    f"with patch.object(Path, 'home', return_value=Path({str(Path(tmp) / 'isolated-user')!r})):\n"
                    "    runpy.run_module('taplctl.mcp_server', run_name='__main__', alter_sys=True)\n"
                )],
                cwd=workspace,
            )

            async def exercise() -> tuple[object, object]:
                async with Client(stdio_client(params)) as client:
                    tools = await client.list_tools()
                    result = await client.call_tool(
                        "tapl_summarize_run",
                        {
                            "summary": "stdio MCP smoke test",
                            "work_type": "analysis",
                            "workflow_mode": "standard",
                        },
                    )
                    return tools, result

            tools, result = asyncio.run(exercise())
            self.assertEqual(len(tools.tools), 37)
            self.assertFalse(result.is_error)
            receipt = result.structured_content
            self.assertEqual(receipt["operation"], "run_summarize")
            self.assertEqual(receipt["active_run"]["work_type"], "analysis")
            self.assertEqual(receipt["active_run"]["workflow_mode"], "standard")
            self.assertEqual(receipt["active_run"]["record_mode"], "planned")
            self.assertNotIn("request_summary", receipt["active_run"])
            self.assertIn("tapl_apply_plan", [action["tool"] for action in receipt["recommendations"]])

    def test_mcp_tools_complete_a_sequential_workflow_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".git").mkdir(parents=True)
            tapl_db.initialize_workspace(workspace)
            server = tapl_mcp.create_server(workspace_root=workspace)

            async def exercise() -> list[object]:
                async with Client(server) as client:
                    calls = [
                        await client.call_tool(
                            "tapl_summarize_run",
                            {
                                "summary": "MCP lifecycle",
                                "work_type": "implementation",
                                "workflow_mode": "standard",
                            },
                        ),
                        await client.call_tool(
                            "tapl_apply_plan",
                            {
                                "plan_id": "PLAN-001",
                                "title": "MCP lifecycle plan",
                                "summary": "REQ-001: exercise the typed MCP lifecycle.",
                                "objective": "Verify the MCP facade end to end.",
                                "requirements_trace": "REQ-001: map typed calls to taplctl JSON.",
                                "selected_approach": "Use the in-memory MCP client against a temporary workspace.",
                                "affected_files": "Temporary TAPL database only.",
                                "execution_order": "Plan, task, approve, execute, verify, archive.",
                                "risks": "Subprocess mapping could diverge from the CLI contract.",
                                "validation": "Require every MCP result to succeed.",
                                "status": "Finalized",
                            },
                        ),
                        await client.call_tool(
                            "tapl_create_task",
                            {
                                "task_id": "TASK-001",
                                "title": "Exercise MCP lifecycle",
                                "spec_id": "PLAN-001",
                                "goal": "Complete one sequential MCP-managed task.",
                                "action": "Call the typed lifecycle tools in order.",
                                "verification": "All returned tool results are successful.",
                            },
                        ),
                        await client.call_tool(
                            "tapl_create_task",
                            {
                                "task_id": "TASK-002",
                                "title": "Verify MCP lifecycle",
                                "spec_id": "PLAN-001",
                                "goal": "Validate the completed MCP-managed state.",
                                "action": "Run TAPL validation after implementation settlement.",
                                "verification": "tapl_validate_state succeeds.",
                                "depends_on": ["TASK-001"],
                            },
                        ),
                        await client.call_tool(
                            "tapl_approve_execution",
                            {"prompt": "Execute TASK-001 from PLAN-001", "source": "explicit_user"},
                        ),
                        await client.call_tool("tapl_start_task", {"task_id": "TASK-001"}),
                        await client.call_tool(
                            "tapl_add_finding",
                            {
                                "title": "MCP mapping exercised",
                                "source": "automated test",
                                "finding": "Typed calls reached the CLI JSON handlers.",
                                "impact": "The facade follows the existing lifecycle implementation.",
                                "related_ids": "PLAN-001, TASK-001",
                            },
                        ),
                        await client.call_tool(
                            "tapl_complete_task",
                            {
                                "task_id": "TASK-001",
                                "verification": "Every prior MCP call succeeded.",
                                "result": "Sequential workflow completed.",
                            },
                        ),
                        await client.call_tool("tapl_start_task", {"task_id": "TASK-002"}),
                        await client.call_tool("tapl_validate_state", {}),
                        await client.call_tool(
                            "tapl_complete_task",
                            {
                                "task_id": "TASK-002",
                                "verification": "The MCP lifecycle state validated successfully.",
                                "result": "Verification task completed.",
                            },
                        ),
                        await client.call_tool("tapl_validate_state", {}),
                        await client.call_tool(
                            "tapl_finish_run",
                            {"result": "MCP sequential lifecycle verified.", "expected_run_id": (run_id := (await client.call_tool("tapl_get_status", {})).structured_content["active_run"]["id"]), "memory_review": {"decision": "skip", "reason": "Synthetic lifecycle fixture only."}},
                        ),
                        await client.call_tool(
                            "tapl_finish_archive",
                            {"slug": "mcp-sequential-lifecycle", "expected_run_id": run_id, "summary": "End-to-end MCP lifecycle."},
                        ),
                        await client.call_tool("tapl_get_status", {}),
                    ]
                    return calls

            calls = asyncio.run(exercise())
            failures = [
                call.content[0].text
                for call in calls
                if call.is_error
            ]
            self.assertEqual(failures, [])
            read_call_indexes = {9, 11, 14}
            for index, call in enumerate(calls):
                if index not in read_call_indexes:
                    self.assertIn("operation", call.structured_content)
                    self.assertIn("recommendations", call.structured_content)
            self.assertIsNone(calls[-1].structured_content["active_run"])

    def test_mcp_lightweight_run_finishes_without_plan_or_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".git").mkdir(parents=True)
            tapl_db.initialize_workspace(workspace)
            (workspace / ".tapl/config.toml").write_text(
                "[subagents]\nenabled = false\n", encoding="utf-8",
            )
            server = tapl_mcp.create_server(workspace_root=workspace)

            async def exercise() -> list[object]:
                async with Client(server) as client:
                    summarized = await client.call_tool(
                        "tapl_summarize_run",
                        {
                            "summary": "Answer a simple question",
                            "work_type": "answer",
                            "workflow_mode": "fast",
                        },
                    )
                    finished = await client.call_tool(
                        "tapl_finish_run",
                        {"result": "Answered directly.", "expected_run_id": (await client.call_tool("tapl_get_status", {})).structured_content["active_run"]["id"], "memory_review": {"decision": "skip", "reason": "Synthetic lifecycle fixture only."}},
                    )
                    archived = await client.call_tool(
                        "tapl_finish_archive",
                        {"slug": "lightweight-question", "expected_run_id": summarized.structured_content["active_run"]["id"]},
                    )
                    return [summarized, finished, archived]

            summarized, finished, archived = asyncio.run(exercise())
            self.assertEqual(
                summarized.structured_content["active_run"]["work_type"],
                "answer",
            )
            self.assertEqual(
                summarized.structured_content["active_run"]["workflow_mode"],
                "fast",
            )
            self.assertEqual(
                summarized.structured_content["active_run"]["record_mode"],
                "lightweight",
            )
            self.assertEqual(
                summarized.structured_content["recommendations"][0]["tool"],
                "tapl_get_next",
            )
            self.assertTrue(summarized.structured_content["policy_refresh_required"])
            self.assertIn("tapl_finish_run", [action["tool"] for action in summarized.structured_content["recommendations"]])
            self.assertEqual(
                finished.structured_content["recommendations"][0]["tool"],
                "tapl_finish_archive",
            )
            self.assertEqual(archived.structured_content["operation"], "archive_finish")
            for call in (summarized, finished, archived):
                self.assertFalse(call.is_error)
                self.assertIn("recommendations", call.structured_content)

    def test_nested_git_and_parent_database_do_not_redirect_working_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            child_repo = workspace / "services" / "child"
            nested_dir = child_repo / "src"
            (workspace / ".git").mkdir(parents=True)
            (child_repo / ".git").mkdir(parents=True)
            nested_dir.mkdir()

            self.assertEqual(tapl_db.find_repo_root(nested_dir), nested_dir.resolve())

            initialized = tapl_db.initialize_workspace(workspace)

            self.assertEqual(initialized["workspace_root"], str(workspace.resolve()))
            self.assertEqual(initialized["db_action"], "created")
            self.assertIsNone(tapl_db.find_workspace_root(nested_dir))
            self.assertEqual(tapl_db.find_repo_root(nested_dir), nested_dir.resolve())
            self.assertEqual(
                tapl_db.default_db_path(nested_dir),
                tapl_db.local_db_path(nested_dir),
            )
            self.assertTrue(any((workspace / ".tapl").glob("tapl-*.db")))

            child = tapl_db.initialize_workspace(nested_dir)
            self.assertEqual(child["workspace_root"], str(nested_dir.resolve()))
            self.assertEqual(tapl_db.find_workspace_root(nested_dir), nested_dir.resolve())

    def test_selected_folder_database_takes_priority_over_parent_and_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            child_repo = workspace / "child"
            child_repo.mkdir(parents=True)
            (workspace / ".git").mkdir()
            (child_repo / ".git").mkdir()
            tapl_db.initialize_workspace(workspace)
            tapl_db.initialize_workspace(child_repo)

            sibling = workspace / "sibling"
            sibling.mkdir()
            tapl_db.initialize_workspace(sibling)

            self.assertEqual(
                tapl_db.default_db_path(child_repo),
                tapl_db.local_db_path(child_repo),
            )
            self.assertEqual(tapl_db.find_workspace_root(child_repo), child_repo.resolve())
            self.assertEqual(tapl_db.find_workspace_root(sibling), sibling.resolve())

    def test_init_workspace_root_is_explicit_and_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            workspace = base / "workspace"
            outside = base / "outside"
            home = base / "home"
            outside.mkdir()
            home.mkdir()
            env = {"HOME": str(home)}

            initialized = self.run_taplctl(
                "init",
                "--workspace-root",
                str(workspace),
                "--json",
                cwd=outside,
                env_overrides=env,
            )
            self.assertEqual(initialized.returncode, 0, initialized.stderr)
            payload = json.loads(initialized.stdout)
            self.assertEqual(payload["workspace_root"], str(workspace.resolve()))
            self.assertEqual(payload["db_action"], "created")
            self.assertTrue(any((workspace / ".tapl").glob("tapl-*.db")))
            self.assertNotIn("workspace_marker", payload)
            self.assertNotIn("workspace_marker_action", payload)
            self.assertFalse((outside / ".tapl").exists())

            repeated = self.run_taplctl(
                "init",
                "--workspace-root",
                str(workspace),
                "--json",
                cwd=outside,
                env_overrides=env,
            )
            self.assertEqual(repeated.returncode, 0, repeated.stderr)
            repeated_payload = json.loads(repeated.stdout)
            self.assertEqual(repeated_payload["db_action"], "unchanged")

            conflict = self.run_taplctl(
                "--db",
                str(base / "custom.db"),
                "init",
                "--workspace-root",
                str(workspace),
            )
            self.assertEqual(conflict.returncode, 1)
            self.assertIn("--workspace-root cannot be combined with --db", conflict.stderr)

    def test_database_migrations_preserve_task_data_and_backfill_plan_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tapl.db"
            conn = tapl_db.connect(db_path)
            try:
                tapl_db.upsert_task(
                    conn,
                    task_id="TASK-001",
                    title="Preserve task data",
                    status="Completed",
                    spec_id="PLAN-001",
                    verification="Migration smoke",
                    result="Done",
                )
                tapl_db.upsert_item(
                    conn,
                    kind="plan",
                    stable_id="PLAN-001",
                    title="Backfilled plan",
                    body="Existing plan body",
                )
            finally:
                conn.close()

            with sqlite3.connect(db_path) as legacy:
                legacy.execute(
                    "ALTER TABLE tasks ADD COLUMN required_subagent TEXT NOT NULL DEFAULT ''"
                )
                legacy.execute("UPDATE tasks SET required_subagent = '@senior-worker'")
                legacy.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")

            migrated = tapl_db.connect(db_path)
            try:
                task = tapl_db.get_active_task(migrated, "TASK-001")
                plan = tapl_db.get_active_plan(migrated, "PLAN-001")
                columns = {row["name"] for row in migrated.execute("PRAGMA table_info(tasks)")}
                self.assertEqual(task["verification"], "Migration smoke")
                self.assertEqual(task["result"], "Done")
                self.assertEqual(plan["plan_id"], "PLAN-001")
                self.assertNotIn("required_subagent", columns)
                self.assertEqual(
                    tapl_db.get_meta(migrated)["schema_version"], str(tapl_db.SCHEMA_VERSION)
                )
            finally:
                migrated.close()

    def test_v8_workflow_modes_migrate_to_explicit_classification_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tapl.db"
            with sqlite3.connect(db_path) as legacy:
                legacy.executescript(
                    """
                    CREATE TABLE meta (
                      key TEXT PRIMARY KEY,
                      value TEXT NOT NULL
                    );
                    INSERT INTO meta(key, value) VALUES('schema_version', '8');
                    CREATE TABLE workflow_runs (
                      id TEXT PRIMARY KEY,
                      slug TEXT NOT NULL,
                      status TEXT NOT NULL,
                      request_summary TEXT NOT NULL DEFAULT '',
                      result_summary TEXT NOT NULL DEFAULT '',
                      workflow_mode TEXT NOT NULL DEFAULT 'planned'
                        CHECK (workflow_mode IN ('planned', 'lightweight')),
                      created_at TEXT NOT NULL,
                      updated_at TEXT NOT NULL,
                      archived_at TEXT
                    );
                    INSERT INTO workflow_runs(
                      id, slug, status, request_summary, workflow_mode, created_at, updated_at
                    ) VALUES
                      ('legacy-fast', 'legacy-fast', 'archived', 'Small answer', 'lightweight', '2026-01-01', '2026-01-01'),
                      ('legacy-planned', 'active', 'active', 'Durable work', 'planned', '2026-01-02', '2026-01-02');
                    """
                )

            migrated = tapl_db.connect(db_path)
            try:
                columns = {
                    row["name"] for row in migrated.execute("PRAGMA table_info(workflow_runs)")
                }
                rows = {
                    row["id"]: dict(row)
                    for row in migrated.execute(
                        "SELECT id, work_type, workflow_mode, record_mode FROM workflow_runs"
                    )
                }
                self.assertEqual(
                    {
                        "work_type",
                        "workflow_mode",
                        "record_mode",
                        "split_group_id",
                        "split_key",
                        "split_position",
                    }
                    - columns,
                    set(),
                )
                self.assertIsNotNone(
                    migrated.execute(
                        "SELECT 1 FROM sqlite_master "
                        "WHERE type = 'table' AND name = 'workflow_run_dependencies'"
                    ).fetchone()
                )
                self.assertEqual(
                    rows["legacy-fast"],
                    {
                        "id": "legacy-fast",
                        "work_type": "answer",
                        "workflow_mode": "fast",
                        "record_mode": "lightweight",
                    },
                )
                self.assertEqual(
                    rows["legacy-planned"],
                    {
                        "id": "legacy-planned",
                        "work_type": "mixed",
                        "workflow_mode": "standard",
                        "record_mode": "planned",
                    },
                )
                self.assertEqual(tapl_db.get_meta(migrated)["schema_version"], str(tapl_db.SCHEMA_VERSION))
            finally:
                migrated.close()

    def test_mcp_bootstrap_requires_complete_policy_before_work(self) -> None:
        bootstrap = tapl_prompt.mcp_bootstrap_instructions()
        self.assertLess(len(bootstrap), 3_200)
        self.assertIn("Host instructions and user constraints govern delegation.", bootstrap)
        for requirement in (
            "not the full workflow policy",
            "SessionStart is bootstrap only",
            "including read-only helpers",
            "call `tapl_get_next` once",
            "Ordinary entry: omit model-catalog arguments",
            "Use `tapl_get_status` only for missing run/task/approval/batch/resume details needed next",
            "without routine `tapl_get_next` after writes or read-only status checks",
            "never a state cache or proof of approval",
            "until the full policy is available",
            "complete `workflow_policy`, `subagent_guidance`, and config",
            "authoritative TAPL contract",
            "Recommendations never replace that policy",
            "Only for setup or a user-requested settings check",
            "including fixed agent-role models",
            "complete matching policy, guidance and config remain in the current context",
            "Omit it on a new session, after compaction",
            "a summary is insufficient",
            "approval",
            "confirmed preferences and the live catalog",
            "Never treat an unanswered question or timeout as approval",
            "Root alone writes TAPL state",
            "Parallel executable TAPL tasks require atomic dispatch",
            "atomic dispatch",
            "ready dependencies",
            "exclusive owned_paths",
            "exact execution_id settlement",
            "recover interrupted or failed spawns",
        ):
            self.assertIn(requirement, bootstrap)

    def test_entry_and_stop_surfaces_reuse_current_recommendations(self) -> None:
        entry = tapl_prompt.entry_guidance()
        for surface in (
            tapl_prompt.mcp_bootstrap_instructions(),
            tapl_prompt.mcp_server_instructions(),
        ):
            self.assertIn(entry, surface)
            self.assertNotIn("`tapl_get_status` and `tapl_get_next`", surface)
        self.assertNotIn(entry, tapl_prompt.user_prompt_submit_guidance())
        self.assertIn(tapl_prompt.receipt_guidance(), tapl_prompt.stop_guidance())
        catalog = tapl_prompt.subagent_catalog_guidance()
        self.assertIn("Ordinary entry uses saved preferences without a catalog check", catalog)
        self.assertIn("catalog_complete=true", catalog)
        self.assertIn("Before each delegation verify the selected model/effort in the live tool", catalog)
        self.assertIn("Never fill gaps from saved settings", catalog)

    def test_mcp_server_instructions_are_compact_and_keep_adaptive_policy(self) -> None:
        instructions = tapl_prompt.mcp_server_instructions(
            subagents=tapl_config.SubagentsConfig(setup_complete=True), authoring_detail="precise",
        )

        # Includes readable record examples, memory and snapshot export.
        # This full policy loads once; repeated transport instructions stay <900.
        self.assertLess(len(instructions), 14_950)
        for guidance in (
            "Default to one RUN",
            "For independent topics use separate plan_ids (PLAN-001, PLAN-002, ...)",
            "Write all topic plans before tasks",
            "never overwrite another topic's plan",
            "Keep steps, constraints, examples and acceptance criteria for one outcome together",
            "Use `tapl_split_run` only for explicitly requested separate run lifecycles",
            "earlier-key dependencies only for stated order",
            "plan the active child, finish/archive, then plan the next ready child",
            "Set spec_id to that PLAN",
        ):
            self.assertIn(guidance, instructions)
        for strategy in tapl_config.SUBAGENT_STRATEGIES:
            with self.subTest(strategy=strategy):
                self.assertLess(
                    len(
                        tapl_prompt.mcp_server_instructions(
                            subagents=tapl_config.SubagentsConfig(strategy=strategy, setup_complete=True)
                        )
                    ),
                    14_400,
                )
        required_policy = (
            "Do not modify source, tests, docs, configs, migrations, generated files",
            "before execution approval",
            "TAPL run, plan, task, finding, approval, and archive records may be created or updated before execution approval",
            "Commit, push, rebase, reset, or discard changes only when explicitly requested",
            "Keep database files and exports out of product commits",
            "Never overwrite user changes",
            "current-state snapshots, not logs",
            "Use `custom_fields` for durable searchable metadata",
            "canonical JSON objects: `Task Profile`",
            "`Task Characteristics`",
            "`Execution Decision`",
            "`사용자 참고사항`/`User Notes` only for durable user facts absent from standard fields",
            "`종류`/`category`, `내용`/`content`, `영향`/`impact`",
            "Put shared facts on plan and task-specific facts on task",
            "preserve keys/types; omit duplicates or transient progress",
            "Root alone classifies outcome: Answer/Investigation/Analysis/Planning/Implementation/Mixed",
            "at most three targeted read-only local lookups",
            "Skip for self-contained requests or sufficient context",
            "Choose mode from surface/coupling/uncertainty/risk/validation",
            "- Strict:",
            "Fast only if ALL dimensions are known low",
            "Unknowns never qualify.\n- Standard otherwise",
            "differing topic work types use Mixed with the highest topic mode",
            "Pass work_type/workflow_mode",
            "record_mode=`lightweight` only for Fast non-durable Answer/Investigation/Analysis/Planning",
            "`tapl_apply_plan` promotes only record_mode",
            "Planning must happen before implementation",
            "Obtain explicit user confirmation for material design choices before finalizing.",
            "During analysis and planning, use an available host question tool",
            "Ask when the next stage, intent, or a material choice is unresolved",
            "A design answer authorizes only the choice asked",
            "batch up to three short questions",
            "Scout: no edits/tests, external research/TAPL history, or plan/tasks",
            "record at most two reasons where needed",
            "Split every independent edit, migration, and verification step.",
            "Execute planned tasks one at a time in task order",
            "exclusive owned_paths",
            "exact manifest execution_id",
            "recover or cancel the batch before retrying",
            "Dispatch writes legacy `SubAgent Model`",
            "before return; root verifies before spawn",
            "Example: `<model-id> (<effort>)`",
            "omit when no SubAgent runs",
            "current completed/enabled setup",
            "confirmed preferences and the live delegation tool",
            "current structured config and subagent_guidance",
            "Ordinary entry requires no catalog comparison",
            "execution approval",
            "only active work is In Progress",
            "Reclassify upward only when scope, risk, or uncertainty grows",
            "`tapl_search_history` for relevant decisions",
            "search again during execution as needed",
            "For actual reuse in this exact session",
            "use `tapl_use_references` with expected_run_id, references and session_id",
            "Earlier RUN reads need no re-fetch",
            "Memory requires its returned note and checked original",
            "Never claim search/list exposure",
            "decision-relevant findings with source and impact",
            "never store raw dumps, long candidate lists, or stale findings",
            "Archive when no actionable work remains",
            "For design or plan revisions, report the current plan and keep it active",
            "If the requested next step is materially ambiguous, ask with an available host question tool",
            "When the user asks to run, test, inspect, or show output",
            "lead with the observed result",
            "include the relevant raw output or a faithful excerpt",
            "never substitute generic success/completion wording",
            "Keep excerpts scoped and redact secrets",
            "Record the final result with `tapl_finish_run` before archiving",
        )
        for policy in required_policy:
            self.assertIn(policy, instructions)
        self.assertIn("Both require the same `expected_run_id` from the original RUN", instructions)
        self.assertIn("Never target the successor with a retry", instructions)
        self.assertIn("taplctl export-archive --run-id <id> --output <private-new-file>", instructions)
        self.assertIn("Leave Git staging and commits of workflow data to the user", instructions)
        self.assertNotIn("DB-only commit", instructions)
        self.assertIn("Preserve unrelated staged changes", instructions)
        self.assertNotIn("very_detailed", instructions)
        self.assertNotIn("very_granular", instructions)
        self.assertNotIn("improve aggregate root/SubAgent token use", instructions)
        self.assertNotIn("one compact plan and task", instructions)
        self.assertNotIn("1–3 coherent tasks", instructions)

    def test_classification_scout_precedes_workflow_mode_selection(self) -> None:
        guidance = tapl_prompt.workflow_mode_guidance()
        next_action = tapl_prompt.summarize_request_next_action()

        self.assertLess(
            guidance.index("Root alone classifies outcome"),
            guidance.index("at most three targeted read-only local lookups"),
        )
        self.assertLess(
            guidance.index("at most three targeted read-only local lookups"),
            guidance.index("Choose mode from surface/coupling/uncertainty/risk/validation"),
        )
        for contract in (
            "workspace-dependent unknowns",
            "lookups total across root and all helpers",
            "Skip for self-contained requests or sufficient context",
            "Scout: no edits/tests, external research/TAPL history, or plan/tasks",
            "- Strict:",
            "Fast only if ALL dimensions are known low",
            "Unknowns never qualify.\n- Standard otherwise",
            "Reclassify upward if scope, risk, or uncertainty grows",
        ):
            self.assertIn(contract, guidance)

        self.assertIn("each outcome's work_type from the requested result", next_action)
        self.assertIn("at most three targeted read-only local lookups", next_action)
        self.assertIn("lookups total across root and all helpers", next_action)
        self.assertIn("before selecting workflow_mode", next_action)
        self.assertIn("`tapl_summarize_run` for the whole request", next_action)
        self.assertIn("separate PLAN per independent topic in the same run", next_action)
        self.assertIn("`tapl_split_run` only when separate run lifecycles are requested", next_action)
        self.assertNotIn("Classify once from the request and readily available context", guidance)
        self.assertNotIn("Do not search, query history, or create plan/tasks solely to classify", guidance)

    def test_topic_planning_guidance_survives_task_design_and_recovery(self) -> None:
        self.assertIn("every independent topic before task design", tapl_prompt.create_plan_next_action())
        self.assertIn("all independent topics have distinct stored plans", tapl_prompt.decide_after_plan_next_action())
        self.assertIn("that topic's stored numeric plan/spec id", tapl_prompt.task_plan_dependency_guidance())
        self.assertIn("the highest topic mode", tapl_prompt.workflow_mode_guidance())
        for action in (
            tapl_prompt.run_stopped_during_task_next_action("TASK-001"),
            tapl_prompt.incomplete_run_next_action(),
            tapl_prompt.active_run_request_next_action(),
        ):
            self.assertNotIn("merge the work into one plan", action)
            self.assertIn("preserving separate topic plans", action)

    def test_planning_only_does_not_require_another_decision_after_explicit_limit(self) -> None:
        # Startup policy and Stop retain the current plan during design work.
        for guidance in (tapl_prompt.mcp_server_instructions(), tapl_prompt.stop_guidance()):
            self.assertIn("For design or plan revisions, report the current plan and keep it active", guidance)
            self.assertIn("materially ambiguous", guidance)
        self.assertIn("report the plan and keep the run active", tapl_prompt.workflow_stage_progression_guidance())

    def test_preclassification_scout_routes_known_and_unclear_scope(self) -> None:
        # Both entry points must retain the same conditional routing before mode selection.
        for guidance in (
            tapl_prompt.workflow_mode_guidance(),
            tapl_prompt.summarize_request_next_action(),
        ):
            with self.subTest(guidance=guidance):
                self.assertIn("self-contained", guidance)
                self.assertIn("one bounded confirmation of a known target on root", guidance)
                self.assertIn("prefer one eligible read-only helper", guidance)
                self.assertIn("current subagent_guidance", guidance)
                self.assertIn("lookups total across root and all helpers", guidance)
        self.assertIn("Root alone classifies", tapl_prompt.workflow_mode_guidance())
        next_action = tapl_prompt.summarize_request_next_action()
        self.assertIn("unclear target/dependencies/validation boundaries", next_action)
        self.assertIn("without a full root prescout", next_action)
        self.assertIn("makes the final classification", next_action)

    def test_preclassification_scout_preserves_budget_after_helper_failure(self) -> None:
        contract = tapl_prompt.subagent_exploration_guidance()
        for safeguard in (
            "at most one helper; no nested helpers, replacement or respawn",
            "Shared scout budget: root allocates at most three",
            "pass only remaining allocated quota",
            "Count targeted searches/reads, not tool calls",
            "Stop at sufficient evidence or exhausted quota",
            "Failure/incomplete results never reset the budget",
            "unreported usage consumes the helper's allocated quota",
            "follow up only on contradictions or unresolved essential questions within remaining budget",
            "incomplete evidence excludes Fast",
        ):
            with self.subTest(safeguard=safeguard):
                self.assertIn(safeguard, contract)
        # The scout's cap must not become a blanket limit on later research.
        self.assertIn("Afterwards read-only research follows existing source/history rules", contract)

    def test_mcp_result_notice_guidance_stays_in_server_instructions(self) -> None:
        instructions = tapl_prompt.mcp_server_instructions()
        injected_context = "\n".join(
            (
                tapl_prompt.session_start_guidance(),
                tapl_prompt.user_prompt_submit_guidance(),
                tapl_prompt.stop_guidance(),
            )
        )
        tool_result = json.dumps(
            tapl_mcp.mcp_write_receipt(
                {
                    "ok": True,
                    "item": {
                        "id": 1,
                        "stable_id": "TASK-001",
                        "kind": "task",
                        "status": "Pending",
                    },
                },
                operation="task_create",
            )
        )

        required_result_guidance = (
            "Emit one PLAN notice when planning begins",
            "Emit a TASK execution or verification notice once on entering that stage, after successful",
            "`tapl_start_task` or `tapl_dispatch_tasks`",
            "Skip repeats on retries",
            "Never echo tool data or report each call",
            "On TAPL stage changes, emit at most one localized notice",
            "`<emoji> **<tapl-kind>** · <current activity>`",
            "`🧪 **TASK** · 전체 테스트 실행 중`",
            "Use the TAPL workflow kind",
            "**RUN**, **PLAN**, **TASK**, **HISTORY**, **FINDING**, **APPROVAL**, or **ARCHIVE**",
            "Normal notices use one progressive clause of at most 60 characters",
            "After `tapl_summarize_run`, report only returned work_type",
            "` · [Viewer 바로가기](viewer_url)`",
            "work_type, workflow_mode and derived record_mode",
            "Repeat only on classification change",
            "Keep record details in TAPL",
            "Never echo tool data",
            "Icons are 🔎 inspect, 📝 plan, 🛠️ execute, 🧪 verify",
            "combine consecutive calls",
            "Errors/blockers/approvals/input requests may include reason and next action",
            "localized notice",
            "Final reports use prose",
        )
        self.assertLess(len(tapl_prompt.mcp_tool_result_display_guidance()), 1_100)
        for guidance in required_result_guidance:
            self.assertIn(guidance, instructions)
            self.assertNotIn(guidance, injected_context)
            self.assertNotIn(guidance, tool_result)
        self.assertNotIn("TAPL-headed", instructions)
        self.assertNotIn("`### TAPL`", instructions)
        self.assertNotIn("`| TAPL | |`", instructions)
        self.assertNotIn("one Markdown table", instructions)
        self.assertNotIn("three-row block", instructions)
        self.assertNotIn("a `| |` separator", instructions)
        self.assertNotIn("`|---|---|`", instructions)
        self.assertNotIn("Use one ordered table", instructions)
        self.assertNotIn("🔎 FINDING", instructions)
        self.assertNotIn("never put summaries", instructions)
        self.assertNotIn("• TAPL", instructions)
        self.assertNotIn("record/status headings", instructions)
        self.assertNotIn("For each result, output a separate table", instructions)
        self.assertNotIn("`|TAPL| 상태 |`", instructions)
        self.assertNotIn("per-call receipt rows", instructions)
        self.assertNotIn("TASK-003·004", instructions)
        self.assertNotIn("Immediately after each `tapl_*` MCP tool call", instructions)
        self.assertNotIn("After each batch", instructions)
        self.assertNotIn("current activity or user-relevant outcome", instructions)
        self.assertNotIn("✅ completed", instructions)
        self.assertNotIn("tests passed", instructions)
        self.assertNotIn("then continue", instructions)
        self.assertNotIn("`<emoji> **TAPL**", instructions)
        self.assertNotIn("Use **PLAN** for planning and **TASK**", instructions)
        self.assertNotIn("kinds are open-ended", instructions)
        self.assertNotIn("Never use generic", instructions)

    def test_adaptive_validation_rejects_coarse_single_task_and_accepts_split_work(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".git").mkdir(parents=True)
            tapl_db.initialize_workspace(workspace)
            conn = tapl_db.connect(tapl_db.default_db_path(workspace))
            try:
                tapl_db.ensure_active_run(
                    conn,
                    request_summary="Apply one small local fix.",
                    work_type="implementation",
                    workflow_mode="fast",
                )
                missing_plan_issues = tapl_validation.validate_plan_task_execute(conn)["issues"]
                self.assertIn("missing_plan", {issue["code"] for issue in missing_plan_issues})

                tapl_db.upsert_plan(
                    conn,
                    plan_id="PLAN-001",
                    title="Compact local fix",
                    status="Finalized",
                    summary="Fix one local issue.",
                    validation="Run the targeted test.",
                )
                tapl_db.upsert_task(
                    conn,
                    task_id="TASK-001",
                    title="Fix local issue",
                    status="Pending",
                    spec_id="PLAN-001",
                    goal="Fix the local issue.",
                    action="Implement the change.",
                    verification="The implementation is present.",
                )
                coarse_issues = tapl_validation.validate_plan_task_execute(conn, authoring_detail="precise")["issues"]

                tapl_db.upsert_task(
                    conn,
                    task_id="TASK-002",
                    title="Verify local issue",
                    status="Pending",
                    spec_id="PLAN-001",
                    goal="Verify the local issue is fixed.",
                    action="Run the targeted test.",
                    verification="The targeted test passes.",
                )
                split_issues = tapl_validation.validate_plan_task_execute(conn, authoring_detail="precise")["issues"]
            finally:
                conn.close()

        coarse_codes = {issue["code"] for issue in coarse_issues}
        split_codes = {issue["code"] for issue in split_issues}
        self.assertIn("task_granularity_too_coarse", coarse_codes)
        self.assertNotIn("plan_detail_too_sparse", split_codes)
        self.assertNotIn("task_granularity_too_coarse", split_codes)

        self.assertEqual(tapl_validation.validate_plan_detail([], required=False), [])

    def test_adaptive_validation_guidance_uses_adaptive_policy_keys(self) -> None:
        payload = tapl_validation.guidance()

        self.assertIn("adaptive_plan_policy", payload)
        self.assertIn("adaptive_task_policy", payload)
        self.assertIn("execution_approval_policy", payload)
        self.assertNotIn("fixed_plan_policy", payload)
        self.assertNotIn("fixed_task_policy", payload)
        self.assertNotIn("fixed_execution_approval_policy", payload)

    def test_enabled_setup_requests_delegation_but_preserves_host_and_execution_gates(self) -> None:
        enabled = tapl_config.SubagentsConfig(setup_complete=True)
        current = tapl_prompt.subagent_current_guidance(enabled)
        hook = tapl_prompt.user_prompt_submit_guidance(subagents=enabled)
        for surface in (current, hook):
            self.assertIn("tapl-subagents skill if available", surface)
            self.assertIn("host rules", surface)
            self.assertNotIn("no-proactive-delegation", surface)
        self.assertIn("without asking again for delegation consent", current)
        self.assertIn("Without the skill, use root unless delegation is independently requested", current)
        self.assertIn("current user restrictions", current)
        self.assertIn("Delegation never grants task execution approval", current)
        self.assertIn("no usable candidates -> allowlist, then root", current)
        for settings in (tapl_config.SubagentsConfig(), tapl_config.SubagentsConfig(enabled=False, setup_complete=True)):
            self.assertEqual(tapl_prompt.subagent_delegation_request_guidance(settings), "")
            self.assertNotIn("standing request", tapl_prompt.user_prompt_submit_guidance(subagents=settings))
            self.assertNotIn("standing request", tapl_prompt.subagent_current_guidance(settings))

    def test_exploration_helpers_preserve_observation_and_execution_boundaries(self) -> None:
        settings = tapl_config.SubagentsConfig(setup_complete=True)
        contract = tapl_prompt.subagent_exploration_guidance()
        required = (
            "before or after planning, independently of executable batches",
            "keeping substantial raw code/search output out of root context",
            "outweighs coordination",
            "trivial lookups stay on root",
            "host delegation tool directly, without artificial task/batch/owned_paths",
            "Never relabel stored/executable tasks as helpers to bypass lifecycle",
            "self-contained question, read/search scope, constraints, stopping rule, response budget",
            "`fork_turns=none` or shortest necessary context",
            "never full history by default",
            "compact answer, file:line/source evidence, immediate dependencies, validation boundaries, risks/unknowns and lookups used",
            "remaining lookup budget and prohibited actions",
            "source/config/tests first",
            "exclude installed/vendored dependencies and generated/minified output unless specifically relevant",
            "Preference is not automatic dispatch",
            "If ineligible, root scouts under the same limits",
            "no file/tool dumps",
            "Root trusts evidence: avoid duplicate searches/full-file reloads",
            "reread only specific edit sites or unresolved contradictions",
            "no edits, tests, side-effect commands, external writes or TAPL mutations",
            "Return scope expansion to root",
            "root alone classifies, plans and writes TAPL state/findings",
            "at most three targeted read-only local lookups total across root and all helpers, never three each",
            "root also may not edit/write TAPL state, research externally, use TAPL history, create plan/tasks or test",
            "Afterwards read-only research follows existing source/history rules",
            "Executable delegates add task scope, manifest identity, owned paths and verification to the same compact handoff",
        )
        for phrase in required:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, contract)
        current = tapl_prompt.subagent_current_guidance(settings)
        self.assertEqual(current.count(contract), 1)
        self.assertIn("model/effort pairs in both the allowlist and the live delegation-tool catalog", current)
        self.assertIn("no pair/tool is available, use root under TAPL", current)
        self.assertIn("standing request to delegate eligible work to subagents", current)
        startup = tapl_prompt.mcp_server_instructions(subagents=settings)
        self.assertNotIn(contract, startup)
        self.assertIn("Read-only helpers may run before/after planning", startup)
        self.assertIn("current setup/model gates and handoffs in `tapl_get_next`", startup)
        self.assertIn("helpers cannot edit/test/write state or bypass executable-task lifecycle", startup)

        execution = tapl_prompt.task_execution_order_guidance()
        for phrase in (
            "completed dependencies, and exclusive owned_paths",
            "only after atomic `tapl_dispatch_tasks`",
            "Root agent is sole TAPL state writer",
            "exact manifest execution_id",
            "recover or cancel the batch before retrying",
            "Use the compact handoff in `tapl_get_next`'s subagent_guidance",
        ):
            self.assertIn(phrase, execution)

    def test_exploration_helper_policy_is_not_activated_before_setup_or_when_disabled(self) -> None:
        for settings in (
            tapl_config.SubagentsConfig(),
            tapl_config.SubagentsConfig(enabled=False, setup_complete=True),
        ):
            with self.subTest(settings=settings):
                self.assertEqual(tapl_prompt.subagent_delegation_guidance(settings), "")
                current = tapl_prompt.subagent_current_guidance(settings)
                self.assertIn("root agent", current)
                self.assertNotIn(tapl_prompt.subagent_exploration_guidance(), current)
                self.assertNotIn(
                    tapl_prompt.subagent_exploration_guidance(),
                    tapl_prompt.mcp_server_instructions(subagents=settings),
                )

        pending_hook = tapl_prompt.user_prompt_submit_guidance()
        self.assertIn("Use root until enabled", pending_hook)
        self.assertNotIn(tapl_prompt.subagent_setup_guidance(), pending_hook)
        # The hook references the authoritative helper contract instead of repeating it each turn.
        enabled_hook = tapl_prompt.user_prompt_submit_guidance(
            subagents=tapl_config.SubagentsConfig(setup_complete=True),
        )
        self.assertIn("Follow current subagent_guidance", enabled_hook)
        self.assertNotIn(tapl_prompt.subagent_catalog_guidance(), enabled_hook)
        self.assertNotIn(tapl_prompt.subagent_exploration_guidance(), enabled_hook)
        self.assertLess(len(enabled_hook), 500)

    def test_subagent_delegation_strategy_guidance(self) -> None:
        cases = (
            (
                "conservative",
                "Conservative bias against delegation, not a ban",
                (
                    "parallel value clearly exceeds",
                    "context, coordination, and risk costs",
                ),
                ("forced outcome",),
            ),
            (
                "balanced",
                "Balanced neutral bias",
                (
                    "weigh independence, context savings, risk, coordination cost, and parallel value",
                    "only when value wins",
                ),
                ("bias toward delegation",),
            ),
            (
                "aggressive",
                "Aggressive bias toward delegation, not a forced outcome",
                (
                    "prefer independent low-risk work with high context savings or parallel value",
                    "keep root when shared context or coordination dominates",
                ),
                ("parallel value clearly exceeds",),
            ),
        )
        for strategy, label, expected, absent in cases:
            with self.subTest(strategy=strategy):
                guidance = tapl_prompt.subagent_delegation_guidance(
                    tapl_config.SubagentsConfig(strategy=strategy, setup_complete=True)
                )
                self.assertIn(f"Strategy: {label}", guidance)
                for text in expected:
                    self.assertIn(text, guidance)
                for text in absent:
                    self.assertNotIn(text, guidance)
                self.assertIn("Advisory profiles", guidance)
                self.assertIn("most specific wins, order breaks ties", guidance)
                self.assertIn("context savings", guidance)
                self.assertIn("Helpers and executable delegates use current completed/enabled setup, user preference, strategy and profiles", guidance)
                self.assertIn("Atomic dispatch verifies legacy `SubAgent Model`", guidance)

    def test_lightweight_help_covers_all_fast_non_durable_work(self) -> None:
        work_type_help = tapl_prompt.field_help("run", "work_type")
        mode_help = tapl_prompt.field_help("run", "workflow_mode")
        next_action = tapl_prompt.lightweight_run_next_action()
        recorded_action = tapl_prompt.archive_lightweight_run_next_action()

        self.assertIn("answer, investigation, analysis, planning, implementation, or mixed", work_type_help)
        self.assertIn("fast, standard, or strict", mode_help)
        self.assertIn("complete the Fast non-durable work", next_action)
        self.assertIn("For work_type=planning", next_action)
        self.assertIn("keep the run active", next_action)
        self.assertIn("keep the run active unless the user requests closure", recorded_action)
        self.assertIn("record_mode to planned", next_action)
        self.assertNotIn("answer directly", next_action)

    def test_config_defaults_when_file_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = tapl_config.load(Path(tmp) / "missing.toml")
            self.assertFalse(cfg.exists)
            self.assertEqual(cfg.search.mode, "hybrid")
            self.assertEqual(cfg.search.max_results, 12)
            self.assertEqual(cfg.search.hybrid_semantic_ratio, 0.65)
            self.assertEqual(cfg.search.hybrid_bm25_ratio, 0.35)
            self.assertEqual(cfg.search.semantic_provider, "auto")
            self.assertEqual(cfg.search.searchd_model_idle_timeout_seconds, 1800)
            self.assertTrue(cfg.subagents.enabled)
            self.assertEqual(tapl_config.DEFAULT_SUBAGENT_STRATEGY, "aggressive")
            self.assertEqual(cfg.subagents.strategy, "aggressive")
            self.assertEqual(
                cfg.subagents.as_dict()["models"],
                {},
            )
            self.assertEqual(
                cfg.subagents.as_dict()["strategy"],
                "aggressive",
            )
            self.assertEqual(
                tuple(profile.name for profile in cfg.subagents.profiles),
                (
                    "high-risk-cross-cutting",
                    "deep-reasoning",
                    "general-implementation",
                    "bounded-routine",
                ),
            )
            self.assertEqual(
                tuple(profile.delegation_bias for profile in cfg.subagents.profiles),
                ("avoid", "neutral", "inherit", "prefer"),
            )
            self.assertEqual(
                [
                    (candidate.model, candidate.reasoning_effort)
                    for candidate in cfg.subagents.profiles[0].candidates
                ],
                [],
            )
            self.assertEqual(len(cfg.subagents.as_dict()["profiles"]), 4)
            self.assertEqual(cfg.as_dict()["subagents"], cfg.subagents.as_dict())
            self.assertNotIn("plan_task_execute", cfg.as_dict())
            self.assertFalse(hasattr(cfg, "plan_task_execute"))

    def test_editable_config_schema_parses_supported_value_types(self) -> None:
        self.assertEqual(
            [spec.key for spec in tapl_config.EDITABLE_CONFIG_KEYS],
            [
                "behavior.profiles",
                "behavior.exclude",
                "behavior.delivery",
                "workflow.authoring_detail",
                "recall.enabled",
                "search.mode",
                "search.model",
                "search.max_results",
                "search.hybrid_semantic_ratio",
                "search.semantic_provider",
                "search.searchd_model_idle_timeout_seconds",
                "viewer.language",
                "viewer.layout",
                "viewer.mcp_path",
                "viewer.allowed_origins",
                "subagents.enabled",
                "subagents.strategy",
                "subagents.setup_complete",
                "subagents.preference",
                "subagents.models.<model-id>",
                "subagents.profiles",
            ],
        )
        cases = (
            ("behavior.profiles", '["ouroboros", "completion"]', ["completion", "ouroboros"]),
            ("behavior.profile", "off", []),
            ("search.mode", "bm25", "bm25"),
            ("search.model", "multilingual-e5-small-int8", "multilingual-e5-small-int8"),
            ("search.mode", '"word"', "word"),
            ("search.max_results", "24", 24),
            ("search.hybrid_semantic_ratio", "0.4", 0.4),
            ("search.semantic_provider", "daemon", "daemon"),
            ("search.searchd_model_idle_timeout_seconds", "0", 0),
            ("viewer.language", "ko", "ko"),
            ("viewer.layout", "small", "small"),
            ("viewer.mcp_path", '"/a directory/tapl-mcp"', "/a directory/tapl-mcp"),
            ("viewer.allowed_origins", '["HTTPS://Example.COM:443"]', ["https://example.com"]),
            ("subagents.enabled", "false", False),
            ("subagents.strategy", "conservative", "conservative"),
            ("subagents.models.future-model", '["high", "xhigh"]', ["high", "xhigh"]),
            (
                "subagents.profiles",
                '[{ name = "routine", characteristics = "small local work", delegation_bias = "prefer", candidates = [{ model = "future-model", reasoning_effort = "high" }] }]',
                [
                    {
                        "name": "routine",
                        "description": "",
                        "characteristics": "small local work",
                        "delegation_bias": "prefer",
                        "candidates": [
                            {"model": "future-model", "reasoning_effort": "high"}
                        ],
                    }
                ],
            ),
        )
        for key, raw_value, expected in cases:
            with self.subTest(key=key):
                self.assertEqual(
                    tapl_config.parse_editable_value(key, raw_value),
                    expected,
                )

        invalid = (
            ("unknown.key", "true"),
            ("search.mode", "unknown"),
            ("search.max_results", "0"),
            ("search.hybrid_semantic_ratio", "true"),
            ("subagents.enabled", "yes"),
            ("subagents.models.future-model", "[]"),
            ("subagents.profiles", '[{ name = "" }]'),
            ("search.max_results", "24\nextra = 1"),
        )
        for key, raw_value in invalid:
            with self.subTest(key=key, raw_value=raw_value):
                with self.assertRaises(ValueError):
                    tapl_config.parse_editable_value(key, raw_value)

    def test_config_editor_sets_and_unsets_without_rewriting_unrelated_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / ".tapl" / "config.toml"
            config_path.parent.mkdir()
            original = """# user header
[search]
mode = "word" # keep this comment
custom_setting = "untouched"

[viewer]
allowed_origins = [
  "https://old.example.com",
] # viewer note

[custom]
payload = { answer = 42 }
"""
            config_path.write_text(original, encoding="utf-8")

            mode = tapl_config_editor.set_value(config_path, "search.mode", "hybrid")
            origins = tapl_config_editor.set_value(
                config_path,
                "viewer.allowed_origins",
                '["https://new.example.com"]',
            )
            limit = tapl_config_editor.set_value(config_path, "search.max_results", "25")

            self.assertTrue(mode.changed)
            self.assertTrue(origins.changed)
            self.assertTrue(limit.changed)
            edited = config_path.read_text(encoding="utf-8")
            self.assertIn('mode = "hybrid" # keep this comment', edited)
            self.assertIn(
                'allowed_origins = ["https://new.example.com"] # viewer note',
                edited,
            )
            self.assertIn('custom_setting = "untouched"', edited)
            self.assertIn("payload = { answer = 42 }", edited)
            self.assertEqual(tapl_config.load(config_path).search.max_results, 25)

            removed = tapl_config_editor.unset_value(config_path, "search.mode")
            self.assertTrue(removed.changed)
            after_unset = config_path.read_text(encoding="utf-8")
            self.assertNotIn('mode = "hybrid"', after_unset)
            self.assertIn("# keep this comment", edited)
            self.assertIn('custom_setting = "untouched"', after_unset)
            self.assertEqual(tapl_config.load(config_path).search.mode, "hybrid")

    def test_config_editor_handles_dotted_and_dynamic_model_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.toml"
            config_path.write_text(
                """search.mode = "word" # dotted

[subagents]
enabled = true

[subagents.models]
"base-model" = ["high"]

[[custom.items]]
name = "preserved"
""",
                encoding="utf-8",
            )

            tapl_config_editor.set_value(config_path, "search.mode", "semantic")
            added = tapl_config_editor.set_value(
                config_path,
                "subagents.models.model.with-dots",
                '["medium", "high"]',
            )
            self.assertTrue(added.changed)
            text = config_path.read_text(encoding="utf-8")
            self.assertIn('search.mode = "semantic" # dotted', text)
            self.assertIn('"model.with-dots" = ["medium", "high"]', text)
            self.assertIn('name = "preserved"', text)
            self.assertEqual(
                tapl_config.load(config_path).subagents.as_dict()["models"]["model.with-dots"],
                ["medium", "high"],
            )

            removed = tapl_config_editor.unset_value(
                config_path,
                "subagents.models.model.with-dots",
            )
            self.assertTrue(removed.changed)
            self.assertNotIn("model.with-dots", config_path.read_text(encoding="utf-8"))

            unicode_model = tapl_config_editor.set_value(
                config_path,
                "subagents.models.모델",
                '["high"]',
            )
            self.assertTrue(unicode_model.changed)
            self.assertIn('"모델" = ["high"]', config_path.read_text(encoding="utf-8"))

    def test_config_editor_sets_and_unsets_subagent_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.toml"
            config_path.write_text(
                """[subagents]
enabled = true

[subagents.models]
"base-model" = ["high"]
""",
                encoding="utf-8",
            )
            raw_profiles = (
                '[{ name = "bounded", description = "Small independent work", '
                'characteristics = "local changes, bounded context", '
                'delegation_bias = "prefer", candidates = [{ model = "base-model", '
                'reasoning_effort = "high" }] }]'
            )

            added = tapl_config_editor.set_value(
                config_path,
                "subagents.profiles",
                raw_profiles,
            )

            self.assertTrue(added.changed)
            profile = tapl_config.load(config_path).subagents.profiles[0]
            self.assertEqual(profile.name, "bounded")
            self.assertEqual(profile.delegation_bias, "prefer")
            self.assertEqual(profile.candidates[0].model, "base-model")
            self.assertEqual(profile.candidates[0].reasoning_effort, "high")
            self.assertIn("profiles = [{", config_path.read_text(encoding="utf-8"))

            removed = tapl_config_editor.unset_value(config_path, "subagents.profiles")

            self.assertTrue(removed.changed)
            restored = tapl_config.load(config_path).subagents.profiles
            self.assertEqual(
                tuple(profile.name for profile in restored),
                tuple(spec[0] for spec in tapl_config.DEFAULT_SUBAGENT_PROFILE_SPECS),
            )
            self.assertTrue(all(not profile.candidates for profile in restored))

            disabled = tapl_config_editor.set_value(
                config_path,
                "subagents.profiles",
                "[]",
            )
            self.assertTrue(disabled.changed)
            self.assertEqual(tapl_config.load(config_path).subagents.profiles, ())

            config_path.write_text(
                """[subagents]
enabled = true

[subagents.models]
"base-model" = ["high"]

[[subagents.profiles]]
name = "canonical-array-table"
delegation_bias = "neutral"
candidates = [{ model = "base-model", reasoning_effort = "high" }]
""",
                encoding="utf-8",
            )
            replaced = tapl_config_editor.set_value(
                config_path,
                "subagents.profiles",
                raw_profiles,
            )
            self.assertTrue(replaced.changed)
            self.assertNotIn(
                "[[subagents.profiles]]",
                config_path.read_text(encoding="utf-8"),
            )
            self.assertEqual(tapl_config.load(config_path).subagents.profiles[0].name, "bounded")

            config_path.write_text(
                """[subagents]
enabled = true

[subagents.models]
"base-model" = ["high"]

[[subagents.profiles]]
name = "canonical-array-table"
candidates = [{ model = "base-model", reasoning_effort = "high" }]
""",
                encoding="utf-8",
            )
            removed_canonical = tapl_config_editor.unset_value(
                config_path,
                "subagents.profiles",
            )
            self.assertTrue(removed_canonical.changed)
            self.assertEqual(
                tuple(
                    profile.name
                    for profile in tapl_config.load(config_path).subagents.profiles
                ),
                tuple(spec[0] for spec in tapl_config.DEFAULT_SUBAGENT_PROFILE_SPECS),
            )

    def test_config_loads_and_renders_advisory_subagent_profiles(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.toml"
            config_path.write_text(
                """[subagents]
strategy = "balanced"

[subagents.models]
"fast-custom" = ["medium"]
"deep-custom" = ["high", "xhigh"]

[[subagents.profiles]]
name = "bounded-routine"
description = "Small independent work"
characteristics = "local changes, bounded context"
delegation_bias = "prefer"
candidates = [
  { model = "fast-custom", reasoning_effort = "medium" },
  { model = "deep-custom", reasoning_effort = "high" },
]
""",
                encoding="utf-8",
            )

            cfg = tapl_config.load(config_path)
            rendered = cfg.subagents.as_dict()["profiles"]
            guidance = tapl_prompt.subagent_delegation_guidance(cfg.subagents)

            self.assertEqual(rendered[0]["name"], "bounded-routine")
            self.assertEqual(rendered[0]["delegation_bias"], "prefer")
            self.assertEqual(
                rendered[0]["candidates"],
                [
                    {"model": "fast-custom", "reasoning_effort": "medium"},
                    {"model": "deep-custom", "reasoning_effort": "high"},
                ],
            )
            self.assertIn("`bounded-routine`", guidance)
            self.assertIn("characteristics: local changes, bounded context", guidance)
            self.assertIn(
                "ordered candidates: `fast-custom` (`medium`) -> `deep-custom` (`high`)",
                guidance,
            )

    def test_profile_names_alone_do_not_mark_user_profiles_as_built_in(self) -> None:
        profiles = tuple(
            tapl_config.SubagentTaskProfileConfig(
                name=spec[0],
                description="User replacement",
            )
            for spec in tapl_config.DEFAULT_SUBAGENT_PROFILE_SPECS
        )
        subagents = tapl_config.SubagentsConfig(profiles=profiles, setup_complete=True)

        guidance = tapl_prompt.subagent_delegation_guidance(subagents)

        self.assertIn("User profiles replace built-ins", guidance)
        self.assertNotIn("Default profiles (also used when `profiles` is absent)", guidance)

    def test_config_editor_rejects_invalid_result_without_changing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.toml"
            original = """[subagents]
enabled = true

[subagents.models]
"only-model" = ["high"]
"""
            config_path.write_text(original, encoding="utf-8")

            with mock.patch.object(tapl_config_editor.os, "replace") as replace:
                with self.assertRaisesRegex(ValueError, "must define at least one model"):
                    tapl_config_editor.unset_value(
                        config_path,
                        "subagents.models.only-model",
                    )
                replace.assert_not_called()

            self.assertEqual(config_path.read_text(encoding="utf-8"), original)
            with self.assertRaises(ValueError):
                tapl_config_editor.set_value(config_path, "search.max_results", "0")
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)

            with mock.patch.object(
                tapl_config_editor.os,
                "replace",
                side_effect=OSError("replace failed"),
            ):
                with self.assertRaisesRegex(OSError, "replace failed"):
                    tapl_config_editor.set_value(
                        config_path,
                        "search.max_results",
                        "8",
                    )
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(config_path.parent.glob(".config.toml.*.tmp")), [])

    def test_config_editor_creates_missing_config_atomically_and_noops_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "nested" / ".tapl" / "config.toml"
            created = tapl_config_editor.set_value(config_path, "search.max_results", "7")
            self.assertTrue(created.changed)
            self.assertEqual(tapl_config.load(config_path).search.max_results, 7)
            self.assertEqual(list(config_path.parent.glob(f".{config_path.name}.*.tmp")), [])

            unchanged = tapl_config_editor.set_value(config_path, "search.max_results", "7")
            missing = tapl_config_editor.unset_value(config_path, "viewer.allowed_origins")
            self.assertFalse(unchanged.changed)
            self.assertFalse(missing.changed)

            config_path.write_bytes(b"[search]\r\nmode = \"word\"\r\n")
            tapl_config_editor.set_value(config_path, "search.max_results", "9")
            edited_bytes = config_path.read_bytes()
            self.assertIn(b"mode = \"word\"\r\nmax_results = 9\r\n", edited_bytes)
            self.assertNotIn(b"\nmax_results = 9\n", edited_bytes)

    def test_config_cli_set_unset_and_structured_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / ".tapl" / "config.toml"
            config_path.parent.mkdir()
            config_path.write_text(
                '# user comment\n[search]\nmode = "word"\n',
                encoding="utf-8",
            )

            set_result = self.run_taplctl(
                "--config",
                str(config_path),
                "config",
                "set",
                "search.mode",
                "hybrid",
                "--json",
            )
            self.assertEqual(set_result.returncode, 0, set_result.stderr)
            payload = json.loads(set_result.stdout)
            self.assertEqual(payload["config_action"], "set")
            self.assertEqual(payload["key"], "search.mode")
            self.assertEqual(payload["value"], "hybrid")
            self.assertTrue(payload["changed"])
            self.assertEqual(payload["path"], str(config_path))
            self.assertIn("# user comment", config_path.read_text(encoding="utf-8"))

            unset_result = self.run_taplctl(
                "--config",
                str(config_path),
                "config",
                "unset",
                "search.mode",
                "--agent",
            )
            self.assertEqual(unset_result.returncode, 0, unset_result.stderr)
            self.assertIn("<config_action>unset</config_action>", unset_result.stdout)
            self.assertIn("<key>search.mode</key>", unset_result.stdout)
            self.assertIn("<changed>true</changed>", unset_result.stdout)
            self.assertEqual(tapl_config.load(config_path).search.mode, "hybrid")

    def test_config_cli_invalid_value_reports_error_without_writing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "config.toml"
            original = '[search]\nmax_results = 5\n'
            config_path.write_text(original, encoding="utf-8")

            result = self.run_taplctl(
                "--config",
                str(config_path),
                "config",
                "set",
                "search.max_results",
                "0",
                "--json",
            )

            self.assertEqual(result.returncode, 1)
            self.assertIn("must be a positive integer", json.loads(result.stdout)["error"])
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)

    def test_default_config_documents_options_and_fallback_matches_template(self) -> None:
        template = (ROOT / ".tapl" / "config.toml").read_text(encoding="utf-8")
        with mock.patch.object(tapl_install, "template_text", return_value=None):
            fallback = tapl_install.default_config_text()

        self.assertEqual(tomllib.loads(fallback), tomllib.loads(template))
        self.assertEqual(tomllib.loads(template), {})
        parsed_template = tapl_config.from_mapping({}, path=Path("unused")).as_dict()
        self.assertEqual(parsed_template["subagents"]["strategy"], "aggressive")
        self.assertEqual(
            parsed_template["subagents"]["profiles"],
            [profile.as_dict() for profile in tapl_config.default_subagent_profiles()],
        )
        for text in (
            "Each value must be an exact http:// or https://",
            '"semantic": embedding similarity',
            "integer greater than or equal to 1",
            "The BM25 weight is derived",
            '"auto": use searchd',
            "0 disables automatic model unload",
            "Type: true or false",
            '"conservative": delegate only',
            '"aggressive": delegate every eligible group, including small tasks',
            "clear, material downside",
            "non-empty array of unique reasoning-effort strings",
            "four model-neutral advisory task profiles",
            "`delegation_bias` is one of",
            "Candidates are ordered preferences",
            'name = "high-risk-cross-cutting"',
            'name = "bounded-routine"',
        ):
            with self.subTest(text=text):
                self.assertIn(text, template)

    def test_config_loads_custom_and_disabled_subagent_settings_without_runtime_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tapl.toml"
            config_path.write_text(
                """
[subagents]
enabled = true

[subagents.models]
"gpt-5.6-luna" = ["high", "xhigh"]
" future-runtime-model " = [" custom-effort "]
""".lstrip(),
                encoding="utf-8",
            )

            cfg = tapl_config.load(config_path)

            self.assertTrue(cfg.subagents.enabled)
            # A pre-strategy config remains valid and receives the aggressive default.
            self.assertEqual(cfg.subagents.strategy, "aggressive")
            self.assertEqual(
                cfg.subagents.as_dict()["models"],
                {
                    "gpt-5.6-luna": ["high", "xhigh"],
                    "future-runtime-model": ["custom-effort"],
                },
            )
            filtered = {profile.name: profile for profile in cfg.subagents.profiles}
            self.assertEqual(
                [
                    (candidate.model, candidate.reasoning_effort)
                    for candidate in filtered["general-implementation"].candidates
                ],
                [],
            )
            self.assertFalse(filtered["deep-reasoning"].candidates)

            config_path.write_text(
                """
[subagents]
enabled = true
profiles = []

[subagents.models]
"future-runtime-model" = ["custom-effort"]
""".lstrip(),
                encoding="utf-8",
            )

            opted_out = tapl_config.load(config_path)
            self.assertEqual(opted_out.subagents.profiles, ())
            self.assertNotIn("profiles", opted_out.subagents.as_dict())

            config_path.write_text(
                """
[subagents]
enabled = false

[subagents.models]
""".lstrip(),
                encoding="utf-8",
            )

            disabled = tapl_config.load(config_path)

            self.assertFalse(disabled.subagents.enabled)
            self.assertEqual(disabled.subagents.models, ())
            self.assertTrue(all(not profile.candidates for profile in disabled.subagents.profiles))
            self.assertEqual(disabled.as_dict()["subagents"]["models"], {})

            config_path.write_text(
                "[subagents]\nenabled = false\n",
                encoding="utf-8",
            )

            disabled_with_defaults = tapl_config.load(config_path)

            self.assertFalse(disabled_with_defaults.subagents.enabled)
            self.assertEqual(disabled_with_defaults.subagents.strategy, "aggressive")
            self.assertEqual(
                disabled_with_defaults.subagents.as_dict()["models"],
                {},
            )

    def test_config_preserves_explicit_subagent_strategies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tapl.toml"
            for strategy in tapl_config.SUBAGENT_STRATEGIES:
                with self.subTest(strategy=strategy):
                    config_path.write_text(
                        f'[subagents]\nstrategy = "{strategy}"\n',
                        encoding="utf-8",
                    )

                    cfg = tapl_config.load(config_path)

                    self.assertEqual(cfg.subagents.strategy, strategy)
                    self.assertEqual(cfg.subagents.as_dict()["strategy"], strategy)

    def test_config_strictly_rejects_invalid_subagent_settings(self) -> None:
        cases = (
            (
                "subagents = true\n",
                "subagents must be a TOML table",
            ),
            (
                '[subagents]\nenabled = "true"\n',
                "subagents.enabled must be a boolean",
            ),
            (
                '[subagents]\nmodels = ["gpt-5.6-sol"]\n',
                "subagents.models must be a TOML table",
            ),
            (
                "[subagents]\nenabled = true\nsetup_complete = true\n[subagents.models]\n",
                "subagents.models must define at least one model when subagents.enabled is true",
            ),
            (
                '[subagents.models]\n"" = ["xhigh"]\n',
                "subagents.models model names must be non-empty strings",
            ),
            (
                '[subagents.models]\nfoo = ["high"]\n" foo" = ["xhigh"]\n',
                "subagents.models contains duplicate model name: foo",
            ),
            (
                '[subagents.models]\n"gpt-5.6-sol" = "xhigh"\n',
                "subagents.models.gpt-5.6-sol must be an array of reasoning effort strings",
            ),
            (
                '[subagents.models]\n"gpt-5.6-sol" = []\n',
                "subagents.models.gpt-5.6-sol must contain at least one reasoning effort",
            ),
            (
                '[subagents.models]\n"gpt-5.6-sol" = ["xhigh", "xhigh"]\n',
                "subagents.models.gpt-5.6-sol contains duplicate reasoning effort: xhigh",
            ),
            (
                '[subagents.models]\n"gpt-5.6-sol" = ["xhigh", 3]\n',
                "subagents.models.gpt-5.6-sol[1] must be a non-empty string",
            ),
            (
                '[subagents.models]\nfoo = [" "]\n',
                "subagents.models.foo[0] must be a non-empty string",
            ),
            (
                '[subagents]\nstrategy = "experimental"\n',
                "subagents.strategy must be one of: conservative, balanced, aggressive",
            ),
            (
                "[subagents]\nstrategy = 7\n",
                "subagents.strategy must be a string",
            ),
            (
                '[subagents]\nprofiles = "routine"\n',
                "subagents.profiles must be an array of TOML inline tables",
            ),
            (
                '[[subagents.profiles]]\nname = "routine"\ndelegation_bias = "force"\n',
                "subagents.profiles[0].delegation_bias must be one of: inherit, prefer, neutral, avoid",
            ),
            (
                '[[subagents.profiles]]\nname = "routine"\ncandidates = [{ model = "unknown", reasoning_effort = "high" }]\n',
                "subagents.profiles[0].candidates[0].model must be defined in subagents.models: unknown",
            ),
            (
                '[[subagents.profiles]]\nname = "routine"\n[[subagents.profiles]]\nname = "routine"\n',
                "subagents.profiles contains duplicate profile name: routine",
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tapl.toml"
            for content, expected_error in cases:
                with self.subTest(expected_error=expected_error):
                    config_path.write_text(content, encoding="utf-8")
                    with self.assertRaises(ValueError) as raised:
                        tapl_config.load(config_path)
                    self.assertEqual(str(raised.exception), expected_error)

    def test_config_loads_user_global_and_ignores_legacy_workflow_policy_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            home = base / "home"
            repo.mkdir()
            user_config = home / ".tapl" / "config.toml"
            user_config.parent.mkdir(parents=True)
            user_config.write_text(
                """
[search]
mode = "bm25"

[plan-task-execute]
plan-detail = "minimal"
planning-approval-level = "more"
""",
                encoding="utf-8",
            )

            cfg = tapl_config.load(start=repo, home=home)
            self.assertTrue(cfg.exists)
            self.assertEqual(cfg.path, str(user_config))
            self.assertEqual(cfg.search.mode, "bm25")
            self.assertNotIn("plan_task_execute", cfg.as_dict())

    def test_config_prefers_repo_config_over_user_global(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            home = base / "home"
            repo_config = repo / ".tapl" / "config.toml"
            user_config = home / ".tapl" / "config.toml"
            repo_config.parent.mkdir(parents=True)
            user_config.parent.mkdir(parents=True)
            repo_config.write_text('[search]\nmode = "word"\n', encoding="utf-8")
            user_config.write_text('[search]\nmode = "bm25"\n', encoding="utf-8")

            cfg = tapl_config.load(start=repo, home=home)
            self.assertTrue(cfg.exists)
            self.assertEqual(cfg.path, str(repo_config.resolve()))
            self.assertEqual(cfg.search.mode, "word")

    def test_config_rejects_non_positive_search_max_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tapl.toml"
            config_path.write_text("[search]\nmax_results = 0\n", encoding="utf-8")

            with self.assertRaises(ValueError):
                tapl_config.load(config_path)

    def test_config_rejects_unknown_search_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tapl.toml"
            config_path.write_text('[search]\nmode = "unknown"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                tapl_config.load(config_path)

    def test_config_rejects_unknown_searchd_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tapl.toml"
            config_path.write_text('[search]\nsemantic_provider = "remote"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                tapl_config.load(config_path)

            config_path.write_text("[search]\nsearchd_model_idle_timeout_seconds = -1\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                tapl_config.load(config_path)

    def test_config_ignores_removed_searchd_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "tapl.toml"
            config_path.write_text(
                """
[search]
searchd_missing = "explode"
searchd_socket_path = "~/ignored.sock"
searchd_connect_timeout_ms = 1
searchd_start_timeout_ms = 1
""",
                encoding="utf-8",
            )

            cfg = tapl_config.load(config_path)
            self.assertEqual(cfg.search.semantic_provider, "auto")
            self.assertFalse(hasattr(cfg.search, "searchd_missing"))
            self.assertFalse(hasattr(cfg.search, "searchd_socket_path"))
            self.assertFalse(hasattr(cfg.search, "searchd_connect_timeout_ms"))
            self.assertFalse(hasattr(cfg.search, "searchd_start_timeout_ms"))

    def test_query_embedding_blob_provider_fallback(self) -> None:
        from taplctl import embeddings

        original_embed = embeddings.searchd.embed_query
        original_local = embeddings.local_query_embedding_blob
        try:
            def fake_embed(query: str, settings: tapl_config.SearchConfig) -> bytes:
                raise embeddings.searchd.SearchdUnavailable("down")

            embeddings.searchd.embed_query = fake_embed
            embeddings.local_query_embedding_blob = lambda query, model: b"local"

            auto = tapl_config.SearchConfig(semantic_provider="auto")
            self.assertEqual(embeddings.query_embedding_blob("query", auto), b"local")

            daemon = tapl_config.SearchConfig(semantic_provider="daemon")
            self.assertEqual(embeddings.query_embedding_blob("query", daemon), b"local")

            def fake_error(query: str, settings: tapl_config.SearchConfig) -> bytes:
                raise embeddings.searchd.SearchdError("bad response")

            embeddings.searchd.embed_query = fake_error
            self.assertEqual(embeddings.query_embedding_blob("query", auto), b"local")
            with self.assertRaises(embeddings.searchd.SearchdError):
                embeddings.query_embedding_blob("query", daemon)
        finally:
            embeddings.searchd.embed_query = original_embed
            embeddings.local_query_embedding_blob = original_local

    def test_searchd_handle_request_embed_and_ping(self) -> None:
        from taplctl import searchd

        class FakeModelState:
            model_loaded = False
            model_idle_timeout_seconds = 30

            def unload_if_idle(self) -> bool:
                return False

            def status_payload(self, *, started_at: float) -> dict[str, object]:
                return {
                    "ok": True,
                    "pid": 1,
                    "model": "fake",
                    "dimension": 384,
                    "uptime_seconds": 0.0,
                    "model_loaded": self.model_loaded,
                    "model_idle_timeout_seconds": self.model_idle_timeout_seconds,
                }

            def embed(self, text: str, model: str) -> dict[str, object]:
                self.text = text
                self.model_loaded = True
                return {"model": model, "dimension": 384, "embedding_b64": "YWJj"}

        model_state = FakeModelState()

        ping, stop = searchd.handle_request(
            {"op": "ping"},
            model_state=model_state,
            started_at=0.0,
        )
        self.assertTrue(ping["ok"])
        self.assertFalse(stop)
        self.assertFalse(ping["model_loaded"])
        self.assertEqual(ping["model_idle_timeout_seconds"], 30)

        embed, stop = searchd.handle_request(
            {"op": "embed", "text": "hello", "model": tapl_config.DEFAULT_SEARCH_MODEL, "dimension": 384,
             "fingerprint": searchd.embedding_model.MODELS[tapl_config.DEFAULT_SEARCH_MODEL].fingerprint},
            model_state=model_state,
            started_at=0.0,
        )
        self.assertTrue(embed["ok"])
        self.assertFalse(stop)
        self.assertEqual(embed["dimension"], 384)
        self.assertEqual(embed["embedding_b64"], "YWJj")
        self.assertTrue(embed["model_loaded"])

    def test_searchd_embed_query_uses_embed_timeout(self) -> None:
        from taplctl import searchd

        captured: dict[str, object] = {}
        original_request = searchd.request
        try:
            def fake_request(
                socket_path: Path,
                payload: dict[str, object],
                *,
                timeout_ms: int,
            ) -> dict[str, object]:
                captured["payload"] = payload
                captured["timeout_ms"] = timeout_ms
                return {"ok": True, **payload, "embedding_b64": base64.b64encode(bytes(384 * 4)).decode("ascii")}

            searchd.request = fake_request

            embedded = searchd.embed_query("hello", tapl_config.SearchConfig())

            self.assertEqual(embedded, bytes(384 * 4))
            self.assertEqual(captured["payload"]["op"], "embed")
            self.assertEqual(captured["timeout_ms"], searchd.DEFAULT_EMBED_TIMEOUT_MS)
        finally:
            searchd.request = original_request

    def test_searchd_send_response_ignores_disconnected_clients(self) -> None:
        from taplctl import searchd

        class RecordingConn:
            sent = b""

            def sendall(self, data: bytes) -> None:
                self.sent = data

        class ClosedConn:
            def sendall(self, data: bytes) -> None:
                raise BrokenPipeError("closed")

        conn = RecordingConn()

        self.assertTrue(searchd.send_response(conn, {"ok": True}))
        self.assertIn(b'"ok":true', conn.sent)
        self.assertFalse(searchd.send_response(ClosedConn(), {"ok": True}))

    def test_searchd_model_state_lazy_loads_and_unloads_model(self) -> None:
        from taplctl import searchd

        current_time = 0.0
        loaded = 0

        class FakeModel:
            def encode(self, texts: list[str], *, query: bool) -> list[bytes]:
                assert query
                return [bytes(384 * 4) for text in texts]

        def now() -> float:
            return current_time

        def load_model(model: str, root: Path) -> FakeModel:
            nonlocal loaded
            loaded += 1
            return FakeModel()

        state = searchd.ModelState(
            model_idle_timeout_seconds=10,
            now=now,
            model_loader=load_model,
        )

        self.assertFalse(state.status_payload(started_at=0.0)["model_loaded"])
        self.assertEqual(loaded, 0)

        first = state.embed("hello", tapl_config.DEFAULT_SEARCH_MODEL)
        self.assertEqual(first["dimension"], 384)
        self.assertEqual(loaded, 1)
        self.assertTrue(state.model_loaded)

        current_time = 9.0
        self.assertFalse(state.unload_if_idle())
        self.assertTrue(state.model_loaded)

        current_time = 10.0
        self.assertTrue(state.unload_if_idle())
        self.assertFalse(state.model_loaded)

    def test_searchd_status_reports_missing_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "tapl.db"
            status = self.run_management_cli(
                db_path,
                "searchd",
                "status",
                "--socket",
                str(Path(tmp) / "missing.sock"),
                "--json",
            )
            self.assertEqual(status.returncode, 0, status.stderr)
            payload = json.loads(status.stdout)
            self.assertFalse(payload["ok"])
            self.assertFalse(payload["running"])
            self.assertIn("missing.sock", payload["socket_path"])

    def test_install_user_writes_taplctl_hooks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            codex_home = base / "home" / ".codex"
            db_path = base / "tapl.db"

            installed = self.run_management_cli(
                db_path,
                "install",
                "user",
                "--codex-home",
                str(codex_home),
                "--taplctl-command",
                "taplctl",
                "--json",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            payload = json.loads(installed.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["install"], "user")

            hooks = json.loads((codex_home / "hooks.json").read_text(encoding="utf-8"))
            prompt_hook = hooks["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
            self.assertEqual(prompt_hook, "tapl-hook --event UserPromptSubmit --mode observe")
            compact_start = hooks["hooks"]["SessionStart"][0]
            self.assertEqual(compact_start["matcher"], "^compact$")
            self.assertEqual(compact_start["hooks"][0]["command"], "tapl-hook --event SessionStart --mode observe")
            post_compact = hooks["hooks"]["PostCompact"][0]["hooks"][0]["command"]
            self.assertEqual(post_compact, "tapl-hook --event PostCompact --mode observe")
            self.assertNotIn("tapl_hook.py", json.dumps(hooks))
            self.assertTrue((codex_home / "config.toml").exists())
            codex_config = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(
                codex_config["mcp_servers"]["tapl"],
                {
                    "command": "tapl-mcp",
                    "enabled": True,
                    "required": False,
                    "default_tools_approval_mode": "auto",
                },
            )
            self.assertEqual(payload["tapl_config"], str(base / "home" / ".tapl" / "config.toml"))
            tapl_config_data = tomllib.loads(
                (base / "home" / ".tapl" / "config.toml").read_text(encoding="utf-8")
            )
            self.assertEqual(tapl_config_data, {})
            tapl_config_data = tapl_config.load(base / "home" / ".tapl" / "config.toml").as_dict()
            self.assertTrue(tapl_config_data["subagents"]["enabled"])
            self.assertEqual(tapl_config_data["subagents"]["strategy"], "aggressive")
            self.assertEqual(
                tapl_config_data["subagents"]["models"],
                {},
            )
            self.assertEqual(
                [
                    profile["name"]
                    for profile in tapl_config_data["subagents"]["profiles"]
                ],
                [spec[0] for spec in tapl_config.DEFAULT_SUBAGENT_PROFILE_SPECS],
            )
            self.assertNotIn("plan-task-execute", tapl_config_data)
            self.assertNotIn("plan_task_execute", tapl_config_data)
            self.assertEqual(
                (base / "home" / ".tapl" / "version").read_text(encoding="utf-8").strip(),
                __version__,
            )
            self.assertFalse((codex_home / "agents").exists())

    def test_install_user_merges_existing_codex_config_without_overwriting_user_values(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            codex_home = base / "home" / ".codex"
            codex_home.mkdir(parents=True)
            (codex_home / "config.toml").write_text(
                """
# user codex preferences
model = "gpt-5"
approval_policy = "on-request"

[features]
multi_agent = false

[mcp_servers.existing]
command = "existing-mcp"
""".lstrip(),
                encoding="utf-8",
            )
            agents_dir = codex_home / "agents"
            agents_dir.mkdir()
            (agents_dir / "senior-worker.toml").write_text("name = \"senior-worker\"\n", encoding="utf-8")
            db_path = base / "tapl.db"

            installed = self.run_management_cli(
                db_path,
                "install",
                "user",
                "--codex-home",
                str(codex_home),
                "--taplctl-command",
                "taplctl",
                "--json",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            payload = json.loads(installed.stdout)
            config_result = next(file for file in payload["files"] if file["path"].endswith("config.toml"))
            self.assertEqual(config_result["action"], "merged")

            config_text = (codex_home / "config.toml").read_text(encoding="utf-8")
            self.assertIn("# user codex preferences", config_text)
            parsed = tomllib.loads(config_text)
            self.assertEqual(parsed["model"], "gpt-5")
            self.assertEqual(parsed["approval_policy"], "on-request")
            self.assertNotIn("model_reasoning_effort", parsed)
            self.assertNotIn("personality", parsed)
            self.assertNotIn("multi_agent", parsed["features"])
            self.assertTrue(parsed["features"]["default_mode_request_user_input"])
            self.assertEqual(parsed["mcp_servers"]["existing"]["command"], "existing-mcp")
            self.assertEqual(parsed["mcp_servers"]["tapl"]["command"], "tapl-mcp")
            self.assertNotIn("args", parsed["mcp_servers"]["tapl"])
            self.assertEqual(parsed["mcp_servers"]["tapl"]["default_tools_approval_mode"], "auto")
            self.assertFalse((agents_dir / "senior-worker.toml").exists())

    def test_install_user_force_applies_managed_codex_config_values_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            codex_home = base / "home" / ".codex"
            codex_home.mkdir(parents=True)
            (codex_home / "config.toml").write_text(
                """
model = "gpt-5"
approval_policy = "on-request"

[features]
multi_agent = false
experimental = true
""".lstrip(),
                encoding="utf-8",
            )
            db_path = base / "tapl.db"

            installed = self.run_management_cli(
                db_path,
                "install",
                "user",
                "--codex-home",
                str(codex_home),
                "--taplctl-command",
                "taplctl",
                "--force",
                "--json",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            payload = json.loads(installed.stdout)
            config_result = next(file for file in payload["files"] if file["path"].endswith("config.toml"))
            self.assertEqual(config_result["action"], "updated")

            parsed = tomllib.loads((codex_home / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(parsed["model"], "gpt-5")
            self.assertEqual(parsed["approval_policy"], "on-request")
            self.assertNotIn("model_reasoning_effort", parsed)
            self.assertNotIn("personality", parsed)
            self.assertNotIn("multi_agent", parsed["features"])
            self.assertTrue(parsed["features"]["experimental"])
            self.assertTrue(parsed["features"]["default_mode_request_user_input"])
            self.assertEqual(parsed["mcp_servers"]["tapl"]["command"], "tapl-mcp")
            self.assertNotIn("args", parsed["mcp_servers"]["tapl"])

    def test_install_repo_writes_hooks_config_and_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            (repo / "README.md").write_text("# repo\n", encoding="utf-8")
            (repo / ".codex").mkdir()
            (repo / ".codex" / "hooks.json").write_text(
                json.dumps(
                    {
                        "hooks": {
                            "SessionStart": [
                                {
                                    "matcher": "startup|resume|clear|compact",
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "echo keep session",
                                        },
                                        {
                                            "type": "command",
                                            "command": "taplctl hook-event --event SessionStart --mode observe",
                                        },
                                    ],
                                }
                            ],
                            "PreToolUse": [
                                {
                                    "hooks": [
                                        {
                                            "type": "command",
                                            "command": "echo keep",
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                ),
                encoding="utf-8",
            )
            db_path = base / "tapl.db"

            installed = self.run_management_cli(
                db_path,
                "install",
                "repo",
                "--repo",
                str(repo),
                "--taplctl-command",
                "/opt/tapl/bin/taplctl",
                "--json",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            payload = json.loads(installed.stdout)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["install"], "repo")

            hooks = json.loads((repo / ".codex" / "hooks.json").read_text(encoding="utf-8"))
            session_commands = [
                hook["command"]
                for entry in hooks["hooks"]["SessionStart"]
                for hook in entry["hooks"]
            ]
            self.assertEqual(session_commands, [
                "echo keep session", "/opt/tapl/bin/tapl-hook --event SessionStart --mode observe",
            ])
            self.assertEqual(hooks["hooks"]["SessionStart"][-1]["matcher"], "^compact$")
            pre_tool_commands = [hook["command"] for entry in hooks["hooks"]["PreToolUse"] for hook in entry["hooks"]]
            self.assertIn("echo keep", pre_tool_commands)
            self.assertIn(
                "/opt/tapl/bin/tapl-hook --event PreToolUse --mode observe",
                pre_tool_commands,
            )
            self.assertTrue((repo / ".codex" / "config.toml").exists())
            codex_config = tomllib.loads((repo / ".codex" / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(codex_config["mcp_servers"]["tapl"]["command"], "/opt/tapl/bin/tapl-mcp")
            self.assertNotIn("args", codex_config["mcp_servers"]["tapl"])
            self.assertFalse(codex_config["mcp_servers"]["tapl"]["required"])
            self.assertFalse((repo / ".codex" / "agents").exists())
            tapl_config_data = tomllib.loads((repo / ".tapl" / "config.toml").read_text())
            self.assertEqual(
                tapl_config.load(repo / ".tapl" / "config.toml").subagents.strategy,
                "aggressive",
            )
            self.assertNotIn("plan-task-execute", tapl_config_data)
            self.assertNotIn("plan_task_execute", tapl_config_data)
            self.assertEqual(
                (repo / ".tapl" / "version").read_text(encoding="utf-8").strip(),
                __version__,
            )
            self.assertFalse((repo / ".tapl" / "workspace.toml").exists())
            self.assertFalse((repo / ".codex" / "tapl" / "tapl.toml").exists())
            self.assertTrue(any((repo / ".tapl").glob("tapl-*.db")))

    def test_install_repo_version_upgrade_prompt_can_overwrite_tapl_config(self) -> None:
        class TtyInput(io.StringIO):
            def isatty(self) -> bool:
                return True

        class TtyOutput(io.StringIO):
            def isatty(self) -> bool:
                return True

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            tapl_dir = repo / ".tapl"
            tapl_dir.mkdir()
            config_path = tapl_dir / "config.toml"
            config_path.write_text(
                """
[search]
max_results = 3

[plan-task-execute]
use_level_subagent = true
level_subagent_aggressiveness = "force"
plan_detail = "minimal"
planning_approval_level = "less"
task_granularity = "minimal"
require_execution_approval = false

[subagents]
enabled = false

[subagents.models]
"user-runtime-model" = ["custom-effort"]

[user]
keep = true
""".lstrip(),
                encoding="utf-8",
            )
            (tapl_dir / "version").write_text("0.0.0\n", encoding="utf-8")

            original_stdin = sys.stdin
            original_stderr = sys.stderr
            prompt_output = TtyOutput()
            try:
                sys.stdin = TtyInput("o\n")
                sys.stderr = prompt_output
                payload = tapl_install.install_repo(
                    repo=repo,
                    taplctl_command="taplctl",
                )
            finally:
                sys.stdin = original_stdin
                sys.stderr = original_stderr

            config_result = next(
                file for file in payload["files"] if file["path"] == str(config_path.resolve())
            )
            self.assertEqual(config_result["action"], "updated")
            self.assertEqual(config_result["policy"], "overwrite")
            self.assertIn("overwrite with updated defaults", prompt_output.getvalue())

            parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed, {})
            parsed = tapl_config.load(config_path).as_dict()
            self.assertEqual(parsed["search"]["max_results"], tapl_config.DEFAULT_SEARCH_MAX_RESULTS)
            self.assertTrue(parsed["subagents"]["enabled"])
            self.assertEqual(parsed["subagents"]["strategy"], "aggressive")
            self.assertEqual(
                parsed["subagents"]["models"],
                {},
            )
            self.assertNotIn("user", parsed)
            self.assertEqual((tapl_dir / "version").read_text(encoding="utf-8").strip(), __version__)

    def test_install_repo_version_upgrade_can_merge_tapl_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            tapl_dir = repo / ".tapl"
            tapl_dir.mkdir()
            config_path = tapl_dir / "config.toml"
            config_path.write_text(
                """
[search]
max_results = 3

[plan-task-execute]
use_level_subagent = true
level_subagent_aggressiveness = "force"
plan_detail = "minimal"
planning_approval_level = "less"
task_granularity = "minimal"
require_execution_approval = false

[subagents]
enabled = false

[subagents.models]
"user-runtime-model" = ["custom-effort"]

[user]
keep = true
""".lstrip(),
                encoding="utf-8",
            )
            (tapl_dir / "version").write_text("0.0.0\n", encoding="utf-8")
            db_path = base / "tapl.db"

            installed = self.run_management_cli(
                db_path,
                "install",
                "repo",
                "--repo",
                str(repo),
                "--taplctl-command",
                "taplctl",
                "--tapl-config-policy",
                "merge",
                "--json",
            )
            self.assertEqual(installed.returncode, 0, installed.stderr)
            payload = json.loads(installed.stdout)
            config_result = next(
                file for file in payload["files"] if file["path"] == str(config_path.resolve())
            )
            self.assertEqual(config_result["action"], "updated")
            self.assertEqual(config_result["policy"], "merge")

            parsed = tomllib.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(parsed["search"]["max_results"], 3)
            self.assertEqual(parsed["user"]["keep"], True)
            self.assertNotIn("mode", parsed["search"])
            self.assertNotIn("profiles", parsed["subagents"])
            parsed = tapl_config.load(config_path).as_dict()
            self.assertEqual(parsed["search"]["mode"], tapl_config.DEFAULT_SEARCH_MODE)
            self.assertFalse(parsed["subagents"]["enabled"])
            self.assertEqual(parsed["subagents"]["strategy"], "aggressive")
            self.assertEqual(
                parsed["subagents"]["models"]["user-runtime-model"],
                ["custom-effort"],
            )
            self.assertEqual(set(parsed["subagents"]["models"]), {"user-runtime-model"})
            self.assertTrue(tapl_config.load(config_path).subagents.setup_complete)
            self.assertEqual(
                [profile["name"] for profile in parsed["subagents"]["profiles"]],
                [spec[0] for spec in tapl_config.DEFAULT_SUBAGENT_PROFILE_SPECS],
            )
            config_text = config_path.read_text(encoding="utf-8")
            for key in (
                "use_level_subagent",
                "level_subagent_aggressiveness",
                "plan_detail",
                "planning_approval_level",
                "task_granularity",
                "require_execution_approval",
            ):
                self.assertNotIn(key, config_text)
            self.assertEqual((tapl_dir / "version").read_text(encoding="utf-8").strip(), __version__)

    def test_install_repo_version_upgrade_merge_skips_invalid_tapl_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = base / "repo"
            repo.mkdir()
            tapl_dir = repo / ".tapl"
            tapl_dir.mkdir()
            config_path = tapl_dir / "config.toml"
            config_path.write_text("[search\n", encoding="utf-8")
            (tapl_dir / "version").write_text("0.0.0\n", encoding="utf-8")

            payload = tapl_install.install_repo(
                repo=repo,
                taplctl_command="taplctl",
                tapl_config_policy="merge",
            )

            config_result = next(
                file for file in payload["files"] if file["path"] == str(config_path.resolve())
            )
            self.assertEqual(config_result["action"], "skipped")
            self.assertEqual(config_result["policy"], "merge")
            self.assertEqual(config_result["reason"], "invalid_toml")
            self.assertEqual(config_path.read_text(encoding="utf-8"), "[search\n")
            self.assertFalse(payload["ok"])
            self.assertEqual((tapl_dir / "version").read_text(encoding="utf-8").strip(), "0.0.0")
            self.assertFalse((tapl_dir / "install-state.json").exists())

    def test_auto_install_refreshes_stale_user_and_repo_scopes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            repo = base / "repo"
            repo.mkdir()
            (home / ".tapl").mkdir(parents=True)
            (repo / ".tapl").mkdir(parents=True)
            (home / ".tapl" / "config.toml").write_text("[search]\nmax_results = 4\n", encoding="utf-8")
            (repo / ".tapl" / "config.toml").write_text("[search]\nmax_results = 5\n", encoding="utf-8")
            (home / ".tapl" / "version").write_text("0.0.0\n", encoding="utf-8")
            (repo / ".tapl" / "version").write_text("0.0.0\n", encoding="utf-8")
            tapl_db.initialize_workspace(repo)

            original_stdin = sys.stdin
            try:
                sys.stdin = io.StringIO("")
                results = tapl_install.auto_install_if_needed(
                    start=repo,
                    home=home,
                    taplctl_command="taplctl",
                )
            finally:
                sys.stdin = original_stdin

            self.assertEqual([result["install"] for result in results], ["user", "repo"])
            self.assertEqual(
                (home / ".tapl" / "version").read_text(encoding="utf-8").strip(),
                __version__,
            )
            self.assertEqual(
                (repo / ".tapl" / "version").read_text(encoding="utf-8").strip(),
                __version__,
            )
            self.assertTrue((home / ".codex" / "hooks.json").exists())
            self.assertTrue((repo / ".codex" / "hooks.json").exists())
            user_config = tomllib.loads((home / ".tapl" / "config.toml").read_text(encoding="utf-8"))
            repo_config = tomllib.loads((repo / ".tapl" / "config.toml").read_text(encoding="utf-8"))
            self.assertEqual(user_config["search"]["max_results"], 4)
            self.assertEqual(repo_config["search"]["max_results"], 5)
            self.assertNotIn("plan-task-execute", user_config)
            self.assertNotIn("plan_task_execute", user_config)
            self.assertNotIn("plan-task-execute", repo_config)
            self.assertNotIn("plan_task_execute", repo_config)

    def test_auto_install_preserves_missing_repo_config(self) -> None:
        for marker in ("0.0.0", __version__):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                user_root = Path(tmp) / "home" / "paragonnov"
                repo = user_root / "workspace" / "infra"
                with mock.patch.object(Path, "home", return_value=user_root):
                    tapl_install.install_user(taplctl_command="taplctl")
                    tapl_install.install_repo(repo=repo, taplctl_command="taplctl")
                    repo_config = repo / ".tapl" / "config.toml"
                    repo_config.unlink()
                    (repo / ".tapl" / "version").write_text(marker + "\n", encoding="utf-8")
                    user_config = user_root / ".tapl" / "config.toml"
                    user_config.write_text("[search]\nmax_results = 7\n", encoding="utf-8")
                    before = user_config.read_bytes()

                    results = tapl_install.auto_install_if_needed(start=repo, home=user_root)

                    self.assertFalse(repo_config.exists())
                    self.assertEqual(user_config.read_bytes(), before)
                    settings = tapl_config.load(start=repo)
                    self.assertEqual(settings.path, str(user_config))
                    self.assertEqual(settings.search.max_results, 7)
                    self.assertEqual(tapl_install.installed_version(repo / ".tapl" / "version"), __version__)
                    if marker != __version__:
                        config_result = next(
                            entry
                            for result in results
                            for entry in result["files"]
                            if Path(entry["path"]).resolve() == repo_config.resolve()
                        )
                        self.assertEqual(config_result["action"], "skipped_missing")
                    else:
                        self.assertEqual(results, [])

                    tapl_install.install_repo(repo=repo, taplctl_command="taplctl")
                    self.assertTrue(repo_config.is_file())

    def test_auto_install_skips_uninitialized_repo_but_refreshes_stale_user(self) -> None:
        def add_install_evidence(scope: Path, evidence: str) -> Path:
            if evidence == "version":
                path = scope / ".tapl" / "version"
                path.parent.mkdir(parents=True)
                path.write_text("0.0.0\n", encoding="utf-8")
                return path
            if evidence == "config":
                path = scope / ".tapl" / "config.toml"
                path.parent.mkdir(parents=True)
                path.write_text("[search]\nmax_results = 4\n", encoding="utf-8")
                return path
            if evidence == "hook":
                path = scope / ".codex" / "hooks.json"
                path.parent.mkdir(parents=True)
                path.write_text(
                    json.dumps(
                        {
                            "hooks": {
                                "UserPromptSubmit": [
                                    {
                                        "hooks": [
                                            {
                                                "type": "command",
                                                "command": "taplctl hook-event --event UserPromptSubmit --mode observe",
                                            }
                                        ]
                                    }
                                ]
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                return path
            self.fail(f"unknown install evidence: {evidence}")

        for evidence in ("version", "config", "hook"):
            with self.subTest(evidence=evidence), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                home = base / "home"
                repo = base / "repo"
                repo.mkdir()
                user_evidence = add_install_evidence(home, evidence)
                repo_evidence = add_install_evidence(repo, evidence)
                user_evidence_before = user_evidence.read_bytes()
                repo_evidence_before = repo_evidence.read_bytes()

                results = tapl_install.auto_install_if_needed(start=repo, home=home)

                self.assertEqual(
                    [result["install"] for result in results],
                    ["user"] if evidence == "version" else [],
                )
                if evidence == "version":
                    self.assertEqual(
                        (home / ".tapl" / "version").read_text(encoding="utf-8").strip(),
                        __version__,
                    )
                else:
                    self.assertEqual(user_evidence.read_bytes(), user_evidence_before)
                self.assertTrue(user_evidence.exists())
                self.assertEqual(repo_evidence.read_bytes(), repo_evidence_before)
                self.assertEqual(tapl_db.discover_db_paths(repo), [])
                self.assertNotEqual(
                    tapl_install.installed_version(repo / ".tapl" / "version"),
                    __version__,
                )

    def test_auto_install_does_not_treat_repo_db_as_install_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            repo = base / "repo"
            repo.mkdir()
            (repo / ".tapl").mkdir()
            (repo / ".tapl" / "tapl.db").write_bytes(b"not a marker")

            results = tapl_install.auto_install_if_needed(start=repo, home=home)

            self.assertEqual(results, [])
            self.assertFalse((repo / ".codex").exists())
            self.assertFalse((repo / ".tapl" / "version").exists())

class TaplUpdaterTests(unittest.TestCase):
    """Self-update contracts for managed Linux ``curl | sh`` installations."""

    manifest_url = "https://updates.example.test/taplctl-install-manifest.json"
    wheel_url = "https://updates.example.test/taplctl-1.1.0-py3-none-any.whl"

    def create_curl_sh_fixture(self, base: Path, *, version: str = "1.0.0") -> dict[str, Path | str]:
        install_root = base / "tapl"
        versions_dir = install_root / "versions"
        venv = versions_dir / f"taplctl-{version}"
        bin_dir = base / "bin"
        command = venv / "bin" / "taplctl"
        python = venv / "bin" / "python"
        executable = bin_dir / "taplctl"
        metadata_path = install_root / "install.json"
        command.parent.mkdir(parents=True)
        bin_dir.mkdir(parents=True)
        command.write_text("#!/bin/sh\n", encoding="utf-8")
        command.chmod(0o755)
        python.write_text("#!/bin/sh\n", encoding="utf-8")
        python.chmod(0o755)
        executable.symlink_to(command)
        metadata = {
            "schema_version": 1,
            "method": "curl-sh",
            "manifest_url": self.manifest_url,
            "version": version,
            "wheel_url": self.wheel_url,
            "wheel_sha256": "0" * 64,
            "install_root": str(install_root),
            "bin_dir": str(bin_dir),
            "venv": str(venv),
            "executable": str(executable),
            "installed_at": "2026-08-03T00:00:00Z",
        }
        metadata_path.write_text(json.dumps(metadata) + "\n", encoding="utf-8")
        return {
            "install_root": install_root,
            "versions_dir": versions_dir,
            "venv": venv,
            "bin_dir": bin_dir,
            "command": command,
            "python": python,
            "executable": executable,
            "metadata_path": metadata_path,
        }

    def updater_kwargs(self, fixture: dict[str, Path | str], *, opener: object) -> dict[str, object]:
        return {
            "metadata_path": fixture["metadata_path"],
            "current_prefix": fixture["venv"],
            "current_python": fixture["python"],
            "opener": opener,
        }

    def manifest(self, version: str, wheel: bytes, *, wheel_url: str | None = None) -> bytes:
        return json.dumps(
            {
                "schema_version": 1,
                "version": version,
                "wheel": {
                    "url": wheel_url or self.wheel_url,
                    "sha256": hashlib.sha256(wheel).hexdigest(),
                },
            }
        ).encode("utf-8")

    @staticmethod
    def set_fixture_urls(
        fixture: dict[str, Path | str],
        *,
        manifest_url: str,
        wheel_url: str,
    ) -> None:
        metadata_path = fixture["metadata_path"]
        assert isinstance(metadata_path, Path)
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["manifest_url"] = manifest_url
        metadata["wheel_url"] = wheel_url
        metadata_path.write_text(json.dumps(metadata) + "\n", encoding="utf-8")

    @staticmethod
    def opener(responses: dict[str, bytes]) -> object:
        def open_url(url: str) -> io.BytesIO:
            return io.BytesIO(responses[url])

        return open_url

    @staticmethod
    def resolved_target(path: Path) -> Path:
        return Path(os.path.realpath(path))

    def candidate_runner(self, *, version: str, fail_at: str | None = None) -> object:
        def run(args: list[str], **_: object) -> types.SimpleNamespace:
            if args[1:3] == ["-m", "venv"]:
                candidate = Path(args[-1])
                if fail_at == "venv":
                    return types.SimpleNamespace(returncode=1, stdout="", stderr="venv failed")
                candidate_bin = candidate / "bin"
                candidate_bin.mkdir(parents=True, exist_ok=True)
                for name in ("python", "taplctl"):
                    command = candidate_bin / name
                    command.write_text("#!/bin/sh\n", encoding="utf-8")
                    command.chmod(0o755)
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[1:3] == ["-m", "pip"]:
                return types.SimpleNamespace(
                    returncode=1 if fail_at == "pip" else 0,
                    stdout="",
                    stderr="pip failed" if fail_at == "pip" else "",
                )
            if args[-1] == "taplctl.semantic_setup":
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[-1] == "--version":
                return types.SimpleNamespace(returncode=0, stdout=f"taplctl {version}\n", stderr="")
            self.fail(f"unexpected candidate command: {args}")

        return run

    def test_check_for_update_reports_available_current_and_newer_versions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.create_curl_sh_fixture(Path(tmp))
            for latest, expected_status, expected_available in (
                ("1.1.0", "update-available", True),
                ("1.0.0", "up-to-date", False),
                ("0.9.0", "current-newer", False),
            ):
                with self.subTest(latest=latest):
                    wheel = b"release wheel"
                    payload = tapl_updater.check_for_update(
                        **self.updater_kwargs(
                            fixture,
                            opener=self.opener(
                                {self.manifest_url: self.manifest(latest, wheel)}
                            ),
                        )
                    )
                    self.assertTrue(payload["ok"])
                    self.assertEqual(payload["action"], "check")
                    self.assertEqual(payload["status"], expected_status)
                    self.assertEqual(payload["current_version"], "1.0.0")
                    self.assertEqual(payload["latest_version"], latest)
                    self.assertEqual(payload["update_available"], expected_available)

    def test_check_for_update_orders_canonical_python_prereleases(self) -> None:
        cases = (
            ("1.9.9", "2.0.0b1", "update-available", True),
            ("2.0.0a9", "2.0.0b1", "update-available", True),
            ("2.0.0b1", "2.0.0b2", "update-available", True),
            ("2.0.0b2", "2.0.0rc1", "update-available", True),
            ("2.0.0rc1", "2.0.0", "update-available", True),
            ("2.0.0", "2.0.0rc9", "current-newer", False),
            ("2.0.0b10", "2.0.0b2", "current-newer", False),
        )
        with tempfile.TemporaryDirectory() as tmp:
            for index, (current, latest, status, available) in enumerate(cases):
                with self.subTest(current=current, latest=latest):
                    fixture = self.create_curl_sh_fixture(
                        Path(tmp) / str(index), version=current
                    )
                    wheel = b"release wheel"
                    payload = tapl_updater.check_for_update(
                        **self.updater_kwargs(
                            fixture,
                            opener=self.opener(
                                {self.manifest_url: self.manifest(latest, wheel)}
                            ),
                        )
                    )
                    self.assertEqual(payload["status"], status)
                    self.assertEqual(payload["update_available"], available)

    def test_update_versions_reject_noncanonical_prerelease_formats(self) -> None:
        invalid_versions = (
            "2.0.0-beta1",
            "2.0.0beta1",
            "2.0.0b",
            "2.0.0rc",
            "2.0.0RC1",
            "v2.0.0b1",
            "2.0",
            "2.0.0.post1",
            "2.0.0b1 ",
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.create_curl_sh_fixture(Path(tmp))
            for version in invalid_versions:
                with self.subTest(version=version):
                    with self.assertRaises(tapl_updater.UpdateError) as raised:
                        tapl_updater.check_for_update(
                            **self.updater_kwargs(
                                fixture,
                                opener=self.opener(
                                    {
                                        self.manifest_url: self.manifest(
                                            version, b"release wheel"
                                        )
                                    }
                                ),
                            )
                        )
                    self.assertEqual(raised.exception.code, "invalid_manifest")

    def test_check_for_update_redacts_tokenized_urls_without_changing_metadata(self) -> None:
        manifest_url = (
            "https://alice:p4ssword@updates.example.test/releases/manifest.json"
            "?access_token=qsecret#fragsecret"
        )
        wheel_url = (
            "https://bob:wpass@cdn.example.test:8443/artifacts/taplctl-1.1.0.whl"
            "?access_token=wsecret#wfrag"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.create_curl_sh_fixture(Path(tmp))
            self.set_fixture_urls(
                fixture,
                manifest_url=manifest_url,
                wheel_url=wheel_url,
            )
            metadata_path = fixture["metadata_path"]
            self.assertIsInstance(metadata_path, Path)
            original_metadata = metadata_path.read_bytes()
            wheel = b"release wheel"
            payload = tapl_updater.check_for_update(
                **self.updater_kwargs(
                    fixture,
                    opener=self.opener(
                        {
                            manifest_url: self.manifest(
                                "1.1.0",
                                wheel,
                                wheel_url=wheel_url,
                            )
                        }
                    ),
                )
            )

            self.assertEqual(
                payload["manifest_url"],
                "https://updates.example.test/releases/manifest.json",
            )
            self.assertEqual(
                payload["wheel_url"],
                "https://cdn.example.test:8443/artifacts/taplctl-1.1.0.whl",
            )
            self.assertEqual(metadata_path.read_bytes(), original_metadata)
            rendered = json.dumps(payload, sort_keys=True)
            for secret in (
                "alice",
                "p4ssword",
                "access_token",
                "qsecret",
                "fragsecret",
                "bob",
                "wpass",
                "wsecret",
                "wfrag",
            ):
                self.assertNotIn(secret, rendered)

    def test_tokenized_manifest_and_download_errors_expose_only_safe_urls(self) -> None:
        manifest_url = (
            "https://alice:p4ssword@updates.example.test/releases/manifest.json"
            "?access_token=qsecret#fragsecret"
        )
        wheel_url = (
            "https://bob:wpass@cdn.example.test/artifacts/taplctl-1.1.0.whl"
            "?access_token=wsecret#wfrag"
        )
        secrets = (
            "alice",
            "p4ssword",
            "access_token",
            "qsecret",
            "fragsecret",
            "bob",
            "wpass",
            "wsecret",
            "wfrag",
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.create_curl_sh_fixture(Path(tmp))
            self.set_fixture_urls(
                fixture,
                manifest_url=manifest_url,
                wheel_url=wheel_url,
            )

            with self.assertRaises(tapl_updater.UpdateError) as invalid_manifest:
                tapl_updater.check_for_update(
                    **self.updater_kwargs(
                        fixture,
                        opener=self.opener({manifest_url: b'{"schema_version": 1}'}),
                    )
                )
            invalid_payload = invalid_manifest.exception.as_dict()
            self.assertEqual(invalid_manifest.exception.code, "invalid_manifest")
            self.assertEqual(
                invalid_payload["error"]["details"]["manifest_url"],
                "https://updates.example.test/releases/manifest.json",
            )

            malformed_url = "not a valid URL?access_token=malformed-secret#bad-fragment"
            malformed_fixture = self.create_curl_sh_fixture(Path(tmp) / "malformed-url")
            self.set_fixture_urls(
                malformed_fixture,
                manifest_url=malformed_url,
                wheel_url=wheel_url,
            )

            def malformed_opener(url: str) -> io.BytesIO:
                raise OSError(f"network failure while requesting {url}")

            with self.assertRaises(tapl_updater.UpdateError) as malformed_download:
                tapl_updater.check_for_update(
                    **self.updater_kwargs(malformed_fixture, opener=malformed_opener)
                )
            malformed_payload = malformed_download.exception.as_dict()
            self.assertEqual(
                malformed_payload["error"]["details"]["url"],
                "<invalid-url>",
            )
            self.assertNotIn("malformed-secret", json.dumps(malformed_payload))
            self.assertNotIn("bad-fragment", str(malformed_download.exception))

            wheel = b"release wheel"

            def failing_opener(url: str) -> io.BytesIO:
                if url == manifest_url:
                    return io.BytesIO(
                        self.manifest("1.1.0", wheel, wheel_url=wheel_url)
                    )
                raise OSError(f"network failure while requesting {url}")

            with self.assertRaises(tapl_updater.UpdateError) as download_error:
                tapl_updater.update_installation(
                    **self.updater_kwargs(fixture, opener=failing_opener),
                    runner=self.candidate_runner(version="1.1.0"),
                )
            download_payload = download_error.exception.as_dict()
            self.assertEqual(download_error.exception.code, "download_failed")
            self.assertEqual(
                download_payload["error"]["details"]["url"],
                "https://cdn.example.test/artifacts/taplctl-1.1.0.whl",
            )

            rendered = json.dumps(
                [invalid_payload, download_payload],
                sort_keys=True,
            ) + str(invalid_manifest.exception) + str(download_error.exception)
            for secret in secrets:
                self.assertNotIn(secret, rendered)

    def test_check_for_update_rejects_malformed_manifest_and_unowned_installation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            malformed = self.create_curl_sh_fixture(base / "malformed")
            with self.assertRaises(tapl_updater.UpdateError) as malformed_error:
                tapl_updater.check_for_update(
                    **self.updater_kwargs(
                        malformed,
                        opener=self.opener({self.manifest_url: b'{"schema_version": 1}'}),
                    )
                )
            self.assertEqual(malformed_error.exception.code, "invalid_manifest")

            cases: list[tuple[str, dict[str, object]]] = []
            non_curl = self.create_curl_sh_fixture(base / "non-curl")
            non_curl_metadata_path = non_curl["metadata_path"]
            self.assertIsInstance(non_curl_metadata_path, Path)
            metadata = json.loads(non_curl_metadata_path.read_text(encoding="utf-8"))
            metadata["method"] = "pip"
            non_curl_metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            cases.append(("non-curl metadata", non_curl))

            wrong_link = self.create_curl_sh_fixture(base / "wrong-link")
            wrong_link_executable = wrong_link["executable"]
            self.assertIsInstance(wrong_link_executable, Path)
            wrong_link_executable.unlink()
            other_command = base / "other" / "taplctl"
            other_command.parent.mkdir(parents=True)
            other_command.write_text("#!/bin/sh\n", encoding="utf-8")
            wrong_link_executable.symlink_to(other_command)
            cases.append(("unowned command symlink", wrong_link))

            wrong_prefix = self.create_curl_sh_fixture(base / "wrong-prefix")
            wrong_prefix["current_prefix"] = base / "unowned-venv"
            wrong_prefix["current_python"] = base / "unowned-venv" / "bin" / "python"
            cases.append(("unowned active prefix", wrong_prefix))

            valid_manifest = self.manifest("1.1.0", b"wheel")
            for name, fixture in cases:
                with self.subTest(case=name):
                    kwargs = self.updater_kwargs(
                        fixture,
                        opener=self.opener({self.manifest_url: valid_manifest}),
                    )
                    kwargs["current_prefix"] = fixture.get("current_prefix", fixture["venv"])
                    kwargs["current_python"] = fixture.get("current_python", fixture["python"])
                    with self.assertRaises(tapl_updater.UpdateError) as unsupported_error:
                        tapl_updater.check_for_update(**kwargs)
                    self.assertEqual(unsupported_error.exception.code, "unsupported_installation")

    def test_update_rejects_bad_wheel_checksum_without_changing_installation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.create_curl_sh_fixture(Path(tmp))
            metadata_path = fixture["metadata_path"]
            executable = fixture["executable"]
            versions_dir = fixture["versions_dir"]
            self.assertIsInstance(metadata_path, Path)
            self.assertIsInstance(executable, Path)
            self.assertIsInstance(versions_dir, Path)
            original_metadata = metadata_path.read_bytes()
            original_target = self.resolved_target(executable)
            expected_wheel = b"expected release wheel"
            with self.assertRaises(tapl_updater.UpdateError) as checksum_error:
                tapl_updater.update_installation(
                    **self.updater_kwargs(
                        fixture,
                        opener=self.opener(
                            {
                                self.manifest_url: self.manifest("1.1.0", expected_wheel),
                                self.wheel_url: b"tampered release wheel",
                            }
                        ),
                    ),
                    runner=self.candidate_runner(version="1.1.0"),
                )
            self.assertEqual(checksum_error.exception.code, "checksum_mismatch")
            self.assertEqual(metadata_path.read_bytes(), original_metadata)
            self.assertEqual(self.resolved_target(executable), original_target)
            self.assertEqual(list(versions_dir.iterdir()), [fixture["venv"]])

    def test_update_installs_verified_candidate_and_activates_metadata(self) -> None:
        manifest_url = (
            "https://alice:p4ssword@updates.example.test/releases/manifest.json"
            "?access_token=qsecret#fragsecret"
        )
        wheel_url = (
            "https://bob:wpass@cdn.example.test/artifacts/taplctl-1.1.0.whl"
            "?access_token=wsecret#wfrag"
        )
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.create_curl_sh_fixture(Path(tmp))
            self.set_fixture_urls(
                fixture,
                manifest_url=manifest_url,
                wheel_url=wheel_url,
            )
            wheel = b"verified release wheel"
            payload = tapl_updater.update_installation(
                **self.updater_kwargs(
                    fixture,
                    opener=self.opener(
                        {
                            manifest_url: self.manifest(
                                "1.1.0",
                                wheel,
                                wheel_url=wheel_url,
                            ),
                            wheel_url: wheel,
                        }
                    ),
                ),
                runner=self.candidate_runner(version="1.1.0"),
            )
            metadata_path = fixture["metadata_path"]
            executable = fixture["executable"]
            self.assertIsInstance(metadata_path, Path)
            self.assertIsInstance(executable, Path)
            activated_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            candidate = Path(payload["venv"])
            self.assertTrue(payload["updated"])
            self.assertEqual(payload["status"], "updated")
            self.assertEqual(payload["previous_version"], "1.0.0")
            self.assertEqual(activated_metadata["version"], "1.1.0")
            self.assertEqual(activated_metadata["manifest_url"], manifest_url)
            self.assertEqual(activated_metadata["wheel_url"], wheel_url)
            self.assertEqual(
                payload["manifest_url"],
                "https://updates.example.test/releases/manifest.json",
            )
            self.assertEqual(
                payload["wheel_url"],
                "https://cdn.example.test/artifacts/taplctl-1.1.0.whl",
            )
            self.assertEqual(Path(activated_metadata["venv"]), candidate)
            self.assertTrue((candidate / "bin" / "taplctl").is_file())
            self.assertEqual(
                self.resolved_target(executable),
                self.resolved_target(candidate / "bin" / "taplctl"),
            )

    def test_upgrade_refreshes_connected_skills_from_new_wheel_only_after_activation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            home, repo = base / "home", base / "repo"
            tapl_install.install_user(codex_home=home / ".codex")
            tapl_install.install_repo(repo=repo)
            skills = [folder / tapl_install.SUBAGENT_SKILL_RELATIVE for folder in (home, repo)]
            original = [path.read_bytes() for path in skills]
            configs = [folder / ".tapl/config.toml" for folder in (home, repo)]
            before = [path.read_bytes() for path in configs]
            fixture = self.create_curl_sh_fixture(base)
            new_text = tapl_install.subagent_skill_text() + "\nNew release.\n"
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as package:
                package.writestr("taplctl/_skills/tapl-subagents/SKILL.md", new_text)
            wheel = data.getvalue()
            kwargs = self.updater_kwargs(fixture, opener=self.opener({
                self.manifest_url: self.manifest("1.1.0", wheel), self.wheel_url: wheel,
            }))
            with mock.patch.object(Path, "home", return_value=home), contextlib.chdir(repo):
                self.assertTrue(tapl_updater.check_for_update(**kwargs)["update_available"])
                self.assertEqual([path.read_bytes() for path in skills], original)
                with self.assertRaises(tapl_updater.UpdateError):
                    tapl_updater.update_installation(**kwargs, runner=self.candidate_runner(version="1.1.0", fail_at="pip"))
                self.assertEqual([path.read_bytes() for path in skills], original)
                result = tapl_updater.update_installation(**kwargs, runner=self.candidate_runner(version="1.1.0"))
                self.assertTrue(result["updated"])
                self.assertNotIn("warning", result)
                for path in skills:
                    self.assertEqual(path.read_text(encoding="utf-8"), new_text)
                for folder in (home, repo):
                    receipt = json.loads((folder / tapl_install.INSTALL_STATE_RELATIVE).read_text())
                    self.assertEqual(receipt["subagent_skill_version"], "1.1.0")
                    self.assertEqual(receipt["subagent_skill_sha256"], hashlib.sha256(new_text.encode()).hexdigest())
                self.assertEqual([path.read_bytes() for path in configs], before)

    def test_update_candidate_creation_or_pip_failure_preserves_active_installation(self) -> None:
        for failure, code in (("venv", "venv_creation_failed"), ("pip", "wheel_install_failed")):
            with self.subTest(failure=failure):
                with tempfile.TemporaryDirectory() as tmp:
                    fixture = self.create_curl_sh_fixture(Path(tmp))
                    metadata_path = fixture["metadata_path"]
                    executable = fixture["executable"]
                    versions_dir = fixture["versions_dir"]
                    self.assertIsInstance(metadata_path, Path)
                    self.assertIsInstance(executable, Path)
                    self.assertIsInstance(versions_dir, Path)
                    original_metadata = metadata_path.read_bytes()
                    original_target = self.resolved_target(executable)
                    wheel = b"verified release wheel"
                    with self.assertRaises(tapl_updater.UpdateError) as failed_update:
                        tapl_updater.update_installation(
                            **self.updater_kwargs(
                                fixture,
                                opener=self.opener(
                                    {
                                        self.manifest_url: self.manifest("1.1.0", wheel),
                                        self.wheel_url: wheel,
                                    }
                                ),
                            ),
                            runner=self.candidate_runner(version="1.1.0", fail_at=failure),
                        )
                    self.assertEqual(failed_update.exception.code, code)
                    self.assertEqual(metadata_path.read_bytes(), original_metadata)
                    self.assertEqual(self.resolved_target(executable), original_target)
                    self.assertEqual(list(versions_dir.iterdir()), [fixture["venv"]])

    def test_metadata_activation_failure_restores_the_previous_command_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.create_curl_sh_fixture(Path(tmp))
            metadata_path = fixture["metadata_path"]
            executable = fixture["executable"]
            versions_dir = fixture["versions_dir"]
            self.assertIsInstance(metadata_path, Path)
            self.assertIsInstance(executable, Path)
            self.assertIsInstance(versions_dir, Path)
            original_metadata = metadata_path.read_bytes()
            original_target = self.resolved_target(executable)
            wheel = b"verified release wheel"
            real_replace = os.replace

            def fail_metadata_replace(source: object, destination: object) -> None:
                if Path(destination) == metadata_path:
                    raise OSError("metadata storage is read-only")
                real_replace(source, destination)

            with mock.patch.object(tapl_updater.os, "replace", side_effect=fail_metadata_replace):
                with self.assertRaises(tapl_updater.UpdateError) as activation_error:
                    tapl_updater.update_installation(
                        **self.updater_kwargs(
                            fixture,
                            opener=self.opener(
                                {
                                    self.manifest_url: self.manifest("1.1.0", wheel),
                                    self.wheel_url: wheel,
                                }
                            ),
                        ),
                        runner=self.candidate_runner(version="1.1.0"),
                    )
            self.assertEqual(activation_error.exception.code, "metadata_activation_failed")
            self.assertEqual(metadata_path.read_bytes(), original_metadata)
            self.assertEqual(self.resolved_target(executable), original_target)
            self.assertEqual(list(versions_dir.iterdir()), [fixture["venv"]])

    def test_update_and_upgrade_cli_render_without_auto_install(self) -> None:
        check_payload = {
            "ok": True,
            "action": "check",
            "status": "update-available",
            "update_available": True,
            "current_version": "1.0.0",
            "latest_version": "1.1.0",
        }
        update_payload = {
            "ok": True,
            "action": "upgrade",
            "status": "updated",
            "updated": True,
            "pinned": True,
            "previous_version": "1.0.0",
            "current_version": "1.1.0",
            "latest_version": "1.1.0",
        }
        cases = (
            ("check human", ["update", "--check"], check_payload, "check"),
            ("check json", ["update", "--check", "--json"], check_payload, "check"),
            ("check agent", ["update", "--check", "--agent"], check_payload, "check"),
            ("update human", ["update"], check_payload, "check"),
            ("update json", ["update", "--json"], check_payload, "check"),
            ("update agent", ["update", "--agent"], check_payload, "check"),
            ("upgrade human", ["upgrade"], update_payload, "upgrade"),
            ("upgrade json", ["upgrade", "--json"], update_payload, "upgrade"),
            ("upgrade agent", ["upgrade", "--agent"], update_payload, "upgrade"),
        )
        for name, argv, payload, handler in cases:
            with self.subTest(output=name):
                stdout = io.StringIO()
                stderr = io.StringIO()
                with (
                    mock.patch.object(tapl_cli.updater, "check_for_update", return_value=check_payload) as check,
                    mock.patch.object(tapl_cli.updater, "update_installation", return_value=update_payload) as update,
                    mock.patch.object(tapl_cli.tapl_install, "auto_install_if_needed") as auto_install,
                    contextlib.redirect_stdout(stdout),
                    contextlib.redirect_stderr(stderr),
                    warnings.catch_warnings(),
                ):
                    warnings.simplefilter("ignore", ResourceWarning)
                    exit_code = tapl_cli.main(argv)
                self.assertEqual(exit_code, 0)
                self.assertEqual(stderr.getvalue(), "")
                auto_install.assert_not_called()
                if handler == "check":
                    check.assert_called_once_with()
                    update.assert_not_called()
                else:
                    update.assert_called_once_with()
                    check.assert_not_called()
                rendered = stdout.getvalue()
                if "--json" in argv:
                    self.assertEqual(json.loads(rendered), payload)
                elif "--agent" in argv:
                    self.assertIn("<tapl_output>", rendered)
                    self.assertIn(f"<action>{payload['action']}</action>", rendered)
                    self.assertIn(f"<status>{payload['status']}</status>", rendered)
                elif handler == "check":
                    self.assertIn("Update available: taplctl 1.0.0 → 1.1.0", rendered)
                    self.assertIn("Run taplctl upgrade to install it.", rendered)
                else:
                    self.assertEqual(rendered, "Upgraded taplctl: 1.0.0 → 1.1.0. Pinned to 1.1.0.\n")

    def test_update_cli_renders_structured_unsupported_installation_errors(self) -> None:
        error = tapl_updater.UpdateError(
            "taplctl is not running from a valid curl-sh installation",
            code="unsupported_installation",
        )
        cases = (
            ("human", ["update", "--check"]),
            ("json", ["update", "--check", "--json"]),
            ("agent", ["update", "--check", "--agent"]),
        )
        for output, argv in cases:
            with self.subTest(output=output):
                stdout = io.StringIO()
                stderr = io.StringIO()
                with (
                    mock.patch.object(tapl_cli.updater, "check_for_update", side_effect=error) as check,
                    mock.patch.object(tapl_cli.updater, "update_installation") as update,
                    mock.patch.object(tapl_cli.tapl_install, "auto_install_if_needed") as auto_install,
                    contextlib.redirect_stdout(stdout),
                    contextlib.redirect_stderr(stderr),
                    warnings.catch_warnings(),
                ):
                    warnings.simplefilter("ignore", ResourceWarning)
                    exit_code = tapl_cli.main(argv)
                self.assertEqual(exit_code, 1)
                check.assert_called_once_with()
                update.assert_not_called()
                auto_install.assert_not_called()
                if output == "json":
                    self.assertEqual(
                        json.loads(stdout.getvalue()),
                        {
                            "ok": False,
                            "error": {
                                "code": "unsupported_installation",
                                "message": "taplctl is not running from a valid curl-sh installation",
                            },
                        },
                    )
                    self.assertEqual(stderr.getvalue(), "")
                elif output == "agent":
                    self.assertIn("<tapl_output>", stdout.getvalue())
                    self.assertIn("<error>", stdout.getvalue())
                    self.assertIn("<code>unsupported_installation</code>", stdout.getvalue())
                    self.assertIn(
                        "<message>taplctl is not running from a valid curl-sh installation</message>",
                        stdout.getvalue(),
                    )
                    self.assertEqual(stderr.getvalue(), "")
                else:
                    self.assertEqual(stdout.getvalue(), "")
                    self.assertIn("brew upgrade taplctl", stderr.getvalue())
                    self.assertIn("brew migrate taplctl-semantic", stderr.getvalue())
                    self.assertNotIn("brew upgrade taplctl-semantic", stderr.getvalue())

    def test_update_cli_json_and_agent_outputs_keep_tokenized_urls_redacted(self) -> None:
        payload = {
            "ok": True,
            "action": "check",
            "status": "update-available",
            "update_available": True,
            "current_version": "1.0.0",
            "latest_version": "1.1.0",
            "manifest_url": "https://updates.example.test/releases/manifest.json",
            "wheel_url": "https://cdn.example.test/artifacts/taplctl-1.1.0.whl",
        }
        error = tapl_updater.UpdateError(
            "could not download update data",
            code="download_failed",
            details={"url": "https://cdn.example.test/artifacts/taplctl-1.1.0.whl"},
        )
        secrets = (
            "alice",
            "p4ssword",
            "access_token",
            "qsecret",
            "fragsecret",
            "bob",
            "wpass",
            "wsecret",
            "wfrag",
        )
        for mode in ("--json", "--agent"):
            with self.subTest(mode=mode):
                rendered_parts: list[str] = []
                for result in (payload, error):
                    stdout = io.StringIO()
                    stderr = io.StringIO()
                    patch_kwargs = (
                        {"return_value": result}
                        if isinstance(result, dict)
                        else {"side_effect": result}
                    )
                    with (
                        mock.patch.object(
                            tapl_cli.updater,
                            "check_for_update",
                            **patch_kwargs,
                        ),
                        mock.patch.object(tapl_cli.tapl_install, "auto_install_if_needed"),
                        contextlib.redirect_stdout(stdout),
                        contextlib.redirect_stderr(stderr),
                    ):
                        exit_code = tapl_cli.main(["update", "--check", mode])
                    self.assertEqual(exit_code, 0 if isinstance(result, dict) else 1)
                    rendered_parts.extend((stdout.getvalue(), stderr.getvalue()))

                combined = "".join(rendered_parts)
                self.assertIn(
                    "https://updates.example.test/releases/manifest.json",
                    combined,
                )
                self.assertIn(
                    "https://cdn.example.test/artifacts/taplctl-1.1.0.whl",
                    combined,
                )
                self.assertIn("download_failed", combined)
                for secret in secrets:
                    self.assertNotIn(secret, combined)


if __name__ == "__main__":
    unittest.main()
