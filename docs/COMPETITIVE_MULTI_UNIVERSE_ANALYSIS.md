# Kayi Arena — Multi-Universe Rating & Drafting-Engine Analysis

**Source Data:** [`competitive_ranking_lab_results.json`](../data/audit/competitive_ranking_lab_results.json) (Parts C & D).

---

## 1. Actual Drafting-Engine Experiments (Naruto 236 vs. Audited One Piece 178)

Using `app.engine` (`start_draft`, `shuffle`, `skip_character`, `assign_role`) and `app.resolution.resolve_completed_draft` (`RES-1.0`), 20 artificial players across 5 policy tiers (`GREEDY`, `EV`, `COUNTER`, `EV_NO_SKIP`, `RANDOM`; 4 players each) played **300 matches** per universe.

| Universe | Dataset Status | Roster Size | Glicko-1 Policy-Tier Spearman | Elo `K=24` Spearman | `EV` vs `RANDOM` Empirical WR |
|---|---|---:|---:|---:|---:|
| **Naruto** | Reconstructed (`NARUTO-CANON-0.1`, Dataset C, `verified_published_snapshot: false`) | 236 | **0.8093** | 0.8216 | 0.9167 |
| **One Piece** | Audited Candidate Staging (`162c4c9`, **not** published) | 178 | **0.7051** | 0.7296 | 0.9600 |

**Mean Glicko-1 Rating by Policy Tier:**
- **Naruto (236):** `GREEDY` `1659.0` > `EV` `1626.5` > `COUNTER` `1555.7` > `EV_NO_SKIP` `1478.0` > `RANDOM` `1267.9`
- **One Piece (178):** `EV` `1607.6` > `GREEDY` `1551.0` > `COUNTER` `1529.5` > `EV_NO_SKIP` `1490.1` > `RANDOM` `1241.4`

*Interpretation:* Even under full randomized character draws, both universes separate policy quality (`0.71–0.82` Spearman in 300 matches = ~30 matches/player). `GREEDY` ranks ahead of `EV` in Naruto and behind `EV` in One Piece; as an untested hypothesis (since the experiment does not isolate roster composition from random pairing schedules), One Piece's top-heavy Epic/Legendary distribution and 94.4% `healer=0` rate may favor `EV`'s role-relative value over raw `GREEDY` thresholds.

---

## 2. E5 — Multi-Universe Architecture Comparison (30 Replications / Cell)

Simulated a 40-player Naruto pool (`50` matches/player) plus a 16-player One Piece pool (`8` cross-universe veterans from Naruto + `8` OP-only cold-start players excluded from Naruto history) across specialization `s ∈ {0.3, 0.7, 1.2}` SD:

| Specialization `s` | OP Matches / Player | Independent Spearman | Global-Only Spearman | Hybrid (`Global + Offset`) Spearman | 8-Veteran `SD` Error (Hybrid) | 8-Veteran `SD` Error (Independent) |
|---:|---:|---:|---:|---:|---:|---:|
| 0.3 | 5 | 0.5779 | **0.6991** | 0.6353 | **0.6677** | 0.8219 |
| 0.3 | 10 | 0.6998 | **0.7554** | 0.6869 | **0.7180** | 0.7719 |
| 0.3 | 20 | 0.7844 | **0.8158** | 0.7609 | 0.6076 | **0.5870** |
| 0.3 | 40 | 0.8798 | **0.8857** | 0.8256 | 0.5183 | **0.4475** |
| 0.7 | 5 | 0.5556 | **0.6297** | 0.5990 | **0.6553** | 0.7960 |
| 0.7 | 10 | 0.6881 | **0.7413** | 0.6967 | **0.6725** | 0.6999 |
| 0.7 | 20 | 0.8170 | **0.8370** | 0.7996 | 0.5964 | **0.5504** |
| 0.7 | 40 | 0.8792 | **0.8911** | 0.8425 | 0.5430 | **0.4514** |
| 1.2 | 5 | 0.6980 | **0.7255** | 0.7055 | **0.8592** | 0.9231 |
| 1.2 | 10 | 0.7839 | **0.8004** | 0.7617 | **0.7498** | 0.7667 |
| 1.2 | 20 | 0.8850 | **0.8862** | 0.8632 | 0.6664 | **0.6360** |
| 1.2 | 40 | **0.9386** | 0.9373 | 0.9101 | 0.5800 | **0.5351** |

### Key Conclusions
1. **Fragmentation Protection:** In small new universes (`5–10` matches/player), **Independent** ratings suffer severe cold-start error (`0.56–0.78` Spearman; `0.70–0.92 SD` 8-veteran error). Both **Global** and **Hybrid (`Global + Offset`)** outperform Independent at 5 matches/player across all specialization levels.
2. **When Independent Catches Up:** At `20–40` matches/player, **Independent** catches up and outperforms Hybrid on veteran `SD` error (`0.45–0.64` vs `0.52–0.67`), and leads at `40` matches with high specialization (`s = 1.2`: `0.9386` vs `0.9101`).
3. **Recommended Path:** Key the rating ledger by `scope` (`global` at launch), and add `universe:<id>` variance-split offsets when One Piece launches so cross-universe veterans carry prior skill without locking out universe-specific divergence.
