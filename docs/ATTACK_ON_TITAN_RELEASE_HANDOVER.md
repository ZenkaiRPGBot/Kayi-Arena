# Attack on Titan — Production Integration Handover

Status: research package accepted, ready for production integration.
Owner: Kayi Arena maintainer. Audience: Antigravity.
Source branch: `research/character-expansion` (research commit `b7158c3`).
Universe ID: `attack_on_titan`.

This document is the complete, actionable handover. It does not change scoring,
rarity, gameplay, persistence, handlers or deployment configuration. All 170
records are currently `draft`, the universe is inactive, and nothing has been
published.

---

## 1. What is delivered

| Asset | Location | Count |
| --- | --- | --- |
| Isolated import catalogue (KA-IMPORT-1.0) | `data/research/attack_on_titan/attack_on_titan_catalogue.json` | 170 |
| Isolated evaluation batch (KA-IMPORT-1.0) | `data/research/attack_on_titan/attack_on_titan_evaluations.json` | 170 |
| Canon census with dispositions | `data/research/attack_on_titan/census.json` | 196 |
| Held records | `data/research/attack_on_titan/held.json` | 2 |
| Excluded records + reasons | `data/research/attack_on_titan/excluded.json` | 24 |
| Artwork provenance manifest | `data/research/attack_on_titan/artwork_manifest.json` | 170 entries (162 verified, 8 missing) |
| Reference images (not committed) | research workstation `data/research/attack_on_titan/images/` | 162 usable files |
| Goal-7 audit | `data/research/attack_on_titan/audit_report.json` | `ok: true` |
| Import validation | `data/research/attack_on_titan/validation_status.json` | `ok: true` |
| Machine-readable handover | `data/research/attack_on_titan/integration_manifest.json` | — |
| Universe policy | `docs/ATTACK_ON_TITAN_UNIVERSE_POLICY.md` | — |

Integrity values:

- Catalogue SHA-256: `8681fb91c121c09184e3165346f36c028c231d8c76886da7f9abd41130c59b72`
- Evaluations SHA-256: `0effc191808a4381a8d27b20a952922f4018412bc3fb1231feebe55d2587809a`
- Artwork manifest SHA-256: `91ca0a1d3ef72bd55481dedd887a2d806d18e7807cd52f3ae87b9a6791b3aaf2`
- Audit/validation input digest: `4adf75b34183e60321f224e75737c127b1d9db139ab36c361bbd3407bc893465`

Do not regenerate or re-verify these files.

---

## 2. Universe configuration

Create the universe with the standard defaults. No universe-specific mechanics.

```python
from app.database import create_character_database

# Uses the configured backend (SQLite by default, MongoDB Atlas when configured).
db = create_character_database(config)
db.create_universe(
    "attack_on_titan",
    "Attack on Titan",
    active=False,
    policy_version="UP-1.0",
    min_pool_size=14,
)
```

| Setting | Value |
| --- | --- |
| `universe_id` | `attack_on_titan` |
| Display name | `Attack on Titan` |
| Scoring | `SCORE-1.0` (unchanged) |
| Rarity | `RARITY-0.2` (unchanged) |
| `min_pool_size` | `14` (standard engine minimum) |
| Rarity weights | Common 30.0, Uncommon 30.0, Rare 22.0, Epic 13.0, Legendary 5.0 |
| Policy version | `UP-1.0` |

Rarity distribution (already validated against `classify_rarity_v02`):

| Tier | Count |
| --- | --- |
| Legendary | 6 |
| Epic | 4 |
| Rare | 5 |
| Uncommon | 38 |
| Common | 117 |
| **Total** | **170** |

---

## 3. Import catalogue and evaluations

Order matters: the universe must exist before either import.

