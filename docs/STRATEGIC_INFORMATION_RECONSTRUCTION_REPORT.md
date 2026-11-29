# Kayi Arena — Strategic Information Reconstruction Report

**Branch:** `research/strategic-gameplay-disclosure`  
**Dataset:** `naruto_236` (`236` non-held evaluated Naruto characters, `SCORE-1.0`)

---

## 1. Repeated-Outcome Hypothesis Narrowing (`30` Possible `(Power, Fit)` Pairs)

Mean surviving `(Power ∈ 1..5, Fit ∈ 0..5)` hypotheses across a 40-character deterministic slice (`N ∈ {1, 5, 10, 25, 50, 100}` observed matches) under **known-anchor reconstruction** (opponent's role score is known, e.g. `R-F` coordinated probing or previously identified anchors):

| Disclosure Model | `N=1` | `N=5` | `N=10` | `N=25` | `N=50` | `N=100` |
|---|---:|---:|---:|---:|---:|---:|
| **`P0_NUMERIC` (Current Post-Match)** | **1.675** | 1.675 | 1.675 | 1.675 | 1.675 | 1.675 |
| **`M2b_MARGIN_BANDS` (Close/Clear/Dominant)** | 9.475 | 4.500 | 3.475 | 2.425 | 2.000 | 1.900 |
| **`M1_OUTCOMES_ONLY` (W/D/L Only)** | **17.450** | 9.050 | 7.050 | 4.100 | 3.075 | 2.500 |

- **Why `P0_NUMERIC` averages `1.675` instead of `1.000`:** `strategist`, `assassin`, `support`, and `healer` are **30/30 1-to-1 invertible** (`1.0` hypothesis in 1 observation), while `attacker`, `tank`, and `captain` have score collisions across `(Fit, Power)` pairs.
- **Why `M1_OUTCOMES_ONLY` does not achieve perfect secrecy:** Even without numbers, pairwise W/D/L outcomes against known-anchor opponents narrow `30` hypotheses down to `2.500` by `N=100` (and coordinated `R-F` Friendly scraping against known anchors reaches the same bound).
- **Conclusion:** Removing post-match numbers (`P0 → M1`) substantially raises reconstruction cost (`1.675 → 17.450` hypotheses at `N=1`), while complete secrecy in a closed, replayable roster is mathematically unachievable.
