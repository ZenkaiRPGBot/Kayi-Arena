"""Automated Disclosure Surface Audit for Strategic Gameplay 3.0 Readiness."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.database.browser import PUBLIC_CHARACTER_ALLOWLIST


def build_disclosure_inventory() -> dict[str, Any]:
    surfaces = [
        {
            "surface": "Draft Action Card",
            "module": "app/telegram/texts.py",
            "symbol": "render_revealed_character_card",
            "audience": "match_players_and_group",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": False,
            "exposes_rarity": True,
            "migration_action": "Optional: add approved canonical description when Character Archive 2.0 / disclosure policy is approved.",
        },
        {
            "surface": "Draft Board",
            "module": "app/telegram/texts.py",
            "symbol": "render_draft_board",
            "audience": "match_players_and_group",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": False,
            "exposes_rarity": False,
            "migration_action": "No rating leakage; optional structural/role-hint additions only if approved.",
        },
        {
            "surface": "Arena Results",
            "module": "app/telegram/texts.py",
            "symbol": "render_match_results",
            "audience": "match_players_and_group",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": True,
            "exposes_team_scores": True,
            "exposes_rarity": False,
            "migration_action": "Migrate to policy-aware projection (hide /700 and per-role scores if outcomes-only or Structure+Canon approved).",
        },
        {
            "surface": "Battle Breakdown",
            "module": "app/telegram/texts.py",
            "symbol": "render_detailed_result_page",
            "audience": "match_players_and_group",
            "exposes_power": True,
            "exposes_fit": True,
            "exposes_role_scores": True,
            "exposes_team_scores": True,
            "exposes_rarity": False,
            "migration_action": "Primary leakage target: exposes Power / Fit / Score for all 7 roles; gate or replace under approved policy.",
        },
        {
            "surface": "Match History List",
            "module": "app/telegram/texts.py",
            "symbol": "render_profile_history",
            "audience": "self_or_owner_only",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": False,
            "exposes_rarity": False,
            "migration_action": "Preserve self-only + owner exception authorization.",
        },
        {
            "surface": "Historical Match Details",
            "module": "app/telegram/texts.py",
            "symbol": "render_historical_match_details",
            "audience": "self_or_owner_only",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": True,
            "exposes_team_scores": True,
            "exposes_rarity": False,
            "migration_action": "Apply policy-specific rendering; preserve immutable DB record.",
        },
        {
            "surface": "Historical Battle Breakdown",
            "module": "app/telegram/texts.py",
            "symbol": "render_historical_battle_breakdown",
            "audience": "self_or_owner_only",
            "exposes_power": True,
            "exposes_fit": True,
            "exposes_role_scores": True,
            "exposes_team_scores": True,
            "exposes_rarity": False,
            "migration_action": "Apply policy-specific rendering; preserve immutable DB record.",
        },
        {
            "surface": "Player Statistics",
            "module": "app/telegram/texts.py",
            "symbol": "render_profile_statistics",
            "audience": "self_or_owner_only",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": True,
            "exposes_rarity": False,
            "migration_action": "Replace avg_team_score/700 and highest_team_score/700 with role-outcome stats if approved.",
        },
        {
            "surface": "Player Profile Card (1900x800 PNG)",
            "module": "app/telegram/profile_card.py",
            "symbol": "render_profile_card",
            "audience": "self_or_owner_only",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": False,
            "exposes_rarity": False,
            "migration_action": "Include disclosure/ranking version in card cache key when updated.",
        },
        {
            "surface": "Existing /list Catalogue",
            "module": "app/telegram/texts.py",
            "symbol": "render_catalogue_page",
            "audience": "all_players",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": False,
            "exposes_rarity": True,
            "migration_action": "Upgrade to Character Archive 2.0 using CharacterBrowserService.",
        },
        {
            "surface": "Character Browser Public Allowlist",
            "module": "app/database/browser.py",
            "symbol": "PUBLIC_CHARACTER_ALLOWLIST",
            "audience": "all_players",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": False,
            "exposes_rarity": True,
            "migration_action": "Ready for reuse; already includes 'description' and excludes private evaluation fields.",
        },
        {
            "surface": "Arena Logs Channel",
            "module": "app/telegram/gameplay_logs.py",
            "symbol": "ArenaLogEmitter",
            "audience": "configured_log_channel",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": True,
            "exposes_rarity": False,
            "migration_action": "Align /700 score line with approved group disclosure policy (or keep owner-only).",
        },
        {
            "surface": "Admin Commands",
            "module": "app/telegram/handlers/admin.py",
            "symbol": "cmd_admin_*",
            "audience": "bot_owner_only",
            "exposes_power": True,
            "exposes_fit": True,
            "exposes_role_scores": True,
            "exposes_team_scores": False,
            "exposes_rarity": True,
            "migration_action": "Retain strictly owner-only diagnostics.",
        },
        {
            "surface": "Public HTTP Endpoints",
            "module": "app/telegram/web.py",
            "symbol": "build_health_app",
            "audience": "public_http",
            "exposes_power": False,
            "exposes_fit": False,
            "exposes_role_scores": False,
            "exposes_team_scores": False,
            "exposes_rarity": False,
            "migration_action": "No change needed (health/ping/webhook only).",
        },
        {
            "surface": "Repository-Visible Evaluation JSONs",
            "module": "data/naruto_*.json",
            "symbol": "git_repo_data",
            "audience": "public_github_if_repo_public",
            "exposes_power": True,
            "exposes_fit": True,
            "exposes_role_scores": True,
            "exposes_team_scores": False,
            "exposes_rarity": True,
            "migration_action": "Repo visibility limitation: private ratings in git history remain visible unless repo is private; do not promise perfect secrecy.",
        },
    ]

    naruto_eval_files = sorted(
        str(p.relative_to(REPO_ROOT)).replace("\\", "/")
        for p in (REPO_ROOT / "data").glob("naruto*eval*.json")
    )
    return {
        "public_character_allowlist": list(PUBLIC_CHARACTER_ALLOWLIST),
        "surface_count": len(surfaces),
        "player_facing_rating_exposure_surfaces": [
            s["surface"]
            for s in surfaces
            if s["audience"] in {"match_players_and_group", "self_or_owner_only"}
            and (s["exposes_power"] or s["exposes_fit"] or s["exposes_role_scores"] or s["exposes_team_scores"])
        ],
        "repo_visible_naruto_eval_files_count": len(naruto_eval_files),
        "surfaces": surfaces,
    }


def main() -> None:
    inv = build_disclosure_inventory()
    out_path = REPO_ROOT / "data" / "audit" / "strategic_gameplay_3_disclosure_inventory.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(inv, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {out_path} ({inv['surface_count']} surfaces; {len(inv['player_facing_rating_exposure_surfaces'])} player-facing rating surfaces)")


if __name__ == "__main__":
    main()
