# Battle Breakdown — Redesign Mockups

**Status:** Design Exploration (Unapproved Candidate Proposals)  
**Scope:** Post-Match Strategic Analysis (replacing repetitive Arena Results mirror)  
**Current Implementation Reference:** `app/telegram/texts.py` (`render_detailed_result_page`), `app/telegram/disclosure.py` (`build_dynamic_role_explanation`, `classify_victory_margin`)

---

## 1. Critique of Current Implementation

Currently, `render_detailed_result_page` shows 3 roles per page with:
- `🔵 C1 — C2 🔴`
- `Winner · Margin`
- One generic sentence (`"C1 held a decisive role advantage over C2 in Attacker."`)

**Why it feels like a formality:**
1. It repeats the exact role list and margin labels already shown on the main **Arena Results** screen.
2. It gives **zero big-picture synthesis** (which roles decided the match, where the closest razor-thin contests were, where a team conceded a dominant mismatch, or what capability profile won).
3. It lacks actionable **post-match takeaways** for future drafts.

**Strict Guardrails (Non-Negotiable):**
- **No fabricated explanations** (never invent lore matchups or claim to know why a player picked a slot).
- **No hidden ratings** (never expose `Power`, `Role Fit`, individual role scores, or `/700` totals on normal matches; tiebreaker `/700` remains only when `wins_p1 == wins_p2`).
- **Deterministic templates + reusable canonical capabilities** only.

---

## 2. Three Design Alternatives

### Option A: Two-Lens Strategic Digest (Page 1: Match Analysis, Page 2: Role Insights) — ★ RECOMMENDED

Instead of repeating Arena Results across 3 fragmented pages (`1/3`, `2/3`, `3/3`), **Page 1** delivers a **Strategic Match Analysis** (Team Posture, Turning Points, Closest Contests, Decisive Advantages, Concessions, and Next-Match Takeaways), while **Page 2** delivers **Capability-Backed Role Insights** (grouping or listing the 7 roles with concise canonical capability notes).

#### Telegram Message Mockup — Page 1/2 (`Strategic Analysis`)
```html
📊 <b>𝐁𝐀𝐓𝐓𝐋𝐄 𝐁𝐑𝐄𝐀𝐊𝐃𝐎𝐖𝐍</b>
🍥 Naruto · Ranked · 🔵 Alex 〔4〕 — 〔3〕 🔴 Kiyomi

<blockquote><b>⚡ ᴍᴀᴛᴄʜ ᴘᴜʟsᴇ</b>
<b>Outcome:</b> Alex edged out Kiyomi in a <b>4–3</b> contest decided by narrow role margins.
<b>Spread:</b> 2 Dominant · 2 Clear · 3 Close</blockquote>

<b>🔥 ᴅᴇᴄɪsɪᴠᴇ ᴀᴅᴠᴀɴᴛᴀɢᴇs</b>
◆ <b>Captain (Alex):</b> Hashirama Senju overpowered Zabuza Momochi with a <i>Dominant Victory</i>—anchoring the command slot.
◆ <b>Healer (Alex):</b> Tsunade outclassed Karin (<i>Clear Victory</i>), locking down sustain.

<b>⚖️ ʀᴀᴢᴏʀ-ᴛʜɪɴ ᴄᴏɴᴛᴇsᴛs</b>
◆ <b>Assassin (Alex):</b> Minato Namikaze edged out Shisui Uchiha in a <i>Close Victory</i>—the swing role that sealed the 4–3 win.
◆ <b>Strategist (Kiyomi):</b> Shikamaru Nara narrowly took Strategist over Kakashi Hatake (<i>Close Victory</i>).

<b>🛡️ ᴄᴏɴᴄᴇssɪᴏɴs &amp; ʟᴇssᴏɴs</b>
◆ <b>Attacker &amp; Tank</b> went to Kiyomi (<i>Dominant</i> on Madara vs Kiba)—leaving high-impact frontline slots exposed after early skips.
◆ <b>Takeaway:</b> Securing 1 swing <i>Close Victory</i> (Assassin) offset two conceded frontline roles.
```

