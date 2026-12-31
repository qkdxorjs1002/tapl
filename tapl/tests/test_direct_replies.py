"""Direct answers leave one content-free event, never a workflow for the next turn."""
from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from threading import Barrier

import pytest

from taplctl import clients, db, hooks, install
from taplctl.application import WorkflowApplication


@pytest.fixture
def app(tmp_path):
    db.initialize_workspace(tmp_path)
    (tmp_path / ".tapl/config.toml").write_text(
        '[search]\nmode="bm25"\n[subagents]\nenabled=false\nsetup_complete=true\n'
    )
    return WorkflowApplication(tmp_path, session_id="owner")


def send(app, event, *, mode="enforce", client="codex", **values):
    payload = {"session_id": "owner", "turn_id": "private-turn", "hook_event_name": event, **values}
    with closing(db.connect(app.db_path, session_id=clients.session_key(payload["session_id"], client))) as conn:
        return hooks.handle_event(conn, event=event, mode=mode, payload=payload, tool=None,
                                  client=client, tapl_settings=app._settings())


@pytest.mark.parametrize("mode", ["observe", "enforce"])
@pytest.mark.parametrize("client", ["codex", "claude-code"])
def test_direct_answer_retains_only_handled_event_and_time(app, mode, client):
    private = ("sensitive-question-11471", "sensitive-answer-38590")
    send(app, "UserPromptSubmit", client=client, mode=mode, prompt=private[0])
    result = send(app, "Stop", client=client, mode=mode, last_assistant_message=private[1])
    assert result["direct_answer_handled"] and not result["block"] and "archive" not in result
    assert "direct_answer_handled" not in send(app, "Stop", client=client, mode=mode, last_assistant_message=private[1])
    with app._connection() as conn:
        rows = conn.execute("SELECT * FROM events").fetchall()
        assert len(rows) == 1
        row = rows[0]
        assert row["event_type"] == "direct_answer_handled"
        assert row["session_id"] == ("claude-code:owner" if client == "claude-code" else "owner")
        assert row["run_id"] is None and row["tool_name"] is None
        assert datetime.fromisoformat(row["created_at"]).tzinfo
        assert not row["message"] and json.loads(row["payload_json"]) == {}
        for table in ("workflow_runs", "items", "archives", "memories", "approvals"):
            assert not conn.execute(f"SELECT 1 FROM {table}").fetchone()
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    for path in app.db_path.parent.glob("*.db*"):
        assert all(text.encode() not in path.read_bytes() for text in (*private, "private-turn"))


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse", "PermissionRequest"])
@pytest.mark.parametrize("tool", ["Bash", "mcp__tapl__tapl_get_next", "Read", "apply_patch"])
def test_any_observed_tool_disqualifies_direct_answer(app, event, tool):
    send(app, "UserPromptSubmit", prompt="Inspect a file")
    prior = app.get_status()["active_run"]["id"]
    response = send(app, event, tool_name=tool, tool_input={"command": "cat README.md"})
    if event == "PreToolUse" and tool == "apply_patch":
        assert response["block"]
    assert "direct_answer_handled" not in send(app, "Stop", last_assistant_message="Done.")
    assert app.get_status()["active_run"]["id"] == prior
    with app._connection() as conn:
        prompt = conn.execute("SELECT payload_json FROM events WHERE event_type='UserPromptSubmit'").fetchone()
        assert set(json.loads(prompt[0])) == {"turn_hash"}


@pytest.mark.parametrize("use_template", [True, False])
def test_pre_tool_hook_also_observes_read_only_tools(monkeypatch, use_template):
    if not use_template:
        monkeypatch.setattr(install, "template_hooks_config", lambda **kwargs: None)
    config = install.build_hooks_config(taplctl_command="taplctl", mode="observe")
    assert not config["hooks"]["PreToolUse"][0].get("matcher")


