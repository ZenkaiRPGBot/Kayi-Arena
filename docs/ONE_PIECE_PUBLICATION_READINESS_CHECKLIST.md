# One Piece Publication Readiness Checklist

**Target Universe:** `one_piece` (`One Piece`)  
**Candidate Scope:** 178 independently audited candidates (5 held records excluded; 183 original draft)  
**Overall Recommendation:** **HOLD FOR PUBLICATION** — Technical engine, staging, and schema compatibility pass, but **human visual/rights artwork sign-off** and a **design decision on Healer scarcity** are required before activating `one_piece` in production.

---

## Readiness Matrix

| Gate | Status | Evidence / Blocker |
|---|---|---|
| **1. Independent Evaluation Audit** | **PASS (178 / 183)** | 178 audited candidates, 9 corrections applied, 5 held records excluded (`content/one-piece-evaluation-audit`). |
| **2. Engine, Scoring & Rarity Compatibility** | **PASS** | All 178 pass `SCORE-1.0`, `RARITY-0.2`, `RES-1.0`, `app.engine`, and `MatchManager` end-to-end. |
| **3. SQLite Staging, Rollback & Browser Isolation** | **PASS** | 178 imported, duplicate catalogue rejected, idempotent evaluation re-import, atomic rollback verified, Browser hidden until active + published (`op-staging-v1`). |
| **4. MongoDB Staging Fixture & Browser Parity** | **PASS (with note)** | 178 staged & served via `MongoCharacterDatabase` (`op-mongo-staging-v1`). Note: `app/database/io.py` batch helpers are SQLite-only; production Mongo seeding must use `migrate_sqlite_to_mongo` or `add_character`. |
| **5. Tier Depletion & Seat Fairness** | **PASS** | `0.0` tier depletion across 2,000 matches (min tier size: 16 Epic); seat winrate delta 0.25–3.50 pp; skip advantage +14.5 pp (`0.6450`). |
| **6. Roster Balance — Healer Availability** | **WARNING / DESIGN REVIEW** | 168/178 (94.38%) have `healer = 0` (`P(fit=0) = 0.9319`); both players dump `fit = 0` into Healer in **57.5%–71.25%** of matches. Decide whether to expand Healer/Doctor canon coverage or accept coinflip Healer slots. |
| **7. Artwork Technical Manifest** | **PASS (178 / 178)** | 178/178 technically valid in `b6e4493a` (0 missing, 0 invalid, 0 duplicate checksums). |
| **8. Artwork Visual Identity & Rights Clearance** | **BLOCKED (0 / 178)** | `visual_identity_verified = 0`, `publication_rights_cleared = 0`. Requires manual/curator verification before production upload. |
| **9. Held Records Resolution** | **OPEN (5 records)** | 5 held records remain excluded until canonical/power disputes are resolved. |
