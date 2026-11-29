# Kayi Arena — Character Information Technical Feasibility

**Branch:** `research/canonical-information-foundation`  
**Pilot Dataset:** [`canonical_information_pilot_dataset.json`](../data/audit/canonical_information_pilot_dataset.json) (`14` representative records across Naruto & One Piece)

---

## 1. Pilot Authoring Pipeline (`14` Characters, 5-Layer Separation)

[`canonical_information_foundation.py`](../scripts/canonical_information_foundation.py) executes a 5-layer separation (`A` Original Private → `B` Normalized Private `NORM-EVIDENCE-1.0` → `C` Candidate Public Statements → `D` Verification/Lint Metadata → `E` Publication Eligibility) in **`1.051s`** across 14 characters:
- **Naruto (6):** `naruto_uzumaki` (versatile), `tsunade` (healer), `shikamaru_nara` (strategist), `tenten` (weak/limited), `ebisu` (Batch 005 weak), `hagoromo_otsutsuki` (held).
- **One Piece (8):** `one_piece_monkey_d_luffy` (versatile), `one_piece_tony_tony_chopper` (healer), `one_piece_law` (healer/strategist), `one_piece_buggy` (weak/gimmick), `one_piece_braham` (supplemental verified), `one_piece_bello_betty` (pending remap), `one_piece_oars` (version policy held), `one_piece_rocks_d_xebec` (held).

**Feasibility Conclusion:** Existing research (`capability_summary` + `demonstrated_abilities`) is **directly reusable** to draft concise 1–3 statement public summaries without runtime AI generation or external APIs, and without deriving text mechanically from `Power` or `Fit` thresholds.

---

## 2. Information Leakage Linting (`lint_public_statement`)

Automated checks implemented and verified in [`canonical_information_foundation.py`](../scripts/canonical_information_foundation.py):
- **Negative Control Test:** `"Attacker 5: Top-tier character, score 95/100, sha256=abc, never fought."` triggered `EMBEDDED_EVAL_TAG`, `EXACT_RATING_NUMBER`, `RATING_DERIVED_ADJECTIVE`, `UNSUPPORTED_NEGATIVE_CLAIM`, and `PRIVATE_METADATA_EXPOSURE`.
- **Pilot Result:** **0** rating/metadata leakage findings across all 14 pilot records; `UNVERIFIED_OR_DISPUTED_CLAIM` correctly fired on records whose `verification_status` remains `unverified` (not auto-upgraded).

---

## 3. Character Browser Allowlist & Technical Integration Options

Inspecting [`app/database/browser.py`](../app/database/browser.py) (`PUBLIC_CHARACTER_ALLOWLIST`, lines 52–67):
- **Existing Allowlist:** `character_id`, `name`, `canonical_version`, `aliases`, `universe_id`, `universe_name`, `universe_emoji`, `rarity`, `rarity_emoji`, `availability`, `draft_eligible`, `dataset_version`, `artwork`, **`description`**.
- **Strict Separation Preserved:** `power`, `fit`, `scores`, `evidence`, and `source_references` are **absent** from `PUBLIC_CHARACTER_ALLOWLIST`.
- **Integration Path (No Runtime AI):**
  1. **Character Archive / Details:** Render owner-approved `description` (1–3 concise factual statements) directly from the published `DatasetRecord` / `CharacterEntry.description` cached by `dataset_version`.
  2. **Draft Action Card & Post-Match Learning:** Read the same version-pinned `description` snapshot so historical matches and post-match review remain consistent with the dataset version active when the match was played.
  3. **Zero Runtime External Dependencies:** All public text is authored, linted, and frozen offline at dataset publication time.
