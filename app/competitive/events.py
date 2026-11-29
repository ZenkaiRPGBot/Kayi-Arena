"""Minimal durable event contract for a future competitive ranking processor.

Events are derived only from immutable stored match records. They never depend
on Telegram delivery, current usernames, current ratings or in-memory sessions.
The future processor can use ``event_id`` as a durable exactly-once key.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from app.competitive.eligibility import (
    CATEGORY_FORFEIT,
    CATEGORY_FRIENDLY,
    CATEGORY_INACTIVITY,
    CATEGORY_RANKED_DRAW,
    CATEGORY_RANKED_LOSS,
    CATEGORY_RANKED_WIN,
    classify_competitive_result,
)

RANKING_CATEGORIES = {
    CATEGORY_RANKED_WIN,
    CATEGORY_RANKED_LOSS,
    CATEGORY_RANKED_DRAW,
}
STATISTICS_CATEGORIES = RANKING_CATEGORIES | {
    CATEGORY_FRIENDLY,
    CATEGORY_FORFEIT,
    CATEGORY_INACTIVITY,
}


@dataclass(frozen=True, slots=True)
class CompetitiveResultEvent:
    """Immutable, replay-safe view of one finalized match result."""

    event_id: str
    match_id: str
    universe_id: str
    game_mode: str
    participants: tuple[str, str]
    winner_id: str | None
    loser_id: str | None
    outcome_reason: str
    completed_at: float
    dataset_version: str
    scoring_version: str | None
    resolution_version: str | None
    team_scores: tuple[int | None, int | None]
    role_matchups: tuple[Mapping[str, Any], ...]
    category: str
    ranking_eligible: bool
    statistics_eligible: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "match_id": self.match_id,
            "universe_id": self.universe_id,
            "game_mode": self.game_mode,
            "participants": list(self.participants),
            "winner_id": self.winner_id,
            "loser_id": self.loser_id,
            "outcome_reason": self.outcome_reason,
            "completed_at": self.completed_at,
            "dataset_version": self.dataset_version,
            "scoring_version": self.scoring_version,
            "resolution_version": self.resolution_version,
            "team_scores": list(self.team_scores),
            "role_matchups": [dict(m) for m in self.role_matchups],
            "category": self.category,
            "ranking_eligible": self.ranking_eligible,
            "statistics_eligible": self.statistics_eligible,
        }


def _value(record: Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def build_competitive_result_events(
    records: Iterable[Any],
    *,
    include_statistics_events: bool = False,
) -> tuple[CompetitiveResultEvent, ...]:
    """Return one immutable event per finalized match ID.

    Default yields only normally completed Ranked events suitable for a future
    ranking processor. ``include_statistics_events`` additionally yields the
    approved statistics-eligible friendly/forfeit/inactivity outcomes, still
    deduplicated by match ID.
    """
    allowed = RANKING_CATEGORIES if not include_statistics_events else STATISTICS_CATEGORIES
    seen: set[str] = set()
    events: list[CompetitiveResultEvent] = []
    for record in records:
        decision = classify_competitive_result(record)
        if decision.category not in allowed or not decision.eligible:
            continue
        match_id = str(_value(record, "match_id") or "")
        if not match_id or match_id in seen:
            continue
        seen.add(match_id)
        outcome = _value(record, "outcome")
        resolution = _value(outcome, "resolution") if outcome is not None else None
        matchups = _value(resolution, "matchups") if resolution is not None else ()
        summary = _value(resolution, "summary") if resolution is not None else None
        p1 = str(_value(record, "player_1_id") or "")
        p2 = str(_value(record, "player_2_id") or "")
        winner = _value(record, "winner_id")
        loser = _value(record, "loser_id")
        events.append(
            CompetitiveResultEvent(
                event_id=match_id,
                match_id=match_id,
                universe_id=str(_value(record, "universe_id") or ""),
                game_mode=str(_value(record, "game_mode") or ""),
                participants=(p1, p2),
                winner_id=str(winner) if winner is not None else None,
                loser_id=str(loser) if loser is not None else None,
                outcome_reason=str(_value(record, "outcome_reason") or ""),
                completed_at=float(_value(record, "completed_at") or 0.0),
                dataset_version=str(_value(record, "dataset_version") or ""),
                scoring_version=(
                    str(_value(record, "scoring_version"))
                    if _value(record, "scoring_version") is not None
                    else None
                ),
                resolution_version=(
                    str(_value(record, "resolution_version"))
                    if _value(record, "resolution_version") is not None
                    else None
                ),
                team_scores=(
                    (
                        int(_value(summary, "total_player_1"))
                        if _value(summary, "total_player_1") is not None
                        else None,
                        int(_value(summary, "total_player_2"))
                        if _value(summary, "total_player_2") is not None
                        else None,
                    )
                    if summary is not None
                    else (None, None)
                ),
                role_matchups=tuple(
                    m.to_dict() if hasattr(m, "to_dict") else dict(m)
                    for m in (matchups or ())
                ),
                category=decision.category,
                ranking_eligible=decision.ranking_eligible,
                statistics_eligible=decision.statistics_eligible,
            )
        )
    return tuple(events)
