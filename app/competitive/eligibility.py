"""Reusable competitive result eligibility contract.

This module classifies immutable terminal match records. It deliberately does
not calculate rating points, ranks, tiers or rewards. Classification is based
only on stored match data, never on Telegram message text or mutable profiles.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from app.matches.models import MatchLifecycleStatus
from app.persistence.models import COUNTED_HISTORY_STATUSES

RANKED = "ranked"
FRIENDLY = "friendly"

CATEGORY_RANKED_WIN = "ranked_win"
CATEGORY_RANKED_LOSS = "ranked_loss"
CATEGORY_RANKED_DRAW = "ranked_draw"
CATEGORY_FRIENDLY = "friendly_outcome"
CATEGORY_FORFEIT = "forfeit"
CATEGORY_INACTIVITY = "inactivity_victory"
CATEGORY_ABANDONED = "abandoned"
CATEGORY_ADMIN = "administratively_terminated"
CATEGORY_ACTIVE = "active"
CATEGORY_INVALID = "invalid"


@dataclass(frozen=True, slots=True)
class EligibilityDecision:
    """Immutable eligibility decision for one stored match record."""

    eligible: bool
    category: str
    reason: str
    statistics_eligible: bool
    ranking_eligible: bool
    idempotency_key: str | None
    participant_ids: tuple[str, str] | None
    winner_id: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "eligible": self.eligible,
            "category": self.category,
            "reason": self.reason,
            "statistics_eligible": self.statistics_eligible,
            "ranking_eligible": self.ranking_eligible,
            "idempotency_key": self.idempotency_key,
            "participant_ids": list(self.participant_ids) if self.participant_ids else None,
            "winner_id": self.winner_id,
        }


def _value(record: Mapping[str, Any] | Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def classify_competitive_result(record: Mapping[str, Any] | Any) -> EligibilityDecision:
    """Classify a terminal match record without modifying it.

    ``statistics_eligible`` preserves the repository's approved treatment of
    completed, forfeited and inactivity-win records. ``ranking_eligible`` is
    intentionally conservative: only normally completed Ranked outcomes are
    eligible for a future ranking processor until the owner approves broader
    treatment of forfeits, inactivity wins, friendly matches and draws.
    """
    match_id = str(_value(record, "match_id") or "")
    status_raw = _value(record, "status")
    status = status_raw if isinstance(status_raw, MatchLifecycleStatus) else MatchLifecycleStatus(str(status_raw))
    mode = str(_value(record, "game_mode") or "").lower()
    p1 = str(_value(record, "player_1_id") or "")
    p2 = str(_value(record, "player_2_id") or "")
    winner = _value(record, "winner_id")
    winner_id = str(winner) if winner is not None else None
    participants: tuple[str, str] | None = (p1, p2) if p1 and p2 else None
    counted = status in COUNTED_HISTORY_STATUSES
    base = EligibilityDecision(
        eligible=False,
        category=CATEGORY_INVALID,
        reason="",
        statistics_eligible=False,
        ranking_eligible=False,
        idempotency_key=match_id or None,
        participant_ids=participants,
        winner_id=winner_id,
    )

    if status is MatchLifecycleStatus.DRAFTING:
        return EligibilityDecision(
            eligible=False,
            category=CATEGORY_ACTIVE,
            reason="Match is still active.",
            statistics_eligible=False,
            ranking_eligible=False,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=winner_id,
        )
    if status in {
        MatchLifecycleStatus.TERMINATED_ADMIN,
        MatchLifecycleStatus.TERMINATED_TECHNICAL,
    }:
        return EligibilityDecision(
            eligible=False,
            category=CATEGORY_ADMIN,
            reason="Administrative or technical termination is not a competitive result.",
            statistics_eligible=False,
            ranking_eligible=False,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=winner_id,
        )
    if status is MatchLifecycleStatus.ABANDONED:
        return EligibilityDecision(
            eligible=False,
            category=CATEGORY_ABANDONED,
            reason="Mutual inactivity abandonment has no winner and is not counted.",
            statistics_eligible=False,
            ranking_eligible=False,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=None,
        )
    if winner_id is not None and participants is not None and winner_id not in participants:
        return EligibilityDecision(
            eligible=False,
            category=CATEGORY_INVALID,
            reason="Winner is not one of the recorded participants.",
            statistics_eligible=False,
            ranking_eligible=False,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=winner_id,
        )
    if mode not in {RANKED, FRIENDLY}:
        return EligibilityDecision(
            eligible=False,
            category=CATEGORY_INVALID,
            reason=f"Unsupported game mode {mode!r}.",
            statistics_eligible=False,
            ranking_eligible=False,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=winner_id,
        )

    if status is MatchLifecycleStatus.FORFEITED:
        return EligibilityDecision(
            eligible=True,
            category=CATEGORY_FORFEIT,
            reason="Forfeit is counted in existing statistics; ranking treatment requires owner approval.",
            statistics_eligible=counted,
            ranking_eligible=False,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=winner_id,
        )
    if status is MatchLifecycleStatus.INACTIVITY_WIN:
        return EligibilityDecision(
            eligible=True,
            category=CATEGORY_INACTIVITY,
            reason="Inactivity victory is counted in existing statistics; ranking treatment requires owner approval.",
            statistics_eligible=counted,
            ranking_eligible=False,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=winner_id,
        )
    if status is MatchLifecycleStatus.COMPLETED:
        if mode == FRIENDLY:
            return EligibilityDecision(
                eligible=True,
                category=CATEGORY_FRIENDLY,
                reason="Friendly outcome is counted in friendly statistics only.",
                statistics_eligible=counted,
                ranking_eligible=False,
                idempotency_key=match_id or None,
                participant_ids=participants,
                winner_id=winner_id,
            )
        if winner_id is None:
            return EligibilityDecision(
                eligible=True,
                category=CATEGORY_RANKED_DRAW,
                reason="Completed Ranked draw is an authoritative competitive result.",
                statistics_eligible=counted,
                ranking_eligible=True,
                idempotency_key=match_id or None,
                participant_ids=participants,
                winner_id=None,
            )
        category = CATEGORY_RANKED_WIN if winner_id == p1 else CATEGORY_RANKED_LOSS
        return EligibilityDecision(
            eligible=True,
            category=category,
            reason="Completed Ranked result is an authoritative competitive result.",
            statistics_eligible=counted,
            ranking_eligible=True,
            idempotency_key=match_id or None,
            participant_ids=participants,
            winner_id=winner_id,
        )
    return base


def is_statistics_eligible(record: Mapping[str, Any] | Any) -> bool:
    return classify_competitive_result(record).statistics_eligible


def is_ranking_eligible(record: Mapping[str, Any] | Any) -> bool:
    return classify_competitive_result(record).ranking_eligible
