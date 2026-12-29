from __future__ import annotations

import asyncio
from pathlib import Path

from mcp import Client
import pytest

from taplctl import behavior, config, db, mcp_server, prompt
from taplctl.application import WorkflowApplication, WorkflowApplicationError


@pytest.fixture(autouse=True)
def isolated_user_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Onboarding must never read or overwrite the developer's real preferences.
    monkeypatch.setattr(config, "user_config_path", lambda home=None: tmp_path / "user/.tapl/config.toml")


def fresh_workspace(tmp_path: Path) -> tuple[Path, WorkflowApplication]:
    root = tmp_path / "workspace"
    (root / ".git").mkdir(parents=True)
    db.initialize_workspace(root)
    return root, WorkflowApplication(root)


def test_saved_delegation_applies_across_sessions_until_disabled(tmp_path: Path) -> None:
    root, _ = fresh_workspace(tmp_path)
    first = WorkflowApplication(root, session_id="setup")
    models = {"fixture": ["medium", "high", "xhigh"]}
    saved = first.configure_subagents(
        user_confirmed=True, enabled=True, strategy="aggressive", models=models, available_models=models,
    )
    assert "Load the tapl-subagents skill" in saved["subagent_guidance"]
    path = Path(saved["path"])
    original = path.read_bytes()
    second = WorkflowApplication(root, session_id="another-conversation")
    entry = second.get_next()
    settings = entry["config"]["subagents"]
    assert settings["models"] == models
    assert settings["profiles"] and all(not p["candidates"] for p in settings["profiles"])
    assert "standing request to delegate" in entry["subagent_guidance"]
    assert not any(r["name"] == "configure-subagents" for r in entry["recommendations"])
    assert "tapl-subagents" in " ".join(second.get_context(event="UserPromptSubmit")["workflow_guidance"])
    assert not entry["state_summary"]["execution_approval"]["approved"]
    assert path.read_bytes() == original

    first.configure_subagents(
        user_confirmed=True, enabled=False, strategy="aggressive", models=models, available_models=models,
    )
    updated = second.get_next(known_policy_revision=entry["policy_revision"])
    assert not updated["policy_unchanged"]
    assert "tapl-subagents" not in updated["subagent_guidance"]
    assert "tapl-subagents" not in " ".join(second.get_context(event="UserPromptSubmit")["workflow_guidance"])
    assert "delegation is disabled" in updated["subagent_guidance"]


def test_first_use_requires_an_answer_and_does_not_create_a_config(tmp_path: Path) -> None:
    root, app = fresh_workspace(tmp_path)
    path = root / ".tapl/config.toml"
    next_action = app.get_next(catalog_complete=True, available_models={"future-runtime": ["careful"]})
    assert next_action["recommendations"][0]["name"] == "configure-subagents"
    reminder = next_action["recommendations"][0]["reason"]
    assert "ask only once" in reminder
    assert "Wait for the actual answer before saving" in reminder
    assert "Use root until enabled" in reminder
    assert "`preference` in concise English" in next_action["subagent_guidance"]
    assert "without inventing preferences" in next_action["subagent_guidance"]
    assert "catalog-only keep preserves existing text" in next_action["subagent_guidance"]
    assert "this and future conversations until disabled" in next_action["subagent_guidance"]
    assert not path.exists()
    session = app.get_context(event="SessionStart")
    assert "first concrete user request" in " ".join(session["workflow_guidance"])
    request = app.get_context(event="UserPromptSubmit")
    assert "Wait for the actual answer" in " ".join(request["workflow_guidance"])
    assert "rather than copy the user's reply verbatim" in next_action["subagent_guidance"]
    assert "SubAgent setup is pending" in " ".join(request["workflow_guidance"])
    with pytest.raises(WorkflowApplicationError, match="Ask the user"):
        app.configure_subagents(
            user_confirmed=False, enabled=True, strategy="balanced",
            models={"future-runtime": ["careful"]},
        )
    assert not path.exists()
    with pytest.raises(WorkflowApplicationError, match="completed, enabled setup"):
        app.dispatch_tasks(["TASK-001", "TASK-002"])


