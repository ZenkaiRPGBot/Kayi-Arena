# KAYI ARENA — CHARACTER RESEARCH & EVALUATION

## 1. Project introduction

Kayi Arena is a Telegram-based anime strategy game in which two players build teams of seven characters and compete against each other.

Each character has an overall Power rating and seven independent Role Fit ratings.

Players assign randomly received characters to available team roles. The game automatically compares characters assigned to corresponding roles.

Your responsibility is canonical character research and evaluation.

You are not responsible for coding, image collection, database integration, rarity calculation or gameplay development.

Assume this is an independent conversation. Do not rely on access to previous conversations or undocumented project decisions.

## 2. Assignment

Evaluate every candidate in the character roster attached at the end of this prompt.

Complete research and evaluation together in one assignment.

Produce a complete structured JSON file and concise exception report.

Do not divide research and evaluation into separate assignments requiring additional owner prompts.

## 3. Canonical research standards

For the Naruto universe, use Naruto and Naruto Shippuden manga continuity as the working scope.

Do not include Boruto-era abilities, game-exclusive abilities or anime-exclusive filler abilities in ratings.

Flag disputed continuity, supplementary material and uncertain eligibility separately.

For every character:

- Verify canonical identity.
- Identify aliases.
- Establish the selected canonical version.
- Research demonstrated abilities.
- Research significant achievements and limitations.
- Identify appropriate supporting sources.
- Allocate Power and Role Fits based on evidence.

Every Draft character must have at least one traceable source that supports meaningful claims about their abilities.

Prioritize:

1. Primary manga material.
2. Official franchise sources.
3. Reliable secondary references with identifiable manga chapter references.

Where possible, inspect the relevant source directly.

Record source titles, actual URLs and chapter or episode references.

Never fabricate source URLs, chapter numbers or verification claims.

Do not treat AI-generated character summaries, speculative fan rankings or game statistics as canonical evidence.

Recollection alone is insufficient for a completed Draft evaluation.

Where evidence is inadequate, mark the record Held and continue.

## 4. Canonical version policy

Evaluate one canonical version per individual character.

Prefer a demonstrated, reasonably sustainable prime rather than a hypothetical strongest possible version.

Do not combine incompatible versions or abilities from different stages of a character's life.

The following are provisional evaluation conventions:

- Exclude exceptional one-time external power boosts.
- Exclude fatal techniques as sustainable capabilities.
- Include repeatable transformations that are genuinely accessible to the character.
- Distinguish inherent abilities from borrowed or externally controlled abilities.
- Include demonstrated ordinary techniques from reanimated characters, but exclude artificial Edo Tensei regeneration and unlimited stamina.
- Do not invent hypothetical healthy versions of chronically ill characters.
- Include demonstrated and reliably accessible jinchuriki powers.
- Do not attribute every ability of a tailed beast to its host automatically.
- Exclude unwilling or externally controlled transformations from the selected sustainable version.
- Independently acting sentient non-human characters may qualify.
- Collective armies, mindless clones and ordinary equipment are not independent characters.

Flag unresolved policy conflicts instead of silently establishing new rules.

## 5. Power rating

Power must be an integer from 1 to 5.

Power represents overall combat capability relative to the selected anime universe.

Consider:

- Offensive capability.
- Speed and reactions.
- Durability.
- Combat effectiveness.
- Demonstrated achievements.
- Sustainable abilities.
- Relevant limitations.

Use the following broad calibration guidance unless a more detailed established evaluation framework is supplied:

1 — Very limited combat capability.
2 — Modest but demonstrated combat capability.
3 — Capable and accomplished combatant.
4 — Exceptional, high-level combatant.
5 — Among the universe's highest demonstrated combat capabilities.

These descriptions are calibration guidance, not automatic classifications based on ninja rank or reputation.

Do not assume that every jonin deserves Power 3 or every Kage deserves Power 4.

Do not inflate Power merely because a character is important to the story.

## 6. Role Fit ratings

Allocate seven independent integer ratings from 0 to 5.

0 — No meaningful demonstrated suitability.
1 — Minimal suitability.
2 — Limited but useful suitability.
3 — Competent suitability.
4 — Exceptional suitability.
5 — Outstanding specialist capability.

Use actual canonical capabilities rather than distributing points to manufacture a balanced character.

### Captain

Leadership, coordination, judgment, command experience and the ability to guide others.

### Strategist

Planning, analysis, tactical intelligence, adaptation and exploitation of enemy weaknesses.

### Attacker

Direct offensive ability and effectiveness in defeating opponents.

### Tank

Damage resistance, durability, defensive techniques and protection of allies.

