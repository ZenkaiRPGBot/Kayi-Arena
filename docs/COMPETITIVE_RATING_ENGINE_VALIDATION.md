# Kayi Arena — Competitive Rating Engine Validation

**Baseline:** Validated against `main` (`3e07301`) using `app.engine`, `app.resolution`, and real `naruto` (`236` characters) + `one_piece` (`178` characters) datasets.  
**Starting RP:** Normalized to **`1000.0`** across all models. Both players' updates are computed from **pre-match** ratings/RDs.  
**Reused Prior Research:** `EloFormula`, `ProvisionalEloFormula`, `Glicko1Formula`, and `PairWeightTracker` from `research/competitive-ranking` (`competitive_ranking_models.py`).  
**Machine-Readable Results:** [`data/audit/competitive_rating_engine_validation.json`](../data/audit/competitive_rating_engine_validation.json)  
**Validation Script:** [`scripts/validate_competitive_rating_engine.py`](../scripts/validate_competitive_rating_engine.py)  
**Live Gameplay / Player Ratings:** Unchanged (offline validation only).

---

## 1. Models & Experimental Setup

- **Models Evaluated:**
  - **`Provisional Elo` (`prov_elo`):** `K=40` (`<10` games), `K=24` (`10–29` games), `K=16` (`>=30` games).
  - **`Elo K=16` (`elo_k16`):** Fixed `K=16`.
  - **Online `Glicko-1` (`glicko1_m0`, `glicko1_m10`, `glicko1_m20`):** `RD0=250`, `RD floor=75`, `RD cap=250`, inactivity `c=7.5 / sqrt(day)`, with role-margin bonuses of **`0%`**, **`10%`**, and **`20%`** (`role_margin = abs(wins_player_1 - wins_player_2)`).
- **Simulation Scale:** `40` players across `5` policy tiers (`GREEDY > EV > COUNTER > EV_NO_SKIP > RANDOM`, `8` players/tier) × `3` fixed seeds `(101, 202, 303)` × `600` matches/seed = **`1,800` identical real-engine matches per universe** (`3,600` total matches).
- **Naruto (`236` chars):** Draw rate `0.0022`, `EV vs RANDOM` win rate **`0.9177`**.
- **One Piece (`178` chars):** Draw rate `0.0011`, `EV vs RANDOM` win rate **`0.8581`**.

---

## 2. Multi-Seed Engine Validation (`1,800` Matches / Universe, `1000` RP)

| Universe | Model | Spearman `ρ` (`150/300/450/600`) | Pred Acc | LogLoss | Drift | Within-Policy SD | Rank Distribution (3 seeds, `n=120`) |
|---|---|---:|---:|---:|---:|---:|---|
| **Naruto** | **`prov_elo`** (`40/24/16`) | `0.5212 / 0.5768 / 0.6406 /` **`0.7034`** | `0.6336` | **`0.6189`** | `-0.69` | `38.97` | Plat 42, Gold 51, Silver 14, Bronze 13 |
| Naruto | **`elo_k16`** | `0.5084 / 0.5789 / 0.6376 /` **`0.7044`** | **`0.6414`** | `0.6340` | **`0.00`** | **`26.74`** | Plat 25, Gold 71, Silver 21, Bronze 3 |
| Naruto | `glicko1_m0` (`0%` margin) | `0.5110 / 0.5733 / 0.6478 /` `0.6999` | `0.6325` | `0.6222` | `-0.29` | `63.72` | Diamond 13, Plat 49, Gold 24, Silver 10, Bronze 24 |
| Naruto | `glicko1_m10` (`10%` margin) | `0.5094 / 0.5784 / 0.6493 /` `0.7060` | `0.6325` | `0.6221` | `-0.38` | `63.80` | Diamond 14, Plat 49, Gold 23, Silver 10, Bronze 24 |
| Naruto | `glicko1_m20` (`20%` margin) | `0.5135 / 0.5758 / 0.6519 /` **`0.7075`** | `0.6347` | `0.6221` | `-0.46` | `63.89` | Diamond 14, Plat 49, Gold 24, Silver 9, Bronze 24 |
| **One Piece** | **`prov_elo`** (`40/24/16`) | `0.6238 / 0.6840 / 0.6937 /` **`0.7044`** | `0.6229` | **`0.6307`** | `1.96` | `38.24` | Diamond 1, Plat 40, Gold 51, Silver 16, Bronze 12 |
| One Piece | **`elo_k16`** | `0.6304 / 0.6636 / 0.6866 /` **`0.7055`** | `0.6273` | `0.6435` | **`0.00`** | **`26.40`** | Plat 21, Gold 75, Silver 23, Bronze 1 |
| One Piece | `glicko1_m0` (`0%` margin) | `0.5712 / 0.6524 / 0.6815 /` `0.6820` | **`0.6396`** | `0.6305` | `-4.93` | `61.78` | Master 1, Diamond 5, Plat 45, Gold 38, Silver 8, Bronze 23 |
| One Piece | `glicko1_m10` (`10%` margin) | `0.5743 / 0.6534 / 0.6830 /` `0.6830` | `0.6329` | `0.6300` | `-4.86` | `61.94` | Master 1, Diamond 5, Plat 44, Gold 39, Silver 7, Bronze 24 |
| One Piece | `glicko1_m20` (`20%` margin) | `0.5753 / 0.6590 / 0.6876 /` `0.6851` | `0.6329` | **`0.6297`** | `-4.78` | `62.12` | Master 1, Diamond 5, Plat 45, Gold 38, Silver 7, Bronze 24 |

