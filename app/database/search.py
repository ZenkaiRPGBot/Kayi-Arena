"""Deterministic offline fuzzy character search (no AI or network dependencies)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from app.database.browser import normalize_search_text
from app.database.models import CharacterEntry

_PUNCT_SPACE_RE = re.compile(r"[^\w\s]", re.UNICODE)


def _clean_tokens(text: str) -> tuple[str, ...]:
    norm = normalize_search_text(text)
    cleaned = _PUNCT_SPACE_RE.sub(" ", norm)
    return tuple(tok for tok in cleaned.split() if tok)


def _clean_joined(text: str) -> str:
    return " ".join(_clean_tokens(text))


def _osa_distance(a: str, b: str) -> int:
    """Optimal String Alignment (restricted Damerau-Levenshtein) distance."""
    la, lb = len(a), len(b)
    if a == b:
        return 0
    if la == 0:
        return lb
    if lb == 0:
        return la
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            val = min(
                d[i - 1][j] + 1,      # deletion
                d[i][j - 1] + 1,      # insertion
                d[i - 1][j - 1] + cost,  # substitution
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                val = min(val, d[i - 2][j - 2] + 1)  # transposition
            d[i][j] = val
    return d[la][lb]


def _max_fuzzy_edits(token_len: int) -> int:
    if token_len <= 2:
        return 0
    if token_len <= 5:
        return 1
    if token_len <= 9:
        return 2
    return 3


@dataclass(frozen=True, slots=True)
class CharacterSearchResponse:
    """Result of deterministic offline character search."""

    query: str
    matches: tuple[CharacterEntry, ...]
    exact_unique: bool


def search_characters_offline(
    characters: Sequence[CharacterEntry],
    query: str,
    *,
    limit: int = 50,
) -> CharacterSearchResponse:
    """Search published characters using deterministic precedence and fuzzy matching.

    Precedence:
      1. Exact normalized full name
      2. Exact normalized alias
      3. Exact token / reordered token match (e.g. 'Uchiha Itachi' -> 'Itachi Uchiha')
      4. Prefix & partial token/substring match
      5. Length-aware Damerau-Levenshtein fuzzy match
    """
    q_clean = _clean_joined(query)
    q_tokens = _clean_tokens(query)
    if not q_clean or not q_tokens:
        return CharacterSearchResponse(query=query, matches=(), exact_unique=False)

    q_compact = q_clean.replace(" ", "")
    scored: list[tuple[tuple[int, int, str], CharacterEntry]] = []
    exact_full_hits: list[CharacterEntry] = []
    exact_alias_hits: list[CharacterEntry] = []

    for ch in characters:
        name_clean = _clean_joined(ch.name)
        name_tokens = _clean_tokens(ch.name)
        name_compact = name_clean.replace(" ", "")
        alias_cleans = [_clean_joined(a) for a in ch.aliases if a]
        alias_tokens_list = [_clean_tokens(a) for a in ch.aliases if a]

        # 1. Exact normalized full name
        if q_clean == name_clean or q_compact == name_compact:
            exact_full_hits.append(ch)
            scored.append(((0, 0, name_clean), ch))
            continue

        # 2. Exact normalized alias
        if any(q_clean == ac or q_compact == ac.replace(" ", "") for ac in alias_cleans):
            exact_alias_hits.append(ch)
            scored.append(((1, 0, name_clean), ch))
            continue

        # 3. Exact token or reordered token match
        q_set = set(q_tokens)
        n_set = set(name_tokens)
        if q_set.issubset(n_set) or any(q_set.issubset(set(at)) for at in alias_tokens_list):
            # Prefer full token set match over single-token surname/first-name match
            sub_rank = 0 if q_set == n_set else 1
            scored.append(((2, sub_rank, name_clean), ch))
            continue

        # 4. Prefix / partial match (only for queries >= 2 chars)
        if len(q_compact) >= 2:
            if (
                any(nt.startswith(qt) for qt in q_tokens for nt in name_tokens)
                or q_compact in name_compact
                or any(q_clean in ac or q_compact in ac.replace(" ", "") for ac in alias_cleans)
            ):
                is_prefix = any(nt.startswith(q_tokens[0]) for nt in name_tokens)
                scored.append(((3, 0 if is_prefix else 1, name_clean), ch))
                continue

        # 5. Fuzzy similarity (length-aware OSA distance per token & compact name)
        if len(q_compact) >= 3:
            best_dist = 999
            if len(q_tokens) == 1:
                qt = q_tokens[0]
                max_ed = _max_fuzzy_edits(len(qt))
                if max_ed > 0:
                    for nt in name_tokens:
                        if abs(len(nt) - len(qt)) <= max_ed:
                            best_dist = min(best_dist, _osa_distance(qt, nt))
                    for at in alias_tokens_list:
                        for tok in at:
                            if abs(len(tok) - len(qt)) <= max_ed:
                                best_dist = min(best_dist, _osa_distance(qt, tok))
                    if abs(len(name_compact) - len(qt)) <= max_ed:
                        best_dist = min(best_dist, _osa_distance(qt, name_compact))
                    if best_dist <= max_ed:
                        scored.append(((4, best_dist, name_clean), ch))
            else:
                # Multi-token fuzzy: each query token must match a name/alias token within threshold
                all_cand_tokens = list(name_tokens) + [t for at in alias_tokens_list for t in at]
                total_dist = 0
                ok = True
                for qt in q_tokens:
                    max_ed = _max_fuzzy_edits(len(qt))
                    d_tok = min(
                        (_osa_distance(qt, ct) for ct in all_cand_tokens if abs(len(ct) - len(qt)) <= max_ed),
                        default=999,
                    )
                    if d_tok > max_ed:
                        ok = False
                        break
                    total_dist += d_tok
                if ok:
                    scored.append(((4, total_dist, name_clean), ch))

    if len(exact_full_hits) == 1:
        return CharacterSearchResponse(query=query, matches=(exact_full_hits[0],), exact_unique=True)
    if not exact_full_hits and len(exact_alias_hits) == 1:
        return CharacterSearchResponse(query=query, matches=(exact_alias_hits[0],), exact_unique=True)

    scored.sort(key=lambda item: item[0])
    results = tuple(ch for _, ch in scored[:limit])
    return CharacterSearchResponse(query=query, matches=results, exact_unique=False)
