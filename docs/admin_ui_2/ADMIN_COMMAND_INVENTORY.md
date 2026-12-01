# Kayi Arena — Admin Command & Callback Inventory

**Audit Scope:** Read-only inspection of `app/telegram/bot.py`, `app/telegram/config.py`, `app/telegram/handlers/admin.py`, `app/telegram/handlers/commands.py`, `app/telegram/handlers/callbacks.py`, `app/telegram/service.py`, and `app/telegram/restart_notify.py`.

---

## 1. Slash Commands Inventory

| Command | Category | Permission & Scope | Arguments | Current Behavior | Limitations / Notes |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `/admin` | Admin | `is_admin(user_id)` (`OWNER_ID` + `ADMIN_IDS`), private chat only; registered in `BotCommandScopeChat` per admin | None | Opens `⚙️ KAYI ARENA ADMIN` dashboard (`_render_dashboard`) | No RBAC split between `OWNER_ID` and `ADMIN_IDS`; fails with alert/notice if used in groups |
| `/profile [user_id]` | Owner-only target lookup (public for self) | `is_owner(requester_id)` for targeting another `user_id`; public for own profile | Optional `user_id` (owner only) or reply | Opens Player Profile 2.0 card; owner can inspect any player by ID | Not registered as an admin command; no search-by-username |
| `/arena` | Group Management / Gameplay | Public (`GROUP_BOT_COMMANDS`), group chats | Optional universe name, reply to target | Opens challenge/universe configuration in group | No group-admin-only moderation/settings commands exist |
| `/game` | Gameplay / Match | Public (`PUBLIC_BOT_COMMANDS`) | None | Resumes/displays active match board | — |
| `/list` | Character Archive | Public (`PUBLIC_BOT_COMMANDS`) | None | Opens Character Archive 2.0 browser | — |
| `/info <query>` | Character Lookup | Public (`PUBLIC_BOT_COMMANDS`) | `<name\|alias\|surname>` | Offline search + `/info` profile card | — |
| `/search <query>` | Hidden / Unadvertised Alias | Public (not in `BotCommand` menus) | `<name\|alias\|surname>` | Identical handler to `/info` (`cmd_search`) | Intentionally unadvertised alias |
| `/start` | Onboarding / Deep Link | Public (`PUBLIC_BOT_COMMANDS`) | Optional payload | Private welcome (with optional `welcome_video`) or deep-link | — |
| `/help` | Help & Support | Public (`PUBLIC_BOT_COMMANDS`) | Optional topic | Opens handbook/help menu including static support text | No interactive ticket/bug submission |
| `/leaderboard` | Rankings | Public (`PUBLIC_BOT_COMMANDS`) | None | Displays Ranked leaderboard | — |
| `/ping` | System / Diagnostics | Public (`PUBLIC_BOT_COMMANDS`) | None | Replies with bot latency/responsiveness check | — |

*(Note: No hidden admin slash commands exist in `admin.py`; all administrative operations are routed through `adm:*` callbacks and `handle_admin_input` private message states.)*

---

## 2. Admin Callback Inventory (`adm:*`)

All `adm:*` callbacks enforce `_is_authorized_private(query.from_user, msg.chat, coordinator)`.

