"""Check the host policy as delivered through hooks and native MCP."""
from __future__ import annotations

import asyncio

from mcp import Client
import pytest

from taplctl import clients, config, db, hooks, mcp_server, prompt, record_fields


@pytest.mark.parametrize("host", ["codex", "claude-code"])
@pytest.mark.parametrize("setup", ["pending", "enabled", "disabled"])
def test_host_delivery_uses_current_policy_and_short_reminder(tmp_path, host, setup):
    (tmp_path / ".git").mkdir()
    workspace = db.initialize_workspace(tmp_path)
    claude = host == "claude-code"
    table = "clients.claude-code.subagents" if claude else "subagents"
    model = 'sonnet=[]' if claude else 'fixture=["high"]'
    (tmp_path / ".tapl/config.toml").write_text(
        f"[{table}]\nsetup_complete={str(setup != 'pending').lower()}\n"
        f"enabled={str(setup != 'disabled').lower()}\n[{table}.models]\n{model}\n"
    )
    with clients.client_scope(host):
        owner = clients.session_key("owner")
        settings = config.load(start=tmp_path)
        with db.connect(workspace["db"], session_id=owner) as conn:
            hook = hooks.handle_event(
                conn, event="UserPromptSubmit", mode="observe", tool=None,
                payload={"session_id": "owner", "prompt": "Inspect this change"},
                tapl_settings=settings, client=host,
            )["message"]
        assert owner in hook
        assert len(hook) < 930
        assert "needing no tools, just answer" in hook
        assert "before any lookup" in hook
        assert "without `known_policy_revision`" in hook
        assert "Require execution approval" in hook
        assert "policy_refresh_required" in hook
        assert ("Wait for the actual answer" in hook) == (setup == "pending")
        for full in (prompt.entry_guidance(), prompt.subagent_catalog_guidance(), prompt.subagent_setup_guidance()):
            assert full not in hook
        assert len(prompt.user_prompt_submit_guidance(subagents=settings.subagents)) < 500

    async def fetch():
        async with Client(mcp_server.create_server(workspace_root=tmp_path, client=host)) as client:
            return (await client.call_tool("tapl_get_next", {"session_id": owner})).structured_content

    payload = asyncio.run(fetch())
    assert payload["config"]["subagents"]["setup_complete"] == (setup != "pending")
    rendered = "\n".join([hook, payload["workflow_policy"], payload["subagent_guidance"]])
    assert "no-proactive-delegation" not in rendered
    assert "explicitly requests and authorizes" not in rendered
    assert "Host instructions and user constraints govern delegation" in rendered
    for surface in (hook, payload["subagent_guidance"]):
        assert ("load the tapl-subagents skill" in surface.lower()) == (not claude and setup == "enabled")
    if claude:
        assert "namespaced session_id for reads and writes" in hook
        assert "Read the complete tool response" in rendered
        for instruction in ("structuredContent", "fork_turns=", "legacy namespace", "omitted=legacy", "Code mode:"):
            assert instruction not in rendered
    else:
        assert "Read all structuredContent" in rendered
        assert "omitted=legacy" in rendered
    if setup == "enabled":
        if claude:
            assert "Delegate only when the host permits it" in hook
        assert ("a self-contained Agent prompt" if claude else "`fork_turns=none`") in payload["subagent_guidance"]
        assert "catalog_complete=true" in payload["subagent_guidance"]
    elif setup == "pending":
        assert "user_confirmed=true" in payload["subagent_guidance"]
    else:
        assert "delegation is disabled" in payload["subagent_guidance"]


def test_custom_values_are_never_rewritten_as_host_instructions():
    value = "Use `fork_turns=none`. Read full structuredContent. This UserPromptSubmit developer context"
    with clients.client_scope("claude-code"):
        assert prompt.render("$custom", custom=value) == value
        assert prompt.workflow_policy(value, behavior_profiles=()) == value


@pytest.mark.parametrize("record", ["task", "plan"])
def test_record_schema_reexport_keeps_storage_labels_and_order(record):
    assert prompt.markdown_body_fields is record_fields.markdown_body_fields
    assert prompt.FIELD_SPECS is record_fields.FIELD_SPECS
    assert record_fields.markdown_body_fields(record) == db.markdown_body_fields(record)
