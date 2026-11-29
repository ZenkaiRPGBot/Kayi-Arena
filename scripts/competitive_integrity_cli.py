"""CLI for read-only competitive integrity audit, telemetry and reconciliation."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.competitive import (
    audit_competitive_records,
    build_competitive_result_events,
    build_telemetry_report,
    demo_records,
    reconcile_player_statistics,
)
from app.persistence.store import SqliteMatchStore

ROOT = Path("data")


def load_live(db_path: Path) -> tuple[list[Any], dict[str, float]] | None:
    if not db_path.exists():
        return None
    store = SqliteMatchStore(db_path)
    try:
        records = list(store.list_match_history(limit=100_000))
        durations = {
            rec.match_id: value
            for rec in records
            if (value := store.get_match_duration_seconds(rec.match_id)) is not None
        }
        return records, durations
    finally:
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="data/kayi_arena.sqlite3")
    parser.add_argument("--out", default="competitive_integrity_audit.json")
    parser.add_argument("--summary", default="COMPETITIVE_INTEGRITY_SUMMARY.md")
    args = parser.parse_args()

    live = load_live(Path(args.db))
    if live is None:
        records = demo_records()
        durations = {"m-clean-ranked": 12.0}
        source = "deterministic_demo_fixture"
        note = "No live SQLite database was available; findings use deterministic fixtures."
    else:
        records, durations = live
        source = "sqlite_match_history"
        note = "Findings were derived from the live SQLite match history."

    audit = audit_competitive_records(records)
    telemetry = build_telemetry_report(records, durations_seconds=durations)
    events = build_competitive_result_events(records, include_statistics_events=True)
    reconciliation = reconcile_player_statistics(records, {})

    payload = {
        "source": source,
        "note": note,
        "records_checked": len(records),
        "audit": audit.to_dict(),
        "telemetry": telemetry.to_dict(),
        "result_events": [event.to_dict() for event in events],
        "reconciliation": reconciliation.to_dict(),
        "mutation_performed": False,
    }
    (ROOT / args.out).write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    summary_lines = [
        "# Competitive Integrity Summary",
        "",
        f"- Source: `{source}`",
        f"- Note: {note}",
        f"- Records checked: {len(records)}",
        f"- Critical findings: {audit.severity_counts['critical']}",
        f"- Major findings: {audit.severity_counts['major']}",
        f"- Minor findings: {audit.severity_counts['minor']}",
        f"- Ranking/statistics events derived: {len(events)}",
        f"- Reconciliation differences: {len(reconciliation.differences)}",
        "",
        "## Findings",
        "",
    ]
    if audit.findings:
        for finding in audit.findings:
            summary_lines.append(
                f"- **{finding.severity}** `{finding.code}` on `{finding.match_id}`: {finding.detail}"
            )
    else:
        summary_lines.append("- No findings.")
    summary_lines.extend(
        [
            "",
            "No historical record was rewritten. All utilities are read-only.",
            "",
        ]
    )
    (ROOT / args.summary).write_text("\n".join(summary_lines), encoding="utf-8")
    print(json.dumps({
        "source": source,
        "records": len(records),
        "severity_counts": audit.severity_counts,
        "events": len(events),
        "differences": len(reconciliation.differences),
    }, indent=2))


if __name__ == "__main__":
    main()
