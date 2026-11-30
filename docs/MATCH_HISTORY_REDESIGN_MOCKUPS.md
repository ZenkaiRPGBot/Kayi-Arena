# Match History (`/history` & Profile → History) — Redesign Mockups

**Status:** Design Exploration (Unapproved Candidate Proposals)  
**Scope:** Date Grouping, Universe Placement, Opponent Placement, Outcome & Score Badges, Tiebreaker & Forfeit Indicators, Typography, Pagination & Filters  
**Current Implementation Reference:** `app/telegram/texts.py` (`render_profile_history`), `app/telegram/keyboards.py` (`build_profile_history_keyboard`)

---

## 1. Critique of Current Implementation

Currently (`render_profile_history`), each match spans **4–5 stacked lines** (`01 · 🍥 𝐍𝐀𝐑𝐔𝐓𝐎` / `𝗩𝗶𝗰𝘁𝗼𝗿𝘆 〔4 — 3〕` / `ᴏᴘᴘᴏɴᴇɴᴛ : Obito` / `𝟶𝟻:𝟺𝟽 ᴀᴍ`), resulting in:
1. **Vertical bloat:** 5 matches take 25+ lines, pushing filters and buttons off mobile screens.
2. **Weak scanability:** `Victory` / `Defeat` / `Draw` all look the same at a glance (no color-coded indicator like `🟢` / `🔴` / `🟡` or clean visual anchor).
3. **Inconsistent typography:** Mixes bold serif (`𝐍𝐀𝐑𝐔𝐓𝐎`), bold sans (`𝗩𝗶𝗰𝘁𝗼𝗿𝘆`), small caps (`ᴏᴘᴘᴏɴᴇɴᴛ`), and monospace digits (`𝟶𝟻:𝟺𝟽 ᴀᴍ`).
4. **Quiet tiebreaker/forfeit badges:** Forfeit matches have no clear `🏳️ Forfeit` tag in the list row; tiebreakers sit at the end of the timestamp line.

All three alternatives below **preserve**:
- Linked player names (`<a href="tg://user?id=...">Name</a>`)
- IST timestamps
- Default numbered match-selection buttons (`01`–`05`)
- Green current-page indicator (`STYLE_SUCCESS`)
- Mode (`Ranked` / `Friendly`) and Universe filters

---

## 2. Three Design Alternatives

### Option A: Compact 2-Line Ledger with Date Blockquotes — ★ RECOMMENDED

Groups each day's matches inside a clean Telegram `<blockquote>` (or under a crisp date header) with **2 tight lines per match**:
- Line 1: `01.` + Outcome Icon (`🟢` / `🔴` / `🟡`) + **Outcome** + `〔W — L〕` + `[Universe]` + optional `⚖️ Tiebreaker` / `🏳️ Forfeit`
- Line 2: `vs <linked opponent> · 11:30 AM IST`

#### Telegram Message Mockup
```html
📜 <b>𝐁𝐀𝐓𝐓𝐋𝐄 𝐇𝐈𝐒𝐓𝐎𝐑𝐘</b>
<a href="tg://user?id=101">Alex</a> · <b>Ranked</b> · All Universes

<blockquote><b>📅 30 Nov 2026</b>

<b>01.</b> 🟢 <b>Victory</b> 〔4 — 3〕 · 🍥 Naruto
     vs <a href="tg://user?id=202">Kiyomi</a> · <i>11:30 AM</i>

<b>02.</b> 🔴 <b>Defeat</b> 〔3 — 4〕 · 🏴‍☠️ One Piece · <i>⚖️ Tiebreaker</i>
     vs <a href="tg://user?id=303">Obito</a> · <i>09:15 AM</i>

<b>03.</b> 🟢 <b>Victory</b> · 🍥 Naruto · <i>🏳️ Forfeit</i>
     vs <a href="tg://user?id=404">Zoro</a> · <i>08:02 AM</i></blockquote>

<blockquote><b>📅 29 Nov 2026</b>

<b>04.</b> 🟡 <b>Draw</b> 〔3 — 3〕 · 🍥 Naruto
     vs <a href="tg://user?id=202">Kiyomi</a> · <i>10:44 PM</i>

<b>05.</b> 🔴 <b>Defeat</b> 〔2 — 5〕 · 🍥 Naruto
     vs <a href="tg://user?id=505">Itachi</a> · <i>07:19 PM</i></blockquote>

<i>Tap a match number below to inspect full details.</i>
```
*(Year is shown in the date header when matches span multiple years or a prior year; `IST` is noted once in the subtitle or on the timestamp.)*

#### Button Layout & Colors
- Row 1 (Match Selection — default): `[ 01 ]` `[ 02 ]` `[ 03 ]` `[ 04 ]` `[ 05 ]`
- Row 2 (Pagination): `[ ‹ ]` (default) | `[ 1 / 4 ]` (**green** `success`) | `[ › ]` (default)
- Row 3 (Mode & Universe Filters): `[ Ranked ]` (**blue** `primary` when active) | `[ Friendly ]` (default / **blue** when active) | `[ 🍥 Naruto ]` (default)
- Row 4 (Navigation): `[ « Back ]` (default) | `[ ✕ Close ]` (**red** `danger`)

