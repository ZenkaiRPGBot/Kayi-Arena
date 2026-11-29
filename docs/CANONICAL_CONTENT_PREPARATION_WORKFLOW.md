# Kayi Arena — Canonical Content Preparation Workflow & Effort Projections

**Branch:** `research/canonical-information-foundation`  
**Source Data:** [`canonical_evidence_inventory_and_coverage.json`](../data/audit/canonical_evidence_inventory_and_coverage.json), [`canonical_information_pilot_dataset.json`](../data/audit/canonical_information_pilot_dataset.json)

---

## 1. Measured Pilot Effort vs. Full-Roster Projections

### 1.1 Measured Pilot Metrics (`14` Characters)
- **Automated Normalization + Linting Runtime:** `1.051s` total for 14 characters (`~0.075s / character` compute).
- **Schema Conversion Complexity:** Low for `one_piece_batch_001_003_research.json` and `naruto_batch_005_research.json` (clean `demonstrated_abilities` arrays); medium for `one_piece_audited_candidate_dataset.json` (requires stripping `Role Fit:` tags from `evidence[].summary` or joining back to original research); high for `naruto_expansion_003_004_evaluated_dataset.json` (`142` ungraded stubs).

### 1.2 Full-Roster Projections *(Projected — Not Measured at Scale)*

| Roster Segment | Count | Reuse Potential | Projected Human Review + Authoring Effort | Common Blockers |
|---|---:|---|---|---|
| **One Piece Audited (`178`)** | 178 | **High (100% have unattached research)** | ~2–4 min/char (**6–12 hrs** total) | Primary chapter verification (`0` verified), stripping eval tags if using eval export |
| **Naruto Batch 005 (`52`)** | 52 | **High (`52/52` structured + research)** | ~2–4 min/char (**2–3.5 hrs** total) | Primary verification flag = `unverified` |
| **Naruto Initial 60 (`53` non-held)** | 53 | **Low (`10` structured, `50` none)** | ~6–12 min/char (**5–10 hrs** total) | `50` records lack structured evidence in eval export |
| **Naruto Exp 003–004 (`131` non-held)** | 131 | **Low (`142` stubs, `6` none)** | ~8–15 min/char (**17–33 hrs** total) | Ungraded stubs (`lead`/`check`/`source_note`) lack full capability prose |
| **One Piece Supplemental Verified (`11`)** | 11 | **High** | ~3–5 min/char (**0.5–1 hr** total) | `2` pending identity remaps (`Belo Betty`, `Streusen`), `3` missing artwork |

---

## 2. Recommended Future Research Workflow (Zero Duplicate Work)

1. **Author Rating-Free Capability Statements First:** During Stage 01 character research, require `demonstrated_abilities` and `capability_summary` to be written **without** Role/Power tags (`SCORE-1.0` agnostic).
2. **Normalize Once into `NORM-EVIDENCE-1.0`:** Both private evaluators (Stage 02) and public copy authors (post-approval) consume the same normalized private evidence store without re-researching the character.
3. **Run `lint_public_statement` Before Human Review:** Automatically catch accidental rating leaks, private metadata keys, and unverified-only statements before human sign-off.
4. **Freeze Into `description` at Dataset Publication:** Publish approved public copy inside `PUBLIC_CHARACTER_ALLOWLIST` pinned to `dataset_version`.
