"""Offline simulation interface for future owner-approved rating formulas.

No rating formula is implemented here. The interface lets a future rating
system be evaluated against isolated synthetic or authoritative match sequences
without touching production ratings.
"""

from __future__ import annotations

from collections.abc import Iterable

from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol

from app.competitive.events import CompetitiveResultEvent, build_competitive_result_events
from app.matches.models import MatchLifecycleStatus


@dataclass(frozen=True, slots=True)
class SyntheticMatch:
    match_id: str
    player_1_id: str
    player_2_id: str
    winner_id: str | None
    completed_at: float
    universe_id: str = "naruto"
    game_mode: str = "ranked"
    status: MatchLifecycleStatus = MatchLifecycleStatus.COMPLETED
    outcome_reason: str = "normal_matchup_count"
    dataset_version: str = "synthetic"

    def to_event(self) -> CompetitiveResultEvent:
        events = build_competitive_result_events([self])
        if not events:
            raise ValueError(f"Synthetic match {self.match_id} is not ranking-eligible")
        return events[0]


class RatingFormula(Protocol):
    """Future formula contract; implementations supply their own state type."""

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, Any]: ...

    def apply(
        self,
        state: dict[str, Any],
        event: CompetitiveResultEvent,
    ) -> dict[str, Any]: ...


class NullRatingFormula:
    """Interface-only formula that intentionally produces no rating values."""

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, Any]:
        return {pid: {} for pid in player_ids}

    def apply(
        self, state: dict[str, Any], event: CompetitiveResultEvent
    ) -> dict[str, Any]:
        return state


@dataclass(frozen=True, slots=True)
class SimulationResult:
    events_processed: int
    events_skipped: int
    final_state: Mapping[str, Any]
    duplicate_event_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "events_processed": self.events_processed,
            "events_skipped": self.events_skipped,
            "final_state": dict(self.final_state),
            "duplicate_event_ids": list(self.duplicate_event_ids),
        }


def run_offline_simulation(
    records: Iterable[Any],
    *,
    formula: RatingFormula,
    player_ids: tuple[str, ...],
    synthetic_matches: tuple[SyntheticMatch, ...] = (),
) -> SimulationResult:
    """Process ranking-eligible events exactly once through a formula."""
    events = list(build_competitive_result_events(records))
    events.extend(match.to_event() for match in synthetic_matches)
    events.sort(key=lambda e: (e.completed_at, e.event_id))
    state = formula.initial_state(player_ids)
    seen: set[str] = set()
    duplicates: list[str] = []
    processed = 0
    skipped = 0
    for event in events:
        if event.event_id in seen:
            duplicates.append(event.event_id)
            continue
        seen.add(event.event_id)
        if not event.ranking_eligible or not event.participants:
            skipped += 1
            continue
        state = formula.apply(state, event)
        processed += 1
    return SimulationResult(
        events_processed=processed,
        events_skipped=skipped,
        final_state=state,
        duplicate_event_ids=tuple(sorted(set(duplicates))),
    )


@dataclass(frozen=True, slots=True)
class EloConfig:
    """Configurable baseline Elo parameters for offline experimentation."""

    initial_rating: float = 1000.0
    k_factor: float = 32.0
    placement_k_factor: float = 48.0
    placement_matches: int = 10
    rating_floor: float = 100.0
    win_streak_bonus: float = 0.0
    scale: float = 400.0

    def __post_init__(self) -> None:
        if self.scale <= 0:
            raise ValueError("EloConfig.scale must be > 0")
        if self.k_factor < 0 or self.placement_k_factor < 0:
            raise ValueError("EloConfig K-factors must be >= 0")
        if self.rating_floor < 0:
            raise ValueError("EloConfig.rating_floor must be >= 0")


class ConfigurableEloFormula:
    """Reference Elo baseline implementing RatingFormula."""

    name = "elo_baseline"

    def __init__(self, config: EloConfig | None = None) -> None:
        self.config = config or EloConfig()

    def initial_state(self, player_ids: tuple[str, ...]) -> dict[str, Any]:
        return {
            "ratings": {pid: self.config.initial_rating for pid in player_ids},
            "matches_played": {pid: 0 for pid in player_ids},
            "win_streaks": {pid: 0 for pid in player_ids},
            "deltas": [],
        }

    def expected_score(self, r_a: float, r_b: float) -> float:
        return 1.0 / (1.0 + 10.0 ** ((r_b - r_a) / self.config.scale))

    def apply(self, state: dict[str, Any], event: CompetitiveResultEvent) -> dict[str, Any]:
        ratings: dict[str, float] = state["ratings"]
        played: dict[str, int] = state["matches_played"]
        streaks: dict[str, int] = state["win_streaks"]
        p1, p2 = event.participants[0], event.participants[1]
        r1 = ratings.get(p1, self.config.initial_rating)
        r2 = ratings.get(p2, self.config.initial_rating)
        e1 = self.expected_score(r1, r2)
        e2 = 1.0 - e1

        if event.winner_id == p1:
            s1, s2 = 1.0, 0.0
            streaks[p1] = streaks.get(p1, 0) + 1
            streaks[p2] = 0
        elif event.winner_id == p2:
            s1, s2 = 0.0, 1.0
            streaks[p2] = streaks.get(p2, 0) + 1
            streaks[p1] = 0
        else:
            s1, s2 = 0.5, 0.5
            streaks[p1] = 0
            streaks[p2] = 0

        k1 = self.config.placement_k_factor if played.get(p1, 0) < self.config.placement_matches else self.config.k_factor
        k2 = self.config.placement_k_factor if played.get(p2, 0) < self.config.placement_matches else self.config.k_factor

        d1 = k1 * (s1 - e1) + (self.config.win_streak_bonus if s1 == 1.0 and streaks.get(p1, 0) >= 2 else 0.0)
        d2 = k2 * (s2 - e2) + (self.config.win_streak_bonus if s2 == 1.0 and streaks.get(p2, 0) >= 2 else 0.0)

        new_r1 = max(self.config.rating_floor, r1 + d1)
        new_r2 = max(self.config.rating_floor, r2 + d2)
        ratings[p1] = new_r1
        ratings[p2] = new_r2
        played[p1] = played.get(p1, 0) + 1
        played[p2] = played.get(p2, 0) + 1
        state["deltas"].append((new_r1 - r1, new_r2 - r2))
        return state


def summarize_simulation_metrics(result: SimulationResult, *, initial_rating: float = 1000.0) -> dict[str, Any]:
    """Compute rating distribution and inflation metrics from a SimulationResult."""
    ratings = list((result.final_state or {}).get("ratings", {}).values())
    if not ratings:
        return {"players": 0, "min": 0.0, "max": 0.0, "mean": 0.0, "inflation": 0.0, "matches_processed": result.events_processed}
    mean_r = sum(ratings) / len(ratings)
    return {
        "players": len(ratings),
        "min": min(ratings),
        "max": max(ratings),
        "mean": mean_r,
        "inflation": mean_r - initial_rating,
        "matches_processed": result.events_processed,
    }


__all__ = [
    "ConfigurableEloFormula",
    "EloConfig",
    "RatingFormula",
    "SimulationResult",
    "SyntheticMatch",
    "run_offline_simulation",
    "summarize_simulation_metrics",
]
