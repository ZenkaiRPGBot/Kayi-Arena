"""Serialization models and recovery reports for Module 7 persistence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from app.engine import DraftSnapshot, TerminalRecord, TerminationReason
from app.matches.models import (
    ChallengeRecord,
    ChallengeStatus,
    ChallengeType,
    ManagedMatch,
    MatchDisplayState,
    MatchLifecycleStatus,
    MatchOutcomeReason,
    MatchOutcomeSummary,
    MessageReference,
    TimeoutPolicy,
)
from app.resolution import (
    DecidedBy,
    MatchOutcome,
    MatchResolutionSuccess,
    MatchupParticipant,
    MatchupWinner,
    ResolutionSummary,
    RoleMatchup,
)


class PersistenceError(RuntimeError):
    """Raised when persistent storage cannot commit or read state safely."""


class PersistenceConflictError(PersistenceError):
    """Raised on optimistic-concurrency or terminal-state conflicts."""


class CorruptStateError(PersistenceError):
    """Raised when persisted JSON or schema state is corrupt or invalid."""


@dataclass(frozen=True, slots=True)
class HistoricalMatchRecord:
    """Permanent terminal match record ready for Module 8 progression."""

    match_id: str
    universe_id: str
    game_mode: str
    dataset_version: str
    resolution_version: str | None
    scoring_version: str | None
    player_1_id: str
    player_2_id: str
    status: MatchLifecycleStatus
    outcome_reason: MatchOutcomeReason
    winner_id: str | None
    loser_id: str | None
    affects_rating: bool
    wins_player_1: int | None
    wins_player_2: int | None
    draws: int | None
    total_player_1: int | None
    total_player_2: int | None
    decided_by: str | None
    completed_at: float
    outcome: MatchOutcomeSummary

    @classmethod
    def from_managed_match(cls, match: ManagedMatch) -> HistoricalMatchRecord:
        if match.outcome is None:
            raise ValueError("Cannot build HistoricalMatchRecord without an outcome")
        out = match.outcome
        res = out.resolution
        return cls(
            match_id=match.match_id,
            universe_id=match.universe_id,
            game_mode=match.game_mode,
            dataset_version=match.dataset_version,
            resolution_version=res.resolution_version if res is not None else None,
            scoring_version=res.scoring_version if res is not None else None,
            player_1_id=match.players[0],
            player_2_id=match.players[1],
            status=match.status,
            outcome_reason=out.reason,
            winner_id=out.winner_id,
            loser_id=out.loser_id,
            affects_rating=out.affects_rating,
            wins_player_1=res.summary.wins_player_1 if res is not None else None,
            wins_player_2=res.summary.wins_player_2 if res is not None else None,
            draws=res.summary.draws if res is not None else None,
            total_player_1=res.summary.total_player_1 if res is not None else None,
            total_player_2=res.summary.total_player_2 if res is not None else None,
            decided_by=res.decided_by.value if res is not None else None,
            completed_at=match.updated_at,
            outcome=out,
        )


@dataclass(frozen=True, slots=True)
class StartupRecoveryReport:
    """Accurate, non-sensitive summary of startup recovery actions."""

    restored_matches: int = 0
    pending_challenges: int = 0
    expired_challenges: int = 0
    abandoned_matches: int = 0
    inactivity_prompted_matches: int = 0
    history_repairs: int = 0
    recovery_errors: tuple[str, ...] = ()

    @property
    def has_activity(self) -> bool:
        return any(
            (
                self.restored_matches,
                self.pending_challenges,
                self.expired_challenges,
                self.abandoned_matches,
                self.inactivity_prompted_matches,
                self.history_repairs,
                self.recovery_errors,
            )
        )


def timeout_policy_to_dict(policy: TimeoutPolicy) -> dict[str, Any]:
    return {
        "challenge_ttl_seconds": float(policy.challenge_ttl_seconds),
        "turn_timeout_seconds": float(policy.turn_timeout_seconds),
        "claim_window_seconds": float(policy.claim_window_seconds),
        "extension_seconds": float(policy.extension_seconds),
        "extensions_per_player": int(policy.extensions_per_player),
        "allow_inactivity_claim": bool(policy.allow_inactivity_claim),
    }


def timeout_policy_from_dict(data: Mapping[str, Any]) -> TimeoutPolicy:
    return TimeoutPolicy(
        challenge_ttl_seconds=float(data["challenge_ttl_seconds"]),
        turn_timeout_seconds=float(data["turn_timeout_seconds"]),
        claim_window_seconds=float(data["claim_window_seconds"]),
        extension_seconds=float(data["extension_seconds"]),
        extensions_per_player=int(data["extensions_per_player"]),
        allow_inactivity_claim=bool(data["allow_inactivity_claim"]),
    )


def resolution_to_dict(res: MatchResolutionSuccess) -> dict[str, Any]:
    return res.to_dict()


def resolution_from_dict(data: Mapping[str, Any]) -> MatchResolutionSuccess:
    matchups = tuple(
        RoleMatchup(
            role=str(m["role"]),
            player_1=MatchupParticipant(
                character_id=str(m["player_1"]["character_id"]),
                power=int(m["player_1"]["power"]),
                fit=int(m["player_1"]["fit"]),
                score=int(m["player_1"]["score"]),
            ),
            player_2=MatchupParticipant(
                character_id=str(m["player_2"]["character_id"]),
                power=int(m["player_2"]["power"]),
                fit=int(m["player_2"]["fit"]),
                score=int(m["player_2"]["score"]),
            ),
            winner=MatchupWinner(str(m["winner"])),
            margin=int(m["margin"]),
        )
        for m in data["matchups"]
    )
    s = data["summary"]
    summary = ResolutionSummary(
        wins_player_1=int(s["wins_player_1"]),
        wins_player_2=int(s["wins_player_2"]),
        draws=int(s["draws"]),
        total_player_1=int(s["total_player_1"]),
        total_player_2=int(s["total_player_2"]),
        total_margin=int(s["total_margin"]),
    )
    return MatchResolutionSuccess(
        resolution_version=str(data["resolution_version"]),
        scoring_version=str(data["scoring_version"]),
        dataset_version=str(data["dataset_version"]),
        match_id=str(data["match_id"]),
        universe_id=str(data["universe_id"]),
        game_mode=str(data["game_mode"]),
        starting_player=str(data["starting_player"]),
        players=dict(data["players"]),
        outcome=MatchOutcome(str(data["outcome"])),
        decided_by=DecidedBy(str(data["decided_by"])),
        summary=summary,
        matchups=matchups,
    )


def outcome_to_dict(outcome: MatchOutcomeSummary) -> dict[str, Any]:
    return {
        "reason": outcome.reason.value,
        "winner_id": outcome.winner_id,
        "loser_id": outcome.loser_id,
        "affects_rating": bool(outcome.affects_rating),
        "forfeiting_player_id": outcome.forfeiting_player_id,
        "inactive_player_id": outcome.inactive_player_id,
        "resolution": (
            resolution_to_dict(outcome.resolution) if outcome.resolution is not None else None
        ),
        "terminal_record": (
            outcome.terminal_record.to_dict() if outcome.terminal_record is not None else None
        ),
    }


def outcome_from_dict(data: Mapping[str, Any]) -> MatchOutcomeSummary:
    res_raw = data.get("resolution")
    term_raw = data.get("terminal_record")
    return MatchOutcomeSummary(
        reason=MatchOutcomeReason(str(data["reason"])),
        winner_id=data.get("winner_id"),
        loser_id=data.get("loser_id"),
        affects_rating=bool(data["affects_rating"]),
        forfeiting_player_id=data.get("forfeiting_player_id"),
        inactive_player_id=data.get("inactive_player_id"),
        resolution=resolution_from_dict(res_raw) if res_raw is not None else None,
        terminal_record=TerminalRecord.from_dict(term_raw) if term_raw is not None else None,
    )


def display_state_to_dict(state: MatchDisplayState) -> dict[str, Any]:
    return {
        "last_character_id": state.last_character_id,
        "last_character_name": state.last_character_name,
        "last_character_rarity": state.last_character_rarity,
        "last_action": state.last_action,
        "assigned_role": state.assigned_role,
        "assigned_by_player_id": state.assigned_by_player_id,
        "media_ref": state.media_ref,
        "card_is_photo": bool(state.card_is_photo),
        "extension_granted_note": bool(state.extension_granted_note),
    }


def display_state_from_dict(data: Mapping[str, Any] | None) -> MatchDisplayState:
    if not data:
        return MatchDisplayState()
    return MatchDisplayState(
        last_character_id=data.get("last_character_id"),
        last_character_name=data.get("last_character_name"),
        last_character_rarity=data.get("last_character_rarity"),
        last_action=data.get("last_action"),
        assigned_role=data.get("assigned_role"),
        assigned_by_player_id=data.get("assigned_by_player_id"),
        media_ref=data.get("media_ref"),
        card_is_photo=bool(data.get("card_is_photo", False)),
        extension_granted_note=bool(data.get("extension_granted_note", False)),
    )


COUNTED_HISTORY_STATUSES: frozenset[MatchLifecycleStatus] = frozenset(
    {
        MatchLifecycleStatus.COMPLETED,
        MatchLifecycleStatus.FORFEITED,
        MatchLifecycleStatus.INACTIVITY_WIN,
    }
)

TERMINAL_MATCH_STATUSES: frozenset[MatchLifecycleStatus] = frozenset(
    {
        MatchLifecycleStatus.COMPLETED,
        MatchLifecycleStatus.FORFEITED,
        MatchLifecycleStatus.INACTIVITY_WIN,
        MatchLifecycleStatus.ABANDONED,
        MatchLifecycleStatus.TERMINATED_ADMIN,
        MatchLifecycleStatus.TERMINATED_TECHNICAL,
    }
)


@dataclass(frozen=True, slots=True)
class PlayerStatsSummary:
    """Authoritative filtered player statistics derived from HistoricalMatchRecord."""

    battles_played: int = 0
    victories: int = 0
    defeats: int = 0
    draws: int = 0
    win_rate_pct: float | None = None
    current_streak: int = 0
    best_streak: int = 0
    avg_team_score: int | None = None
    highest_team_score: int | None = None
    is_customized: bool = False


@dataclass(frozen=True, slots=True)
class PlayerStatAdjustment:
    """Owner-only administrative adjustment applied on top of genuine lifetime stats."""

    player_id: str
    delta_wins: int = 0
    delta_losses: int = 0
    delta_draws: int = 0
    updated_by: str = ""
    updated_at: str = ""
    reason: str = ""


def apply_stat_adjustment(
    genuine: PlayerStatsSummary, adjustment: PlayerStatAdjustment | None
) -> PlayerStatsSummary:
    """Apply an administrative adjustment to genuine lifetime stats without mutating history."""
    if adjustment is None:
        return genuine
    victories = max(0, int(genuine.victories) + int(adjustment.delta_wins))
    defeats = max(0, int(genuine.defeats) + int(adjustment.delta_losses))
    draws = max(0, int(genuine.draws) + int(adjustment.delta_draws))
    battles_played = victories + defeats + draws
    win_rate = (100.0 * victories / battles_played) if battles_played > 0 else None
    return PlayerStatsSummary(
        battles_played=battles_played,
        victories=victories,
        defeats=defeats,
        draws=draws,
        win_rate_pct=win_rate,
        current_streak=0 if battles_played == 0 else genuine.current_streak,
        best_streak=0 if battles_played == 0 else genuine.best_streak,
        avg_team_score=None if battles_played == 0 else genuine.avg_team_score,
        highest_team_score=None if battles_played == 0 else genuine.highest_team_score,
        is_customized=True,
    )


def summarize_player_records(
    records: Sequence[HistoricalMatchRecord], player_id: str
) -> PlayerStatsSummary:
    """Compute victories, defeats, draws, win rate, streaks, and team scores."""
    counted = [r for r in records if r.status in COUNTED_HISTORY_STATUSES]
    if not counted:
        return PlayerStatsSummary()

    ordered = sorted(counted, key=lambda r: (float(r.completed_at), r.match_id))
    victories = 0
    defeats = 0
    draws = 0
    cur_streak = 0
    best_streak = 0
    team_scores: list[int] = []

    for rec in ordered:
        if rec.winner_id == player_id:
            victories += 1
            cur_streak += 1
            if cur_streak > best_streak:
                best_streak = cur_streak
        elif rec.winner_id is not None:
            defeats += 1
            cur_streak = 0
        elif rec.status is MatchLifecycleStatus.COMPLETED:
            draws += 1
            cur_streak = 0

        if rec.status is MatchLifecycleStatus.COMPLETED and rec.outcome.resolution is not None:
            score = (
                rec.total_player_1 if rec.player_1_id == player_id else rec.total_player_2
            )
            if score is not None and 0 <= score <= 700:
                team_scores.append(int(score))

    battles_played = victories + defeats + draws
    win_rate = (100.0 * victories / battles_played) if battles_played > 0 else None
    avg_score = round(sum(team_scores) / len(team_scores)) if team_scores else None
    high_score = max(team_scores) if team_scores else None
    return PlayerStatsSummary(
        battles_played=battles_played,
        victories=victories,
        defeats=defeats,
        draws=draws,
        win_rate_pct=win_rate,
        current_streak=cur_streak,
        best_streak=best_streak,
        avg_team_score=avg_score,
        highest_team_score=high_score,
    )
