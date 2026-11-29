# Kayi Arena — Strategic Gameplay & Information Disclosure Research Report

**Branch:** `research/strategic-gameplay-disclosure` (isolated from `main` & `feature/competitive-integrity-foundation`)  
**Scope:** Empirical evaluation of information-disclosure regimes, mathematical score reconstruction, and strategic decision policies on authoritative Naruto evaluation datasets. All experiments are strictly isolated in `research/` and do not modify production gameplay or ratings.

---

## 1. Datasets Tested (Explicit Identification)
1. **`naruto_60`** (`53` non-held evaluated records from `data/naruto_evaluated_60_dataset.json`, `sha256` prefix `fbb3a9ce5a35de5b`).
2. **`naruto_184`** (`184` non-held evaluated records: `naruto_evaluated_60_dataset.json` + `naruto_expansion_003_004_evaluated_dataset.json`, `sha256` prefix `f2042e06481f7b96`).
3. **`naruto_236`** (`236` non-held evaluated records: `naruto_184` + `52` audited evaluations from `data/naruto_batch_005_audited_evaluations.json`, `sha256` prefix `d0ec08ded28f90d5`).

All scoring uses canonical `SCORE-1.0` (`app.scoring.score_record`), drafting uses `app.engine` (`start_draft`, `shuffle`, `skip_character`, `assign_role`, `SeededDrawSource`), and match resolution uses `app.resolution.adapter.resolve_completed_draft`.

---

## 2. Mathematical Reconstruction Results

| Metric | `naruto_60` (53) | `naruto_184` (184) | `naruto_236` (236) |
|---|---:|---:|---:|
| Power-from-Rarity Mode Accuracy | **90.57%** | **85.33%** | **73.31%** |
| Role Score MAE — `rarity_only` | 10.392 | 9.619 | 9.956 |
| Role Score MAE — `power_only` | 9.469 | 8.710 | 8.333 |
| Role Score MAE — `fit_band_only` (0-1 / 2-3 / 4-5) | 5.050 | 6.415 | 7.600 |
| Role Score MAE — `rarity_and_fit_band` | 3.146 | 4.146 | 4.804 |
| Role Score MAE — `fit_only` (0-5) | **2.731** | **3.100** | **3.423** |

**Key Observations:**
- Because `SCORE-1.0` weights Role Fit at 60%–85% across the 7 roles, disclosing `fit_only` (0–5) allows reconstruction of exact role scores within **2.73–3.42 MAE** (out of 100).
- Disclosing `power_only` leaves **8.33–9.47 MAE** because Power alone does not distinguish role specialization.
- As the roster expands (`60 → 184 → 236`), Power-from-Rarity mode accuracy drops from **90.57%** to **73.31%**, meaning Rarity becomes a noisier proxy for raw Power in larger pools.

---

## 3. Tournament Simulation Results (400 Mirrored Matches per Cell = 15,600 Drafts)

Each experiment runs 200 paired seeds in both seat orders (`A=P1, B=P2` and `A=P2, B=P1` with identical `SeededDrawSource`), eliminating first-turn bias.

### 3.1 Skill Expression Under `FULL_CURRENT` vs `RANDOM`
| Matchup (`naruto_236`) | P1 Win | P2 Win | Draw | P1 Mean Score | P2 Mean Score |
|---|---:|---:|---:|---:|---:|
| `GREEDY_MAX_SCORE` vs `RANDOM` | **92.5%** | 7.5% | 0.0% | 407.4 | 272.4 |
| `EXPECTED_VALUE_MATCHUP` vs `RANDOM` | **91.7%** | 8.3% | 0.0% | 394.0 | 272.2 |
| `OPPONENT_COUNTER` vs `RANDOM` | **90.5%** | 9.5% | 0.0% | 367.0 | 273.1 |

### 3.2 Full Disclosure vs Partial Disclosure (Matched Policy: `EXPECTED_VALUE_MATCHUP` on Both Sides, `naruto_236`)
| Asymmetric Comparison | Full Info Win | Restricted Info Win | Draw | Full Mean Score | Restricted Mean Score |
|---|---:|---:|---:|---:|---:|
| `full_vs_identity_only` | **92.2%** | 7.7% | 0.0% | 397.7 | 278.2 |
| `full_vs_power_only` | **86.0%** | 14.0% | 0.0% | 396.2 | 320.5 |
| `full_vs_rarity_only` | **80.0%** | 20.0% | 0.0% | 394.9 | 337.5 |
| `full_vs_fit_bands` | **61.8%** | 38.0% | 0.3% | 392.8 | 389.7 |
| `full_vs_fit_only` | **50.5%** | 49.5% | 0.0% | 391.7 | 393.4 |
| `full_vs_hidden_opponent` | 42.7% | **57.3%** | 0.0% | 390.6 | 415.9 |

### 3.3 Symmetric Skill Retention Under Restricted Disclosure vs `RANDOM` (`naruto_236`)
| Symmetric Regime | Heuristic Win | Random Win | Heuristic Mean Score | Random Mean Score |
|---|---:|---:|---:|---:|
| `FIT_TIERED_BANDS` vs `RANDOM` | **91.7%** | 8.0% | 390.1 | 271.5 |
| `RARITY_ONLY` vs `RANDOM` | **75.2%** | 24.7% | 340.3 | 273.3 |

---

## 4. Reproducible Artifacts & Checkpoints
- `research/datasets.py` — Authoritative Naruto dataset loader.
- `research/policies.py` — 7 disclosure regimes & 5 strategic decision policies.
- `research/reconstruction.py` — Mathematical reconstruction & error analysis.
- `research/simulator.py` — Mirrored paired-seed tournament runner using `app.engine` & `app.resolution`.
- `research/run_experiments.py` — Reproducible CLI runner.
- `research/results/{naruto_60,naruto_184,naruto_236}_checkpoint.json` & `research/results/summary_results.json` — Preserved sanitized experimental outputs.