```python
import json
from pathlib import Path
from app.database import import_catalogue_batch, import_evaluation_batch

base = Path("data/research/attack_on_titan")
catalogue = json.loads((base / "attack_on_titan_catalogue.json").read_text(encoding="utf-8"))
evaluations = json.loads((base / "attack_on_titan_evaluations.json").read_text(encoding="utf-8"))

# Attach verified artwork to the in-memory catalogue BEFORE importing it.
# The committed JSON is never mutated. Missing artwork keeps no image block.
manifest = json.loads((base / "artwork_manifest.json").read_text(encoding="utf-8"))
for row in catalogue["characters"]:
    art = manifest.get(row["character_id"], {})
    if art.get("status") == "verified":
        row["image"] = {
            "url_or_ref": art["image_url"],
            "source_ref": art["attribution"],
            "mime_type": art["mime_type"],
            "width": art["width"],
            "height": art["height"],
            "checksum": art["sha256"],
            "status": "verified",
        }

catalogue_summary = import_catalogue_batch(db, catalogue)   # 170 records, all draft
approved_ids = list(catalogue_summary.character_ids)
import_evaluation_batch(db, evaluations)  # 170 evaluations, ratings/evidence only
```

Notes:

- `import_catalogue_batch` creates characters with `status=draft`.
- `import_evaluation_batch` updates `power`, `fit`, evidence and source references.
- Import is **not** idempotent: `import_catalogue_batch` inserts with
  `add_character` and raises `CHARACTER_EXISTS` if repeated. If the evaluation
  import fails after a successful catalogue import, do not rerun the catalogue
  step; rerun only `import_evaluation_batch`. Resolve any partially imported
  batch before retrying.
- The evaluation batch does **not** contain descriptions. Descriptions live on
  the catalogue records (see §5).
- All 170 catalogue records already carry final `power`, `fit`, `rarity`,
  `aliases`, `canonical_version`, `evidence` and `source_references`. Preserve
  them exactly.

---

## 4. Character roster summary

- Evaluated: **170** (imported).
- Held: **2** — `Helos`, `Devil of All Earth`. Mythological figures with no
  verifiable feats. They must remain held: not imported, no ratings created.
- Excluded: **24** — unnamed relatives/roles, generic groups, Jean's horse and
  non-canon spin-offs. Keep `excluded.json` as the record of reasons; do not
  import them.

Held and excluded records are not part of either import batch.

---

## 5. Descriptions (all 170)

Every catalogue record has a non-empty `description` (80–150 characters, within
the 1–900 limit). `import_catalogue_batch` intentionally ignores the top-level
`description` field. Production reads descriptions from the
`character_descriptions` store.

Stage them through the existing description workflow, then bulk publish:

```python
# One-off staging from the reviewed catalogue (do not edit the source file).
from app.persistence import create_match_store

# Use the running bot's coordinator.store when integrating in-process; otherwise:
store = create_match_store(config)

for row in catalogue["characters"]:
    cid = row["character_id"]
    prev = store.get_character_description_state(cid) or {}
    store.save_character_description_state(
        cid,
        draft_text=row["description"],
        # Preserve any existing publication so a re-run cannot clear it.
        published_text=prev.get("published_text", ""),
        approved=bool(prev.get("approved", False)),
        updated_by="<owner-id>",
    )
```

Then, as owner:

- `/approvedescs attack_on_titan` — approves and publishes all non-empty staged
  descriptions for the universe, preserving newer published edits, or
- `/setdesc <id> | <text>` followed by `/publishdesc <id>` per character.

The description workflow is the only supported persistence path. Do not extend
`import_catalogue_batch` to write descriptions as part of this release.

---

## 6. Artwork

### 6.1 What is available

- 170 manifest entries.
- 162 technically verified images: PIL open + `verify()` + full pixel decode,
  dimensions ≥ 120, under 12 MiB, SHA-256 recorded.
- 8 recorded missing with an explicit reason. Missing artwork is expected and
  must not block character availability or gameplay.

