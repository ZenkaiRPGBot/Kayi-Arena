# Character Archive (`/list`) & Character Search (`/search`, `/info`) — Redesign Mockups

**Status:** Design Exploration (Unapproved Candidate Proposals)  
**Scope:** `/list` Character Archive, Dedicated Sorting Menu, `/search` & `/info` Aliases, Multi-Match, Fuzzy Spelling Suggestions, Capability-Focused Character Info, No-Result Responses  
**Current Implementation Reference:** `app/telegram/texts.py` (`render_archive_*`), `app/telegram/keyboards.py` (`build_archive_*`), `app/database/search.py` (`search_characters_offline`)

---

## 1. Critique of Current Implementation

1. **Low Information Density (`/list`):** Currently displays only **10 characters per page**, wastes 2 full button rows on `01`–`10` selection buttons, and prepends rarity emojis (`⚪ 🟢 🔵 🟣 🟡`) to every row—creating visual clutter and forcing 24 pages just to browse Naruto (`236` characters).
2. **Cycling Sort Button:** Clicking `↕ Sort: A–Z` blindly cycles `A–Z → Z–A → Rarity`, with no `Rarity: Low to High` vs `High to Low` distinction and no visual menu.
3. **Bio/Era-Heavy Character Profiles:** `data/audit/public_character_info_candidates.json` currently reuses arc-summary sentences for `overview` and `draft_description` (and has mid-word truncation in some extracted `abilities`), rather than concise demonstrated abilities and combat capabilities.
4. **Single Command Entry:** Only `/search` is registered; players naturally try `/info <name>` as well.

---

## 2. `/list` Character Archive — Three Design Alternatives

All three alternatives:
- **Remove numbered `01`–`N` character buttons** (zero selection clutter).
- **Remove rarity emojis from individual character rows** (rarity is shown by collection header/tier grouping instead).
- **Direct players to `/search <name>` or `/info <name>`** for full character profiles.
- **Open a Dedicated Sorting Menu** when clicking `↕ Sort`.
- **Stay safely under Telegram's `4096`-character limit.**

---

### Option A: Compact Rarity-Tiered Catalogue (25 Characters / Page) — ★ RECOMMENDED

Groups characters on the page cleanly or lists them in tight numbered rows (`01`–`25`) with a subtle rarity tag only when viewing `All Characters`, using `blockquote` for the `/search` / `/info` hint and a crisp `25`-per-page cadence (reducing Naruto from 24 pages to **10 pages**).

#### Telegram Message Mockup (`All Characters`, Page 1/10, Sorted `A–Z`)
```html
🍥 <b>𝐍𝐀𝐑𝐔𝐓𝐎 𝐀𝐑𝐂𝐇𝐈𝐕𝐄</b>
ᴀʟʟ ᴄʜᴀʀᴀᴄᴛᴇʀs · 236 ᴛᴏᴛᴀʟ · sᴏʀᴛ: ᴀ–ᴢ

<blockquote><b>01.</b> Abumi Zaku · <i>Common</i>
<b>02.</b> Akamaru · <i>Common</i>
<b>03.</b> Akimichi Choji · <i>Uncommon</i>
<b>04.</b> Akimichi Choza · <i>Uncommon</i>
<b>05.</b> Ao · <i>Uncommon</i>
<b>06.</b> Asuma Sarutobi · <i>Rare</i>
<b>07.</b> Baki · <i>Common</i>
<b>08.</b> Chiriku · <i>Uncommon</i>
<b>09.</b> Chiyo · <i>Rare</i>
<b>10.</b> Dan Kato · <i>Uncommon</i>
<b>11.</b> Danzo Shimura · <i>Rare</i>
<b>12.</b> Darui · <i>Rare</i>
<b>13.</b> Deidara · <i>Rare</i>
<b>14.</b> Dodai · <i>Uncommon</i>
<b>15.</b> Dosu Kinuta · <i>Common</i>
<b>16.</b> Ebisu · <i>Common</i>
<b>17.</b> Fu · <i>Rare</i>
<b>18.</b> Fugaku Uchiha · <i>Rare</i>
<b>19.</b> Gaara · <i>Epic</i>
<b>20.</b> Ginkaku · <i>Rare</i>
<b>21.</b> Guy (Might Guy) · <i>Epic</i>
<b>22.</b> Haku · <i>Uncommon</i>
<b>23.</b> Han · <i>Rare</i>
<b>24.</b> Hanabi Hyuga · <i>Common</i>
<b>25.</b> Hashirama Senju · <i>Legendary</i></blockquote>

🔍 <i>Use <code>/info &lt;name&gt;</code> or <code>/search &lt;name&gt;</code> to inspect any character.</i>
```
*(In a rarity-filtered collection like `Rare`, the `· Rare` suffix is omitted from every row, leaving pure `01. Asuma Sarutobi` lines—allowing up to **30–35 characters per page**!)*

