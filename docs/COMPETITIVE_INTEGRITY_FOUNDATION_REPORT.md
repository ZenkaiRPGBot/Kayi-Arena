# Competitive Match Integrity & Ranking Readiness Foundation

Branch: `feature/competitive-integrity-foundation`  
Base: `main` at `77a561e` (Character Catalogue Infrastructure 1.0)  
Implementation commit: `92cc032`  
Documentation commit: see `main` history after merge  
Prepared: 2026-11-29  
Status: implementation complete; no rating formula, tier, season, reward or matchmaking change was introduced.

## 1. Actual current competitive architecture

- `app/engine`: deterministic seven-role draft engine, termination primitives, signed dataset snapshots.
- `app/matches/service.py`: `MatchManager` coordinates challenges, universe selection, mode selection, draft actions, forfeits, inactivity claims, abandonment, administrative termination and recovery.
- `app/persistence`: SQLite (`SqliteMatchStore`) and MongoDB (`MongoMatchStore`) persist matches and immutable `match_history`.
- `app/resolution`: RES-1.0 deterministic same-role resolution with matchup-count and combined-score tiebreakers.
- `app/database`: published dataset versions and approved character records.
- `app/telegram`: UI callbacks, timers, Player Profile 2.0 and Arena Logs 2.0 consume the same manager/store state.
- Player statistics are derived on read from `match_history` via `summarize_player_records`; there is no separate stored battle counter to overwrite.

The live production database was not present in the workspace (`data/kayi_arena.sqlite3` absent), and no MongoDB URI was configured for this isolated worktree. All verification used in-memory SQLite, deterministic fixtures and the real engine/store code. This is not a live production verification.

## 2. Match lifecycle findings

Reviewed creation → acceptance → draft → assignment → completion → resolution → persistence → terminal variants:

- Terminal statuses: completed, forfeited, inactivity win, abandoned, administrative termination, technical termination.
- Counted history statuses: completed, forfeited, inactivity win.
- Abandonment and administrative/technical termination remain uncounted, preserving existing policy.
- Drafts are pinned to a dataset version; resolution uses pinned records, never live ratings.
- Per-match `asyncio.Lock` serializes in-process actions; generation/revision checks reject stale callbacks.
- Terminal operations previously had no durable store-level protection against being overwritten by a stale replay from another process.

## 3. Confirmed defects and implemented fixes

1. **Terminal persistence could be overwritten.**  
   Both stores now reject writes that would change a finalized match. Identical terminal replays are treated as idempotent and never replace the original outcome.

2. **History accounting could be missed or duplicated.**  
   SQLite history insertion remains `ON CONFLICT(match_id) DO NOTHING`. MongoDB history writes changed from `replace_one(upsert=True)` to `update_one(..., {"$setOnInsert": ...}, upsert=True)`. A replay now completes a missing history insert without overwriting an existing record.

3. **Terminal UI metadata was lost on replay.**  
   Terminal replay paths now persist message-reference and display-state metadata while preserving status, generation, outcome and timestamp. `replace_message_references` no longer bumps generation for terminal matches.

4. **Optimistic concurrency was incomplete.**  
   Terminal transitions pass `expected_generation`. MongoDB replacement filters include generation and non-terminal status atomically. SQLite checks generation inside `BEGIN IMMEDIATE`.

5. **Conflict paths left stale in-memory caches and player locks.**  
   `MatchManager._persist_match` now refreshes the cached match on any persistence conflict. Terminal conflicts also release in-memory and persistent player locks and reconcile missing history.

6. **Startup recovery could abort on a conflict.**  
   Claim-window abandonment conflicts are handled per match; remaining matches are restored and the recovery report is still returned.

7. **Claim-window timer could be dropped after a conflict.**  
   The Telegram claim timeout callback reschedules the claim timer, re-arms the turn timer if an extension cleared the claim, or renders a terminal result committed by another session.

8. **Terminal matches without history were invisible after restart.**  
   Added `load_terminal_matches_missing_history()` to both stores. Startup recovery now repairs missing terminal history using the immutable stored outcome and releases lingering locks. Recovery reports include `history_repairs`.

9. **Replay history timestamp drift.**  
   Replayed history records use the persisted terminal `updated_at` rather than the retry timestamp.

10. **MongoDB startup scan was N+1.**  
    Missing-history lookup now uses one batched `$in` query.

No approved gameplay rule, score, rarity, timer, skip, recovery or UI behavior was changed.

## 4. Exactly-once accounting guarantees

- One `match_history` row per `match_id` (database uniqueness + insert-if-absent).
- Terminal match documents are immutable except for UI metadata.
- Replayed terminal callbacks do not create a second history record or alter the first.
- Telegram delivery failure does not affect persistence or history accounting.
- Conflicts refresh local state before a later command is accepted.
- Startup repair is idempotent and uses the stored terminal timestamp.

Tests cover duplicate terminal callbacks, concurrent forfeits, replay history completion, stale generations, terminal metadata updates, startup repair and score-bound invariants.

## 5. Statistics reconciliation findings

Added read-only `reconcile_player_statistics(records, aggregates)`.

- Authoritative values are recomputed from eligible `match_history` records.
- Aggregates with more recorded battles than authoritative records are classified as `missing_legacy_records`, not overwritten.
- Other disagreements are classified as `accounting_defect` for separate review.
- No aggregate is silently repaired by this work.

