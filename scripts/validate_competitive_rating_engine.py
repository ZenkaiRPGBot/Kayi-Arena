"""Extended competitive rating validation against live Kayi Arena engine and datasets.

Compares Provisional Elo (K=40/24/16), Elo K=16, and online Glicko-1
(RD0=250, floor=75, cap=250, c=7.5/sqrt(day)) with margin bonuses (0%, 10%, 20%)
normalized to 1000 RP, across identical multi-seed real-engine match sequences.
Does not modify live gameplay or introduce player ratings.
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.competitive.events import CompetitiveResultEvent
from app.database import DEFAULT_RARITY_WEIGHTS
from app.engine import (
    CatalogEntry,
    MatchStatus,
    SeededDrawSource,
    assign_role,
    shuffle,
    skip_character,
    start_draft,
)
from app.matches import MatchLifecycleStatus, MatchOutcomeReason
from app.resolution import MatchResolutionSuccess, RepositoryDatasetReader, resolve_completed_draft
from app.scoring import (
    DatasetKind,
    DatasetRecord,
    GoverningVersions,
    InMemoryDatasetRepository,
    RatingInput,
    RecordStatus,
    SCORE_1_0_CONFIG,
    SCORING_ROLES,
    build_signed_manifest,
    score_record,
)

GLICKO_Q = math.log(10.0) / 400.0
DAY_SECONDS = 86400.0
WEEK_SECONDS = 7.0 * DAY_SECONDS
INITIAL_RP = 1000.0


@dataclass(frozen=True, slots=True)
class PlayerRatingState:
    rating: float
    rd: float = 0.0
    games: int = 0
    last_active_at: float | None = None


@dataclass(frozen=True, slots=True)
class EngineMatchRecord:
    event: CompetitiveResultEvent
    role_margin: int  # abs(wins_player_1 - wins_player_2)


def _outcome_pair(event: CompetitiveResultEvent) -> tuple[float, float]:
    p1, p2 = event.participants
    if event.winner_id is None:
        return 0.5, 0.5
    if event.winner_id == p1:
        return 1.0, 0.0
    if event.winner_id == p2:
        return 0.0, 1.0
    raise ValueError(f"winner_id {event.winner_id!r} not in {event.participants!r}")


class EloFormula:
    def __init__(self, *, k: float = 16.0, initial_rating: float = INITIAL_RP) -> None:
        self.k = float(k)
        self.initial_rating = float(initial_rating)

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, PlayerRatingState]:
        return {pid: PlayerRatingState(rating=self.initial_rating) for pid in player_ids}

    def expected_score(self, s1: PlayerRatingState, s2: PlayerRatingState) -> float:
        return 1.0 / (1.0 + 10.0 ** ((s2.rating - s1.rating) / 400.0))

    def _k_for(self, games: int) -> float:
        return self.k

    def apply_weighted(
        self,
        state: dict[str, PlayerRatingState],
        event: CompetitiveResultEvent,
        *,
        weight_1: float = 1.0,
        weight_2: float = 1.0,
        penalty_only_1: bool = False,
        penalty_only_2: bool = False,
        role_margin: int = 0,
    ) -> dict[str, PlayerRatingState]:
        p1, p2 = event.participants
        s1 = state.get(p1, PlayerRatingState(rating=self.initial_rating))
        s2 = state.get(p2, PlayerRatingState(rating=self.initial_rating))
        res1, res2 = _outcome_pair(event)
        e1 = self.expected_score(s1, s2)
        e2 = 1.0 - e1
        d1 = self._k_for(s1.games) * weight_1 * (res1 - e1)
        d2 = self._k_for(s2.games) * weight_2 * (res2 - e2)
        if penalty_only_1 and d1 > 0.0:
            d1 = 0.0
        if penalty_only_2 and d2 > 0.0:
            d2 = 0.0
        state[p1] = PlayerRatingState(rating=s1.rating + d1, games=s1.games + 1, last_active_at=event.completed_at)
        state[p2] = PlayerRatingState(rating=s2.rating + d2, games=s2.games + 1, last_active_at=event.completed_at)
        return state

    def apply(self, state: dict[str, PlayerRatingState], rec: EngineMatchRecord) -> dict[str, PlayerRatingState]:
        return self.apply_weighted(state, rec.event, role_margin=rec.role_margin)


class ProvisionalEloFormula(EloFormula):
    def __init__(
        self,
        *,
        k0: float = 40.0,
        k1: float = 24.0,
        k2: float = 16.0,
        bp1: int = 10,
        bp2: int = 30,
        initial_rating: float = INITIAL_RP,
    ) -> None:
        super().__init__(k=k2, initial_rating=initial_rating)
        self.k0, self.k1, self.k2 = float(k0), float(k1), float(k2)
        self.bp1, self.bp2 = int(bp1), int(bp2)

    def _k_for(self, games: int) -> float:
        if games < self.bp1:
            return self.k0
        if games < self.bp2:
            return self.k1
        return self.k2


def glicko1_g(rd: float) -> float:
    return 1.0 / math.sqrt(1.0 + (3.0 * (GLICKO_Q**2) * (rd**2)) / (math.pi**2))


def glicko1_expected(r_i: float, r_j: float, rd_j: float) -> float:
    return 1.0 / (1.0 + 10.0 ** (-glicko1_g(rd_j) * (r_i - r_j) / 400.0))


def glicko1_update_player(
    r: float,
    rd: float,
    opponents: Iterable[tuple[float, float, float, float]],
    *,
    rd_floor: float = 75.0,
    rd_cap: float = 250.0,
) -> tuple[float, float]:
    inv_d2 = 0.0
    grad = 0.0
    for r_j, rd_j, s_j, w_j in opponents:
        if w_j <= 0.0:
            continue
        g_j = glicko1_g(rd_j)
        e_j = glicko1_expected(r, r_j, rd_j)
        inv_d2 += w_j * (GLICKO_Q**2) * (g_j**2) * e_j * (1.0 - e_j)
        grad += w_j * g_j * (s_j - e_j)
    if inv_d2 <= 0.0:
        return (r, min(rd_cap, max(rd_floor, rd)))
    inv_rd2 = (1.0 / (rd**2)) + inv_d2
    new_rd = max(rd_floor, min(rd_cap, math.sqrt(1.0 / inv_rd2)))
    delta = (GLICKO_Q / inv_rd2) * grad
    return (r + delta, new_rd)


class Glicko1Formula:
    def __init__(
        self,
        *,
        initial_rating: float = INITIAL_RP,
        initial_rd: float = 250.0,
        rd_floor: float = 75.0,
        rd_cap: float = 250.0,
        c_per_sqrt_day: float = 7.5,
        margin_bonus: float = 0.0,
    ) -> None:
        self.initial_rating = float(initial_rating)
        self.initial_rd = float(initial_rd)
        self.rd_floor = float(rd_floor)
        self.rd_cap = float(rd_cap)
        self.c_per_sqrt_day = float(c_per_sqrt_day)
        self.margin_bonus = float(margin_bonus)

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, PlayerRatingState]:
        return {pid: PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd) for pid in player_ids}

    def _inflate_rd(self, state: PlayerRatingState, event_time: float) -> float:
        if state.last_active_at is None or event_time <= state.last_active_at or self.c_per_sqrt_day <= 0.0:
            return min(self.rd_cap, max(self.rd_floor, state.rd))
        days = (event_time - state.last_active_at) / DAY_SECONDS
        inflated = math.sqrt(state.rd**2 + (self.c_per_sqrt_day**2) * days)
        return min(self.rd_cap, max(self.rd_floor, inflated))

    def expected_score(self, s1: PlayerRatingState, s2: PlayerRatingState) -> float:
        g_comb = glicko1_g(math.sqrt(s1.rd**2 + s2.rd**2))
        return 1.0 / (1.0 + 10.0 ** (-g_comb * (s1.rating - s2.rating) / 400.0))

    def _margin_multiplier(self, role_margin: int, winner_id: str | None) -> float:
        if winner_id is None or self.margin_bonus <= 0.0 or role_margin <= 1:
            return 1.0
        clamped = min(7, max(1, role_margin))
        return 1.0 + self.margin_bonus * ((clamped - 1) / 6.0)

    def apply_weighted(
        self,
        state: dict[str, PlayerRatingState],
        event: CompetitiveResultEvent,
        *,
        weight_1: float = 1.0,
        weight_2: float = 1.0,
        penalty_only_1: bool = False,
        penalty_only_2: bool = False,
        role_margin: int = 0,
    ) -> dict[str, PlayerRatingState]:
        p1, p2 = event.participants
        s1 = state.get(p1, PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd))
        s2 = state.get(p2, PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd))
        rd1_pre = self._inflate_rd(s1, event.completed_at)
        rd2_pre = self._inflate_rd(s2, event.completed_at)
        res1, res2 = _outcome_pair(event)
        mult = self._margin_multiplier(role_margin, event.winner_id)

        r1_new, rd1_new = glicko1_update_player(
            s1.rating, rd1_pre, [(s2.rating, rd2_pre, res1, weight_1 * mult)],
            rd_floor=self.rd_floor, rd_cap=self.rd_cap,
        )
        r2_new, rd2_new = glicko1_update_player(
            s2.rating, rd2_pre, [(s1.rating, rd1_pre, res2, weight_2 * mult)],
            rd_floor=self.rd_floor, rd_cap=self.rd_cap,
        )
        if penalty_only_1 and r1_new > s1.rating:
            r1_new, rd1_new = s1.rating, rd1_pre
        if penalty_only_2 and r2_new > s2.rating:
            r2_new, rd2_new = s2.rating, rd2_pre

        state[p1] = PlayerRatingState(rating=r1_new, rd=rd1_new, games=s1.games + 1, last_active_at=event.completed_at)
        state[p2] = PlayerRatingState(rating=r2_new, rd=rd2_new, games=s2.games + 1, last_active_at=event.completed_at)
        return state

    def apply(self, state: dict[str, PlayerRatingState], rec: EngineMatchRecord) -> dict[str, PlayerRatingState]:
        return self.apply_weighted(state, rec.event, role_margin=rec.role_margin)


class PairWeightTracker:
    """Rolling pair-decay tracker supporting floor dampening or zero-reward caps."""

    def __init__(self, *, n0: int = 3, floor: float = 0.25, window_seconds: float = WEEK_SECONDS, hard_zero_after: int | None = None) -> None:
        self.n0 = int(n0)
        self.floor = float(floor)
        self.window_seconds = float(window_seconds)
        self.hard_zero_after = hard_zero_after
        self.history: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def weight_and_record(self, p1: str, p2: str, timestamp: float) -> float:
        key = (p1, p2) if p1 <= p2 else (p2, p1)
        q = self.history[key]
        cutoff = timestamp - self.window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        k = len(q) + 1
        q.append(timestamp)
        if self.hard_zero_after is not None and k > self.hard_zero_after:
            return 0.0
        if k <= self.n0:
            return 1.0
        return max(self.floor, min(1.0, self.n0 / float(k)))


def _forfeit_weights(pair_weight: float, loser_idx: int, *, mode: str) -> tuple[float, float, bool, bool]:
    """Ensure reduced pair weights never shield the quitter from full forfeiture penalties."""
    if mode == "penalty_only":
        w1 = max(1.0, pair_weight) if loser_idx == 0 else 0.0
        w2 = max(1.0, pair_weight) if loser_idx == 1 else 0.0
        return w1, w2, (loser_idx != 0), (loser_idx != 1)
    # rated_both: quitter always takes >= 1.0 full weight; winner respects pair_weight
    w1 = max(1.0, pair_weight) if loser_idx == 0 else pair_weight
    w2 = max(1.0, pair_weight) if loser_idx == 1 else pair_weight
    return w1, w2, False, False


# ---------------------------------------------------------------------------
# Metrics, Datasets & Real Engine Simulation
# ---------------------------------------------------------------------------


def _rank_list(vals: list[float]) -> list[float]:
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def spearman(x: list[float], y: list[float]) -> float:
    rx, ry = _rank_list(x), _rank_list(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den > 0.0 else 0.0


def load_real_universe_data(universe: str) -> tuple[tuple[CatalogEntry, ...], RepositoryDatasetReader, dict[str, dict[str, Any]]]:
    if universe == "naruto":
        comp = json.loads((REPO_ROOT / "data" / "naruto_cumulative_roster_comparison.json").read_text(encoding="utf-8"))
        chars = comp["datasets"]["C"]["characters"]
    elif universe == "one_piece":
        op = json.loads((REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json").read_text(encoding="utf-8"))
        chars = op["evaluations"]
    else:
        raise ValueError(f"Unsupported universe: {universe}")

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
                revision_ref=f"{universe}-val",
                scoring_version=SCORE_1_0_CONFIG.version,
            )
        )
    ordered = sorted(by_id.keys())
    catalog = tuple(CatalogEntry(character_id=cid, rarity_id=by_id[cid]["rarity"]) for cid in ordered)
    manifest = build_signed_manifest(
        dataset_version=f"{universe}-val-1.0",
        kind=DatasetKind.PRODUCTION,
        config=SCORE_1_0_CONFIG,
        records=tuple(r for r in sorted(records, key=lambda x: x.character_id)),
        governing_versions=GoverningVersions("UP-1.0", "ANCHOR-1.0", "CAL-1.0"),
        created_at="2026-12-02T00:00:00Z",
    )
    repo = InMemoryDatasetRepository()
    repo.publish(manifest, config=SCORE_1_0_CONFIG)
    return catalog, RepositoryDatasetReader(repo), by_id


def _make_event(
    event_id: str,
    p1: str,
    p2: str,
    winner_id: str | None,
    ts: float,
    *,
    universe: str = "naruto",
    status: MatchLifecycleStatus = MatchLifecycleStatus.COMPLETED,
    reason: MatchOutcomeReason = MatchOutcomeReason.NORMAL_MATCHUP_COUNT,
) -> CompetitiveResultEvent:
    loser_id = None if winner_id is None else (p2 if winner_id == p1 else p1)
    return CompetitiveResultEvent(
        event_id=event_id,
        match_id=event_id,
        universe_id=universe,
        game_mode="ranked",
        participants=(p1, p2),
        winner_id=winner_id,
        loser_id=loser_id,
        outcome_reason=reason.value,
        completed_at=ts,
        dataset_version=f"{universe}-val-1.0",
        scoring_version="SCORE-1.0",
        resolution_version="RES-1.0",
        team_scores=(None, None),
        role_matchups=(),
        category="ranked_win" if winner_id else "ranked_draw",
        ranking_eligible=(status is MatchLifecycleStatus.COMPLETED),
        statistics_eligible=True,
    )


def _play_engine_match(
    match_id: str,
    pa: str,
    pb: str,
    pol_a: str,
    pol_b: str,
    *,
    universe: str,
    catalog: tuple[CatalogEntry, ...],
    reader: RepositoryDatasetReader,
    by_id: dict[str, dict[str, Any]],
    mean_by_role: dict[str, float],
    seed: int,
    rng: random.Random,
    ts: float,
) -> EngineMatchRecord:
    ds_src = SeededDrawSource(seed=seed)
    snap = start_draft(
        match_id=match_id,
        players=(pa, pb),
        universe_id=universe,
        mode="ranked",
        catalog=catalog,
        rarity_weights=DEFAULT_RARITY_WEIGHTS,
        dataset_version=f"{universe}-val-1.0",
        draw_source=ds_src,
    ).snapshot
    pols = {pa: pol_a, pb: pol_b}
    while snap.status is MatchStatus.ACTIVE:
        act_p = snap.active_player_id
        assert act_p is not None
        snap = shuffle(snap, player_id=act_p, expected_revision=snap.revision, draw_source=ds_src).snapshot
        rem = snap.remaining_roles()[act_p]
        cid = snap.held_character.character_id
        scores = {r: by_id[cid]["scores"][r.lower()] for r in rem}
        pol = pols[act_p]
        if pol == "RANDOM":
            snap = assign_role(snap, player_id=act_p, role=rng.choice(rem), expected_revision=snap.revision).snapshot
        elif pol == "GREEDY":
            best_r = max(rem, key=lambda r: (scores[r], r))
            if snap.can_skip() and scores[best_r] < 45 and len(rem) > 2:
                snap = skip_character(snap, player_id=act_p, expected_revision=snap.revision).snapshot
            else:
                snap = assign_role(snap, player_id=act_p, role=best_r, expected_revision=snap.revision).snapshot
        elif pol == "EV_NO_SKIP":
            best_r = max(rem, key=lambda r: (scores[r] - mean_by_role[r.lower()], scores[r], r))
            snap = assign_role(snap, player_id=act_p, role=best_r, expected_revision=snap.revision).snapshot
        else:
            best_r = max(rem, key=lambda r: (scores[r] - mean_by_role[r.lower()], scores[r], r))
            if snap.can_skip() and scores[best_r] < mean_by_role[best_r.lower()] - 6.0 and len(rem) > 2:
                snap = skip_character(snap, player_id=act_p, expected_revision=snap.revision).snapshot
            elif pol == "COUNTER":
                opp = next(k for k in snap.teams if k != act_p)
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
                snap = assign_role(snap, player_id=act_p, role=best_c, expected_revision=snap.revision).snapshot
            else:
                snap = assign_role(snap, player_id=act_p, role=best_r, expected_revision=snap.revision).snapshot
    res = resolve_completed_draft(snap, reader)
    assert isinstance(res, MatchResolutionSuccess)
    winner = None if res.outcome.value == "draw" else (pa if res.outcome.value == "player_1_win" else pb)
    role_margin = abs(res.summary.wins_player_1 - res.summary.wins_player_2)
    ev = _make_event(match_id, pa, pb, winner, ts, universe=universe, reason=MatchOutcomeReason.NORMAL_MATCHUP_COUNT)
    return EngineMatchRecord(event=ev, role_margin=role_margin)


def _rank_band(rating: float) -> str:
    if rating < 850:
        return "Bronze"
    if rating < 950:
        return "Silver"
    if rating < 1050:
        return "Gold"
    if rating < 1150:
        return "Platinum"
    if rating < 1250:
        return "Diamond"
    if rating < 1350:
        return "Master"
    return "Grandmaster"


def run_validation(
    *,
    matches_per_seed: int = 600,
    seeds: tuple[int, ...] = (101, 202, 303),
    players_per_tier: int = 8,
) -> dict[str, Any]:
    policy_tiers = [
        ("GREEDY", 5.0),
        ("EV", 4.0),
        ("COUNTER", 3.0),
        ("EV_NO_SKIP", 2.0),
        ("RANDOM", 1.0),
    ]
    players: list[str] = []
    player_pol: dict[str, str] = {}
    player_tier: dict[str, float] = {}
    for pol, tval in policy_tiers:
        for k in range(players_per_tier):
            pid = f"{pol}_{k}"
            players.append(pid)
            player_pol[pid] = pol
            player_tier[pid] = tval
    truth = [player_tier[p] for p in players]

    formulas: dict[str, Any] = {
        "prov_elo": ProvisionalEloFormula(k0=40.0, k1=24.0, k2=16.0, bp1=10, bp2=30, initial_rating=INITIAL_RP),
        "elo_k16": EloFormula(k=16.0, initial_rating=INITIAL_RP),
        "glicko1_m0": Glicko1Formula(initial_rating=INITIAL_RP, initial_rd=250.0, rd_floor=75.0, rd_cap=250.0, c_per_sqrt_day=7.5, margin_bonus=0.0),
        "glicko1_m10": Glicko1Formula(initial_rating=INITIAL_RP, initial_rd=250.0, rd_floor=75.0, rd_cap=250.0, c_per_sqrt_day=7.5, margin_bonus=0.10),
        "glicko1_m20": Glicko1Formula(initial_rating=INITIAL_RP, initial_rd=250.0, rd_floor=75.0, rd_cap=250.0, c_per_sqrt_day=7.5, margin_bonus=0.20),
    }

    universe_results: dict[str, Any] = {}
    for u_idx, universe in enumerate(("naruto", "one_piece")):
        catalog, reader, by_id = load_real_universe_data(universe)
        mean_by_role = {
            rl: sum(by_id[c.character_id]["scores"][rl] for c in catalog) / len(catalog)
            for rl in SCORING_ROLES
        }

        agg: dict[str, dict[str, list[float]]] = {
            fname: defaultdict(list) for fname in formulas
        }
        band_counts: dict[str, Counter[str]] = {fname: Counter() for fname in formulas}
        ev_rand_wins = 0
        ev_rand_games = 0
        draws = 0
        total_matches = 0

        for s_idx, seed in enumerate(seeds):
            rng = random.Random(seed * 100 + u_idx)
            records: list[EngineMatchRecord] = []
            for m_idx in range(matches_per_seed):
                pa, pb = rng.sample(players, 2)
                rec = _play_engine_match(
                    f"{universe}-s{seed}-{m_idx}",
                    pa,
                    pb,
                    player_pol[pa],
                    player_pol[pb],
                    universe=universe,
                    catalog=catalog,
                    reader=reader,
                    by_id=by_id,
                    mean_by_role=mean_by_role,
                    seed=seed * 100_000 + u_idx * 10_000 + m_idx,
                    rng=rng,
                    ts=float((m_idx + 1) * 3600),
                )
                records.append(rec)
                total_matches += 1
                if rec.event.winner_id is None:
                    draws += 1
                if {player_pol[pa], player_pol[pb]} == {"EV", "RANDOM"}:
                    ev_rand_games += 1
                    if rec.event.winner_id is not None and player_pol[rec.event.winner_id] == "EV":
                        ev_rand_wins += 1

            q25, q50, q75 = matches_per_seed // 4, matches_per_seed // 2, (3 * matches_per_seed) // 4
            for fname, fobj in formulas.items():
                st = fobj.initial_state(tuple(players))
                correct_preds = 0
                pred_total = 0
                logloss_sum = 0.0
                for idx, rec in enumerate(records, start=1):
                    pa, pb = rec.event.participants
                    if idx > q50 and rec.event.winner_id is not None:
                        prob = min(1.0 - 1e-9, max(1e-9, fobj.expected_score(st[pa], st[pb])))
                        actual = 1.0 if rec.event.winner_id == pa else 0.0
                        if (prob >= 0.5 and actual == 1.0) or (prob < 0.5 and actual == 0.0):
                            correct_preds += 1
                        pred_total += 1
                        logloss_sum -= actual * math.log(prob) + (1.0 - actual) * math.log(1.0 - prob)
                    fobj.apply(st, rec)
                    if idx == q25:
                        agg[fname]["conv_25"].append(spearman(truth, [st[p].rating for p in players]))
                    elif idx == q50:
                        agg[fname]["conv_50"].append(spearman(truth, [st[p].rating for p in players]))
                    elif idx == q75:
                        agg[fname]["conv_75"].append(spearman(truth, [st[p].rating for p in players]))

                ratings = [st[p].rating for p in players]
                agg[fname]["spearman"].append(spearman(truth, ratings))
                agg[fname]["pred_acc"].append(correct_preds / pred_total if pred_total else 0.0)
                agg[fname]["logloss"].append(logloss_sum / pred_total if pred_total else 0.0)
                agg[fname]["drift"].append((sum(ratings) / len(ratings)) - INITIAL_RP)
                mirror_sds = [
                    statistics.pstdev([st[f"{pol}_{k}"].rating for k in range(players_per_tier)])
                    for pol, _ in policy_tiers
                ]
                agg[fname]["within_policy_sd"].append(sum(mirror_sds) / len(mirror_sds))
                for r in ratings:
                    band_counts[fname][_rank_band(r)] += 1

        models_summary: dict[str, Any] = {}
        for fname in formulas:
            a = agg[fname]
            models_summary[fname] = {
                "spearman": round(sum(a["spearman"]) / len(seeds), 4),
                "convergence_25_50_75_100": [
                    round(sum(a["conv_25"]) / len(seeds), 4),
                    round(sum(a["conv_50"]) / len(seeds), 4),
                    round(sum(a["conv_75"]) / len(seeds), 4),
                    round(sum(a["spearman"]) / len(seeds), 4),
                ],
                "pred_accuracy": round(sum(a["pred_acc"]) / len(seeds), 4),
                "logloss": round(sum(a["logloss"]) / len(seeds), 4),
                "mean_drift_rp": round(sum(a["drift"]) / len(seeds), 2),
                "within_policy_sd": round(sum(a["within_policy_sd"]) / len(seeds), 2),
                "rank_distribution": dict(band_counts[fname]),
            }

        universe_results[universe] = {
            "roster_size": len(catalog),
            "players": len(players),
            "seeds": list(seeds),
            "total_matches": total_matches,
            "draw_rate": round(draws / total_matches, 4),
            "ev_vs_random_winrate": round(ev_rand_wins / ev_rand_games, 4) if ev_rand_games else 0.0,
            "models": models_summary,
        }

    # Farming resistance across rolling pair-decay schedules (30 fixed wins in 7d)
    farming: dict[str, dict[str, float]] = {}
    schedules = {
        "no_restriction": lambda: PairWeightTracker(n0=999, floor=1.0),
        "diminishing_3_floor25_7d": lambda: PairWeightTracker(n0=3, floor=0.25, window_seconds=WEEK_SECONDS),
        "zero_reward_after_3_7d": lambda: PairWeightTracker(n0=3, floor=0.0, window_seconds=WEEK_SECONDS, hard_zero_after=3),
    }
    for fname in ("prov_elo", "elo_k16", "glicko1_m0"):
        fobj = formulas[fname]
        farming[fname] = {}
        for sname, mk_tracker in schedules.items():
            st = fobj.initial_state(("farmer", "feeder"))
            tr = mk_tracker()
            for i in range(30):
                ev = _make_event(f"farm-{fname}-{sname}-{i}", "farmer", "feeder", "farmer", float((i + 1) * 3600))
                w = tr.weight_and_record("farmer", "feeder", ev.completed_at)
                fobj.apply_weighted(st, ev, weight_1=w, weight_2=w)
            farming[fname][sname] = round(st["farmer"].rating - INITIAL_RP, 2)

    # Forfeit modes (rated_both vs penalty_only) & anti-exploit check under zero-reward cap
    forfeits: dict[str, Any] = {}
    for fname in ("prov_elo", "glicko1_m0"):
        fobj = formulas[fname]
        forfeits[fname] = {}
        for mode in ("rated_both", "penalty_only"):
            q_deltas: list[float] = []
            opp_deltas: list[float] = []
            for rep in range(30):
                rng_f = random.Random(8000 + rep)
                st = fobj.initial_state(("quitter", "normal"))
                for m in range(20):
                    losing = rng_f.random() < 0.60
                    ev = _make_event(
                        f"f-{fname}-{mode}-{rep}-{m}",
                        "quitter",
                        "normal",
                        "normal" if losing else "quitter",
                        float((m + 1) * 3600),
                        status=MatchLifecycleStatus.FORFEITED if losing else MatchLifecycleStatus.COMPLETED,
                        reason=MatchOutcomeReason.VOLUNTARY_FORFEITURE if losing else MatchOutcomeReason.NORMAL_MATCHUP_COUNT,
                    )
                    if losing:
                        w1, w2, p1_only, p2_only = _forfeit_weights(1.0, 0, mode=mode)
                        fobj.apply_weighted(st, ev, weight_1=w1, weight_2=w2, penalty_only_1=p1_only, penalty_only_2=p2_only)
                    else:
                        fobj.apply_weighted(st, ev)
                q_deltas.append(st["quitter"].rating - INITIAL_RP)
                opp_deltas.append(st["normal"].rating - INITIAL_RP)
            forfeits[fname][mode] = {
                "quitter_mean_delta": round(sum(q_deltas) / len(q_deltas), 2),
                "opponent_mean_delta": round(sum(opp_deltas) / len(opp_deltas), 2),
            }

    # Anti-exploit check: quitter reaches zero-reward limit (pair_weight = 0.0) then forfeits
    anti_exploit: dict[str, float] = {}
    for fname in ("prov_elo", "glicko1_m0"):
        fobj = formulas[fname]
        st = fobj.initial_state(("quitter", "normal"))
        tr = PairWeightTracker(n0=3, floor=0.0, window_seconds=WEEK_SECONDS, hard_zero_after=3)
        for i in range(4):
            ev_pre = _make_event(f"pre-{i}", "quitter", "normal", "quitter", float((i + 1) * 3600))
            w = tr.weight_and_record("quitter", "normal", ev_pre.completed_at)
            fobj.apply_weighted(st, ev_pre, weight_1=w, weight_2=w)
        before = st["quitter"].rating
        ev_forf = _make_event(
            "forf-at-zero-cap", "quitter", "normal", "normal", float(5 * 3600),
            status=MatchLifecycleStatus.FORFEITED, reason=MatchOutcomeReason.VOLUNTARY_FORFEITURE,
        )
        pw = tr.weight_and_record("quitter", "normal", ev_forf.completed_at)
        assert pw == 0.0
        w1, w2, p1_only, p2_only = _forfeit_weights(pw, 0, mode="penalty_only")
        fobj.apply_weighted(st, ev_forf, weight_1=w1, weight_2=w2, penalty_only_1=p1_only, penalty_only_2=p2_only)
        anti_exploit[fname] = round(st["quitter"].rating - before, 2)

    return {
        "initial_rp": INITIAL_RP,
        "universes": universe_results,
        "farming_30_matches": farming,
        "forfeits_q60": forfeits,
        "forfeit_at_zero_pair_weight_delta": anti_exploit,
    }


def main() -> None:
    report = run_validation(matches_per_seed=600, seeds=(101, 202, 303), players_per_tier=8)
    out_path = REPO_ROOT / "data" / "audit" / "competitive_rating_engine_validation.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
