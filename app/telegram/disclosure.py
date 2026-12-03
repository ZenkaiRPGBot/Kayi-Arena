"""Shared Strategic Gameplay 3.0 disclosure, victory margin, and public character info."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.resolution import MatchupWinner, RoleMatchup
from app.telegram.constants import ROLE_ORDER


class VictoryMargin(str, Enum):
    """Player-facing role victory margin classifications (presentation only)."""

    DRAW = "Draw"
    CLOSE_VICTORY = "Close Victory"
    CLEAR_VICTORY = "Clear Victory"
    DOMINANT_VICTORY = "Dominant Victory"


def classify_victory_margin(score_1: int, score_2: int) -> VictoryMargin:
    """Classify absolute score difference into player-facing margin bands.

    0: Draw; 1-10: Close Victory; 11-30: Clear Victory; 31+: Dominant Victory.
    """
    diff = abs(int(score_1) - int(score_2))
    if diff == 0:
        return VictoryMargin.DRAW
    if diff <= 10:
        return VictoryMargin.CLOSE_VICTORY
    if diff <= 30:
        return VictoryMargin.CLEAR_VICTORY
    return VictoryMargin.DOMINANT_VICTORY


@dataclass(frozen=True, slots=True)
class PublicCharacterInfo:
    """Approved, rating-free canonical character information for public UI."""

    character_id: str
    draft_description: str = ""
    overview: str = ""
    abilities: tuple[str, ...] = ()
    affiliation: str = ""
    breakdown_context: str = ""
    canonical_version_label: str = ""
    approved: bool = False


def build_dynamic_role_explanation(
    *,
    role: str,
    winner: MatchupWinner,
    margin: VictoryMargin,
    c1_name: str,
    c2_name: str,
    c1_info: PublicCharacterInfo | None = None,
    c2_info: PublicCharacterInfo | None = None,
) -> str:
    """Generate a deterministic, rating-free role comparison explanation.

    Never exposes Power, Role Fit, numerical scores, or fabricated causal claims.
    """
    role_lower = role.lower()
    if winner is MatchupWinner.DRAW:
        if c1_info and c1_info.approved and c1_info.breakdown_context and c2_info and c2_info.approved and c2_info.breakdown_context:
            return (
                f"Both {c1_name} and {c2_name} matched evenly in the {role_lower} role. "
                f"{c1_info.breakdown_context} {c2_info.breakdown_context}"
            )
        return f"Both {c1_name} and {c2_name} finished on equal footing in the {role_lower} role."

    win_name = c1_name if winner is MatchupWinner.PLAYER_1 else c2_name
    lose_name = c2_name if winner is MatchupWinner.PLAYER_1 else c1_name
    win_info = c1_info if winner is MatchupWinner.PLAYER_1 else c2_info
    lose_info = c2_info if winner is MatchupWinner.PLAYER_1 else c1_info

    margin_phrase = {
        VictoryMargin.CLOSE_VICTORY: f"{win_name} edged out {lose_name} in a close {role_lower} contest.",
        VictoryMargin.CLEAR_VICTORY: f"{win_name} took a clear advantage over {lose_name} in the {role_lower} role.",
        VictoryMargin.DOMINANT_VICTORY: f"{win_name} held a decisive edge over {lose_name} in the {role_lower} role.",
    }[margin]

    parts = [margin_phrase]
    if win_info and win_info.approved and win_info.breakdown_context:
        parts.append(win_info.breakdown_context)
    if lose_info and lose_info.approved and lose_info.breakdown_context:
        parts.append(f"Against this, {lose_info.breakdown_context}")
    return " ".join(parts)


@dataclass(frozen=True, slots=True)
class RoleMarginProfile:
    """Per-role win rates (draws in denominator) and margin win/loss counts."""

    role_win_rates: Mapping[str, float | None]
    role_totals: Mapping[str, int]
    close_won: int
    close_lost: int
    clear_won: int
    clear_lost: int
    dominant_won: int
    dominant_lost: int
    drawn_roles: int
    has_resolved_roles: bool


def compute_role_and_margin_stats(
    records: Sequence[Any],
    player_id: str,
) -> RoleMarginProfile:
    """Compute role win rates and victory-margin counts from immutable match records.

    Forfeits, abandoned matches, and records without a resolution are skipped
    so artificial role outcomes are never fabricated. Drawn roles are included
    in the role win-rate denominator.
    """
    role_wins: dict[str, int] = {r: 0 for r in ROLE_ORDER}
    role_total: dict[str, int] = {r: 0 for r in ROLE_ORDER}
    close_won = close_lost = clear_won = clear_lost = dom_won = dom_lost = drawn = 0
    any_roles = False

    for rec in records:
        outcome = getattr(rec, "outcome", None)
        res = getattr(outcome, "resolution", None) if outcome is not None else None
        if res is None:
            continue
        p1_id = getattr(rec, "player_1_id", "")
        p2_id = getattr(rec, "player_2_id", "")
        if player_id == p1_id:
            player_side = MatchupWinner.PLAYER_1
        elif player_id == p2_id:
            player_side = MatchupWinner.PLAYER_2
        else:
            continue

        for m in res.matchups:
            any_roles = True
            role_key = m.role.title()
            if role_key in role_total:
                role_total[role_key] += 1
            margin = classify_victory_margin(m.player_1.score, m.player_2.score)
            if m.winner is MatchupWinner.DRAW:
                drawn += 1
                continue
            won = m.winner is player_side
            if won and role_key in role_wins:
                role_wins[role_key] += 1
            if margin is VictoryMargin.CLOSE_VICTORY:
                if won:
                    close_won += 1
                else:
                    close_lost += 1
            elif margin is VictoryMargin.CLEAR_VICTORY:
                if won:
                    clear_won += 1
                else:
                    clear_lost += 1
            elif margin is VictoryMargin.DOMINANT_VICTORY:
                if won:
                    dom_won += 1
                else:
                    dom_lost += 1

    rates: dict[str, float | None] = {
        r: (round((role_wins[r] / role_total[r]) * 100.0, 1) if role_total[r] > 0 else None)
        for r in ROLE_ORDER
    }
    return RoleMarginProfile(
        role_win_rates=rates,
        role_totals=role_total,
        close_won=close_won,
        close_lost=close_lost,
        clear_won=clear_won,
        clear_lost=clear_lost,
        dominant_won=dom_won,
        dominant_lost=dom_lost,
        drawn_roles=drawn,
        has_resolved_roles=any_roles,
    )


DEFAULT_PUBLIC_INFO_PATH = Path(__file__).resolve().parents[2] / "data" / "audit" / "public_character_info_candidates.json"


def character_id_aliases(character_id: str) -> tuple[str, ...]:
    """Return canonical and `:`/`_` separator-normalized aliases for a character ID."""
    cid = str(character_id or "").strip()
    if not cid:
        return ()
    aliases = [cid]
    if ":" in cid:
        alt = cid.replace(":", "_")
        if alt not in aliases:
            aliases.append(alt)
    if "_" in cid:
        alt = cid.replace("_", ":", 1)
        if alt not in aliases:
            aliases.append(alt)
    return tuple(aliases)


class PublicInfoMap(dict[str, PublicCharacterInfo]):
    """Dictionary of PublicCharacterInfo supporting `:`/`_` ID alias lookups without inflating len()."""

    def _resolve_key(self, key: object) -> str | None:
        if super().__contains__(key):
            return key  # type: ignore[return-value]
        if isinstance(key, str):
            for alias in character_id_aliases(key):
                if super().__contains__(alias):
                    return alias
        return None

    def __contains__(self, key: object) -> bool:
        return self._resolve_key(key) is not None

    def __getitem__(self, key: str) -> PublicCharacterInfo:
        resolved = self._resolve_key(key)
        if resolved is None:
            raise KeyError(key)
        return super().__getitem__(resolved)

    def get(self, key: str, default: PublicCharacterInfo | None = None) -> PublicCharacterInfo | None:  # type: ignore[override]
        resolved = self._resolve_key(key)
        if resolved is None:
            return default
        return super().__getitem__(resolved)


def load_public_character_info_map(
    path: Path | None = None,
) -> dict[str, PublicCharacterInfo]:
    """Load staged/approved public character descriptions from disk.

    Entries with ``approved=False`` are still returned as PublicCharacterInfo
    objects with ``approved=False`` so UI renderers enforce the approval gate
    and show honest fallbacks until owner approval is granted.
    """
    target = path or DEFAULT_PUBLIC_INFO_PATH
    if not target.exists():
        return {}
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return {}

    result = PublicInfoMap()
    for key in ("naruto_candidates", "one_piece_candidates"):
        rows = payload.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            cid = str(row.get("character_id") or "").strip()
            if not cid:
                continue
            info = PublicCharacterInfo(
                character_id=cid,
                draft_description=str(row.get("draft_description") or ""),
                overview=str(row.get("overview") or ""),
                abilities=tuple(str(a) for a in (row.get("abilities") or []) if str(a).strip()),
                affiliation=str(row.get("affiliation") or ""),
                breakdown_context=str(row.get("breakdown_context") or ""),
                canonical_version_label=str(row.get("canonical_version_label") or ""),
                approved=bool(row.get("approved", False)),
            )
            result[cid] = info
    return result
