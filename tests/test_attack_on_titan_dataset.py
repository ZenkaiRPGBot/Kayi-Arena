"""Regression tests for the Attack on Titan research dataset.

These tests validate the import-ready KA-IMPORT-1.0 batches and the census
dispositions without touching production universes or the network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.database import CharacterDatabase
from app.database.io import import_catalogue_batch, import_evaluation_batch
from app.scoring.rarity_v02 import classify_rarity_v02

DATA = Path(__file__).resolve().parents[1] / "data" / "research" / "attack_on_titan"
ROLES = {"captain", "strategist", "attacker", "tank", "assassin", "support", "healer"}

CATALOGUE = json.loads((DATA / "attack_on_titan_catalogue.json").read_text(encoding="utf-8"))
EVALUATIONS = json.loads((DATA / "attack_on_titan_evaluations.json").read_text(encoding="utf-8"))
CENSUS = json.loads((DATA / "census.json").read_text(encoding="utf-8"))


def _word_count(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9'\-]+", text))


def test_census_has_disposition_for_everyone() -> None:
    assert CENSUS
    dispositions = {c["disposition"] for c in CENSUS}
    assert dispositions <= {"evaluated", "held", "excluded"}
    assert all(c.get("reason") for c in CENSUS if c["disposition"] in {"held", "excluded"})
    ids = [c["character_id"] for c in CENSUS if c["character_id"]]
    assert len(ids) == len(set(ids))


def test_catalogue_and_evaluation_ids_match() -> None:
    assert CATALOGUE["format_version"] == "KA-IMPORT-1.0"
    assert CATALOGUE["batch_type"] == "catalogue"
    assert EVALUATIONS["batch_type"] == "evaluation"
    cat_ids = {c["character_id"] for c in CATALOGUE["characters"]}
    ev_ids = {e["character_id"] for e in EVALUATIONS["evaluations"]}
    assert cat_ids == ev_ids
    assert all(cid.startswith("attack_on_titan_") for cid in cat_ids)


def test_descriptions_follow_style_1_length() -> None:
    for char in CATALOGUE["characters"]:
        count = _word_count(char["description"])
        assert 15 <= count <= 30, f"{char['name']} has {count} words"


def test_ratings_match_rarity_and_shape() -> None:
    for ev in EVALUATIONS["evaluations"]:
        assert 0 <= ev["power"] <= 5
        assert set(ev["fit"]) == ROLES
        assert all(0 <= v <= 5 for v in ev["fit"].values())
        expected = classify_rarity_v02(power=ev["power"], role_fits=ev["fit"]).final_rarity
        assert ev["rarity"] == expected


def test_artwork_manifest_entries_are_well_formed() -> None:
    manifest_path = DATA / "artwork_manifest.json"
    assert manifest_path.exists(), "artwork_manifest.json is required"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for cid, entry in manifest.items():
        assert entry["character_id"] == cid
        assert entry["status"] in {"verified", "missing"}
        assert entry["rights_status"].startswith("copyrighted-reference-only")
        if entry["status"] == "missing":
            assert entry.get("reason"), f"{cid} missing artwork without a reason"
            continue
        assert len(entry["sha256"]) == 64
        assert entry["width"] >= 120 and entry["height"] >= 120


def test_every_evaluated_character_has_artwork_disposition() -> None:
    manifest_path = DATA / "artwork_manifest.json"
    assert manifest_path.exists(), "artwork_manifest.json is required"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    evaluated_ids = {c["character_id"] for c in CENSUS if c["disposition"] == "evaluated"}
    for cid in evaluated_ids:
        status = manifest.get(cid, {}).get("status")
        assert status in {"verified", "missing"}, f"{cid} has no artwork disposition"


def test_dataset_imports_through_real_import_path(tmp_path: Path) -> None:
    db = CharacterDatabase(str(tmp_path / "aot.sqlite3"))
    try:
        db.create_universe("attack_on_titan", "Attack on Titan", min_pool_size=14)
        cat_summary = import_catalogue_batch(db, CATALOGUE)
        ev_summary = import_evaluation_batch(db, EVALUATIONS)
        assert cat_summary.imported_count == len(CATALOGUE["characters"])
        assert ev_summary.imported_count == len(EVALUATIONS["evaluations"])
        assert len(db.list_characters("attack_on_titan")) == len(CATALOGUE["characters"])
        for ev in EVALUATIONS["evaluations"]:
            entry = db.get_character_entry(ev["character_id"])
            assert entry.scores is not None
            assert entry.rarity == ev["rarity"]
    finally:
        db.close()
