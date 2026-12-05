# Attack on Titan Universe Policy (Research)

Status: research / pre-release
Universe ID: `attack_on_titan`
Branch: `research/character-expansion`

This document freezes the canon scope and evaluation policy used to build the
Attack on Titan (AoT) character dataset. It reuses the existing Kayi Arena
framework and does not introduce new game rules.

## 1. Canon scope

- **Primary medium:** the *Attack on Titan* manga by Hajime Isayama (Kodansha),
  chapters 1–139.
- **Secondary medium:** the main anime adaptation (Wit Studio / MAPPA), used only
  to disambiguate events that are also present in the manga.
- **Included material:** all characters who appear in the manga canon, including
  the *No Regrets* and *Ilse's Notebook* side stories, which were published with
  the manga and are treated as canon.
- **Excluded material:** *Junior High*, *Before the Fall* (novel/manga spin-off),
  game-only characters, stage-play characters and any other non-canon spin-off.
  These are recorded with `disposition: excluded` and a `non_canon` reason.

An adaptation-only scene may support a rating only when it does not contradict
the manga. When the manga and anime differ, the manga wins.

## 2. Character census and dispositions

Every discovered name receives exactly one final disposition:

| Disposition | Meaning |
| --- | --- |
| `evaluated` | Identity is established and there is enough canon evidence for Power and all seven role fits. |
| `held` | Identity is established but canon evidence is too thin or mythological for reliable ratings. A specific evidence gap is recorded. |
| `excluded` | Unnamed role, unnamed relative, generic group, or non-canon material. |

Rules:

- No fabricated feats. A rating above 0 requires a canon event or an explicit
  statement in the source material.
- Low ratings (Power 1) are only used when the character genuinely demonstrates
  no combat or specialist capability; the evidence summary must say so.
- A held record may not carry partial ratings; it is catalogued without Power/Fit.
- Aliases, titles and Titan incarnations are merged into one character record when
  they refer to the same person (for example "Attack Titan" → Eren Yeager).

## 3. Ratings framework

- **Scoring:** SCORE-1.0 (`app/scoring`), all seven roles:
  `captain, strategist, attacker, tank, assassin, support, healer`.
- **Fit scale:** 0–5, where 0 means no evidence and 5 is a benchmark
  (setting-defining) capability.
- **Power scale:** 0–5, overall combat/impact ceiling.
- **Rarity:** RARITY-0.2, computed deterministically from Power + Fit. Rarity is
  never authored by hand; the generator calls `classify_rarity_v02`.
- **Evidence:** each record carries a `power` evidence item and one consolidated
  `fit` evidence item, graded A (direct feats), B (strong inference) or C (thin).
- **Confidence:** `high`, `medium` or `low`, reflecting source density. Confidence
  is separate from rating value; a low-confidence record can still be playable.

### Titan shifters

A shifter's ratings describe the combined human + Titan capability, because the
character is played as one unit. The Titan name is an alias, not a separate
character. Pure Titans with an established individual identity (for example
Sonny and Bean) are separate `non_human` records with command/strategy roles at 0.

## 4. Description policy

- `docs/CHARACTER_DESCRIPTION_STYLE_GUIDE.md`, Style 1.
- 15–30 words, present tense, capability-focused, no spoilers beyond the rated
  form, no game-mechanic language.
- Descriptions are authored in the research rosters and emitted on each
  catalogue/evaluation record as the staging source of truth.
- `import_catalogue_batch` does not persist descriptions; production reads them
  from the `character_descriptions` store. Publishing therefore goes through the
  existing description workflow (`/setdesc`, `/publishdesc`, or
  `approvedescs`), which writes that store and feeds
  `load_public_character_info_map`. The research batch is the reviewable input to
  that workflow, not a replacement for it.

## 5. Artwork policy

- Artwork is researched from the AoT Wiki (Fandom) via its public API.
- Each asset records: source page, source file, attribution, rights status,
  MIME type, dimensions, byte size, SHA-256 checksum and technical validation.
- Rights status is `copyrighted-reference-only-not-for-redistribution`. Artwork is
  **never** uploaded to the Telegram media channel and is **not** redistributed.
- Missing or unverified artwork never blocks gameplay; the record remains
  playable and the image stays `pending`.
- Only images that pass PIL open/verify and minimum dimension checks are marked
  `verified`.

## 6. Publication gate

The universe is not released until:

1. the census has a disposition for every discovered character;
2. all `evaluated` records import cleanly through KA-IMPORT-1.0;
3. the universe has at least `min_pool_size` (14) approved characters;
4. artwork verification has run (missing artwork is acceptable);
5. the Goal-7 audit reports exact counts.

Until then, research batches stay in `draft`, operators may still stage records
to `review`/`approved` for readiness checks, and the universe itself stays
inactive and off `main`'s production configuration.
