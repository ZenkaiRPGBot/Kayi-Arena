# Kayi Arena — Character Description Review Studio Guide

**Studio File:** `docs/CHARACTER_DESCRIPTION_REVIEW_STUDIO.html`  
**Builder Script:** `scripts/build_review_studio.py`  
**Export Schema:** `docs/REVIEW_DECISIONS_EXPORT_SCHEMA.json`  
**Scope:** All `414` staged character descriptions (`236` Naruto + `178` One Piece)

---

## 1. Opening & Using the Studio

1. Open `docs/CHARACTER_DESCRIPTION_REVIEW_STUDIO.html` directly in any modern browser (Chrome, Edge, Firefox, Safari). No backend server or internet connection is required for reviewing, filtering, or exporting.
2. Switch between **Naruto (236)**, **One Piece (178)**, or **All (414)** using the top universe tabs.
3. Filter and locate entries using:
   - **Search:** Matches `character_name` or `character_id`.
   - **Sort:** Name `A–Z`, Name `Z–A`, Batch Order, or Word Count High–Low.
   - **Batch Selector:** Filters to a specific batch (`naruto-desc-batch-001`..`009` or `one_piece-desc-batch-001`..`007`).
   - **Verification / Review State:** Filter by Owner review status (`Pending`, `Approved`, `Revision Requested`, `Flagged for Research`) or by Independent Audit status (`Verified` vs `Pending`).
   - **Quality Checks:** Surface characters flagged by automated heuristics (`Any Quality Flag`, `Excluded Fatal / High-Risk`, `Transformation Check`, `Power-Scaling / Wording`, `Anime / Game Exclusion Note`, `Incarnation / Sparse Evidence`).

---

## 2. Inspecting & Recording Owner Decisions

Selecting any card opens the right-hand **Inspector**:
- **Artwork & Identity:** Displays available character artwork (with monogram fallback if offline or missing), `character_id`, universe, batch ID, word count, and staging status (`approved: false`).
- **Verification Separation:** Explicitly distinguishes **Author Verification**, **Independent Audit** (`independently_verified` for Naruto `001–002`; `pending_owner_or_external_audit` for Naruto `003–009` and One Piece `001–007`), and **Owner Decision**.
- **Telegram Surface Previews:** Shows how the description renders in both `/info <name>` and the **Arena Draft Card** without exposing hidden character ratings, role-fit values, or numerical evaluation data.
- **Owner Controls:** Click **Approve**, **Request Revision**, **Flag for Research**, or **Clear**. Optionally add an **Owner Note** or **Suggested Replacement Text** (which updates the Telegram previews live).
- **Local Persistence:** Decisions save automatically in `localStorage` under `kayi_arena_desc_review_studio_v1`.

---

## 3. Exporting Decisions & Publication Safety

- Click **Export Decisions JSON** in the top bar to download `kayi_arena_description_review_decisions_YYYY-MM-DD.json` conforming to `docs/REVIEW_DECISIONS_EXPORT_SCHEMA.json`.
- **Non-Publishing Guarantee:** The studio is strictly read-only against repository files (`auto_publish: false`). Exporting owner decisions never modifies `data/audit/public_character_info_candidates.json`, never sets `approved: true`, and never alters ratings, rarity, scoring, or artwork.
- To regenerate the HTML after future batch updates, run:
  ```bash
  python scripts/build_review_studio.py
  ```