#### Telegram Message Mockup — Page 2/2 (`Capability & Role Ledger`)
```html
📊 <b>𝐁𝐀𝐓𝐓𝐋𝐄 𝐁𝐑𝐄𝐀𝐊𝐃𝐎𝐖𝐍</b>
🍥 Naruto · Ranked · ᴄᴀᴘᴀʙɪʟɪᴛʏ ʟᴇᴅɢᴇʀ

<blockquote><b>👑 Captain</b> · <b>Hashirama Senju</b> (Dominant)
<i>Overwhelms large-scale battlefields with Wood Style constructs, Sage healing, and command presence.</i>

<b>🧠 Strategist</b> · <b>Shikamaru Nara</b> (Close)
<i>Controls tempo through Shadow Possession traps and multi-step tactical contingencies.</i>

<b>⚔️ Attacker</b> · <b>Madara Uchiha</b> (Dominant)
<i>Applies relentless area pressure via Susanoo, Fire Style, and Rinnegan-era techniques.</i>

<b>🛡️ Tank</b> · <b>Gaara</b> (Clear)
<i>Absorbs sustained assaults with automated sand defenses and terrain-wide shielding.</i>

<b>🗡️ Assassin</b> · <b>Minato Namikaze</b> (Close)
<i>Strikes instantaneously using Flying Raijin teleportation seals and Rasengan precision.</i>

<b>✨ Support</b> · <b>Kushina Uzumaki</b> (Clear)
<i>Disrupts high-threat targets with Adamantine Sealing Chains and barrier support.</i>

<b>💚 Healer</b> · <b>Tsunade</b> (Clear)
<i>Sustains allies under heavy pressure via Creation Rebirth and Katsuyu medical network.</i></blockquote>
```
*(Note: When `public_info` is unapproved or missing for a character, the deterministic capability line cleanly falls back to margin-calibrated role impact without fabricating lore!)*

#### Button Layout & Colors
- Row 1 (View Switch / Pagination): `[ ‹ ]` (default) | `[ 1 / 2 ]` (**green** `success`) | `[ › ]` (default)
- Row 2 (Navigation): `[ « Back ]` (default) | `[ ✕ Close ]` (**red** `danger`)

*(For in-group Arena Results `dr` breakdown: `[ ‹ ]` | `[ 1 / 2 ]` green | `[ › ]`, and `[ « Results ]`!)*

#### Pros, Cons & Telegram Compatibility
- **Pros:** **Eliminates repetition** of Arena Results; Page 1 gives genuine strategic insight (turning points, swing roles, concessions, takeaways); reduces 3 pages to **2 purposeful pages**; stays ~1,400–1,800 chars per page (well under `4096`).
- **Cons:** Requires clean 1-line capability summaries in `public_character_info_candidates.json` for Page 2 to shine (though deterministic fallback handles unapproved characters cleanly).

---

### Option B: Perspective-Driven Coach Report (1 Comprehensive Page)

Presents the entire post-match analysis on a **single scrollable screen** tailored to the requesting player's perspective (or Player 1 / Player 2 in group chats), divided into `✅ Strengths`, `⚠️ Missed Opportunities`, and `🎯 Key Swing Roles`.

#### Telegram Message Mockup
```html
📊 <b>𝐏𝐎𝐒𝐓-𝐌𝐀𝐓𝐂𝐇 𝐑𝐄𝐏𝐎𝐑𝐓</b>
🍥 Naruto · Ranked · 🔵 Alex 〔4〕 — 〔3〕 🔴 Kiyomi

<blockquote><b>✅ ᴡʜᴇʀᴇ ᴛʜᴇ ᴍᴀᴛᴄʜ ᴡᴀs ᴡᴏɴ</b>
◆ <b>Dominant anchor:</b> Captain (Hashirama Senju)
◆ <b>Decisive margin:</b> Healer (Tsunade · Clear)
◆ <b>Clutch swing:</b> Assassin (Minato Namikaze · Close)</blockquote>

<blockquote><b>⚠️ ᴡʜᴇʀᴇ ᴘʀᴇssᴜʀᴇ ᴡᴀs ᴄᴏɴᴄᴇᴅᴇᴅ</b>
◆ <b>Attacker:</b> Kiba Inuzuka fell to Madara Uchiha (Dominant)
◆ <b>Tank:</b> Choji Akimichi fell to Gaara (Clear)</blockquote>

<blockquote><b>🧭 ɴᴇxᴛ-ᴅʀᴀꜰᴛ ꜰᴏᴄᴜs</b>
◆ <b>3 roles</b> finished within a <i>Close Victory</i> margin—small slot optimizations could flip similar series.
◆ Protecting <b>Attacker/Tank</b> against top-tier picks prevents early momentum deficits.</blockquote>
```

