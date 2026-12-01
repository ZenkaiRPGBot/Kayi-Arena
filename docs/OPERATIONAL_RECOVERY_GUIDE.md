# Operational Recovery Guide

This guide covers safe, documented recovery actions. It never authorizes destructive automatic recovery.

## Legacy Mongo pending acceptance maintenance

New acceptance operations use transactions. Startup deliberately quarantines old
`pending_commit: true` matches instead of guessing ownership from their age.

For an interrupted legacy acceptance, an authorized operator must:

1. Stop every bot worker, webhook consumer, job and old deployment that can write
   this database. Disable automatic restarts and verify the deployment control plane
   shows no old writers. The database flag or elapsed time alone proves nothing.
2. Inspect the pending match's challenge and lock ownership in the private database.
   Take the established protected backup; do not export private records to logs or Git.
3. In that maintenance window, call
   `MongoMatchStore.recover_legacy_pending_acceptance(match_id, writers_stopped=True)`
   using the configured maintenance connection. The explicit flag records an operator
   precondition; it does not detect or stop processes. Rehearse against a disposable
   replica set first. Do not call this from normal startup or a Telegram callback.
4. The method requires a pending drafting match, no historical result, and an open or
   matching accepted challenge. In one transaction it archives the match, challenge
   and owned locks in `acceptance_recovery_archive`, reopens/increments the challenge,
   removes only this acceptance's locks, and removes its pending match. Archive data
   stays private in MongoDB. Repeating after success returns false without changes.
   A committed match, historical result or conflicting challenge ownership is refused
   and requires investigation; do not weaken these checks to force recovery.
5. Verify the archive exists and the affected locks/pending match are absent. Deploy
   only the fenced transactional writer version, then restart normal recovery. An
   already-expired reopened challenge will be expired by normal startup handling.

This operation does not alter completed-match history, ratings, evaluations or
published datasets. Do not run it while any legacy writer can still resume.

## 1. Principles

- Published datasets are immutable; active and completed matches remain pinned to their original versions.
- Match history is the authority for player statistics. Do not overwrite aggregates without owner authorization.
- The Competitive Integrity Foundation owns terminal-history repair and lock reconciliation. Do not create a competing repair path.
- Use sanitized or isolated fixtures for rehearsal. Never test against production data.

## 2. Configuration recovery

If startup fails with `StartupConfigurationError`:

1. Read the logged issue codes; values are never logged.
2. Restore the missing Render environment variable:
   - `MISSING_BOT_TOKEN` → BOT_TOKEN
   - `MISSING_WEBHOOK_BASE_URL` → WEBHOOK_BASE_URL or RENDER_EXTERNAL_URL
   - `MISSING_WEBHOOK_SECRET` → WEBHOOK_SECRET
   - `MISSING_MONGODB_URI` → MONGODB_URI
   - `INVALID_PORT` → PORT in 1..65535
3. Redeploy. Do not disable validation.

## 3. Database connectivity

If `database` check is unavailable or `/health` returns degraded:

1. Verify MongoDB URI and network access from Render.
2. Confirm the configured database name matches `MONGODB_DATABASE`.
3. Run `python -X utf8 scripts/verify_production_readiness.py` again.
4. Do not switch to SQLite on ephemeral Render storage as a permanent fix.

## 4. Missing published datasets

If `datasets` reports no published version:

1. Do not invent or modify character ratings.
2. Use the existing admin dataset publication workflow only after owner approval.
3. Confirm approved character count and image status before publishing.
4. Remember that publishing a new version does not change pins on existing matches.

## 5. Startup recovery and stale locks

On startup, `MatchManager.recover_from_store()` already:

- restores active matches and timers;
- expires stale challenges;
- abandons matches whose claim windows elapsed;
- repairs terminal matches missing history;
- releases stale match locks.

Operators should review the logged recovery counts. If `history_repairs` is nonzero repeatedly, investigate repeated partial terminal writes.

## 6. Failed dataset import

If an import partially fails:

1. Use the KA-IMPORT-1.0 batch again; catalogue imports and evaluation updates are idempotent by character_id.
2. Verify no duplicate IDs were created.
3. Check that Held records were not given ratings.
4. Do not approve or publish records automatically.

## 7. Character data backup

Sanitized export tools exist in the repository. Use existing `export_universe_bundle` / `export_published_dataset` mechanisms through admin tooling. Store exports outside the repository and treat them as sensitive operational data.

## 8. Match history preservation

- Never delete `match_history` rows to resolve a discrepancy.
- If aggregates disagree, use read-only reconciliation findings and obtain owner approval before any correction.
- Terminal history writes use insert-if-absent by `match_id`; retries are safe.

## 9. Deployment rollback

1. Redeploy the previous known-good Render commit.
2. Leave MongoDB data untouched.
3. Verify health endpoints and readiness utility after rollback.
4. Record the rollback commit and reason.

## 10. Practice schedule

Recommended owner-side rehearsal (not performed here):

- restore a sanitized backup into an isolated MongoDB database;
- simulate startup with a missing variable and confirm explicit failure;
- replay a terminal callback twice and confirm one history record;
- publish a test dataset and verify old matches remain pinned;
- rollback to a previous deployment and verify health.

This guide does not claim any live production rehearsal was performed.
