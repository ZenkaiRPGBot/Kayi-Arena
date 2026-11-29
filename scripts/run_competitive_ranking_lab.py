"""Competitive Ranking Research Lab — Reproducible Experiments (E1–E10).

Evaluates candidate rating systems (Elo, Provisional Elo, Glicko-1, Glicko-2,
TrueSkill-1v1, Batch BT MAP, and Multi-Universe Hybrid) across:
- Worked examples & numerical stability
- Synthetic population sweeps (skill recovery, luck, newcomer stabilization, learning, drift)
- Actual Kayi Arena drafting-engine experiments (Naruto 236 & Audited One Piece 178)
- Multi-universe fragmentation & transfer (Global vs Independent vs Global+Offset)
- Outcome, forfeit & repeated-opponent abuse vs honest cliques
- Rank band calibration, hysteresis & historical initialization
- Ledger & architecture functional verification (SQLite & Mongo semantics)
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.competitive.eligibility import classify_competitive_result
from app.competitive.events import CompetitiveResultEvent, build_competitive_result_events
from app.competitive.simulation import SyntheticMatch, run_offline_simulation
from app.database import DEFAULT_RARITY_WEIGHTS, RARITY_TIERS
from app.engine import CatalogEntry, MatchStatus, SeededDrawSource, assign_role, shuffle, skip_character, start_draft
from app.matches.models import MatchLifecycleStatus
from app.resolution import MatchResolutionSuccess, resolve_completed_draft
from app.scoring import (
    DatasetKind,
    DatasetRecord,
    GoverningVersions,
    RatingInput,
    RecordStatus,
    SCORE_1_0_CONFIG,
    SCORING_ROLES,
    build_signed_manifest,
    score_record,
)
from scripts.competitive_ranking_models import (
    EloFormula,
    Glicko1Formula,
    Glicko2Formula,
    GlobalPlusOffsetGlicko1,
    PairWeightTracker,
    ProvisionalEloFormula,
    TrueSkill1v1Formula,
    fit_bradley_terry_map,
    glicko1_update_player,
    verify_published_worked_examples,
)


def _rank_list(vals: list[float]) -> list[float]:
    n = len(vals)
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def _spearman(x: list[float], y: list[float]) -> float:
    n = len(x)
    if n < 2:
        return 0.0
    rx = _rank_list(x)
    ry = _rank_list(y)
    mx = sum(rx) / n
    my = sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx <= 1e-12 or dy <= 1e-12:
        return 0.0
    return num / (dx * dy)


def _mean_ci(vals: list[float]) -> tuple[float, list[float]]:
    n = len(vals)
    if n == 0:
        return (0.0, [0.0, 0.0])
    m = sum(vals) / n
    if n == 1:
        return (round(m, 4), [round(m, 4), round(m, 4)])
    var = sum((v - m) ** 2 for v in vals) / (n - 1)
    se = math.sqrt(var / n)
    return (round(m, 4), [round(m - 1.96 * se, 4), round(m + 1.96 * se, 4)])


def _sigmoid(x: float) -> float:
    x = max(-20.0, min(20.0, x))
    return 1.0 / (1.0 + math.exp(-x))


def _c_for_p1(p1: float) -> float:
    return math.log(p1 / (1.0 - p1))


def _make_event(
    mid: str,
    p1: str,
    p2: str,
    winner: str | None,
    ts: float,
    *,
    universe: str = "naruto",
    reason: str = "normal_matchup_count",
) -> CompetitiveResultEvent:
    loser = None if winner is None else (p2 if winner == p1 else p1)
    cat = "ranked_draw" if winner is None else ("ranked_win" if winner == p1 else "ranked_loss")
    return CompetitiveResultEvent(
        event_id=mid,
        match_id=mid,
        universe_id=universe,
        game_mode="ranked",
        participants=(p1, p2),
        winner_id=winner,
        loser_id=loser,
        outcome_reason=reason,
        completed_at=ts,
        dataset_version="synthetic",
        scoring_version="SCORE-1.0",
        resolution_version="RES-1.0",
        team_scores=(None, None),
        role_matchups=(),
        category=cat,
        ranking_eligible=True,
        statistics_eligible=True,
    )


def _generate_synthetic_events(
    *,
    n_players: int,
    matches_per_player: int,
    p1_prob: float,
    seed: int,
    activity_sigma: float = 0.8,
    draw_prob: float = 0.03,
) -> tuple[tuple[str, ...], dict[str, float], list[CompetitiveResultEvent]]:
    rng_skill = random.Random(seed)
    rng_sched = random.Random(seed + 10_000)
    rng_out = random.Random(seed + 20_000)

    pids = tuple(f"p{i:03d}" for i in range(n_players))
    skills = {pid: rng_skill.gauss(0.0, 1.0) for pid in pids}
    rates = [math.exp(rng_sched.gauss(0.0, activity_sigma)) for _ in pids]
    total_matches = (n_players * matches_per_player) // 2
    c_val = _c_for_p1(p1_prob)

    events: list[CompetitiveResultEvent] = []
    for m_idx in range(total_matches):
        a = rng_sched.choices(pids, weights=rates, k=1)[0]
        b = rng_sched.choices(pids, weights=rates, k=1)[0]
        while b == a:
            b = rng_sched.choices(pids, weights=rates, k=1)[0]
        if rng_out.random() < draw_prob:
            w = None
        else:
            prob_a = _sigmoid(c_val * (skills[a] - skills[b]))
            w = a if rng_out.random() < prob_a else b
        events.append(_make_event(f"m-{seed}-{m_idx:05d}", a, b, w, float((m_idx + 1) * 3600)))
    return pids, skills, events


def run_part_a_worked_examples_and_perf() -> dict[str, Any]:
    we = verify_published_worked_examples()

    # Simultaneous vs sequential period update comparison on 3-match burst
    opps = [(1400.0, 80.0, 1.0, 1.0), (1550.0, 80.0, 0.0, 1.0), (1650.0, 80.0, 1.0, 1.0)]
    r_sim, rd_sim = glicko1_update_player(1500.0, 250.0, opps, rd_floor=50.0)
    r_seq, rd_seq = 1500.0, 250.0
    for opp in opps:
        r_seq, rd_seq = glicko1_update_player(r_seq, rd_seq, [opp], rd_floor=50.0)

    # 100k-event throughput benchmark for Glicko-1
    pids, _, events = _generate_synthetic_events(n_players=200, matches_per_player=1000, p1_prob=0.65, seed=999)
    f = Glicko1Formula()
    st = f.initial_state(pids)
    t0 = time.perf_counter()
    for ev in events:
        f.apply(st, ev)
    dt = max(1e-6, time.perf_counter() - t0)

    return {
        **we,
        "simultaneous_vs_sequential_3match": {
            "simultaneous": {"r": round(r_sim, 2), "rd": round(rd_sim, 2)},
            "sequential": {"r": round(r_seq, 2), "rd": round(rd_seq, 2)},
        },
        "throughput_100k_events": {
            "events": len(events),
            "seconds": round(dt, 3),
            "events_per_sec": round(len(events) / dt, 1),
        },
    }


def run_part_b_synthetic_population() -> dict[str, Any]:
    # E1: Skill-order recovery across N, p1, matches_per_player
    e1_rows: list[dict[str, Any]] = []
    systems = {
        "S1_Elo_K16": lambda: EloFormula(k=16.0),
        "S1_Elo_K32": lambda: EloFormula(k=32.0),
        "S2_ProvElo": lambda: ProvisionalEloFormula(),
        "S3_Glicko1": lambda: Glicko1Formula(initial_rd=250.0, rd_floor=50.0, provisional_delta_cap=150.0),
        "S4_Glicko2": lambda: Glicko2Formula(initial_rd=250.0, tau=0.5, rd_floor=50.0),
        "S5_TrueSkill": lambda: TrueSkill1v1Formula(),
    }
    reps = 40
    for n_players, p1_prob, mpp in (
        (30, 0.58, 50),
        (30, 0.65, 25),
        (30, 0.65, 50),
        (30, 0.65, 100),
        (30, 0.75, 50),
        (16, 0.65, 50),
        (60, 0.65, 50),
    ):
        per_sys: dict[str, list[float]] = {k: [] for k in systems}
        per_sys["S6_BT_MAP"] = []
        top_q_g1: list[float] = []
        cov_g1: list[float] = []
        logloss_g1: list[float] = []
        acc_g1: list[float] = []

        for r in range(reps):
            seed = 1000 + n_players * 100 + int(p1_prob * 100) * 10 + mpp + r
            pids, skills, events = _generate_synthetic_events(
                n_players=n_players, matches_per_player=mpp, p1_prob=p1_prob, seed=seed
            )
            split = int(0.8 * len(events))
            train_ev, test_ev = events[:split], events[split:]
            truth_vec = [skills[pid] for pid in pids]
            q_k = max(1, n_players // 4)
            true_top = {pid for pid, _ in sorted(skills.items(), key=lambda kv: kv[1], reverse=True)[:q_k]}

            for sname, ctor in systems.items():
                f = ctor()
                st = f.initial_state(pids)
                for ev in train_ev:
                    f.apply(st, ev)
                est = [st[pid].rating for pid in pids]
                per_sys[sname].append(_spearman(truth_vec, est))

                if sname == "S3_Glicko1":
                    est_top = {pid for pid, _ in sorted(st.items(), key=lambda kv: kv[1].rating, reverse=True)[:q_k]}
                    top_q_g1.append(len(true_top & est_top) / q_k)
                    # Interval coverage after rescaling true skills to pool mean/sd
                    c_val = _c_for_p1(p1_prob)
                    scale = 400.0 / math.log(10.0)
                    implied = {pid: 1500.0 + scale * c_val * skills[pid] for pid in pids}
                    cov = sum(
                        1 for pid in pids if abs(st[pid].rating - implied[pid]) <= 2.0 * st[pid].rd
                    ) / n_players
                    cov_g1.append(cov)
                    # Held-out accuracy and logloss
                    ll_sum = 0.0
                    hits = 0
                    for ev in test_ev:
                        a, b = ev.participants
                        p_hat = max(1e-6, min(1.0 - 1e-6, f.expected_score(st[a].rating, st[a].rd, st[b].rating, st[b].rd)))
                        y = 0.5 if ev.winner_id is None else (1.0 if ev.winner_id == a else 0.0)
                        ll_sum += -(y * math.log(p_hat) + (1.0 - y) * math.log(1.0 - p_hat))
                        if ev.winner_id is not None and ((p_hat >= 0.5 and ev.winner_id == a) or (p_hat < 0.5 and ev.winner_id == b)):
                            hits += 1
                    decided_n = sum(1 for ev in test_ev if ev.winner_id is not None)
                    logloss_g1.append(ll_sum / max(1, len(test_ev)))
                    acc_g1.append(hits / max(1, decided_n))

            bt = fit_bradley_terry_map(train_ev, pids)
            per_sys["S6_BT_MAP"].append(_spearman(truth_vec, [bt[pid] for pid in pids]))

        e1_rows.append(
            {
                "N": n_players,
                "p1": p1_prob,
                "matches_per_player": mpp,
                "training_matches_per_player": round(0.8 * mpp, 1),
                "spearman": {k: _mean_ci(v)[0] for k, v in per_sys.items()},
                "glicko1_spearman_ci": _mean_ci(per_sys["S3_Glicko1"])[1],
                "glicko1_top_quartile_precision": _mean_ci(top_q_g1)[0],
                "glicko1_2rd_coverage": _mean_ci(cov_g1)[0],
                "glicko1_heldout_accuracy": _mean_ci(acc_g1)[0],
                "glicko1_heldout_logloss": _mean_ci(logloss_g1)[0],
            }
        )

    # E2: Newcomer stabilization (+1.5, 0, -1.5 SD) into settled 30-player pool
    e2_rows: list[dict[str, Any]] = []
    for label, skill_sd in (("strong_+1.5SD", 1.5), ("avg_0SD", 0.0), ("weak_-1.5SD", -1.5)):
        conv_g1: list[float] = []
        conv_elo: list[float] = []
        never_g1 = 0
        never_elo = 0
        first_jump_g1: list[float] = []
        vet_harm_g1: list[float] = []
        for r in range(50):
            rng = random.Random(5000 + r)
            pids, skills, events = _generate_synthetic_events(n_players=30, matches_per_player=60, p1_prob=0.65, seed=6000 + r)
            g1 = Glicko1Formula(initial_rd=250.0, rd_floor=50.0, provisional_delta_cap=150.0)
            elo = EloFormula(k=24.0)
            st_g1 = g1.initial_state(pids)
            st_elo = elo.initial_state(pids)
            for ev in events:
                g1.apply(st_g1, ev)
                elo.apply(st_elo, ev)

            new_id = "newcomer"
            c_val = _c_for_p1(0.65)
            scale = 400.0 / math.log(10.0)
            implied_new = 1500.0 + scale * c_val * skill_sd
            tol = 0.5 * scale * c_val  # 0.5 SD in Elo points

            st_g1[new_id] = g1.initial_state((new_id,))[new_id]
            st_elo[new_id] = elo.initial_state((new_id,))[new_id]
            hit_g1 = hit_elo = None
            t_base = events[-1].completed_at
            for m in range(1, 31):
                opp = rng.choice(pids)
                prob = _sigmoid(c_val * (skill_sd - skills[opp]))
                w = new_id if rng.random() < prob else opp
                ev = _make_event(f"new-{r}-{m}", new_id, opp, w, t_base + m * 3600.0)
                pre_vet = st_g1[opp].rating
                pre_new = st_g1[new_id].rating
                g1.apply(st_g1, ev)
                elo.apply(st_elo, ev)
                if m == 1:
                    first_jump_g1.append(abs(st_g1[new_id].rating - pre_new))
                    vet_harm_g1.append(st_g1[opp].rating - pre_vet)
                if hit_g1 is None and abs(st_g1[new_id].rating - implied_new) <= tol:
                    hit_g1 = m
                if hit_elo is None and abs(st_elo[new_id].rating - implied_new) <= tol:
                    hit_elo = m
            if hit_g1 is None:
                never_g1 += 1
            else:
                conv_g1.append(float(hit_g1))
            if hit_elo is None:
                never_elo += 1
            else:
                conv_elo.append(float(hit_elo))
        e2_rows.append(
            {
                "newcomer": label,
                "glicko1_mean_first_entry_to_0.5SD": _mean_ci(conv_g1)[0],
                "glicko1_pct_never_entered_30": round(never_g1 / 50.0, 4),
                "elo24_mean_first_entry_to_0.5SD": _mean_ci(conv_elo)[0],
                "elo24_pct_never_entered_30": round(never_elo / 50.0, 4),
                "glicko1_first_match_jump": _mean_ci(first_jump_g1)[0],
                "glicko1_mean_vet_delta_match1": _mean_ci(vet_harm_g1)[0],
            }
        )

    # E8: Learning & Volatility (Glicko-1 vs Glicko-2 vs Provisional Elo)
    e8_rows: list[dict[str, Any]] = []
    for scenario in ("static", "gradual_learning", "fast_step_jump"):
        sp_g1, sp_g2, sp_pe = [], [], []
        for r in range(30):
            rng = random.Random(7000 + r)
            pids = tuple(f"p{i:02d}" for i in range(24))
            base_skills = {pid: rng.gauss(0.0, 1.0) for pid in pids}
            learners = set(pids[:6])
            g1 = Glicko1Formula(initial_rd=250.0, rd_floor=50.0)
            g2 = Glicko2Formula(initial_rd=250.0, tau=0.5, rd_floor=50.0)
            pe = ProvisionalEloFormula()
            st_g1, st_g2, st_pe = g1.initial_state(pids), g2.initial_state(pids), pe.initial_state(pids)
            games = Counter()
            c_val = _c_for_p1(0.68)
            for m in range(720):  # ~60 matches/player
                a, b = rng.sample(pids, 2)
                def _sk(pid: str) -> float:
                    s = base_skills[pid]
                    if pid in learners:
                        if scenario == "gradual_learning":
                            s += 1.2 * (1.0 - math.exp(-games[pid] / 20.0))
                        elif scenario == "fast_step_jump" and games[pid] >= 25:
                            s += 1.6
                    return s
                w = a if rng.random() < _sigmoid(c_val * (_sk(a) - _sk(b))) else b
                ev = _make_event(f"e8-{scenario}-{r}-{m}", a, b, w, float((m + 1) * 3600))
                g1.apply(st_g1, ev)
                g2.apply(st_g2, ev)
                pe.apply(st_pe, ev)
                games[a] += 1
                games[b] += 1
            final_truth = [_sk(pid) for pid in pids]
            sp_g1.append(_spearman(final_truth, [st_g1[p].rating for p in pids]))
            sp_g2.append(_spearman(final_truth, [st_g2[p].rating for p in pids]))
            sp_pe.append(_spearman(final_truth, [st_pe[p].rating for p in pids]))
        e8_rows.append(
            {
                "scenario": scenario,
                "glicko1_spearman": _mean_ci(sp_g1)[0],
                "glicko2_spearman": _mean_ci(sp_g2)[0],
                "provisional_elo_spearman": _mean_ci(sp_pe)[0],
            }
        )

    # E6: 36-month Inflation/Deflation Drift (5% monthly churn, with vs without 2% penalty-only forfeits)
    rng_d = random.Random(8800)
    active = {f"p{i:03d}": rng_d.gauss(0.0, 1.0) for i in range(40)}
    g1_d = Glicko1Formula(initial_rd=250.0, rd_floor=50.0, c_per_sqrt_week=37.0)
    st_d = g1_d.initial_state(tuple(active.keys()))
    st_nf = g1_d.initial_state(tuple(active.keys()))
    pre_run_mean = round(sum(st_d[p].rating for p in active) / len(active), 2)
    next_id = 40
    c_val = _c_for_p1(0.65)
    month_means: list[float] = []
    month_means_nf: list[float] = []
    for month in range(36):
        t_month = month * 30.0 * 86400.0
        act_list = list(active.keys())
        for m in range(150):
            a, b = rng_d.sample(act_list, 2)
            is_forfeit = rng_d.random() < 0.02
            w = a if rng_d.random() < _sigmoid(c_val * (active[a] - active[b])) else b
            ev = _make_event(f"d-{month}-{m}", a, b, w, t_month + m * 14400.0)
            g1_d.apply(st_nf, ev)
            if is_forfeit:
                g1_d.apply_weighted(st_d, ev, penalty_only_1=(w == a), penalty_only_2=(w == b))
            else:
                g1_d.apply(st_d, ev)
        month_means.append(round(sum(st_d[p].rating for p in act_list) / len(act_list), 2))
        month_means_nf.append(round(sum(st_nf[p].rating for p in act_list) / len(act_list), 2))
        # 5% churn: replace 2 players
        for gone in rng_d.sample(act_list, 2):
            del active[gone]
            nid = f"p{next_id:03d}"
            next_id += 1
            active[nid] = rng_d.gauss(0.0, 1.0)
            st_d[nid] = g1_d.initial_state((nid,))[nid]
            st_nf[nid] = g1_d.initial_state((nid,))[nid]

    return {
        "E1_skill_recovery": e1_rows,
        "E2_newcomer_stabilization": e2_rows,
        "E8_learning_and_volatility": e8_rows,
        "E6_drift_36_months": {
            "start_mean": pre_run_mean,
            "month_18_mean": month_means[17],
            "month_36_mean": month_means[-1],
            "net_drift_with_forfeits": round(month_means[-1] - pre_run_mean, 2),
            "net_drift_without_forfeits": round(month_means_nf[-1] - pre_run_mean, 2),
        },
    }


def _load_universe_draft_data(universe: str) -> tuple[tuple[CatalogEntry, ...], Any, dict[str, dict[str, Any]]]:
    if universe == "naruto":
        comp = json.loads((REPO_ROOT / "data" / "naruto_cumulative_roster_comparison.json").read_text(encoding="utf-8"))
        chars = comp["datasets"]["C"]["characters"]
    elif universe == "one_piece":
        op_commit = "162c4c9"
        chk = subprocess.run(["git", "cat-file", "-e", f"{op_commit}^{{commit}}"], cwd=REPO_ROOT, capture_output=True)
        ref = op_commit if chk.returncode == 0 else "origin/content/one-piece-evaluation-audit"
        raw = subprocess.check_output(
            ["git", "show", f"{ref}:data/audit/one_piece_audited_candidate_dataset.json"],
            cwd=REPO_ROOT,
        )
        chars = json.loads(raw.decode("utf-8"))["evaluations"]
    else:
        raise ValueError(universe)

    by_id: dict[str, dict[str, Any]] = {}
    records: list[DatasetRecord] = []
    for c in chars:
        cid = c["character_id"]
        sc = score_record(RatingInput(character_id=cid, power=c["power"], fit=c["fit"]))
        by_id[cid] = {**c, "scores": dict(sc.scores)}
        records.append(
            DatasetRecord(
                character_id=cid,
                power=sc.power,
                fit=dict(sc.fit),
                scores=dict(sc.scores),
                status=RecordStatus.APPROVED,
                revision_ref=f"{universe}-lab",
                scoring_version=SCORE_1_0_CONFIG.version,
            )
        )
    ordered = sorted(by_id.keys())
    catalog = tuple(CatalogEntry(character_id=cid, rarity_id=by_id[cid]["rarity"]) for cid in ordered)
    manifest = build_signed_manifest(
        dataset_version=f"{universe}-ranking-lab",
        kind=DatasetKind.PRODUCTION,
        config=SCORE_1_0_CONFIG,
        records=tuple(r for r in sorted(records, key=lambda x: x.character_id)),
        governing_versions=GoverningVersions("UP-1.0", "ANCHOR-1.0", "CAL-1.0"),
        created_at="2026-11-29T00:00:00Z",
    )

    from app.resolution import RepositoryDatasetReader
    from app.scoring import InMemoryDatasetRepository

    repo = InMemoryDatasetRepository()
    repo.publish(manifest, config=SCORE_1_0_CONFIG)
    return catalog, RepositoryDatasetReader(repo), by_id


def run_part_c_drafting_engine_experiments() -> dict[str, Any]:
    results: dict[str, Any] = {}
    policy_tiers = [
        ("GREEDY", 5.0),
        ("EV", 4.0),
        ("COUNTER", 3.0),
        ("EV_NO_SKIP", 2.0),
        ("RANDOM", 1.0),
    ]

    for universe in ("naruto", "one_piece"):
        catalog, reader, by_id = _load_universe_draft_data(universe)
        mean_by_role = {
            rl: sum(by_id[c.character_id]["scores"][rl] for c in catalog) / len(catalog)
            for rl in SCORING_ROLES
        }

        def _pick(snap: Any, pid: str, pol: str, rng: random.Random) -> tuple[str, str | None]:
            rem = snap.remaining_roles()[pid]
            cid = snap.held_character.character_id
            scores = {r: by_id[cid]["scores"][r.lower()] for r in rem}
            if pol == "RANDOM":
                return ("assign", rng.choice(rem))
            if pol == "GREEDY":
                best_r = max(rem, key=lambda r: (scores[r], r))
                if snap.can_skip() and scores[best_r] < 45 and len(rem) > 2:
                    return ("skip", None)
                return ("assign", best_r)
            if pol == "EV_NO_SKIP":
                return ("assign", max(rem, key=lambda r: (scores[r] - mean_by_role[r.lower()], scores[r], r)))
            # EV or COUNTER
            best_r = max(rem, key=lambda r: (scores[r] - mean_by_role[r.lower()], scores[r], r))
            if snap.can_skip() and scores[best_r] < mean_by_role[best_r.lower()] - 6.0 and len(rem) > 2:
                return ("skip", None)
            if pol == "COUNTER":
                opp = next(k for k in snap.teams if k != pid)
                opp_team = snap.teams[opp]
                best_c = max(
                    rem,
                    key=lambda r: (
                        scores[r] - by_id[opp_team[r]]["scores"][r.lower()]
                        if r in opp_team
                        else scores[r] - mean_by_role[r.lower()],
                        r,
                    ),
                )
                return ("assign", best_c)
            return ("assign", best_r)

        # 20 players: 4 per policy tier
        players: list[str] = []
        player_pol: dict[str, str] = {}
        player_tier: dict[str, float] = {}
        for pol, tier_val in policy_tiers:
            for k in range(4):
                pid = f"{pol}_{k}"
                players.append(pid)
                player_pol[pid] = pol
                player_tier[pid] = tier_val

        rng = random.Random(9100 if universe == "naruto" else 9200)
        events: list[CompetitiveResultEvent] = []
        tier_pair_wins: Counter[tuple[str, str]] = Counter()
        tier_pair_games: Counter[tuple[str, str]] = Counter()

        for m_idx in range(300):
            pa, pb = rng.sample(players, 2)
            ds_src = SeededDrawSource(seed=100_000 + m_idx)
            snap = start_draft(
                match_id=f"{universe}-eng-{m_idx}",
                players=(pa, pb),
                universe_id=universe,
                mode="ranked",
                catalog=catalog,
                rarity_weights=DEFAULT_RARITY_WEIGHTS,
                dataset_version=f"{universe}-ranking-lab",
                draw_source=ds_src,
            ).snapshot
            while snap.status is MatchStatus.ACTIVE:
                act_p = snap.active_player_id
                assert act_p is not None
                snap = shuffle(snap, player_id=act_p, expected_revision=snap.revision, draw_source=ds_src).snapshot
                at, rl = _pick(snap, act_p, player_pol[act_p], rng)
                if at == "skip" and snap.can_skip():
                    snap = skip_character(snap, player_id=act_p, expected_revision=snap.revision).snapshot
                else:
                    snap = assign_role(snap, player_id=act_p, role=rl or snap.remaining_roles()[act_p][0], expected_revision=snap.revision).snapshot
            res = resolve_completed_draft(snap, reader)
            assert isinstance(res, MatchResolutionSuccess)
            w = None if res.outcome.value == "draw" else (pa if res.outcome.value == "player_1_win" else pb)
            events.append(_make_event(f"{universe}-eng-{m_idx}", pa, pb, w, float((m_idx + 1) * 3600), universe=universe))
            ta, tb = player_pol[pa], player_pol[pb]
            if w is not None and ta != tb:
                pair_k = tuple(sorted((ta, tb)))
                tier_pair_games[pair_k] += 1
                if player_pol[w] == pair_k[0]:
                    tier_pair_wins[pair_k] += 1

        g1 = Glicko1Formula()
        elo = EloFormula(k=24.0)
        st_g1 = g1.initial_state(tuple(players))
        st_elo = elo.initial_state(tuple(players))
        for ev in events:
            g1.apply(st_g1, ev)
            elo.apply(st_elo, ev)

        truth_t = [player_tier[p] for p in players]
        mean_by_pol = {
            pol: round(sum(st_g1[f"{pol}_{k}"].rating for k in range(4)) / 4.0, 1)
            for pol, _ in policy_tiers
        }
        ev_vs_rand_k = tuple(sorted(("EV", "RANDOM")))
        ev_rand_wr = (
            tier_pair_wins[ev_vs_rand_k] / tier_pair_games[ev_vs_rand_k]
            if tier_pair_games[ev_vs_rand_k]
            else 0.0
        )
        if ev_vs_rand_k[0] != "EV":
            ev_rand_wr = 1.0 - ev_rand_wr

        results[universe] = {
            "roster_size": len(catalog),
            "universe_status": "reconstructed_naruto_236_not_published" if universe == "naruto" else "audited_candidate_staging_178",
            "matches": len(events),
            "glicko1_policy_tier_spearman": round(_spearman(truth_t, [st_g1[p].rating for p in players]), 4),
            "elo24_policy_tier_spearman": round(_spearman(truth_t, [st_elo[p].rating for p in players]), 4),
            "glicko1_mean_rating_by_policy": mean_by_pol,
            "ev_vs_random_empirical_winrate": round(ev_rand_wr, 4),
        }
    return results


def run_part_d_multi_universe() -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    reps = 30
    for spec_sd in (0.3, 0.7, 1.2):
        for op_mpp in (5, 10, 20, 40):
            sp_ind, sp_glob, sp_hyb = [], [], []
            vet_err_hyb, vet_err_ind = [], []
            for r in range(reps):
                rng = random.Random(12000 + int(spec_sd * 100) + op_mpp + r)
                n_pids = tuple(f"n_{i:02d}" for i in range(40))
                op_only = tuple(f"op_{i:02d}" for i in range(8))
                all_pids = n_pids + op_only
                op_pids = n_pids[:8] + op_only  # 8 Naruto veterans + 8 OP-only cold-start players
                g_sk = {p: rng.gauss(0.0, 1.0) for p in all_pids}
                op_sk = {p: g_sk[p] + rng.gauss(0.0, spec_sd) for p in op_pids}
                c_val = _c_for_p1(0.68)

                # Naruto history: 50 matches/player for n_pids ONLY (op_only excluded)
                n_events: list[CompetitiveResultEvent] = []
                for m in range(1000):
                    a, b = rng.sample(n_pids, 2)
                    w = a if rng.random() < _sigmoid(c_val * (g_sk[a] - g_sk[b])) else b
                    n_events.append(_make_event(f"mu-n-{r}-{m}", a, b, w, float((m + 1) * 3600), universe="naruto"))

                # One Piece history: op_mpp matches/player
                op_events: list[CompetitiveResultEvent] = []
                for m in range((len(op_pids) * op_mpp) // 2):
                    a, b = rng.sample(op_pids, 2)
                    w = a if rng.random() < _sigmoid(c_val * (op_sk[a] - op_sk[b])) else b
                    op_events.append(_make_event(f"mu-op-{r}-{m}", a, b, w, float(10_000_000 + (m + 1) * 3600), universe="one_piece"))

                # 1. Independent
                f_ind = Glicko1Formula()
                st_ind = f_ind.initial_state(op_pids)
                for ev in op_events:
                    f_ind.apply(st_ind, ev)

                # 2. Global-only
                f_glob = Glicko1Formula()
                st_glob = f_glob.initial_state(all_pids)
                for ev in n_events + op_events:
                    f_glob.apply(st_glob, ev)

                # 3. Hybrid Global + Offset
                f_hyb = GlobalPlusOffsetGlicko1()
                st_hyb = f_hyb.initial_state(all_pids)
                for ev in n_events + op_events:
                    f_hyb.apply(st_hyb, ev)

                truth = [op_sk[p] for p in op_pids]
                sp_ind.append(_spearman(truth, [st_ind[p].rating for p in op_pids]))
                sp_glob.append(_spearman(truth, [st_glob[p].rating for p in op_pids]))
                sp_hyb.append(_spearman(truth, [f_hyb.effective(st_hyb[p], "one_piece")[0] for p in op_pids]))

                scale = 400.0 / math.log(10.0)
                vets = n_pids[:8]
                vet_err_hyb.append(sum(abs(f_hyb.effective(st_hyb[v], "one_piece")[0] - (1500.0 + scale * c_val * op_sk[v])) / (scale * c_val) for v in vets) / len(vets))
                vet_err_ind.append(sum(abs(st_ind[v].rating - (1500.0 + scale * c_val * op_sk[v])) / (scale * c_val) for v in vets) / len(vets))

            rows.append(
                {
                    "specialization_sd": spec_sd,
                    "op_matches_per_player": op_mpp,
                    "spearman_independent": _mean_ci(sp_ind)[0],
                    "spearman_global": _mean_ci(sp_glob)[0],
                    "spearman_hybrid": _mean_ci(sp_hyb)[0],
                    "veteran_sd_error_hybrid": _mean_ci(vet_err_hyb)[0],
                    "veteran_sd_error_independent": _mean_ci(vet_err_ind)[0],
                }
            )
    return {"E5_multi_universe": rows}


def run_part_e_abuse_eligibility_bands_init() -> dict[str, Any]:
    # 1. Forfeit treatments (quit-on-losing)
    forfeit_rows: list[dict[str, Any]] = []
    for treatment in ("unrated", "rated_both", "penalty_only"):
        quitter_deltas: list[float] = []
        for r in range(30):
            rng = random.Random(15000 + r)
            pids, skills, events = _generate_synthetic_events(n_players=24, matches_per_player=40, p1_prob=0.65, seed=15500 + r)
            g1 = Glicko1Formula()
            st = g1.initial_state(pids)
            for ev in events:
                g1.apply(st, ev)
            quitter = "p000"
            base_r = st[quitter].rating
            c_val = _c_for_p1(0.65)
            for m in range(20):
                opp = rng.choice(pids[1:])
                prob = _sigmoid(c_val * (skills[quitter] - skills[opp]))
                quitter_loses = rng.random() >= prob
                ev = _make_event(f"fq-{r}-{m}", quitter, opp, opp if quitter_loses else quitter, events[-1].completed_at + (m + 1) * 3600)
                if quitter_loses and rng.random() < 0.6:  # quits when losing
                    if treatment == "unrated":
                        continue
                    if treatment == "rated_both":
                        g1.apply(st, ev)
                    else:  # penalty_only: quitter loses rating, opp gets 0
                        g1.apply_weighted(st, ev, weight_1=1.0, weight_2=0.0, penalty_only_2=True)
                else:
                    g1.apply(st, ev)
            quitter_deltas.append(st[quitter].rating - base_r)
        forfeit_rows.append({"treatment": treatment, "quitter_mean_delta": _mean_ci(quitter_deltas)[0]})

    # 2. Repeated-opponent abuse (win-trading) vs honest friend clique
    abuse_rows: list[dict[str, Any]] = []
    for policy in ("no_restriction", "hard_cap_3_7d", "diminishing_3_floor25_7d"):
        farm_gains, honest_drifts = [], []
        for r in range(30):
            pids, skills, events = _generate_synthetic_events(n_players=24, matches_per_player=40, p1_prob=0.65, seed=16000 + r)
            g1 = Glicko1Formula()
            st = g1.initial_state(pids)
            for ev in events:
                g1.apply(st, ev)
            farmer, feeder = "p001", "p002"
            hon1, hon2 = "p003", "p004"
            pre_farmer = st[farmer].rating
            pre_hon = st[hon1].rating
            pw = PairWeightTracker(n0=3, floor=0.25, window_seconds=7.0 * 86400.0)
            t0 = events[-1].completed_at
            for m in range(30):
                ts = t0 + (m + 1) * 3600.0
                w_farm = pw.weight_and_record(farmer, feeder, ts)
                if policy == "no_restriction":
                    w_use = 1.0
                elif policy == "hard_cap_3_7d":
                    w_use = 1.0 if w_farm == 1.0 else 0.0
                else:
                    w_use = w_farm
                if w_use > 0.0:
                    g1.apply_weighted(st, _make_event(f"ab-{r}-{m}", farmer, feeder, farmer, ts), weight_1=w_use, weight_2=w_use)

                w_hon = pw.weight_and_record(hon1, hon2, ts)
                w_huse = 1.0 if policy == "no_restriction" else (1.0 if w_hon == 1.0 else (0.0 if policy == "hard_cap_3_7d" else w_hon))
                if w_huse > 0.0:
                    wh = hon1 if (m % 2 == 0) else hon2
                    g1.apply_weighted(st, _make_event(f"hn-{r}-{m}", hon1, hon2, wh, ts), weight_1=w_huse, weight_2=w_huse)
            farm_gains.append(st[farmer].rating - pre_farmer)
            honest_drifts.append(abs(st[hon1].rating - pre_hon))
        abuse_rows.append(
            {
                "policy": policy,
                "farmer_mean_gain_30_fixed_matches": _mean_ci(farm_gains)[0],
                "honest_pair_mean_abs_drift_30_even_matches": _mean_ci(honest_drifts)[0],
            }
        )

    # 3. Rank bands & hysteresis (E7)
    flaps: dict[int, list[float]] = {0: [], 20: [], 40: [], 60: []}
    raw_peak_bias: list[float] = []
    sust_peak_bias: list[float] = []
    for r in range(30):
        rng = random.Random(17000 + r)
        g1 = Glicko1Formula()
        st = g1.initial_state(("hero", "pool"))
        st["hero"] = type(st["hero"])(rating=1500.0, rd=60.0)
        hist: list[float] = []
        for m in range(100):
            st["pool"] = type(st["pool"])(rating=1500.0, rd=60.0)
            w = "hero" if rng.random() < 0.5 else "pool"
            g1.apply(st, _make_event(f"h-{r}-{m}", "hero", "pool", w, float((m + 1) * 3600)))
            hist.append(st["hero"].rating)
        raw_peak_bias.append(max(hist) - 1500.0)
        sust_peak_bias.append(max(sum(hist[i:i + 10]) / 10.0 for i in range(len(hist) - 9)) - 1500.0)
        # Band threshold at 1500
        for hys in flaps:
            band = 1 if hist[0] >= 1500.0 else 0
            cnt = 0
            for val in hist[1:]:
                if band == 0 and val >= 1500.0 + hys:
                    band = 1
                    cnt += 1
                elif band == 1 and val < 1500.0 - hys:
                    band = 0
                    cnt += 1
            flaps[hys].append(float(cnt))

    # 4. Historical initialization on 20% degraded history (E9)
    init_rows: list[dict[str, Any]] = []
    for mode in ("clean_start", "full_replay", "capped_replay_rd120", "uncertainty_only"):
        sp_list: list[float] = []
        for r in range(30):
            rng = random.Random(18000 + r)
            pids, skills, all_ev = _generate_synthetic_events(n_players=30, matches_per_player=60, p1_prob=0.65, seed=18500 + r)
            legacy = [ev for ev in all_ev[:450] if rng.random() > 0.20]  # 20% degraded
            future = all_ev[450:]
            g1 = Glicko1Formula()
            st = g1.initial_state(pids)
            if mode != "clean_start":
                for ev in legacy:
                    g1.apply(st, ev)
                if mode == "capped_replay_rd120":
                    st = {p: type(v)(rating=v.rating, rd=max(120.0, v.rd), games=v.games, last_active_at=v.last_active_at) for p, v in st.items()}
                elif mode == "uncertainty_only":
                    st = {p: type(v)(rating=1500.0, rd=max(120.0, v.rd), games=0, last_active_at=v.last_active_at) for p, v in st.items()}
            for ev in future[:150]:  # 10 more matches/player
                g1.apply(st, ev)
            sp_list.append(_spearman([skills[p] for p in pids], [st[p].rating for p in pids]))
        init_rows.append({"init_mode": mode, "spearman_after_10_new_matches": _mean_ci(sp_list)[0]})

    return {
        "E4_forfeit_treatments": forfeit_rows,
        "E4_repeated_opponent_vs_honest": abuse_rows,
        "E7_hysteresis_flap_per_100": {str(k): _mean_ci(v)[0] for k, v in flaps.items()},
        "E7_peak_bias": {"raw_peak_mean_above_truth": _mean_ci(raw_peak_bias)[0], "sustained_10_mean_above_truth": _mean_ci(sust_peak_bias)[0]},
        "E9_historical_init": init_rows,
    }


def run_part_f_architecture_ledger_tests() -> dict[str, Any]:
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        db_path = Path(tmpdir) / "ledger.sqlite3"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE rating_ledger (seq INTEGER PRIMARY KEY AUTOINCREMENT, entry_key TEXT UNIQUE NOT NULL, match_id TEXT NOT NULL, payload TEXT NOT NULL)")
        conn.execute("CREATE TABLE rating_state (player_id TEXT PRIMARY KEY, rating REAL NOT NULL, rd REAL NOT NULL, last_seq INTEGER NOT NULL, last_active_at REAL)")
        for p in ("p1", "p2", "p3"):
            conn.execute("INSERT INTO rating_state VALUES (?, 1500.0, 250.0, 0, NULL)", (p,))
        conn.commit()

        g1 = Glicko1Formula()

        def _apply_sql(c: sqlite3.Connection, ev: CompetitiveResultEvent, *, crash_before_state: bool = False) -> bool:
            ekey = f"{ev.event_id}:ELIG-1.0:RATE-1.0:gen1"
            cur = c.execute("INSERT OR IGNORE INTO rating_ledger (entry_key, match_id, payload) VALUES (?, ?, ?)", (ekey, ev.match_id, json.dumps(ev.to_dict(), sort_keys=True)))
            if cur.rowcount == 0:
                return False
            seq = cur.lastrowid
            if crash_before_state:
                c.commit()
                return True
            st = {
                p: type(g1.initial_state((p,))[p])(rating=row[0], rd=row[1], last_active_at=row[2])
                for p in ev.participants
                for row in [c.execute("SELECT rating, rd, last_active_at FROM rating_state WHERE player_id=?", (p,)).fetchone()]
            }
            g1.apply(st, ev)
            for p in ev.participants:
                c.execute("UPDATE rating_state SET rating=?, rd=?, last_seq=?, last_active_at=? WHERE player_id=?", (st[p].rating, st[p].rd, seq, st[p].last_active_at, p))
            c.commit()
            return True

        ev1 = _make_event("m1", "p1", "p2", "p1", 100.0)
        ev2 = _make_event("m2", "p1", "p3", "p3", 200.0)
        first_ok = _apply_sql(conn, ev1)
        dup_ok = _apply_sql(conn, ev1)
        crash_ok = _apply_sql(conn, ev2, crash_before_state=True)
        conn.close()

        # Reopen database after simulated crash & repair from durable ledger
        conn2 = sqlite3.connect(db_path)
        max_seq_state = conn2.execute("SELECT MAX(last_seq) FROM rating_state").fetchone()[0]
        pending = conn2.execute("SELECT seq, payload FROM rating_ledger WHERE seq > ? ORDER BY seq", (max_seq_state,)).fetchall()
        for seq, pay in pending:
            d = json.loads(pay)
            ev_r = _make_event(d["match_id"], d["participants"][0], d["participants"][1], d["winner_id"], d["completed_at"])
            st = {
                p: type(g1.initial_state((p,))[p])(rating=row[0], rd=row[1], last_active_at=row[2])
                for p in ev_r.participants
                for row in [conn2.execute("SELECT rating, rd, last_active_at FROM rating_state WHERE player_id=?", (p,)).fetchone()]
            }
            g1.apply(st, ev_r)
            for p in ev_r.participants:
                conn2.execute("UPDATE rating_state SET rating=?, rd=?, last_seq=?, last_active_at=? WHERE player_id=?", (st[p].rating, st[p].rd, seq, st[p].last_active_at, p))
        conn2.commit()

        sim = run_offline_simulation([], formula=Glicko1Formula(), player_ids=("p1", "p2", "p3"), synthetic_matches=(
            SyntheticMatch("m1", "p1", "p2", "p1", 100.0),
            SyntheticMatch("m2", "p1", "p3", "p3", 200.0),
        ))
        ledger_rows = conn2.execute("SELECT seq, payload FROM rating_ledger ORDER BY seq").fetchall()
        expected_seq: dict[str, int] = {}
        for seq_val, pay_val in ledger_rows:
            for part_id in json.loads(pay_val)["participants"]:
                expected_seq[part_id] = seq_val
        all_match = crash_ok
        for p in ("p1", "p2", "p3"):
            r_live, rd_live, seq_live, ts_live = conn2.execute(
                "SELECT rating, rd, last_seq, last_active_at FROM rating_state WHERE player_id=?", (p,)
            ).fetchone()
            st_rep = sim.final_state[p]
            if (
                abs(r_live - st_rep.rating) >= 1e-9
                or abs(rd_live - st_rep.rd) >= 1e-9
                or seq_live != expected_seq[p]
                or ts_live != st_rep.last_active_at
            ):
                all_match = False

        friendly_dec = classify_competitive_result({
            "match_id": "fr-1", "status": MatchLifecycleStatus.COMPLETED, "game_mode": "friendly",
            "player_1_id": "p1", "player_2_id": "p2", "winner_id": "p1", "affects_rating": True,
        })
        rows_bytes = json.dumps(conn2.execute("SELECT entry_key, payload FROM rating_ledger ORDER BY seq").fetchall(), sort_keys=True).encode("utf-8")
        digest = hashlib.sha256(rows_bytes).hexdigest()
        conn2.close()

    return {
        "idempotent_duplicate_ignored": first_ok and (not dup_ok),
        "crash_repair_matches_replay": all_match,
        "friendly_with_affects_rating_ignored": not friendly_dec.ranking_eligible,
        "ledger_sha256": digest,
    }


def main() -> None:
    t0 = time.perf_counter()
    out: dict[str, Any] = {"timestamp_utc": "2026-11-29"}
    out["part_a_worked_examples_and_perf"] = run_part_a_worked_examples_and_perf()
    out["part_b_synthetic_population"] = run_part_b_synthetic_population()
    out["part_c_drafting_engine"] = run_part_c_drafting_engine_experiments()
    out["part_d_multi_universe"] = run_part_d_multi_universe()
    out["part_e_abuse_eligibility_bands_init"] = run_part_e_abuse_eligibility_bands_init()
    out["part_f_architecture_ledger_tests"] = run_part_f_architecture_ledger_tests()
    out["runtime_seconds"] = round(time.perf_counter() - t0, 2)

    out_path = REPO_ROOT / "data" / "audit" / "competitive_ranking_lab_results.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Completed Competitive Ranking Lab in {out['runtime_seconds']}s -> {out_path}")
    print("Part A:", json.dumps(out["part_a_worked_examples_and_perf"]))
    print("Part C:", json.dumps(out["part_c_drafting_engine"]))
    print("Part F:", json.dumps(out["part_f_architecture_ledger_tests"]))


if __name__ == "__main__":
    main()
