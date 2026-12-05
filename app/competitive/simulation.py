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


__all__ = [
    "NullRatingFormula",
    "RatingFormula",
    "SimulationResult",
    "SyntheticMatch",
    "run_offline_simulation",
]
