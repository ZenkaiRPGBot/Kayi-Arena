# Naruto Held-Character Resolution Report

**Date:** 2026-12-05
**Branch:** `research/character-expansion`
**Scope:** the seven `HELD` records in `data/naruto_evaluated_60_dataset.json`
**Policies:** `NARUTO-CANON-0.1`, `EVAL-FRAMEWORK-1.0`, `SCORE-1.0`, `RARITY-0.2`

## Outcome

| # | Character | ID | Prior hold signal | Evidence base | Disposition | Rating change |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | Rock Lee | `dattebayo:739` | `HELD_UNVERIFIED_GATES`, `UNVERIFIED_REFERENCES` | Grade A manga fights (ch. 36-38, 82, 85, 210-211, 669) | **Resolved to Draft** | Assassin 2 → 0, Strategist 1 → 0 |
| 2 | Sakumo Hatake | `dattebayo:377` | `LIMITED_EVIDENCE`, `FLASHBACK_ONLY` | Grade C reputation + off-panel backstory only | **Hold retained** | None |
| 3 | Izuna Uchiha | `dattebayo:1296` | `LIMITED_EVIDENCE`, `FLASHBACK_ONLY` | Grade A Warring States fight (ch. 622-624), ch. 386/399 | **Resolved to Draft** | Assassin 2 → 0, Strategist 3 → 0 |
| 4 | Asura Ōtsutsuki | `dattebayo:934` | `LIMITED_EVIDENCE`, `ELIGIBILITY_REVIEW` | Grade A manga showing (ch. 670, pp. 15-17), ch. 462 | **Resolved to Draft** | Strategist 2 → 0, Tank 2 → 0, Assassin 1 → 0, Healer 1 → 0 |
| 5 | Indra Ōtsutsuki | `dattebayo:938` | `LIMITED_EVIDENCE`, `ELIGIBILITY_REVIEW` | Grade A Complete Body Susanoo (ch. 670, p. 17) | **Resolved to Draft** | Assassin 2 → 0, Strategist 3 → 0, Captain 1 → 0, Support 1 → 0 |
| 6 | Hagoromo Ōtsutsuki | `dattebayo:935` | `POWER_5`, `FIT_5`, `ELIGIBILITY_REVIEW_SPIRIT_STATE`, `LIMITED_EVIDENCE` | Multiple Grade A feats (ch. 467, 510, 670, 690) + Grade B corroboration | **Resolved to Draft** | Assassin 1 → 0, Healer 3 → 0, Captain 4 → 0 |
| 7 | Hamura Ōtsutsuki | `dattebayo:936` | `LIMITED_EVIDENCE`, `ELIGIBILITY_REVIEW` | Grade A Truth-Seeking Balls (ch. 689-690); combat largely off-panel | **Resolved to Draft** | Captain 2 → 0, Strategist 2 → 0, Assassin 1 → 0 |

Six holds were lifted. One hold (Sakumo Hatake) was retained because the
available material cannot support the provisional rating without inventing a
demonstration. **No Power value was changed.** In the six draft records, every
non-zero Fit now has an exactly matching accepted Tier-1 evidence link.
Provisional roles with no accepted evidence were corrected to 0 under the
framework's unevidenced-zero rule, and the derived scores were recomputed; see
"Fit corrections" below. Sakumo's provisional ratings remain part of the
retained hold and are **not** covered by that evidence guarantee. Canonical
version strings were tightened to name the exact manga evidence window.

## Why each character was held

All seven records carried `locked`/`held` status. Six had an empty `evidence`
array and `confidence: "low"`. Rock Lee was the exception: his base record had
four unverified evidence items and a per-role confidence map whose values were
all `low`. The overlay replaces his existing evidence rather than adding to it.
The concern flags show three distinct causes:

- **Unverified gate scaling** (Rock Lee): the war-era Eight Gates level was
  asserted without chapter locators, and the Eighth Gate was not separated from
  the demonstrated Sixth Gate.
