# Kayi Arena — UI/UX Refinement Owner Decisions

Please review the mockups in the companion `.md` files and [UI_UX_REDESIGN_PREVIEW.html](UI_UX_REDESIGN_PREVIEW.html), then mark your selections below before implementation begins.

---

## Decision 1: Character Archive (`/list`) Layout
- [ ] **Option A (Recommended):** Compact Rarity-Tiered Catalogue (`25` chars/page, `<blockquote>`, subtle `· Rarity` only in `All Characters`, `01`–`25` text rows, no numbered buttons)
- [ ] **Option B:** Dual-Column Monospace Directory (`32–40` chars/page in `<pre>`, higher mobile wrap risk)
- [ ] **Option C:** Tier-Grouped Editorial Index (inline `·`-separated blocks grouped by rarity)
- **Sorting Menu:** Confirm 4 options (`Name: A–Z`, `Name: Z–A`, `Rarity: Low → High`, `Rarity: High → Low`) with green (`STYLE_SUCCESS`) active highlight? **[ Yes / Modify ]**

## Decision 2: Command Menu & Search (`/search`, `/info`)
- [ ] **Command Menu Entry (Recommended):** Show `/info` in the Telegram command menu (`Search or view a character profile`) and keep `/search` as a full alias.
- [ ] **Alternative:** Keep `/search` in the Telegram command menu and add `/info` as an alias.
- **Character Info Design:**
  - [ ] **Option 1 (Recommended):** Capability-first `<blockquote>` profile (`◆` ability bullets + subtle version footer) + numbered match picker for multi-match/fuzzy results.
  - [ ] **Option 2:** Divider-based inline summary card (legacy UI 2.0 style).
  - [ ] **Option 3:** Command-only multi-match list (no tap buttons).

## Decision 3: Match History Redesign
- [ ] **Option A+B Hybrid (Recommended):** `📅 Date` `<blockquote>` grouping, 2-line entries with `🟢`/`🔴`/`🟡` outcome indicators, `▸ vs <Opponent> · <Time>`, `⚖️ Tiebreaker`, and `🏳️ Forfeit`.
- [ ] **Option B (Divided Timeline):** `──────── ✦ ────────` date dividers + `<code>TIEBREAKER</code>` / `<code>FORFEIT</code>` pills.
- [ ] **Option C (Ultra-Dense):** 1-line rows (`8` matches/page, higher mobile wrap risk).

## Decision 4: Battle Breakdown Redesign
- [ ] **Option A (Recommended):** Two-Lens Strategic Digest (`Page 1/2`: Match Pulse, Decisive Advantages, Razor-Thin Contests, Concessions & Takeaways; `Page 2/2`: Capability-Backed 7-Role Ledger).
- [ ] **Option B:** Single-Page Perspective Coach Report (`✅ Strengths`, `⚠️ Concessions`, `🧭 Next-Draft Focus`).
- [ ] **Option C:** Margin-Clustered Tactical Matrix (`Page 1/2`: Dominant & Clear; `Page 2/2`: Close & Draws).

## Decision 5: Content Preparation Gate
- [ ] Approve curating/cleaning `data/audit/public_character_info_candidates.json` into concise, ability-focused bullets (removing truncated lines and evaluation-rationale phrasing) prior to enabling approved capability text in `/info` and Battle Breakdown Page 2.
