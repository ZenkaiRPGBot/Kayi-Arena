# Competitive Integrity Summary

- Source: `deterministic_demo_fixture`
- Note: No live SQLite database was available; findings use deterministic fixtures.
- Records checked: 6
- Critical findings: 1
- Major findings: 0
- Minor findings: 0
- Ranking/statistics events derived: 5
- Reconciliation differences: 0

## Findings

- **critical** `ABANDONED_COUNTED_AS_VICTORY` on `m-abandoned-bad`: Abandoned match records a winner.

No historical record was rewritten. All utilities are read-only.