#### Pros, Cons & Telegram Compatibility
- **Pros:** Instant visual scanning (`🟢` vs `🔴` vs `🟡` on the left); **40% shorter vertically** than current V3; clear `⚖️ Tiebreaker` and `🏳️ Forfeit` badges; `<blockquote>` cleanly separates days.
- **Cons:** 5-space indent on line 2 renders cleanly in Telegram proportional font, though slightly less rigid than `▸ vs ...` (using `▸ vs ...` avoids relying on leading spaces, which Telegram sometimes trims—**use `▸ vs ...` in final implementation!**).

---

### Option B: Match-Card Timeline (Divided Rows, High Clarity)

Keeps `──────── ✦ ────────` separators between dates and formats each match as a crisp 2-line entry with `▸` sub-line (zero reliance on leading spaces) and `〔W–L〕` right after the outcome.

#### Telegram Message Mockup
```html
📜 <b>𝐁𝐀𝐓𝐓𝐋𝐄 𝐇𝐈𝐒𝐓𝐎𝐑𝐘</b>
<a href="tg://user?id=101">Alex</a> · ʀᴀɴᴋᴇᴅ · ᴀʟʟ ᴜɴɪᴠᴇʀsᴇs

──────── ✦ ────────

<b>30 November</b>

<b>01</b> · 🍥 Naruto · <b>Victory</b> 〔4 — 3〕
▸ vs <a href="tg://user?id=202">Kiyomi</a> · 11:30 AM IST

<b>02</b> · 🏴‍☠️ One Piece · <b>Defeat</b> 〔3 — 4〕 · <code>TIEBREAKER</code>
▸ vs <a href="tg://user?id=303">Obito</a> · 09:15 AM IST

<b>03</b> · 🍥 Naruto · <b>Victory</b> · <code>FORFEIT</code>
▸ vs <a href="tg://user?id=404">Zoro</a> · 08:02 AM IST

──────── ✦ ────────

<b>29 November</b>

<b>04</b> · 🍥 Naruto · <b>Draw</b> 〔3 — 3〕
▸ vs <a href="tg://user?id=202">Kiyomi</a> · 10:44 PM IST
```

#### Button Layout & Colors
- Identical to Option A (`01`–`05` default, green page pill, blue active mode, universe filter, Back + red Close).

#### Pros, Cons & Telegram Compatibility
- **Pros:** `<code>TIEBREAKER</code>` and `<code>FORFEIT</code>` pills stand out immediately; `▸` sub-line is 100% immune to Telegram whitespace collapsing.
- **Cons:** Slightly less color contrast between wins and losses compared to Option A's `🟢` / `🔴` / `🟡` indicators.

---

### Option C: Ultra-Dense Single-Row Summary (Up to 8 Matches / Page)

Compresses each match onto **1 dense line** so players can see 8 matches per page without scrolling.

#### Telegram Message Mockup
```html
📜 <b>𝐁𝐀𝐓𝐓𝐋𝐄 𝐇𝐈𝐒𝐓𝐎𝐑𝐘</b> · <a href="tg://user?id=101">Alex</a>
<b>Ranked</b> · All Universes · <i>IST</i>

<b>30 Nov</b>
<b>01</b> 🟢 <b>4–3</b> 🍥 vs <a href="tg://user?id=202">Kiyomi</a> · 11:30a
<b>02</b> 🔴 <b>3–4</b> 🏴‍☠️ vs <a href="tg://user?id=303">Obito</a> · 09:15a ⚖️
<b>03</b> 🟢 <b>FF</b> 🍥 vs <a href="tg://user?id=404">Zoro</a> · 08:02a

<b>29 Nov</b>
<b>04</b> 🟡 <b>3–3</b> 🍥 vs <a href="tg://user?id=202">Kiyomi</a> · 10:44p
<b>05</b> 🔴 <b>2–5</b> 🍥 vs <a href="tg://user?id=505">Itachi</a> · 07:19p
```

#### Button Layout & Colors
- Row 1–2: `[ 01 ] [ 02 ] [ 03 ] [ 04 ]` / `[ 05 ] [ 06 ] [ 07 ] [ 08 ]` (default)
- Row 3: `[ ‹ ]` | `[ 1 / 3 ]` (**green** `success`) | `[ › ]`
- Row 4: `[ Ranked ]` (**blue**) | `[ Friendly ]` | `[ 🌐 Universe ]`
- Row 5: `[ « Back ]` | `[ ✕ Close ]` (**red**)

#### Pros, Cons & Telegram Compatibility
- **Pros:** Maximum density (8 matches/page).
- **Cons:** Long opponent names (`15+` chars) cause 1-line entries to wrap mid-timestamp on narrow mobile screens, making rows look ragged; `FF` and `⚖️` are cryptic to new players.

---

## 3. Recommendation

**Option A (with `▸` sub-line from Option B)** is the strongest design:
- Keeps 5 matches/page cleanly readable on both desktop and mobile without awkward line wraps.
- Uses `🟢` / `🔴` / `🟡` for instant outcome recognition.
- Groups dates inside `<blockquote>` with `📅 30 Nov 2026`.
- Clearly surfaces `⚖️ Tiebreaker` and `🏳️ Forfeit` without clutter.
- Preserves linked opponent mentions, IST timestamps, default `01`–`05` buttons, green page badge, and mode/universe filters.
