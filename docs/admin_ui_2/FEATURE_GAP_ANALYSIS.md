# Kayi Arena — Admin Capabilities & Feature Gap Analysis

**Scope:** Read-only evaluation of current administrative capabilities in `app/telegram/handlers/admin.py`, `app/telegram/service.py`, `app/telegram/config.py`, `app/telegram/restart_notify.py`, and `app/persistence/store.py`.

---

## 1. Administrative Capabilities Matrix

| Domain | Status | Current Implementation (Factual) | Missing / Limitations |
| :--- | :--- | :--- | :--- |
| **Users & Groups** | **Partially Implemented** | Owner can inspect any player via `/profile <user_id>`. `adm:stats` counts registered users and known private/group chats. `list_known_chats()` tracks broadcast targets. | No user search/directory in `/admin`, no ban/unban/mute, no group whitelist/blacklist, no per-group settings. |
| **Universes** | **Partially Implemented** | `adm:univ` lists universes and toggles `active` (`adm:utog` -> `adm:uconf`) with audit logging. | Cannot create/edit universes, `min_pool_size`, or `rarity_weights` from `/admin`. |
| **Characters & Descriptions** | **Missing (Descriptions) / Implemented (Evaluations)** | `adm:chars` filters by status, rarity, image, batch (`naruto` only), and name search. | `PublicCharacterInfo` descriptions (`approved`, `draft_description`, provenance) cannot be viewed, edited, or approved inside `/admin` (CLI only). |
| **Artwork & Media** | **Implemented** | `adm:media` provides sync missing, force-sync, retry failed, per-universe status, paginated review, preview, and photo/URL replacement (`validate_media_url`). | No universe filter or missing-only filter in `adm:mrev`; `adm:mrep` cancel button (`adm:mrepc`) is shared with `adm:wvidset`. |
| **Character Evaluations** | **Implemented** | `adm:chview` displays Power + 7 Role Fits, supports Draft -> Review -> Approve -> Reopen, plus batch submit/approve skipping `ALL_HELD_NARUTO_NAMES`. | Cannot edit ratings/rarity in-app; `ALL_HELD_NARUTO_NAMES` check runs even for non-Naruto universes. |
| **Datasets** | **Partially Implemented** | `adm:dsets` shows latest Prod/Test versions and publishes immutable Prod (`adm:dpub` -> `adm:dpubc`) or Test (`adm:dpubt`). | No version history browser, manifest inspector, or `adm:dpubt` confirmation prompt. |
| **Active Matches** | **Partially Implemented** | `adm:matches` lists up to 10 active matches (`active[:10]`) with administrative termination (`adm:mterm` -> `adm:mtermc`). | No pagination beyond 10 matches, no match state/player detail view, no stuck-timer recovery trigger. |
| **Broadcasts** | **Partially Implemented** | `adm:bcast` composes plain text, previews target count, and sends sequentially to `list_known_chats()`. | Plain text only (no media/entities/formatting), no universe/group-only/private-only targeting, no owner test-send. |
| **Statistics** | **Partially Implemented** | `adm:stats` shows user, chat, active/completed/historical match, and open challenge counts. | No per-universe, Ranked vs Friendly, or time-windowed analytics. |
| **Diagnostics** | **Partially Implemented** | `adm:diag` shows uptime, Python/OS, `transport_mode`, `dataset_kind`, SQLite integrity, maintenance state. | No MongoDB/Atlas health, media cache size, or error-rate telemetry. |
| **Maintenance** | **Implemented** | `adm:maint` -> `adm:mconf` toggles persisted `maintenance_mode` with confirmation & audit log. | No custom maintenance notice text or scheduled maintenance window. |
| **Backups** | **Partially Implemented** | `adm:backup` runs `store.backup_to("backups/kayi_arena_state_<ts>.sqlite3")` with integrity check. | Backs up **only** `SqliteMatchStore` — does **not** back up `CharacterDatabase` or MongoDB, and does not send/verify off-box on ephemeral Render disks. |
| **Restarts & Release Notes** | **Implemented (Automated) / Missing (Admin UI)** | `restart_notify.py` sends release-note diffs from `data/release_notes.json` on startup to `owner_id` + targets. | No `/admin` screen to preview, test, or inspect restart notification delivery status. |
| **Support, Bugs & Suggestions** | **Missing** | `render_support_home()` in `texts.py` renders static help text. | No `/bug`, `/suggest`, or support ticket flow; no admin triage inbox. |
| **Permissions & Security** | **Partially Implemented** | `BotConfig` separates `OWNER_ID` (`is_owner`) from `ADMIN_IDS` (`is_admin`); `/admin` restricted to private chats. | Inside `/admin`, all `ADMIN_IDS` have full destructive access (backup, broadcast, dataset publish, match terminate, maintenance). Audit log (`record_admin_action`) has no viewer in `/admin`. |

