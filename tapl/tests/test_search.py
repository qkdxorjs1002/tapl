from __future__ import annotations

import tempfile
from pathlib import Path

from taplctl import db, embeddings
from taplctl.application import WorkflowApplication


def workspace(tmp: str, *, mode: str = "bm25") -> WorkflowApplication:
    root = Path(tmp) / "workspace"
    (root / ".git").mkdir(parents=True)
    config_path = root / ".tapl" / "config.toml"
    config_path.parent.mkdir()
    config_path.write_text(f'[search]\nmode = "{mode}"\n', encoding="utf-8")
    db.initialize_workspace(root)
    app = WorkflowApplication(root)
    app.summarize_run("Test search ranking")
    return app


def add_plan(
    app: WorkflowApplication,
    plan_id: str,
    title: str,
    *,
    summary: str | None = None,
) -> None:
    app.apply_plan(
        plan_id,
        title=title,
        summary=summary,
        status="Finalized",
    )


def result_ids(app: WorkflowApplication, query: str) -> list[str]:
    return [item["stable_id"] for item in app.search_history(query)["results"]]


def test_bm25_search_ranks_exact_token_before_prefix_match() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = workspace(tmp)
        add_plan(app, "PLAN-001", "Lightweight search plan")
        add_plan(app, "PLAN-002", "Light search plan")

        assert result_ids(app, "light") == ["PLAN-002", "PLAN-001"]


def test_bm25_search_weights_title_above_body() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = workspace(tmp)
        add_plan(app, "PLAN-001", "Other plan", summary="Improve search ranking")
        add_plan(app, "PLAN-002", "Search ranking", summary="Other details")

        assert result_ids(app, "search") == ["PLAN-002", "PLAN-001"]


def test_bm25_search_uses_precision_tiers_without_dropping_partial_matches() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = workspace(tmp)
        add_plan(app, "PLAN-001", "Search rank")
        add_plan(app, "PLAN-002", "Rank details for search")
        add_plan(app, "PLAN-003", "Searching rankings")
        add_plan(app, "PLAN-004", "Search notes")

        assert result_ids(app, "search rank") == [
            "PLAN-001",
            "PLAN-002",
            "PLAN-003",
            "PLAN-004",
        ]


def test_hybrid_search_preserves_improved_bm25_order_without_semantic_hits(monkeypatch) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        app = workspace(tmp, mode="hybrid")
        add_plan(app, "PLAN-001", "Lightweight search plan")
        add_plan(app, "PLAN-002", "Light search plan")
        monkeypatch.setattr(embeddings, "semantic_search", lambda *args, **kwargs: [])

        result = app.search_history("light")

        assert result["mode"] == "hybrid"
        assert [item["stable_id"] for item in result["results"]] == ["PLAN-002", "PLAN-001"]


def test_literal_identifier_beats_fts_token_matches_before_limit(monkeypatch) -> None:
    for mode in ("bm25", "word", "hybrid"):
        with tempfile.TemporaryDirectory() as tmp:
            app = workspace(tmp, mode=mode)
            add_plan(app, "PLAN-001", "Command details", summary=(
                "Use `export-archive`, TAPL_FINISH_ARCHIVE, expected_run_id를 or --run-id. " + "details " * 40
            ))
            add_plan(app, "PLAN-002", "Export archive tapl finish archive expected run id")
            add_plan(app, "PLAN-003", "export-archive-test tapl_finish_archive_v2 expected_run_idx --run-id-other")
            add_plan(app, "PLAN-004", "expectedXrunXid")
            with app._connection() as conn:
                semantic = [db.search_row(row, "semantic") for row in conn.execute(
                    "SELECT *, 0.1 AS score FROM items ORDER BY stable_id DESC"
                )]
            monkeypatch.setattr(embeddings, "semantic_search", lambda *a, **kw: semantic)
            for term in ("export-archive", "tapl_finish_archive", "expected_run_id", "--run-id"):
                hit, = app.search_history(term, limit=1)["results"]
                assert hit["stable_id"] == "PLAN-001"
                assert hit["exact_identifier"]
            if mode == "word":
                assert "PLAN-004" not in result_ids(app, "expected_run_id")
            assert not any(r.get("exact_identifier") for r in app.search_history("export archive")["results"])


def test_literal_priority_survives_federation_and_respects_zero_text_weight() -> None:
    near = {"id": 1, "stable_id": "PLAN-001"}
    exact = {"id": 2, "stable_id": "PLAN-002", "exact_identifier": True}
    hit, = embeddings.federated_results([("a.db", [near]), ("z.db", [exact])], limit=1)
    assert hit["source_db"] == "z.db"
    semantic_only = embeddings.hybrid_results([near], [exact], limit=1, semantic_ratio=1)
    assert semantic_only[0]["id"] == 1