#### Button Layout & Colors
- Row 1 (Pagination): `[ ‹ ]` (default) | `[ 1 / 10 ]` (**green** `success`) | `[ › ]` (default)
- Row 2 (Controls): `[ ↕ Sort: A–Z ]` (**blue** `primary`) | `[ 🎯 Filter: All ]` (default)
- Row 3 (Navigation): `[ « Universes ]` (default) | `[ ✕ Close ]` (**red** `danger`)

*(Note: Clicking `[ 🎯 Filter: ... ]` can either return to the Universe Rarity menu or open inline rarity chips, preserving current sort!)*

#### Pros, Cons & Telegram Compatibility
- **Pros:** 2.5×–3.5× higher density than current `/list` (~1,150 chars/page, well below `4096`); zero emoji clutter; `<blockquote>` creates a clean visual container; zero numbered button rows.
- **Cons:** When viewing `All Characters`, repeating `· Common` uses ~10 chars per line (still only ~1,150 chars for 25 rows).

---

### Option B: Dual-Column Monospace Directory (36 Characters / Page)

Uses Telegram `<pre>` / monospace formatting to pack **36 characters per page** in clean numbered columns, maximizing characters per page.

#### Telegram Message Mockup
```html
🍥 <b>𝐍𝐀𝐑𝐔𝐓𝐎 𝐀𝐑𝐂𝐇𝐈𝐕𝐄</b>
ʀᴀʀᴇ ᴄᴏʟʟᴇᴄᴛɪᴏɴ · 32 ᴄʜᴀʀᴀᴄᴛᴇʀs · ᴀ–ᴢ

<pre>01. Asuma Sarutobi     17. Kimimaro
02. Chiyo              18. Kinkaku
03. Danzo Shimura      19. Kisame Hoshigaki
04. Darui              20. Konan
05. Deidara            21. Kurotsuchi
06. Fu                 22. Mei Terumi
07. Fugaku Uchiha      23. Mifune
08. Ginkaku            24. Mu
09. Han                25. Onoki
10. Hidan              26. Rasa
11. Hiruzen Sarutobi   27. Roshi
12. Hizashi Hyuga      28. Sasori
13. Jirobo             29. Shisui Uchiha
14. Jugo               30. Tsunade
15. Kakuzu             31. Utakata
16. Kankuro            32. Yamato</pre>

🔍 <i>Inspect abilities: <code>/info &lt;name&gt;</code></i>
```

#### Button Layout & Colors
- Row 1: `[ ‹ ]` (default) | `[ 1 / 1 ]` (**green** `success`) | `[ › ]` (default)
- Row 2: `[ ↕ Sort ]` (**blue** `primary`) | `[ 🎯 Rarity ]` (default)
- Row 3: `[ « Universes ]` (default) | `[ ✕ Close ]` (**red** `danger`)

#### Pros, Cons & Telegram Compatibility
- **Pros:** Fits 32–40 characters on a single screen with zero scrolling on desktop.
- **Cons:** **Mobile Telegram risk** — `<pre>` two-column lines (~42–48 chars wide) wrap awkwardly on narrow Android/iOS screens (~34–38 chars wide in `<pre>`), breaking column alignment for longer names like `Fourth Raikage (A)`.

---

### Option C: Tier-Grouped Editorial Index (20–30 Characters / Page)

Omits per-row rarity labels even in `All Characters` by grouping the page into clean mini-headers (e.g. when sorted by Rarity) or clean numbered blocks of 10 (`01–10`, `11–20`, `21–30`) with zero dividers inside the list.

