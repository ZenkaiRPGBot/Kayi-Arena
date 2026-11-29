"""Final Validation, Statistical Integrity, Reconstruction & Scarcity Analysis."""

from __future__ import annotations

import json
import math
import random
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from app.database import DEFAULT_RARITY_WEIGHTS, RARITY_TIERS
from app.engine import MatchStatus, SeededDrawSource, assign_role, shuffle, skip_character, start_draft
from app.resolution import MatchResolutionSuccess, resolve_completed_draft
from app.scoring import SCORE_1_0_CONFIG, SCORING_ROLES
from research.addendum_e0_e6 import _choose_fair_action, wilson_ci
from research.datasets import LoadedNarutoDataset, REPO_ROOT, load_naruto_dataset
from research.policies import DatasetPriors
from research.simulator import _ResearchReader


def reconcile_evidence_corpus() -> dict[str, Any]:
    """Reconcile all 260 corpus records (236 non-held + 24 held) across all 3 schemas."""
    files = {
        "initial_60": REPO_ROOT / "data/naruto_evaluated_60_dataset.json",
        "batches_003_004": REPO_ROOT / "data/naruto_expansion_003_004_evaluated_dataset.json",
        "batch_005": REPO_ROOT / "data/naruto_batch_005_audited_evaluations.json",
    }
    report: dict[str, Any] = {}
    tot_all = tot_non_held = tot_held = 0
    for label, fp in files.items():
        d = json.loads(fp.read_text(encoding="utf-8"))
        recs = d.get("characters", d.get("records", d.get("evaluations", [])))
        held_c = sum(
            1
            for r in recs
            if r.get("held") is True
            or str(r.get("status", "")).lower() == "held"
            or r.get("power") is None
        )
        non_held_c = len(recs) - held_c
        tot_all += len(recs)
        tot_non_held += non_held_c
        tot_held += held_c

        none_c = stub_c = struct_c = verified_c = pos_ab_2 = ver_pos_ab_2 = 0
        for r in recs:
            evs = r.get("evidence") or []
            if not evs:
                none_c += 1
                continue
            # Detect stub schema (003_004 uses lead/check/source_note) vs structured schema
            is_stub = all("lead" in e and "summary" not in e for e in evs) or any(
                "recollection" in str(e.get("summary", "")).lower() for e in evs
            )
            if is_stub:
                stub_c += 1
            else:
                struct_c += 1
            if any(e.get("verified") is True or e.get("verification_status") == "verified" for e in evs):
                verified_c += 1
            pos_ab = 0
            ver_pos_ab = 0
            for e in evs:
                g = str(e.get("grade") or e.get("evidence_grade") or "").upper()
                summ = str(e.get("summary", "")).lower()
                is_pos = g in {"A", "B"} and "unevidenced" not in summ and "lack" not in summ
                if is_pos:
                    pos_ab += 1
                    if e.get("verified") is True or e.get("verification_status") == "verified":
                        ver_pos_ab += 1
            if pos_ab >= 2:
                pos_ab_2 += 1
            if ver_pos_ab >= 2:
                ver_pos_ab_2 += 1

        report[label] = {
            "total_records": len(recs),
            "non_held": non_held_c,
            "held": held_c,
            "evidence_none": none_c,
            "evidence_stub": stub_c,
            "evidence_structured": struct_c,
            "evidence_verified": verified_c,
            "pos_grade_ab_ge_2": pos_ab_2,
            "verified_pos_grade_ab_ge_2": ver_pos_ab_2,
        }

    report["totals"] = {
        "corpus_records": tot_all,
        "non_held_evaluated": tot_non_held,
        "held_in_dataset_files": tot_held,
        "batch_005_separate_held_file": 10,
    }
    return report


