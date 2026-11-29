# Future Competitive Ranking Integration Guide

This guide describes the minimal safe path for implementing an owner-approved rating system on top of the competitive integrity foundation. It intentionally contains no rating formula or rank tiers.

## 1. Consume events, not Telegram messages

```python
from app.competitive import build_competitive_result_events
from app.persistence import SqliteMatchStore

store = SqliteMatchStore("data/kayi_arena.sqlite3")
records = store.list_match_history(limit=100_000)
events = build_competitive_result_events(records)  # ranked, finalized, deduplicated
```

Each event has a stable `event_id` equal to `match_id`. Persist the last processed `event_id` (or a processed-set keyed by `event_id`) with the rating state. Never derive eligibility from message text, usernames or live character ratings.

MongoDB uses the same interface:

```python
from app.persistence import MongoMatchStore

store = MongoMatchStore(uri=..., database_name="kayi_arena")
events = build_competitive_result_events(store.list_match_history(limit=100_000))
```

## 2. Eligibility policy

- Default stream: normally completed Ranked wins/losses/draws.
- Forfeits, inactivity wins and Friendly outcomes are excluded from `ranking_eligible` until the owner explicitly approves their treatment.
- Abandoned, administratively terminated, technically terminated and active matches are never eligible.
- Use `include_statistics_events=True` only for statistics reconciliation, not ranking updates.

## 3. Exactly-once processing

1. Load events ordered by `(completed_at, event_id)`.
2. Check the durable `last_processed_event_id` / processed set.
3. Skip already processed IDs.
4. Apply the approved formula in one transaction/atomic update with the checkpoint.
5. Commit the checkpoint only after the rating state is written.
6. On failure, leave the checkpoint unchanged and retry.

The CLI utility `scripts/competitive_integrity_cli.py` demonstrates read-only event derivation and audit output.

## 4. Immutable inputs

Events include:

- participants and original ordering;
- winner/loser;
- outcome reason;
- completed timestamp;
- universe and game mode;
- dataset, scoring and resolution versions;
- team scores and seven role matchups.

Do not recalculate historical scores from current ratings. Use the embedded role matchups if a future formula needs draft-strength context.

## 5. Testing requirements for a future rating implementation

- Replay the same event twice: rating changes exactly once.
- Process events out of order: deterministic result by event ordering policy.
- Draws, forfeits and inactivity outcomes follow the owner-approved policy.
- Friendly results never affect Ranked ratings.
- New players enter through the approved provisional policy.
- MongoDB checkpoint and rating update are atomic or use an idempotent write key.
- Startup recovery does not replay already processed events.

## 6. Do not change

- draft rules, role set, scoring weights, rarity, skip rules, timers or recovery policy;
- match history records;
- existing Player Profile 2.0 statistics contract;
- published dataset snapshots;
- active match dataset pinning.

## 7. Owner decisions still required

- Formula and parameters.
- Placement behavior.
- Draw/forfeit/inactivity treatment.
- Rank tiers, badges and leaderboard display.
- Whether rating changes are ever shown mid-match.
- Legacy data correction policy, if any.

No production rating state was created by this foundation.
