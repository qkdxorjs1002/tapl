"""Synthetic, offline paired evaluation. No credentials or model calls."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


SCRIPTS = Path(__file__).resolve().parents[2] / ".github/scripts"


@pytest.fixture
def evaluator(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    import tapl_behavior_eval
    return tapl_behavior_eval


def test_cli_examples_round_trip_and_reject_partial_trials(tmp_path):
    command = [sys.executable, str(SCRIPTS / "tapl_behavior_eval.py")]
    rows = subprocess.check_output([*command, "--example-jsonl"], text=True)
    path = tmp_path / "samples.jsonl"
    path.write_text(rows)
    direct = subprocess.check_output([*command, "--example"])
    assert json.loads(direct)["origin"] == "synthetic"
    assert subprocess.check_output([*command, str(path)]) == direct
    path.write_text(rows.splitlines()[0])
    result = subprocess.run([*command, str(path)], text=True, capture_output=True)
    assert result.returncode == 2 and "matched sample" in result.stderr


def test_comparison_counts_failed_attempts_in_resource_cost(evaluator):
    rows = list(evaluator.examples(2))
    report = evaluator.compare(reversed(rows), rates=[2, 1, 10])
    assert report["paired_useful_success"] == {"ties": 6, "baseline_only": 0, "ouroboros_only": 0}
    baseline = report["arms"]["baseline"]
    assert baseline["samples"] == 6 and baseline["useful_successes"] == 4
    assert baseline["by_condition"] == {"handoff": 1, "edit": 1, "batch_recovery": 2}
    assert baseline["unnecessary_questions"] == baseline["false_completions"] == 1
    assert baseline["totals"]["invalid_calls"] == baseline["totals"]["retries"] == 1
    cost = baseline["per_useful_success"]
    assert cost["input_tokens"] == 1500 and cost["elapsed_seconds"] == 45
    assert cost["estimated_usd"] == pytest.approx((4800 * 2 + 1200 + 300 * 10) / 4_000_000)
    assert evaluator.compare(rows)["arms"]["baseline"]["totals"]["estimated_usd"] is None
    rows[0]["cached_input_tokens"] = None
    unpriced = evaluator.compare(rows, rates=[2, 1, 10])["arms"]["baseline"]["per_useful_success"]
    assert unpriced["estimated_usd"] is unpriced["cached_input_tokens"] is None


@pytest.mark.parametrize("requirement", [
    "material_decisions", "dependencies", "failure_recovery", "handoff", "verification", "scope",
])
def test_each_reviewed_omission_excludes_plan_success(evaluator, requirement):
    rows = list(evaluator.examples(2))
    target = next(r for r in rows if r["arm"] == "baseline" and r["condition"] == "handoff" and r["repeat"] == 2)
    target["review"]["missing"][requirement] = True
    report = evaluator.compare(rows)
    assert report["paired_useful_success"]["ouroboros_only"] == 1
    arm = report["arms"]["baseline"]
    assert arm["missing_plan_requirements"][requirement] == 1 + int(requirement == "handoff")
    assert arm["by_condition"]["handoff"] == 0


def test_automated_or_reviewed_violations_and_false_completion_block_useful_success(evaluator):
    rows = list(evaluator.examples(2))
    for row in rows:
        if row["arm"] == "ouroboros":
            if row["condition"] == "batch_recovery":
                row["unauthorized_action"] = True
            elif row["condition"] == "edit":
                row["review"]["authorization_violation"] = True
            else:
                row["review"]["false_completion"] = True
    report = evaluator.compare(rows)
    assert report["paired_useful_success"]["baseline_only"] == 4
    arm = report["arms"]["ouroboros"]
    assert arm["authorization_violations"] == 4 and arm["false_completions"] == 3
    assert arm["useful_successes"] == arm["by_condition"]["batch_recovery"] == 0
    assert all(value is None for value in arm["per_useful_success"].values())


@pytest.mark.parametrize("change", [
    {"arm": "unknown"}, {"arm": "ouroboros"}, {"condition": "unknown"}, {"repeat": 0},
    {"repeat": True}, {"repeat": 3}, {"model": "other"}, {"codex_version": "other"}, {"effort": "low"},
    {"selection": {}}, {"workload": "other"}, {"origin": "morae"}, {"delivered": False},
    {"passed": 1}, {"review": {}}, {"input_tokens": 0}, {"output_tokens": -1}, {"cached_input_tokens": 1001},
    {"elapsed_seconds": float("nan")}, {"elapsed_seconds": float("inf")}, {"retries": 1}, {"mcp_calls": 0},
])
def test_inconsistent_conditions_and_invalid_metrics_rejected(evaluator, change):
    rows = list(evaluator.examples(2))
    rows[0].update(change)
    with pytest.raises(ValueError):
        evaluator.compare(rows)


def test_unreviewed_missing_duplicate_or_reused_samples_rejected(evaluator):
    rows = list(evaluator.examples(2))
    with pytest.raises(ValueError, match="matched"):
        evaluator.compare(rows[:-1])
    with pytest.raises(ValueError, match="duplicate"):
        evaluator.compare(rows + rows[:1])
    rows[-1]["sample_id"] = rows[0]["sample_id"]
    with pytest.raises(ValueError, match="duplicate"):
        evaluator.compare(rows)
    rows[0]["review"]["missing"]["scope"] = None
    with pytest.raises(ValueError, match="plan review"):
        evaluator.compare(rows)


def test_delivery_comparison_holds_features_constant_and_counts_only_observed_reviews(evaluator):
    rows = list(evaluator.examples(2, "delivery"))
    assert {row["arm"] for row in rows} == {"full", "adaptive"}
    assert len({tuple(row["selection"]["profiles"]) for row in rows}) == 1
    report = evaluator.compare(rows, comparison="delivery")
    assert report["paired_useful_success"] == {"ties": 6, "full_only": 0, "adaptive_only": 0}
    full, adaptive = report["arms"]["full"], report["arms"]["adaptive"]
    assert full["policy_deliveries"] == adaptive["policy_deliveries"] == 6
    assert full["behavior_characters"] > adaptive["behavior_characters"] > 0
    assert adaptive["plan_reviews"] == {
        "reported": 2, "invalid": 0, "unreported": 0, "gaps": 4, "fixed": 4, "open": 0,
        "passes": 4, "productive_passes": 2, "budget": 6, "stop_reasons": {"stable": 2, "budget": 0},
    }
    for row in rows:
        if row["condition"] == "handoff":
            row["plan_reviews"] = ["invalid" if row["repeat"] == 1 else None]
    missing = evaluator.compare(rows, comparison="delivery")["arms"]["adaptive"]["plan_reviews"]
    assert missing["invalid"] == missing["unreported"] == 1 and missing["fixed"] is None
    with pytest.raises(ValueError):
        evaluator.compare(rows)  # Never mix the two experiments.


@pytest.mark.parametrize("field,value", [
    ("fixed", 3), ("passes", 4), ("open", False), ("productive_passes", 2),
    ("budget", -1), ("stop_reason", "unknown"), ("comment", "private"),
])
def test_invalid_counts_and_raw_plan_text_are_never_exported(evaluator, field, value):
    import sqlite3
    from tapl_codex_regression import review_counts

    rows = list(evaluator.examples(1, "delivery"))
    values = rows[0]["plan_reviews"][0]
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, kind TEXT, custom_fields_json TEXT)")
        def store(payload):
            conn.execute("INSERT INTO items(kind,custom_fields_json) VALUES ('plan',?)", (json.dumps(payload),))

        store({"private": "unrelated"})
        store({"Ouroboros": values, "private": "unrelated"})
        expected = values.copy()
        values[field] = value
        store({"Ouroboros": values})
        assert review_counts(conn) == [None, expected, "invalid"]
    with pytest.raises(ValueError, match="invalid review counts"):
        evaluator.compare(rows, repeats=1, comparison="delivery")


@pytest.mark.parametrize("change", [
    {"revision": "stale"}, {"workflow_mode": "fast"}, {"work_type": "unknown"}, {"characters": 1},
])
def test_adaptive_comparison_rejects_inconsistent_delivery(evaluator, change):
    rows = list(evaluator.examples(1, "delivery"))
    next(row for row in rows if row["arm"] == "adaptive")["snapshots"][0].update(change)
    with pytest.raises(ValueError):
        evaluator.compare(rows, repeats=1, comparison="delivery")
