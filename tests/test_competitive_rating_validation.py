"""Tests for offline competitive rating engine validation (no live gameplay changes)."""

from __future__ import annotations

from scripts.validate_competitive_rating_engine import run_validation


def test_offline_rating_validation_on_real_datasets() -> None:
    report = run_validation(matches_per_universe=40)
    assert report["missing_specifications"] == ["Model F", "Model B+"]
    assert set(report["universes"].keys()) == {"naruto", "one_piece"}
    assert report["universes"]["naruto"]["roster_size"] == 236
    assert report["universes"]["one_piece"]["roster_size"] == 178

    for univ in ("naruto", "one_piece"):
        u = report["universes"][univ]
        assert u["matches"] == 40
        assert "glicko1" in u["models"]
        assert "prov_elo" in u["models"]
        assert "elo_k16" in u["models"]

    assert (
        report["farming_30_matches"]["elo_k24"]["diminishing_3_floor25_7d_gain"]
        < report["farming_30_matches"]["elo_k24"]["unrestricted_gain"]
    )
    assert report["forfeits_quitter_delta"]["penalty_only"] < 0.0
    assert report["forfeits_quitter_delta"]["unrated"] > 0.0
