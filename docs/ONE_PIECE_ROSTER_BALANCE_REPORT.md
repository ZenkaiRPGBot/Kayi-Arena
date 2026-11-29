# One Piece Roster Balance Report — Pre-Publication Technical Validation

**Branch:** `content/one-piece-staging-validation`  
**Audit Baseline:** `content/one-piece-evaluation-audit` (`162c4c9`)  
**Engine & Scoring Governing Versions:** `SCORE-1.0`, `RARITY-0.2`, `RES-1.0`  
**Status:** Pre-publication staging validation only — **not** approved or activated for production.  
**Data Source:** [`one_piece_staging_validation_results.json`](../data/audit/one_piece_staging_validation_results.json) (generated in 16.58s by [`run_one_piece_staging_lab.py`](../scripts/run_one_piece_staging_lab.py)).

---

## 1. Dataset Boundaries

| Dataset Slice | Count | Notes |
|---|---:|---|
| Original Draft Roster (Claude Batches 001–003) | 183 | Unaudited draft candidates |
| Held / Excluded Records | 5 | Excluded by independent audit (`one_piece_audit_held_records.json`) |
| **Independently Audited Candidate Roster** | **178** | Includes **9** applied corrections (`one_piece_audit_corrections.json`) |

Only the **178 independently audited candidates** are evaluated in this report.

---

## 2. Roster Composition & Comparison vs. Naruto Dataset C (236)

### 2.1 Power & Rarity Distribution

| Metric | One Piece (178 Audited) | Share (%) | Naruto Dataset C (236) | Share (%) |
|---|---:|---:|---:|---:|
| **Power 1** | 9 | 5.06% | 47 | 19.92% |
| **Power 2** | 61 | 34.27% | 66 | 27.97% |
| **Power 3** | 64 | 35.96% | 86 | 36.44% |
| **Power 4** | 28 | 15.73% | 32 | 13.56% |
| **Power 5** | 16 | 8.99% | 5 | 2.12% |
| **Common** | 61 | 34.27% | 109 | 46.19% |
| **Uncommon** | 65 | 36.52% | 85 | 36.02% |
| **Rare** | 19 | 10.67% | 32 | 13.56% |
| **Epic** | 16 | 8.99% | 3 | 1.27% |
| **Legendary** | 17 | 9.55% | 7 | 2.97% |

**Key structural differences vs. Naruto (236):**
- One Piece is noticeably **top-heavier**: **18.54%** of the roster is Epic or Legendary (33 characters: 16 Epic, 17 Legendary) compared to **4.24%** in Naruto Dataset C (10 characters: 3 Epic, 7 Legendary).
- One Piece has far fewer Power 1 characters (**5.06%** vs. **19.92%** in Naruto), and **33** weak characters (`weak_characters_count = 33`) vs. **72** versatile characters (`fit >= 3` in at least 3 roles). Mean peak score across the 178 candidates is **65.76 / 100**.
- Because every rarity tier in One Piece has at least **16** characters (Common 61, Uncommon 65, Rare 19, Epic 16, Legendary 17), **no tier ever depleted** across all 2,000 simulated matches (`tier_depletion_rate = 0.0` for all 5 tiers).

### 2.2 Role Coverage & Rarity-Weighted Availability

| Role | `fit = 0` Count | `fit >= 3` Count | `fit >= 4` Count | Mean Score | Rarity-Weighted `P(fit = 0)` | Rarity-Weighted `P(fit >= 3)` | Rarity-Weighted `P(fit >= 4)` |
|---|---:|---:|---:|---:|---:|---:|---:|
| **Captain** | 0 | 60 | 27 | 48.36 | 0.0000 | 0.3713 | 0.1655 |
| **Strategist** | 0 | 55 | 17 | 45.64 | 0.0000 | 0.3414 | 0.1016 |
| **Attacker** | 0 | 107 | 47 | 57.81 | 0.0000 | 0.6407 | 0.3350 |
| **Tank** | 0 | 90 | 41 | 55.51 | 0.0000 | 0.5495 | 0.2376 |
| **Assassin** | 2 | 36 | 14 | 43.70 | 0.0163 | 0.2068 | 0.0925 |
| **Support** | 0 | 41 | 13 | 39.81 | 0.0000 | 0.2495 | 0.0776 |
| **Healer** | **168** | **5** | **3** | **11.35** | **0.9319** | **0.0441** | **0.0244** |

