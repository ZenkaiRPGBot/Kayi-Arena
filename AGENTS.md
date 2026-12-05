# Kayi Arena — Engineering & Agent Instructions

## Mandatory Development Workflow

For every future development assignment in this repository, follow this exact sequence:

1. **Implementation** — Write modular, type-safe code preserving approved gameplay rules, character evaluations, and UI layouts.
2. **Release Notes** — When implementing a user-facing feature or meaningful fix, add a concise release entry to `data/release_notes.json` (with a new `release_id`, `date`, `title`, and short `notes` bullets; keep `build: ""` for the upcoming commit or record prior commits in `commits`).
3. **Tests** — Add or update targeted unit and integration tests for all new behavior and bug fixes.
3. **CodeRabbit Review** — Run CodeRabbit CLI review on Windows (locate `coderabbit` in `PATH` or `%LOCALAPPDATA%\Programs\coderabbit\coderabbit.exe`):
   - Verify auth: `"<cli_path>" auth status --agent`
   - Review changes: `"<cli_path>" review --agent --base-commit <commit>` (or `--uncommitted`)
4. **Fix Findings** — Resolve all confirmed `critical`, `major`, and relevant `minor` findings without weakening security or bypassing validation.
5. **Regression Tests** — Re-run the full `pytest tests -v` suite (and live MongoDB Atlas checks when database code changes) after all fixes.
6. **Final Review** — Confirm clean `git status`, zero secret exposure, and accurate verification output.
7. **Commit** — Commit cleanly with a descriptive conventional commit message.
8. **GitHub Push** — Push verified updates to `main` (or the requested branch).

## Security & Secret Protection

- **Never** commit or include `.env`, bot tokens, `MONGODB_URI`, `WEBHOOK_SECRET`, SQLite database files (`*.sqlite3`), or database dumps in Git commits or external review scopes.
- Keep `MONGODB_URI`, `BOT_TOKEN`, `OWNER_ID`, `ADMIN_IDS`, `MEDIA_CHANNEL_ID`, and `WEBHOOK_SECRET` as `sync: false` in `render.yaml`.
- Preserve SSRF protection in `app/telegram/media.py` (`validate_media_url`), admin-only private-chat checks in `app/telegram/handlers/admin.py`, and `X-Telegram-Bot-Api-Secret-Token` enforcement in `app/telegram/web.py`.

## Stabilization & Media Integrity Rules

- **Character Descriptions:** Preserve `:`/`_` separator normalization in `load_public_character_info_map` and `apply_published_description`; never overwrite non-empty descriptions with empty strings.
- **Media Channel Isolation:** Never upload to `MEDIA_CHANNEL_ID` during normal gameplay, drafting, or archive browsing (`allow_channel_upload=False`); reuse cached `telegram_file_id`s and preserve per-`cache_key` upload locks and checksum verification.
- **Artwork Replacement:** Keep `/setart` and Admin UI artwork replacement unified through `replace_character_artwork`, resetting checksum and review/publication state and invalidating only the target character's cache.
- **Rich Message Schemas:** Validate `aiogram.types` Rich Block constructor fields against the installed `aiogram` version rather than guessing nested block shapes.
- **Gameplay Decoupling:** Presentation asset failures (missing, pending, or failed artwork) must never disable otherwise valid gameplay or hide active universes; provide clear readiness diagnostics for genuine gameplay blockers.
- **Immediate Owner Changes:** Owner-authorized cosmetic changes (artwork replacements, description edits) should apply immediately after successful validation and survive restarts/redeployments, minimizing unnecessary approval stages.
- **Admin Parity:** Every administrative feature must be accessible through both direct commands and the `/admin` dashboard while preserving RBAC, owner-only restrictions, and confidential DM delivery.

## Pre-Push Verification
Before pushing to `origin/main`, run:
```bash
python scripts/pre_push_check.py
```

## Release Notes Convention
- `data/release_notes.json` is ordered **newest-first** (index `0` is always the latest release).
- Always insert new release entries at index `0` of `"releases"` (never append at the end).
