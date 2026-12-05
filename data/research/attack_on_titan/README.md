# Attack on Titan Research Dataset

Universe ID: `attack_on_titan` — branch `research/character-expansion` — **pre-release**.

This directory holds the complete research package for adding Attack on Titan to
Kayi Arena. Nothing here is imported into a production universe; all records are
drafts pending review.

## Files

| File | Purpose |
| --- | --- |
| `sources/aot_wiki_list_wikitext.txt` | Raw wikitext of the AoT Wiki character list (census source). |
| `sources/aot_wiki_census_raw.json` | Parsed census records (name, image file, group) from that wikitext. |
| `roster_core.py` | Curated core/elite evaluations (shifters, commanders, elite soldiers). |
| `roster_support.py` | Survey Corps veterans, Military Police, Garrison, Training Corps, Marley. |
| `roster_minor.py` | Nobility, civilians, Volunteers, Yeagerists, identified Titans, candidates. |
| `dispositions.py` | Held and excluded records with explicit reasons. |
| `build_dataset.py` | Deterministic generator for census + import batches. |
| `fetch_artwork.py` | Resumable Fandom API artwork fetch with checksums/provenance. |
| `validate_import.py` | Imports both batches into an isolated SQLite DB. |
| `validation_status.json` | Latest import-validation result and input hash. |
| `audit_dataset.py` | Goal-7 completeness audit → `audit_report.json`. |
| `census.json` | Every discovered character with a final disposition. |
| `progress.json` | Batch progress tracker and summary counts. |
| `held.json` / `excluded.json` | Disposition detail records. |
| `attack_on_titan_catalogue.json` | KA-IMPORT-1.0 catalogue batch (170 drafts). |
| `attack_on_titan_evaluations.json` | KA-IMPORT-1.0 evaluation batch (170 records). |
| `artwork_manifest.json` | Artwork provenance, checksums, validation, rights status. |
| `audit_report.json` | Latest Goal-7 audit output. |
| `images/` | Reference-only artwork; never uploaded or redistributed. |
| `integration_manifest.json` | Machine-readable handover metadata (files, hashes, counts, config). |

Production integration handover: `docs/ATTACK_ON_TITAN_RELEASE_HANDOVER.md`.

## Regeneration

```powershell
python data/research/attack_on_titan/build_dataset.py
python data/research/attack_on_titan/fetch_artwork.py
python data/research/attack_on_titan/validate_import.py
python data/research/attack_on_titan/audit_dataset.py
python -m pytest tests/test_attack_on_titan_dataset.py -q
```

## Current totals

- Discovered: 196
- Evaluated: 170
- Held: 2 (Helos, Devil of All Earth - mythological, no verifiable feats)
- Excluded: 24 (unnamed roles/relatives, Jean's horse, non-canon spin-offs)
- Artwork: 162 verified manifest records, 8 recorded missing on the source wiki (reference files are gitignored; gameplay unaffected)
- Rarity (RARITY-0.2): Legendary 6, Epic 4, Rare 5, Uncommon 38, Common 117

## Policy

See `docs/ATTACK_ON_TITAN_UNIVERSE_POLICY.md`. Canon scope is the manga; the
main anime is secondary. Artwork is copyright reference material only.
