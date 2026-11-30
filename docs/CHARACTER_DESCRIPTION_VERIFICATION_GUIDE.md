# Kayi Arena — Character Description Verification Guide

**Purpose:** Independent quality & safety gate before any authored description is marked `approved: true` in `data/audit/public_character_info_candidates.json`.  
**Policy:** Generated descriptions are **never** auto-approved or auto-published.

---

## 1. Per-Submission Verification Checklist

For every item in a Claude agent's submission JSON:

- [ ] **Exact Identity Match:** `character_id` and `character_name` match `CHARACTER_DESCRIPTION_BATCH_MANIFEST.json` verbatim.
- [ ] **Word Count Bounds:** `proposed_description` is **15–30 words** (reject `<12` or `>34` words).
- [ ] **Style 1 Compliance:** Simple, natural English; focuses on recognizable **abilities, techniques, weapons, and combat capabilities**; reads cleanly on both Arena Draft Card and `/info`.
- [ ] **No Bio / Era / Version Leakage:** Contains no origin story, plot summary, chapter numbers, or `"War-era"` / `"Post-Timeskip"` boilerplate.
- [ ] **No Rating / Role Leakage:** Contains zero numerical ratings, power tiers, or recommended role names (`Captain`, `Strategist`, `Attacker`, `Tank`, `Assassin`, `Support`, `Healer`).
- [ ] **No Hype Adjectives:** Free of puffery (`legendary`, `unstoppable`, `godlike`, `almighty`, `fearsome`).
- [ ] **Canonical Incarnation Fidelity:** Matches `selected_canonical_incarnation` (e.g., no *Baryon Mode* on War-era Naruto; no *Gear 5* if excluded by incarnation).
- [ ] **Source Grounding & Honest Gaps:** `supporting_references` is non-empty for verified claims; any `unresolved_claims` are resolved or the character remains `verification_status: "unverified"`, `approved: false`.
- [ ] **HTML Safety:** Plain text only (no raw `<`, `>`, `&` markup tags).

---

## 2. Batch-Level Rejection Triggers

Reject and return a batch for revision if:
1. Missing or duplicated `character_id` entries compared to the batch manifest.
2. More than 10% of entries contain bio/plot filler instead of abilities.
3. Any entry invents abilities not present in canonical sources.
4. Any One Piece candidate is mixed into a Naruto batch or marked for premature publication.
