# Canonical Content Coverage Report (Phase C)

**Pipeline:** [`prepare_public_character_content.py`](../scripts/prepare_public_character_content.py)  
**Output Package:** [`public_character_info_candidates.json`](../data/audit/public_character_info_candidates.json)

---

## 1. Coverage Summary (Naruto & One Piece Kept Separate)

| Roster | Total Candidates | Reusable Research Available | Needs Additional Research | Verified (`approved`) |
|---|---:|---:|---:|---:|
| **Naruto (Non-Held)** | 236 | **192** | 44 | 0 *(unverified until owner/curator review)* |
| **One Piece Audited (`162c4c9`)** | 178 | **178** | 0 | 0 *(unpublished; One Piece not activated)* |

## 2. Safety Guarantees
- All `Role Fit:` / `Power:` tags are stripped by `_clean_text` and original rating-free `research.json` profiles (`naruto_batch_005_research.json`, `one_piece_batch_001_003_research.json`) are reused first.
- `verification_status` remains `"unverified"` and `approved` remains `False` across all generated candidates—no unverified information is auto-marked verified.
- Public UI (`Draft Card`, `Battle Breakdown`, `Character Profile`) only renders `PublicCharacterInfo` when `approved=True`, falling back cleanly to neutral/metadata-only copy otherwise.