def run_paired_statistical_comparisons(
    dataset: LoadedNarutoDataset,
    *,
    num_paired_seeds: int = 200,
    base_seed: int = 30_000,
    equivalence_margin: float = 0.05,
) -> list[dict[str, Any]]:
    """Paired-seed + cluster bootstrap CIs with separate W/L/D and effect sizes."""
    priors = DatasetPriors(dataset)
    pairs = [
        ("M0_FULL_vs_M1_RARITY", "M0_FULL", "M1_RARITY_ONLY", "ev"),
        ("M0_FULL_vs_M4_ANSWER_SHEET", "M0_FULL", "M4_ANSWER_SHEET", "ev"),
        ("M0_FULL_vs_M10_CANON_q100", "M0_FULL", "M10_STRUCTURE_CANON", "ev"),
        ("M0_FULL_vs_M10_CANON_q085", "M0_FULL", "M10_STRUCTURE_CANON", "ev"),
        ("M10_CANON_q085_vs_M4_ANSWER_SHEET", "M10_STRUCTURE_CANON", "M4_ANSWER_SHEET", "ev"),
        ("SKIP_ev_vs_never_M0", "M0_FULL", "M0_FULL", "ev_vs_never"),
    ]
    boot_rng = random.Random(20261129)
    out_rows: list[dict[str, Any]] = []

    for label, m1, m2, smode in pairs:
        q1 = 0.85 if "M10_CANON_q085" in label and m1 == "M10_STRUCTURE_CANON" else 1.0
        q2 = 0.85 if "q085" in label else 1.0
        wins = losses = draws = 0
        seed_scores: list[float] = []

        for i in range(num_paired_seeds):
            seed = base_seed + i
            pair_sum = 0.0
            for seat_flip in (False, True):
                ds_src = SeededDrawSource(seed=seed)
                rng_a = random.Random(seed * 19 + (2 if seat_flip else 1))
                rng_b = random.Random(seed * 19 + (1 if seat_flip else 2))
                snap = start_draft(
                    match_id=f"stat-{label}-{seed}-{int(seat_flip)}",
                    players=("A", "B"),
                    universe_id=dataset.dataset_name,
                    mode="ranked",
                    catalog=dataset.catalog,
                    rarity_weights=dataset.rarity_weights,
                    dataset_version=dataset.manifest.dataset_version,
                    draw_source=ds_src,
                ).snapshot

                while snap.status is MatchStatus.ACTIVE:
                    actor = snap.active_player_id
                    assert actor is not None
                    snap = shuffle(snap, player_id=actor, expected_revision=snap.revision, draw_source=ds_src).snapshot
                    is_m1 = (actor == "A") if not seat_flip else (actor == "B")
                    mod = m1 if is_m1 else m2
                    qv = q1 if is_m1 else q2
                    skm = "never" if (smode == "ev_vs_never" and not is_m1) else "ev"
                    act_t, r_id = _choose_fair_action(
                        snap,
                        player_id=actor,
                        model=mod,
                        dataset=dataset,
                        priors=priors,
                        rng=rng_a if actor == "A" else rng_b,
                        q=qv,
                        skip_mode=skm,
                    )
                    if act_t == "skip" and snap.can_skip():
                        snap = skip_character(snap, player_id=actor, expected_revision=snap.revision).snapshot
                    else:
                        snap = assign_role(snap, player_id=actor, role=r_id or snap.remaining_roles()[actor][0], expected_revision=snap.revision).snapshot

                res = resolve_completed_draft(snap, _ResearchReader(dataset.records_by_id, dataset.manifest))
                assert isinstance(res, MatchResolutionSuccess)
                ov = res.outcome.value
                if ov == "draw":
                    draws += 1
                    pair_sum += 0.5
                elif (ov == "player_1_win" and not seat_flip) or (ov == "player_2_win" and seat_flip):
                    wins += 1
                    pair_sum += 1.0
                else:
                    losses += 1
            seed_scores.append(pair_sum / 2.0)

        total = 2 * num_paired_seeds
        mean_exp = sum(seed_scores) / num_paired_seeds
        var_paired = sum((x - mean_exp) ** 2 for x in seed_scores) / max(1, num_paired_seeds - 1)
        se_paired = math.sqrt(var_paired / num_paired_seeds)
        paired_ci = [round(mean_exp - 1.96 * se_paired, 4), round(mean_exp + 1.96 * se_paired, 4)]

        # Cluster bootstrap over paired seeds (1,000 resamples)
        boot_means: list[float] = []
        for _ in range(1000):
            s = sum(seed_scores[boot_rng.randrange(num_paired_seeds)] for _ in range(num_paired_seeds)) / num_paired_seeds
            boot_means.append(s)
        boot_means.sort()
        boot_ci = [round(boot_means[25], 4), round(boot_means[975], 4)]
        w_ci = list(wilson_ci(wins + 0.5 * draws, total))
        eq_lo, eq_hi = 0.5 - equivalence_margin, 0.5 + equivalence_margin
        within_eq = paired_ci[0] >= eq_lo and paired_ci[1] <= eq_hi

        out_rows.append(
            {
                "label": label,
                "paired_seeds": num_paired_seeds,
                "total_matches": total,
                "wins": wins,
                "losses": losses,
                "draws": draws,
                "expected_score": round(mean_exp, 4),
                "effect_size_vs_0_5": round(mean_exp - 0.5, 4),
                "paired_95_ci": paired_ci,
                "cluster_bootstrap_95_ci": boot_ci,
                "naive_wilson_95_ci": w_ci,
                "equivalence_margin": equivalence_margin,
                "equivalent_within_margin": within_eq,
            }
        )
    return out_rows


