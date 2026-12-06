"""Regression tests for the resolved-character content package and roster audit."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = (
    ROOT / "data" / "research" / "naruto" / "resolved_character_content_package.json"
)
RESOLVED = ROOT / "data" / "naruto_evaluated_60_dataset.resolved.json"
AUDIT = ROOT / "data" / "research" / "naruto" / "roster_coverage_audit.json"
MANIFEST = ROOT / "data" / "naruto_initial_60_image_manifest.json"

RESOLVED_IDS = {
    "dattebayo:739",
    "dattebayo:1296",
    "dattebayo:934",
    "dattebayo:938",
    "dattebayo:935",
    "dattebayo:936",
}


def _package() -> dict:
    return json.loads(PACKAGE.read_text(encoding="utf-8"))


def test_package_covers_exactly_the_lifted_records() -> None:
    package = _package()
    ids = [entry["character_id"] for entry in package["entries"]]
    assert len(ids) == len(set(ids)), "duplicate character entries"
    assert set(ids) == RESOLVED_IDS
    assert "dattebayo:377" not in ids  # Sakumo's hold was retained


def test_descriptions_follow_the_authoring_style() -> None:
    for entry in _package()["entries"]:
        words = entry["proposed_description"].split()
        assert 15 <= len(words) <= 30, (entry["character_id"], len(words))
        lowered = entry["proposed_description"].lower()
        for forbidden in ("strongest", "unmatched", "invincible", "legendary"):
            assert forbidden not in lowered, (entry["character_id"], forbidden)
        assert entry["supporting_references"], entry["character_id"]


def test_package_matches_the_resolved_dataset() -> None:
    resolved = json.loads(RESOLVED.read_text(encoding="utf-8"))
    by_id = {c["character_id"]: c for c in resolved["characters"]}
    for entry in _package()["entries"]:
        record = by_id[entry["character_id"]]
        assert entry["evaluation_status"] == "draft"
        assert entry["power"] == record["power"]
        assert entry["fit"] == record["fit"]
        assert entry["rarity"] == record["rarity"]
        assert entry["scores"] == record["scores"]


def test_artwork_is_reused_not_researched() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    images = {c["candidate_id"]: c for c in manifest["characters"]}
    for entry in _package()["entries"]:
        artwork = entry["artwork"]
        assert artwork["reused_existing_artwork"] is True
        assert artwork["status"] == "existing_valid_candidate"
        primary = next(
            image for image in images[entry["character_id"]]["images"]
            if image.get("status") == "valid" and image.get("sha256")
        )
        assert artwork["source_url"] == primary["url"]
        assert artwork["sha256"] == primary["sha256"]


def test_roster_audit_reports_full_coverage() -> None:
    audit = json.loads(AUDIT.read_text(encoding="utf-8"))
    assert audit["roster_size"] == audit["evaluated"] == audit["described"] == 236
    assert audit["artwork"] == 236
    assert audit["missing_evaluation"] == []
    assert audit["missing_description"] == []
    assert audit["missing_artwork"] == []
    assert audit["unclassified_absent"] == []
