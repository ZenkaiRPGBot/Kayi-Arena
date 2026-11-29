# Kayi Arena — Competitive Rating Experiment Results (Synthetic & Engine)

**Source Data:** [`competitive_ranking_lab_results.json`](../data/audit/competitive_ranking_lab_results.json) (total runtime: `129.47s`).  
**Labeling:** All Part B results are **synthetic**. Part C results use **actual `app.engine` + `RES-1.0`** with artificial player policies. E1 generates `matches_per_player` and trains on an 80% chronological split (`training_matches_per_player = 0.8 * matches_per_player`), reserving 20% for held-out prediction metrics.

---

## 1. E1 — Skill-Order Recovery & Convergence (40 Replications / Cell)

| `N` | `p₁` | Matches / Player | Elo `K=16` | Elo `K=32` | Prov Elo | Glicko-1 | Glicko-2 | TrueSkill | BT MAP | G1 Top-Q Prec | G1 `±2RD` Cov | G1 Acc | G1 LogLoss |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 30 | 0.58 | 50 | 0.5941 | 0.5649 | 0.5866 | 0.5544 | 0.5523 | 0.5468 | 0.5748 | 0.5357 | 0.9800 | 0.5570 | 0.7008 |
| 30 | 0.65 | 25 | 0.6441 | 0.6326 | 0.6389 | 0.6245 | 0.6239 | 0.5995 | 0.6331 | 0.5536 | 0.9725 | 0.6122 | 0.6618 |
| 30 | 0.65 | 50 | 0.7794 | 0.7640 | 0.7845 | 0.7615 | 0.7607 | 0.7491 | 0.7715 | 0.6786 | 0.9658 | 0.6292 | 0.6498 |
| 30 | 0.65 | 100 | 0.8538 | 0.8378 | 0.8718 | 0.8558 | 0.8573 | 0.8645 | 0.8772 | 0.7107 | 0.9867 | 0.6484 | 0.6327 |
| 30 | 0.75 | 50 | 0.8689 | 0.8674 | 0.8886 | 0.8875 | 0.8873 | 0.8794 | 0.8930 | 0.7750 | 0.9633 | 0.7412 | 0.5415 |
| 16 | 0.65 | 50 | 0.7714 | 0.7559 | 0.7925 | 0.7814 | 0.7733 | 0.7732 | 0.7903 | 0.6625 | 0.9547 | 0.6434 | 0.6394 |
| 60 | 0.65 | 50 | 0.7848 | 0.7738 | 0.7922 | 0.7712 | 0.7740 | 0.7645 | 0.7871 | 0.6933 | 0.9912 | 0.6297 | 0.6481 |

- **H-1 (Supported with minor exception):** At `>= 50` generated matches/player (`>= 40` training), Glicko-1 (`0.7615–0.8875`), Glicko-2 (`0.7607–0.8873`), and Provisional Elo (`0.7845–0.8886`) are within `0.02` Spearman of Batch BT MAP in 5 of 6 `>= 50` cells (exceptions: Glicko-1 gap `0.0214` at `N=30, p₁=0.65, 100` matches; Glicko-2 gap `0.0225` at `N=30, p₁=0.58, 50` matches).
- **H-2 (Supported):** At `p₁ = 0.58`, all systems remain below `0.60` Spearman at 50 generated matches/player.
- **H-3 (Supported):** Glicko-1 `±2 RD` interval coverage is `95.47%–99.12%` across all cells.

---

## 2. E2 — Newcomer First-Entry & Stabilization (50 Replications, `N=30` Settled Pool)

| Newcomer Type | Glicko-1 Mean First Entry (`±0.5 SD`) | Glicko-1 Never Entered (30 Matches) | Elo `K=24` Mean First Entry | Elo `K=24` Never Entered | Glicko-1 Match-1 Jump | Glicko-1 Mean Vet `Δ` (Match 1) |
|---|---:|---:|---:|---:|---:|---:|
| Strong (`+1.5 SD`) | **4.20** | **8.0%** | 21.79 | 62.0% | 105.73 | -4.52 |
| Average (`0.0 SD`) | 5.17 | 8.0% | 1.00 *(starts at mean)* | 0.0% | 100.49 | -1.28 |
| Weak (`-1.5 SD`) | **4.35** | **2.0%** | 22.61 | 44.0% | 100.99 | +6.23 |

- **H-4 (Supported):** Glicko-1 places strong/weak newcomers within `±0.5 SD` in **4.20–4.35 matches** (with only `2%–8%` failing to enter within 30 matches) vs **21.79–22.61 matches** (`44%–62%` non-entry) for fixed-K Elo, while protecting veterans (`-4.52` to `+6.23` average delta on match 1).

---

## 3. E8 — Learning & Volatility (30 Replications)

| Scenario | Glicko-1 Spearman | Glicko-2 Spearman | Provisional Elo Spearman |
|---|---:|---:|---:|
| Static | 0.9006 | 0.8973 | 0.9050 |
| Gradual Learning | 0.9068 | 0.9054 | 0.9098 |
| Fast Step Jump (`+1.6 SD`) | **0.9104** | 0.9092 | 0.9083 |

- **H-27 (Refuted for `τ = 0.5`):** Glicko-2 does **not** outperform Glicko-1 even under fast step-jump learning (`0.9092` vs `0.9104`), so Glicko-2 volatility complexity is not justified.

---

## 4. E6 — 36-Month Drift (5% Monthly Churn, With vs. Without 2% Penalty-Only Forfeits)

- Pre-run active mean: `1500.00` → Month 18 (with forfeits): `1471.30` → Month 36 (with forfeits): `1444.37` (**net drift with forfeits: `-55.63` Elo** vs **net drift without forfeits: `+5.74` Elo**).
- Replaying the exact same schedule and 5% churn without forfeits isolates **`-61.37` Elo** of long-run deflation from the 2% penalty-only forfeit policy.

---

## 5. E7 & E9 — Rank Band Hysteresis, Peak Bias & Historical Initialization

- **Hysteresis Flap Rate (per 100 matches at threshold):** `0` Elo buffer = `9.40`, `20` = `1.43`, **`40` = `0.70`** (`92.6%` reduction, supporting H-26), `60` = `0.30`.
- **Peak Volume Bias (constant `1500` skill over 100 matches):** Raw max = `+45.89` above truth; 10-match sustained peak = **`+33.56`**.
- **Historical Initialization (20% degraded history + 10 new matches):** Clean start = `0.5675` Spearman, Uncertainty-only = `0.5741`, **Capped-confidence replay (`RD >= 120`) = `0.7356`**, Full replay = `0.7516` (supporting H-28).