#### Button Layout & Colors
- `[ « Back to Results ]` (default) | `[ ✕ Close ]` (**red** `danger`)

#### Pros, Cons & Telegram Compatibility
- **Pros:** Zero pagination needed; fits in ~950 chars; super fast to read after a match.
- **Cons:** Doesn't show all 7 roles' canonical capability notes, and in a group chat (where both players view the same `Arena Results` board) a 1-player-perspective report feels biased unless phrased neutrally for both players.

---

### Option C: Margin-Clustered Tactical Matrix (2 Pages: Advantages vs Contested)

Splits the 7 roles strictly by **margin tier** rather than role order:
- **Page 1/2:** `Dominant & Clear Victories` (where each team imposed its will)
- **Page 2/2:** `Close Contests & Draws` (the razor-thin matchups that decided the series)

#### Telegram Message Mockup (Page 1/2)
```html
📊 <b>𝐁𝐀𝐓𝐓𝐋𝐄 𝐁𝐑𝐄𝐀𝐊𝐃𝐎𝐖𝐍</b>
🍥 Naruto · Ranked · ᴍᴀʀɢɪɴ ᴛɪᴇʀs

<b>💥 ᴅᴏᴍɪɴᴀɴᴛ &amp; ᴄʟᴇᴀʀ ᴀᴅᴠᴀɴᴛᴀɢᴇs (4 roles)</b>

👑 <b>Captain</b> · 🔵 <b>Hashirama Senju</b> vs Zabuza
▸ <i>Dominant Victory</i> — Command &amp; battlefield control

⚔️ <b>Attacker</b> · 🔴 <b>Madara Uchiha</b> vs Kiba
▸ <i>Dominant Victory</i> — Overwhelming area offense

💚 <b>Healer</b> · 🔵 <b>Tsunade</b> vs Karin
▸ <i>Clear Victory</i> — Superior sustain &amp; recovery

🛡️ <b>Tank</b> · 🔴 <b>Gaara</b> vs Choji
▸ <i>Clear Victory</i> — Automated perimeter defense
```

#### Button Layout & Colors
- Row 1: `[ ‹ ]` | `[ 1 / 2 ]` (**green** `success`) | `[ › ]`
- Row 2: `[ « Back ]` | `[ ✕ Close ]` (**red** `danger`)

#### Pros, Cons & Telegram Compatibility
- **Pros:** Immediately highlights *why* a 4–3 match felt lopsided or tight; easy to implement deterministically.
- **Cons:** Still feels closer to a re-sorted Arena Results list than Option A's strategic synthesis + takeaway.

---

## 3. Deterministic Insight Rules (Zero Fabrication)

To guarantee honesty in Option A:
1. **Dominant Anchor:** Any `DOMINANT` win (`margin >= 31`) is surfaced under `Decisive Advantages`.
2. **Swing Role:** Any `CLOSE` win (`1 <= margin <= 10`) in a `4–3` or `3–3` tiebreaker match is tagged as a `Razor-Thin Contest` / `Swing Role`.
3. **Concession Insight:** If a player loses a role by `DOMINANT` margin, note `"Conceded a Dominant mismatch in <Role>"`—never claiming *"Player X misclicked"* or *"Player X saved their skip for..."*.
4. **Tiebreaker Insight:** If `wins_p1 == wins_p2` and decided by combined score, explicitly note the **tiebreaker** (`"Role wins tied 3–3; decided by overall team strength across all 7 slots"`).
5. **Forfeit / Early Termination:** Keep honest fallback message (`Detailed strategic breakdown is unavailable for forfeited or early-terminated matches.`).