#### Telegram Message Mockup (Sorted `Rarity: High → Low`)
```html
🍥 <b>𝐍𝐀𝐑𝐔𝐓𝐎 𝐀𝐑𝐂𝐇𝐈𝐕𝐄</b>
ᴀʟʟ ᴄʜᴀʀᴀᴄᴛᴇʀs · 236 ᴛᴏᴛᴀʟ · ʀᴀʀɪᴛʏ: ʜɪɢʜ → ʟᴏᴡ

<b>ʟᴇɢᴇɴᴅᴀʀʏ</b>
01. Hashirama Senju  ·  02. Kaguya Otsutsuki  ·  03. Madara Uchiha
04. Minato Namikaze  ·  05. Naruto Uzumaki  ·  06. Obito Uchiha
07. Sasuke Uchiha

<b>ᴇᴘɪᴄ</b>
08. Gaara  ·  09. Itachi Uchiha  ·  10. Kakashi Hatake
11. Killer B  ·  12. Might Guy  ·  13. Nagato  ·  14. Tobirama Senju

<b>ʀᴀʀᴇ</b>
15. Asuma Sarutobi  ·  16. Chiyo  ·  17. Danzo Shimura
18. Darui  ·  19. Deidara  ·  20. Fu  ·  21. Fugaku Uchiha
22. Ginkaku  ·  23. Han  ·  24. Hidan  ·  25. Hiruzen Sarutobi

──────── ✦ ────────
🔍 <i>Details: <code>/info &lt;name&gt;</code> or <code>/search &lt;name&gt;</code></i>
```

#### Button Layout & Colors
- Same clean 3-row layout as Option A (`Pagination` with green page badge, `↕ Sort` blue + `Filter`, `« Universes` + `✕ Close` red).

#### Pros, Cons & Telegram Compatibility
- **Pros:** Very compact inline flow (`25–30` per page) and looks great when sorted by Rarity.
- **Cons:** Inline `·` wrapping is slightly harder to scan vertically than 1-character-per-line when sorted `A–Z`.

---

### Dedicated Sorting Menu (Shared Across Options)

Clicking `[ ↕ Sort: ... ]` replaces the collection view in-place with a dedicated Sorting Menu (preserving `universe_id`, `rarity_filter`, and resetting `page = 0` only when sort changes):

```html
↕ <b>𝐒𝐎𝐑𝐓 𝐂𝐎𝐋𝐋𝐄𝐂𝐓𝐈𝐎𝐍</b>
🍥 Naruto · All Characters

Select how characters should be ordered:

▸ Current: <b>Name: A–Z</b>
```

#### Button Layout & Colors
- Row 1: `[ ✓ Name: A–Z ]` (**green** `success` when active, default otherwise) | `[ Name: Z–A ]` (default / **green** when active)
- Row 2: `[ Rarity: Low → High ]` (default / **green** when active) | `[ Rarity: High → Low ]` (default / **green** when active)
- Row 3: `[ « Back to List ]` (default) | `[ ✕ Close ]` (**red** `danger`)

**Navigation Behavior:** Clicking any sort option immediately applies the sort, resets to page 1 (`page=0`), and returns directly to the Collection view with all universe/rarity filters preserved. Clicking `« Back to List` returns without changing sort or page.

---

## 3. Character Search (`/search`) & `/info` Alias — Design Alternatives

### Command Menu Recommendation
- Register **`/info`** in `PUBLIC_BOT_COMMANDS` and `GROUP_BOT_COMMANDS` (e.g., `info - Look up a character's abilities & lore`), OR keep **`/search`** as the primary menu entry and register `/info` as a full command handler alias.
- **Recommendation:** Register **`/info`** in the Telegram command menu (`Search or view a character profile`) and keep **`/search`** working identically as a hidden/supported alias (or keep `/search` in the menu and `/info` as alias — **prefer `/info` in the menu** because in `/list` we tell players `Use /info <name>`, which feels natural for inspecting a specific character, while `/search` still works for muscle memory!). Both route to the exact same `open_archive_search` handler.

---

### Search Results & Individual Character Info — Three Alternatives

#### Option 1: Capability-First Tactical Profile + Clean Match Picker — ★ RECOMMENDED

Focuses the character profile strictly on **demonstrated abilities, techniques, and combat capabilities**, with subtle secondary canonical version metadata and zero numerical ratings or recommended roles.

**1A. Single Exact / Unique Match (`/info Kakashi Hatake`):**
```html
⚡ <b>𝐊𝐀𝐊𝐀𝐒𝐇𝐈 𝐇𝐀𝐓𝐀𝐊𝐄</b>
🟣 Epic · 🍥 Naruto

<blockquote><b>ᴀʙɪʟɪᴛɪᴇs &amp; ᴄᴀᴘᴀʙɪʟɪᴛɪᴇs</b>

◆ Copies and counters techniques with Sharingan perception and Raikiri piercing strikes.

◆ Coordinates squad formations using Earth-style terrain control and summoned ninja hounds.

◆ Unleashes Kamui space-time warp for long-range interception and precision removal.</blockquote>

<i>Version: Fourth Shinobi World War Era</i>
```
*(No buttons needed if opened directly via `/info`, or `[ ✕ Close ]` red if desired; when navigated from a multi-match picker, `[ « Results ]` + `[ ✕ Close ]`.)*