- **Flashback-only / off-panel combat** (Sakumo, Izuna, Asura, Indra, Hamura):
  the characters appear mainly in historical flashbacks, and some of their
  best-known abilities are anime expansions.
- **Eligibility of the Ōtsutsuki brothers** (Hagoromo, Hamura, Asura, Indra):
  their appearances straddle the Naruto manga, anime filler, databooks and
  *The Last* movie, so the canonical version needed explicit boundaries.

## Method

1. Pulled the Naruto Wiki (Fandom) MediaWiki `action=parse` payloads for each
   character and extracted the `Abilities`, `Background` and `Part II` sections.
2. Read the inline manga `chapter`/`page` citations attached to each claim and
   recorded only claims with an identifiable locator.
3. Applied the `EVAL-FRAMEWORK-1.0` evidence-grade ceilings:
   - Grade A demonstration → Power up to 4 (5 only with corroboration).
   - Grade B authoritative statement/inference → Power up to 3.
   - Grade C reputation/vague claim → Power up to 2, no exception.
4. Separated manga canon from anime-only material. Anime, movie and databook
   claims are recorded at Grade C, carry `supports: []`, and never drive a
   rating.
5. Recomputed every score with `app.scoring.engine.score_record` and every tier
   with `app.scoring.rarity_v02.classify_rarity_v02` to confirm no drift.

### Resolution rule used

> Lift a hold only when at least one Tier-1 manga **demonstration** (Grade A)
> supports the canonical version and the rating, with a chapter/page locator,
> and there is no unresolved identity or incarnation conflict.

A hold is retained when the only manga material is reputation or off-panel
backstory, or when the existing rating exceeds the evidence-grade ceiling.

### Fit corrections

`EVAL-FRAMEWORK-1.0` requires at least one accepted evidence item for every
non-zero Fit, and assigns Fit 0 where no evidence survives review. The
provisional records carried several roles forward without such a link. The
following downward corrections apply to the six draft records; every one is
recorded in the audit record with a `fit.<role>` reason. No Power value and no
rarity tier changed. Sakumo's retained hold keeps its provisional ratings and
is excluded from this table.

| Character | Role | Before → After | Basis |
| --- | --- | --- | --- |
| Rock Lee | Assassin | 2 → 0 | Every decisive showing is open taijutsu; no covert removal. |
| Rock Lee | Strategist | 1 → 0 | No plan or tactical decision is shown. |
| Izuna | Assassin | 2 → 0 | The Mangekyō is never used on-panel; no covert removal. |
| Izuna | Strategist | 3 → 0 | No plan or tactical decision is attributed to him. |
| Asura | Strategist | 2 → 0 | No plan, reading or tactical decision is shown. |
| Asura | Tank | 2 → 0 | No accepted showing of absorbing an attack for others. |
| Asura | Assassin | 1 → 0 | No covert or targeted-removal showing. |
| Asura | Healer | 1 → 0 | Healing is anime-only (ASH-6). |
| Indra | Assassin | 2 → 0 | His attacks are open assaults, not covert removal. |
| Indra | Strategist | 3 → 0 | Prodigy status does not demonstrate a plan or tactical decision. |
| Indra | Captain | 1 → 0 | No command of allies is shown. |
| Indra | Support | 1 → 0 | He acts alone; no support action is shown. |
| Hagoromo | Assassin | 1 → 0 | No stealth or covert-kill showing. |
| Hagoromo | Healer | 3 → 0 | Prime-version healing is never demonstrated; the restorative transfer is spirit-state (HAG-8). |
| Hagoromo | Captain | 4 → 0 | The only Captain-linked item (HAG-4) is Grade B reputation and ancestry, which the framework excludes as command evidence. |
| Hamura | Captain | 2 → 0 | No command of allies is shown. |
| Hamura | Strategist | 2 → 0 | No plan or tactical decision is attributed to him. |
| Hamura | Assassin | 1 → 0 | No stealth or covert-removal showing. |

## Per-character rationale

### Rock Lee — resolved to Draft

