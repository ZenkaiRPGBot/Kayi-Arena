"""Read-only competitive match integrity audit."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from app.competitive.eligibility import classify_competitive_result
from app.matches.models import MatchLifecycleStatus
from app.persistence.models import COUNTED_HISTORY_STATUSES, TERMINAL_MATCH_STATUSES

SEVERITY_CRITICAL = "critical"
SEVERITY_MAJOR = "major"
SEVERITY_MINOR = "minor"
SEVERITY_INFO = "info"


@dataclass(frozen=True, slots=True)
class Finding:
    code: str
    severity: str
    match_id: str
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "match_id": self.match_id,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class AuditResult:
    findings: tuple[Finding, ...]
    records_checked: int
    severity_counts: Mapping[str, int]

    @property
    def clean(self) -> bool:
        return not any(
            f.severity in {SEVERITY_CRITICAL, SEVERITY_MAJOR} for f in self.findings
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "records_checked": self.records_checked,
            "severity_counts": dict(self.severity_counts),
            "clean": self.clean,
            "findings": [f.to_dict() for f in self.findings],
        }


def _value(record: Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def _status(record: Any) -> MatchLifecycleStatus:
    raw = _value(record, "status")
    return raw if isinstance(raw, MatchLifecycleStatus) else MatchLifecycleStatus(str(raw))


def _is_counted(status: MatchLifecycleStatus) -> bool:
    return status in COUNTED_HISTORY_STATUSES


def audit_competitive_records(
    records: Iterable[Any],
    *,
    known_player_ids: Iterable[str] | None = None,
) -> AuditResult:
    """Audit terminal match records without changing them."""
    items = list(records)
    findings: list[Finding] = []
    by_id: dict[str, list[Any]] = {}
    seen_signatures: dict[str, tuple[Any, ...]] = {}

    known = set(known_player_ids) if known_player_ids is not None else None
    for record in items:
        mid = str(_value(record, "match_id") or "")
        by_id.setdefault(mid, []).append(record)

    for mid, grouped in by_id.items():
        if len(grouped) > 1:
            signatures = {
                (
                    str(_status(r).value),
                    str(_value(r, "winner_id")),
                    str(_value(r, "outcome_reason")),
                    str(_value(r, "completed_at")),
                )
                for r in grouped
            }
            if len(signatures) > 1:
                findings.append(
                    Finding(
                        "CONTRADICTORY_TERMINAL_OUTCOMES",
                        SEVERITY_CRITICAL,
                        mid,
                        f"{len(grouped)} records disagree on the terminal outcome.",
                    )
                )
            else:
                findings.append(
                    Finding(
                        "DUPLICATE_STATISTICS_ACCOUNTING_RISK",
                        SEVERITY_MAJOR,
                        mid,
                        f"Match ID appears {len(grouped)} times in history.",
                    )
                )

    for record in items:
        mid = str(_value(record, "match_id") or "")
        status = _status(record)
        p1 = str(_value(record, "player_1_id") or "")
        p2 = str(_value(record, "player_2_id") or "")
        winner = _value(record, "winner_id")
        winner_id = str(winner) if winner is not None else None
        mode = str(_value(record, "game_mode") or "")
        universe = str(_value(record, "universe_id") or "")
        dataset_version = str(_value(record, "dataset_version") or "")
        scoring_version = _value(record, "scoring_version")
        resolution_version = _value(record, "resolution_version")
        reason = str(_value(record, "outcome_reason") or "")

        if known is not None:
            for pid in (p1, p2):
                if pid and pid not in known:
                    findings.append(
                        Finding(
                            "MISSING_PARTICIPANT_RECORD",
                            SEVERITY_MAJOR,
                            mid,
                            f"Participant {pid} has no known player record.",
                        )
                    )
        if p1 and p1 == p2:
            findings.append(
                Finding(
                    "IDENTICAL_PARTICIPANTS",
                    SEVERITY_CRITICAL,
                    mid,
                    "Both participants are the same player.",
                )
            )
        if mode not in {"ranked", "friendly"}:
            findings.append(
                Finding(
                    "INVALID_MODE",
                    SEVERITY_MAJOR,
                    mid,
                    f"Unsupported game_mode {mode!r}.",
                )
            )
        if not universe:
            findings.append(
                Finding(
                    "INVALID_UNIVERSE",
                    SEVERITY_MAJOR,
                    mid,
                    "Missing universe identifier.",
                )
            )
        if status in TERMINAL_MATCH_STATUSES and winner_id and winner_id not in {p1, p2}:
            findings.append(
                Finding(
                    "INVALID_WINNER_ID",
                    SEVERITY_CRITICAL,
                    mid,
                    f"Winner {winner_id} is not a participant.",
                )
            )

        wins1 = _value(record, "wins_player_1")
        wins2 = _value(record, "wins_player_2")
        draws = _value(record, "draws")
        if status is MatchLifecycleStatus.COMPLETED:
            if None in (wins1, wins2, draws):
                findings.append(
                    Finding(
                        "MISSING_REQUIRED_EVALUATIONS",
                        SEVERITY_MAJOR,
                        mid,
                        "Completed match lacks role-win/draw counts.",
                    )
                )
            else:
                total = int(wins1) + int(wins2) + int(draws)
                if total != 7:
                    findings.append(
                        Finding(
                            "IMPOSSIBLE_ROLE_WIN_TOTAL",
                            SEVERITY_CRITICAL,
                            mid,
                            f"Role wins+draws total {total}, expected 7.",
                        )
                    )
            outcome = _value(record, "outcome")
            resolution = _value(outcome, "resolution") if outcome is not None else None
            matchups = _value(resolution, "matchups") if resolution is not None else None
            if not matchups or len(matchups) != 7:
                findings.append(
                    Finding(
                        "MISSING_HISTORICAL_SNAPSHOT",
                        SEVERITY_MAJOR,
                        mid,
                        "Completed match has no seven-role resolution snapshot.",
                    )
                )
            for label in ("total_player_1", "total_player_2"):
                score = _value(record, label)
                if score is not None and not (0 <= int(score) <= 700):
                    findings.append(
                        Finding(
                            "INVALID_TEAM_SCORE",
                            SEVERITY_CRITICAL,
                            mid,
                            f"{label}={score} outside 0..700.",
                        )
                    )
            if not dataset_version or not scoring_version or not resolution_version:
                findings.append(
                    Finding(
                        "MISSING_SNAPSHOT_REFERENCE",
                        SEVERITY_MINOR,
                        mid,
                        "Completed match is missing dataset/scoring/resolution version metadata.",
                    )
                )

        if status is MatchLifecycleStatus.ABANDONED and winner_id is not None:
            findings.append(
                Finding(
                    "ABANDONED_COUNTED_AS_VICTORY",
                    SEVERITY_CRITICAL,
                    mid,
                    "Abandoned match records a winner.",
                )
            )
        if str(_value(record, "game_mode") or "").lower() == "friendly":
            if _is_counted(status) and bool(_value(record, "counted_as_ranked")):
                findings.append(
                    Finding(
                        "FRIENDLY_RECORDED_AS_RANKED",
                        SEVERITY_CRITICAL,
                        mid,
                        "Friendly result carries a ranked accounting marker.",
                    )
                )

        decision = classify_competitive_result(record)
        if not decision.eligible and _is_counted(status):
            findings.append(
                Finding(
                    "INELIGIBLE_RESULT_COUNTED",
                    SEVERITY_MAJOR,
                    mid,
                    f"Counted status {status.value} is not eligible: {decision.reason}",
                )
            )
        if reason and status is MatchLifecycleStatus.COMPLETED and "termination" in reason:
            findings.append(
                Finding(
                    "CONTRADICTORY_TERMINAL_OUTCOMES",
                    SEVERITY_CRITICAL,
                    mid,
                    "Completed match carries a termination outcome reason.",
                )
            )

    counts = Counter(f.severity for f in findings)
    return AuditResult(
        findings=tuple(findings),
        records_checked=len(items),
        severity_counts={
            level: counts[level]
            for level in (SEVERITY_CRITICAL, SEVERITY_MAJOR, SEVERITY_MINOR, SEVERITY_INFO)
        },
    )


__all__ = [
    "AuditResult",
    "Finding",
    "audit_competitive_records",
    "SEVERITY_CRITICAL",
    "SEVERITY_MAJOR",
    "SEVERITY_MINOR",
    "SEVERITY_INFO",
]
