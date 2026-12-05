"""Read-only competitive abuse telemetry.

These indicators are review aids only. They never trigger punishments, rating
changes, matchmaking restrictions or automatic bans.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from app.competitive.eligibility import RANKED


@dataclass(frozen=True, slots=True)
class TelemetryReport:
    repeated_pairs: tuple[tuple[tuple[str, str], int], ...]
    short_completed_matches: tuple[str, ...]
    repeated_forfeits: Mapping[str, int]
    repeated_inactivity_wins: Mapping[str, int]
    concentrated_opponents: Mapping[str, float]
    frequent_ranked_players: Mapping[str, int]
    reciprocal_outcomes: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "repeated_pairs": [[list(pair), count] for pair, count in self.repeated_pairs],
            "short_completed_matches": list(self.short_completed_matches),
            "repeated_forfeits": dict(self.repeated_forfeits),
            "repeated_inactivity_wins": dict(self.repeated_inactivity_wins),
            "concentrated_opponents_pct": dict(self.concentrated_opponents),
            "frequent_ranked_players": dict(self.frequent_ranked_players),
            "reciprocal_outcomes": [list(pair) for pair in self.reciprocal_outcomes],
        }


def _value(record: Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def build_telemetry_report(
    records: Iterable[Any],
    *,
    durations_seconds: Mapping[str, float] | None = None,
    short_match_seconds: float = 30.0,
    repeated_pair_threshold: int = 3,
    concentrated_opponent_pct: float = 50.0,
    frequent_ranked_threshold: int = 20,
) -> TelemetryReport:
    """Derive read-only indicators from stored match metadata."""
    items = list(records)
    durations = durations_seconds or {}
    pair_counts: Counter[tuple[str, str]] = Counter()
    opponent_counts: dict[str, Counter[str]] = defaultdict(Counter)
    forfeits: Counter[str] = Counter()
    inactivity: Counter[str] = Counter()
    ranked_counts: Counter[str] = Counter()
    short_matches: list[str] = []
    wins: dict[tuple[str, str], int] = defaultdict(int)

    for record in items:
        p1 = str(_value(record, "player_1_id") or "")
        p2 = str(_value(record, "player_2_id") or "")
        if not p1 or not p2:
            continue
        pair = tuple(sorted((p1, p2)))
        pair_counts[pair] += 1
        opponent_counts[p1][p2] += 1
        opponent_counts[p2][p1] += 1
        reason = str(_value(record, "outcome_reason") or "")
        if "forfeit" in reason.lower():
            loser = _value(record, "loser_id")
            if loser is not None:
                forfeits[str(loser)] += 1
        if "inactivity" in reason.lower():
            winner = _value(record, "winner_id")
            if winner is not None:
                inactivity[str(winner)] += 1
        if str(_value(record, "game_mode") or "").lower() == RANKED:
            ranked_counts[p1] += 1
            ranked_counts[p2] += 1
            winner = _value(record, "winner_id")
            if winner is not None and str(winner) in {p1, p2}:
                loser = p2 if str(winner) == p1 else p1
                wins[(str(winner), loser)] += 1
        mid = str(_value(record, "match_id") or "")
        if mid in durations and durations[mid] <= short_match_seconds:
            short_matches.append(mid)

    reciprocal = tuple(
        sorted((winner, loser))
        for (winner, loser) in wins
        if wins.get((loser, winner), 0) > 0 and winner < loser
    )
    concentrated: dict[str, float] = {}
    for player, opponents in opponent_counts.items():
        total = sum(opponents.values())
        if total:
            top, count = opponents.most_common(1)[0]
            pct = 100.0 * count / total
            if pct >= concentrated_opponent_pct:
                concentrated[player] = round(pct, 2)

    return TelemetryReport(
        repeated_pairs=tuple(
            (pair, count)
            for pair, count in pair_counts.items()
            if count >= repeated_pair_threshold
        ),
        short_completed_matches=tuple(sorted(short_matches)),
        repeated_forfeits=dict(forfeits),
        repeated_inactivity_wins=dict(inactivity),
        concentrated_opponents=concentrated,
        frequent_ranked_players={
            pid: count
            for pid, count in ranked_counts.items()
            if count >= frequent_ranked_threshold
        },
        reciprocal_outcomes=reciprocal,
    )


__all__ = ["TelemetryReport", "build_telemetry_report"]
