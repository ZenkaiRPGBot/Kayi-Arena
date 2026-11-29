"""Tests for the isolated Strategic Gameplay & Disclosure Research Lab."""

from __future__ import annotations

from pathlib import Path

from research import (
    DisclosureRegime,
    StrategicPolicy,
    load_naruto_dataset,
    run_head_to_head,
    run_reconstruction_analysis,
)
from research.addendum_e0_e6 import (
    audit_evidence_coverage,
    compute_score_1_0_injectivity,
    wilson_ci,
)
from research.final_validation import (
    analyze_specialist_scarcity,
    reconcile_evidence_corpus,
    run_repeated_outcome_reconstruction,
)
from research.run_experiments import run_all_experiments


def test_naruto_dataset_loading_and_reconstruction() -> None:
    ds60 = load_naruto_dataset("naruto_60")
    ds184 = load_naruto_dataset("naruto_184")
    ds236 = load_naruto_dataset("naruto_236")

    assert len(ds60.characters) == 53
    assert len(ds184.characters) == 184
    assert len(ds236.characters) == 236

    recon = run_reconstruction_analysis(ds236)
    assert recon["character_count"] == 236
    assert 0.5 < recon["power_from_rarity"]["mode_accuracy"] < 1.0
    errs = recon["role_score_reconstruction_error"]
    assert errs["fit_only"]["mae"] < errs["rarity_only"]["mae"]


def test_mirrored_simulation_determinism_and_checkpoints(tmp_path: Path) -> None:
    ds = load_naruto_dataset("naruto_184")
    m1 = run_head_to_head(
        ds,
        label="det_test",
        policy_1=StrategicPolicy.GREEDY_MAX_SCORE,
        regime_1=DisclosureRegime.FULL_CURRENT,
        policy_2=StrategicPolicy.RANDOM,
        regime_2=DisclosureRegime.FULL_CURRENT,
        num_paired_seeds=10,
        base_seed=500,
    )
    m2 = run_head_to_head(
        ds,
        label="det_test",
        policy_1=StrategicPolicy.GREEDY_MAX_SCORE,
        regime_1=DisclosureRegime.FULL_CURRENT,
        policy_2=StrategicPolicy.RANDOM,
        regime_2=DisclosureRegime.FULL_CURRENT,
        num_paired_seeds=10,
        base_seed=500,
    )
    assert m1 == m2
    assert m1.matches == 20
    assert m1.p1_win_rate > m1.p2_win_rate

    summary = run_all_experiments(
        datasets=("naruto_60",),
        num_paired_seeds=5,
        output_dir=tmp_path,
    )
    assert (tmp_path / "naruto_60_checkpoint.json").is_file()
    assert (tmp_path / "summary_results.json").is_file()
    assert summary["datasets"]["naruto_60"]["character_count"] == 53


def test_e0_e1_audit_and_wilson_ci() -> None:
    evidence = audit_evidence_coverage()
    assert evidence["batch_005"]["pos_grade_ab_ge_2"] == 45
    assert evidence["batch_005"]["verified_pos_grade_ab_ge_2"] == 0
    injectivity = compute_score_1_0_injectivity()
    assert injectivity["healer"]["is_1_to_1_invertible"] is True
    assert injectivity["attacker"]["is_1_to_1_invertible"] is False
    lo, hi = wilson_ci(200.0, 400)
    assert 0.44 < lo < 0.50 < hi < 0.56


def test_final_validation_reconciliation_reconstruction_and_scarcity() -> None:
    ev = reconcile_evidence_corpus()
    assert ev["totals"]["corpus_records"] == 260
    assert ev["totals"]["non_held_evaluated"] == 236
    assert ev["initial_60"]["pos_grade_ab_ge_2"] == 9
    assert ev["batch_005"]["pos_grade_ab_ge_2"] == 45

    ds236 = load_naruto_dataset("naruto_236")
    recon = run_repeated_outcome_reconstruction(ds236)
    assert recon["P0_NUMERIC"]["mean_hyps_at_N_1"] < recon["M2b_MARGIN_BANDS"]["mean_hyps_at_N_1"]
    assert recon["M2b_MARGIN_BANDS"]["mean_hyps_at_N_1"] < recon["M1_OUTCOMES_ONLY"]["mean_hyps_at_N_1"]

    scarcity = analyze_specialist_scarcity(ds236)
    assert scarcity["healer"]["p_fit_ge_3_per_draw"] < scarcity["support"]["p_fit_ge_3_per_draw"]
    assert scarcity["healer"]["p_fit_ge_3_per_draw"] < scarcity["strategist"]["p_fit_ge_3_per_draw"]