Manga demonstrations are abundant: he defeats Sasuke (ch. 36-38), bypasses
Gaara's Shield of Sand after removing his weights (ch. 82, p. 18), opens five
Gates at age 12 and uses the Reverse Lotus (ch. 85-86), overwhelms Kimimaro
with Drunken Fist (ch. 210-211), and opens the Sixth Gate at 17 to save Guy from
a Truth-Seeking Ball (ch. 669, p. 8). The Eighth Gate is excluded because Lee
never demonstrates it in the manga. Power 3 / Attacker 4 is directly supported;
Assassin and Strategist are unevidenced zeros: every showing is open combat,
and no plan or tactical decision is attributed to him. Support 1 is linked to
the rescue of Guy. This replaces the four unverified base evidence items, and
confidence is now a reviewed per-role map rather than all-`low`.

### Sakumo Hatake — hold retained

Every manga statement is reputation or backstory: "genius" whose fame was said
to overshadow the Sannin, praised by Minato (ch. 240, p. 17); wielder of the
White Light Chakra Sabre (ch. 242, p. 12); killer of Sasori's parents in an
off-panel event (ch. 253, p. 11); and limbo dialogue after death (ch. 425, 449).
Grade C reputation caps Power at 2, so it cannot support the provisional Power 4
/ Rare record. Raising or lowering the rating now would both be unsupported, so
the hold is retained with an explicit rationale and evidence ceiling. It can be
lifted if a direct combat depiction is verified. A mechanism-level authoritative
statement can prompt reassessment, but it cannot by itself release the current
Power 4 record: release requires a qualifying Tier-1 demonstration under the
resolution rule.

### Izuna Uchiha — resolved to Draft

Izuna fights Tobirama on equal ground and is only mortally wounded when
Tobirama's technique connects (ch. 622-624). He awakens the Mangekyō with Madara
and cedes his eyes for the Eternal Mangekyō (ch. 386, pp. 7-8; ch. 399, pp. 3-4),
and wields a sword proficiently in battle (ch. 624). That Grade A showing
supports Power 4 / Attacker 4. His Mangekyō techniques are never used on-panel,
so no offensive or Assassin credit is added and Assassin is an unevidenced 0.
No plan or tactical decision is attributed to him, so Strategist is also 0.
Fire Release is anime-only and excluded.

### Asura Ōtsutsuki — resolved to Draft

The manga states that Asura awakened bodily chakra equal to Indra (ch. 670,
p. 15), manifests five Truth-Seeking Balls and battles Indra's Susanoo
(ch. 670, p. 17), and after inheriting Hagoromo's power decisively defeats Indra
(ch. 670). Hagoromo chooses him as successor for his cooperative Ninshū
(ch. 462). Power 4 / Attacker 3 / Captain 3 / Support 3 are supported.
Strategist, Tank, Assassin and Healer have no accepted evidence and are recorded
as unevidenced zeros. Wood Release, the Kunitsukami avatar and healing are
anime-only and excluded.

### Indra Ōtsutsuki — resolved to Draft

Indra is a recognised prodigy who inherited Hagoromo's chakra and eyes (ch. 670,
p. 12), awakens the Mangekyō and attacks Asura's ceremony (ch. 670), and uses
Complete Body Susanoo against Asura's avatar (ch. 670, p. 17). His chakra
reincarnates across generations (ch. 671, 681). Power 4 / Attacker 4 / Tank 3
are supported. Assassin has no accepted covert-removal showing and Strategist has
no accepted plan or tactical decision, so both are recorded as unevidenced
zeros. Hand-seal invention, Hinokagutsuchi and extended ninjutsu are anime
expansions and excluded.

### Hagoromo Ōtsutsuki — resolved to Draft

Hagoromo has the strongest manga case of the seven: Creation of All Things and
the nine tailed beasts (ch. 510, pp. 11-12), up to ten Truth-Seeking Balls
(ch. 670, p. 11; ch. 690, p. 4), the Rinnegan (ch. 467, p. 12), and the joint
sealing of Kaguya (ch. 681, 689-690). Power 5 is a justified exception: multiple Grade A showings
plus Grade B authoritative corroboration ("Saviour of this World", ch. 446,
pp. 9-10). Spirit-state abilities are excluded from the prime version. No
accepted prime showing heals another person or performs covert removal, so
Healer and Assassin are recorded as unevidenced zeros. The only Captain-linked
item is Grade B reputation and ancestry, which the framework excludes as
command evidence, so Captain is also an unevidenced zero.

