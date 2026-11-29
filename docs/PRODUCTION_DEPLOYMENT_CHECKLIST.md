# Production Deployment Checklist

Use this checklist on Render after the owner deploys `main`. It is read-only except where explicitly stated.

## 1. Pre-deploy

- [ ] Confirm branch is `main` and HEAD includes `165f16c` (or later).
- [ ] Confirm no `.env`, `*.sqlite3`, token or database dump is staged.
- [ ] Confirm `render.yaml` keeps `BOT_TOKEN`, `OWNER_ID`, `ADMIN_IDS`, `WEBHOOK_SECRET`, `MONGODB_URI`, `LOG_CHANNEL_ID`, `MEDIA_CHANNEL_ID` and `WELCOME_VIDEO_FILE_ID` as `sync: false`.
- [ ] Confirm `TRANSPORT_MODE=webhook` has both `RENDER_EXTERNAL_URL`/`WEBHOOK_BASE_URL` and `WEBHOOK_SECRET`.

## 2. Start and health

- [ ] Application starts without `StartupConfigurationError`.
- [ ] `GET /` returns service ok.
- [ ] `GET /ping` returns uptime.
- [ ] `GET /health` returns database readiness; HTTP 503 only when degraded.
- [ ] Logs show `Startup recovery complete` with counts and no recovery errors.
- [ ] Logs show `Webhook registered` when webhook mode is enabled.
- [ ] Logs show `Kayi Arena shutdown sequence finished` on restart/termination.

## 3. Readiness utility

Run:

```bash
python -X utf8 scripts/verify_production_readiness.py
```

Review `data/production_readiness_report.json`:

- [ ] `app_version` verified.
- [ ] `configuration` verified; no critical codes.
- [ ] `database` verified.
- [ ] `indexes` verified.
- [ ] `datasets` verified with expected published universes.
- [ ] `assets` and `profile_renderer` verified.
- [ ] `competitive_integrity` verified or findings reviewed separately.

Any `unavailable` result must be reported, not assumed healthy.

## 4. Functional smoke checks

- [ ] `/start` responds.
- [ ] `/arena` lists eligible universes with published datasets.
- [ ] Draft creation, shuffle, assignment and completion work in a test chat.
- [ ] Profile card renders for an authorized viewer; unauthorized profile access is rejected.
- [ ] Character Browser search and pagination respond.
- [ ] A forfeit/inactivity/completion produces exactly one history record.
- [ ] Admin `/admin` dashboard shows database OK and current counts.

## 5. Post-deploy monitoring

- [ ] Watch for repeated `Telegram rate limit` warnings.
- [ ] Watch for repeated `Shutdown cleanup failed` warnings.
- [ ] Watch for `Webhook registration failed`.
- [ ] Watch for `Startup config` critical codes.
- [ ] Watch Arena Logs 2.0 for repeated identical failures.

## 6. Rollback

- [ ] Redeploy the previous known-good Render commit.
- [ ] Do not delete MongoDB data or published datasets during rollback.
- [ ] Existing active matches remain pinned to their original dataset versions.

This checklist is operational guidance only; no production action was performed by this work.
