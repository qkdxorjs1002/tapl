"""Selected behavior reaches workflow entry and bounded lifecycle reminders."""
from __future__ import annotations

import asyncio

from mcp import Client
import pytest

from taplctl import behavior, clients, config, context, db, hooks, mcp_server, prompt
from taplctl.application import WorkflowApplication


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / ".git").mkdir()
    db.initialize_workspace(tmp_path)
    return tmp_path


def select(root, profile):
    (root / ".tapl/config.toml").write_text(f'[behavior]\nprofile="{profile}"\n')


@pytest.mark.parametrize("host", ["codex", "claude-code"])
@pytest.mark.parametrize("profile", behavior.PROFILES)
def test_native_mcp_delivers_selected_policy_and_retains_bundle(workspace, host, profile):
    select(workspace, profile)

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace, client=host)) as client:
            args = {"session_id": "claude-code:behavior-delivery" if host == "claude-code" else "behavior-delivery"}
            full = (await client.call_tool("tapl_get_next", args)).structured_content
            assert full["config"]["behavior"] == {"profile": profile}
            with clients.client_scope(host):
                base = prompt.mcp_server_instructions()
            if profile == "off":
                assert full["workflow_policy"] == base
            else:
                assert full["workflow_policy"].startswith(base + "\n\n")
                assert full["workflow_policy"].count(f"# TAPL behavior profile: {profile}") == 1
                assert behavior.profile_text(profile).strip() in full["workflow_policy"]
            assert "TAPL behavior profile:" not in full["subagent_guidance"]
            retained = (await client.call_tool("tapl_get_next", {
                **args, "known_policy_revision": full["policy_revision"],
            })).structured_content
            assert retained["policy_unchanged"]
            assert not {"workflow_policy", "subagent_guidance", "config"} & retained.keys()
            assert retained["state_summary"] == full["state_summary"]
            fresh = (await client.call_tool("tapl_get_next", args)).structured_content
            assert fresh["workflow_policy"] == full["workflow_policy"]
    asyncio.run(exercise())


def test_default_and_live_selection_changes_reload_native_policy(workspace):
    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace)) as client:
            previous = (await client.call_tool("tapl_get_next", {})).structured_content
            assert previous["config"]["behavior"] == {"profile": "combined"}
            assert behavior.profile_text("combined").strip() in previous["workflow_policy"]
            for profile in ("codex61", "claude-code", "off", "combined"):
                select(workspace, profile)
                current = (await client.call_tool("tapl_get_next", {
                    "known_policy_revision": previous["policy_revision"],
                })).structured_content
                assert not current["policy_unchanged"]
                assert current["policy_revision"] != previous["policy_revision"]
                assert current["config"]["behavior"] == {"profile": profile}
                assert ("# TAPL behavior profile:" in current["workflow_policy"]) == (profile != "off")
                previous = current
    asyncio.run(exercise())


def test_profile_text_and_version_changes_invalidate_retained_policy(workspace, monkeypatch):
    app = WorkflowApplication(workspace)
    first = app.get_next()
    read_text = behavior.profile_text
    monkeypatch.setattr(behavior, "profile_text", lambda profile: read_text(profile) + "\nUpdated instruction evidence.")
    changed = app.get_next(known_policy_revision=first["policy_revision"])
    assert not changed["policy_unchanged"]
    assert changed["policy_revision"] != first["policy_revision"]
    assert "Updated instruction evidence." in changed["workflow_policy"]
    monkeypatch.setattr(behavior, "PROFILE_VERSION", "next")
    version = app.get_next(known_policy_revision=changed["policy_revision"])
    assert not version["policy_unchanged"]
    assert version["policy_revision"] != changed["policy_revision"]
    assert version["workflow_policy"] == changed["workflow_policy"]


@pytest.mark.parametrize("profile", behavior.PROFILES)
def test_custom_policy_is_preserved_as_base_in_native_mcp(workspace, profile):
    select(workspace, profile)
    custom = "  Custom host workflow.\nKeep this exact whitespace.\n"

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace, instructions=custom)) as client:
            result = (await client.call_tool("tapl_get_next", {})).structured_content
            expected = custom + "\n\n" + behavior.instructions(profile) if profile != "off" else custom
            assert result["workflow_policy"] == expected
    asyncio.run(exercise())


