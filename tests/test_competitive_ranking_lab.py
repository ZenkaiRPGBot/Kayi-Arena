"""Focused tests for Competitive Ranking Research Lab models, results, and ledger checks."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.competitive_ranking_models import verify_published_worked_examples
from scripts.run_competitive_ranking_lab import run_part_f_architecture_ledger_tests

REPO_ROOT = Path(__file__).resolve().parents[1]
RESULTS_PATH = REPO_ROOT / "data" / "audit" / "competitive_ranking_lab_results.json"


def test_glicko_worked_examples_and_non_zero_sum() -> None:
    res = verify_published_worked_examples()
    assert abs(res["glicko1_worked_example"]["r"] - 1464.11) < 0.2
    assert abs(res["glicko1_worked_example"]["rd"] - 151.4) < 0.1
    assert abs(res["glicko2_worked_example"]["r"] - 1464.05) < 0.2
    assert abs(res["glicko2_worked_example"]["rd"] - 151.52) < 0.1
    assert abs(res["glicko2_worked_example"]["sigma"] - 0.06) < 0.001
    # Unequal RD must not be zero-sum
    assert res["unequal_rd_non_zero_sum"]["sum_deltas"] > 100.0


def test_competitive_ranking_lab_results_artifact_complete() -> None:
    data = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    assert len(data["part_b_synthetic_population"]["E1_skill_recovery"]) == 7
    assert len(data["part_b_synthetic_population"]["E2_newcomer_stabilization"]) == 3
    assert len(data["part_b_synthetic_population"]["E8_learning_and_volatility"]) == 3
    assert data["part_c_drafting_engine"]["naruto"]["roster_size"] == 236
    assert data["part_c_drafting_engine"]["one_piece"]["roster_size"] == 178
    assert len(data["part_d_multi_universe"]["E5_multi_universe"]) == 12
    assert len(data["part_e_abuse_eligibility_bands_init"]["E4_forfeit_treatments"]) == 3
    assert len(data["part_e_abuse_eligibility_bands_init"]["E4_repeated_opponent_vs_honest"]) == 3
    assert len(data["part_e_abuse_eligibility_bands_init"]["E9_historical_init"]) == 4


def test_part_f_ledger_idempotency_crash_repair_and_determinism() -> None:
    res1 = run_part_f_architecture_ledger_tests()
    res2 = run_part_f_architecture_ledger_tests()
    assert res1["idempotent_duplicate_ignored"] is True
    assert res1["crash_repair_matches_replay"] is True
    assert res1["friendly_with_affects_rating_ignored"] is True
    assert len(res1["ledger_sha256"]) == 64
    assert res1["ledger_sha256"] == res2["ledger_sha256"]
