# Kayi Arena — Strategic Gameplay Final Validation Report

**Branch:** `research/strategic-gameplay-disclosure`  
**Baseline:** `39f230f` → `research/final_validation.py` (`34.56s` runtime)  
**Scope:** Reconciled 260-record evidence audit, paired-seed & cluster bootstrap statistical integrity, `M10_CANON` proxy analysis, and consolidated owner decision brief.

---

## 1. Evidence Audit Reconciliation (`260` Corpus = `236` Non-Held + `24` Held)

The earlier discrepancy between E0 (`pos_grade_ab_ge_2 = 0` in `initial_60`) and the 20-character sample came from **three distinct evidence schemas** across the repository:

| File | Total | Non-Held | Held | Schema | None | Stub | Structured | Verified | `>= 2` Pos Grade A/B |
|---|---:|---:|---:|---|---:|---:|---:|---:|---:|
| `naruto_evaluated_60_dataset.json` | 60 | 53 | 7 | `evidence_grade` + `verification_status` | 50 | 0 | 10 | 0 | **9** |
| `naruto_expansion_003_004_evaluated_dataset.json` | 148 | 131 | 17 | `lead` / `check` / `source_note` (ungraded) | 6 | 142 | 0 | 0 | 0 |
| `naruto_batch_005_audited_evaluations.json` | 52 | 52 | 0 | `grade` + `source_ref` + `summary` | 0 | 0 | 52 | 0 | **45** |
| **Total** | **260** | **236** | **24** | — | **56** | **142** | **62** | **0** | **54** |

*(Note: Batch 005 also tracks `10` separate held candidates in `data/naruto_batch_005_held_candidates.json`. Live production DB counts remain unverified.)*

---

## 2. Paired-Seed & Cluster Bootstrap Comparisons (`naruto_236`, `N=200` Paired Seeds = `400` Mirrored Matches)

Each seed `i` produces one paired cluster score `d_i = 0.5 * (score_fwd_i + score_rev_i)` to account for shared-seed dependence. Equivalence margin is pre-declared at `±0.05` (`[0.45, 0.55]`).

| Comparison | W / L / D | Expected Score | Effect vs `0.5` | Paired 95% CI | Cluster Bootstrap 95% CI | Equivalent (`±0.05`)? |
|---|---|---:|---:|---|---|---|
| `M0_FULL` vs `M1_RARITY` | `313 / 87 / 0` | **0.7825** | `+0.2825` | `[0.7416, 0.8234]` | `[0.7400, 0.8200]` | No |
| `M0_FULL` vs `M4_ANSWER_SHEET` | `236 / 164 / 0` | **0.5900** | `+0.0900` | `[0.5490, 0.6310]` | `[0.5450, 0.6250]` | No |
| `M0_FULL` vs `M10_CANON (q=1.00)` | `242 / 158 / 0` | **0.6050** | `+0.1050` | `[0.5618, 0.6482]` | `[0.5625, 0.6500]` | No |
| `M0_FULL` vs `M10_CANON (q=0.85)` | `314 / 86 / 0` | **0.7850** | `+0.2850` | `[0.7454, 0.8246]` | `[0.7475, 0.8225]` | No |
| `M10_CANON (q=0.85)` vs `M4_ANSWER_SHEET` | `115 / 285 / 0` | **0.2875** | `-0.2125` | `[0.2450, 0.3300]` | `[0.2475, 0.3300]` | No |
| `SKIP_ev` vs `SKIP_never` (`M0_FULL`) | `279 / 120 / 1` | **0.6987** | `+0.1987` | `[0.6555, 0.7420]` | `[0.6550, 0.7412]` | No |

---

## 3. Clarification of the `M10_CANON` Proxy

- **How `M10_CANON` works:** For each `(character, role)`, it checks the private boolean `Fit_role >= 3` and flips it with probability `1 - q`, then blends that binary observation (`3.7` if positive, `1.1` if negative) with the tier's Power prior using `SCORE-1.0` weights.
- **What `q` means:** `q = 1.00` represents **perfect binary `Fit >= 3` classification**, NOT actual human comprehension of canonical prose. It indirectly derives from private `Fit` ratings and cannot measure whether real human players extract `Fit >= 3` from 2–4 line canon dossiers within 120 seconds.

---

## 4. Consolidated Owner Decision Brief

1. **Structural Education (Role Classes, Draw Odds, Role-Win Headline):** Low risk, zero per-character authoring, supported by `+19.87 pp` EV skip edge.
2. **Post-Match Numeric Disclosure (`P0` vs `P1`):** `P0` enables single-match exact reconstruction in 4/7 roles; `M1` (`P1`) slows known-anchor reconstruction (`17.450` mean surviving hypotheses at `N=1` vs `1.675` for `P0`), though perfect secrecy in a closed roster is unachievable.
3. **Canon Dossier Rollout:** Only **54/260** corpus records currently have `>= 2` positive Grade A/B rows (`9` in Initial 60 + `45` in Batch 005), and `0` have `verified=True`. Any dossier rollout requires verification gating and human-pilot testing.
