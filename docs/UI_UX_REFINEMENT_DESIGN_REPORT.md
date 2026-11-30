# Kayi Arena — UI/UX Design Refinement Report

**Date:** 2026-11-30  
**Branch:** `research/ui-ux-refinement-lab`  
**Status:** Design Proposals Ready for Owner Selection (No Production UI Code Modified)

---

## 1. Executive Summary

Following live testing of **Strategic Gameplay 3.0** and **Character Archive 2.0**, four player-facing surfaces were evaluated for redesign:
1. **Character Archive (`/list`) & Dedicated Sorting Menu**
2. **Character Search (`/search` & `/info` aliases, fuzzy suggestions, capability-focused profiles)**
3. **Match History (`/history` & Profile → History)**
4. **Battle Breakdown (Post-match & Historical detailed analysis)**

All proposals preserve **approved features** (Player Statistics, `/help`, Profile Card V2, Restart Notifications, scoring, authorization, and persistence) and respect Telegram Bot API limits (`4096`-char text, `1024`-char photo caption, `64`-byte callback payloads, `InlineKeyboardButton` styles).

---

## 2. Summary of Recommended Designs

| Surface | Recommended Design | Key Improvements Over Current Live UI |
| :--- | :--- | :--- |
| **Character Archive (`/list`)** | **Option A: Compact Rarity-Tiered Catalogue (25/page)** + **Dedicated Sort Menu** | 2.5×–3.5× higher density (`25–35` chars/page); removes `01`–`10` button clutter and per-row rarity emojis; directs users to `/info` or `/search`; clicking `Sort` opens a 4-option menu (`A–Z`, `Z–A`, `Rarity Low→High`, `Rarity High→Low`) with green active state. |
| **Character Search (`/search`, `/info`)** | **Option 1: Capability-First Tactical Profile + Match Picker** | Registers `/info` in the Telegram command menu while keeping `/search` as a full alias; profiles focus on **demonstrated abilities & combat capabilities** (not arc biography); clean multi-match & fuzzy *"Did you mean?"* pickers. |
| **Match History** | **Option A+B Hybrid: 2-Line Ledger in Date Blockquotes (`▸ vs ...`)** | Instant `🟢` / `🔴` / `🟡` scanability; `40%` more compact vertically; clear `⚖️ Tiebreaker` and `🏳️ Forfeit` indicators; preserves linked opponent names, IST timestamps, `01`–`05` buttons, green page pill, and filters. |
| **Battle Breakdown** | **Option A: Two-Lens Strategic Digest (2 Pages)** | **Page 1:** Strategic Match Analysis (Match Pulse, Decisive Advantages, Razor-Thin Contests, Concessions & Takeaways). **Page 2:** Capability-Backed 7-Role Ledger. Zero repetition of Arena Results; zero fabricated intent or hidden ratings. |

---

## 3. Telegram Compatibility & Technical Constraints

1. **Message & Caption Budgets:**
   - Standard text messages (`4096` chars): Option A `/list` with 25 characters uses ~`1,150` chars; Match History with 5 matches uses ~`850` chars; Battle Breakdown Page 1 uses ~`1,300` chars. All have >2.5× safety headroom.
   - Photo captions (`1024` chars) on Character Profile (`/info <name>`): Capability-first profiles with 3 concise `◆` bullets + subtle version line average `420–680` chars, fitting comfortably inside `1024` chars without truncation.
2. **Callback Data (`64` bytes):**
   - Dedicated Sort Menu actions (`ar:<sid>:<rev>:sm:az`, `za`, `rl`, `rh`) are `22–25` bytes—well within `64` bytes.
   - Long universe IDs already use index tokens when >64 bytes (`app/telegram/keyboards.py`).
3. **Mobile Rendering:**
   - Avoided multi-column `<pre>` tables (Option B in `/list`) as primary recommendation because narrow mobile Telegram clients wrap `<pre>` at ~36 chars.
   - Replaced leading-space indentation with `▸` sub-lines in Match History so Telegram never collapses indentation.

---

## 4. Content Preparation Requirements (`public_character_info_candidates.json`)

Inspection of `data/audit/public_character_info_candidates.json` (`236` Naruto, `178` One Piece audited; all currently `verification_status="unverified"`, `approved=False`) reveals three authoring requirements before enabling full capability profiles in `/info` and Battle Breakdown Page 2:
1. **Rewrite Bio/Arc Summaries into Capability Bullets:** Current `draft_description` / `overview` fields reuse arc-event sentences (e.g. `"Defeats Pain's bodies..."`). For `/info`, synthesize **3 concise ability/capability bullets** (techniques, combat style, tactical utility) under `140` chars each.
2. **Clean Truncated & Evaluation-Leak Strings:** Fix mid-word truncations (e.g. `"and rec"` in `Naruto Uzumaki`) and strip internal role-evaluation phrasing (`"no formal command role is established"`).
3. **Deterministic Fallback:** Characters without approved capability entries must gracefully show `"Canonical combat profile is currently being catalogued."` in `/info` and margin-only tactical text in Battle Breakdown.

---

## 5. Companion Deliverables

- [CHARACTER_ARCHIVE_REDESIGN_MOCKUPS.md](CHARACTER_ARCHIVE_REDESIGN_MOCKUPS.md)
- [MATCH_HISTORY_REDESIGN_MOCKUPS.md](MATCH_HISTORY_REDESIGN_MOCKUPS.md)
- [BATTLE_BREAKDOWN_REDESIGN_MOCKUPS.md](BATTLE_BREAKDOWN_REDESIGN_MOCKUPS.md)
- [UI_UX_OWNER_DECISIONS.md](UI_UX_OWNER_DECISIONS.md)
- [UI_UX_REDESIGN_PREVIEW.html](UI_UX_REDESIGN_PREVIEW.html) (Self-contained dark-mode Telegram visual preview)
