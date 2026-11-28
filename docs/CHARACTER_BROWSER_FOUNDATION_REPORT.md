# Kayi Arena — Character Catalogue Infrastructure 1.0 Report

**Feature Branch:** `feature/character-browser-foundation` (integrated into `main`)  
**Scope:** Public Character Browser backend, allowlisted read-only models, multi-universe & rarity queries, Unicode-safe search, snapshot-bound pagination, SQLite & MongoDB indexes, artwork delivery caching/invalidation, `/list` integration, benchmarks, and tests.

---

## 1. Actual Current Roster State
- **Live Production Database:** **Unavailable / Unverified** in this workspace (`data/kayi_arena.sqlite3` absent; no `.env` or `MONGODB_URI` configured). Live production published counts, active dataset versions, pending counts, and held counts cannot be verified without production database credentials.
- **Naruto Repository & Staging Evidence (`main`):**
  - Initial 60 (`data/naruto_initial_60_ka_import.json`): **60** records (including **7** held in reconstructed snapshot).
  - Batches 003–004 (`data/naruto_expansion_003_004_ka_import.json`): **131** importable evaluations (**148** total records, **17** held).
  - Reconstructed non-Held draft roster (initial 60 + Batches 003–004): **184** unique characters (not verified published in live production).
  - Batch 005 (`data/naruto_batch_005_catalogue.json` / `held_candidates` / `production_verification`): **62** candidates researched, **52** importable audited evaluations, **10** held candidates, **0** ID overlap with reconstructed 184-character roster.
  - Expected reconstructed Naruto roster if Batch 005 is approved & published: **236** (`184 + 52`).
- **One Piece Research (`content/one-piece-batch-001` branch only; NOT on `main`):**
  - `226` candidates researched across Batches 001–003, `183` research/evaluation-ready, `43` insufficient evidence, `215` artwork-valid, `0` approved, `0` published. One Piece remains inactive and unpublished.

## 2. Published vs. Imported vs. Held Counts
| Category | Naruto (Repo/Staging Evidence) | One Piece (`content/one-piece-batch-001`) | Live Production DB |
|---|---:|---:|---|
| Research / Catalogue Candidates | 60 + 148 + 62 = 270 | 226 | Unverified |
| Importable Evaluated Records | 184 (reconstructed) + 52 (Batch 005) | 183 (research-ready) | Unverified |
| Imported to Staging (Batch 005) | 62 catalogue / 52 evaluations | 0 on `main` | Unverified |
| Published Characters | Unverified in live DB | 0 | Unverified |
| Draftable Characters | Unverified in live DB | 0 | Unverified |
| Held / Excluded Candidates | 7 (init) + 17 (003–004) + 10 (005) | 43 insufficient evidence | Unverified |
| Artwork Availability (Batch 005) | 62/62 valid (63 images, 0 invalid/dup) | 215/226 valid | Unverified |

## 3. Naruto Batch 005 Reconciliation
- Verified from `data/naruto_batch_005_integration_result.json` and `data/naruto_batch_005_production_verification.json`:
  - **62** catalogue candidates imported to staging (`naruto_batch_005_staging.sqlite3`); **52** audited evaluations applied; **10** Held candidates preserved without placeholder numerical scores.
  - Duplicate catalogue import blocked (`duplicate_catalogue_import_blocked: true`); `0` overlap with the reconstructed 184-character roster.
  - Technical artwork checks passed (`62/62` candidates, `63` valid images, `0` missing/invalid/duplicates), while visual identity & redistribution rights remain pending owner review.
  - No unauthorized publication or rating alteration was performed.

## 4. Public Catalogue Eligibility Rules
- Implemented in `app/database/browser.py` (`CharacterBrowserService`):
  - Only **active** universes (`universe.active == True`) with a published dataset of `dataset_kind` (`DatasetKind.PRODUCTION` by default) are visible.
  - Within that published dataset:
    - `RecordStatus.APPROVED` **and** `entry.status is EvaluationStatus.APPROVED` → `PublicAvailabilityStatus.DRAFT_ELIGIBLE` (`draft_eligible = True`).
    - Otherwise (in published dataset but reopened/not approved) → `PublicAvailabilityStatus.TEMPORARILY_UNAVAILABLE` (`draft_eligible = False`).
  - Unpublished (`DRAFT`, `REVIEW`, `APPROVED` not in published dataset), Held, inactive-universe, and research-only records are **never** exposed.

## 5. Data Model & Response Contracts
- Added read-only frozen models in `app/database/browser.py`:
  - `PublicArtworkRef`, `PublicCharacterSummary`, `PublicCharacterDetail`, `PublicUniverseSummary`, `CollectionStatistics`, `CataloguePageResult`, `PublicAvailabilityStatus`.
  - `PUBLIC_CHARACTER_ALLOWLIST` strictly controls `to_public_dict()` output.
  - Private fields (`power`, `fit`, `scores`, `evidence`, `source_references`, `revision_ref`, `scoring_version`, internal `status`) are excluded by design.

