# Naruto — Inherited Evidence Findings (deferred, not changed)

These findings are pre-existing in
`data/naruto_evaluated_60_dataset.json` and are reproduced unchanged in the
derived `data/naruto_evaluated_60_dataset.resolved.json`. They were **not**
introduced or modified by the held-character resolution, which only patches the
seven held records. Changing them would alter already-reviewed Power/Fit ratings
and is therefore deferred to an owner-approved evaluation pass.

## MAD-1, MAD-4, MAD-5 — reanimated Madara scenes

`Madara Uchiha` selects the living Rinnegan form and explicitly excludes the
Edo Tensei form, but three Grade A evidence items describe reanimated-Madara
scenes:

- `MAD-1` — Five Kage and Alliance fight (reanimated).
- `MAD-4` — combined Kage assaults and Wood Release regeneration (reanimated).
- `MAD-5` — Rinnegan Chibaku Tensei and meteor attack (reanimated).

The links currently support `power:5`, `attacker:5` and `tank:4`. A correct fix
requires locating living-form chapter locators for the same ratings, then
recomputing scores and rarity. Until that pass runs, treat these ratings as
provisional.

## SAS-5 — duel summary attribution

`SAS-5` credits Sasuke with using Susanoo during the Itachi duel. In the manga,
Itachi summons Susanoo to defend against Sasuke's attack; Sasuke's own first
on-panel Susanoo use is at the Five Kage Summit (ch. 464), not the Itachi duel.
The `strategist:2` link rests on the "adapts mid-fight" description rather than
on Susanoo specifically, but the summary text is inaccurate and should be
corrected when the Sasuke record is next reviewed.

## Why this is a separate document

- The held-character milestone must not silently rewrite unrelated, previously
  reviewed ratings.
- Both items need chapter-level re-verification, not a text-only edit, because
  the support links drive derived scores and rarity.
- They are recorded here so the next Naruto evaluation pass has an explicit,
  traceable work list.