def test_model_catalog_changes_are_read_only_and_keep_acknowledges_them(tmp_path: Path) -> None:
    root, app = fresh_workspace(tmp_path)
    catalog = {"future-runtime": ["careful", "quick"], "small-runtime": ["quick"]}
    # Retain legacy non-English preference text during catalog-only keep.
    # Storage accepts existing text; the calling agent authors new summaries.
    selection = dict(
        user_confirmed=True, enabled=True, strategy="balanced",
        models={"future-runtime": ["careful"]}, preference="품질 우선", profiles=[],
    )
    saved = app.configure_subagents(**selection, available_models=catalog)
    assert saved["subagents"]["setup_complete"]
    assert saved["subagents"]["preference"] == "품질 우선"
    assert saved["subagents"]["profiles"] == []
    assert "품질 우선" not in saved["subagent_guidance"]
    assert "`subagents`" in saved["subagent_guidance"]
    path = root / ".tapl/config.toml"
    original = path.read_bytes()
    same = app.get_next(catalog_complete=True, available_models={"small-runtime": ["quick"], "future-runtime": ["quick", "careful"]})
    assert not same["model_changes"]["changed"]
    current = {"future-runtime": ["careful", "deep"], "new-runtime": ["quick"]}
    updated = app.get_next(catalog_complete=True, available_models=current)
    assert updated["model_changes"] == {
        "baseline_recorded": True, "changed": True, "comparison_status": "compared",
        "changes": [
            {"model": "future-runtime", "before": ["careful", "quick"], "after": ["careful", "deep"]},
            {"model": "new-runtime", "before": None, "after": ["quick"]},
            {"model": "small-runtime", "before": ["quick"], "after": None},
        ],
    }
    assert updated["recommendations"][0]["name"] == "review-subagent-models"
    assert path.read_bytes() == original
    app.configure_subagents(**selection, available_models=current)
    assert config.load(path).subagents.preference == "품질 우선"
    assert not app.get_next(catalog_complete=True, available_models=current)["model_changes"]["changed"]
    assert app.get_status()["config"]["subagents"]["models"] == selection["models"]
    assert config.load(path).subagents.profiles == ()
    # Ordinary preference writes and setup updates without a new catalog keep
    # the last confirmed baseline, even across process restarts.
    app.configure_subagents(**selection)
    restarted = WorkflowApplication(root)
    assert not restarted.get_next(catalog_complete=True, available_models=current)["model_changes"]["changed"]


def test_catalog_empty_and_missing_are_distinct(tmp_path: Path) -> None:
    _, app = fresh_workspace(tmp_path)
    catalog = {"future-runtime": ["careful"]}
    app.configure_subagents(
        user_confirmed=True, enabled=True, strategy="balanced", models=catalog,
        available_models=catalog,
    )
    assert "model_changes" not in app.get_next()
    empty = app.get_next(catalog_complete=True, available_models={})
    assert empty["model_changes"]["changes"] == [{"model": "future-runtime", "before": ["careful"], "after": None}]
    assert empty["model_changes"]["changed"]


def test_incomplete_observations_do_not_trigger_catalog_repair_or_change_prompts(tmp_path: Path) -> None:
    root, app = fresh_workspace(tmp_path)
    ordinary = {name: ["high"] for name in (
        "gpt-5.6-sol", "gpt-6-astra", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-daybreak-blue-latest",
    )}
    catalog = {**ordinary, "gpt-5.4": ["high"], "gpt-5.3-codex-spark": ["medium"]}
    app.configure_subagents(user_confirmed=True, enabled=True, strategy="balanced",
                           models={"gpt-6-astra": ["high"]}, available_models=catalog)
    path = root / ".tapl/config.toml"
    original = path.read_bytes()
    entry = app.get_next()
    assert "model_changes" not in entry
    for observation in (ordinary, {}, {"gpt-6-astra": ["low"]}, {"new-runtime": ["high"]}, catalog):
        result = app.get_next(available_models=observation, known_policy_revision=entry["policy_revision"])
        assert result["model_changes"] == {
            "baseline_recorded": True, "comparison_status": "incomplete", "changed": False,
            "changes": [],
        }
        assert result["recommendations"] == entry["recommendations"]
        assert result["state_summary"] == entry["state_summary"]
        assert result["policy_unchanged"]
        assert "without repeating get_next" in result["model_catalog_note"]
        assert path.read_bytes() == original
    # Explicitly verified absence is distinguishable from a partial observation.
    complete = app.get_next(available_models=ordinary, catalog_complete=True,
                            known_policy_revision=entry["policy_revision"])
    assert complete["model_changes"]["changes"] == [
        {"model": "gpt-5.3-codex-spark", "before": ["medium"], "after": None},
        {"model": "gpt-5.4", "before": ["high"], "after": None},
    ]
    assert complete["model_changes"]["comparison_status"] == "compared"
    assert not complete["policy_unchanged"]
    assert path.read_bytes() == original
    with pytest.raises(WorkflowApplicationError, match="requires an explicit available_models"):
        app.get_next(catalog_complete=True)


