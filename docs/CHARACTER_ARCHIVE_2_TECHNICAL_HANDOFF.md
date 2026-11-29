# Character Archive 2.0 — Technical Handoff

**Foundation Inspected:** `app/database/browser.py` (`CharacterBrowserService`, `PUBLIC_CHARACTER_ALLOWLIST`)  
**Rosters Covered:** Reconstructed Naruto (`236`) & Audited One Piece Staging (`178` from `162c4c9` / `22299b3`).

---

## 1. Reusable Components (`app/database/browser.py`)

`CharacterBrowserService` already implements and tests:
- **Public Allowlist (`PUBLIC_CHARACTER_ALLOWLIST`):** `character_id`, `name`, `canonical_version`, `aliases`, `universe_id`, `universe_name`, `universe_emoji`, `rarity`, `rarity_emoji`, `availability`, `draft_eligible`, `dataset_version`, `artwork`, `description` (zero `power`, `fit`, `scores`, or `evidence`).
- **Universe Selection (`list_public_universes`):** Hides inactive universes and universes without a published `PRODUCTION` dataset (verified in `22299b3` for One Piece `178`).
- **Rarity Filtering, Search & Deterministic Pagination:** `normalize_search_text` (NFKC/NFKD diacritic-insensitive), `DEFAULT_PAGE_SIZE = 8`, `MAX_PAGE_SIZE = 50`, `MAX_SEARCH_RESULTS = 200`, and `make_selection_token` callback tokens.
- **Dataset-Aware Caching:** Invalidates automatically when `dataset_version` changes.

## 2. Remaining Development Needed for Character Archive 2.0

1. **Telegram UI Screens & Callbacks (Not Yet Implemented):** Wire `/list` handlers and inline keyboards to `CharacterBrowserService` (universe picker, rarity filter pills, pagination buttons, search prompt, character detail card with artwork + approved `description`).
2. **Optional Capability Search:** Extend `normalize_search_text` index in `CharacterBrowserService` to optionally match keywords in approved `description` (once `NORM-EVIDENCE-1.0` public copy is approved).
3. **One Piece Artwork Clearance:** `178/178` One Piece staging candidates have technically valid artwork (`22299b3`), but `0/178` have visual identity or publication rights cleared before production activation.