def run_repeated_outcome_reconstruction(dataset: LoadedNarutoDataset) -> dict[str, Any]:
    """Measure surviving (Power, Fit_r) hypothesis counts across N observed matches."""
    # Precompute SCORE-1.0 table for all 30 (Power, Fit) pairs per role
    all_pairs = [(p, f) for p in range(1, 6) for f in range(6)]
    score_table: dict[str, dict[tuple[int, int], int]] = {}
    for role in SCORING_ROLES:
        rw = SCORE_1_0_CONFIG.weights[role]
        score_table[role] = {
            (p, f): round((rw.fit_percent * (20 * f) + rw.power_percent * (20 * p)) / 100.0)
            for p, f in all_pairs
        }

    rng = random.Random(20261129)
    chars = list(dataset.characters.values())
    sample_chars = chars[:40]  # Deterministic 40-character benchmark slice
    checkpoints_n = (1, 5, 10, 25, 50, 100)
    results: dict[str, dict[str, float]] = {}

    for mode in ("P0_NUMERIC", "M1_OUTCOMES_ONLY", "M2b_MARGIN_BANDS"):
        surv_by_n: dict[int, list[int]] = {n: [] for n in checkpoints_n}
        for c in sample_chars:
            others = [x for x in chars if x.character_id != c.character_id]
            role = max(SCORING_ROLES, key=lambda r: c.scores[r])
            true_score = c.scores[role]
            hyps = set(all_pairs)
            for match_idx in range(1, 101):
                opp = rng.choice(others)
                opp_score = opp.scores[role]
                margin = true_score - opp_score
                if mode == "P0_NUMERIC":
                    hyps = {pf for pf in hyps if score_table[role][pf] == true_score}
                elif mode == "M1_OUTCOMES_ONLY":
                    # Passive observer knows opponent's rarity-prior score range or observed outcome
                    # Use exact opponent score under R-F/known-anchor or expected bounds
                    if margin > 0:
                        hyps = {pf for pf in hyps if score_table[role][pf] > opp_score}
                    elif margin == 0:
                        hyps = {pf for pf in hyps if score_table[role][pf] == opp_score}
                    else:
                        hyps = {pf for pf in hyps if score_table[role][pf] < opp_score}
                else:  # M2b_MARGIN_BANDS: Close <= 10, Clear 11..39, Dominant >= 40
                    abs_m = abs(margin)
                    band = 0 if abs_m == 0 else (1 if abs_m <= 10 else (2 if abs_m <= 39 else 3))
                    def _band_ok(s: int) -> bool:
                        dm = s - opp_score
                        if dm == 0:
                            return margin == 0
                        if (dm > 0) != (margin > 0):
                            return False
                        am = abs(dm)
                        b = 1 if am <= 10 else (2 if am <= 39 else 3)
                        return b == band
                    hyps = {pf for pf in hyps if _band_ok(score_table[role][pf])}
                if match_idx in surv_by_n:
                    surv_by_n[match_idx].append(len(hyps))
        results[mode] = {
            f"mean_hyps_at_N_{n}": round(sum(vals) / len(vals), 3)
            for n, vals in surv_by_n.items()
        }
    return results


