# Kayi Arena — Competitive Ranking Technical Report & Owner Decision Brief

**Branch:** `research/competitive-ranking` (from `main` at `c1e3929`, including Competitive Integrity Foundation `46c033e`)  
**Status:** Offline research & technical evaluation only — **no production ratings, ranks, seasons, or leaderboards implemented**.  
**Machine-Readable Results:** [`competitive_ranking_lab_results.json`](../data/audit/competitive_ranking_lab_results.json)  
**Reproducible Code:** [`competitive_ranking_models.py`](../scripts/competitive_ranking_models.py), [`run_competitive_ranking_lab.py`](../scripts/run_competitive_ranking_lab.py)

---

## 1. Concise Owner Decision Brief

All conclusions below are derived from **synthetic population experiments**, **actual `app.engine` drafting-engine simulations**, and **in-memory SQLite ledger tests** (no live production database was available).

| Decision Area | Measured Finding | Candidate Recommendation (Unapproved) |
|---|---|---|
| **1. Core Rating Algorithm** | Glicko-1 (`RD0=250`, `floor=50`, `cap=150`) is within `0.022` Spearman of Batch BT MAP across all E1 cells (`<= 0.02` in 6/7 cells; `0.0214` gap at `N=30, p1=0.65, 100` matches), achieves `4.20–4.35` match first-entry to `±0.5 SD` for strong/weak newcomers (only `2%–8%` non-entry in 30 matches vs `44%–62%` for Elo `K=24`), runs formula updates at **39,113.8 events/sec**, and achieves `0.9068–0.9104` Spearman under learning—matching Glicko-2 (`0.9054–0.9092`) without Illinois volatility complexity. | **Glicko-1 (`RD0=250, floor=50, cap=150, c=37/√week`)** |
| **2. Multi-Universe Scope** | In small new pools (`16` players, `5` OP matches), **Global + Offset (variance-split)** beats Independent (`0.5990–0.7055` vs `0.5556–0.6980` Spearman) and lowers 8-veteran cold-start error (`0.66–0.86 SD` vs `0.80–0.92 SD`). At `40` matches & high specialization (`s=1.2`), Independent leads (`0.9386` vs `0.9101`). | **Start `global` scope now; add `universe:<id>` variance-split offsets when One Piece launches** |
| **3. Forfeit & Inactivity Treatment** | Unrated forfeits let quitters gain **+43.99 Elo** by dodging losses; **penalty-only** forfeits yield **-12.75 Elo** on quitters while removing the opponent award. Over 36 months at 5% churn, net drift is **-55.63 Elo** with 2% penalty-only forfeits vs **+5.74 Elo** without forfeits (isolating `-61.37` Elo of forfeit-induced deflation). | **Penalty-only** for Ranked forfeits/inactivity (requires adding `assignment_count` to `CompetitiveResultEvent` for progress thresholds) |
| **4. Repeated Opponents** | Without limits, 30 fixed matches yield **+171.84 Elo** to a farmer. A hard 3/7d cap cuts farming to **+45.22**, while **diminishing weights (`n0=3, floor=0.25, 7d`)** cut it to **+110.23** with **34.26 Elo** mean absolute net rating change on even-skill friends (vs `48.95` unrestricted). | **Diminishing pair weights (`n0=3, floor=0.25, 7d`)** + distinct-opponent leaderboard gate |
| **5. Rank Bands & Peaks** | `40` Elo hysteresis cuts band flapping from **9.40** to **0.70** per 100 matches (**92.6% reduction**). A 10-match sustained peak cuts upward volume noise from **+45.89** to **+33.56 Elo**. | **40 Elo hysteresis** + **10-match sustained peak** |
| **6. Historical Initialization** | On 20%-degraded history + 10 new matches, **capped-confidence replay (`RD >= 120`)** reaches **0.7356** Spearman vs **0.5675** for clean start. | **Capped-confidence replay (`RD >= 120`)** if legacy history is replayed |

---

## 2. Algorithm Verification Against Published Definitions

Both Glicko-1 (Glickman 1999) and Glicko-2 (Glickman 2012) were verified against their published 3-opponent worked examples, and unequal-RD non-zero-sum behavior was confirmed:

| Check | Measured Output | Published / Expected Target |
|---|---|---|
| **Glicko-1 Worked Example** | `r' = 1464.11`, `RD' = 151.40` | `r' ≈ 1464`, `RD' = 151.4` |
| **Glicko-2 Worked Example** (`τ = 0.5`) | `r' = 1464.05`, `RD' = 151.52`, `σ' = 0.06` (`0.05999x`) | `r' ≈ 1464.06`, `RD' = 151.52`, `σ' ≈ 0.05999` |
| **Unequal-RD Non-Zero-Sum** (`RD=300` beats `RD=50` at `r=1500`) | `Δ_high_RD = +148.12`, `Δ_low_RD = -5.16` (`sum = +142.96`) | Strictly non-zero-sum |
| **Simultaneous vs. Sequential (3-match burst)** | Simultaneous: `1594.14 (RD 163.51)` / Sequential: `1594.36 (RD 163.76)` | Small order divergence (`0.22` Elo) |
| **Glicko-1 Formula-Update Throughput (`100,000` prebuilt events)** | `2.557s` (**39,113.8 events/sec**) | Formula `apply()` only (excludes sorting/DB I/O) |

---

## 3. Authoritative Implementation vs. Design Assumptions

Inspecting `app/competitive/` on `main` (`46c033e`) confirmed:
1. **`eligibility.py`:** `ranking_eligible` is `True` **only** for `MatchLifecycleStatus.COMPLETED` in `ranked` mode (`ranked_win`, `ranked_loss`, `ranked_draw`). `FORFEITED`, `INACTIVITY_WIN`, and `FRIENDLY` have `ranking_eligible=False`.
2. **`events.py`:** `CompetitiveResultEvent` (`event_id = match_id`) does **not** currently carry `assignment_count` (number of drafted role assignments at termination), `recovered`, or `challenge_type`. Any progress-dependent forfeit threshold requires adding `assignment_count` as an optional derived field.
3. **`simulation.py`:** `RatingFormula` (`initial_state`, `apply`) and `run_offline_simulation` (sorting by `(completed_at, event_id)`) work cleanly as the offline harness.

---

## 4. Limitations

1. All synthetic experiments use 1-D latent skill with logistic win probabilities and assumed lognormal activity; real human players exhibit multi-dimensional skill, tilt, and meta adaptation.
2. No live production match database was available (`data/COMPETITIVE_INTEGRITY_SUMMARY.md` notes deterministic fixtures only); therefore, no production player data or E0 live luck estimates exist.
3. Artificial drafting-engine policies (`GREEDY`, `EV`, `COUNTER`, `EV_NO_SKIP`, `RANDOM`) measure separation of automated heuristics under real draft randomness, not human skill distributions.
