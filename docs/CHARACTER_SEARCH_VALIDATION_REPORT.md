# Character Search Validation Report (`/search`)

**Module:** [`app/database/search.py`](../app/database/search.py) (`search_characters_offline`)  
**Dependencies:** Zero AI providers, zero external search APIs, zero runtime network calls.

---

## 1. Matching Precedence & Capabilities

1. **Exact Normalized Full Name** (`Naruto Uzumaki`)
2. **Exact Normalized Alias** (`4th Hokage` → `Minato Namikaze`)
3. **Exact / Reordered Tokens** (`Uchiha Itachi` → `Itachi Uchiha`, `Uchiha` → multiple Uchiha matches)
4. **Prefix & Partial Matches**
5. **Length-Aware Damerau-Levenshtein (OSA) Fuzzy Matching** (`<= 2` chars: 0 edits; `3–5`: 1 edit; `6–9`: 2 edits; `10+`: 3 edits)

## 2. Validated Test Cases (`tests/test_strategic_gameplay_3_and_archive_2.py`)

| Query | Expected Match | Behavior Verified |
|---|---|---|
| `Naruto` | `Naruto Uzumaki` | Exact token / prefix match |
| `Uchiha` | `Itachi Uchiha`, `Sasuke Uchiha` | Multiple matching characters (Collection screen) |
| `Uchiha Itachi` | `Itachi Uchiha` | Reordered token match |
| `Kakasi` | `Kakashi Hatake` | Missing letter fuzzy match |
| `Shikamarro` | `Shikamaru Nara` | Extra/substituted letter fuzzy match |
| `Lufy` | `Monkey D. Luffy` | Missing letter fuzzy match |
| `Zorro` | `Roronoa Zoro` | Extra letter fuzzy match |
| `4th Hokage` | `Minato Namikaze` | Unique alias match → opens Character Profile directly |
| `""` / `"zzzzunknown"` | `()` | Graceful empty / no-results handling |
