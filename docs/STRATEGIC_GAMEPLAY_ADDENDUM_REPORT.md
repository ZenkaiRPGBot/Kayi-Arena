# Kayi Arena — Source-Grounded Strategic Gameplay Research Addendum

**Branch:** `research/strategic-gameplay-disclosure` (isolated from `main` & `feature/competitive-integrity-foundation`)  
**Scope:** E0 full-corpus evidence audit, E1 rarity information content, verification/correction of `STRATEGIC_GAMEPLAY_DESIGN_V2.md` claims, E6 `SCORE-1.0` injectivity & leakage analysis, and phased E2–E5 fair policy comparisons (with Wilson 95% CIs) across `naruto_60`, `naruto_184`, and `naruto_236`.

---

## 1. E0 Full-Corpus Evidence & Dataset Audit

| Source File | Total Records | None | Stub | Structured | Verified Flag | `>= 2` Positive Grade A/B Rows |
|---|---:|---:|---:|---:|---:|---:|
| `data/naruto_evaluated_60_dataset.json` (`initial_60`) | 60 | 50 | 0 | 10 | 0 | 0 |
| `data/naruto_expansion_003_004_evaluated_dataset.json` (`batches_003_004`) | 148 | 6 | 0 | 142 | 0 | 0 |
| `data/naruto_batch_005_audited_evaluations.json` (`batch_005`) | 52 | 0 | 0 | 52 | 0 | **45 (86.5%)** |

- **Additional Repository Evidence Check:** `data/naruto_evaluation_batch_001.json` (10) matches the 10 structured records in `initial_60`; `data/naruto_evaluation_batch_002_bulk.json` (50) and `data/naruto_expansion_003_004_evaluations.json` (149) contain `0` per-character `evidence` arrays.
- **Implication:** The 20-character sample did **not** mean the entire roster lacks research: Batch 005 already has **45/52 (86.5%)** characters with `>= 2` positive Grade A/B evidence rows, whereas Initial 60's 50 bulk records lack stored `evidence` rows.

---

## 2. Verification & Correction of Design V2 Claims

1. **Mabui vs. Naruto Support-Score Claim (Refuted):**
   - *Design V2 (§1 F3):* Claimed *"Naruto scores 15 as Healer. A Common (Mabui, Support 54) beats both [Madara and Naruto]."*
   - *Authoritative Data:* `dattebayo:1344` Naruto Uzumaki has `Power=5, Fit.support=3` → **`Support = 66`**, which **beats** Mabui (`dattebayo:749`, `Power=1, Fit.support=3` → `Support = 54`). Mabui beats Madara (`32`), not Naruto.
2. **Rarity as "Peak-Only, Not Power or Breadth" (Partially Refuted):**
   - On `naruto_236`, Rarity correlates strongly with **all three**: `corr(Rarity, peak_score) = 0.8603`, `corr(Rarity, Power) = 0.8302`, AND `corr(Rarity, breadth >= 60) = 0.8185`.
   - `MI(Rarity; Power) = 1.2293 bits`, whereas `MI(Rarity; best_role) = 0.1479 bits` — confirming Rarity does **not** identify *which* role a character excels in.
   - `23 / 236` characters receive a non-zero `versatility_bonus` under `classify_rarity_v02`.
3. **Individual Rarity Tier Depletion (Corrected):**
   - Across 500 simulated drafts, `Epic` **empties 74.2% of the time** in `naruto_60` and **28.6% of the time** even in `naruto_236` (due to very few `Epic` characters in the Naruto pool). `Common`, `Uncommon`, `Rare`, and `Legendary` had `0.0%` depletion in 500 drafts.
4. **E6 `SCORE-1.0` Injectivity (Verified Deterministically):**
   - Out of 30 `(Fit ∈ 0..5, Power ∈ 1..5)` pairs:
     - `strategist`, `assassin`, `support`, `healer`: **30/30 unique scores (100% 1-to-1 invertible)**.
     - `captain`: **22/30 unique scores (8 collisions)**.
     - `attacker`, `tank`: **10/30 unique scores (8 collisions)**.

---

