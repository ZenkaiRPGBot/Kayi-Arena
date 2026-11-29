# Strategic Disclosure Migration Plan & Test Matrix

**Branch:** `research/strategic-gameplay-implementation-readiness`

---

## 1. Phased Implementation Roadmap

### Phase 1 — Zero-Content-Dependency Changes
- Ship **Handbook & Role Education** (`/help`) covering win conditions, `SCORE-1.0` role weighting, `RARITY-0.2` draw odds, 2-skip economics, and Healer scarcity.
- Introduce `DisclosurePolicy` enum + projection helpers in `app/telegram/texts.py` and `app/telegram/gameplay_logs.py` (defaulting to current behavior until owner activates).
- Add role W/L/D statistics aggregation from `HistoricalMatchRecord` without modifying `match_history` rows.

### Phase 2 — Verified Public Character Content & Archive 2.0
- Normalize existing unattached research (`178` One Piece + `62` Naruto Batch 005) into `NORM-EVIDENCE-1.0`, author concise `description` copy, run `lint_public_statement`, and obtain owner approval.
- Build Character Archive 2.0 Telegram UI atop `CharacterBrowserService` (`app/database/browser.py`).

### Phase 3 — Competitive Ranking & Policy Activation
- Integrate `RATE-1.0` (Glicko-1) + `ELIG-1.0` ledger (`064405d`) alongside `DisclosurePolicy` activation.
- **Cache Invalidation:** Bump `dataset_version` and include `disclosure_policy` + `ranking_generation` in Profile Card PNG (`profile_card.py`) and Character Browser cache keys.
- **Rollback Strategy:** Switching `disclosure_policy` back to `LEGACY_FULL` is a single config flip because immutable `HistoricalMatchRecord` rows are never altered.

---

## 2. Parallel Work Split (Antigravity / Codex / OpenCode)

- **OpenCode:** Production reliability, MongoDB replica staging verification, and `CompetitiveResultEvent.assignment_count` additive field.
- **Antigravity / Content:** `NORM-EVIDENCE-1.0` normalization, One Piece artwork visual/rights sign-off, and Naruto Initial 60 / Exp 003–004 targeted evidence completion.
- **UI / Bot Integration:** `DisclosurePolicy` renderer projections, Profile role-W/L/D stats, and Character Archive 2.0 Telegram screens.

---

## 3. Offline Disclosure Safety Test Matrix

| Test Area | Verification Criterion |
|---|---|
| **Private Rating Leakage** | `Power`, `Fit`, `Role Score`, `/700` absent from all player surfaces under `OUTCOMES_ONLY` / `STRUCTURE_AND_CANON` |
| **Historical Rendering** | Same `HistoricalMatchRecord` renders cleanly under both legacy and new policies without DB mutation |
| **Player & Callback Auth** | `/profile`, history, and callbacks remain self-only + `bot_owner` exception; group admins denied |
| **Unapproved Visibility** | `CharacterBrowserService` returns `()` for inactive or unpublished universes (`one_piece` gated) |
| **Public Serialization** | `PUBLIC_CHARACTER_ALLOWLIST` + `web.py` HTTP endpoints never serialize `power`, `fit`, `scores`, or `evidence` |
| **Ranked vs Friendly Consistency** | Identical disclosure policy across Ranked and Friendly drafts/results |
| **Version-Pinned Info & Recovery** | Historical matches and restarted drafts retain their original `dataset_version` and `description` |
| **Competitive Rating Interaction** | Glicko-1 ledger (`RATE-1.0`) processes `CompetitiveResultEvent` without exposing private character ratings |
