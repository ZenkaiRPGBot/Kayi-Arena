"""Attack on Titan census dispositions: held and excluded records.

Every discovered character has an explicit final disposition. Held records are
eligible in principle but lack enough verified evidence for reliable ratings.
Excluded records are unnamed roles, generic groups or non-canon material.
"""

# Held: identity is established but evidence is too thin or mythological to
# assign reliable Power / Role Fit values without fabrication.
HELD = [
    {
        "name": "Helos",
        "slug": "helos",
        "species": "human",
        "affiliation": "Myth / Eldian legend",
        "reason": "In-universe legendary hero said to have defeated the Titans; the story is presented as myth/propaganda and no canonical feats are demonstrated. Rating would be fabricated.",
        "references": ["Manga: Marley arc (ch. 86-89)", "Attack on Titan Character Encyclopedia"],
    },
    {
        "name": "Devil of All Earth",
        "slug": "devil_of_all_earth",
        "species": "non_human",
        "affiliation": "Myth / origin of the Titans",
        "reason": "Mythological entity shown only in the origin legend making a pact with Ymir Fritz. Its nature, abilities and agency are not directly demonstrated, so combat ratings cannot be evidenced.",
        "references": ["Manga: Marley arc (ch. 86-89)", "Manga: final battle (ch. 130-139)"],
    },
]

# Excluded: unnamed roles, unnamed relatives, generic groups and non-canon.
EXCLUDED = [
    ("Buchwald", "Jean Kirstein's horse; an animal companion, not a playable character"),
    ("11th Commander", "unnamed historical Survey Corps commander; no personal identity or feats"),
    ("Orvud District Garrison commander", "unnamed role-only background officer"),
    ("Rod's wife", "unnamed Reiss consort; no personal identity"),
    ("Rod and Uri's father", "unnamed Reiss patriarch; no personal identity"),
    ("Jean's mother", "unnamed relative; no independent identity"),
    ("Petra's father", "unnamed relative; no independent identity"),
    ("Stohess District Mayor", "unnamed role-only official"),
    ("Ms. Springer", "unnamed relative; no independent identity"),
    ("Survey Corpsman Braun's mother", "unnamed relative; no independent identity"),
    ("Grandfather Arlert", "unnamed relative; no independent identity"),
    ("Mrs. Arlert", "unnamed relative; no independent identity"),
    ("Mr. Arlert", "unnamed relative; no independent identity"),
    ("The three robbers", "generic unnamed group; not individually identified"),
    ("Mikasa's mother", "unnamed relative; no independent identity"),
    ("Kenny's grandfather", "unnamed relative; no independent identity"),
    ("Erwin's father", "unnamed relative; no independent identity"),
    ("Mrs. Yeager", "unnamed relative; no independent identity"),
    ("Reiner's father", "unnamed relative; no independent identity"),
    ("Clown", "unnamed background performer; no identity or feats"),
    ("Mr. Springer", "unnamed relative; no independent identity"),
    ("Mikarin", "non-canon Junior High character"),
    ("Leon", "non-canon Junior High character"),
    ("Junichi", "non-canon Junior High character"),
]

EXCLUDED_REASONS = {
    "unnamed": "Unnamed role or relative without a stable individual identity; excluded under census policy.",
    "generic": "Generic group or crowd without individually identifiable members; excluded under census policy.",
    "non_canon": "Non-canon spin-off character; excluded from canon ratings.",
}