| Callback | Purpose | Behavior & Flow | Limitations |
| :--- | :--- | :--- | :--- |
| `adm:dash` | Dashboard | Renders live uptime, DB integrity, maintenance state, user/match/challenge/universe counts | No quick-health alerts for pending descriptions/artwork |
| `adm:close` | Close Panel | Edits message to `⚙️ Admin panel closed.` with `reply_markup=None` | — |
| `adm:stats` | Bot Statistics | Displays registered users, private/group chats, active/completed/total matches, open challenges | No per-universe match breakdown or daily active metrics |
| `adm:diag` | System Diagnostics | Displays uptime, Python/OS, `transport_mode`, `dataset_kind`, DB integrity, maintenance state | Does not show MongoDB/Atlas connection status or cache sizes |
| `adm:univ` | List Universes | Lists all universes (`active` / `inactive`) with toggle buttons | No universe creation or `min_pool_size` / `rarity_weights` editor |
| `adm:utog:<uid>` | Confirm Universe Toggle | Confirmation prompt to Activate/Deactivate universe | — |
| `adm:uconf:<uid>` | Execute Universe Toggle | Calls `set_universe_active`, records audit log, shows confirmation screen | — |
| `adm:chars:menu` | Character Universe Menu | Lists universes with character counts | — |
| `adm:chars:<uid>:<status>:<page>` | Character Browser | Paginated (6/page) list with status/rarity/image/batch/search filters | Hardcoded Naruto batch list (`initial_60`, `003`, `004-A`, `004-B`); no description preview/approval |
| `adm:chflt:<uid>:<key>:<val>` | Cycle/Set Filter | Sets status or cycles rarity, image (`all`/`cached`/`missing`), batch | Cycling filters requires multiple clicks |
| `adm:chreset:<uid>` | Reset Filters | Clears all filters to `all` and `query=""` | — |
| `adm:chsearch:<uid>` | Prompt Search | Sets `char_search` input state | — |
| `adm:chview:<cid>` | Character Detail Card | Sends **new** photo/text message with Power, Role Fits, status, and actions | Does not show `PublicCharacterInfo` description; sends new message instead of editing |
| `adm:chsub:<cid>` | Submit to Review | Calls `submit_for_review(cid)` and shows toast | Does not refresh/update the card keyboard |
| `adm:chappr:<cid>` | Confirm Char Approval | Confirmation prompt for single character approval | — |
| `adm:chconf:<cid>` | Execute Char Approval | Calls `approve_character(cid)` | — |
| `adm:chreopen:<cid>` | Reopen to Draft | Calls `reopen_to_draft(cid)` | — |
| `adm:chsuball:<uid>` | Batch Submit Drafts | Submits all non-held Drafts in active batch filter to Review | Uses `ALL_HELD_NARUTO_NAMES` check regardless of universe |
| `adm:chappall:<uid>` | Confirm Batch Approve | Confirmation prompt showing count of non-held Review characters | — |
| `adm:chappallc:<uid>:<batch>` | Execute Batch Approve | Approves all non-held Review characters in batch filter | — |
| `adm:dsets` | Manage Datasets | Shows latest `prod` and `test` dataset versions per universe | No dataset history list or rollback view |
| `adm:dpubt:<uid>` | Publish Test Dataset | Immediately publishes `DatasetKind.TEST` without confirmation | No confirmation prompt unlike prod |
| `adm:dpub:<uid>` | Confirm Prod Publish | Confirmation prompt for `DatasetKind.PRODUCTION` | — |
| `adm:dpubc:<uid>` | Execute Prod Publish | Publishes immutable production dataset | — |
| `adm:matches` | Active Matches | Lists up to 10 active matches with Terminate buttons | Hardcoded `[:10]` slice; no pagination or match detail view |
| `adm:mterm:<mid>` | Confirm Match Termination | Confirmation prompt (`No victory will be fabricated`) | — |
| `adm:mtermc:<mid>` | Execute Match Termination | Calls `terminate_match_externally(ADMINISTRATIVE)` and syncs UI | — |
| `adm:bcast` | Compose Broadcast | Sets `begin_broadcast_compose`, prompts for text | Text-only broadcast; no photo/markdown/universe targeting |
| `adm:bcanc` | Cancel Broadcast | Clears broadcast draft & state | — |
| `adm:bsend` | Send Broadcast | Sends `📢 Kayi Arena Announcement` to `list_known_chats()` with 50ms delay | Sequential loop; no dry-run/test-send to owner |
| `adm:backup` | Database Backup | Runs `integrity_check()` and `store.backup_to("backups/kayi_arena_state_<ts>.sqlite3")` | Only backs up `SqliteMatchStore`, NOT `CharacterDatabase` or MongoDB |
| `adm:media` | Media Manager | Shows total chars, `MEDIA_CHANNEL_ID`, cached/pending/failed counts | — |
| `adm:msync` / `adm:mup` / `adm:mretry` | Confirm Media Sync | Checks `MEDIA_CHANNEL_ID` and prompts confirmation | — |
| `adm:mupc:<mode>` | Execute Media Sync | Runs `MediaPipeline.sync_universe_media` (`0`=missing, `1`=force, `2`=failed) | Runs synchronously inside callback handler |
| `adm:mstat` | Media Status Report | Per-universe cached/failed/verified counts | — |
| `adm:mrev:<page>` | Review Images | Paginated (6/page) list of all characters across universes with Preview/Replace | No universe or missing-only filter |
| `adm:mprev:<cid>` | Preview Image | Sends **new** photo/text message with Replace button | Sends new message instead of editing |
| `adm:mrep:<cid>` | Prompt Replace Image | Sets `replace_image` input state (accepts Telegram photo or `https://` URL) | — |
| `adm:mrepc` | Cancel Input | Clears `admin_input_state` and returns to Media (`adm:media`) | Also wired as Cancel on `adm:wvidset` (wrong return target) |
| `adm:wvid` | Welcome Video | Shows masked `file_id` and Set/Clear buttons | — |
| `adm:wvidset` | Prompt Welcome Video | Sets `welcome_video` input state | Cancel button routes to `adm:mrepc` (Media) instead of `adm:wvid` |
| `adm:wvidclr` | Clear Welcome Video | Clears `welcome_video_file_id` | No confirmation prompt |
| `adm:maint` | Confirm Maintenance | Shows current state and Confirm Enable/Disable button | — |
| `adm:mconf` | Toggle Maintenance | Toggles `maintenance_mode` and records audit log | — |

---

## 3. Private Text/Media Input Flows (`handle_admin_input`)

1. **`char_search` (`target_id = universe_id`):** Any non-slash text updates `query` filter and sends a fresh `_render_char_browser` message.
2. **`welcome_video`:** Accepts Telegram `video` (`file_id`) or single-token text `file_id`, saves it, and records `set_welcome_video`.
3. **`replace_image` (`target_id = character_id`):** Accepts Telegram `photo` (caches `file_id` in `media_assets`) or `https://` text URL (validates via `validate_media_url`, updates `ImageMetadata` to `PENDING`, uploads to `MEDIA_CHANNEL_ID` if configured).
4. **Broadcast compose (`is_awaiting_broadcast`):** Any non-slash text sets broadcast draft and sends Preview + `✅ Yes, Send Broadcast` (`success`) / `✖ Cancel` (`danger`).