Manifest entry fields to preserve: `source_page`, `source_file`, `image_url`,
`attribution`, `rights_status`, `license_note`, `mime_type`, `width`, `height`,
`bytes`, `sha256`, `api_sha1`, `local_path`, `identity_validation`,
`technical_validation`, `status`.

Manifest statuses:

- `verified` — use as the initial artwork collection.
- `missing` — no image. Import the character without artwork. Do not fabricate
  a reference, do not substitute another character's image.

Missing IDs:

```
attack_on_titan_furlan_church
attack_on_titan_isabel_magnolia
attack_on_titan_lima
attack_on_titan_claude_duvalier
attack_on_titan_alois_tybur
attack_on_titan_bruno_tybur
attack_on_titan_rico_tybur
attack_on_titan_marie_dok
```

### 6.2 Where the binaries are

Reference images live only on the research workstation:

```
<research-workspace>\data\research\attack_on_titan\images\
```

They are **gitignored** and are not in the `research/character-expansion`
branch. A fresh clone contains the manifest and `image_url` values, not the
binaries. Integration can either:

1. use the manifest `image_url` (the media pipeline can fetch/upload it), or
2. copy the local directory from the research workstation to the production
   media store before import.

Never upload to `MEDIA_CHANNEL_ID` during gameplay, drafting or archive browsing.
Artwork caching and per-character upload locks remain unchanged.

### 6.3 Attaching artwork at import

The required preparation is shown in §3 and runs **before**
`import_catalogue_batch`. It enriches an in-memory copy of the catalogue:

- `url_or_ref` ← `image_url`
- `source_ref` ← `attribution`
- `mime_type`, `width`, `height` ← manifest values
- `checksum` ← `sha256`
- `status` ← `verified`

Do not mutate the committed catalogue JSON. Records with `status: "missing"`
keep no `image` block.

This maps cleanly onto `ImageMetadata` in `app/database/io.py`. The eight missing
records get no `image` block and remain `pending` internally; this does not block
approval, publication or play.

### 6.4 Display and replacement

- Display verified artwork normally. Do not add temporary-artwork badges,
  warning labels or special visual states for the eight missing images.
- Keep missing artwork non-blocking in Character Archive and gameplay.
- Replacement is the existing path only: `/setart <id> <url|file_id>` (including
  reply-to-photo) or Admin UI → artwork replacement. Both route through
  `app.telegram.media.replace_character_artwork`, which resets checksum/review
  state and invalidates only that character's cache.
- Preserve exact provenance and `rights_status` on every replacement.

### 6.5 Rights decision (see §10)

---

## 7. Validation evidence

- Goal-7 audit: discovered 196, eligible 172, evaluated 170, held 2, excluded
  24, catalogue 170, evaluations 170, artwork 162 verified / 8 missing / 0
  invalid, problems 0, `structural_ready: true`.
- Isolated SQLite import: 170 catalogue + 170 evaluations imported, 0 missing
  scores, 0 rarity mismatches, `VALIDATION OK`.
- AoT regression suite: 7 passed.
- CodeRabbit final review: 0 findings.
- Full repo suite: 498 passed, 19 skipped; 5 pre-existing failures reproduce on
  base commit `2537906` and are unrelated to this dataset.

No additional audit is required for integration.

---

## 8. Approval, publication and activation

`publish_dataset` requires an active universe. Sequence:

1. **Import** catalogue + evaluations (§3).
2. **Stage descriptions** (§5).
3. **Approve characters** (all 170). `approved_ids` is assigned from the
   catalogue import summary in §3:

   ```python
   for cid in approved_ids:
       entry = db.get_character_entry(cid)
       if entry.status.value == "draft":
           db.submit_for_review(cid)
       db.approve_character(cid)
   ```

   Use the supported `submit_for_review(character_id)` and
   `approve_character(character_id)` signatures. Do not use `/enablechar` for
   this bulk step until its handler is corrected; it forwards unsupported
   `submitted_by`/`approved_by` keywords on SQLite. `approve_character` does not
   require artwork; missing images remain non-blocking.

