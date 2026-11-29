"""Disclosure regimes and strategic decision policies for Kayi Arena research."""

from __future__ import annotations

import random
from dataclasses import dataclass
from enum import Enum
from typing import Mapping

from app.engine import DraftSnapshot, ROLES
from app.scoring import SCORE_1_0_CONFIG, SCORING_ROLES
from research.datasets import EvaluatedCharacterInfo, LoadedNarutoDataset


class DisclosureRegime(str, Enum):
    """Information-disclosure alternatives evaluated in the research lab."""

    FULL_CURRENT = "full_current"
    RARITY_ONLY = "rarity_only"
    IDENTITY_ONLY = "identity_only"
    POWER_ONLY = "power_only"
    FIT_ONLY = "fit_only"
    FIT_TIERED_BANDS = "fit_tiered_bands"
    ASYMMETRIC_HIDDEN_OPPONENT = "asymmetric_hidden_opponent"


class StrategicPolicy(str, Enum):
    """Player decision heuristics evaluated across disclosure regimes."""

    RANDOM = "random"
    GREEDY_MAX_SCORE = "greedy_max_score"
    EXPECTED_VALUE_MATCHUP = "expected_value_matchup"
    OPPONENT_COUNTER = "opponent_counter"
    BLIND_HEURISTIC = "blind_heuristic"


@dataclass(frozen=True, slots=True)
class PolicyAction:
    action_type: str  # "assign" | "skip"
    role: str | None = None


def _fit_band(fit_val: int) -> int:
    if fit_val <= 1:
        return 0  # Weak (0-1)
    if fit_val <= 3:
        return 1  # Viable (2-3)
    return 2  # Strong (4-5)


class DatasetPriors:
    """Precomputed conditional expected scores for partial-disclosure heuristics."""

    def __init__(self, dataset: LoadedNarutoDataset) -> None:
        chars = list(dataset.characters.values())
        self.mean_role_score: dict[str, float] = {}
        self.by_rarity_role: dict[tuple[str, str], float] = {}
        self.by_power_role: dict[tuple[int, str], float] = {}
        self.by_fit_role: dict[tuple[int, str], float] = {}
        self.by_band_role: dict[tuple[int, str], float] = {}

        for role in SCORING_ROLES:
            vals = [c.scores[role] for c in chars]
            self.mean_role_score[role] = sum(vals) / max(1, len(vals))

            for rar in ("Common", "Uncommon", "Rare", "Epic", "Legendary"):
                sub = [c.scores[role] for c in chars if c.rarity == rar]
                self.by_rarity_role[(rar, role)] = sum(sub) / len(sub) if sub else self.mean_role_score[role]

            for pwr in range(1, 6):
                sub = [c.scores[role] for c in chars if c.power == pwr]
                self.by_power_role[(pwr, role)] = sum(sub) / len(sub) if sub else self.mean_role_score[role]

            for ft in range(0, 6):
                sub = [c.scores[role] for c in chars if c.fit[role] == ft]
                self.by_fit_role[(ft, role)] = sum(sub) / len(sub) if sub else self.mean_role_score[role]

            for bnd in (0, 1, 2):
                sub = [c.scores[role] for c in chars if _fit_band(c.fit[role]) == bnd]
                self.by_band_role[(bnd, role)] = sum(sub) / len(sub) if sub else self.mean_role_score[role]


def _estimate_role_score(
    char: EvaluatedCharacterInfo,
    role_title: str,
    regime: DisclosureRegime,
    priors: DatasetPriors,
) -> float:
    r_key = role_title.lower()
    if regime in {DisclosureRegime.FULL_CURRENT, DisclosureRegime.ASYMMETRIC_HIDDEN_OPPONENT}:
        return float(char.scores[r_key])
    if regime is DisclosureRegime.RARITY_ONLY:
        return priors.by_rarity_role[(char.rarity, r_key)]
    if regime is DisclosureRegime.IDENTITY_ONLY:
        return priors.mean_role_score[r_key]
    if regime is DisclosureRegime.POWER_ONLY:
        return priors.by_power_role[(char.power, r_key)]
    if regime is DisclosureRegime.FIT_ONLY:
        return priors.by_fit_role[(char.fit[r_key], r_key)]
    if regime is DisclosureRegime.FIT_TIERED_BANDS:
        return priors.by_band_role[(_fit_band(char.fit[r_key]), r_key)]
    return priors.mean_role_score[r_key]


def choose_action(
    snap: DraftSnapshot,
    *,
    player_id: str,
    policy: StrategicPolicy,
    regime: DisclosureRegime,
    dataset: LoadedNarutoDataset,
    priors: DatasetPriors,
    rng: random.Random,
) -> PolicyAction:
    """Select an assign or skip action using only information permitted by ``regime``."""
    remaining = snap.remaining_roles()[player_id]
    assert remaining
    assert snap.held_character is not None
    drawn_id = snap.held_character.character_id
    char = dataset.characters[drawn_id]
    other_id = [p for p in snap.players if p != player_id][0]
    opp_team = snap.teams[other_id]

    if policy is StrategicPolicy.RANDOM:
        return PolicyAction(action_type="assign", role=rng.choice(remaining))

    est_scores = {r: _estimate_role_score(char, r, regime, priors) for r in remaining}
    best_role = max(remaining, key=lambda r: (est_scores[r], r))
    best_est = est_scores[best_role]

    # Skip evaluation: compare best estimated score against expected redraw baseline (~54)
    if snap.can_skip() and policy in {
        StrategicPolicy.GREEDY_MAX_SCORE,
        StrategicPolicy.EXPECTED_VALUE_MATCHUP,
        StrategicPolicy.OPPONENT_COUNTER,
        StrategicPolicy.BLIND_HEURISTIC,
    }:
        skip_threshold = 44.0 if snap.skips_remaining[player_id] == 2 else 40.0
        if best_est < skip_threshold:
            return PolicyAction(action_type="skip")

    if policy in {StrategicPolicy.GREEDY_MAX_SCORE, StrategicPolicy.BLIND_HEURISTIC}:
        return PolicyAction(action_type="assign", role=best_role)

    # Opponent-aware policies (EV_MATCHUP and OPPONENT_COUNTER)
    can_see_opponent = regime is not DisclosureRegime.ASYMMETRIC_HIDDEN_OPPONENT
    role_values: dict[str, float] = {}
    for r in remaining:
        our_val = est_scores[r]
        if can_see_opponent and r in opp_team:
            opp_char = dataset.characters[opp_team[r]]
            opp_val = _estimate_role_score(opp_char, r, regime, priors)
            margin = our_val - opp_val
            if policy is StrategicPolicy.OPPONENT_COUNTER:
                # Reward winning narrowly without wasting high scores; penalize hopeless loss
                if margin > 0:
                    role_values[r] = 100.0 - margin * 0.25
                elif margin == 0:
                    role_values[r] = 50.0
                else:
                    role_values[r] = margin * 0.5
            else:  # EXPECTED_VALUE_MATCHUP
                if margin > 0:
                    role_values[r] = 1.0 + 0.002 * margin
                elif margin == 0:
                    role_values[r] = 0.5
                else:
                    role_values[r] = 0.002 * margin
        else:
            # Open slot: compare against dataset prior for that role
            prior = priors.mean_role_score[r.lower()]
            margin = our_val - prior
            role_values[r] = 0.5 + 0.015 * margin

    chosen = max(remaining, key=lambda r: (role_values[r], est_scores[r], r))
    return PolicyAction(action_type="assign", role=chosen)