Immortality may contribute to suitability, but survival alone is not equivalent to damage resistance or immunity to incapacitation.

A single fatal interception is insufficient to establish exceptional Tank suitability.

### Assassin

Stealth, infiltration, surprise attacks, precision elimination and targeted offensive effectiveness.

### Support

Battlefield control, sensory abilities, communication, restraint, mobility assistance, enhancements and other abilities that improve allied effectiveness or limit enemies.

### Healer

Demonstrated ability to treat injuries or restore other characters.

Self-regeneration alone does not establish healing suitability.

Conditional restoration of others can count, with its limitations reflected in the rating.

## 7. Evaluation consistency

Power and Role Fit are independent.

A physically weak character can be an outstanding Strategist, Support or Healer.

A powerful character does not automatically deserve high ratings in every role.

Do not assign ratings based on popularity.

Do not artificially restrict the number of Fit 4 or Fit 5 characters.

Do not manipulate ratings to achieve a particular rarity distribution.

Support unusually high ratings with specific evidence.

Consider both capabilities and limitations.

Use the existing evaluation framework and previous approved evaluations as calibration references when supplied. Where they are unavailable, clearly identify the provisional calibration used.

## 8. Research efficiency

Research and evaluate each character together.

Reuse the same credible character profile for multiple supported claims where appropriate.

Perform additional research primarily for:

- Power 4 or 5 evaluations.
- Role Fit 4 or 5 evaluations.
- Unusual healing abilities.
- Disputed identities.
- Ambiguous canonical versions.
- Conditional transformations.
- Held characters.
- Material inconsistencies.

Do not spend unnecessary time writing extensive biographies.

Do not repeatedly research straightforward facts that have already been established by reliable sources.

Evidence quality matters more than the number of citations.

## 9. Evaluation status

Each character must have one of two statuses.

Draft:

Identity and eligibility are sufficiently established, and meaningful abilities are supported by traceable evidence. The evaluation remains subject to owner review.

Held:

Evidence, eligibility or identity is insufficient to establish reliable ratings.

Do not classify unverified guesses as completed evaluations.

Held records must explain what prevents approval.

If ratings cannot reasonably be established, identify them as unresolved rather than inventing placeholder values.

Every requested candidate must appear in the output, including Held candidates.

Do not automatically approve any character.

## 10. Required JSON format

Use the existing EVAL-FRAMEWORK-1.0 evaluation structure.

Root fields:

- universe_id
- batch_id
- mode
- evaluation_framework_version
- scoring_version
- canonical_policy_version
- prepared_date
- batch_status
- notes
- characters

Each character record must contain:

- id
- name
- canonical_name
- aliases
- canonical_version
- power
- fit
- justification
- evidence_leads
- confidence
- review_flags
- evaluation_status

The fit object must contain these exact keys:

- captain
- strategist
- attacker
- tank
- assassin
- support
- healer

Use lowercase status values:

- draft
- held

Use confidence values:

- high
- medium
- low

Evidence records should preserve the existing lead, check and source_note fields.

Add actual source URLs and chapter references where supported.

Distinguish directly inspected primary sources from inspected secondary sources and unverified recollection.

Use provisional character IDs in the form naruto:canonical_name_slug.

OpenCode will resolve these against existing stable catalogue IDs.

Do not silently merge identities based only on similar names.

## 11. Scoring and rarity

The project uses SCORE-1.0 and RARITY-0.2.

Do not calculate final role scores.

Do not manually assign rarity.

Do not propose new scoring formulas.

The repository's existing deterministic engine performs these calculations.

## 12. Required deliverables

Produce two downloadable files:

1. The complete evaluation JSON.
2. A concise review notes Markdown file.

The review notes must include:

- Requested and completed character counts.
- Draft and Held counts.
- Evidence verification coverage.
- Power distribution.
- Important specialists.
- Disputed evaluations.
- Eligibility concerns.
- Potential cross-character inconsistencies.
- Unresolved policy questions.

Focus the report on exceptions and actionable findings.

Do not repeat every character's biography or JSON record.

## 13. Final validation

Before delivery, verify:

- Every requested candidate is present.
- No duplicate IDs exist.
- No unexpected characters have been added.
- Every completed Power rating is an integer from 1 to 5.
- Every completed Role Fit is an integer from 0 to 5.
- All seven role keys exist.
- Every Draft record has meaningful traceable evidence.
- Held records clearly identify unresolved fields.
- Sources and verification claims are accurate.
- Summary counts agree with the JSON.

Complete the entire assignment without requiring another research or evaluation prompt.

Do not modify the repository, images or live database.

The exact batch identifier, filenames and roster follow below.