---

## 2. Factual Findings vs. Recommendations

### Factual Findings (Observed in Code)
1. **Inconsistent Button Colors & Navigation:** `_back_kb()` and submenus use default button style (`None`), whereas UI 2.0 (`/list`, `/profile`) uses `STYLE_PRIMARY` (blue) for Back and `STYLE_DANGER` (red) for Close. Only `adm:dash` has a Close button.
2. **Broken Cancel Target on Welcome Video (`admin.py:1547`):** `adm:wvidset` wires Cancel to `adm:mrepc`, which clears input state and shows `"✖ Media input cancelled."` with `"« Back to Media"` instead of returning to Welcome Video.
3. **New-Message Spam on Card Views (`admin.py:718, 1471`):** `adm:chview` and `adm:mprev` send a brand-new message instead of editing or providing a clean close/return flow, leaving orphaned messages in chat.
4. **Silent Submit (`admin.py:724-736`):** `adm:chsub` only shows a callback toast and does not update the character detail card's buttons from `Submit Review` to `Approve`.
5. **Hardcoded Naruto Batch List (`admin.py:642, 875`):** Batch cycling only supports `("all", "initial_60", "003", "004-A", "004-B")` and ignores One Piece or batches `005+`.
6. **Hardcoded Match Slice (`admin.py:1049`):** `adm:matches` slices `active[:10]` with no pagination.
7. **Backup Coverage Gap (`admin.py:1204`):** `adm:backup` only snapshots `SqliteMatchStore`, omitting `CharacterDatabase` and MongoDB.
8. **Missing RBAC Inside `/admin`:** `is_owner` is only checked in `/profile`; all `ADMIN_IDS` can publish production datasets, send global broadcasts, and toggle maintenance mode.

### Recommendations for Admin UI 2.0
1. **Standardize UI 2.0 Chrome:** Apply `STYLE_PRIMARY` (blue) for Back/Refresh, `STYLE_SUCCESS` (green) for active/confirm/approve, `STYLE_DANGER` (red) for Close/destructive actions, and `STYLE_DEFAULT` for neutral items across all `/admin` screens.
2. **Add Role-Based Access Control (RBAC):** Gate high-risk actions (Dataset Publish, Broadcast, Maintenance, Backup, Admin List) to `OWNER_ID`, while allowing `ADMIN_IDS` to handle Match Termination, Support Triage, and Character/Media Review.
3. **Add Description Release Controls:** Expose `PublicCharacterInfo` preview & owner approval status directly inside `adm:chview` and a dedicated **Description Manager** submenu.
4. **Fix Navigation & Pagination Bugs:** Route `adm:wvidset` Cancel to `adm:wvidc`, refresh `adm:chview` after `adm:chsub`, paginate `adm:matches`, and make batch filters dynamic per universe.
5. **Add Audit Log Viewer & Support Inbox:** Surface `record_admin_action` history in `/admin` and add a lightweight `/suggest` / `/bug` queue for player feedback.
6. **Upgrade Backup & Diagnostics:** Include `CharacterDatabase` export + MongoDB health check in `adm:diag` and `adm:backup`, with optional downloadable archive in private chat for ephemeral hosts.
