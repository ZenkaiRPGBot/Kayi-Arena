"""Baseline disclosure surface tests for Strategic Gameplay 3.0 readiness."""

from __future__ import annotations

import json
from pathlib import Path

from app.database.browser import PUBLIC_CHARACTER_ALLOWLIST
from scripts.audit_disclosure_surfaces import build_disclosure_inventory

REPO_ROOT = Path(__file__).resolve().parents[1]
INV_PATH = REPO_ROOT / "data" / "audit" / "strategic_gameplay_3_disclosure_inventory.json"


def test_browser_allowlist_excludes_private_evaluations() -> None:
    forbidden = {"power", "fit", "scores", "evidence", "source_references"}
    assert forbidden.isdisjoint(set(PUBLIC_CHARACTER_ALLOWLIST))
    assert "description" in PUBLIC_CHARACTER_ALLOWLIST


def test_disclosure_inventory_matches_live_builder() -> None:
    saved = json.loads(INV_PATH.read_text(encoding="utf-8"))
    live = build_disclosure_inventory()
    assert saved == live
    assert set(saved["player_facing_rating_exposure_surfaces"]) == {
        "Arena Results",
        "Battle Breakdown",
        "Historical Match Details",
        "Historical Battle Breakdown",
        "Player Statistics",
    }
