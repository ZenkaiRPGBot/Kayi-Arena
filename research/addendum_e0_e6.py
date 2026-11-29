"""Source-Grounded Addendum Experiments (E0, E1, E2-E6, Structure+Canon, CIs)."""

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
from app.resolution import DecidedBy, MatchResolutionSuccess, resolve_completed_draft
from app.scoring import SCORE_1_0_CONFIG, SCORING_ROLES, classify_rarity_v02
from research.datasets import LoadedNarutoDataset, REPO_ROOT, load_naruto_dataset
from research.policies import DatasetPriors, DisclosureRegime, StrategicPolicy, choose_action
from research.simulator import _ResearchReader


def wilson_ci(wins_plus_half_draws: float, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    p = wins_plus_half_draws / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def _mutual_information(xs: list[Any], ys: list[Any]) -> float:
    n = len(xs)
    if n == 0:
        return 0.0
    cx = Counter(xs)
    cy = Counter(ys)
    cxy = Counter(zip(xs, ys))
    mi = 0.0
    for (x, y), nxy in cxy.items():
        pxy = nxy / n
        px = cx[x] / n
        py = cy[y] / n
        mi += pxy * math.log2(pxy / (px * py))
    return round(mi, 4)


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    return round(num / den, 4) if den > 0 else 0.0


def audit_evidence_coverage() -> dict[str, Any]:
    """Audit evidence coverage across all authoritative Naruto JSON files."""
    raw_files = {
        "initial_60": REPO_ROOT / "data/naruto_evaluated_60_dataset.json",
        "batches_003_004": REPO_ROOT / "data/naruto_expansion_003_004_evaluated_dataset.json",
        "batch_005": REPO_ROOT / "data/naruto_batch_005_audited_evaluations.json",
    }
    evidence_audit: dict[str, Any] = {}
    for label, fp in raw_files.items():
        d = json.loads(fp.read_text(encoding="utf-8"))
        recs = d.get("characters", d.get("records", d.get("evaluations", [])))
        none_c = stub_c = struct_c = verified_c = pos_ab_2 = verified_pos_ab_2 = 0
        for r in recs:
            evs = r.get("evidence") or []
            if not evs:
                none_c += 1
            else:
                if any("recollection" in str(e.get("summary", "")).lower() or "stub" in str(e.get("summary", "")).lower() for e in evs):
                    stub_c += 1
                else:
                    struct_c += 1
                if any(e.get("verified") is True or e.get("verification_status") == "verified" for e in evs):
                    verified_c += 1
                pos_ab = sum(
                    1
                    for e in evs
                    if str(e.get("grade", "")).upper() in {"A", "B"}
                    and "unevidenced" not in str(e.get("summary", "")).lower()
                    and "lack" not in str(e.get("summary", "")).lower()
                )
                ver_pos_ab = sum(
                    1
                    for e in evs
                    if (e.get("verified") is True or e.get("verification_status") == "verified")
                    and str(e.get("grade", "")).upper() in {"A", "B"}
                    and "unevidenced" not in str(e.get("summary", "")).lower()
                    and "lack" not in str(e.get("summary", "")).lower()
                )
                if pos_ab >= 2:
                    pos_ab_2 += 1
                if ver_pos_ab >= 2:
                    verified_pos_ab_2 += 1
        evidence_audit[label] = {
            "total_records": len(recs),
            "none": none_c,
            "stub": stub_c,
            "structured": struct_c,
            "verified": verified_c,
            "pos_grade_ab_ge_2": pos_ab_2,
            "verified_pos_grade_ab_ge_2": verified_pos_ab_2,
        }
    return evidence_audit


def compute_score_1_0_injectivity() -> dict[str, Any]:
    """Compute exact 1-to-1 invertibility of SCORE-1.0 across all 7 roles."""
    injectivity: dict[str, Any] = {}
    for role in SCORING_ROLES:
        rw = SCORE_1_0_CONFIG.weights[role]
        by_score: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for f in range(6):
            for p in range(1, 6):
                sc = round((rw.fit_percent * (20 * f) + rw.power_percent * (20 * p)) / 100.0)
                by_score[sc].append((f, p))
        collisions = {sc: pairs for sc, pairs in by_score.items() if len(pairs) > 1}
        injectivity[role] = {
            "total_pairs": 30,
            "unique_scores": len(by_score),
            "is_1_to_1_invertible": len(collisions) == 0,
            "collision_count": len(collisions),
        }
    return injectivity


def run_e0_and_e1_audit() -> dict[str, Any]:
    """E0 (full evidence coverage, tie rates, depletion, claim checks) + E1 (rarity MI)."""
    evidence_audit = audit_evidence_coverage()

    ds184 = load_naruto_dataset("naruto_184")
    ds236 = load_naruto_dataset("naruto_236")
    per_dataset: dict[str, Any] = {}

    for ds in (ds184, ds236):
        chars = list(ds.characters.values())
        n = len(chars)
        rars = [c.rarity for c in chars]
        rar_num = [RARITY_TIERS.index(c.rarity) for c in chars]
        pwrs = [c.power for c in chars]
        peaks = [max(c.scores.values()) for c in chars]
        breadths = [sum(1 for s in c.scores.values() if s >= 60) for c in chars]
        best_roles = [max(SCORING_ROLES, key=lambda r: c.scores[r]) for c in chars]
        vers_bonuses = [classify_rarity_v02(power=c.power, role_fits=c.fit).versatility_bonus for c in chars]

        role_stats: dict[str, Any] = {}
        for role in SCORING_ROLES:
            fits = [c.fit[role] for c in chars]
            scores = [c.scores[role] for c in chars]
            freq = Counter(scores)
            tie_prob = sum(cnt * cnt for cnt in freq.values()) / (n * n)
            role_stats[role] = {
                "fit_0_share": round(sum(1 for f in fits if f == 0) / n, 4),
                "fit_ge_3_share": round(sum(1 for f in fits if f >= 3) / n, 4),
                "fit_ge_4_share": round(sum(1 for f in fits if f >= 4) / n, 4),
                "tie_pair_probability": round(tie_prob, 4),
                "mi_rarity_fit_ge_3": _mutual_information(rars, [f >= 3 for f in fits]),
            }

        per_dataset[ds.dataset_name] = {
            "count": n,
            "rarity_counts": dict(Counter(rars)),
            "versatility_bonus_nonzero_count": sum(1 for v in vers_bonuses if v > 0),
            "e1_information_content": {
                "mi_rarity_power_bits": _mutual_information(rars, pwrs),
                "mi_rarity_best_role_bits": _mutual_information(rars, best_roles),
                "corr_rarity_peak_score": _pearson(rar_num, peaks),
                "corr_rarity_power": _pearson(rar_num, pwrs),
                "corr_rarity_breadth_ge_60": _pearson(rar_num, breadths),
            },
            "role_stats": role_stats,
        }

    # Check rarity tier depletion across 500 drafts on naruto_60, naruto_184, naruto_236
    depletion: dict[str, Any] = {}
    for ds_name in ("naruto_60", "naruto_184", "naruto_236"):
        ds = load_naruto_dataset(ds_name)
        tier_totals = Counter(c.rarity_id for c in ds.catalog)
        empties = Counter()
        for seed in range(500):
            draw_source = SeededDrawSource(seed=7000 + seed)
            snap = start_draft(
                match_id=f"dep-{seed}",
                players=("A", "B"),
                universe_id=ds_name,
                mode="ranked",
                catalog=ds.catalog,
                rarity_weights=ds.rarity_weights,
                dataset_version=f"{ds_name}-lab",
                draw_source=draw_source,
            ).snapshot
            drawn_tiers = Counter()
            while snap.status is MatchStatus.ACTIVE:
                actor = snap.active_player_id
                assert actor is not None
                snap = shuffle(snap, player_id=actor, expected_revision=snap.revision, draw_source=draw_source).snapshot
                assert snap.held_character is not None
                drawn_tiers[snap.held_character.rarity_id] += 1
                snap = assign_role(snap, player_id=actor, role=snap.remaining_roles()[actor][0], expected_revision=snap.revision).snapshot
            for t, tot in tier_totals.items():
                if drawn_tiers[t] >= tot:
                    empties[t] += 1
        depletion[ds_name] = {
            "tier_pool_counts": dict(tier_totals),
            "tier_emptied_rate_500_drafts": {t: round(empties[t] / 500.0, 4) for t in RARITY_TIERS},
        }

    # E6 Injectivity audit on SCORE-1.0
    injectivity = compute_score_1_0_injectivity()

    return {
        "evidence_audit": evidence_audit,
        "datasets": per_dataset,
        "depletion": depletion,
        "score_1_0_injectivity": injectivity,
    }


def _choose_fair_action(
    snap: Any,
    *,
    player_id: str,
    model: str,
    dataset: LoadedNarutoDataset,
    priors: DatasetPriors,
    rng: random.Random,
    q: float = 1.0,
    use_allocator: bool = False,
    skip_mode: str = "ev",
) -> tuple[str, str | None]:
    """Equivalent-sophistication EV policy across disclosure models M0..M10."""
    remaining = snap.remaining_roles()[player_id]
    assert snap.held_character is not None
    char = dataset.characters[snap.held_character.character_id]
    other_id = [p for p in snap.players if p != player_id][0]
    opp_team = snap.teams[other_id]

    def _est(c: Any, role_title: str) -> float:
        rk = role_title.lower()
        if model == "M0_FULL":
            return float(c.scores[rk])
        if model == "M1_RARITY_ONLY":
            return priors.by_rarity_role[(c.rarity, rk)]
        if model == "M8_STRUCTURE":
            # Knows exact role weights & rarity prior, no per-character Fit
            return priors.by_rarity_role[(c.rarity, rk)]
        if model == "M4_ANSWER_SHEET":
            # Natural >= 4, Workable 2-3, Poor <= 1 + Power band {1-2,3,4-5}
            f_bin = 2 if c.fit[rk] >= 4 else (1 if c.fit[rk] >= 2 else 0)
            p_bin = 0 if c.power <= 2 else (1 if c.power == 3 else 2)
            f_mid = (4.5, 2.5, 0.5)[2 - f_bin]
            p_mid = (1.5, 3.0, 4.5)[p_bin]
            rw = SCORE_1_0_CONFIG.weights[rk]
            return (rw.fit_percent * (20 * f_mid) + rw.power_percent * (20 * p_mid)) / 100.0
        if model == "M10_STRUCTURE_CANON":
            # Noisy Fit>=3 signal at accuracy q + rarity Power prior (proxy for human canon reading)
            true_pos = c.fit[rk] >= 3
            obs_pos = true_pos if rng.random() < q else (not true_pos)
            # Blend rarity prior with Fit>=3 posterior
            f_est = 3.7 if obs_pos else 1.1
            p_est = {"Common": 1.8, "Uncommon": 2.6, "Rare": 3.4, "Epic": 4.2, "Legendary": 4.8}[c.rarity]
            rw = SCORE_1_0_CONFIG.weights[rk]
            return (rw.fit_percent * (20 * f_est) + rw.power_percent * (20 * p_est)) / 100.0
        return priors.mean_role_score[rk]

    est = {r: _est(char, r) for r in remaining}
    best_r = max(remaining, key=lambda r: (est[r], r))

    if snap.can_skip():
        if skip_mode == "always_early":
            return ("skip", None)
        if skip_mode == "ev":
            thresh = 44.0 if snap.skips_remaining[player_id] == 2 else 40.0
            if est[best_r] < thresh:
                return ("skip", None)

    role_vals: dict[str, float] = {}
    for r in remaining:
        our_v = est[r]
        if r in opp_team:
            opp_c = dataset.characters[opp_team[r]]
            opp_v = _est(opp_c, r)
            margin = our_v - opp_v
            role_vals[r] = (1.0 if margin > 0 else (0.5 if margin == 0 else 0.0)) + 0.002 * margin
        else:
            prior = priors.mean_role_score[r.lower()]
            scarcity_bonus = 0.05 if (use_allocator and r.lower() in {"healer", "support"}) else 0.0
            role_vals[r] = 0.5 + 0.015 * (our_v - prior) - scarcity_bonus

    chosen = max(remaining, key=lambda r: (role_vals[r], est[r], r))
    return ("assign", chosen)


def run_fair_comparisons(
    dataset: LoadedNarutoDataset,
    *,
    num_paired_seeds: int = 200,
    base_seed: int = 20_000,
) -> list[dict[str, Any]]:
    """Run phased fair comparisons (E2-E5) with Wilson 95% CIs and seat symmetry."""
    priors = DatasetPriors(dataset)
    pairs = [
        ("M0_FULL_vs_M1_RARITY", "M0_FULL", "M1_RARITY_ONLY", False, "ev"),
        ("M0_FULL_vs_M4_ANSWER_SHEET", "M0_FULL", "M4_ANSWER_SHEET", False, "ev"),
        ("M0_FULL_vs_M10_CANON_q100", "M0_FULL", "M10_STRUCTURE_CANON", False, "ev"),
        ("M0_FULL_vs_M10_CANON_q085", "M0_FULL", "M10_STRUCTURE_CANON", False, "ev"),
        ("M0_FULL_vs_M10_CANON_q070", "M0_FULL", "M10_STRUCTURE_CANON", False, "ev"),
        ("M10_CANON_q085_vs_M4_ANSWER_SHEET", "M10_STRUCTURE_CANON", "M4_ANSWER_SHEET", False, "ev"),
        ("M10_CANON_q085_vs_M1_RARITY", "M10_STRUCTURE_CANON", "M1_RARITY_ONLY", False, "ev"),
        ("SKIP_ev_vs_never_M0", "M0_FULL", "M0_FULL", False, "ev_vs_never"),
        ("ALLOC_scarcity_vs_greedy_M0", "M0_FULL", "M0_FULL", True, "ev"),
    ]

    results: list[dict[str, Any]] = []
    for label, m1, m2, use_alloc, smode in pairs:
        q1 = 0.85 if "M10_CANON_q085" in label and m1 == "M10_STRUCTURE_CANON" else 1.0
        q2 = 0.85 if "q085" in label else (0.70 if "q070" in label else 1.0)
        p1_score = 0.0
        draws = 0
        p1_seat1_wins = 0.0
        p1_seat2_wins = 0.0
        healer_fit0_both = 0
        total_matches = 2 * num_paired_seeds

        for i in range(num_paired_seeds):
            seed = base_seed + i
            for seat_flip in (False, True):
                ds_src = SeededDrawSource(seed=seed)
                rng_a = random.Random(seed * 17 + (2 if seat_flip else 1))
                rng_b = random.Random(seed * 17 + (1 if seat_flip else 2))
                snap = start_draft(
                    match_id=f"fair-{label}-{seed}-{int(seat_flip)}",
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
                        use_allocator=(use_alloc and is_m1),
                        skip_mode=skm,
                    )
                    if act_t == "skip" and snap.can_skip():
                        snap = skip_character(snap, player_id=actor, expected_revision=snap.revision).snapshot
                    else:
                        snap = assign_role(snap, player_id=actor, role=r_id or snap.remaining_roles()[actor][0], expected_revision=snap.revision).snapshot

                out = resolve_completed_draft(snap, _ResearchReader(dataset.records_by_id, dataset.manifest))
                assert isinstance(out, MatchResolutionSuccess)
                # Check Healer-decided-by-Fit-0 rate
                ha = dataset.characters[snap.teams["A"]["Healer"]].fit["healer"]
                hb = dataset.characters[snap.teams["B"]["Healer"]].fit["healer"]
                if ha == 0 and hb == 0:
                    healer_fit0_both += 1

                ov = out.outcome.value
                if ov == "draw":
                    draws += 1
                    p1_score += 0.5
                    if not seat_flip:
                        p1_seat1_wins += 0.5
                    else:
                        p1_seat2_wins += 0.5
                elif (ov == "player_1_win" and not seat_flip) or (ov == "player_2_win" and seat_flip):
                    p1_score += 1.0
                    if not seat_flip:
                        p1_seat1_wins += 1.0
                    else:
                        p1_seat2_wins += 1.0

        ci_lo, ci_hi = wilson_ci(p1_score, total_matches)
        results.append(
            {
                "label": label,
                "matches": total_matches,
                "p1_win_rate": round(p1_score / total_matches, 4),
                "wilson_95_ci": [ci_lo, ci_hi],
                "draw_rate": round(draws / total_matches, 4),
                "seat1_wr": round(p1_seat1_wins / num_paired_seeds, 4),
                "seat2_wr": round(p1_seat2_wins / num_paired_seeds, 4),
                "healer_both_fit0_rate": round(healer_fit0_both / total_matches, 4),
            }
        )
    return results


def main() -> None:
    t0 = time.perf_counter()
    audit = run_e0_and_e1_audit()
    ds236 = load_naruto_dataset("naruto_236")
    fair_236 = run_fair_comparisons(ds236, num_paired_seeds=200)
    elapsed = round(time.perf_counter() - t0, 2)

    out = {
        "runtime_seconds": elapsed,
        "e0_e1_e6_audit": audit,
        "e2_e5_fair_comparisons_naruto_236": fair_236,
    }
    out_path = REPO_ROOT / "research" / "results" / "addendum_e0_e6_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Completed E0-E6 addendum in {elapsed}s")
    print("Evidence audit:", json.dumps(audit["evidence_audit"]))
    print("E1 naruto_236:", json.dumps(audit["datasets"]["naruto_236"]["e1_information_content"]))
    print("Versatility bonus nonzero count (236):", audit["datasets"]["naruto_236"]["versatility_bonus_nonzero_count"])
    print("Depletion naruto_60:", json.dumps(audit["depletion"]["naruto_60"]["tier_emptied_rate_500_drafts"]))
    print("Depletion naruto_236:", json.dumps(audit["depletion"]["naruto_236"]["tier_emptied_rate_500_drafts"]))
    print("Injectivity:", json.dumps(audit["score_1_0_injectivity"]))
    for row in fair_236:
        print(" ", row["label"], f"WR={row['p1_win_rate']:.4f} CI={row['wilson_95_ci']} HealerFit0={row['healer_both_fit0_rate']:.3f}")


if __name__ == "__main__":
    main()
