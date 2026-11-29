"""Reproducible offline rating models compatible with app.competitive.simulation.RatingFormula.

Includes:
- S1: Standard fixed-K Elo
- S2: Provisional / Adaptive-K Elo
- S3: Glicko-1 (Glickman 1999) with absence RD growth, optional provisional cap, simultaneous/sequential batching
- S4: Glicko-2 (Glickman 2012) with Illinois volatility algorithm
- S5: TrueSkill-1v1 (Herbrich et al. 2007 1v1 Gaussian factor-graph equations)
- S6: Batch Bradley-Terry MAP reference ceiling
- S9: Multi-universe models (Independent, Global, Global + Variance-Split Offset)
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from app.competitive.events import CompetitiveResultEvent

GLICKO_Q = math.log(10.0) / 400.0
GLICKO2_SCALE = 173.7178
WEEK_SECONDS = 7.0 * 86400.0


def _outcome_pair(event: CompetitiveResultEvent) -> tuple[float, float]:
    if event.winner_id is None:
        return (0.5, 0.5)
    p1, p2 = event.participants
    if event.winner_id == p1:
        return (1.0, 0.0)
    if event.winner_id == p2:
        return (0.0, 1.0)
    return (0.5, 0.5)


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _v_win(t: float) -> float:
    cdf = max(1e-12, _norm_cdf(t))
    return _norm_pdf(t) / cdf


def _w_win(t: float) -> float:
    v = _v_win(t)
    return v * (v + t)


def _v_draw(t: float, margin: float) -> float:
    a = _norm_cdf(margin - t) - _norm_cdf(-margin - t)
    if a < 1e-12:
        return 0.0
    return (_norm_pdf(-margin - t) - _norm_pdf(margin - t)) / a


def _w_draw(t: float, margin: float) -> float:
    a = max(1e-12, _norm_cdf(margin - t) - _norm_cdf(-margin - t))
    v = _v_draw(t, margin)
    num = (margin - t) * _norm_pdf(margin - t) + (margin + t) * _norm_pdf(-margin - t)
    return v * v + num / a


@dataclass(frozen=True, slots=True)
class PlayerRatingState:
    rating: float
    rd: float = 0.0
    sigma: float = 0.06
    games: int = 0
    last_active_at: float | None = None


class EloFormula:
    """Standard fixed-K Elo (S1)."""

    def __init__(self, *, k: float = 24.0, initial_rating: float = 1500.0) -> None:
        self.k = float(k)
        self.initial_rating = float(initial_rating)

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, PlayerRatingState]:
        return {pid: PlayerRatingState(rating=self.initial_rating) for pid in player_ids}

    def expected_score(self, r_a: float, r_b: float) -> float:
        return 1.0 / (1.0 + 10.0 ** ((r_b - r_a) / 400.0))

    def apply_weighted(
        self,
        state: dict[str, PlayerRatingState],
        event: CompetitiveResultEvent,
        *,
        weight_1: float = 1.0,
        weight_2: float = 1.0,
        penalty_only_1: bool = False,
        penalty_only_2: bool = False,
    ) -> dict[str, PlayerRatingState]:
        p1, p2 = event.participants
        s1 = state.get(p1, PlayerRatingState(rating=self.initial_rating))
        s2 = state.get(p2, PlayerRatingState(rating=self.initial_rating))
        res1, res2 = _outcome_pair(event)
        e1 = self.expected_score(s1.rating, s2.rating)
        e2 = 1.0 - e1
        k1 = self._k_for(s1.games)
        k2 = self._k_for(s2.games)
        d1 = k1 * weight_1 * (res1 - e1)
        d2 = k2 * weight_2 * (res2 - e2)
        if penalty_only_1 and d1 > 0.0:
            d1 = 0.0
        if penalty_only_2 and d2 > 0.0:
            d2 = 0.0
        state[p1] = PlayerRatingState(rating=s1.rating + d1, games=s1.games + 1, last_active_at=event.completed_at)
        state[p2] = PlayerRatingState(rating=s2.rating + d2, games=s2.games + 1, last_active_at=event.completed_at)
        return state

    def _k_for(self, games: int) -> float:
        return self.k

    def apply(self, state: dict[str, PlayerRatingState], event: CompetitiveResultEvent) -> dict[str, PlayerRatingState]:
        return self.apply_weighted(state, event)


class ProvisionalEloFormula(EloFormula):
    """Adaptive-K Elo with newcomer schedule (S2)."""

    def __init__(
        self,
        *,
        k0: float = 40.0,
        k1: float = 24.0,
        k2: float = 16.0,
        bp1: int = 10,
        bp2: int = 30,
        initial_rating: float = 1500.0,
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
    g_j = glicko1_g(rd_j)
    return 1.0 / (1.0 + 10.0 ** (-g_j * (r_i - r_j) / 400.0))


def glicko1_update_player(
    r: float,
    rd: float,
    opponents: Iterable[tuple[float, float, float, float]],
    *,
    rd_floor: float = 50.0,
    rd_cap: float = 350.0,
    provisional_delta_cap: float | None = None,
    provisional_rd_threshold: float = 110.0,
) -> tuple[float, float]:
    """Authoritative Glickman (1999) Glicko-1 period update for one player.

    opponents: iterable of (opp_r, opp_rd, score_s, weight_w).
    """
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
    if provisional_delta_cap is not None and rd > provisional_rd_threshold:
        delta = max(-provisional_delta_cap, min(provisional_delta_cap, delta))
    return (r + delta, new_rd)


class Glicko1Formula:
    """Glicko-1 per-match (or period) rating formula (S3)."""

    def __init__(
        self,
        *,
        initial_rating: float = 1500.0,
        initial_rd: float = 250.0,
        rd_floor: float = 50.0,
        rd_cap: float = 350.0,
        c_per_sqrt_week: float = 37.0,
        provisional_delta_cap: float | None = 150.0,
    ) -> None:
        self.initial_rating = float(initial_rating)
        self.initial_rd = float(initial_rd)
        self.rd_floor = float(rd_floor)
        self.rd_cap = float(rd_cap)
        self.c_per_sqrt_week = float(c_per_sqrt_week)
        self.provisional_delta_cap = provisional_delta_cap

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, PlayerRatingState]:
        return {
            pid: PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd)
            for pid in player_ids
        }

    def _inflate_rd(self, state: PlayerRatingState, event_time: float) -> float:
        if state.last_active_at is None or event_time <= state.last_active_at or self.c_per_sqrt_week <= 0.0:
            return min(self.rd_cap, max(self.rd_floor, state.rd))
        weeks = (event_time - state.last_active_at) / WEEK_SECONDS
        inflated = math.sqrt(state.rd**2 + (self.c_per_sqrt_week**2) * weeks)
        return min(self.rd_cap, max(self.rd_floor, inflated))

    def expected_score(self, r_a: float, rd_a: float, r_b: float, rd_b: float) -> float:
        # Combined RD predictive probability (Glickman 1999)
        g_comb = glicko1_g(math.sqrt(rd_a**2 + rd_b**2))
        return 1.0 / (1.0 + 10.0 ** (-g_comb * (r_a - r_b) / 400.0))

    def apply_weighted(
        self,
        state: dict[str, PlayerRatingState],
        event: CompetitiveResultEvent,
        *,
        weight_1: float = 1.0,
        weight_2: float = 1.0,
        penalty_only_1: bool = False,
        penalty_only_2: bool = False,
    ) -> dict[str, PlayerRatingState]:
        p1, p2 = event.participants
        s1 = state.get(p1, PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd))
        s2 = state.get(p2, PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd))
        rd1_pre = self._inflate_rd(s1, event.completed_at)
        rd2_pre = self._inflate_rd(s2, event.completed_at)
        res1, res2 = _outcome_pair(event)

        # Simultaneous pre-state update (standard Glicko)
        r1_new, rd1_new = glicko1_update_player(
            s1.rating,
            rd1_pre,
            [(s2.rating, rd2_pre, res1, weight_1)],
            rd_floor=self.rd_floor,
            rd_cap=self.rd_cap,
            provisional_delta_cap=self.provisional_delta_cap,
        )
        r2_new, rd2_new = glicko1_update_player(
            s2.rating,
            rd2_pre,
            [(s1.rating, rd1_pre, res2, weight_2)],
            rd_floor=self.rd_floor,
            rd_cap=self.rd_cap,
            provisional_delta_cap=self.provisional_delta_cap,
        )
        if penalty_only_1 and r1_new > s1.rating:
            r1_new, rd1_new = s1.rating, rd1_pre
        if penalty_only_2 and r2_new > s2.rating:
            r2_new, rd2_new = s2.rating, rd2_pre

        state[p1] = PlayerRatingState(rating=r1_new, rd=rd1_new, games=s1.games + 1, last_active_at=event.completed_at)
        state[p2] = PlayerRatingState(rating=r2_new, rd=rd2_new, games=s2.games + 1, last_active_at=event.completed_at)
        return state

    def apply(self, state: dict[str, PlayerRatingState], event: CompetitiveResultEvent) -> dict[str, PlayerRatingState]:
        return self.apply_weighted(state, event)


def _g2_g(phi: float) -> float:
    return 1.0 / math.sqrt(1.0 + 3.0 * (phi**2) / (math.pi**2))


def _g2_e(mu: float, mu_j: float, phi_j: float) -> float:
    return 1.0 / (1.0 + math.exp(-_g2_g(phi_j) * (mu - mu_j)))


def glicko2_update_player(
    r: float,
    rd: float,
    sigma: float,
    opponents: Iterable[tuple[float, float, float, float]],
    *,
    tau: float = 0.5,
    rd_floor: float = 50.0,
    rd_cap: float = 350.0,
) -> tuple[float, float, float]:
    """Authoritative Glickman (2012) Glicko-2 update with Illinois volatility solver."""
    mu = (r - 1500.0) / GLICKO2_SCALE
    phi = rd / GLICKO2_SCALE

    opp_terms: list[tuple[float, float, float, float]] = []
    inv_v = 0.0
    delta_num = 0.0
    for r_j, rd_j, s_j, w_j in opponents:
        if w_j <= 0.0:
            continue
        mu_j = (r_j - 1500.0) / GLICKO2_SCALE
        phi_j = rd_j / GLICKO2_SCALE
        g_j = _g2_g(phi_j)
        e_j = _g2_e(mu, mu_j, phi_j)
        inv_v += w_j * (g_j**2) * e_j * (1.0 - e_j)
        delta_num += w_j * g_j * (s_j - e_j)
        opp_terms.append((g_j, e_j, s_j, w_j))

    if not opp_terms or inv_v <= 0.0:
        phi_star = math.sqrt(phi**2 + sigma**2)
        new_rd = max(rd_floor, min(rd_cap, phi_star * GLICKO2_SCALE))
        return (r, new_rd, sigma)

    v = 1.0 / inv_v
    delta = v * delta_num
    a = math.log(sigma**2)
    tau2 = tau**2

    def f(x: float) -> float:
        ex = math.exp(x)
        d2 = delta**2
        p2 = phi**2
        num = ex * (d2 - p2 - v - ex)
        den = 2.0 * ((p2 + v + ex) ** 2)
        return (num / den) - ((x - a) / tau2)

    A = a
    if delta**2 > phi**2 + v:
        B = math.log(delta**2 - phi**2 - v)
    else:
        k = 1
        while f(a - k * tau) < 0.0 and k < 100:
            k += 1
        B = a - k * tau

    fA = f(A)
    fB = f(B)
    for _ in range(100):
        if abs(B - A) <= 1e-6:
            break
        C = A + (A - B) * fA / (fB - fA)
        fC = f(C)
        if fC * fB <= 0.0:
            A = B
            fA = fB
        else:
            fA /= 2.0
        B = C
        fB = fC

    new_sigma = math.exp(A / 2.0)
    phi_star = math.sqrt(phi**2 + new_sigma**2)
    new_phi = 1.0 / math.sqrt((1.0 / (phi_star**2)) + (1.0 / v))
    new_mu = mu + (new_phi**2) * delta_num

    new_r = 1500.0 + GLICKO2_SCALE * new_mu
    new_rd = max(rd_floor, min(rd_cap, GLICKO2_SCALE * new_phi))
    return (new_r, new_rd, new_sigma)


class Glicko2Formula:
    """Glicko-2 per-match rating formula (S4)."""

    def __init__(
        self,
        *,
        initial_rating: float = 1500.0,
        initial_rd: float = 250.0,
        initial_sigma: float = 0.06,
        tau: float = 0.5,
        rd_floor: float = 50.0,
        rd_cap: float = 350.0,
    ) -> None:
        self.initial_rating = float(initial_rating)
        self.initial_rd = float(initial_rd)
        self.initial_sigma = float(initial_sigma)
        self.tau = float(tau)
        self.rd_floor = float(rd_floor)
        self.rd_cap = float(rd_cap)

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, PlayerRatingState]:
        return {
            pid: PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd, sigma=self.initial_sigma)
            for pid in player_ids
        }

    def apply_weighted(
        self,
        state: dict[str, PlayerRatingState],
        event: CompetitiveResultEvent,
        *,
        weight_1: float = 1.0,
        weight_2: float = 1.0,
    ) -> dict[str, PlayerRatingState]:
        p1, p2 = event.participants
        s1 = state.get(p1, PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd, sigma=self.initial_sigma))
        s2 = state.get(p2, PlayerRatingState(rating=self.initial_rating, rd=self.initial_rd, sigma=self.initial_sigma))
        res1, res2 = _outcome_pair(event)
        r1_new, rd1_new, sig1_new = glicko2_update_player(
            s1.rating, s1.rd, s1.sigma, [(s2.rating, s2.rd, res1, weight_1)],
            tau=self.tau, rd_floor=self.rd_floor, rd_cap=self.rd_cap,
        )
        r2_new, rd2_new, sig2_new = glicko2_update_player(
            s2.rating, s2.rd, s2.sigma, [(s1.rating, s1.rd, res2, weight_2)],
            tau=self.tau, rd_floor=self.rd_floor, rd_cap=self.rd_cap,
        )
        state[p1] = PlayerRatingState(rating=r1_new, rd=rd1_new, sigma=sig1_new, games=s1.games + 1, last_active_at=event.completed_at)
        state[p2] = PlayerRatingState(rating=r2_new, rd=rd2_new, sigma=sig2_new, games=s2.games + 1, last_active_at=event.completed_at)
        return state

    def apply(self, state: dict[str, PlayerRatingState], event: CompetitiveResultEvent) -> dict[str, PlayerRatingState]:
        return self.apply_weighted(state, event)


class TrueSkill1v1Formula:
    """Clean-room TrueSkill-1v1 implementation (Herbrich et al. 2007 Gaussian equations, S5)."""

    def __init__(
        self,
        *,
        mu0: float = 25.0,
        sigma0: float = 25.0 / 3.0,
        beta: float = 25.0 / 6.0,
        tau: float = 25.0 / 300.0,
        draw_prob: float = 0.03,
        sigma_floor: float = 1.0,
    ) -> None:
        self.mu0 = float(mu0)
        self.sigma0 = float(sigma0)
        self.beta = float(beta)
        self.tau = float(tau)
        self.sigma_floor = float(sigma_floor)
        # Draw margin from exact inverse normal CDF for 2-player draw probability
        from statistics import NormalDist

        p_draw = max(0.0, min(0.99, float(draw_prob)))
        self.draw_margin = math.sqrt(2.0) * self.beta * NormalDist().inv_cdf((1.0 + p_draw) / 2.0)

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, PlayerRatingState]:
        return {
            pid: PlayerRatingState(rating=self.mu0, rd=self.sigma0)
            for pid in player_ids
        }

    def apply(self, state: dict[str, PlayerRatingState], event: CompetitiveResultEvent) -> dict[str, PlayerRatingState]:
        p1, p2 = event.participants
        s1 = state.get(p1, PlayerRatingState(rating=self.mu0, rd=self.sigma0))
        s2 = state.get(p2, PlayerRatingState(rating=self.mu0, rd=self.sigma0))
        sig1 = math.sqrt(s1.rd**2 + self.tau**2)
        sig2 = math.sqrt(s2.rd**2 + self.tau**2)
        c = math.sqrt(2.0 * self.beta**2 + sig1**2 + sig2**2)
        res1, _ = _outcome_pair(event)
        eps = self.draw_margin / c

        if res1 == 0.5:
            t = (s1.rating - s2.rating) / c
            v = _v_draw(t, eps)
            w = _w_draw(t, eps)
            sign1, sign2 = 1.0, -1.0
        else:
            win_mu, lose_mu = (s1.rating, s2.rating) if res1 == 1.0 else (s2.rating, s1.rating)
            t = (win_mu - lose_mu) / c
            v = _v_win(t - eps)
            w = _w_win(t - eps)
            sign1, sign2 = (1.0, -1.0) if res1 == 1.0 else (-1.0, 1.0)

        mu1_new = s1.rating + sign1 * ((sig1**2) / c) * v
        mu2_new = s2.rating + sign2 * ((sig2**2) / c) * v
        sig1_new = max(self.sigma_floor, sig1 * math.sqrt(max(1e-6, 1.0 - ((sig1**2) / (c**2)) * w)))
        sig2_new = max(self.sigma_floor, sig2 * math.sqrt(max(1e-6, 1.0 - ((sig2**2) / (c**2)) * w)))

        state[p1] = PlayerRatingState(rating=mu1_new, rd=sig1_new, games=s1.games + 1, last_active_at=event.completed_at)
        state[p2] = PlayerRatingState(rating=mu2_new, rd=sig2_new, games=s2.games + 1, last_active_at=event.completed_at)
        return state


def fit_bradley_terry_map(
    events: Iterable[CompetitiveResultEvent],
    player_ids: tuple[str, ...],
    *,
    prior_sd: float = 1.5,
    max_iter: int = 80,
) -> dict[str, float]:
    """Batch Bradley-Terry MAP reference ceiling (S6) using Newton-Raphson / L2-regularized MLE."""
    idx = {pid: i for i, pid in enumerate(player_ids)}
    n = len(player_ids)
    theta = [0.0] * n
    obs: list[tuple[int, int, float]] = []
    for ev in events:
        if not ev.ranking_eligible:
            continue
        p1, p2 = ev.participants
        if p1 in idx and p2 in idx:
            s1, _ = _outcome_pair(ev)
            obs.append((idx[p1], idx[p2], s1))

    if not obs or n == 0:
        return {pid: 1500.0 for pid in player_ids}

    inv_var = 1.0 / (prior_sd**2)
    scale = 400.0 / math.log(10.0)
    for _ in range(max_iter):
        grad = [-inv_var * t for t in theta]
        hess = [inv_var] * n
        for i, j, s1 in obs:
            diff = max(-15.0, min(15.0, theta[i] - theta[j]))
            p = 1.0 / (1.0 + math.exp(-diff))
            w = p * (1.0 - p)
            grad[i] += s1 - p
            grad[j] += (1.0 - s1) - (1.0 - p)
            hess[i] += w
            hess[j] += w
        max_step = 0.0
        for k in range(n):
            step = grad[k] / hess[k]
            theta[k] += 0.8 * step
            max_step = max(max_step, abs(step))
        mean_t = sum(theta) / n
        theta = [t - mean_t for t in theta]
        if max_step < 1e-6:
            break

    return {pid: 1500.0 + scale * theta[idx[pid]] for pid in player_ids}


class GlobalPlusOffsetGlicko1:
    """Multi-universe hybrid model (S9): global (r_g, rd_g) + universe offset (delta_u, rd_u)."""

    def __init__(
        self,
        *,
        initial_rating: float = 1500.0,
        initial_global_rd: float = 250.0,
        initial_offset_rd: float = 150.0,
        rd_floor: float = 50.0,
        offset_rd_floor: float = 40.0,
    ) -> None:
        self.initial_rating = float(initial_rating)
        self.initial_global_rd = float(initial_global_rd)
        self.initial_offset_rd = float(initial_offset_rd)
        self.rd_floor = float(rd_floor)
        self.offset_rd_floor = float(offset_rd_floor)

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, dict[str, Any]]:
        return {
            pid: {
                "global_r": self.initial_rating,
                "global_rd": self.initial_global_rd,
                "offsets": {},  # universe_id -> (delta_u, rd_u, games_u)
            }
            for pid in player_ids
        }

    def effective(self, st: Mapping[str, Any], universe_id: str) -> tuple[float, float]:
        off = st["offsets"].get(universe_id, (0.0, self.initial_offset_rd, 0))
        r_eff = st["global_r"] + off[0]
        rd_eff = math.sqrt(st["global_rd"] ** 2 + off[1] ** 2)
        return (r_eff, rd_eff)

    def apply(self, state: dict[str, dict[str, Any]], event: CompetitiveResultEvent) -> dict[str, dict[str, Any]]:
        p1, p2 = event.participants
        u = event.universe_id
        s1 = state[p1]
        s2 = state[p2]
        r1_eff, rd1_eff = self.effective(s1, u)
        r2_eff, rd2_eff = self.effective(s2, u)
        res1, res2 = _outcome_pair(event)

        for pid, st, r_self, rd_self, r_opp, rd_opp, res in (
            (p1, s1, r1_eff, rd1_eff, r2_eff, rd2_eff, res1),
            (p2, s2, r2_eff, rd2_eff, r1_eff, rd1_eff, res2),
        ):
            r_new, _ = glicko1_update_player(
                r_self, rd_self, [(r_opp, rd_opp, res, 1.0)], rd_floor=self.rd_floor
            )
            delta = r_new - r_self
            g_rd = st["global_rd"]
            off_r, off_rd, off_g = st["offsets"].get(u, (0.0, self.initial_offset_rd, 0))
            tot_var = g_rd**2 + off_rd**2
            wg = (g_rd**2) / tot_var
            wu = 1.0 - wg

            # Variance-split update for global and universe offset
            g_j = glicko1_g(rd_opp)
            e_j = glicko1_expected(r_self, r_opp, rd_opp)
            info = (GLICKO_Q**2) * (g_j**2) * e_j * (1.0 - e_j)
            new_g_rd = max(self.rd_floor, math.sqrt(1.0 / ((1.0 / g_rd**2) + wg * info)))
            new_off_rd = max(self.offset_rd_floor, math.sqrt(1.0 / ((1.0 / off_rd**2) + wu * info)))
            st["global_r"] += wg * delta
            st["global_rd"] = new_g_rd
            st["offsets"][u] = (off_r + wu * delta, new_off_rd, off_g + 1)
        return state


class PairWeightTracker:
    """Rolling-window pair dampening tracker: weight = max(floor, min(1, n0 / k))."""

    def __init__(self, *, n0: int = 3, floor: float = 0.25, window_seconds: float = 7.0 * 86400.0) -> None:
        self.n0 = int(n0)
        self.floor = float(floor)
        self.window_seconds = float(window_seconds)
        self.history: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def weight_and_record(self, p1: str, p2: str, timestamp: float) -> float:
        key = (p1, p2) if p1 <= p2 else (p2, p1)
        q = self.history[key]
        cutoff = timestamp - self.window_seconds
        while q and q[0] < cutoff:
            q.popleft()
        k = len(q) + 1
        q.append(timestamp)
        if k <= self.n0:
            return 1.0
        return max(self.floor, min(1.0, self.n0 / float(k)))


def verify_published_worked_examples() -> dict[str, Any]:
    """Verify Glicko-1 (1999) and Glicko-2 (2012) against Glickman's published worked examples."""
    # Glickman (1999) worked example: r=1500, RD=200 vs (1400,30,1), (1550,100,0), (1700,300,0)
    # Published target: r' ≈ 1464, RD' ≈ 151.4
    g1_opps = [(1400.0, 30.0, 1.0, 1.0), (1550.0, 100.0, 0.0, 1.0), (1700.0, 300.0, 0.0, 1.0)]
    g1_r, g1_rd = glicko1_update_player(1500.0, 200.0, g1_opps, rd_floor=30.0)

    # Glickman (2012) worked example: r=1500, RD=200, sigma=0.06, tau=0.5 vs same 3 opponents
    # Published target: r' ≈ 1464.06, RD' ≈ 151.52, sigma' ≈ 0.05999
    g2_r, g2_rd, g2_sig = glicko2_update_player(1500.0, 200.0, 0.06, g1_opps, tau=0.5, rd_floor=30.0)

    # Unequal-RD non-zero-sum check: r1=1500 (RD=300) beats r2=1500 (RD=50)
    f = Glicko1Formula(initial_rd=250.0, rd_floor=50.0, provisional_delta_cap=None)
    st = {
        "a": PlayerRatingState(rating=1500.0, rd=300.0),
        "b": PlayerRatingState(rating=1500.0, rd=50.0),
    }
    ev = CompetitiveResultEvent(
        event_id="nz-1", match_id="nz-1", universe_id="naruto", game_mode="ranked",
        participants=("a", "b"), winner_id="a", loser_id="b", outcome_reason="normal_matchup_count",
        completed_at=1000.0, dataset_version="v1", scoring_version="SCORE-1.0", resolution_version="RES-1.0",
        team_scores=(400, 350), role_matchups=(), category="ranked_win", ranking_eligible=True, statistics_eligible=True,
    )
    f.apply(st, ev)
    da = st["a"].rating - 1500.0
    db = st["b"].rating - 1500.0

    return {
        "glicko1_worked_example": {"r": round(g1_r, 2), "rd": round(g1_rd, 2), "expected_r": 1464.0, "expected_rd": 151.4},
        "glicko2_worked_example": {"r": round(g2_r, 2), "rd": round(g2_rd, 2), "sigma": round(g2_sig, 5), "expected_r": 1464.06, "expected_rd": 151.52, "expected_sigma": 0.05999},
        "unequal_rd_non_zero_sum": {"delta_high_rd": round(da, 2), "delta_low_rd": round(db, 2), "sum_deltas": round(da + db, 2)},
    }