## 6. Available Repository Methods
- Added to both `CharacterDatabase` (`app/database/repository.py`) and `MongoCharacterDatabase` (`app/database/mongo_repository.py`):
  - `get_character_entries_by_ids(character_ids)` — chunked batch lookup (`IN` / `$in`, size 500), eliminating N+1 queries.
  - `list_published_versions(universe_id, *, kind=DatasetKind.PRODUCTION)` — newest-first published dataset versions.
  - `list_published_dataset_entries(dataset_version, *, rarity=None)` — indexed SQLite `INNER JOIN` on `published_dataset_records` + `characters`, and batch `$in` + stored `rarities` filter in MongoDB.

## 7. Search Architecture
- `normalize_search_text`: `NFKC` + `NFKD` combining-mark strip + `casefold()` + whitespace collapse.
- Zero regex usage (immune to ReDoS / special-character crashes); query bounded to `MAX_SEARCH_QUERY_LENGTH = 64` and `MAX_SEARCH_RESULTS = 200`.
- Exact-first deterministic ranking: exact name (0) → exact alias (1) → exact name+version (2) → prefix name (3) → prefix alias (4) → token prefix (5) → substring name (6) → substring alias (7) → substring version (8), tie-broken by `(norm_name, norm_version, character_id)`.

## 8. Filtering & Pagination Architecture
- Rarity filtering supports `All`, `Common`, `Uncommon`, `Rare`, `Epic`, `Legendary` using canonical `RARITY_TIERS` and `RARITY_EMOJIS`.
- `browse_characters` and `search_characters` return `CataloguePageResult` with `page`, `page_size` (configurable 1–50), `total_pages`, `total_matching`, `has_prev`, `has_next`, `catalogue_version`, and per-item `item_tokens`.
- `get_character_detail(..., expected_catalogue_version=..., selection_token=...)` rejects stale numbered selections after dataset updates.

## 9. Artwork Handling
- Upgraded `CharacterMediaResolver` in `app/telegram/media.py` (preserving gameplay Action Card behavior):
  - Bounded LRU `_memory_cache` (`OrderedDict`, default `max_memory_cache=512`).
  - `invalidate_character_cache(entry)` evicts memory LRU, legacy `media_cache`, and `media_assets` entries.
  - `resolve_browser_artwork_async(...)` enforces bounded concurrency (`asyncio.Semaphore`) and timeout (`timeout=5.0`), returning `ArtworkResolutionResult`.
  - `inspect_artwork_bytes(...)` validates format, dimensions, and SHA-256 without conflating technical validity with visual identity/rights.

## 10. Performance Measurements (Isolated SQLite Benchmarks)
| Dataset | Cold Index | Universe Counts | Rarity Filter | Exact Search | Partial Search | Pagination | Detail Lookup | 8 Concurrent Searches |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `naruto_184` | 70.16 ms | 0.37 ms | 0.51 ms | 2.17 ms | 2.24 ms | 0.62 ms | 0.19 ms | 22.64 ms |
| `naruto_184 + op_183` | 119.90 ms | 0.40 ms | 0.47 ms | 1.98 ms | 2.92 ms | 0.87 ms | 0.36 ms | 20.48 ms |
| `synth_1000` | 164.44 ms | 0.25 ms | 0.54 ms | 6.16 ms | 3.62 ms | 0.77 ms | 0.10 ms | 46.00 ms |
| `synth_5000` | 1463.14 ms | 0.23 ms | 1.96 ms | 31.44 ms | 34.50 ms | 7.25 ms | 0.22 ms | 285.05 ms |

## 11. Security & Visibility Rules
- Allowlist serialization only; private ratings, Fit vectors, evidence, and unpublished/held/inactive records are unreachable from `CharacterBrowserService`.
- Cross-universe lookups (`universe_id` mismatch) and stale `selection_token` / `catalogue_version` callbacks return `None`.

## 12. Focused & Full Test Results
- **Focused Browser Foundation Suite (`tests/test_character_browser_foundation.py`):** **5 passed in 39.68s** (SQLite visibility, allowlist, Unicode/aliases/version search, pagination snapshots, artwork LRU/invalidation/timeout, 5,000-character synthetic benchmark, and MongoDB compatibility).
- **Full Repository Regression Suite (`pytest tests -v --tb=short`):** **236 passed in 296.62s (0:04:56)**, 0 failed, 0 skipped.
- **CodeRabbit CLI Review:** Completed (`coderabbit review --agent --uncommitted`), all 3 minor findings across the two review passes resolved (`asyncio.wait_for` covering semaphore wait + legacy `media_cache` invalidation in `app/telegram/media.py`, and stored `rarities` filtering in `app/database/mongo_repository.py`).

## 13. Known Limitations
- Live production MongoDB Atlas / SQLite database counts are unverified in this workspace (no live DB credentials).
- In-memory SQLite (`check_same_thread=True`) requires queries on the owning thread/event loop; MongoDB Atlas and file-backed multi-connection deployments support multi-thread access.

## 14. Example Integration Calls
See `docs/CHARACTER_BROWSER_INTEGRATION_GUIDE.md` for verified Python calls and actual JSON responses captured from isolated fixtures.

## 15. Remaining UI-Only Implementation Tasks
- Design and approve the Telegram UI 2.0 Character Browser screens (search prompt, rarity filter bar, paginated inline list with item detail buttons, and Character Info Card photo/text layout).
- Wire those approved Telegram handlers to `coordinator.browser_service` and `coordinator.media_resolver.resolve_browser_artwork_async`.