No live aggregate snapshot was available; the CLI demo produced zero differences for its deterministic fixture.

## 6. Historical integrity audit

`audit_competitive_records` reports severity-classified findings for:

- duplicate IDs, contradictory terminal outcomes, invalid winners, identical participants;
- missing participant records, invalid modes/universes;
- impossible role-win totals, invalid team scores;
- completed matches missing seven-role evaluation snapshots;
- abandoned matches with winners, friendly results marked as ranked;
- duplicate accounting risk, missing snapshot references.

CLI output: `data/competitive_integrity_audit.json` and `data/COMPETITIVE_INTEGRITY_SUMMARY.md`. No live database was available, so the generated findings use deterministic fixtures; this limitation is explicit in both files.

## 7. Future ranking event contract

`CompetitiveResultEvent` is immutable and derived only from stored match records:

- `event_id` = stable `match_id` (durable exactly-once key);
- participants, original ordering, winner/loser, outcome reason, completion timestamp;
- universe, game mode, dataset/scoring/resolution versions;
- team scores and seven role matchups;
- eligibility category and flags.

Default event stream includes only normally completed Ranked outcomes. Forfeits, inactivity wins and Friendly outcomes are available via an explicit statistics-event mode but are **not** marked ranking-eligible until the owner approves that policy. Events do not depend on Telegram messages, usernames, current ratings or in-memory sessions.

## 8. Available competitive diagnostic queries

`build_telemetry_report` provides read-only indicators:

- repeated player-pair counts;
- extremely short completed matches (when duration metadata is available);
- repeated forfeits and inactivity wins;
- opponent-concentration percentage;
- frequent Ranked participation;
- reciprocal outcome patterns.

These are review aids only. No punishment, ban, rating reduction or farming restriction was introduced.

## 9. Rating-system comparison

| Approach | Strengths | Concerns for Kayi Arena |
|---|---|---|
| Elo | Simple, interpretable, one number per player; draws are well defined. | Treats all matches as equal; randomized drafts and roster imbalance add noise; provisional entry and inactivity need policy. |
| Elo + placement | Handles new players and stabilizes early ratings. | Placement length and K-factor require owner approval; still sensitive to draft variance. |
| Glicko-2 | Models rating deviation and volatility; suitable for irregular activity and small populations. | More complex; requires careful draw, forfeit and inactivity policy; harder to explain to players. |
| Two-player Bayesian/other | Flexible modeling of uncertainty and opponent history. | Highest implementation and validation cost; needs substantial historical data. |

No formula was selected. The draft is randomized across universe-specific pools, so future evaluation must separate player skill from character availability and roster strength. Forfeits and inactivity victories need explicit owner policy before affecting ratings.

## 10. Offline simulation interface

`app/competitive/simulation.py` provides `SyntheticMatch`, `RatingFormula` and `run_offline_simulation`. It processes ranking-eligible events exactly once by `event_id`. `NullRatingFormula` verifies the interface without producing ratings. Future owner-approved formulas can be evaluated against synthetic or authoritative historical sequences without touching production state.

## 11. SQLite and MongoDB verification

- SQLite: full lifecycle, terminal replay, concurrency, conflict recovery and startup repair tests passed using real `SqliteMatchStore`.
- MongoDB: store compatibility implemented with atomic filters and insert-if-absent history; no live Atlas connection was available, so MongoDB behavior was verified structurally and through unit tests with mocked documents in the existing suite where applicable. This is not complete production MongoDB verification.
- Deployment: no environment changes; existing SQLite/Mongo selection and restart recovery paths preserved.

## 12. CodeRabbit findings

Three review rounds were required:

1. Initial: 3 findings (terminal history on replay, UI metadata loss, Mongo side-effect replay) plus 1 unverified atomicity note.
2. Second: terminal cache refresh and conflict side effects; fixed.
3. Third: conflict timer rescheduling and terminal lock/history reconciliation; fixed.
4. Fourth: cached-player fallback, idempotent history reconciliation, startup missing-history query, timer/UI retry details; fixed.
5. Final: **0 findings**.

All `critical` and `major` findings were resolved before the final regression run.

## 13. Final regression results

- Focused competitive integrity tests: **16 passed**.
- Complete repository regression suite: **253 passed** after merging current `main` (`c1aacdf`, `29d2b66`).
- CodeRabbit final review: **0 findings**.
- No secret exposure; no SQLite database or `.env` committed.

## 14. Remaining limitations

- Live MongoDB Atlas verification unavailable in this workspace.
- Live production roster and aggregate snapshots unavailable.
- Historical records were not rewritten; any legacy aggregate discrepancy requires separate owner-reviewed correction.
- Rating formula, provisional placement, seasons, tiers, rewards and leaderboard redesign remain unapproved and unimplemented.
- Telemetry indicators are not evidence of misconduct on their own.

## 15. Decisions requiring owner approval

- Whether forfeit and inactivity victories should affect future ratings.
- Whether Friendly results should ever affect ratings (recommended: no).
- Placement match count and new-player treatment.
- Draw handling and rating volatility.
- Treatment of randomized-draft variance across different universes.
- Any correction of legacy history or aggregate records.
- Final choice of rating system and publication of rankings.

See `docs/COMPETITIVE_RANKING_INTEGRATION_GUIDE.md` for the minimal implementation path once those decisions are made.