def analyze_specialist_scarcity(dataset: LoadedNarutoDataset) -> dict[str, Any]:
    """Compute rarity-weighted specialist draw probabilities for Healer, Support, Strategist."""
    chars = list(dataset.characters.values())
    by_tier: dict[str, list[Any]] = defaultdict(list)
    for c in chars:
        by_tier[c.rarity].append(c)

    active_weight_sum = sum(DEFAULT_RARITY_WEIGHTS[t] for t in by_tier if by_tier[t])
    role_scarcity: dict[str, Any] = {}
    for role in ("healer", "support", "strategist"):
        fit_probs = {k: 0.0 for k in range(6)}
        for tier, tchars in by_tier.items():
            if not tchars:
                continue
            tier_p = DEFAULT_RARITY_WEIGHTS[tier] / active_weight_sum
            for c in tchars:
                fit_probs[c.fit[role]] += tier_p / len(tchars)
        p_ge_3 = sum(fit_probs[k] for k in range(3, 6))
        p_ge_4 = sum(fit_probs[k] for k in range(4, 6))
        # Probability of drawing >=1 viable specialist (Fit>=3) in 7 draws (+2 skips = 9 max)
        p_at_least_1_in_7 = 1.0 - (1.0 - p_ge_3) ** 7
        p_at_least_1_in_9 = 1.0 - (1.0 - p_ge_3) ** 9
        role_scarcity[role] = {
            "rarity_weighted_fit_probs": {str(k): round(v, 4) for k, v in fit_probs.items()},
            "p_fit_ge_3_per_draw": round(p_ge_3, 4),
            "p_fit_ge_4_per_draw": round(p_ge_4, 4),
            "p_at_least_one_fit_ge_3_in_7_draws": round(p_at_least_1_in_7, 4),
            "p_at_least_one_fit_ge_3_in_9_draws": round(p_at_least_1_in_9, 4),
        }
    return role_scarcity


def main() -> None:
    t0 = time.perf_counter()
    ev_recon = reconcile_evidence_corpus()
    ds184 = load_naruto_dataset("naruto_184")
    ds236 = load_naruto_dataset("naruto_236")
    stats_236 = run_paired_statistical_comparisons(ds236, num_paired_seeds=200)
    recon_236 = run_repeated_outcome_reconstruction(ds236)
    scarcity_184 = analyze_specialist_scarcity(ds184)
    scarcity_236 = analyze_specialist_scarcity(ds236)
    elapsed = round(time.perf_counter() - t0, 2)

    payload = {
        "runtime_seconds": elapsed,
        "evidence_reconciliation": ev_recon,
        "paired_statistical_comparisons_naruto_236": stats_236,
        "repeated_outcome_reconstruction_naruto_236": recon_236,
        "specialist_scarcity": {
            "naruto_184": scarcity_184,
            "naruto_236": scarcity_236,
        },
    }
    out_path = REPO_ROOT / "research" / "results" / "final_validation_results.json"
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Completed final validation in {elapsed}s")
    print("Evidence totals:", json.dumps(ev_recon["totals"]))
    print("Initial 60 evidence:", json.dumps(ev_recon["initial_60"]))
    print("003_004 evidence:", json.dumps(ev_recon["batches_003_004"]))
    print("Batch 005 evidence:", json.dumps(ev_recon["batch_005"]))
    print("Reconstruction mean hyps:", json.dumps(recon_236))
    print("Healer scarcity 236:", json.dumps(scarcity_236["healer"]))
    for row in stats_236:
        print(
            " ",
            row["label"],
            f"W/L/D={row['wins']}/{row['losses']}/{row['draws']}",
            f"exp={row['expected_score']}",
            f"pairedCI={row['paired_95_ci']}",
            f"bootCI={row['cluster_bootstrap_95_ci']}",
            f"eq={row['equivalent_within_margin']}",
        )


if __name__ == "__main__":
    main()