def test_new_selections_must_be_in_the_observed_catalog(tmp_path: Path) -> None:
    root, app = fresh_workspace(tmp_path)
    with pytest.raises(WorkflowApplicationError, match="current delegation-tool catalog"):
        app.configure_subagents(
            user_confirmed=True, enabled=True, strategy="balanced",
            models={"invented-model": ["high"]}, available_models={"actual-model": ["high"]},
        )
    assert not (root / ".tapl/config.toml").exists()


def test_disabled_choice_is_complete_and_legacy_allowlists_are_preserved(tmp_path: Path) -> None:
    root, app = fresh_workspace(tmp_path)
    app.configure_subagents(
        user_confirmed=True, enabled=False, strategy="conservative", models={},
        available_models={}, preference="Use the root agent only.", profiles=[],
    )
    assert app.get_status()["config"]["subagents"]["setup_complete"]
    assert not any(item["name"] in {"configure-subagents", "review-subagent-models"}
                   for item in app.get_next(catalog_complete=True, available_models={"new": ["high"]})["recommendations"])
    with pytest.raises(WorkflowApplicationError, match="completed, enabled setup"):
        app.dispatch_tasks(["TASK-001", "TASK-002"])
    path = root / ".tapl/config.toml"
    legacy = '[subagents.models]\n"legacy-choice" = ["high"]\n'
    path.write_text(legacy, encoding="utf-8")
    state = app.get_next(catalog_complete=True, available_models={"current-runtime": ["careful"]})
    assert state["config"]["subagents"]["setup_complete"]
    assert not state["model_changes"]["baseline_recorded"]
    assert not state["model_changes"]["changed"]
    assert state["model_changes"]["changes"] == []
    assert path.read_text(encoding="utf-8") == legacy


def test_setup_uses_effective_path_and_preserves_other_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, app = fresh_workspace(tmp_path)
    global_path = tmp_path / "user-config.toml"
    global_path.write_text('# keep this comment\n[search]\nmode = "bm25"\n', encoding="utf-8")
    monkeypatch.setattr(config, "user_config_path", lambda home=None: global_path)
    result = app.configure_subagents(
        user_confirmed=True, enabled=False, strategy="conservative", models={}, available_models={},
    )
    assert result["path"] == str(global_path)
    assert '# keep this comment\n[search]\nmode = "bm25"\n' in global_path.read_text(encoding="utf-8")
    assert not (root / ".tapl/config.toml").exists()
    local_path = root / ".tapl/config.toml"
    local_path.write_text('[search]\nmode = "word"\n', encoding="utf-8")
    assert app.get_next()["config"]["path"] == str(local_path)


