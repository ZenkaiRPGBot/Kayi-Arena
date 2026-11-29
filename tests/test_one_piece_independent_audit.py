"""Tests for the One Piece Independent Evaluation Audit deliverables."""

from __future__ import annotations

import json
from pathlib import Path

from app.database import CharacterDatabase, import_catalogue_batch, import_evaluation_batch

REPO_ROOT = Path(__file__).resolve().parents[1]
AUDIT_DIR = REPO_ROOT / "data" / "audit"


def test_one_piece_audit_deliverables_and_ka_import() -> None:
    expected = [
        "one_piece_independent_audit.json",
        "one_piece_audited_candidate_dataset.json",
        "one_piece_audit_corrections.json",
        "one_piece_audit_held_records.json",
        "one_piece_rarity_reconciliation.json",
        "one_piece_audit_validation_report.json",
        "one_piece_audit_checkpoint.json",
    ]
    for name in expected:
        assert (AUDIT_DIR / name).is_file(), f"Missing {name}"

    val = json.loads((AUDIT_DIR / "one_piece_audit_validation_report.json").read_text(encoding="utf-8"))
    assert val["total_evaluated_in_package"] == 183
    assert val["identity_reconciliation_exact"] is True
    assert val["score_1_0_mismatches"] == 0
    assert val["rarity_v02_mismatches"] == 132
    assert val["disposition_counts"] == {"accepted": 169, "held": 5, "correction_proposed": 9}

    eval_payload = json.loads((AUDIT_DIR / "one_piece_audited_candidate_dataset.json").read_text(encoding="utf-8"))
    assert len(eval_payload["evaluations"]) == 178

    db = CharacterDatabase(":memory:")
    db.create_universe("one_piece", "One Piece", active=False)
    cat_payload = {
        "format_version": eval_payload["format_version"],
        "batch_type": "catalogue",
        "universe_id": "one_piece",
        "characters": [
            {
                "character_id": c["character_id"],
                "universe_id": "one_piece",
                "name": c["name"],
                "canonical_version": c["canonical_version"],
                "rarity": c["rarity"],
                "aliases": c["aliases"],
                "species": c["species"],
                "source_references": c["source_references"],
            }
            for c in eval_payload["evaluations"]
        ],
    }
    c_res = import_catalogue_batch(db, cat_payload)
    e_res = import_evaluation_batch(db, eval_payload)
    assert c_res.imported_count == 178
    assert e_res.imported_count == 178
    db.close()
