# Kayi Arena — Competitive Ranking Implementation Readiness

**Baseline:** Competitive Integrity Foundation (`46c033e`) + `main` (`c1e3929`).  
**Verification Artifact:** [`competitive_ranking_lab_results.json`](../data/audit/competitive_ranking_lab_results.json) (Part F).

---

## 1. Conceptual Ledger Architecture Review vs. Actual Code

Claude's conceptual ledger (`rating_ledger` + `rating_state` + `rating_config` + `rating_voids`) aligns cleanly with `app/competitive/`, with **three verified technical requirements** discovered during testing:

1. **Persist `last_active_at` in `rating_state`:**  
   During Part F crash-recovery testing, omitting `last_active_at` from `rating_state` caused live repaired ratings to diverge from `run_offline_simulation` replay (because Glicko-1 absence RD inflation depends on `event.completed_at - state.last_active_at`). Storing `last_active_at` in `rating_state` produced **exact agreement (`< 1e-9`)** between crash-repaired live state and full offline replay.
2. **Contract Gap in `CompetitiveResultEvent` (`events.py`):**  
   `CompetitiveResultEvent` currently lacks `assignment_count` (number of drafted role assignments at termination). Progress-dependent forfeit/inactivity rules (`ELIG-1.0`) require deriving `assignment_count` from the stored terminal record's `draft_snapshot` / `teams` as an additive optional field.
3. **Concurrency Beyond Unique Keys:**  
   A unique `entry_key` on `rating_ledger` prevents duplicate rating of the *same* match, but **does not** serialize *two different matches sharing a player*. Concurrent updates must use a single-writer lock/lease plus `last_seq` compare-and-set (`UPDATE ... WHERE last_seq = ?` in SQLite; `update_one` filter on `last_seq` in MongoDB).

---

## 2. Part F Functional Verification Results (In-Memory SQLite)

| Check | Result | Evidence |
|---|---|---|
| Duplicate event (`entry_key` unique + `INSERT OR IGNORE`) | **PASS** | `idempotent_duplicate_ignored = true` |
| Crash between ledger insert and state update -> startup repair | **PASS** | `crash_repair_matches_replay = true` (exact match to `run_offline_simulation`) |
| Friendly match with legacy `affects_rating=True` | **PASS** | `friendly_with_affects_rating_ignored = true` |
| Deterministic ledger SHA-256 (verified identical across 2 independent runs in `pytest`) | **PASS** | `8dad642c3ccb871a896a99efac9c1b7eed0461f19318e63cfd1af1f34851f0bd` |

---

## 3. Minimum Additional Infrastructure Required (When Owner Approves)

1. **`ELIG-1.0` Pure Eligibility & Pair-Weight Policy:** Extend `CompetitiveResultEvent` with optional `assignment_count`.
2. **`RATE-1.0` Pure Glicko-1 Module:** Implementing `RatingFormula` (`RD0=250, floor=50, cap=150, c=37/√week`).
3. **Dual-Backend `rating_ledger` & `rating_state` Stores:** SQLite (`BEGIN IMMEDIATE` + `AUTOINCREMENT`) and MongoDB (`$setOnInsert` unique index + atomic counter + `last_seq` CAS), **verified on a MongoDB replica staging fixture before production activation**.
4. **Offline Replay & Shadow Generation Tool:** Rebuilds `gen+1` in `(completed_at, event_id)` order with voiding support and diff report prior to atomic `rating_config.active_generation` switch.