@pytest.mark.parametrize("values", [
    {"turn_id": ""}, {"turn_id": "old"}, {"run_id": "other"}, {"session_id": "other"},
    {"agent_id": "helper"}, {"stop_hook_active": True}, {"last_assistant_message": "   "},
    {"last_assistant_message": None}, {"hook_event_name": "Interrupt"},
    {"agent_id": []}, {"agent_id": ""}, {"agent_id": None}, {"stop_hook_active": 0},
])
def test_only_owner_and_positive_root_completion_qualify(app, values):
    send(app, "UserPromptSubmit", prompt="Private")
    before = app.get_status()["active_run"]
    outcome = send(app, "Stop", **{"last_assistant_message": "Private", **values})
    assert "direct_answer_handled" not in outcome
    assert app.get_status()["active_run"]["id"] == before["id"]


@pytest.mark.parametrize("values", [
    {"agent_id": []}, {"agent_id": ""}, {"stop_hook_active": 0}, {"stop_hook_active": True},
    {"hook_event_name": "PostToolUse"},
])
def test_non_root_or_malformed_events_cannot_create_interrupt_or_archive(app, values):
    send(app, "UserPromptSubmit", **values)
    assert not app.get_status()["active_run"]
    send(app, "UserPromptSubmit")
    before = app.get_status()["active_run"]["id"]
    send(app, "Interrupt", **values)
    assert app.get_status()["active_run"]["id"] == before
    app.summarize_run("Check files", work_type="investigation", workflow_mode="standard")
    outcome = send(app, "Stop", last_assistant_message="Unrelated answer", **values)
    assert "archive" not in outcome and "direct_answer_handled" not in outcome
    assert app.get_status()["active_run"]["id"] == before
    with app._connection() as conn:
        assert not conn.execute("SELECT 1 FROM events WHERE event_type='Stop'").fetchone()
    assert "archive" in send(app, "Stop", last_assistant_message="Checked files", stop_hook_active=False)


@pytest.mark.parametrize("activity", [
    "previous", "multiple", "compact", "classified", "unknown", "approval", "plan", "reference", "queued",
])
def test_only_new_untouched_unsplit_prompt_can_be_retired(app, activity):
    if activity == "previous":
        with app._connection() as conn:
            db.ensure_active_run(conn)
    send(app, "UserPromptSubmit")
    if activity == "multiple":
        send(app, "UserPromptSubmit")
    elif activity == "compact":
        send(app, "PostCompact")
    elif activity == "classified":
        with app._connection() as conn:
            db.update_active_run_summary(conn, request_summary=db.DEFAULT_REQUEST_SUMMARY)
    elif activity in {"unknown", "reference"}:
        with app._connection() as conn:
            db.record_event(conn, event_type="run_references_updated" if activity == "reference" else "Other")
    elif activity == "approval":
        with app._connection() as conn:
            db.record_approval(conn, kind="execution", decision="rejected", prompt="No", source="explicit_user")
    elif activity == "plan":
        app.apply_plan("PLAN-001", title="Pending")
    elif activity == "queued":
        app.split_run([{"key": key, "summary": "New request", "work_type": "mixed", "workflow_mode": "standard"}
                       for key in ("a", "b")])
    run_id = app.get_status()["active_run"]["id"]
    assert "direct_answer_handled" not in send(app, "Stop", last_assistant_message="Done.")
    assert app.get_status()["active_run"]["id"] == run_id


def test_stale_stop_or_tool_does_not_consume_a_successor(app):
    send(app, "UserPromptSubmit")
    send(app, "Stop", last_assistant_message="Done.")
    send(app, "UserPromptSubmit", turn_id="next")
    send(app, "PreToolUse", tool_name="Read")
    assert "direct_answer_handled" not in send(app, "Stop", last_assistant_message="Late")
    assert send(app, "Stop", last_assistant_message="Done.", turn_id="next")["direct_answer_handled"]
    with app._connection() as conn:
        assert conn.execute("SELECT count(*) FROM events WHERE event_type='direct_answer_handled'").fetchone()[0] == 2


