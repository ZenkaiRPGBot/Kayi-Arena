# Kayi Arena — Abuse Resistance & Eligibility Policy Experiments

**Source Data:** [`competitive_ranking_lab_results.json`](../data/audit/competitive_ranking_lab_results.json) (Part E) & [`eligibility.py`](../app/competitive/eligibility.py).  
**Policy Constraint:** Read-only telemetry & proportionate rating weights only; **no automatic punishments or bans**.

---

## 1. Forfeit & Inactivity Treatments (30 Replications, Quit-on-Losing `q = 0.60`)

| Treatment | Quitter Mean Rating `Δ` (20 Matches) | Abuse Vulnerability |
|---|---:|---|
| `unrated` | **+43.99 Elo** | Quitting bad drafts protects rating and inflates the quitter (**exploitable**). |
| `rated_both` | -11.77 Elo | Prevents quit-dodging, but awards full rating gains to the opponent on a forfeit. |
| **`penalty_only`** | **-12.75 Elo** | Quitter loses rating; opponent gains `0` — removes the immediate rating award to the opponent for a modeled forfeit. |

**Progress-Dependent Eligibility Note:**  
`app/competitive/eligibility.py` currently sets `ranking_eligible = False` for all `FORFEITED` and `INACTIVITY_WIN` records. Implementing a progress threshold (e.g., early forfeits `< 4` assignments = unrated/penalty-only, late forfeits `>= 10` assignments = full credit to prevent spite-quits) requires adding `assignment_count` to `CompetitiveResultEvent`.

---

## 2. Repeated-Opponent Safeguards vs. Honest Friend Cliques (30 Replications)

Simulated **30 fixed farming matches** (`farmer` vs `feeder`) alongside **30 honest even-skill friend matches** (`hon1` vs `hon2`, alternating wins):

| Pair Policy | Farmer Mean Gain (30 Fixed Matches) | Honest Pair Mean `|Drift|` (30 Even Matches) | Assessment |
|---|---:|---:|---|
| `no_restriction` | **+171.84 Elo** | 48.95 Elo | Severe win-trading / alt-farming vulnerability. |
| `hard_cap_3_7d` | +45.22 Elo | **17.20 Elo** | Strongest cap, but freezes ratings for legitimate 2-player friend rivals after 3 games/week. |
| **`diminishing_3_floor25_7d`** (`n0=3, floor=0.25, 7d`) | **+110.23 Elo** | **34.26 Elo** | Cuts farming by 36% while yielding a `34.26` Elo mean absolute net rating change for one honest player over the 30-match series (fresh pair-weight window post-warmup). |

*Recommendation:* Pair **diminishing weights (`n0 = 3`, `floor = 0.25`, 7-day rolling window)** with a **distinct-opponent leaderboard gate** (e.g., `>= 4` distinct opponents in the last 30 days) rather than a hard match cap, so legitimate friend rivalries remain rated without qualifying for public leaderboards via closed-clique farming.
