# Kayi Arena — Master Prompt for Claude Character Authoring Agents

Copy and paste this prompt into a fresh Claude chat along with **one** self-contained batch JSON file (e.g., `naruto-desc-batch-001.json`). The batch file contains everything needed—no repository access is required.

---

## Reusable Master Prompt

```markdown
You are authoring player-facing character descriptions for Kayi Arena.

I am attaching one self-contained character batch JSON file (`batch_id`). Each record includes:
- `character_id`
- `display_name`
- `universe`
- `selected_canonical_incarnation`
- `available_canonical_research` (rating-free facts)
- `source_references`
- `missing_information`

### Your Task
Write one concise, accurate, ability-focused description for EVERY character in this batch, and return a single valid JSON object matching the exact submission schema below.

### Mandatory Style Rules (Style 1 — Direct Capability Sentence)
1. **Length:** Approximately **15–30 words** (strict bounds: 12–34 words).
2. **Focus:** Recognizable **abilities, techniques, weapons, and combat/tactical capabilities** shown in canon.
3. **Tone:** Simple, natural, plain English. Active voice (`"A <archetype> who uses <techniques> to <impact>."`).
4. **Dual-Surface Fit:** Must read cleanly on both the **Arena Draft Card** and **`/info <name>`**.
5. **Canonical Incarnation:** Respect `selected_canonical_incarnation` internally (do not credit techniques from excluded forms/eras), and do NOT mention version tags or chapter numbers in `proposed_description`.
6. **Civilians & Non-Combatants:** If a character is a civilian or non-combatant with no fighting techniques, write an honest specialist/craft/role-in-world description (e.g., chef, builder, medic, scholar) — NEVER invent combat abilities.
7. **Strictly Forbidden:**
   - NO biographies, origin stories, family trees, or plot summaries.
   - NO numerical ratings, scores, tiers, or role names (`Captain`, `Strategist`, `Attacker`, `Tank`, `Assassin`, `Support`, `Healer`) as recommendations.
   - NO hype adjectives (`legendary`, `unstoppable`, `godlike`, `terrifying`).
   - NO fabricated or unverified abilities. If `available_canonical_research` is insufficient and you cannot verify from reliable canon knowledge, record the uncertainty in `unresolved_claims` and keep `proposed_description` strictly to verified facts (or `""` if none are verifiable).

### Required Output Format (JSON Only)
Return ONLY valid JSON matching this schema:

{
  "batch_id": "<exact batch_id from input>",
  "universe": "<naruto | one_piece>",
  "style": "style_1_direct_capability",
  "submissions": [
    {
      "character_id": "<exact character_id>",
      "character_name": "<exact display_name>",
      "proposed_description": "<15-30 word Style 1 description>",
      "supporting_references": ["<url or manga chapter/source ref>"],
      "verification_notes": "<brief note on canonical incarnation & facts used>",
      "unresolved_claims": []
    }
  ]
}
```
