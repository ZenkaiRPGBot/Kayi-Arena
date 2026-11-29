"""Deterministic fixtures for competitive foundation tests and offline demos."""

from __future__ import annotations

from app.matches.models import MatchLifecycleStatus
from app.persistence.models import HistoricalMatchRecord


def _resolution(match_id: str, p1_score: int, p2_score: int, winner: str) -> dict[str, object]:
    matchups = []
    for index, role in enumerate(
        ("captain", "strategist", "attacker", "tank", "assassin", "support", "healer")
    ):
        s1 = 60 if index < 4 else 50
        s2 = 55 if index < 4 else 45
        matchups.append(
            {
                "role": role,
                "player_1": {"character_id": f"c{index}a", "power": 3, "fit": 3, "score": s1},
                "player_2": {"character_id": f"c{index}b", "power": 3, "fit": 3, "score": s2},
                "winner": "player_1",
                "margin": s1 - s2,
            }
        )
    return {
        "resolution_version": "RES-1.0",
        "scoring_version": "SCORE-1.0",
        "dataset_version": "naruto-test-v1",
        "match_id": match_id,
        "universe_id": "naruto",
        "game_mode": "ranked",
        "starting_player": "player_1",
        "players": {"player_1": "p1", "player_2": "p2"},
        "outcome": "player_1_win",
        "decided_by": "matchup_count",
        "summary": {
            "wins_player_1": 7,
            "wins_player_2": 0,
            "draws": 0,
            "total_player_1": p1_score,
            "total_player_2": p2_score,
            "total_margin": p1_score - p2_score,
        },
        "matchups": matchups,
    }


def make_history_record(
    *,
    match_id: str,
    status: MatchLifecycleStatus = MatchLifecycleStatus.COMPLETED,
    game_mode: str = "ranked",
    winner_id: str | None = "p1",
    loser_id: str | None = "p2",
    completed_at: float = 1000.0,
    outcome_reason: str = "normal_matchup_count",
    dataset_version: str = "naruto-test-v1",
) -> HistoricalMatchRecord:
    from app.matches.models import MatchOutcomeReason, MatchOutcomeSummary

    res = _resolution(match_id, 420, 350, str(winner_id or "p1"))
    from app.persistence.models import resolution_from_dict

    resolution = resolution_from_dict(res)
    outcome = MatchOutcomeSummary(
        reason=MatchOutcomeReason(outcome_reason),
        winner_id=winner_id,
        loser_id=loser_id,
        affects_rating=(game_mode == "ranked"),
        resolution=resolution,
    )
    return HistoricalMatchRecord(
        match_id=match_id,
        universe_id="naruto",
        game_mode=game_mode,
        dataset_version=dataset_version,
        resolution_version="RES-1.0",
        scoring_version="SCORE-1.0",
        player_1_id="p1",
        player_2_id="p2",
        status=status,
        outcome_reason=outcome.reason,
        winner_id=winner_id,
        loser_id=loser_id,
        affects_rating=(game_mode == "ranked"),
        wins_player_1=7,
        wins_player_2=0,
        draws=0,
        total_player_1=420,
        total_player_2=350,
        decided_by="matchup_count",
        completed_at=completed_at,
        outcome=outcome,
    )


def demo_records() -> list[HistoricalMatchRecord]:
    """Small deterministic mix of clean and deliberately invalid records."""
    return [
        make_history_record(match_id="m-clean-ranked", completed_at=1000.0),
        make_history_record(
            match_id="m-clean-friendly", game_mode="friendly", completed_at=1001.0
        ),
        make_history_record(
            match_id="m-forfeit",
            status=MatchLifecycleStatus.FORFEITED,
            outcome_reason="voluntary_forfeiture",
            completed_at=1002.0,
        ),
        make_history_record(
            match_id="m-inactivity",
            status=MatchLifecycleStatus.INACTIVITY_WIN,
            outcome_reason="inactivity_victory",
            completed_at=1003.0,
        ),
        make_history_record(
            match_id="m-abandoned-bad",
            status=MatchLifecycleStatus.ABANDONED,
            winner_id="p1",
            loser_id="p2",
            outcome_reason="mutual_inactivity_abandonment",
            completed_at=1004.0,
        ),
        make_history_record(
            match_id="m-friendly-bad",
            game_mode="friendly",
            outcome_reason="normal_matchup_count",
            completed_at=1005.0,
        ),
    ]