@pytest.mark.parametrize("host", ["codex", "claude-code"])
@pytest.mark.parametrize("profile", behavior.PROFILES)
def test_prompt_hook_delivers_short_current_selection_and_manual_context(workspace, host, profile):
    select(workspace, profile)
    settings = config.load(start=workspace)
    owner = "claude-code:behavior-hook" if host == "claude-code" else "behavior-hook"
    app = WorkflowApplication(workspace, session_id=owner)
    with app._connection() as conn:
        result = hooks.handle_event(
            conn, event="UserPromptSubmit", mode="observe", tool=None,
            payload={"session_id": "behavior-hook", "prompt": "Continue the requested work"},
            tapl_settings=settings, client=host,
        )
        with clients.client_scope(host):
            manual = context.format_context(context.build_context(conn, event="Manual", settings=settings))
    reminder = behavior.hook_guidance(profile)
    assert len(reminder.split()) < 140
    assert reminder in result["message"] and reminder in manual
    assert behavior.profile_info(profile)["revision"] in result["message"]
    assert "supersedes earlier TAPL behavior-profile additions only" in result["message"]
    assert "without `known_policy_revision`" in result["message"]
    if profile == "off":
        assert "Additional behavior instructions are disabled" in result["message"]
    else:
        assert behavior.profile_text(profile).strip() not in result["message"]
        assert "# TAPL behavior profile:" not in result["message"]


@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_helper_hook_preserves_parent_boundary_without_behavior_expansion(workspace, host):
    owner = "claude-code:parent" if host == "claude-code" else "parent"
    app = WorkflowApplication(workspace, session_id=owner)
    with app._connection() as conn:
        result = hooks.handle_event(
            conn, event="UserPromptSubmit", mode="observe", tool=None,
            payload={"session_id": "parent", "agent_id": "helper", "prompt": "Inspect only"},
            tapl_settings=config.load(start=workspace), client=host,
        )
        assert db.active_run(conn) is None
    assert "The parent owns run creation, workflow changes, approval, completion, and archival" in result["message"]
    assert "TAPL behavior profile:" not in result["message"]
    assert result["context"]["workflow_guidance"] == result["context"]["next_actions"] == []


@pytest.mark.parametrize("host,event,payload", [
    ("codex", "PostCompact", {}),
    ("codex", "SessionStart", {"source": "compact"}),
    ("claude-code", "SessionStart", {"source": "compact"}),
])
def test_compaction_invalidates_full_policy_and_delivers_reload_only(workspace, host, event, payload):
    owner = "claude-code:behavior-compact" if host == "claude-code" else "behavior-compact"
    app = WorkflowApplication(workspace, session_id=owner)
    with clients.client_scope(host):
        before = app.get_next()
        with app._connection() as conn:
            result = hooks.handle_event(
                conn, event=event, mode="observe", tool=None,
                payload={"session_id": "behavior-compact", **payload},
                tapl_settings=config.load(start=workspace), client=host,
            )
        after = app.get_next(known_policy_revision=before["policy_revision"])
    assert "without `known_policy_revision`" in result["message"]
    assert behavior.profile_text("combined").strip() not in result["message"]
    assert "TAPL behavior profile:" not in result["message"]
    assert not after["policy_unchanged"]
    assert after["policy_revision"] != before["policy_revision"]
    assert after["workflow_policy"] == before["workflow_policy"]


def test_viewer_and_transport_do_not_receive_behavior_additions(workspace, monkeypatch):
    original = mcp_server.MCPServer
    captured = []

    def capture(*args, **kwargs):
        captured.append(kwargs["instructions"])
        return original(*args, **kwargs)

    monkeypatch.setattr(mcp_server, "MCPServer", capture)
    mcp_server.create_server(workspace_root=workspace)
    viewer = mcp_server.create_server(workspace_root=workspace, viewer_mode=True)
    assert all("behavior profile" not in instructions for instructions in captured)

    async def exercise():
        async with Client(viewer) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert "tapl_get_next" not in names
    asyncio.run(exercise())