def test_mcp_setup_and_catalog_refresh_take_effect_without_restarting(tmp_path: Path) -> None:
    root, app = fresh_workspace(tmp_path)
    # Mirror the fresh request created by the hook, before any plan or task exists.
    app.summarize_run(db.DEFAULT_REQUEST_SUMMARY)
    server = mcp_server.create_server(workspace_root=root)

    async def exercise() -> None:
        async with Client(server) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            setup = tools["tapl_configure_subagents"]
            preference_description = setup.input_schema["properties"]["preference"]["description"]
            assert "Concise English summary prepared by the calling agent" in preference_description
            assert "exact model IDs" in preference_description
            assert "without translating it" in setup.description
            before = await client.call_tool("tapl_get_next", {})
            setup_action = before.structured_content["recommendations"][0]
            assert setup_action["name"] == "configure-subagents"
            assert "tool" not in setup_action
            args = dict(
                user_confirmed=False, enabled=True, strategy="balanced",
                models={"runtime-a": ["high"]}, available_models={"runtime-a": ["high"]},
                preference="Prioritize quality. Use runtime-a.", profiles=[],
            )
            rejected = await client.call_tool("tapl_configure_subagents", args)
            assert rejected.is_error
            assert not (root / ".tapl/config.toml").exists()
            args["user_confirmed"] = True
            saved = await client.call_tool("tapl_configure_subagents", args)
            assert not saved.is_error
            assert saved.structured_content["operation"] == "subagents_configure"
            assert saved.structured_content["subagents"]["models"] == args["models"]
            assert saved.structured_content["subagents"]["profiles"] == []
            assert "`subagents`" in saved.structured_content["subagent_guidance"]
            assert "config.subagents" not in saved.structured_content["subagent_guidance"]
            assert "runtime-a" not in saved.structured_content["subagent_guidance"]
            assert saved.structured_content["subagents"]["available_models"] == args["available_models"]
            assert config.load(root / ".tapl/config.toml").subagents.preference == args["preference"]
            # Read-only helper policy becomes available in the same MCP session before
            # any plan, executable task, batch, or execution approval exists.
            helper_contract = prompt.subagent_exploration_guidance()
            assert helper_contract in saved.structured_content["subagent_guidance"]
            assert "standing request to delegate" in saved.structured_content["subagent_guidance"]
            before_reads = await client.call_tool("tapl_get_status", {})
            ready = await client.call_tool("tapl_get_next", {"available_models": args["available_models"], "catalog_complete": True})
            incomplete = await client.call_tool("tapl_get_next", {
                "available_models": {}, "known_policy_revision": ready.structured_content["policy_revision"],
            })
            assert incomplete.structured_content["model_changes"]["comparison_status"] == "incomplete"
            assert not incomplete.structured_content["model_changes"]["changed"]
            assert incomplete.structured_content["policy_unchanged"]
            assert incomplete.structured_content["recommendations"] == ready.structured_content["recommendations"]
            missing = await client.call_tool("tapl_get_next", {"catalog_complete": True})
            assert missing.is_error
            assert helper_contract in ready.structured_content["subagent_guidance"]
            assert "model/effort pairs in both the allowlist and the live delegation-tool catalog" in ready.structured_content["subagent_guidance"]
            for routing_rule in (
                "prefer one eligible read-only helper",
                "current setup/preference/strategy/profile/allowlist/live-catalog gates",
                "single bounded confirmation stays on root",
                "unreported usage consumes the helper's allocated quota",
            ):
                assert routing_rule in ready.structured_content["subagent_guidance"]
            hook = await client.call_tool("tapl_get_context", {"event": "UserPromptSubmit"})
            hook_guidance = " ".join(hook.structured_content["workflow_guidance"])
            assert "load the tapl-subagents skill" in hook_guidance
            assert "subagent_guidance" in hook_guidance
            assert helper_contract not in hook_guidance
            # The onboarding budget predates the separately bounded profile reminder.
            sections = hook.structured_content["workflow_guidance"]
            assert sections[-1] == behavior.compose().guidance
            assert len(" ".join(sections[:-1])) < 2_800
            assert len(sections[-1].split()) < 140
            assert len(hook_guidance) < 3_500
            next_actions = " ".join(hook.structured_content["next_actions"])
            assert prompt.summarize_request_next_action() in next_actions
            assert "prefer one eligible read-only helper under current subagent_guidance" in next_actions
            assert "without a full root prescout" in next_actions
            assert helper_contract not in next_actions
            after_reads = await client.call_tool("tapl_get_status", {})
            for key in ("active_run", "counts", "approvals"):
                assert after_reads.structured_content[key] == before_reads.structured_content[key]
            assert after_reads.structured_content["counts"]["plans"] == 0
            assert after_reads.structured_content["counts"]["tasks"] == 0
            assert after_reads.structured_content["counts"]["active_batches"] == 0
            next_action = await client.call_tool("tapl_get_next", {"available_models": {"runtime-b": ["deep"]}, "catalog_complete": True})
            review_action = next_action.structured_content["recommendations"][0]
            assert review_action["name"] == "review-subagent-models"
            assert "tool" not in review_action
            assert next_action.structured_content["model_changes"]["changed"]
            # Model discovery cannot silently widen the user's saved allowlist.
            assert next_action.structured_content["config"]["subagents"]["models"] == args["models"]
            assert "`config.subagents.models`" in next_action.structured_content["subagent_guidance"]
            assert "Skip unavailable model/effort pairs and use the root agent if none remain" in next_action.structured_content["subagent_guidance"]
            disabled = await client.call_tool("tapl_configure_subagents", {
                "user_confirmed": True, "enabled": False, "strategy": "conservative",
                "models": {}, "available_models": {}, "profiles": [],
            })
            assert not disabled.is_error
            disabled_next = await client.call_tool("tapl_get_next", {})
            assert "delegation is disabled" in disabled_next.structured_content["subagent_guidance"]
            assert helper_contract not in disabled_next.structured_content["subagent_guidance"]
            disabled_hook = await client.call_tool("tapl_get_context", {"event": "UserPromptSubmit"})
            assert "standing request" not in disabled.structured_content["subagent_guidance"]
            assert "tapl-subagents" not in " ".join(
                disabled_hook.structured_content["workflow_guidance"]
            )

    asyncio.run(exercise())
