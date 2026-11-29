"""Read-only statistics reconciliation against authoritative match records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from app.competitive.eligibility import RANKED, classify_competitive_result
from app.persistence.models import PlayerStatsSummary, summarize_player_records


@dataclass(frozen=True, slots=True)
class Difference:
    player_id: str
    game_mode: str
    universe_id: str
    field: str
    authoritative: int | float | None
    aggregate: int | float | None
    classification: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "player_id": self.player_id,
            "game_mode": self.game_mode,
            "universe_id": self.universe_id,
            "field": self.field,
            "authoritative": self.authoritative,
            "aggregate": self.aggregate,
            "classification": self.classification,
            "detail": self.detail,
        }


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    differences: tuple[Difference, ...]
    players_checked: int

    @property
    def clean(self) -> bool:
        return not any(
            d.classification == "accounting_defect" for d in self.differences
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "players_checked": self.players_checked,
            "clean": self.clean,
            "differences": [d.to_dict() for d in self.differences],
        }


def _value(record: Any, name: str) -> Any:
    if isinstance(record, Mapping):
        return record.get(name)
    return getattr(record, name, None)


def reconcile_player_statistics(
    records: Iterable[Any],
    aggregates: Mapping[tuple[str, str, str], PlayerStatsSummary],
) -> ReconciliationReport:
    """Compare derived authoritative stats with stored aggregate snapshots.

    Aggregates are keyed by ``(player_id, game_mode, universe_id)``. A larger
    aggregate battle count than the authoritative record set is classified as
    missing legacy records, not as a defect to overwrite automatically.
    """
    all_records = list(records)
    keys = sorted(set(aggregates))
    differences: list[Difference] = []
    for player_id, mode, universe in keys:
        eligible = [
            r
            for r in all_records
            if str(_value(r, "player_1_id") or "") == player_id
            or str(_value(r, "player_2_id") or "") == player_id
        ]
        eligible = [
            r
            for r in eligible
            if str(_value(r, "game_mode") or "") == mode
            and (
                universe == "all"
                or str(_value(r, "universe_id") or "") == universe
            )
            and classify_competitive_result(r).statistics_eligible
        ]
        expected = summarize_player_records(eligible, player_id)
        actual = aggregates[(player_id, mode, universe)]
        fields = (
            "battles_played",
            "victories",
            "defeats",
            "draws",
            "current_streak",
            "best_streak",
        )
        for field in fields:
            exp = getattr(expected, field)
            act = getattr(actual, field)
            if exp == act:
                continue
            if field == "battles_played" and act > exp:
                classification = "missing_legacy_records"
                detail = (
                    "Aggregate counts more battles than are present in the "
                    "authoritative record set; retain aggregate pending legacy review."
                )
            else:
                classification = "accounting_defect"
                detail = "Aggregate disagrees with authoritative eligible records."
            differences.append(
                Difference(
                    player_id=player_id,
                    game_mode=mode,
                    universe_id=universe,
                    field=field,
                    authoritative=exp,
                    aggregate=act,
                    classification=classification,
                    detail=detail,
                )
            )
    return ReconciliationReport(
        differences=tuple(differences), players_checked=len(keys)
    )


__all__ = ["Difference", "ReconciliationReport", "reconcile_player_statistics", "RANKED"]
