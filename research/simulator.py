"""Head-to-head strategic gameplay simulator reusing app.engine & app.resolution."""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

from app.engine import (
    MatchStatus,
    SeededDrawSource,
    assign_role,
    shuffle,
    skip_character,
    start_draft,
)
from app.resolution import DecidedBy, MatchResolutionSuccess, resolve_completed_draft
from research.datasets import LoadedNarutoDataset
from research.policies import DatasetPriors, DisclosureRegime, StrategicPolicy, choose_action


@dataclass(frozen=True, slots=True)
class MatchupMetrics:
    label: str
    dataset_name: str
    matches: int
    p1_wins: int
    p2_wins: int
    draws: int
    p1_win_rate: float
    p2_win_rate: float
    draw_rate: float
    tiebreaker_rate: float
    p1_mean_score: float
    p2_mean_score: float
    p1_mean_skips: float
    p2_mean_skips: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "dataset": self.dataset_name,
            "matches": self.matches,
            "p1_wins": self.p1_wins,
            "p2_wins": self.p2_wins,
            "draws": self.draws,
            "p1_win_rate": round(self.p1_win_rate, 4),
            "p2_win_rate": round(self.p2_win_rate, 4),
            "draw_rate": round(self.draw_rate, 4),
            "tiebreaker_rate": round(self.tiebreaker_rate, 4),
            "p1_mean_score": round(self.p1_mean_score, 2),
            "p2_mean_score": round(self.p2_mean_score, 2),
            "p1_mean_skips": round(self.p1_mean_skips, 3),
            "p2_mean_skips": round(self.p2_mean_skips, 3),
        }


class _ResearchReader:
    def __init__(self, records_by_id: Any, manifest: Any) -> None:
        self._records = records_by_id
        self._manifest = manifest

    def load_manifest(self, dataset_version: str) -> Any:
        return self._manifest

    def get_character(self, dataset_version: str, character_id: str) -> Any:
        return self._records[character_id]


def _play_single_draft(
    dataset: LoadedNarutoDataset,
    priors: DatasetPriors,
    *,
    seed: int,
    policy_a: StrategicPolicy,
    regime_a: DisclosureRegime,
    policy_b: StrategicPolicy,
    regime_b: DisclosureRegime,
) -> tuple[str | None, DecidedBy, int, int, int, int]:
    draw_source = SeededDrawSource(seed=seed)
    rng_a = random.Random(seed * 31 + 1)
    rng_b = random.Random(seed * 31 + 2)
    snap = start_draft(
        match_id=f"lab-{seed}",
        players=("A", "B"),
        universe_id=dataset.dataset_name,
        mode="ranked",
        catalog=dataset.catalog,
        rarity_weights=dataset.rarity_weights,
        dataset_version=f"{dataset.dataset_name}-lab",
        draw_source=draw_source,
    ).snapshot

    while snap.status is MatchStatus.ACTIVE:
        actor = snap.active_player_id
        assert actor is not None
        snap = shuffle(
            snap,
            player_id=actor,
            expected_revision=snap.revision,
            draw_source=draw_source,
        ).snapshot

        pol = policy_a if actor == "A" else policy_b
        reg = regime_a if actor == "A" else regime_b
        rng = rng_a if actor == "A" else rng_b
        act = choose_action(
            snap,
            player_id=actor,
            policy=pol,
            regime=reg,
            dataset=dataset,
            priors=priors,
            rng=rng,
        )
        if act.action_type == "skip" and snap.can_skip():
            snap = skip_character(snap, player_id=actor, expected_revision=snap.revision).snapshot
        else:
            role = act.role or snap.remaining_roles()[actor][0]
            snap = assign_role(
                snap,
                player_id=actor,
                role=role,
                expected_revision=snap.revision,
            ).snapshot

    out = resolve_completed_draft(
        snap, _ResearchReader(dataset.records_by_id, dataset.manifest)
    )
    assert isinstance(out, MatchResolutionSuccess)
    skips_a = 2 - snap.skips_remaining["A"]
    skips_b = 2 - snap.skips_remaining["B"]
    return (
        out.outcome.value,
        out.decided_by,
        out.summary.total_player_1,
        out.summary.total_player_2,
        skips_a,
        skips_b,
    )


