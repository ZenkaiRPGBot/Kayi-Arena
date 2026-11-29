# Kayi Arena — Role Scarcity and Draft Economics Report

**Branch:** `research/strategic-gameplay-disclosure`  
**Datasets:** `naruto_184` and `naruto_236` (`DEFAULT_RARITY_WEIGHTS = 30/30/22/13/5`)

---

## 1. Rarity-Weighted Specialist Availability (`naruto_236`)

| Role | `P(Fit=0)` | `P(Fit=1)` | `P(Fit=2)` | `P(Fit=3)` | `P(Fit=4)` | `P(Fit=5)` | `P(Fit >= 3)` / Draw | `>= 1` in 7 Draws | `>= 1` in 9 Draws |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **Healer** | **0.9095** | 0.0232 | 0.0181 | 0.0214 | 0.0206 | 0.0071 | **4.92%** | **29.74%** | **36.48%** |
| **Support** | 0.0448 | 0.3777 | 0.2187 | 0.2267 | 0.1320 | 0.0000 | **35.87%** | **95.54%** | **98.17%** |
| **Strategist** | 0.1191 | 0.2311 | 0.3222 | 0.1816 | 0.0592 | 0.0867 | **32.76%** | **93.78%** | **97.19%** |

*(Exact per-fit probabilities for `healer`, `support`, and `strategist` across `naruto_184` and `naruto_236` are recorded in `research/results/final_validation_results.json`.)*

---

## 2. Why `Healer` Ends in `Fit=0` vs `Fit=0` in 53%–77% of Matches
- Under an **independent-draw approximation** (ignoring pool removal and skip-exclusion), with `P(Healer Fit >= 3) = 4.92%` per rarity-weighted draw, a player has an approximate **29.74%** chance of seeing even one `Fit >= 3` Healer in 7 draws (and **36.48%** with 2 skips).
- Under the same independent-draw approximation, the probability that **neither** player receives a viable Healer is `(1 - 0.3648)^2 ≈ 40.3%` even under pure Healer-seeking play, and observed simulated rates reach **53%–77%** when players also prioritize other open roles or spend skips earlier.
- Because `Healer` is Fit-decided (`85% Fit / 15% Power`), any `Healer Fit >= 3` draw beats any `Fit = 0` Power-5 character (`63+` vs `15`), whereas `Fit=0` vs `Fit=0` reduces the slot to raw Power.

---

## 3. Tier Depletion & Rarity Renormalization
- `app.engine.randomness` renormalizes `DEFAULT_RARITY_WEIGHTS` over non-empty tiers whenever a tier empties.
- Across 500 drafts, `Epic` empties **74.2%** of the time in `naruto_60` and **28.6%** in `naruto_236` (due to low `Epic` pool count), whereas `Common`, `Uncommon`, `Rare`, and `Legendary` had `0.0%` depletion.
