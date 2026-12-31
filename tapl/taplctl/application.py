"""In-process application boundary for TAPL workflow clients.

The MCP server, viewer, and other agent-facing adapters use this module instead
of invoking :mod:`taplctl.cli` in a child process.  Every public call owns one
SQLite connection so callers may safely run methods in worker threads.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from . import (
    auto_reindex, behavior, behavior_runtime, clients, config, config_editor, context as tapl_context, custom_behavior, db, execution_evidence,
    history, prompt, recall as memory_store, run_references, sessions, validation, workflow_engine,
    requirements, workflow_rules,
)
from .prompt import authoring_policy_update
from .settings import SettingsService, profile_upgrade


UNSET = object()


class WorkflowApplicationError(RuntimeError):
    """An actionable application-layer failure suitable for an MCP tool error."""


class WorkflowApplication:
    """Typed, synchronous workflow use cases bound to one workspace."""

    def __init__(self, workspace_root: Path, session_id: str | None = None) -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self._db_path: Path | None = None
        self.session_id = sessions.normalize_session_id(session_id) if session_id is not None else None

    @property
    def db_path(self) -> Path:
        if self._db_path is None:
            self._db_path = db.default_db_path(self.workspace_root)
        return self._db_path

    @contextmanager
    def _connection(self) -> Iterator[Any]:
        conn = db.connect(self.db_path, session_id=self.session_id)
        try:
            yield conn
        finally:
            conn.close()

    def _settings(self) -> config.TaplConfig:
        return config.load(start=self.workspace_root)

    def _history(self) -> history.HistoryReader:
        return history.HistoryReader(self.workspace_root, local_db_path=self._db_path,
                                     settings=self._settings(), session_id=self.session_id)

    @staticmethod
    def _authoring_policy(settings: config.TaplConfig, state: dict[str, Any]) -> dict[str, Any]:
        run = state.get("active_run") or {}
        return config.authoring_policy(settings.workflow.authoring_detail, run.get("workflow_mode"))

    @staticmethod
    def _field(existing: Any, name: str, value: Any, default: str = "") -> str:
        if value is not UNSET and value is not None:
            return str(value)
        if existing is None:
            return default
        stored = existing[name]
        return "" if stored is None else str(stored)

    @staticmethod
    def _active_execution_id(conn: Any, task_id: str) -> str | None:
        run = db.active_run(conn)
        if run is None:
            return None
        row = conn.execute(
            """
            SELECT te.id
            FROM task_executions te
            JOIN items i ON i.id = te.task_item_id
            WHERE i.run_id = ? AND i.kind = 'task' AND i.stable_id = ?
              AND te.state IN ('dispatched', 'running')
            LIMIT 1
            """,
            (run["id"], task_id),
        ).fetchone()
        return str(row["id"]) if row is not None else None

    def get_status(
        self,
        *,
        full: bool = False,
        include_events: bool = False,
        events_limit: int = 12,
        source_db: str | None = None,
    ) -> dict[str, Any]:
        reader = self._history()
        selected = reader.select_source(source_db) if source_db is not None else self.db_path
        connection = self._connection() if selected == self.db_path else reader._connection(selected)
        with connection as conn:
            state = db.status_payload(conn, events_limit=events_limit if include_events else 0)
            state["session_id"] = db.connection_session_id(conn)
        source_errors = []
        runs = []
        for path in reader.discover_sources():
            try:
                if path == selected:
                    source_runs = state.get("active_runs") or []
                else:
                    with reader._connection(path) as conn:
                        source_runs = db.active_runs(conn)
                runs.extend({**run, "source_db": path.name, "writable": path == self.db_path}
                            for run in source_runs)
            except (sqlite3.Error, OSError, ValueError) as exc:
                source_errors.append(reader._error(path, exc))
        settings = self._settings()
        authoring_policy = self._authoring_policy(settings, state)
        state["authoring_policy"] = authoring_policy
        check = validation.validate_workflow_state(
            state, authoring_detail=settings.workflow.authoring_detail,
        )
        fields = (
            "id", "stable_id", "kind", "title", "status", "source",
            "archived", "created_at", "updated_at", "custom_fields", "execution_timing",
        )
        project = lambda items: items if full else [
            {key: item[key] for key in fields if key in item} for item in items
        ]
        payload = {
            "ok": True,
            "session_id": state.get("session_id", ""),
            "schema": state.get("schema") or {},
            "active_runs": runs,
            "source_db": selected.name,
            "writable": selected == self.db_path,
            "source_errors": source_errors,
            "viewer_capabilities": {"associativeMemory": True, "discardRun": True},
            "memory_review": state["memory_review"] if settings.recall.enabled else {"status": "disabled"},
            "active_run": state.get("active_run"),
            "references": state.get("references") or [],
            "reference_limits": run_references.limits(),
            "task_counts": state.get("task_counts") or {},
            "incomplete_tasks": state.get("incomplete_tasks", 0),
            "counts": {
                "plans": len(state.get("plans") or []),
                "tasks": len(state.get("tasks") or []),
                "findings": len(state.get("findings") or []),
                "archives": int(state.get("archive_count") or 0),
                "active_batches": len(state.get("active_batches") or []),
                "active_executions": len(state.get("active_executions") or []),
                "queued_runs": len(state.get("queued_runs") or []),
            },
            "queued_runs": state.get("queued_runs") or [],
            "plans": project(state.get("plans") or []),
            "tasks": project(state.get("tasks") or []),
            "findings": project(state.get("findings") or []),
            "active_batches": state.get("active_batches") or [],
            "active_executions": state.get("active_executions") or [],
            "approvals": state.get("approvals") or {},
            "config": settings.as_dict(),
            "authoring_policy": authoring_policy,
            "plan_task_execute": check,
        }
        if "coverage" in state:
            payload.update({"coverage": state["coverage"]} if full else requirements.compact(state["coverage"]))
        if include_events:
            event_fields = ("id", "run_id", "session_id", "event_type", "tool_name", "mode", "message", "created_at")
            payload["recent_events"] = [
                {key: event[key] for key in event_fields if key in event}
                for event in state.get("recent_events", [])[: max(events_limit, 0)]
            ]
        for key in ("active_run",):
            if payload.get(key):
                payload[key] = {**payload[key], "source_db": selected.name, "writable": selected == self.db_path}
        for key in ("plans", "tasks", "findings", "queued_runs", "active_batches", "active_executions", "recent_events"):
            if key in payload:
                payload[key] = [{**record, "source_db": selected.name, "writable": selected == self.db_path}
                                for record in payload[key]]
        return payload

    def _next_context(self, *, include_epoch: bool = False) -> tuple[dict[str, Any], config.TaplConfig, list[dict[str, str]]]:
        settings = self._settings()
        with self._connection() as conn:
            decision = workflow_engine.decide(conn, settings, include_epoch=include_epoch)
        state = decision.state
        actions = decision.actions()
        if not settings.subagents.setup_complete and not state.get("active_batches"):
            actions.insert(0, {
                "name": "configure-subagents",
                "reason": prompt.subagent_setup_reminder(),
            })
        return state, settings, actions

    def get_next_actions(
        self, *, previous: dict[str, Any] | None = None, known_policy_revision: str | None = None,
        workflow_policy: str | None = None,
    ) -> dict[str, Any]:
        """Render a policy change only when the observed workflow context changes."""
        state, settings, actions = self._next_context(include_epoch=bool(known_policy_revision))
        transition = {}
        if previous is not None and (known_policy_revision or previous != behavior_runtime.run_context(state)):
            transition = self._policy_transition(state, settings, previous, known_policy_revision, workflow_policy)
        return {
            **transition,
            "ok": True, "session_id": state.get("session_id", ""), "recommendations": actions,
            "authoring_policy": state["authoring_policy"],
            "state_summary": self._next_state_summary(state),
        }

    @staticmethod
    def _next_state_summary(state: dict[str, Any]) -> dict[str, Any]:
        """Project the same fresh snapshot used by next-action recommendations."""
        run = state.get("active_run")
        approval = (state.get("approvals") or {}).get("execution") or {}
        signals = behavior_runtime.run_context(state).get("signals")
        return {
            "session_id": state.get("session_id", ""),
            "active_run": ({key: run.get(key) for key in (
                "id", "session_id", "status", "work_type", "workflow_mode", "record_mode",
            )} | {"result_recorded": bool(run.get("result_summary"))}) if run else None,
            **requirements.resume(state),
            **({"behavior_signals": list(signals)} if signals else {}),
            "task_counts": state.get("task_counts") or {},
            "incomplete_tasks": state.get("incomplete_tasks", 0),
            "counts": {key: len(state.get(key) or []) for key in (
                "plans", "tasks", "findings", "active_batches", "active_executions", "queued_runs",
            )},
            **({"execution_confirmation": state["execution_confirmation"]}
               if state.get("execution_confirmation") else {}),
            "execution_approval": {"state": approval.get("state", "missing"),
                                   "approved": bool(approval.get("approved", False))},
        }

    @staticmethod
    def _execution_config(settings: config.TaplConfig, behavior_info: dict[str, Any]) -> dict[str, Any]:
        """Deliver only settings that govern the current workflow execution."""
        subagents = settings.subagents
        active = subagents.setup_complete and subagents.enabled
        selected = subagents.as_dict()
        runtime_subagents = {
            key: selected[key] for key in ("enabled", "setup_complete")
        }
        if active:
            runtime_subagents.update({key: selected[key] for key in (
                "strategy", "preference", "models", "selection_semantics",
            ) if key in selected})
            # The full settings serializer omits empty profiles. Execution must
            # distinguish explicit profile disabling from model-neutral defaults.
            runtime_subagents["profiles"] = [profile.as_dict() for profile in subagents.profiles]
        return {
            "path": settings.path,
            "exists": settings.exists,
            **({"client": settings.client, "subagents_config_key": config.subagents_config_key(settings.client)}
               if settings.client == "claude-code" else {}),
            "workflow": settings.workflow.as_dict(),
            "behavior": behavior_info,
            "recall": settings.recall.as_dict(),
            "subagents": runtime_subagents,
        }

    def _policy_snapshot(
        self, settings: config.TaplConfig, state: dict[str, Any], context: dict[str, Any],
        workflow_policy: str | None, *, selection: custom_behavior.Selection | None = None,
    ) -> tuple[dict[str, Any], str, str, behavior.Composition]:
        authoring_policy = config.authoring_policy(settings.workflow.authoring_detail, context.get("workflow_mode"))
        composition, behavior_info = behavior_runtime.render(settings, context, selection=selection)
        base = workflow_policy if workflow_policy is not None else prompt.mcp_server_instructions(
            subagents=settings.subagents, authoring_detail=authoring_policy["effective"],
        )
        policy = {
            "authoring_policy": authoring_policy,
            "workflow_policy": prompt.workflow_policy(base, composition=composition),
            "config": self._execution_config(settings, behavior_info),
            "subagent_guidance": prompt.subagent_current_guidance(
                settings.subagents, authoring_detail=authoring_policy["effective"],
            ),
        }
        revision = hashlib.sha256(
            json.dumps([policy, state["session_id"], state["compaction_epoch"]], sort_keys=True, ensure_ascii=False,
                       separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        return policy, revision, base, composition

    def behavior_context(self) -> dict[str, Any]:
        """Retain only transition facts for the duration of an MCP write."""
        with self._connection() as conn:
            return behavior_runtime.run_context(db.status_payload(conn, decision_only=True))

    def _policy_transition(
        self, state: dict[str, Any], settings: config.TaplConfig, previous: dict[str, Any],
        known_policy_revision: str | None, workflow_policy: str | None,
    ) -> dict[str, Any]:
        current = behavior_runtime.run_context(state)
        if not current.get("id") or previous.get("id") not in (None, current["id"]):
            return {"policy_refresh_required": True}
        if not known_policy_revision:
            if previous.get("workflow_mode") != current.get("workflow_mode"):
                return {"policy_refresh_required": True}
            return {"behavior_update": behavior_runtime.detail_update(settings, previous, current)}

        # Reconstruct the only acceptable predecessor with today's config, host, owner
        # and compaction epoch. No per-client policy or preference cache survives a write.
        selection = behavior_runtime.resolve_selection(settings)
        old, prior, old_base, before = self._policy_snapshot(
            settings, state, previous, workflow_policy, selection=selection,
        )
        if prior != known_policy_revision:
            return {"policy_refresh_required": True}
        new, revision, base, after = self._policy_snapshot(
            settings, state, current, workflow_policy, selection=selection,
        )
        if old["subagent_guidance"] != new["subagent_guidance"] or before.profiles != after.profiles:
            return {"policy_refresh_required": True}
        delta = behavior_runtime.module_update(before, after)
        return {
            "policy_revision": revision,
            "policy_update": prompt.policy_update(prior, old_base, base, old["authoring_policy"], new["authoring_policy"]),
            **({"behavior_update": delta} if delta else {}),
        }

    def get_next(
        self,
        *,
        available_models: dict[str, list[str]] | None = None,
        catalog_complete: bool = False,
        known_policy_revision: str | None = None,
        workflow_policy: str | None = None,
    ) -> dict[str, Any]:
        if catalog_complete and available_models is None:
            raise WorkflowApplicationError("catalog_complete=true requires an explicit available_models catalog")
        state, settings, actions = self._next_context(include_epoch=True)
        policy, revision, _, _ = self._policy_snapshot(
            settings, state, behavior_runtime.run_context(state), workflow_policy,
        )
        payload = {
            "ok": True,
            "session_id": state.get("session_id", ""),
            "recommendations": actions,
            "state_summary": self._next_state_summary(state),
            "memory_review": state["memory_review"],
            "policy_revision": revision,
            **policy,
        }
        if profile_upgrade(settings.behavior.legacy_profile) and not state.get("active_batches"):
            document = SettingsService(self.workspace_root).get()
            if "upgrade" in document:
                payload["settings_upgrade"] = {
                    **document["upgrade"], "path": document["path"], "revision": document["revision"],
                }
                actions.insert(0, {
                    "name": "review-settings-upgrade",
                    "reason": (
                        "At workflow entry, ask once via the host question tool about settings_upgrade. "
                        "Explain settings_upgrade.message. Offer follow (six defaults and future changes), "
                        "add (pin ten), or keep (pin the original nine). Do not repeat a pending "
                        "question or block unrelated work. Only after an explicit answer call tapl_save_settings "
                        'with values={"$upgrade": "follow" | "add" | "keep"}, expected_revision from settings_upgrade '
                        "and session_id. Silence is not consent. On conflict reload and review what changed. "
                        "After saving reload tapl_get_next without known_policy_revision."
                    ),
                })
        if available_models is not None:
            current = config.parse_subagent_models(available_models, enabled=False, key="available_models")
            baseline = settings.subagents.available_models
            previous = {model.name: sorted(model.reasoning_efforts) for model in (baseline or ())}
            observed = {model.name: sorted(model.reasoning_efforts) for model in current}
            delta = [
                {"model": name, "before": previous.get(name), "after": observed.get(name)}
                for name in sorted(previous.keys() | observed.keys())
                if previous.get(name) != observed.get(name)
            ] if catalog_complete and baseline is not None else []
            changes = {
                "baseline_recorded": baseline is not None,
                "comparison_status": "compared" if catalog_complete and baseline is not None else
                                     "no_baseline" if catalog_complete else "incomplete",
                "changes": delta,
                "changed": bool(delta),
            }
            payload["model_changes"] = changes
            if not catalog_complete:
                payload["model_catalog_note"] = (
                    "Catalog completeness was not confirmed; no availability changes were inferred. "
                    "Continue from the workflow recommendations without repeating get_next to fill this list. "
                    "Compare a complete live catalog only during setup or a user-requested settings check. "
                    "The saved catalog is not evidence of current availability."
                )
            elif settings.subagents.setup_complete and settings.subagents.enabled and not state.get("active_batches"):
                if changes["changed"]:
                    actions.insert(0, {
                        "name": "review-subagent-models",
                        "reason": "Available models or reasoning efforts changed. Show the concise difference and ask whether to update preferences or keep them. Do not overwrite settings before the answer. Use tapl_configure_subagents with the confirmed current catalog after either choice; when keeping, pass the existing enabled/strategy/models/preference/profiles unchanged, using profiles=[] if absent.",
                    })
                elif baseline is None:
                    # Legacy allowlists remain active; never reinterpret their
                    # chosen subset as a full historical runtime catalog.
                    payload["model_catalog_note"] = "No confirmed runtime catalog exists for this legacy config. Keep current preferences; offer to record the current catalog once for future change detection. Save only after the user's answer."
        # Content identity is not proof of retention. The caller must explicitly
        # attest that this exact bundle remains available in its current context.
        # Model-catalog changes always resend it so preference review is self-contained.
        unchanged = known_policy_revision == revision and not payload.get("model_changes", {}).get("changed")
        payload["policy_unchanged"] = unchanged
        if unchanged:
            for key in policy:
                if key != "authoring_policy":
                    del payload[key]
        return payload

    def configure_subagents(
        self,
        *,
        user_confirmed: bool,
        enabled: bool,
        strategy: str,
        models: dict[str, list[str]],
        profiles: list[dict[str, Any]] | None = None,
        preference: str = "",
        available_models: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        """Save confirmed preferences with an agent-authored summary at the effective config path."""

        if user_confirmed is not True:
            raise WorkflowApplicationError("Ask the user before saving SubAgent preferences; no answer is not confirmation.")
        settings = self._settings()
        if available_models is not None and enabled:
            observed = config.parse_subagent_models(available_models, enabled=False, key="available_models")
            selected = config.parse_subagent_models(models, enabled=True)
            pairs = lambda entries: {(item.name, effort) for item in entries for effort in (item.reasoning_efforts or ("",))}
            # Keeping an existing selection is permitted after a model disappears;
            # guidance skips those pairs until the user chooses replacements.
            selection = pairs(selected)
            inherited = {("inherit", "")} if clients.current_client() == "claude-code" else set()
            if selection != pairs(settings.subagents.models) and not selection <= pairs(observed) | inherited:
                raise WorkflowApplicationError("New model selections must be present in the current delegation-tool catalog.")
        edited = config_editor.configure_subagents(
            settings.path,
            enabled=enabled,
            strategy=strategy,
            models=models,
            profiles=profiles,
            preference=preference,
            available_models=available_models,
        )
        with self._connection() as conn:
            state = db.status_payload(conn, decision_only=True)
        authoring_policy = self._authoring_policy(settings, state)
        return {
            "ok": True,
            "operation": "subagents_configure",
            "authoring_policy": authoring_policy,
            "path": edited.path,
            "client": settings.client,
            "subagents_config_key": config.subagents_config_key(settings.client),
            "changed": edited.changed,
            "subagents": {**edited.config.as_dict(), "profiles": [profile.as_dict() for profile in edited.config.profiles]},
            "subagent_guidance": prompt.subagent_current_guidance(
                edited.config, authoring_detail=authoring_policy["effective"], config_location="subagents",
            ),
        }

    def validate_state(self) -> dict[str, Any]:
        settings = self._settings()
        with self._connection() as conn:
            meta = db.get_meta(conn)
            state = db.status_payload(conn, decision_only=True)
            authoring_policy = self._authoring_policy(settings, state)
            check = validation.validate_workflow_state(
                state, authoring_detail=settings.workflow.authoring_detail,
            )
            return {
                "ok": meta.get("schema_version") == str(db.SCHEMA_VERSION) and check["ok"],
                "session_id": db.connection_session_id(conn),
                "schema_version": meta.get("schema_version"),
                "active_run": state.get("active_run"),
                "queued_runs": state.get("queued_runs") or [],
                "incomplete_tasks": state.get("incomplete_tasks", 0),
                "config": settings.as_dict(),
                "authoring_policy": authoring_policy,
                "plan_task_execute": check,
            }

    def get_context(self, *, event: str = "Manual") -> dict[str, Any]:
        with self._connection() as conn:
            return tapl_context.build_context(conn, event=event, settings=self._settings())

    def search_history(self, query: str, *, limit: int | None = None) -> dict[str, Any]:
        return self._reference_read("search_history", lambda: self._history().search(query, limit=limit))

    def recall(self, query: str = "", *, limit: int = 3, offset: int = 0) -> dict[str, Any]:
        return self._reference_read("recall", lambda: self._history().recall(query, limit=limit, offset=offset))

    def list_memory_cues(self, query: str = "", *, limit: int = 20, offset: int = 0,
                         source_db: str | None = None) -> dict[str, Any]:
        return self._history().list_memory_cues(query, limit=limit, offset=offset, source_db=source_db)

    def merge_memory_cues(self, target_cue: str, cues: list[str], *, source_db: str | None = None) -> dict[str, Any]:
        self._require_local_memory_source(source_db)
        with self._connection() as conn:
            result = memory_store.merge_memory_cues(conn, target_cue=target_cue, cues=cues)
        return {"ok": True, **result, "source_db": self.db_path.name}

    def get_memory(self, memory_id: str, *, source_db: str | None = None) -> dict[str, Any]:
        return self._reference_read("get_memory", lambda: self._history().get_memory(memory_id, source_db=source_db))

    def _reference_read(self, operation: str, reader: Any) -> dict[str, Any]:
        captured = run_references.capture(self)
        result = reader()
        run_references.record(captured, operation, result)
        return result

    def use_references(self, *, expected_run_id: str, references: list[dict[str, Any]]) -> dict[str, Any]:
        """Link only explicitly used sources with surviving same-session reads."""
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                payload = run_references.use(conn, expected_run_id=expected_run_id, references=references)
                conn.commit()
                return payload
            except run_references.ReferenceUseError as exc:
                raise WorkflowApplicationError(str(exc)) from exc

    def update_memory(
        self, memory_id: str, *, expected_revision: int,
        note: str | None = None, cue: list[str] | None = None, state: str | None = None,
        source_db: str | None = None,
    ) -> dict[str, Any]:
        self._require_local_memory_source(source_db)
        with self._connection() as conn:
            memory = memory_store.update_memory(
                conn, memory_id, expected_revision=expected_revision, note=note, cue=cue, state=state,
            )
        return {"ok": True, "memory": history._memory(memory, self.db_path.name), "source_db": self.db_path.name}

    def delete_memory(self, memory_id: str, *, expected_revision: int, source_db: str | None = None) -> dict[str, Any]:
        self._require_local_memory_source(source_db)
        with self._connection() as conn:
            memory = memory_store.delete_memory(conn, memory_id, expected_revision=expected_revision)
        return {"ok": True, "memory": {**memory, "source_db": self.db_path.name}, "source_db": self.db_path.name}

    def _require_local_memory_source(self, source_db: str | None) -> None:
        if source_db is not None and self._history().select_source(source_db) != self.db_path:
            raise WorkflowApplicationError("foreign history is read-only; only local memories may be changed")

    @staticmethod
    def _memory_failure(exc: Exception) -> dict[str, Any]:
        code = getattr(exc, "code", "memory_unavailable")
        return {
            "status": "error", "code": code, "message": str(exc),
            "retryable": code not in {"invalid", "conflict", "stale_run", "not_found"},
        }

    def _reinforce_memory(self, conn: Any, run_id: str, use: Any, now: Any) -> dict[str, Any]:
        result = self._reinforce_memory_only(conn, run_id, use, now)
        # Projection and reinforcement are independent: a verified foreign use
        # or cooldown skip still links to this RUN. Keep projection failures out
        # of the durable finish result and existing review/retry semantics.
        try:
            with memory_store._transaction(conn, write=True):
                run_references.use(conn, expected_run_id=run_id, references=[{
                    "kind": "memory", "target_type": "memory", "memory_id": use["memory_id"],
                    "source_db": use.get("source_db") or self.db_path.name, "usage": use["usage"],
                }])
        except Exception:
            pass
        return result

    def _reinforce_memory_only(self, conn: Any, run_id: str, use: Any, now: Any) -> dict[str, Any]:
        memory_store.validate_use(use)
        selector = use.get("source_db")
        if selector is None:
            # An omitted pointer from a foreign emitted hint must never fall
            # through to a coincidentally identical local memory id.
            row = conn.execute(
                "SELECT payload_json FROM events WHERE run_id=? AND event_type='memory_recall_attempted' ORDER BY id DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            emitted = json.loads(row[0]).get("memory_sources", []) if row else []
            if any(entry.get("memory_id") == use.get("memory_id") and
                   entry.get("source_db") not in (None, self.db_path.name) for entry in emitted):
                raise memory_store.MemoryError("Preserve source_db when using a recalled foreign memory")
            if any(source != self.db_path.name for source in self._history().memory_sources(use.get("memory_id"))):
                raise memory_store.MemoryError("source_db is required when a memory id exists in foreign history")
        else:
            try:
                path = self._history().select_source(selector)
            except history.HistoryError as exc:
                raise memory_store.MemoryError(str(exc)) from exc
            if path != self.db_path:
                return {"memory_id": use.get("memory_id"), "source_db": path.name,
                        "status": "skipped", "reason": "foreign_source_read_only"}
        result = memory_store._reinforce(conn, run_id, use, now)
        return {**result, "source_db": self.db_path.name}

    def get_item(self, item_id: int, *, source_db: str | None = None) -> dict[str, Any]:
        try:
            return self._reference_read("get_item", lambda: self._history().get_item(item_id, source_db=source_db))
        except history.HistoryError as exc:
            raise WorkflowApplicationError(str(exc)) from exc

    def get_run(self, run_id: str, *, source_db: str | None = None) -> dict[str, Any]:
        try:
            return self._reference_read("get_run", lambda: self._history().get_run(run_id, source_db=source_db))
        except history.HistoryError as exc:
            raise WorkflowApplicationError(str(exc)) from exc

    def list_records(self, query: str = "", *, scope: str = "all", run_id: str | None = None,
                     source_db: str | None = None, offset: int = 0, limit: int = 50,
                     compact: bool = False) -> dict[str, Any]:
        try:
            return self._reference_read("list_records", lambda: self._history().list_records(
                query, scope=scope, run_id=run_id, source_db=source_db, offset=offset, limit=limit, compact=compact))
        except history.HistoryError as exc:
            raise WorkflowApplicationError(str(exc)) from exc

    def list_archives(self, *, limit: int | None = None) -> dict[str, Any]:
        """List archived workflow runs for native viewers and MCP clients."""

        return self._history().list_archives(limit=limit)

    def get_archive(self, archive_id: str, *, source_db: str | None = None) -> dict[str, Any]:
        """Return one archive and its items/events without a CLI hop."""

        try:
            return self._reference_read("get_archive", lambda: self._history().get_archive(archive_id, source_db=source_db))
        except history.HistoryError as exc:
            raise WorkflowApplicationError(str(exc)) from exc

    def summarize_run(
        self,
        summary: str,
        *,
        work_type: str = db.DEFAULT_WORK_TYPE,
        workflow_mode: str = db.DEFAULT_WORKFLOW_MODE,
        recall_query: str | None = None,
    ) -> dict[str, Any]:
        if recall_query is not None and (not isinstance(recall_query, str) or len(recall_query) > 500):
            raise WorkflowApplicationError("recall_query must be a string of at most 500 characters")
        if not summary.strip():
            raise WorkflowApplicationError("summary must not be empty")
        settings = self._settings()
        with self._connection() as conn:
            previous_run = db.active_run(conn)
            if previous_run is None:
                db.ensure_active_run(
                    conn,
                    request_summary=summary,
                    work_type=work_type,
                    workflow_mode=workflow_mode,
                )
            conn.execute("BEGIN IMMEDIATE")
            bound_run = db.active_run(conn)
            if bound_run is None:
                raise WorkflowApplicationError("no active workflow run to summarize")
            bound_run_id = str(bound_run["id"])
            db.update_active_run_summary(
                conn,
                request_summary=summary,
                work_type=work_type,
                workflow_mode=workflow_mode,
            )
            run = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (bound_run_id,)).fetchone()
            current = db.workflow_run_to_dict(run)
            payload = {"ok": True, "active_run": current,
                       **prompt.run_policy_update(settings, db.workflow_run_to_dict(previous_run), current)}
            try:
                if settings.recall.enabled:
                    has_explicit_query = bool(recall_query)
                    payload["recall"] = memory_store.emit_recall_once(
                        conn, run_id=str(run["id"]), query=recall_query or summary,
                        selection_mode="explicit" if has_explicit_query else "summary",
                        recall_reader=lambda **values: self._history().collect_automatic_recall(local_conn=conn, **values),
                    )
                else:
                    payload["recall"] = {"status": "disabled"}
            except Exception as exc:
                payload["recall"] = self._memory_failure(exc)
        return payload

    def split_run(self, requests: list[dict[str, Any]]) -> dict[str, Any]:
        """Split a fresh active request into independent queued workflow runs."""

        settings = self._settings()
        with self._connection() as conn:
            previous_run = db.active_run(conn)
            if previous_run is None:
                db.ensure_active_run(conn)
            payload = db.split_active_run(conn, requests)
        update = prompt.run_policy_update(settings, db.workflow_run_to_dict(previous_run), payload["active_run"])
        return {"ok": True, **payload, **update}

    def finish_run(
        self, result: str, *, expected_run_id: str,
        memory_candidates: list[dict[str, Any]] | None = None,
        memory_uses: list[dict[str, Any]] | None = None,
        memory_review: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not result.strip():
            raise WorkflowApplicationError("result must not be empty")
        memory_review = memory_store.validate_review(memory_review, memory_candidates)
        with self._connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                run = db.require_expected_run(conn, expected_run_id)
            except db.StaleRunError as exc:
                raise WorkflowApplicationError(str(exc)) from exc
            run_id = str(run["id"])
            enabled = self._settings().recall.enabled
            if db.incomplete_task_count(conn):
                raise WorkflowApplicationError("Cannot finish with incomplete tasks. Settle active work or recover the batch first.")
            db.update_active_run_summary(conn, result_summary=result, commit=False)
            coverage = db.status_payload(conn, decision_only=True).get("coverage")
            if enabled:
                checkpoint = memory_store.require_review(
                    conn, run_id, candidates=memory_candidates, uses=memory_uses, review=memory_review,
                )
            conn.commit()  # Result and pending review become visible together.
            run = conn.execute("SELECT * FROM workflow_runs WHERE id = ?", (run_id,)).fetchone()
            payload = {"ok": True, "active_run": db.workflow_run_to_dict(run)}
            payload.update(requirements.compact(coverage))
            if not enabled:
                payload["memory"] = {"status": "disabled"}
            else:
                try:
                    payload["memory"] = memory_store.finish_memories(
                        conn, run_id=run_id, candidates=memory_candidates, uses=memory_uses, review=memory_review,
                        expected_token=checkpoint["attempt_token"],
                        reinforce_memory=self._reinforce_memory,
                    )
                except Exception:
                    conn.rollback()
                    try:
                        review = memory_store.record_internal_failure(conn, run_id, expected_token=checkpoint["attempt_token"])
                        payload["memory"] = {"status": review["status"], "errors": review["pending_errors"], "review": review}
                    except Exception:
                        conn.rollback()
                        # The durable pre-capture checkpoint still prevents blind archive.
                        payload["memory"] = {"status": "failed", "code": "memory_unavailable",
                                             "message": "Result saved; inspect memory_review and retry or skip with a reason."}
        return payload

    def apply_plan(self, plan_id: str = "PLAN-001", **values: Any) -> dict[str, Any]:
        settings = self._settings()
        origin = values.get("inherit_from")
        source = None
        if origin:
            source = self._history().get_item(origin["item_id"], origin["source_db"])["item"]
            if source["run_id"] != origin["run_id"]:
                raise WorkflowApplicationError("Inheritance source RUN does not match the item.")
        with self._connection() as conn, db.write_transaction(conn):
            authoring_policy = self._authoring_policy(settings, {"active_run": db.workflow_run_to_dict(db.active_run(conn))})
            previous_policy = authoring_policy
            input_check = validation.validate_plan_input(
                plan_id=plan_id, authoring_detail=authoring_policy["effective"],
            )
            if not input_check["ok"]:
                raise WorkflowApplicationError(_validation_message(input_check))
            existing = db.get_active_plan(conn, plan_id)
            data = requirements.prepare_plan(conn, existing, values, source)
            # Legacy acknowledgements update only their optional history. Replaying
            # a change must not rewrite the plan, its timestamps or its search index.
            kind = (values.get("change") or {}).get("kind")
            if existing is not None and (not values or kind in ("inquiry", "confirm")):
                item = conn.execute("SELECT * FROM items WHERE id=?", (existing["id"],)).fetchone()
            else:
                item = db.upsert_plan(
                    conn, commit=False,
                    plan_id=plan_id,
                    title=self._field(existing, "title", values.get("title", UNSET), "Plan"),
                    status=self._field(existing, "status", values.get("status", UNSET), "Draft"),
                    summary=self._field(existing, "summary", values.get("summary", UNSET)),
                    objective=self._field(existing, "objective", values.get("objective", UNSET)),
                    requirements_trace=self._field(existing, "requirements_trace", values.get("requirements_trace", UNSET)),
                    selected_approach=self._field(existing, "selected_approach", values.get("selected_approach", UNSET)),
                    affected_files=self._field(existing, "affected_files", values.get("affected_files", UNSET)),
                    execution_order=self._field(existing, "execution_order", values.get("execution_order", UNSET)),
                    risks=self._field(existing, "risks", values.get("risks", UNSET)),
                    validation=self._field(existing, "validation", values.get("validation", UNSET)),
                    approval_needs=self._field(existing, "approval_needs", values.get("approval_needs", UNSET)),
                    notes=self._field(existing, "notes", values.get("notes", UNSET)),
                    custom_fields=None if values.get("custom_fields", UNSET) is UNSET else values["custom_fields"],
                )
            if data is not None:
                requirements.save(conn, item["id"], data)
            state = db.status_payload(conn, decision_only=True)
            authoring_policy = self._authoring_policy(settings, state)
            check = validation.validate_workflow_state(
                state, authoring_detail=settings.workflow.authoring_detail,
            )
        return {"ok": True, "item": db.row_to_dict(item), "plan_task_execute": check,
                **authoring_policy_update(previous_policy, authoring_policy)}

    def create_task(self, task_id: str, title: str, spec_id: str, goal: str, action: str, verification_text: str, **values: Any) -> dict[str, Any]:
        return self._write_task(
            task_id,
            title=title,
            status="Pending",
            spec_id=spec_id,
            goal=goal,
            action=action,
            verification=verification_text,
            **values,
        )

    def start_task(self, task_id: str, *, custom_fields: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._write_task(task_id, status="In Progress", custom_fields=custom_fields)

    def _write_task(self, task_id: str, **values: Any) -> dict[str, Any]:
        settings = self._settings()
        with self._connection() as conn, db.write_transaction(conn):
            snapshot = db.status_payload(conn, decision_only=True)
            authoring_policy = self._authoring_policy(settings, snapshot)
            previous_policy = authoring_policy
            existing = db.get_active_task(conn, task_id)
            if existing is None and (values.get("title") is None or values.get("status") is None):
                raise WorkflowApplicationError(
                    f"{task_id} does not exist and requires title and status"
                )
            status = self._field(existing, "status", values.get("status", UNSET))
            if status == "Pending" and existing is not None:
                if existing["status"] not in ("Pending", "Blocked") or self._active_execution_id(conn, task_id):
                    raise WorkflowApplicationError(
                        f"Cannot recreate {task_id} while {existing['status']}; settle or recover active work first."
                    )
                if existing["execution_mode"] == "parallel" and values.get("execution_mode") == "sequential":
                    values.update(parallel_group="", owned_paths=[])
                values.update(result="", blocker="", next_action="")
            if status != "Pending":
                if self._active_execution_id(conn, task_id) is not None:
                    raise WorkflowApplicationError(
                        f"{task_id} has an active parallel execution; pass the exact execution_id"
                    )
                if status in db.TERMINAL_TASK_STATUSES:
                    workflow_rules.require_settlement(
                        status, verification=values.get("verification"), result=values.get("result"),
                        blocker=values.get("blocker"), next_action=values.get("next_action"),
                    )
                if existing["status"] in ("Completed", "Skipped"):
                    raise WorkflowApplicationError(f"{task_id} is already settled.")
                if status == "In Progress":
                    run = db.active_run(conn)
                    execution_evidence.bind_task_start(conn, run, task_id)
                    task = next(t for t in snapshot["tasks"] if t["stable_id"] == task_id)
                    issue = workflow_rules.sequential_issue(snapshot, task)
                    if issue:
                        raise ValueError(issue)
                    values.update(blocker="", next_action="")
                elif status == "Completed":
                    if existing["status"] != "In Progress" or existing["execution_mode"] != "sequential":
                        raise WorkflowApplicationError("Completion requires an In Progress sequential task or exact execution_id.")
                    execution_evidence.require_active_execution(conn, task_id=task_id)
                    values.update(blocker="", next_action="")
            spec_id = self._field(existing, "spec_id", values.get("spec_id", UNSET))
            input_check = validation.validate_task_input(
                task_id=task_id, status=status, spec_id=spec_id,
                authoring_detail=authoring_policy["effective"],
            )
            if not input_check["ok"]:
                raise WorkflowApplicationError(_validation_message(input_check))
            eligible_block = bool(
                status == "Blocked" and values.get("checks")
                and execution_evidence.can_record_blocked_checks(conn, task_id)
            )
            item = db.upsert_task(
                conn,
                task_id=task_id,
                title=self._field(existing, "title", values.get("title", UNSET)),
                status=status,
                spec_id=spec_id,
                goal=self._field(existing, "goal", values.get("goal", UNSET)),
                action=self._field(existing, "action", values.get("action", UNSET)),
                verification=self._field(existing, "verification", values.get("verification", UNSET)),
                result=self._field(existing, "result", values.get("result", UNSET)),
                blocker=self._field(existing, "blocker", values.get("blocker", UNSET)),
                next_action=self._field(existing, "next_action", values.get("next_action", UNSET)),
                custom_fields=None if values.get("custom_fields", UNSET) is UNSET else values["custom_fields"],
                execution_mode=None if values.get("execution_mode", UNSET) is UNSET else values["execution_mode"],
                executor_kind=None if values.get("executor_kind", UNSET) is UNSET else values["executor_kind"],
                parallel_group=None if values.get("parallel_group", UNSET) is UNSET else values["parallel_group"],
                owned_paths=None if values.get("owned_paths", UNSET) is UNSET else values["owned_paths"],
                depends_on=None if values.get("depends_on", UNSET) is UNSET else values["depends_on"],
            )
            if status == "Pending" or values.get("checks"):
                requirements.task_data(conn, item["id"], spec_id, values.get("verification", ""),
                                       values.get("requirement_ids"), values.get("requirement_role"),
                                       values.get("checks"), status, eligible_block=eligible_block)
            state = db.status_payload(conn, decision_only=True)
            authoring_policy = self._authoring_policy(settings, state)
            check = validation.validate_workflow_state(
                state, authoring_detail=settings.workflow.authoring_detail,
            )
            task_item = db.item_detail(conn, int(item["id"]))
        return {"ok": True, "item": task_item, "plan_task_execute": check,
                **authoring_policy_update(previous_policy, authoring_policy)}

    def dispatch_tasks(self, task_ids: list[str], *, batch_id: str | None = None, failure_policy: str = db.DEFAULT_FAILURE_POLICY, execution_metadata: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
        subagents = self._settings().subagents
        if not subagents.setup_complete or not subagents.enabled:
            raise WorkflowApplicationError(
                "SubAgent delegation requires completed, enabled setup; use tapl_get_next for current preferences."
            )
        with self._connection() as conn:
            manifest = db.dispatch_tasks(
                conn, task_ids, batch_id=batch_id, failure_policy=failure_policy,
                execution_metadata=execution_metadata, allowed_models=subagents.as_dict()["models"],
            )
        return {"ok": True, **manifest}

    def settle_task(self, task_id: str, *, status: str, execution_id: str | None = None, **values: Any) -> dict[str, Any]:
        if status not in db.TERMINAL_TASK_STATUSES:
            raise WorkflowApplicationError("Invalid task settlement status.")
        if execution_id is not None:
            with self._connection() as conn:
                receipt = db.settle_task_execution(
                    conn, execution_id, task_status=status, task_id=task_id, checks=values.get("checks"),
                    verification=values.get("verification"), result=values.get("result"),
                    blocker=values.get("blocker"), next_action=values.get("next_action"),
                    custom_fields=values.get("custom_fields"),
                )
                return {"ok": True, "settled_execution_id": execution_id, **receipt}
        return self._write_task(task_id, status=status, **values)

    def cancel_batch(self, batch_id: str, *, reason: str, block_tasks: bool = True) -> dict[str, Any]:
        with self._connection() as conn:
            receipt = db.cancel_execution_batch(
                conn, batch_id, reason=reason, recover_pending=not block_tasks
            )
        return {"ok": True, **receipt}

    def recover_batch(self, batch_id: str, *, reason: str) -> dict[str, Any]:
        with self._connection() as conn:
            receipt = db.recover_execution_batch(conn, batch_id, reason=reason)
        return {"ok": True, **receipt}

    def add_finding(self, title: str, *, source: str = "", finding: str = "", impact: str = "", related_ids: str = "") -> dict[str, Any]:
        settings = self._settings()
        with self._connection() as conn:
            previous_policy = self._authoring_policy(settings, {"active_run": db.workflow_run_to_dict(db.active_run(conn))})
            item = db.add_finding(
                conn, title=title, source=source, finding=finding,
                impact=impact, related_ids=related_ids,
            )
            current_policy = self._authoring_policy(settings, {"active_run": db.workflow_run_to_dict(db.active_run(conn))})
        return {"ok": True, "item": db.row_to_dict(item), **authoring_policy_update(previous_policy, current_policy)}

    def record_approval(self, *, decision: str, prompt: str, source: str,
                        approval_scope: str | None = None) -> dict[str, Any]:
        with self._connection() as conn:
            row = db.record_approval(
                conn, kind=db.DEFAULT_APPROVAL_KIND, decision=decision,
                prompt=prompt, source=source, approval_scope=approval_scope,
            )
        return {"ok": True, "approval": db.row_to_dict(row)}

    def discard_run(self, *, run_id: str, confirmed: bool, confirmation_run_id: str, source_db: str | None = None) -> dict[str, Any]:
        """Discard only the explicitly confirmed active run owned by this session."""
        db.validate_discard_confirmation(run_id=run_id, confirmed=confirmed, confirmation_run_id=confirmation_run_id)
        if source_db is not None and self._history().select_source(source_db) != self.db_path:
            raise WorkflowApplicationError("foreign history is read-only; only local runs may be discarded")
        settings = self._settings()
        with self._connection() as conn:
            previous = db.workflow_run_to_dict(db.active_run(conn))
            payload = db.discard_run(conn, run_id=run_id, confirmed=confirmed, confirmation_run_id=confirmation_run_id)
            next_run = db.workflow_run_to_dict(db.active_run(conn))
        return {**payload, **prompt.run_policy_update(settings, previous, next_run)}

    def finish_archive(self, slug: str, *, expected_run_id: str, summary: str = "") -> dict[str, Any]:
        settings = self._settings()
        with self._connection() as conn, db.write_transaction(conn):
            previous = db.workflow_run_to_dict(db.active_run(conn))
            try:
                coverage = db.status_payload(conn, decision_only=True).get("coverage")
                row = db.archive_active_run(
                    conn, expected_run_id=expected_run_id, slug=slug, summary=summary,
                    memory_review_enabled=settings.recall.enabled,
                )
            except db.StaleRunError as exc:
                raise WorkflowApplicationError(str(exc)) from exc
            next_run = db.workflow_run_to_dict(db.active_run(conn))
            queued = db.queued_runs(conn)
        auto_reindex.after_archive(self.workspace_root, self.db_path)
        return {
            "ok": True,
            "archive": db.row_to_dict(row),
            **requirements.compact(coverage),
            "next_active_run": next_run,
            "queued_runs": queued,
            **prompt.run_policy_update(settings, previous, next_run),
        }


def _validation_message(payload: dict[str, Any]) -> str:
    issues = payload.get("issues") or payload.get("errors") or []
    if issues and isinstance(issues[0], dict):
        issue = issues[0]
        return " ".join(
            part for part in (str(issue.get("message") or ""), str(issue.get("remediation") or ""))
            if part
        )
    return "workflow input validation failed"
