"""Selected behavior reaches workflow entry and bounded lifecycle reminders."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from mcp import Client
import pytest

from taplctl import (
    behavior, behavior_runtime, clients, config, config_editor, context, custom_behavior, db, hooks, mcp_server, prompt,
)
from taplctl.application import WorkflowApplication


SELECTIONS = ((), *(tuple([profile]) for profile in behavior.PROFILE_IDS),
              ("completion", "verification"), behavior.DEFAULT_PROFILES)


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / ".git").mkdir()
    db.initialize_workspace(tmp_path)
    return tmp_path


def select(root, profiles, delivery="adaptive"):
    value = config_editor._render_value(list(profiles))
    (root / ".tapl/config.toml").write_text(f'[behavior]\nprofiles = {value}\ndelivery = "{delivery}"\n')


def assert_delta(previous, current, delta):
    assert delta["previous_revision"] == previous.revision
    assert delta["revision"] == current.revision
    assert delta["expanded"] == list(current.expanded)
    retained = dict(previous.modules)
    for name in delta.get("removed", []):
        retained.pop(name)
    retained.update(delta["modules"])
    assert retained == dict(current.modules)
    assert delta.get("pair_rules", previous.pair_rules) == current.pair_rules


@pytest.mark.parametrize("host", ["codex", "claude-code"])
@pytest.mark.parametrize("profiles", SELECTIONS)
@pytest.mark.parametrize("delivery", behavior.DELIVERIES)
def test_native_mcp_delivers_selected_policy_and_retains_bundle(workspace, host, profiles, delivery):
    select(workspace, profiles, delivery)
    expected = behavior.normalize_profiles(profiles)

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace, client=host)) as client:
            args = {"session_id": "claude-code:behavior-delivery" if host == "claude-code" else "behavior-delivery"}
            full = (await client.call_tool("tapl_get_next", args)).structured_content
            snapshot = behavior.compose(expected, delivery=delivery)
            assert full["config"]["behavior"] == {
                "profiles": list(expected), "delivery": delivery, "revision": snapshot.revision,
                "versions": snapshot.versions, "expanded": list(snapshot.expanded),
            }
            with clients.client_scope(host):
                base = prompt.mcp_server_instructions()
                addition = snapshot.text
            assert full["workflow_policy"] == (base + "\n\n" + addition if expected else base)
            for profile in snapshot.expanded:
                assert behavior.profile_text(profile).strip() in full["workflow_policy"]
            assert "TAPL behavior profile" not in full["subagent_guidance"]
            assert "catalog" not in full["config"]["behavior"]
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
            assert previous["config"]["behavior"]["profiles"] == list(behavior.DEFAULT_PROFILES)
            for name in ("recovery", "monitoring", "ouroboros"):
                assert behavior._resource_text(f"{name}.short").strip() not in previous["workflow_policy"]
                assert behavior.profile_text(name).strip() not in previous["workflow_policy"]
            for profiles in (("completion",), ("clarification", "verification"), (), behavior.DEFAULT_PROFILES):
                select(workspace, profiles)
                current = (await client.call_tool("tapl_get_next", {
                    "known_policy_revision": previous["policy_revision"],
                })).structured_content
                assert not current["policy_unchanged"]
                assert current["policy_revision"] != previous["policy_revision"]
                assert current["config"]["behavior"]["profiles"] == list(behavior.normalize_profiles(profiles))
                previous = current
    asyncio.run(exercise())


def test_legacy_config_delivers_nine_profiles_without_ouroboros(workspace):
    (workspace / ".tapl/config.toml").write_text('[behavior]\nprofile = "combined"\n')
    result = WorkflowApplication(workspace).get_next()
    assert result["config"]["behavior"]["profiles"] == list(behavior.legacy_profiles("combined"))
    assert behavior.profile_text("completion").strip() in result["workflow_policy"]
    assert behavior.profile_text("ouroboros").strip() not in result["workflow_policy"]


def test_selected_profile_text_and_version_changes_invalidate_retained_policy(workspace, monkeypatch):
    select(workspace, ("verification",))
    app = WorkflowApplication(workspace)
    first = app.get_next()
    read_text = behavior._resource_text
    monkeypatch.setattr(behavior, "_resource_text", lambda name: read_text(name) + (
        "\nUpdated instruction evidence." if name == "verification.short" else ""))
    changed = app.get_next(known_policy_revision=first["policy_revision"])
    assert not changed["policy_unchanged"]
    assert changed["policy_revision"] != first["policy_revision"]
    assert "Updated instruction evidence." in changed["workflow_policy"]
    monkeypatch.setattr(behavior, "PROFILE_VERSION", "next")
    version = app.get_next(known_policy_revision=changed["policy_revision"])
    assert not version["policy_unchanged"]
    assert version["policy_revision"] != changed["policy_revision"]
    assert version["workflow_policy"] == changed["workflow_policy"]


def test_unselected_text_and_input_order_do_not_invalidate_retained_policy(workspace, monkeypatch):
    select(workspace, ("verification", "completion"))
    app = WorkflowApplication(workspace)
    first = app.get_next()
    read_text = behavior.profile_text
    monkeypatch.setattr(behavior, "profile_text", lambda profile: read_text(profile) + (
        "\nUnselected instruction changed." if profile == "ouroboros" else ""))
    select(workspace, ("completion", "verification"))
    retained = app.get_next(known_policy_revision=first["policy_revision"])
    assert retained["policy_unchanged"]
    assert retained["policy_revision"] == first["policy_revision"]


@pytest.mark.parametrize("profiles", ((), ("completion",), behavior.DEFAULT_PROFILES))
def test_custom_policy_is_preserved_as_base_in_native_mcp(workspace, profiles):
    select(workspace, profiles)
    custom = "  Custom host workflow.\nKeep this exact whitespace.\n"

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace, instructions=custom)) as client:
            result = (await client.call_tool("tapl_get_next", {})).structured_content
            expected = custom + "\n\n" + behavior.compose(profiles).text if profiles else custom
            assert result["workflow_policy"] == expected
    asyncio.run(exercise())


@pytest.mark.parametrize("host", ["codex", "claude-code"])
@pytest.mark.parametrize("profiles", ((), ("completion", "verification"), behavior.DEFAULT_PROFILES))
def test_prompt_hook_delivers_short_current_selection_and_manual_context(workspace, host, profiles):
    select(workspace, profiles)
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
    reminder = behavior.compose(profiles).guidance
    assert len(reminder.split()) < 180
    # A fresh, tool-free turn only needs the bootstrap rule. Structured reads
    # and the next concrete workflow still carry the exact current revision.
    assert reminder not in result["message"] and reminder in manual
    assert reminder in result["context"]["workflow_guidance"]
    with clients.client_scope(host):
        entry = app.get_next()
    assert entry["config"]["behavior"]["revision"] == behavior.compose(profiles).revision
    assert "supersedes earlier TAPL behavior-profile additions only" in manual
    assert "without `known_policy_revision`" in result["message"]
    if not profiles:
        assert "Additional behavior instructions are disabled" in manual
    else:
        for profile in profiles:
            assert behavior.profile_text(profile).strip() not in result["message"]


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
    assert "TAPL behavior profile" not in result["message"]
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
    assert behavior.compose().text.strip() not in result["message"]
    assert "TAPL behavior profile" not in result["message"]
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

@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_trusted_profiles_follow_live_content_without_hook_or_metadata_leaks(workspace, monkeypatch, host):
    monkeypatch.chdir(workspace)
    select(workspace, behavior.PROFILE_IDS)
    personal = Path.home() / ".tapl/behavior.toml"
    personal.parent.mkdir(mode=0o700, exist_ok=True)
    personal.write_text('active="a"\n[profiles.a]\nmodules=["completion","monitoring"]\ninstructions="personal_note"')
    repo = workspace / ".tapl/behavior.toml"
    repo.write_text('active="b"\n[profiles.b]\nmodules=["monitoring","initiative"]\ninstructions="repo_note"')
    owner = "claude-code:local" if host == "claude-code" else "local"
    app = WorkflowApplication(workspace, session_id=owner)

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace, client=host)) as client:
            async def fetch(previous="", *, cached=False):
                result = await client.call_tool("tapl_get_next", {"session_id": owner, "known_policy_revision": previous})
                assert not result.is_error
                entry = result.structured_content
                assert entry["policy_unchanged"] is cached
                if cached:
                    assert "workflow_policy" not in entry
                    return
                metadata = entry["config"]["behavior"]
                with app._connection() as conn:
                    packet = hooks.handle_event(
                        conn, event="UserPromptSubmit", mode="observe", tool=None,
                        payload={"session_id": "local", "prompt": "Continue"},
                        tapl_settings=app._settings(), client=host,
                    )
                assert metadata["revision"] in packet["message"]
                policy = entry.pop("workflow_policy")
                for raw in ("personal_note", "repo_note"):
                    assert raw not in json.dumps([packet, entry, app.get_status(full=True)])
                return entry["policy_revision"], policy, metadata

            # Bind the same RUN before comparing the first hook and MCP snapshots.
            app.summarize_run("Inspect", work_type="analysis", workflow_mode="standard")
            first, policy, info = await fetch()
            assert info["custom"] == {"personal": "active", "repository": "unapproved"}
            assert info["profiles"] == ["completion", "monitoring"]
            assert "personal_note" in policy and "repo_note" not in policy
            repo.write_text(repo.read_text() + "\n# still pending")
            await fetch(first, cached=True)
            custom_behavior.approve(custom_behavior.review(workspace))
            approved, policy, info = await fetch(first)
            assert info["profiles"] == ["monitoring"] and info["custom"]["repository"] == "approved"
            assert policy.count("personal_note") == policy.count("repo_note") == 1
            repo.write_text(repo.read_text().replace("repo_note", "new_repo_note"))
            changed, policy, info = await fetch(approved)
            assert changed == first and "repo_note" not in policy
            custom_behavior.approve(custom_behavior.review(workspace))
            accepted, policy, _ = await fetch(changed)
            assert accepted != approved and "new_repo_note" in policy
            custom_behavior.revoke(workspace)
            revoked, policy, _ = await fetch(accepted)
            assert revoked == first and "repo_note" not in policy
            select(workspace, ())
            _, policy, info = await fetch(revoked)
            assert "personal_note" not in policy and "TAPL behavior profiles" not in policy
            assert info["profiles"] == [] and "custom" not in info

    asyncio.run(exercise())


@pytest.mark.parametrize("delivery,profiles,refresh", [
    ("adaptive", behavior.DEFAULT_PROFILES, False),
    ("adaptive", behavior.PROFILE_IDS, True),
    ("adaptive", ("monitoring",), False),
    ("full", behavior.DEFAULT_PROFILES, False),
    ("adaptive", (), False),
])
def test_same_mode_work_type_transition_refreshes_only_changed_variants(workspace, delivery, profiles, refresh):
    select(workspace, profiles, delivery)
    app = WorkflowApplication(workspace)
    app.summarize_run("Analyze", work_type="analysis")
    before = app.get_next()
    update = app.summarize_run("Plan", work_type="planning")
    assert "policy_refresh_required" not in update
    assert bool(update.get("behavior_update")) == refresh
    after = app.get_next(known_policy_revision=before["policy_revision"])
    assert after["policy_unchanged"] is not refresh
    if refresh:
        assert after["config"]["behavior"]["expanded"] == []
        delta = update["behavior_update"]
        assert delta["previous_revision"] == before["config"]["behavior"]["revision"]
        assert delta["revision"] == after["config"]["behavior"]["revision"]
        assert delta["expanded"] == after["config"]["behavior"]["expanded"]
        assert set(delta["modules"]) == {"exploration"}
        assert all(body in after["workflow_policy"] for body in delta["modules"].values())
    assert "policy_refresh_required" not in app.summarize_run("Same type", work_type="planning")


def test_split_then_same_mode_queue_activation_reloads_selected_variants(workspace):
    app = WorkflowApplication(workspace)
    select(workspace, behavior.PROFILE_IDS)
    app.summarize_run("Split", work_type="mixed")
    update = app.split_run([
        {"key": "first", "summary": "Investigate", "work_type": "investigation", "workflow_mode": "standard"},
        {"key": "next", "summary": "Plan", "work_type": "planning", "workflow_mode": "standard"},
    ])
    assert update["behavior_update"]["expanded"] == ["exploration"]
    before = app.get_next()
    assert before["config"]["behavior"]["expanded"] == ["exploration"]
    with (workspace / ".tapl/config.toml").open("a") as target:
        target.write("[recall]\nenabled=false\n")
    first_id = update["active_run"]["id"]
    app.finish_run("Done", expected_run_id=first_id)
    archived = app.finish_archive("first", expected_run_id=first_id)
    assert archived["policy_refresh_required"]
    assert app.get_next()["config"]["behavior"]["expanded"] == []

@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_type_change_receipt_replaces_modules_only_and_preserves_private_instructions(workspace, host):
    select(workspace, behavior.PROFILE_IDS)
    personal = Path.home() / ".tapl/behavior.toml"
    personal.parent.mkdir(mode=0o700, exist_ok=True)
    personal.write_text('active="daily"\n[profiles.daily]\ninstructions="private_only_in_full_entry"')
    owner = "claude-code:mode" if host == "claude-code" else "mode"

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace, client=host)) as client:
            async def call(tool, **kwargs):
                result = await client.call_tool(tool, {"session_id": owner, **kwargs})
                assert not result.is_error
                return result.structured_content
            await call("tapl_summarize_run", summary="Initial", work_type="mixed", workflow_mode="standard")
            before = await call("tapl_get_next")
            receipt = await call("tapl_summarize_run", summary="Now plan", work_type="planning", workflow_mode="standard")
            assert "private_only_in_full_entry" not in json.dumps(receipt)
            assert "policy_refresh_required" not in receipt
            delta = receipt["behavior_update"]
            after = await call("tapl_get_next", known_policy_revision=before["policy_revision"])
            assert delta["previous_revision"] == before["config"]["behavior"]["revision"]
            assert delta["revision"] == after["config"]["behavior"]["revision"]
            assert "without known_policy_revision" in delta["guidance"]
            modules = dict(behavior.compose(behavior.PROFILE_IDS).modules)
            modules.update(delta["modules"])
            assert modules == dict(behavior.compose(behavior.PROFILE_IDS, work_type="planning").modules)
            assert "private_only_in_full_entry" in after["workflow_policy"]
            assert len(json.dumps(receipt)) < len(json.dumps(after)) // 2
            strict = await call("tapl_summarize_run", summary="Strict", work_type="analysis", workflow_mode="strict")
            assert strict["policy_refresh_required"] and "behavior_update" not in strict
    asyncio.run(exercise())

@pytest.mark.parametrize("kind", ["answer", "analysis", "investigation", "planning", "implementation", "mixed"])
@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
def test_adaptive_entry_including_classification_and_refresh_is_smaller(tmp_path, mode, kind):
    def measure(delivery):
        root = tmp_path / delivery
        db.initialize_workspace(root)
        select(root, behavior.DEFAULT_PROFILES, delivery)
        with (root / ".tapl/config.toml").open("a") as handle:
            handle.write("[recall]\nenabled=false\n[subagents]\nsetup_complete=true\nenabled=false\n")
        app = WorkflowApplication(root, session_id="owner")
        with app._connection() as conn:
            db.ensure_active_run(conn)
        first = app.get_next()
        receipt = app.summarize_run("Classify", workflow_mode=mode, work_type=kind)
        responses = [first, receipt]
        if receipt.get("policy_refresh_required"):
            responses.append(app.get_next())
        return len(json.dumps(responses, ensure_ascii=False, separators=(",", ":")))

    assert measure("adaptive") < measure("full")


@pytest.mark.parametrize("host", ["codex", "claude-code"])
def test_classification_delta_reconstructs_policy_and_does_not_copy_preferences(workspace, host):
    private = Path.home() / ".tapl/behavior.toml"
    private.parent.mkdir(mode=0o700, exist_ok=True)
    private.write_text('active="daily"\n[profiles.daily]\ninstructions="only_in_full_policy"')
    owner = "claude-code:retained" if host == "claude-code" else "retained"

    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace, client=host)) as client:
            async def call(tool, **args):
                r = await client.call_tool("tapl_" + tool, {"session_id": owner, **args})
                assert not r.is_error, r.content
                return r.structured_content

            previous = await call("get_next")
            assert "only_in_full_policy" in previous["workflow_policy"]
            instructions = ("only_in_full_policy",)
            composition = behavior.compose(custom_instructions=instructions)
            for mode, kind in [("fast", "answer"), ("standard", "analysis"), ("strict", "implementation"),
                               ("strict", "planning"), ("strict", "implementation")]:
                receipt = await call("summarize_run", summary="Inspect", work_type=kind, workflow_mode=mode,
                                     known_policy_revision=previous["policy_revision"])
                assert "policy_refresh_required" not in receipt
                assert "only_in_full_policy" not in json.dumps(receipt)
                assert not any(r["name"].startswith("refresh-") for r in receipt["recommendations"])
                patch = receipt["policy_update"]
                assert patch["previous_revision"] == previous["policy_revision"]
                lines = previous["workflow_policy"].split("\n")
                for edit in reversed(patch["rules"]):
                    lines[edit["start"]:edit["stop"]] = edit["lines"]
                text = "\n".join(lines)
                current = behavior.compose(work_type=kind, workflow_mode=mode, custom_instructions=instructions)
                if current != composition:
                    delta = receipt["behavior_update"]
                    assert_delta(composition, current, delta)
                    text = text.replace(composition.text, current.text, 1)
                else:
                    assert "behavior_update" not in receipt
                composition = current
                fresh = await call("get_next")
                assert fresh["policy_revision"] == receipt["policy_revision"]
                assert fresh["workflow_policy"] == text
                assert fresh["authoring_policy"] == receipt["authoring_policy"]
                assert fresh["config"]["behavior"]["revision"] == current.revision
                assert fresh["subagent_guidance"] == previous["subagent_guidance"]
                assert len(json.dumps(receipt)) < len(json.dumps(fresh))
                previous = fresh

    asyncio.run(exercise())


@pytest.mark.parametrize("cause", ["owner", "compaction", "config", "unknown"])
def test_unverified_classification_requires_full_refresh(workspace, cause):
    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace)) as client:
            entry = (await client.call_tool("tapl_get_next", {"session_id": "one"})).structured_content
            if cause == "compaction":
                with db.connect(db.default_db_path(workspace), session_id="one") as conn:
                    db.record_event(conn, event_type="PostCompact")
            if cause == "config":
                select(workspace, ("monitoring",))
            receipt = (await client.call_tool("tapl_summarize_run", {
                "session_id": "two" if cause == "owner" else "one",
                "known_policy_revision": "invalid" if cause == "unknown" else entry["policy_revision"],
                "summary": "Explain", "work_type": "answer", "workflow_mode": "fast",
            })).structured_content
            assert receipt["policy_refresh_required"]
            assert receipt["recommendations"][0]["tool"] == "tapl_get_next"
            assert not {"policy_update", "behavior_update", "policy_revision"} & receipt.keys()

    asyncio.run(exercise())


def test_temporary_detail_tracks_draft_and_current_task_across_sessions(workspace):
    async def exercise():
        async with Client(mcp_server.create_server(workspace_root=workspace)) as client:
            async def call(tool, **args):
                response = await client.call_tool("tapl_" + tool, {"session_id": "reader", **args})
                assert not response.is_error, response.content
                return response.structured_content

            await call("summarize_run", summary="Review", work_type="investigation", workflow_mode="strict")
            base = await call("get_next")
            draft = await call("apply_plan", title="Review", status="Draft", objective="Compare outcomes")
            assert set(draft["behavior_update"]["modules"]) == {"ouroboros"}
            plan = await call("apply_plan", status="Finalized")
            assert plan["behavior_update"]["removed"] == ["ouroboros"]
            assert plan["behavior_update"]["modules"] == {}
            assert plan["behavior_update"]["revision"] == base["config"]["behavior"]["revision"]
            created = await call("create_task", task_id="TASK-001", title="Monitor", spec_id="PLAN-001",
                                 goal="Check", action="Wait", verification="Observe",
                                 custom_fields={"Behavior Signals": ["monitoring", "external", "unexpected", {}]})
            assert "behavior_update" not in created
            await call("approve_execution", source="explicit_user", prompt="Run")
            started = await call("start_task", task_id="TASK-001")
            assert set(started["behavior_update"]["modules"]) == {"monitoring"}
            assert started["state_summary"]["behavior_signals"] == ["external", "monitoring"]
            assert (await call("get_next"))["config"]["behavior"]["revision"] == started["behavior_update"]["revision"]
            assert "monitoring" not in (await call("get_next", session_id="other"))["config"]["behavior"]["expanded"]
            blocked = await call("block_task", task_id="TASK-001", blocker="Offline", next_action="Retry later")
            assert blocked["behavior_update"]["expanded"] == ["verification", "recovery"]
            assert blocked["behavior_update"]["removed"] == ["monitoring"]
            assert (await call("get_next"))["config"]["behavior"]["revision"] == blocked["behavior_update"]["revision"]

    asyncio.run(exercise())


def test_signal_boundaries_and_recovery():
    task = {"status": "In Progress", "role": "verify", "custom_fields": {
        "Behavior Signals": ["comparison", "diagnosis", "monitoring", "external", "communication", "correction"],
    }}
    state = {"active_run": {"id": "one", "work_type": "investigation"}, "tasks": [task]}
    signals = behavior_runtime.run_context(state)["signals"]
    assert behavior.expanded_profiles(work_type="investigation", signals=signals) == (
        "intent-continuity", "clarification", "verification", "recovery", "monitoring",
    )
    assert behavior.expanded_profiles(("initiative",), signals=signals) == ()
    assert behavior.expanded_profiles(workflow_mode="fast", signals=signals) == ()
    assert behavior.expanded_profiles((), signals=signals) == ()
    assert behavior.compose(delivery="full", signals=signals) == behavior.compose(delivery="full")
    task["status"] = "Completed"
    assert "signals" not in behavior_runtime.run_context(state)


@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
def test_dormant_preferences_survive_activation_and_removal_without_known_revision(workspace, mode):
    profiles = ("recovery", "monitoring")
    select(workspace, profiles)
    personal = Path.home() / ".tapl/behavior.toml"
    personal.parent.mkdir(mode=0o700, exist_ok=True)
    personal.write_text('active="daily"\n[profiles.daily]\ninstructions="private_preference"')
    settings = config.load(start=workspace)
    base = {"workflow_mode": mode, "work_type": "implementation"}
    waiting = {**base, "signals": ("monitoring",)}
    diagnosing = {**base, "signals": ("diagnosis", "monitoring")}
    blocked = {**base, "signals": ("blocked",)}
    snapshots = [base, waiting, diagnosing, blocked, base]
    previous, _ = behavior_runtime.render(settings, base)
    assert previous.modules == () and not previous.pair_rules
    assert previous.text.count(behavior._common_text().strip()) == 1
    for before, after in zip(snapshots, snapshots[1:]):
        current, info = behavior_runtime.render(settings, after)
        assert info["profiles"] == list(profiles)
        assert tuple(info["versions"]) == profiles
        assert "private_preference" in current.text
        assert bool(current.pair_rules) == (after == diagnosing)
        assert len(current.modules) == (2 if after == diagnosing else int(after != base))
        if mode == "fast":
            assert not current.expanded
        delta = behavior_runtime.detail_update(settings, before, after)
        assert_delta(previous, current, delta)
        assert "private_preference" not in json.dumps(delta)
        assert "previous_revision" in delta["guidance"] and "without known_policy_revision" in delta["guidance"]
        previous = current


@pytest.mark.parametrize("mode", ["fast", "standard", "strict"])
def test_monitoring_requires_an_active_task_and_recovery_requires_diagnosis_or_blockage(mode):
    fields = {"Behavior Signals": ["monitoring", "external", "blocked", "unexpected"]}
    task = {"status": "Pending", "custom_fields": fields}
    state = {"active_run": {"id": "demo", "workflow_mode": mode, "work_type": "implementation"},
             "tasks": [task], "plans": [{"status": "Draft", "custom_fields": fields}]}

    def active():
        context = behavior_runtime.run_context(state)
        return set(dict(behavior.compose(workflow_mode=mode, signals=context.get("signals", ())).modules))

    baseline = {"intent-continuity", "clarification", "verification"}
    assert active() == (baseline | {"ouroboros"} if mode == "strict" else baseline)
    state["plans"].clear()
    task["status"] = "In Progress"
    assert active() == baseline | {"monitoring"}
    task["status"] = "Pending"
    assert active() == baseline
    task["status"] = "Blocked"
    state["task_counts"] = {"Blocked": 1}
    assert active() == baseline | {"recovery"}
    state["active_run"]["result_summary"] = "Done"
    assert active() == baseline
