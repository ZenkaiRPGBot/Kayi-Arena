# Kayi Arena — Canonical Evidence Normalization Report

**Branch:** `research/canonical-information-foundation`  
**Baselines:** Strategic Gameplay Final Validation (`08cd702`), One Piece Evaluation Audit (`162c4c9`), One Piece Supplemental Verification (`9407a49`), One Piece Research (`b6e4493a`).  
**Machine-Readable Artifacts:** [`canonical_evidence_schema_v1.json`](../data/audit/canonical_evidence_schema_v1.json), [`canonical_evidence_inventory_and_coverage.json`](../data/audit/canonical_evidence_inventory_and_coverage.json)

---

## 1. Concise Owner Decision Brief

1. **Do NOT expose `evidence[].summary` from evaluation exports:** **178 / 178 (100%)** of `one_piece_audited_candidate_dataset.json` records contain embedded evaluation tags (e.g., `Assassin 4:`, `Attacker 2:`) inside `evidence[].summary`.
2. **Existing Research Can Be Reused Without Re-Researching Everything:** **178 / 178 (100%)** of audited One Piece candidates and **62** Naruto Batch 005 records already have clean, rating-free `capability_summary` + `demonstrated_abilities` in their **original research files** (`one_piece_batch_00{1,2,3}_research.json`, `naruto_batch_005_research.json`)—not attached to the latest evaluation exports.
3. **Where New Canonical Research Is Genuinely Needed:** Naruto Expansion 003–004 (`142` ungraded stubs, `6` none) and Initial 60 (`50` none) have little/no attached structured evidence in their evaluation files (`naruto_expansion_003_004_evaluated_dataset.json`, `naruto_evaluated_60_dataset.json`) and require targeted extraction or new research.
4. **Verification Gate:** Zero records across Naruto (`260`) and One Piece (`178`) carry `verified=True` primary manga verification. The proposed `NORM-EVIDENCE-1.0` schema strictly preserves original grades/flags and blocks unverified claims from public release until human-reviewed.
5. **Browser Integration Is Low-Risk:** `PUBLIC_CHARACTER_ALLOWLIST` in [`app/database/browser.py`](../app/database/browser.py) already includes `"description"` and excludes `power`, `fit`, `scores`, `evidence`, and `source_references`.

---

## 2. Full Evidence Source Inventory

### 2.1 Naruto Corpus (`260` + `6` Separate Held)
*(Reconciled with `08cd702`:)*

| Source File | Total | Held | None | Stub | Structured | Verified | Unattached Research |
|---|---:|---:|---:|---:|---:|---:|---|
| `naruto_evaluated_60_dataset.json` | 60 | 7 | 50 | 0 | 10 | 0 | — |
| `naruto_expansion_003_004_evaluated_dataset.json` | 148 | 17 | 6 | 142 | 0 | 0 | — |
| `naruto_batch_005_audited_evaluations.json` | 52 | 0 | 0 | 0 | 52 | 0 | `62` profiles in `naruto_batch_005_research.json` (incl. `6` separate held) |

### 2.2 One Piece Corpus (`178` Audited + `5` Held + `43` Supplemental)

| Source | Total | Structured Evidence | Embedded Eval Tags | Unattached Research (`b6e4493a`) | Verified Primary Manga |
|---|---:|---:|---:|---:|---:|
| `162c4c9:one_piece_audited_candidate_dataset.json` | 178 | 178 | **178 (100%)** | **178 (100%)** | 0 |
| `162c4c9:one_piece_audit_held_records.json` | 5 | — | — | 5 | 0 |
| `9407a49:one_piece_supplemental_evidence_audit.json` | 43 | — | — | — | 11 verified supplemental / 32 held-insufficient-excluded |

---

## 3. Proposed Normalized Schema (`NORM-EVIDENCE-1.0`)

Defined in [`canonical_evidence_schema_v1.json`](../data/audit/canonical_evidence_schema_v1.json):
- **Identity & Version:** `evidence_id`, `character_id`, `universe_id`, `canonical_name`, `canonical_version`, `canon_policy`.
- **Source & Quality:** `source_title`, `source_location`, `source_quality` (`primary_manga`, `inspected_secondary_wiki`, `unverified_stub`, `missing`).
- **Capability & Attribution:** `demonstrated_capability` (rating-free), `attribution` (`self_demonstrated`, `companion_or_tool`, `external_boost_excluded`, `disputed_or_unclear`).
- **Verification & Provenance:** `verification_status` (`confirmed`, `unverified`, `disputed`, `missing`), `provenance` (`origin_file`, `origin_schema`, `original_grade`, `original_verification_flag`, `raw_excerpt_ref`).
- **Non-Mutation Rule:** Original evidence and grades are never overwritten or auto-upgraded.
