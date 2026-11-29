# Production Reliability & Operational Readiness Report

Branch: `feature/production-reliability`  
Base: `main` at `46c033e`  
Implementation commit: `165f16c`  
Prepared: 2026-11-29  
Status: implementation, verification and documentation complete. No live production verification was available.

## 1. Deployment review

Actual configuration reviewed: `render.yaml`, `app/main.py`, `app/telegram/config.py`, `app/telegram/web.py`, `app/telegram/safe_api.py`, SQLite and MongoDB persistence modules, `requirements.txt`, `pyproject.toml`, and profile card assets.

Findings and fixes:

- **Critical startup misconfiguration previously returned successfully or silently changed mode.**  
  `validate_startup_config()` now produces code-only findings. Explicit webhook mode is preserved so missing base URL/secret is reported instead of silently switching to polling. Critical findings raise `StartupConfigurationError` with codes only; no secret value is logged.

- **Shutdown could skip cleanup if one step failed.**  
  Shutdown now performs each cleanup step independently, logs the exception type, and continues. Restart notification and self-ping task failures are logged rather than becoming unobserved task exceptions.

- **Webhook registration failure was only a warning.**  
  Failure is now an error and health status includes `webhook_registered`.

- **Telegram retry-after handling could consume the claim window.**  
  Retry waits are bounded to 15 seconds per attempt; longer retry-after values abort instead of sleeping beyond the operational window.

- **Media-edit rate-limit bailout could escape UI rendering and skip claim timer scheduling.**  
  `edit_card_message_safe` now converts `TelegramRetryAfter` into its existing safe-failure fallback.

- **Character cache was unbounded.**  
  `ArenaTelegramCoordinator._char_cache` is now a bounded LRU (512 entries).

- **Assets and fonts are Linux-compatible.**  
  Bundled Inter fonts and profile PNG layers exist and are loaded by the verifier; system fallbacks remain available.

## 2. Startup and recovery

- Startup validation checks BOT_TOKEN, webhook base/secret, MongoDB URI, owner ID, self-ping URL, log level and port.
- Database bootstrap and recovery remain on the established path; the Competitive Integrity Foundation performs terminal-history repair during startup.
- No competing recovery system was introduced.
- Restart notification remains idempotent and failures no longer suppress cleanup.
- Graceful SIGINT/SIGTERM handling and `/health` liveness/readiness behavior are preserved.

## 3. Telegram API reliability

Existing safe API wrappers already handled deleted messages, "message not modified", forbidden chats, invalid media and network errors. Confirmed changes:

- Bounded retry-after (15 seconds) and explicit abort for longer server-requested waits.
- Retry-after failures in photo-card edits fall back to caption edits rather than escaping.
- Rendering failures no longer prevent claim-window timer scheduling.

No gameplay action is retried by these wrappers; they retry only Telegram transport calls. Competitive accounting remains driven by persisted match transitions.

## 4. Database reliability

Reviewed SQLite transactions (`BEGIN IMMEDIATE`), Mongo atomic filters, active-player locks, match history insert-if-absent behavior and startup reconciliation. No changes were made to historical results or player statistics.

Durable terminal-history repair and lock reconciliation are provided by the Competitive Integrity Foundation and reused by the new verification utility.

## 5. Resource consumption

Bounded caches now include:

- character entries: 512-entry LRU;
- profile cards: existing 64-entry cache;
- media file IDs: existing 512-entry LRU;
- update dedupe: existing TTL cleanup;
- latency samples: existing deque of 100.

Profile rendering remains semaphore-limited to two concurrent renders. No new background worker was introduced.

## 6. Performance measurements

Tool: `scripts/production_performance_probe.py`.  
Output: `data/production_performance_report.json`.  
These are **isolated synthetic measurements**, not live production capacity.

| Scenario | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) |
|---|---:|---:|---:|---:|
| 40 draft initializations/assignments | 0.282 | 0.530 | 0.548 | 0.636 |
| 40 profile card renders | 3743.391 | 9391.814 | 9691.803 | 12968.150 |
| 100 catalogue searches | 2.584 | 31.847 | 163.566 | 812.262 |
| 100 statistics computations | 0.075 | 0.531 | 5.941 | 79.721 |
| 10 startup reconciliations | 0.159 | 0.250 | 0.250 | 9.356 |

Observations:

- Draft, search, statistics and reconciliation paths are fast under the tested loads.
- Profile rendering is the dominant latency on this Windows test host; cached renders are expected to avoid repeat cost, but live capacity must be measured on Render Linux before increasing profile traffic.
- Catalogue search p99 spikes likely reflect first-call index construction; repeated queries should be re-measured in a long-lived process for a production estimate.

## 7. Operational diagnostics

`python -X utf8 scripts/verify_production_readiness.py` produces `data/production_readiness_report.json` with read-only checks for:

- application version;
- configuration readiness (no values);
- database connectivity/integrity;
- required indexes;
- published dataset availability;
- asset/font availability;
- profile renderer readiness;
- competitive integrity audit status.

Local isolated run result: 5 verified, 2 failed, 1 unavailable. Failed checks were expected because no BOT_TOKEN or published dataset exists in the isolated workspace; database universe availability was unavailable. No value was fabricated.

## 8. Logging and error handling

- Startup findings log codes only.
- Cleanup failures log exception type only.
- Telegram errors remain deduplicated by type/message in existing safe API behavior.
- No tokens, DB URIs, webhook secrets or private player data were added to logs or reports.

## 9. Security

- Owner-only profile inspection from `c1aacdf` is preserved.
- Webhook secret validation is unchanged and now required in webhook mode.
- Verification utility never emits configuration values.
- All fault-injection tests used isolated in-memory or temporary SQLite databases.

## 10. Testing and review

- Focused reliability tests: **7 passed**
- Full regression suite: **260 passed**
- CodeRabbit: multiple rounds; final review **0 findings**
- No existing test was weakened; one transport test was updated to reflect the intentional no-silent-fallback change, with an added validation assertion.

## 11. Limitations

- No live MongoDB Atlas connection was available.
- No live production database, dataset snapshot or deployed Render instance was available.
- Performance numbers are from an isolated Windows host and must not be treated as Render Linux capacity.
- The production readiness utility reports failed/unavailable checks honestly; it does not repair anything.
- Historical results and player aggregates were not modified.

## 12. Owner actions genuinely required

- Configure `BOT_TOKEN`, `OWNER_ID`, `WEBHOOK_SECRET`, `MONGODB_URI` and admin IDs on Render.
- Run the deployment checklist after deployment and review the generated readiness report.
- Measure profile-card latency on the actual Render plan before expanding profile traffic.
- Decide whether to add a persistent disk; current `render.yaml` already documents that SQLite is ephemeral and production uses MongoDB.