**1B. Multiple Matching Characters (`/info Uchiha`):**
```html
🔍 <b>𝐒𝐄𝐀𝐑𝐂𝐇 𝐑𝐄𝐒𝐔𝐋𝐓𝐒</b>
Query: <b>Uchiha</b> · 6 matches

<blockquote><b>01.</b> Fugaku Uchiha · <i>Rare</i> · 🍥 Naruto
<b>02.</b> Itachi Uchiha · <i>Epic</i> · 🍥 Naruto
<b>03.</b> Madara Uchiha · <i>Legendary</i> · 🍥 Naruto
<b>04.</b> Obito Uchiha · <i>Legendary</i> · 🍥 Naruto
<b>05.</b> Sasuke Uchiha · <i>Legendary</i> · 🍥 Naruto
<b>06.</b> Shisui Uchiha · <i>Rare</i> · 🍥 Naruto</blockquote>

<i>Select a number below or refine with <code>/info &lt;full name&gt;</code>.</i>
```
- Buttons: `[ 01 ] [ 02 ] [ 03 ] [ 04 ] [ 05 ]` / `[ 06 ]` / `[ ✕ Close ]` (**red** `danger`)

**1C. Fuzzy Spelling Correction (`/info kakshi` or `/info zorro`):**
- If top fuzzy match has strong confidence (e.g., distance ≤ 2 or high similarity) and is unique:
  Show a clean banner at top of the profile:
  `🔍 <i>Closest match for "kakshi":</i>` followed by the full **Kakashi Hatake** profile!
- If multiple close fuzzy suggestions exist (e.g., `/info saske` or `/info narut`):
  ```html
  🔍 <b>𝐃𝐈𝐃 𝐘𝐎𝐔 𝐌𝐄𝐀𝐍?</b>
  No exact match for <b>saske</b>. Closest matches:

  <blockquote><b>01.</b> Sasuke Uchiha · 🍥 Naruto
  <b>02.</b> Asuma Sarutobi · 🍥 Naruto</blockquote>

  <i>Tap a match below or try <code>/info &lt;name&gt;</code>.</i>
  ```
  - Buttons: `[ 01 ] [ 02 ]` / `[ ✕ Close ]` (**red** `danger`)

**1D. No-Result Response (`/info goku` when DB is unreleased):**
```html
🔍 <b>𝐍𝐎 𝐌𝐀𝐓𝐂𝐇 𝐅𝐎𝐔𝐍𝐃</b>
Query: <b>goku</b>

No published character matched that name or alias.

<i>Tips: Try a surname (e.g. <code>Uchiha</code>), a known title, or browse <code>/list</code>.</i>
```

---

#### Option 2: Compact Inline Summary Card (No Blockquote)
Uses `──────── ✦ ────────` dividers with `✨ ᴄᴀᴘᴀʙɪʟɪᴛɪᴇs` and `▸` bullets. Clean, matches legacy UI 2.0, but visually slightly less distinct from Match History and Arena Results than `<blockquote>`.

#### Option 3: Multi-Match Command-Only List (Zero Buttons)
Lists matches with copyable `<code>/info Sasuke Uchiha</code>` commands instead of numbered tap buttons. Avoids session state entirely, **but** requires users to copy-paste or re-type on mobile—worse UX than tap buttons for 2–10 search matches.

---

## 4. Content Preparation Requirements

Audit of `data/audit/public_character_info_candidates.json`:
- **Naruto (`236` total):** `192` have `has_reusable_content: true`, `44` have `needs_additional_research: true`; all `236` currently have `verification_status: "unverified"`, `approved: false`.
- **One Piece (`178` audited):** `178` have `has_reusable_content: true`; all `178` have `verification_status: "unverified"`, `approved: false`.
- **Quality gaps to fix before publishing capability profiles:**
  1. Many `abilities[]` entries currently contain raw evaluation rationale fragments (e.g., `"no formal command role is established in the war arc"` or mid-word truncation `"and rec"` in `Naruto Uzumaki`)—must be rewritten into clean, player-facing **ability & combat capability** bullets.
  2. Never expose internal role-evaluation phrasing (`"command role"`, `"no formal..."`, numerical scores, or fits).
  3. Characters lacking approved capability text must show a clean, honest fallback: `Canonical combat profile is currently being catalogued.` (keeping artwork + rarity + universe + subtle version).
