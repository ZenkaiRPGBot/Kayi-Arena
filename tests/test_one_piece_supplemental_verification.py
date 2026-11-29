"""Focused tests for One Piece Supplemental Verification (43 unresolved candidates)."""

from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
AUDIT_DIR = REPO_ROOT / "data" / "audit"


def test_supplemental_43_reconciliation_and_counts() -> None:
    ckpt = json.loads((AUDIT_DIR / "one_piece_supplemental_checkpoint.json").read_text(encoding="utf-8"))
    verified = json.loads((AUDIT_DIR / "one_piece_verified_supplemental_candidates.json").read_text(encoding="utf-8"))
    held = json.loads((AUDIT_DIR / "one_piece_supplemental_held_records.json").read_text(encoding="utf-8"))
    audit = json.loads((AUDIT_DIR / "one_piece_supplemental_evidence_audit.json").read_text(encoding="utf-8"))
    artwork = json.loads((AUDIT_DIR / "one_piece_supplemental_artwork_verification.json").read_text(encoding="utf-8"))

    assert ckpt["total_unresolved_reconciled"] == 43
    assert ckpt["verified_supplemental_count"] == 11
    assert ckpt["held_or_excluded_count"] == 32
    assert ckpt["main_183_untouched"] is True

    assert len(verified) == 11
    assert len(held) == 32
    assert len(audit) == 43
    assert len(artwork) == 43

    verified_ids = {r["character_id"] for r in verified}
    held_ids = {r["character_id"] for r in held}
    audit_ids = {r["character_id"] for r in audit}
    artwork_ids = {r["character_id"] for r in artwork}
    assert len(verified_ids) == 11
    assert len(held_ids) == 32
    assert len(audit_ids) == 43
    assert len(artwork_ids) == 43
    assert verified_ids.isdisjoint(held_ids)
    assert (verified_ids | held_ids) == audit_ids == artwork_ids
    assert ckpt["artwork_technical_counts"] == {"missing": 11, "valid": 32}


def test_supplemental_corrections_and_tobi_roppo_reconciliation() -> None:
    corr = json.loads((AUDIT_DIR / "one_piece_registry_correction_proposals.json").read_text(encoding="utf-8"))
    assert len(corr["identity_remaps"]) == 4
    assert len(corr["species_corrections"]) == 3
    tobi = corr["tobi_roppo_group_reconciliation"]["members_in_183_ready"]
    assert len(tobi) == 6 and all(tobi.values())