## 3. Fair Policy & Disclosure Comparisons (`naruto_236`, 400 Mirrored Matches / Cell)

All policies use equivalent EV placement and identical 2-skip allowances (`runtime = 64.65s` total for E0–E6).

| Comparison | P1 Win Rate | Wilson 95% CI | Healer Both `Fit=0` Rate |
|---|---:|---|---:|
| `M0_FULL` vs `M1_RARITY` | **0.7500** | `[0.7053, 0.7899]` | 0.625 |
| `M0_FULL` vs `M4_ANSWER_SHEET` | **0.5225** | `[0.4736, 0.5710]` | 0.573 |
| `M0_FULL` vs `M10_CANON (q=1.00)` | **0.6250** | `[0.5766, 0.6710]` | 0.583 |
| `M0_FULL` vs `M10_CANON (q=0.85)` | **0.7475** | `[0.7027, 0.7876]` | 0.625 |
| `M0_FULL` vs `M10_CANON (q=0.70)` | **0.8700** | `[0.8335, 0.8995]` | 0.630 |
| `M10_CANON (q=0.85)` vs `M4_ANSWER_SHEET` | **0.2550** | `[0.2148, 0.2999]` | 0.627 |
| `M10_CANON (q=0.85)` vs `M1_RARITY` | **0.4637** | `[0.4155, 0.5127]` | 0.775 |
| `SKIP_ev` vs `SKIP_never` (`M0_FULL`) | **0.6675** | `[0.6199, 0.7119]` | 0.627 |
| `ALLOC_scarcity` vs `GREEDY` (`M0_FULL`) | **0.4725** | `[0.4241, 0.5215]` | 0.532 |

---

## 4. Validated Findings vs. Simulation-Dependent vs. Human-Subject Questions

- **Validated Mathematically / From Corpus:**
  - `SCORE-1.0` is 100% invertible from a single displayed score in 4 of 7 roles (`strategist`, `assassin`, `support`, `healer`).
  - `Epic` tier depletion is real (`28.6%` in `naruto_236`, `74.2%` in `naruto_60`).
  - **53.2%–77.5%** of simulated matches have `Fit = 0` for **both** players' `Healer` slots, making Healer frequently decided by Power alone.
- **Simulation-Dependent Findings:**
  - `M0_FULL` vs `M4_ANSWER_SHEET` (`52.25%` vs `47.75%`, Wilson 95% CI `[0.4736, 0.5710]` at `n=400`) shows no statistically significant difference at this sample size (formal equivalence was not tested against a prespecified margin).
  - EV skip economics yields a **+16.75 pp** win-rate edge (`66.75%`, CI `[0.6199, 0.7119]`) over never skipping.
  - `M10_CANON` depends heavily on human comprehension accuracy `q` (using rating-aware noisy `Fit >= 3` proxies, which do **not** prove actual human prose comprehension).
- **Questions Requiring Human Players (Cannot Be Answered by Simulation):**
  - Whether beginners read Canon Dossiers within 120s and achieve `q >= 0.85`, whether removing post-match `/700` & numeric scores affects trust/retention, and whether players pool external rating tables regardless of in-bot disclosure.

---

## 5. Evidence-Backed Owner Decisions

1. **Stage 1 Structural Clarity (Zero Per-Character Authoring):** Publishing role-weight classes, draw odds, and replacing the `/700` headline with role-win tally is supported by E4 (`+16.75 pp` skip edge) and zero authoring cost.
2. **Post-Match Numeric Disclosure (`P0` → `P1`):** Because 4/7 roles are 100% 1-to-1 invertible from any single displayed score, keeping `P0` makes numeric reconstruction trivial in 1 observation. If rating secrecy is desired, `P1` (outcomes only) is required; if transparency is preferred, note that `M4` showed no significant win-rate gap vs `M0` at `n=400`.
3. **Canon Dossier Rollout (`M10`):** Gate strictly on rows that jointly satisfy **verification**, **positive** evidence, and **Grade A/B**. While **45/52** Batch 005 characters have `>= 2` positive Grade A/B rows, `verified = 0` across all audited JSONs, so verified rollout eligibility remains **unresolved** pending owner/reviewer verification.