> [!WARNING]
> **Critical Roster Imbalance — Healer Scarcity:**  
> **168 of 178** audited One Piece characters (**94.38%**) have `healer` fit = 0 (`rarity_weighted_p_fit_0 = 0.9319`). Only **5** characters have `healer >= 3` (**4.41%** draw probability) and only **3** have `healer >= 4` (**2.44%** draw probability), yielding a mean Healer score of **11.35** (vs. 39.81–57.81 for all other roles). In Naruto Dataset C, 10 characters had `healer >= 3` (4.24%), so while scarcity is comparable in percentage terms, the **94.38% `fit = 0` rate** causes both players to dump `fit = 0` into Healer in **57.5%–71.25%** of all matches.

---

## 3. Paired-Seed Gameplay Balance Simulations (`N = 200` Paired Seeds = 400 Matches / Policy Pair)

All simulations ran through `app.engine` (`start_draft`, `skip_character`, `assign_role`, `shuffle`) and `app.resolution.resolve_completed_draft` (`RES-1.0`) with seat swapping across 200 paired seeds (400 matches per policy pair; 2,000 matches total).

| Policy Pair (`P1 vs P2`) | W / L / D | P1 Expected Score | Paired 95% CI | Seat 1 WR | Seat 2 WR | P1 Mean Score | P2 Mean Score | P1 Mean Skips | P2 Mean Skips | Both `Healer fit=0` Rate |
|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| `EV_vs_RANDOM` | 359 / 40 / 1 | **0.8988** | [0.8693, 0.9282] | 0.8975 | 0.9000 | 404.61 | 309.36 | 1.472 | 0.000 | 69.00% |
| `GREEDY_vs_RANDOM` | 361 / 39 / 0 | **0.9025** | [0.8725, 0.9325] | 0.9000 | 0.9050 | 418.13 | 309.93 | 1.867 | 0.000 | 71.25% |
| `SKIP_EV_vs_NO_SKIP` | 258 / 142 / 0 | **0.6450** | [0.6013, 0.6887] | 0.6300 | 0.6600 | 401.77 | 376.11 | 1.423 | 0.000 | 64.50% |
| `EV_vs_GREEDY` | 187 / 211 / 2 | **0.4700** | [0.4330, 0.5070] | 0.4525 | 0.4875 | 405.34 | 418.08 | 1.425 | 1.857 | 57.50% |
| `COUNTER_vs_GREEDY` | 190 / 208 / 2 | **0.4775** | [0.4407, 0.5143] | 0.4725 | 0.4825 | 401.32 | 417.57 | 1.500 | 1.873 | 62.00% |

### Key Simulation Findings
1. **Strong Skill Expression:** Both `EV` (**0.8988**) and `GREEDY` (**0.9025**) dominate `RANDOM` (~309 mean team score vs. 404–418).
2. **Meaningful Skip Mechanic:** Using skips (`SKIP_EV_vs_NO_SKIP`) provides a **+14.5 percentage point** expected-score advantage (**0.6450**, 95% CI `[0.6013, 0.6887]`), with players using ~1.42–1.87 skips per match on average.
3. **Healthy Seat Symmetry:** First-mover (`seat1_wr`) and second-mover (`seat2_wr`) winrates stay within **0.25–3.50 percentage points** across all matchups, showing no severe first-mover bias.
4. **Healer Role Degeneration:** In **57.50%** of `EV_vs_GREEDY` matches and **71.25%** of `GREEDY_vs_RANDOM` matches, **both players** assign a `fit = 0` character to Healer, turning the Healer matchup into a pure Power-score coinflip rather than a specialist role contest.
5. **Zero Tier Depletion:** `tier_depletion_rate` was **0.0** across all 5 rarity tiers in every simulation batch.