def run_head_to_head(
    dataset: LoadedNarutoDataset,
    *,
    label: str,
    policy_1: StrategicPolicy,
    regime_1: DisclosureRegime,
    policy_2: StrategicPolicy,
    regime_2: DisclosureRegime,
    num_paired_seeds: int = 200,
    base_seed: int = 10_000,
    priors: DatasetPriors | None = None,
) -> MatchupMetrics:
    """Run mirrored paired-seed matches (2 * num_paired_seeds total) to cancel turn-order bias."""
    if num_paired_seeds <= 0:
        raise ValueError("num_paired_seeds must be positive")
    pr = priors or DatasetPriors(dataset)
    p1_wins = p2_wins = draws = tiebreakers = 0
    s1_sum = s2_sum = sk1_sum = sk2_sum = 0

    for i in range(num_paired_seeds):
        seed = base_seed + i
        # Forward: A=P1, B=P2
        w, db, t1, t2, k1, k2 = _play_single_draft(
            dataset, pr, seed=seed, policy_a=policy_1, regime_a=regime_1, policy_b=policy_2, regime_b=regime_2
        )
        if w == "player_1_win":
            p1_wins += 1
        elif w == "player_2_win":
            p2_wins += 1
        else:
            draws += 1
        if db is DecidedBy.COMBINED_SCORE:
            tiebreakers += 1
        s1_sum += t1
        s2_sum += t2
        sk1_sum += k1
        sk2_sum += k2

        # Mirrored: A=P2, B=P1 (same draw seed!)
        w, db, t1, t2, k1, k2 = _play_single_draft(
            dataset, pr, seed=seed, policy_a=policy_2, regime_a=regime_2, policy_b=policy_1, regime_b=regime_1
        )
        if w == "player_2_win":
            p1_wins += 1
        elif w == "player_1_win":
            p2_wins += 1
        else:
            draws += 1
        if db is DecidedBy.COMBINED_SCORE:
            tiebreakers += 1
        s1_sum += t2
        s2_sum += t1
        sk1_sum += k2
        sk2_sum += k1

    total = 2 * num_paired_seeds
    return MatchupMetrics(
        label=label,
        dataset_name=dataset.dataset_name,
        matches=total,
        p1_wins=p1_wins,
        p2_wins=p2_wins,
        draws=draws,
        p1_win_rate=p1_wins / total,
        p2_win_rate=p2_wins / total,
        draw_rate=draws / total,
        tiebreaker_rate=tiebreakers / total,
        p1_mean_score=s1_sum / total,
        p2_mean_score=s2_sum / total,
        p1_mean_skips=sk1_sum / total,
        p2_mean_skips=sk2_sum / total,
    )


def run_policy_matrix(
    dataset: LoadedNarutoDataset,
    *,
    num_paired_seeds: int = 200,
    base_seed: int = 10_000,
) -> list[MatchupMetrics]:
    """Evaluate skill gaps and disclosure-regime information value on ``dataset``."""
    priors = DatasetPriors(dataset)
    experiments = [
        # 1. Skill expression under FULL_CURRENT vs RANDOM
        ("skill_greedy_vs_random_full", StrategicPolicy.GREEDY_MAX_SCORE, DisclosureRegime.FULL_CURRENT, StrategicPolicy.RANDOM, DisclosureRegime.FULL_CURRENT),
        ("skill_ev_vs_random_full", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.RANDOM, DisclosureRegime.FULL_CURRENT),
        ("skill_counter_vs_random_full", StrategicPolicy.OPPONENT_COUNTER, DisclosureRegime.FULL_CURRENT, StrategicPolicy.RANDOM, DisclosureRegime.FULL_CURRENT),
        ("strategy_ev_vs_greedy_full", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.GREEDY_MAX_SCORE, DisclosureRegime.FULL_CURRENT),
        ("strategy_counter_vs_greedy_full", StrategicPolicy.OPPONENT_COUNTER, DisclosureRegime.FULL_CURRENT, StrategicPolicy.GREEDY_MAX_SCORE, DisclosureRegime.FULL_CURRENT),
        # 2. Pure disclosure regime impact: same policy (EXPECTED_VALUE_MATCHUP) on both sides
        ("disclosure_full_vs_rarity_only", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.RARITY_ONLY),
        ("disclosure_full_vs_identity_only", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.IDENTITY_ONLY),
        ("disclosure_full_vs_power_only", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.POWER_ONLY),
        ("disclosure_full_vs_fit_only", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FIT_ONLY),
        ("disclosure_full_vs_fit_bands", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FIT_TIERED_BANDS),
        ("disclosure_full_vs_hidden_opponent", StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.FULL_CURRENT, StrategicPolicy.EXPECTED_VALUE_MATCHUP, DisclosureRegime.ASYMMETRIC_HIDDEN_OPPONENT),
        # 3. Skill retention under symmetric restricted disclosure vs RANDOM
        ("skill_fit_bands_vs_random", StrategicPolicy.BLIND_HEURISTIC, DisclosureRegime.FIT_TIERED_BANDS, StrategicPolicy.RANDOM, DisclosureRegime.FIT_TIERED_BANDS),
        ("skill_rarity_only_vs_random", StrategicPolicy.BLIND_HEURISTIC, DisclosureRegime.RARITY_ONLY, StrategicPolicy.RANDOM, DisclosureRegime.RARITY_ONLY),
    ]
    return [
        run_head_to_head(
            dataset,
            label=lbl,
            policy_1=p1,
            regime_1=r1,
            policy_2=p2,
            regime_2=r2,
            num_paired_seeds=num_paired_seeds,
            base_seed=base_seed,
            priors=priors,
        )
        for lbl, p1, r1, p2, r2 in experiments
    ]
