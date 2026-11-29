# Kayi Arena — Strategic Gameplay 3.0 Technical Implementation Readiness

**Branch:** `research/strategic-gameplay-implementation-readiness` (from `main` at `c1e3929`)  
**Baselines Reused:** Strategic Gameplay Final Validation (`08cd702`), One Piece Evaluation Audit (`162c4c9`), One Piece Staging Validation (`22299b3`), Competitive Ranking Research Lab (`064405d`), Canonical Information Foundation (`24f4d69`).  
**Status:** Technical readiness & architecture plan only — **no disclosure policy activated, no gameplay rules or ratings modified**.

---

## 1. Concise Owner Implementation Decision Brief

| Decision | Options | Technical Readiness & Recommendation |
|---|---|---|
| **1. Post-Match Disclosure Policy** | `Outcomes-Only` vs `Structure + Canon` vs `Legacy Full Numeric` | Current code exposes `Power / Fit / Score` on 5 player surfaces. Keep immutable DB records unchanged; switch `texts.py` / `gameplay_logs.py` to versioned renderer projections (`DISC-1.0`). Note: per `08cd702`, even outcomes-only allows gradual Bayesian narrowing (`17.450` surviving hypotheses at `N=1` vs `1.675` for full numeric), and `data/naruto_*.json` is in git history—never promise perfect secrecy. |
| **2. Player Statistics Migration** | Keep `avg_team_score/700` vs **Role Win/Loss/Draw Counts** | `HistoricalMatchRecord` already stores all 7 `RoleMatchup` outcomes; replacing `avg_team_score/700` and `highest_team_score/700` in `render_profile_statistics` with per-role W/L/D requires zero schema changes to `match_history`. |
| **3. Character Archive 2.0 Descriptions** | Rarity-only vs **Approved Canonical Descriptions** | `PUBLIC_CHARACTER_ALLOWLIST` in `app/database/browser.py` already includes `"description"`. `178/178` One Piece (`b6e4493a`) and `62` Naruto Batch 005 records have unattached rating-free research ready for normalization (`NORM-EVIDENCE-1.0`). |
| **4. Handbook & Role Education** | Keep minimal vs **Rules & Scarcity Guide** | Can ship **immediately** with zero per-character content: explains 7-role majority + combined-score tiebreaker, `SCORE-1.0` role weighting, `RARITY-0.2` draw odds & tier renormalization, 2-skip economics (`+14.5 pp` OP / `+19.87 pp` Naruto EV edge), and Healer scarcity (`94.4%` OP / `90.7%` Naruto `fit=0`). |

---

## 2. Historical Information Preservation & Public Projections

- **Storage vs. Presentation:** `HistoricalMatchRecord` (`app/persistence/models.py`) stores immutable `dataset_version`, `scoring_version`, `resolution_version`, `MatchResolutionSuccess` (`power`, `fit`, `score`, `total_player_1/2`), and `outcome`. **Never rewrite historical DB rows.**
- **Policy-Specific Rendering:** Add a lightweight `DisclosurePolicy` enum (`LEGACY_FULL`, `OUTCOMES_ONLY`, `STRUCTURE_AND_CANON`) passed into `render_match_results`, `render_detailed_result_page`, `render_historical_match_details`, `render_historical_battle_breakdown`, `render_profile_statistics`, and `ArenaLogEmitter`. Matches played before a cutoff can optionally render under `LEGACY_FULL` (since those players already saw those numbers) or uniformly under the new policy.
- **Simple Public View Models:** No generic rule-engine framework is needed—explicit projection functions on `HistoricalMatchRecord` / `CharacterEntry` suffice.

---

## 3. Profile & Statistics Migration (Replacing `/700` Team Scores)

- **Authorization Preserved:** Self-only profile & history with `bot_owner` exception; **group administrators never inherit owner privileges**.
- **Replacement Candidates:** Per-role victories / defeats / draws across the 7 roles, favorite/most-played roles, and winrate by universe/mode (`Ranked` vs `Friendly`). Computed cleanly from `HistoricalMatchRecord.outcome.resolution.matchups` alongside future Glicko-1 (`RATE-1.0`) global/universe ratings (`064405d`).

---

## 4. Source-Grounded Handbook & Role Education Inventory (Zero Rating Exposure)

1. **Exact Rules:** 7 roles (`Captain, Strategist, Attacker, Tank, Assassin, Support, Healer`); best-of-7 role wins, broken by combined team score, then draw; 2 skips per player; rarity-weighted random draws without replacement within a match (tier renormalization when a tier empties).
2. **Strategic Principles (No Character Ratings):** Role-weighted scoring (`SCORE-1.0` rewards matching specialist roles), opportunity cost of early skips, and **Healer scarcity** (empirically `94.38%` `fit=0` in audited One Piece `22299b3` and `90.68%` `fit=0` in Naruto Dataset C), making rare Healer draws and strategic concessions high-leverage.

---

## 5. Prioritized Implementation Assignments (Post-Owner Approval)

| Priority | Assignment | Dependencies | Acceptance Criteria |
|---|---|---|---|
| **P0** | Implement `DisclosurePolicy` projection switch on `texts.py` & `gameplay_logs.py` | Owner selects disclosure policy | Zero `Power`/`Fit`/`Score` in player-facing outputs under non-legacy policy; `pytest` disclosure tests pass. |
| **P1** | Replace `/700` stats in `render_profile_statistics` with role W/L/D summary | P0 + Owner stats choice | Works on existing `HistoricalMatchRecord` history; preserves self-only + owner auth. |
| **P1** | Publish Rules & Role Education `/help` update | None (zero character content) | Explains rules, skips, and Healer scarcity with zero private evaluation tables. |
| **P2** | Character Archive 2.0 Telegram UI + approved `description` integration | Character Browser `1.0` + `NORM-EVIDENCE-1.0` | Reuses `CharacterBrowserService`; zero leakage of `power`/`fit`/`scores`. |
| **P2** | Competitive Ranking (`RATE-1.0` Glicko-1 + `ELIG-1.0` ledger) | Owner approval (`064405d`) | Replay-safe ledger; global scope + `universe:<id>` readiness. |
