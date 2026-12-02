# Kayi Arena — Competitive Rating Engine Validation

**Branch / Baseline:** Validated against `main` (`2a72bb4`) using `app.engine`, `app.resolution`, and real `naruto` (`236` characters) + `one_piece` (`178` characters) datasets.  
**Reused Prior Research:** `EloFormula`, `ProvisionalEloFormula`, `Glicko1Formula`, and `PairWeightTracker` from the `research/competitive-ranking` lab (`competitive_ranking_models.py`).  
**Machine-Readable Results:** [`data/audit/competitive_rating_engine_validation.json`](../data/audit/competitive_rating_engine_validation.json)  
**Validation Script:** [`scripts/validate_competitive_rating_engine.py`](../scripts/validate_competitive_rating_engine.py)  
**Live Gameplay / Player Ratings:** Unchanged (offline validation only).

---

## 1. Missing Model Specifications

- **`Model F`** and **`Model B+`** are **not defined** anywhere in the repository, competitive worktrees, scripts, or audit documentation.
- Per policy, their formulas were **not invented**. Only verified models from the existing research (`Glicko-1`, `Provisional Elo`, and baseline fixed-`K` `Elo` at `K=16, 24, 32`) were evaluated against the current engine.

---

## 2. Live Engine Validation Results (400 Matches / Universe, 20 Players across 5 Policy Tiers)

Policy tiers: `GREEDY > EV > COUNTER > EV_NO_SKIP > RANDOM` (4 players/tier).

- **Naruto (`236` chars):** Draw rate `0.50%`, `EV vs RANDOM` empirical win rate **`82.61%`**.
- **One Piece (`178` chars):** Draw rate `0.50%`, `EV vs RANDOM` empirical win rate **`92.59%`**.

### Skill Correlation, Convergence & Luck Sensitivity

| Universe | Model | Spearman `ρ` (`100` / `200` / `300` / `400` matches) | Mirror Spread (Mean SD) | Mean Ratings (`GREEDY` / `EV` / `RANDOM`) | Rank Distribution |
|---|---|---:|---:|---|---|
| **Naruto (236)** | **Elo `K=16`** | `0.5518 / 0.6315 / 0.7051 /` **`0.7480`** | **22.09** | `1549.9 / 1532.4 / 1388.4` | Gold 16, Silver 4 |
| Naruto (236) | **Provisional Elo** (`40/24/16`) | `0.5518 / 0.6009 / 0.7174 /` **`0.7296`** | 30.47 | `1566.8 / 1548.8 / 1345.4` | Plat 1, Gold 14, Silver 5 |
| Naruto (236) | Elo `K=24` | `0.5518 / 0.5947 / 0.7603 /` `0.7296` | 28.12 | `1560.3 / 1543.3 / 1354.2` | Plat 1, Gold 15, Silver 4 |
| Naruto (236) | Elo `K=32` | `0.5518 / 0.5886 / 0.7787 /` `0.7051` | 33.21 | `1566.8 / 1551.8 / 1328.3` | Plat 1, Gold 15, Silver 4 |
| Naruto (236) | Glicko-1 (`RD0=250, floor=50`) | `0.5518 / 0.5089 / 0.6009 /` `0.6315` | 47.60 | `1587.4 / 1559.5 / 1237.3` | Plat 3, Gold 12, Silver 1, Bronze 4 |
| **One Piece (178)** | **Provisional Elo** (`40/24/16`) | `0.7971 / 0.6928 / 0.6745 /` **`0.7971`** | 31.44 | `1580.1 / 1560.4 / 1294.4` | Plat 2, Gold 14, Silver 2, Bronze 2 |
| One Piece (178) | Elo `K=16` | `0.7909 / 0.7112 / 0.7296 /` `0.7787` | **24.36** | `1565.8 / 1541.2 / 1357.0` | Gold 16, Silver 4 |
| One Piece (178) | Glicko-1 (`RD0=250, floor=50`) | `0.8155 / 0.7480 / 0.6315 /` `0.7603` | 53.08 | `1617.1 / 1592.0 / 1157.4` | Plat 3, Gold 13, Bronze 4 |
| One Piece (178) | Elo `K=24` | `0.7909 / 0.7174 / 0.6806 /` `0.7542` | 32.48 | `1583.7 / 1550.9 / 1316.6` | Plat 2, Gold 14, Silver 3, Bronze 1 |
| One Piece (178) | Elo `K=32` | `0.7848 / 0.6928 / 0.6377 /` `0.7358` | 40.15 | `1597.6 / 1557.0 / 1286.3` | Plat 3, Gold 13, Silver 2, Bronze 2 |

---

## 3. Abuse Resistance (Farming & Forfeits)

- **Repeated-Opponent Farming (30 fixed farmer-vs-feeder wins):**
  - `Elo K=24`: `+174.77` unrestricted → **`+97.18`** with `PairWeightTracker(n0=3, floor=0.25, 7d)` (**44.4% reduction**).
  - `Glicko-1`: `+344.85` unrestricted → **`+280.31`** with `PairWeightTracker(n0=3, floor=0.25, 7d)`.
- **Forfeits (`q=0.60` quit-on-losing over 20 matches, Glicko-1):**
  - `unrated`: **`+239.21`** (severe quit-dodging inflation).
  - `rated_both`: **`-70.68`**.
  - `penalty_only`: **`-369.40`** (blocks quit-dodging without awarding free opponent rating).

---

## 4. Recommendation

1. **Primary Formula & Parameters:** **Provisional Elo (`K0=40` for `<10` games, `K1=24` for `10–29` games, `K2=16` for `>=30` games, `initial_rating=1500`)** if optimizing for steady-state skill correlation (`0.7296–0.7971` Spearman) and low within-policy rating spread (`30.47–31.44` SD) on the live engine; or **Glicko-1 (`RD0=250, floor=50, cap=150, c=37/√week`)** if fast newcomer placement (`4.20–4.35` matches from prior E2) and wider tier spread (`Bronze–Platinum`) are prioritized over higher within-policy spread (`47.6–53.1` SD).
2. **Abuse Controls:** Pair **`PairWeightTracker(n0=3, floor=0.25, 7d)`** + **`penalty_only`** forfeit treatment + **`40` Elo rank-band hysteresis**.
3. **Blocker for `Model F` / `Model B+`:** Supply their exact mathematical definitions to include them in `scripts/validate_competitive_rating_engine.py`.