### Hamura Ōtsutsuki — resolved to Draft

Hamura manifests nine Truth-Seeking Balls (ch. 689, p. 7; ch. 690, p. 4) and
participates in the Six Paths — Chibaku Tensei that seals Kaguya (ch. 681,
689-690). The statement that he fought and helped defeat the Ten-Tails is Grade
B, and the combat itself is largely off-panel, so Power stays at 3 with Power 4
recorded as the plausible alternative. The Tenseigan and lunar-clan leadership
are movie/databook material and excluded; with no accepted evidence of command,
planning or stealth, Captain, Strategist and Assassin are recorded as
unevidenced zeros.

## Files

- `data/research/naruto/held_character_resolution.json` — full audit record for
  all seven characters, including evidence, confidence, flags and rationale.
- `data/research/naruto/resolved_evaluations_overlay.json` — integration overlay
  keyed by `character_id`; apply to `data/naruto_evaluated_60_dataset.json`.
- `scripts/apply_naruto_hold_resolution.py` — merge script; writes
  `data/naruto_evaluated_60_dataset.resolved.json`.
- `tests/test_naruto_hold_resolution.py` — regression tests for scope, evidence
  grades, secondary-source exclusion, rating integrity, overlay parity, merge
  output, stale-overlay rejection and the committed merged artifact.

## Integration notes

- The base dataset is unchanged. Apply the overlay with the committed merge
  script:

  ```powershell
  python scripts/apply_naruto_hold_resolution.py
  ```

  The script reads `data/naruto_evaluated_60_dataset.json` and
  `data/research/naruto/resolved_evaluations_overlay.json`, and writes the merged
  result to `data/naruto_evaluated_60_dataset.resolved.json`. It never edits the
  base file.
- Expected merged result:
  - `dattebayo:739` Rock Lee → `evaluation_status: draft`, `held: false`, no
    active `hold_reason`.
  - `dattebayo:377` Sakumo Hatake → `evaluation_status: held`, `held: true`, with
    the new evidence-ceiling `hold_reason`.
  - All seven records keep their original `power`. The Fit corrections listed
    above are the only rating changes, and every non-zero Fit in the six draft
    records now has a matching accepted evidence link; derived scores were
    recomputed. Sakumo's provisional ratings remain part of the retained hold.
  - The merge rejects an overlay whose recorded base-state fingerprint or
    before/after rating values no longer match, so a regenerated record cannot be
    silently overwritten by a stale overlay.
  - If a fingerprint rejection follows a base regeneration, do not bypass it.
    Re-read the regenerated record, re-confirm which evidence still supports each
    rating, update the audit record and overlay (including
    `data/research/naruto/resolved_evaluations_overlay.json` →
    `resolution.reviewed_from.state_sha256` and any `rating_changes` deltas), then
    rerun the merge. The one-command path above still works whenever the reviewed
    base state is unchanged.
- The existing `scripts/integrate_naruto_evaluations.py` regenerates the base
  dataset and does **not** read the overlay. If the base is regenerated, re-run
  `scripts/apply_naruto_hold_resolution.py`; the merge output is derived, so it
  is overwritten only when the merge script is re-run, not by regeneration of the
  base.
- Do not import these records into a production universe automatically. They
  remain draft research until the owner approves them.
- No artwork, live archive state, handler or `origin/main` was modified.
- No downloaded binaries were added; the wiki text is not redistributed.

## Residual risks

- Chapter locators were confirmed from the wiki's inline citations; primary
  manga scans were not stored. A spot-check against the tankōbon is the only
  remaining verification step.
- Hamura's Power 3 / alternative 4 is the main judgment call.
- Sakumo remains the one deliberately unresolved record.
