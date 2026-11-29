"""Focused tests for One Piece pre-publication staging validation and balance lab."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.run_one_piece_staging_lab import (
    _load_audited_one_piece,
    _run_staging_import_and_browser_checks,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_PATH = REPO_ROOT / "data" / "audit" / "one_piece_staging_validation_results.json"


def test_one_piece_staging_results_artifact_boundaries_and_metrics() -> None:
    payload = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    boundaries = payload["dataset_boundaries"]
    assert boundaries["original_draft_roster"] == 183
    assert boundaries["audited_candidate_roster"] == 178
    assert boundaries["held_excluded"] == 5
    assert boundaries["corrections_applied"] == 9

    diag = payload["diagnostics"]
    assert diag["count"] == 178
    assert sum(diag["rarity_distribution"].values()) == 178
    assert sum(diag["power_distribution"].values()) == 178
    assert diag["role_stats"]["healer"]["fit_0_count"] == 168

    artwork = payload["artwork_audit"]
    assert artwork["audited_candidates"] == 178
    assert artwork["technically_valid"] == 178
    assert artwork["missing"] == 0
    assert artwork["invalid"] == 0
    assert artwork["duplicates"] == 0

    expected_labels = {
        "EV_vs_RANDOM",
        "GREEDY_vs_RANDOM",
        "EV_vs_GREEDY",
        "COUNTER_vs_GREEDY",
        "SKIP_EV_vs_NO_SKIP",
    }
    expected_tiers = {"Common", "Uncommon", "Rare", "Epic", "Legendary"}
    sims = payload["balance_simulations"]
    assert len(sims) == len(expected_labels)
    assert {sim["label"] for sim in sims} == expected_labels
    for sim in sims:
        assert sim["matches"] == 400
        assert set(sim["tier_depletion_rate"].keys()) == expected_tiers
        assert all(rate == 0.0 for rate in sim["tier_depletion_rate"].values())


def test_one_piece_staging_import_idempotency_rollback_and_browser_isolation() -> None:
    candidates, _ = _load_audited_one_piece()
    assert len(candidates) == 178

    staging = _run_staging_import_and_browser_checks(candidates)
    assert staging["sqlite_first_import"] == {"catalogue": 178, "evaluations": 178}
    assert staging["sqlite_duplicate_catalogue_rejected"] is True
    assert staging["sqlite_idempotent_evaluation_reimport"] == 178
    assert staging["rollback_atomic_ok"] is True
    assert staging["published_staging_version"] == "op-staging-v1"
    assert staging["browser_public_count_when_active"] == 178
    assert staging["e2e_match_completed_id"].startswith("match-")
    assert staging["mongo_fixture_staged_and_published"] == {
        "characters": 178,
        "browser_public_count": 178,
        "dataset_version": "op-mongo-staging-v1",
    }
