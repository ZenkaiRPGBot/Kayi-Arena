"""Tests for offline competitive rating engine validation (no live gameplay changes)."""

from __future__ import annotations

from scripts.validate_competitive_rating_engine import run_validation


def test_offline_rating_validation_on_real_datasets() -> None:
    report = run_validation(matches_per_seed=20, seeds=(101,), players_per_tier=4)
    assert report["initial_rp"] == 1000.0
    assert set(report["universes"].keys()) == {"naruto", "one_piece"}
    assert report["universes"]["naruto"]["roster_size"] == 236
    assert report["universes"]["one_piece"]["roster_size"] == 178

    for univ in ("naruto", "one_piece"):
        u = report["universes"][univ]
        assert u["total_matches"] == 20
        assert set(u["models"].keys()) == {
            "prov_elo",
            "elo_k16",
            "glicko1_m0",
            "glicko1_m10",
            "glicko1_m20",
        }

    assert (
        report["farming_30_matches"]["prov_elo"]["zero_reward_after_3_7d"]
        < report["farming_30_matches"]["prov_elo"]["diminishing_3_floor25_7d"]
        < report["farming_30_matches"]["prov_elo"]["no_restriction"]
    )
    assert report["forfeits_q60"]["prov_elo"]["penalty_only"]["quitter_mean_delta"] < 0.0
    assert report["forfeits_q60"]["prov_elo"]["rated_both"]["quitter_mean_delta"] < 0.0
    assert report["forfeit_at_zero_pair_weight_delta"]["prov_elo"] < 0.0
    assert report["forfeit_at_zero_pair_weight_delta"]["glicko1_m0"] < 0.0