4. **Activate** the universe:

   ```python
   db.set_universe_active("attack_on_titan", True)
   # or /activateuniverse attack_on_titan
   ```

5. **Publish** a production snapshot:

   ```python
   from app.scoring import DatasetKind
   db.publish_dataset(
       "attack_on_titan",
       "attack_on_titan-v1.0.0",
       kind=DatasetKind.PRODUCTION,
       character_ids=approved_ids,
   )
   # or /publish attack_on_titan prod
   ```

6. **Publish descriptions**: `/approvedescs attack_on_titan`.
7. **Verify** with `/universeinfo attack_on_titan`, `/pending attack_on_titan`
   and `/list` (Character Archive).

Existing admin surfaces to use:

| Operation | Command | Permission |
| --- | --- | --- |
| Bulk import KA-IMPORT-1.0 | Admin UI → Bulk Import (`adm:blk:imp:<uid>`) or `/importchars` | `characters.import` |
| Inspect character | `/charinfo <id\|name>` | content access |
| Approve/enable | `/enablechar <id>` (see caveat in §8) | `characters.approve` |
| Stage description | `/setdesc <id> \| <text>` | `descriptions.edit` |
| Publish one description | `/publishdesc <id>` | `descriptions.publish` |
| Publish all descriptions | `/approvedescs attack_on_titan` | owner only |
| Replace artwork | `/setart <id> <url\|file_id>` | `media.edit` |
| Activate universe | `/activateuniverse attack_on_titan` | `universes.edit` |
| Publish dataset | `/publish attack_on_titan prod` | `datasets.publish` |
| Pending changes | `/pending attack_on_titan` | `datasets.view` |
| Open Character Archive | `/list` | player |

No new commands, APIs or schema changes are needed.

---

## 9. Character Archive and gameplay

- Archive integration is automatic once the universe is active and a production
  dataset is published; it reads approved characters and published versions.
- The seven roles (`captain, strategist, attacker, tank, assassin, support,
  healer`), `SCORE-1.0`, `RARITY-0.2` and drafting rules are unchanged.
- Do not add universe-specific mechanics or rebalance ratings.
- Missing artwork must not hide the universe, block drafting or disable matches.

---

## 10. Outstanding integration items (explicit)

1. **Artwork rights confirmation (owner decision).** The manifest records
   `rights_status: copyrighted-reference-only-not-for-redistribution` and
   `license_note: Used only as internal visual identity reference... Do not
   publish or upload`. The release instruction authorizes using available
   artwork in the player-facing product. Before public display, the owner must
   confirm this authorization (or supply replacement art). Until confirmed,
   import artwork as internal verified metadata but do not redistribute binaries.
   Do not rewrite the recorded rights fields; add the owner decision as a
   separate, dated record if clearance is granted.
2. **Reference binaries are not in Git.** Transfer
   `data/research/attack_on_titan/images/` from the research workstation, or use
   the manifest `image_url` values.
3. **Descriptions require the separate staging step** in §5; the import batch
   does not persist them.
4. **All records are draft and the universe is inactive.** Approval, activation
   and publication are operator actions, not automatic.
5. **Eight missing artworks** remain intentionally missing. Do not spend quota
   searching for replacements and do not substitute images.

Everything else is complete and validated. No production handler, persistence,
scoring, Naruto or One Piece file needs to change for this integration.

---

## 11. Do not

- Do not import held or excluded records.
- Do not regenerate the dataset, re-fetch artwork or run broad audits.
- Do not edit evaluations, rarity, aliases or canonical versions.
- Do not weaken validators or the artwork/review gates.
- Do not add gameplay mechanics, scoring rules or rarity rules.
- Do not commit or redistribute reference artwork binaries.
- Do not modify the research branch until integration is complete.