def test_direct_answer_receipt_failure_rolls_back_transient_run(app):
    send(app, "UserPromptSubmit")
    with app._connection() as conn:
        prior = db.active_run(conn)["id"]
        conn.execute("""CREATE TEMP TRIGGER fail_receipt BEFORE UPDATE OF event_type ON events
                        WHEN NEW.event_type='direct_answer_handled'
                        BEGIN SELECT RAISE(ABORT, 'receipt interrupted'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="receipt interrupted"):
            hooks.handle_event(conn, event="Stop", mode="enforce", tool=None,
                               payload={"session_id": "owner", "turn_id": "private-turn",
                                        "last_assistant_message": "Test"})
        assert db.active_run(conn)["id"] == prior
        assert conn.execute("SELECT run_id FROM events").fetchone()[0] == prior
    assert send(app, "Stop", last_assistant_message="Test")["direct_answer_handled"]


def test_standard_investigation_has_no_plan_or_implicit_edit_permission(app):
    send(app, "UserPromptSubmit")
    run = app.summarize_run("Inspect", work_type="investigation", workflow_mode="standard")["active_run"]
    assert run["record_mode"] == "lightweight"
    assert app.get_next()["recommendations"][0]["name"] == "finish-run"
    assert "execution_confirmation" not in app.get_next()["state_summary"]
    assert send(app, "PreToolUse", tool_name="apply_patch", tool_input={})["block"]
    assert app.finish_run("Reviewed", expected_run_id=run["id"])["memory"]["status"] == "ok"
    result = send(app, "Stop", last_assistant_message="Other text")
    assert result["archive"]["run_id"] == run["id"] and "Other text" not in result["archive"]["summary"]
    with app._connection() as conn:
        assert not conn.execute("SELECT 1 FROM items").fetchone()
        assert not conn.execute("SELECT 1 FROM approvals").fetchone()


def test_direct_reply_never_restores_legacy_unbound_approval(app):
    send(app, "UserPromptSubmit")
    send(app, "Stop", last_assistant_message="Done.")
    app.summarize_run("Next implementation", work_type="implementation", workflow_mode="standard")
    with pytest.raises(ValueError, match="Finalize"):
        app.record_approval(decision="approved", prompt="Ungated", source="explicit_user")


def test_explicit_classification_rollback_restores_eligibility(app):
    send(app, "UserPromptSubmit")
    with app._connection() as conn:
        db.update_active_run_summary(conn, request_summary="Classification", commit=False)
        conn.rollback()
    assert send(app, "Stop", last_assistant_message="Done.")["direct_answer_handled"]


def test_read_only_is_promoted_before_any_approval(app):
    send(app, "UserPromptSubmit")
    app.summarize_run("Inspect", work_type="analysis", workflow_mode="standard")
    with pytest.raises(ValueError, match="Finalize"):
        app.record_approval(decision="approved", prompt="Cannot authorize before planning", source="explicit_user")
    app.apply_plan("PLAN-001", title="Controlled change", status="Finalized")
    state = app.get_next()["state_summary"]
    assert state["execution_confirmation"]["state"] == "awaiting_user"
    assert state["active_run"]["record_mode"] == "planned"
    assert send(app, "PreToolUse", tool_name="apply_patch", tool_input={})["block"]


def test_two_simultaneous_stops_keep_one_receipt_and_no_orphan(app):
    send(app, "UserPromptSubmit")
    barrier = Barrier(2)

    def stop(_):
        barrier.wait(timeout=5)
        return bool(send(app, "Stop", last_assistant_message="Answer").get("direct_answer_handled"))

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(stop, range(2))) == [False, True]
    with app._connection() as conn:
        assert db.active_run(conn) is None
        assert conn.execute("SELECT count(*) FROM events WHERE event_type='direct_answer_handled'").fetchone()[0] == 1
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
