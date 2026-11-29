# One Piece Supplemental Verification Report (43 Previously Unresolved Candidates)

**Branch:** `content/one-piece-supplemental-verification`  
**Canonical Policy:** `ONE-PIECE-CANON-0.1` (Manga cutoff Chapter 1100; one sustainable version per individual; no anime/movie/novel/SBS-only feats; one-time external boosts excluded)  
**Authoritative Registry Baseline:** `content/one-piece-batch-001` (`b6e4493a76eba48a3e5497ed8d623dc3a4d8143a`)  
**Scope:** Independent research audit of all **43** `INSUFFICIENT_EVIDENCE` candidates. **No Power or Role Fit ratings assigned; main 183-character release dataset untouched.**

---

## 1. Reconciliation Summary (43 / 43 Reconciled)

| Independent Disposition | Count | Change vs. Supplemental Researcher |
|---|---:|---|
| `VERIFIED_CHAPTER_CITED` | **4** | `Braham` (Ch. 259), `Gan Fall` (Ch. 248–250), `Spandam` (Ch. 355/365/375), **+ upgraded** `Charlotte Mont-d'Or` (Ch. 846/847/872) |
| `PROVISIONAL_VERIFIED` | **5** | `Jango`, `Morgan`, `Chadros Higelyges`, `Shachi` (Ch. 1064), `Jean Bart` |
| `IDENTITY_REMAP_AND_VERIFIED` | **2** | `Bello Betty` → `Belo Betty` (Ch. 904), **+ upgraded** `Charlotte Streusen` → `Streusen` (Ch. 872–873) |
| `HELD_VERSION_POLICY_DECISION` | **1** | `Oars` (Zombie #900 animated by Luffy's shadow; Moria's `Kage Kakumei` excluded) |
| `IDENTITY_REMAP_AND_HELD_VERSION_POLICY` | **1** | `Ryuma (Disambiguation)` → `Ryuma (Zombie)` (Brook's shadow, Ch. 450/466–467) |
| `NEEDS_PRIMARY_CHAPTER_CONFIRMATION` | **4** | `Rakuyo` (Ch. 567 flail assault confirmed; needs 2nd ability), `Lucky Roux`, `Penguin`, `Victoria Cindry` |
| `REMAIN_INSUFFICIENT_CANON` | **20** | Original 18 **+ resolved** `Toko` (Ch. 927 non-combatant) **+ downgraded** `Lonz` (single interrupted Marineford axe charge) |
| `HELD_FOR_ADDITIONAL_VERIFICATION` | **5** | `Darma`, `Charlotte Caban`, `Charlotte Contrôle`, `Panto`, `Nyudo` (pending targeted page fetch) |
| `EXCLUDE_NOT_AN_INDIVIDUAL` | **1** | `Tobi Roppo` (group; all 6 members verified in 183 `RESEARCH_READY`) |
| **Total** | **43** | **11 Verified Supplemental · 32 Held / Insufficient / Excluded** |

---

## 2. Priority 18 Verification Highlights

- **Spandam (`one_piece_spandam`) — Conflict Resolved:** Chapter **355** is Spandam's first appearance; Chapter **365** is **Funkfreed's** first appearance; Chapter **375** features both on Enies Lobby.
- **Upgraded with Chapter Citations (2):**
  - **Charlotte Mont-d'Or (`one_piece_charlotte_mont_dor`):** Chapters **846** (*World of Books*, levitation), **847** (*Prisoner Library*), and **872** (post-collapse force mobilization).
  - **Streusen (`one_piece_charlotte_streusen` → `Streusen`):** Chapters **872–873** (`Kuku Kuku no Mi` chateau-to-sponge-cake rescue + cutlass).
- **Chapter Confirmed for 1st Ability, Held Under 2-Ability Gate (1):**
  - **Rakuyo (`one_piece_rakuyo`):** Chapter **567** direct attack on Kizaru with his snake-chain spiked flail confirmed; held in `NEEDS_PRIMARY_CHAPTER_CONFIRMATION` until a second chapter-supported substantive ability is documented.
- **Downgraded / Reclassified (2):**
  - **Lonz (`one_piece_lonz`):** Single interrupted Marineford battle-axe charge on Whitebeard; lacks a second demonstrated ability (`REMAIN_INSUFFICIENT_CANON`).
  - **Toko (`one_piece_toko`):** Resolved from `HELD`; Chapter **927** debut as Wano *kamuro* (non-combatant child, `REMAIN_INSUFFICIENT_CANON`).

---

## 3. Identity & Species Registry Corrections (`one_piece_registry_correction_proposals.json`)

- **Confirmed Identity Remaps (4 proposals, requiring owner approval):**
  1. `one_piece_ryuma_disambiguation` → `one_piece_ryuma_zombie` (**Ryuma (Zombie)**)
  2. `one_piece_charlotte_streusen` → `one_piece_streusen` (**Streusen**, not a Charlotte)
  3. `one_piece_bello_betty` → `one_piece_belo_betty` (**Belo Betty**, Ch. 904)
  4. `one_piece_charlotte_chibou` → `one_piece_charlotte_chiboust` (**Charlotte Chiboust**, Ch. 894; still `REMAIN_INSUFFICIENT_CANON`)
- **Confirmed Species Defects (3):** `Braham` (`Skypiean (Shandia)`), `Gan Fall` (`Skypiean`), and `Conis` (`Skypiean`) are all mislabeled `Fish-man` in the master registry.
- **Group Entry (`one_piece_tobi_roppo`):** Confirmed all 6 members (`Black Maria`, `Page One`, `Sasaki`, `Ulti`, `Who's-Who`, `X Drake`) are already `RESEARCH_READY` in the 183 roster.

---

## 4. Sustainable-Version Policy Decision Brief (Zombies & Companions)

Under `ONE-PIECE-CANON-0.1`, one-time external boosts are excluded and incompatible versions cannot be mixed:
- **Shadow-Animated Zombies (`Oars` Zombie #900, `Ryuma (Zombie)`, `Victoria Cindry`):**
  - *Option A (Recommended for clarity):* Allow `Ryuma (Zombie)` and `Oars` as **distinct Thriller Bark zombie versions** using only their own zombie-state feats (strictly excluding Moria's `Kage Kakumei` shadow-stretching on Oars and living Ryuma's *Monsters* feats).
  - *Option B (Strict self-sustained):* Exclude shadow-animated zombies because their animation depends externally on Moria's *Kage Kage no Mi* and another person's shadow.
- **Animal Companions (`Megalo`, `Richie`):** `Megalo` already has `REMAIN_INSUFFICIENT_CANON` (only carrying Shirahoshi / pressure endurance); `Richie` is not a separate registry entry. Both require an explicit owner decision before any companion animal is ever promoted.

---

## 5. Artwork Audit (`one_piece_supplemental_artwork_verification.json`)

- **32 / 43** have technically valid entries in `b6e4493a` (`status = valid`, `sha256` & `image_url` present); **11 / 43** are missing (`Tobi Roppo`, `Streusen`, `Ryuma (Disambiguation)`, `Belo Betty`, `Darma`, `Charlotte Caban`, `Charlotte Contrôle`, `Charlotte Chibou`, `Charlotte Mont-d'Or`, `Panto`, `Nyudo`).
- **0 / 43** have `visual_identity_verified`, `version_verified` (critical for `Oars` and `Ryuma (Zombie)`), or `publication_rights_cleared`.

---

## 6. Deliverables
- [`one_piece_verified_supplemental_candidates.json`](../data/audit/one_piece_verified_supplemental_candidates.json) (`11` verified candidates)
- [`one_piece_supplemental_held_records.json`](../data/audit/one_piece_supplemental_held_records.json) (`32` held/insufficient/excluded records)
- [`one_piece_registry_correction_proposals.json`](../data/audit/one_piece_registry_correction_proposals.json)
- [`one_piece_supplemental_evidence_audit.json`](../data/audit/one_piece_supplemental_evidence_audit.json) (`43` full audit records)
- [`one_piece_supplemental_artwork_verification.json`](../data/audit/one_piece_supplemental_artwork_verification.json)
- [`one_piece_supplemental_checkpoint.json`](../data/audit/one_piece_supplemental_checkpoint.json)
- [`ONE_PIECE_SUPPLEMENTAL_EVALUATOR_HANDOFF.md`](./ONE_PIECE_SUPPLEMENTAL_EVALUATOR_HANDOFF.md)