### Key Takeaways
1. **Skill Correlation & Calibration:** `Provisional Elo (40/24/16)` delivers strong skill correlation (`0.7034` Naruto, `0.7044` One Piece) and competitive log-loss (`0.6189` Naruto, `0.6307` One Piece) with **~38% lower within-policy spread** (`38.24–38.97` vs `61.78–63.89` for `Glicko-1`). On Naruto, `Glicko-1` with margin bonuses (`0.7060–0.7075`) edges out `Provisional Elo` on Spearman `ρ`, while on One Piece `Glicko-1` (`0.6297–0.6305`) edges it out on log-loss, making `Provisional Elo` a stability/anti-farming trade-off rather than strict dominance on every metric.
2. **Margin Bonus (`0% / 10% / 20%`):** Adding a `10%–20%` role-margin bonus on `Glicko-1` yields a modest Spearman gain (`+0.0031` to `+0.0076`) with negligible impact on drift or spread.
3. **Rank Spread:** `Elo K=16` is overly compressed (`Gold` heavy, almost no `Bronze`/`Diamond`), whereas `Provisional Elo (40/24/16)` spans `Bronze–Diamond` cleanly without `Glicko-1`'s high `61.8–63.9` luck spread.

---

## 3. Farming Resistance, Pair-Decay Schedules & Forfeits

### Repeated-Opponent Farming (`30` Fixed Farmer-vs-Feeder Wins)

| Model | `no_restriction` | `diminishing_3_floor25_7d` | `zero_reward_after_3_7d` (`hard_zero_after=3`) |
|---|---:|---:|---:|
| **`prov_elo`** (`40/24/16`) | `+193.06` | `+120.91` (`-37.4%`) | **`+53.43`** (`-72.3%`) |
| `elo_k16` | `+140.07` | `+71.70` (`-48.8%`) | `+22.91` (`-83.6%`) |
| `glicko1_m0` | `+344.59` | `+280.14` (`-18.7%`) | `+186.57` (`-45.9%`) |

### Forfeits (`q=0.60` Quit-on-Losing over `20` Matches) & Anti-Exploit Verification

| Model | `rated_both` (quitter / opp) | `penalty_only` (quitter / opp) | Anti-Exploit Forfeit at `pair_weight = 0.0` |
|---|---:|---:|---:|
| **`prov_elo`** (`40/24/16`) | `-45.68` / `+45.68` | `-99.23` / `-110.91`* | **`-25.96`** (full penalty preserved) |
| **`glicko1_m0`** | `-65.30` / `+65.30` | `-372.36` / `-454.23`* | **`-134.60`** (full penalty preserved) |

*\*In the 2-player closed loop, `normal` loses the `40%` non-forfeited games while gaining `0` on the `60%` forfeits under `penalty_only`, explaining the negative opponent delta.*

- **Anti-Exploit Check:** `_forfeit_weights(winner, loser, pair_weight, mode)` enforces `loser_weight = max(1.0, pair_weight)` so players cannot farm `3+` games in a 7-day window to reach `pair_weight = 0.0` and dodge forfeit penalties.

---

## 4. Recommended Formula & Parameters

1. **Primary Formula:** **`Provisional Elo (K0=40 for <10 games, K1=24 for 10–29 games, K2=16 for >=30 games)`** with **`INITIAL_RP = 1000.0`** and pre-match simultaneous updates.
   - Best overall trade-off between fast newcomer convergence, high skill correlation (`0.7034–0.7044`), low log-loss (`0.6189–0.6307`), low luck sensitivity (`38.24–38.97` within-policy SD), and lower farming ceiling (`+53.43` vs `+186.57` under `zero_reward_after_3_7d`).
   - *(Optional alternative if faster tier separation is prioritized over luck stability: `Glicko-1` with `RD0=250, RD_floor=75, RD_cap=250, c=7.5/√day`, `10%` margin bonus.)*
2. **Pair-Decay Schedule:** **`zero_reward_after_3_7d`** (`n0=3` full-weight matches per pair per `7` days, hard-zeroed winner/draw gain afterward) — cuts 30-game farming by **`72.3%`** on `Provisional Elo` (`+193.06 -> +53.43`).
3. **Forfeit Rule:** **`penalty_only`** (or **`rated_both`** if non-forfeiting opponents should still gain RP) with **`loser_weight = max(1.0, pair_weight)`** so zero-reward pair limits never shield quitters from RP loss.
