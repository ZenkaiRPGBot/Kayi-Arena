# One Piece Pre-Publication Staging Validation Report

**Branch:** `content/one-piece-staging-validation`  
**Audit Baseline:** `content/one-piece-evaluation-audit` (`162c4c9`)  
**Artwork Source Commit:** `content/one-piece-batch-001` (`b6e4493a76eba48a3e5497ed8d623dc3a4d8143a`)  
**Status:** Staging & fixture validation passed; **production database untouched**.  
**Artifact:** [`one_piece_staging_validation_results.json`](../data/audit/one_piece_staging_validation_results.json)

---

## 1. Engine & Scoring Compatibility (`SCORE-1.0`, `RARITY-0.2`, `RES-1.0`)

All 178 independently audited One Piece candidates were validated directly against the production application modules:
- **Scoring & Rarity:** `app.scoring.score_record`, `classify_rarity_v02`, and `build_signed_manifest` validated all 178 unique `character_id` entries, all 7 role ratings (`captain`, `strategist`, `attacker`, `tank`, `assassin`, `support`, `healer`), exact score derivation, and exact rarity tier classification.
- **Drafting & Resolution:** `app.engine` (`start_draft`, `shuffle`, `skip_character`, `assign_role`, `SeededDrawSource`) and `app.resolution.resolve_completed_draft` executed 2,000+ simulated matches and an end-to-end `MatchManager` lifecycle with zero engine or resolution errors.

---

## 2. Isolated SQLite Staging & Persistence Verification

Using an isolated in-memory `CharacterDatabase(":memory:")` and `SqliteMatchStore(":memory:")`:
1. **First Import (`KA-IMPORT-1.0`):**
   - `import_catalogue_batch`: imported **178** characters in `draft` status.
   - `import_evaluation_batch`: imported **178** evaluations.
2. **Duplicate & Idempotency Checks:**
   - Re-running `import_catalogue_batch` cleanly rejected duplicates with `DatabaseErrorCode.CHARACTER_EXISTS` and left the database count unchanged at **178** (`sqlite_duplicate_catalogue_rejected = true`).
   - Re-running `import_evaluation_batch` was idempotent and updated **178** records without duplication (`sqlite_idempotent_evaluation_reimport = 178`).
3. **Single-Row Rollback & Import Atomicity Note:**
   - Submitting a single-row invalid evaluation batch (`power = 99`) raised `DatabaseError` and rolled back cleanly, preserving the original `power` rating (`rollback_atomic_ok = true`). Note: `import_evaluation_batch` in `app/database/io.py` updates each row via `db.update_character_evaluation` without a batch-wide transaction wrapper (unlike `import_catalogue_batch`, which is atomic across the full batch).
4. **Publication & Character Browser Isolation:**
   - Before activation and publication, `CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION).list_public_universes()` returned `()` (**0** public universes).
   - Activating `one_piece` before publishing a production dataset still returned `()` (**0** public universes).
   - After staging image metadata, submitting for review, approving all 178 characters, and publishing `op-staging-v1`, `CharacterBrowserService` exposed **1** public universe with **178** characters; deactivating `one_piece` afterward hid it again (`()`).
5. **End-to-End Match & Historical Snapshot:**
   - `MatchManager` + `SqliteMatchStore` completed match `match-da79aaa5beac` end-to-end and persisted a historical match record pinned to `dataset_version = "op-staging-v1"`.

---

## 3. Isolated MongoDB Staging Fixture Verification

Using an in-memory MongoDB fixture (`_MemDB` + `MongoCharacterDatabase`):
- **Important Compatibility Finding:** `import_catalogue_batch` and `import_evaluation_batch` in `app/database/io.py` use `with db._conn:` and are therefore **SQLite-specific** (calling them directly on `MongoCharacterDatabase` raises `AttributeError: 'MongoCharacterDatabase' object has no attribute '_conn'`).
- Staging into `MongoCharacterDatabase` via `add_character`, `submit_for_review`, `approve_character`, `set_universe_active("one_piece", True)`, and `publish_dataset("one_piece", "op-mongo-staging-v1", kind=DatasetKind.PRODUCTION)` succeeded for all **178** characters, and `CharacterBrowserService(mdb)` served all **178** public characters cleanly.

---

## 4. Artwork Manifest Audit (`b6e4493a`)

Cross-referencing the 178 audited candidates against the Batch 001–003 artwork manifests in `content/one-piece-batch-001` (`b6e4493a76eba48a3e5497ed8d623dc3a4d8143a`):

| Check | Count | Status |
|---|---:|---|
| Audited Candidates Checked | 178 | — |
| Technically Valid Artwork Entries | 178 | Pass (non-empty `url_or_ref`, valid `image/*` MIME, positive dimensions, checksum present) |
| Missing / Invalid / Duplicate Checksums | 0 / 0 / 0 | Pass |
| Visual Identity Verified | 0 | **Pending human/visual review** |
| Publication Rights Cleared | 0 | **Pending rights/licensing review** |
