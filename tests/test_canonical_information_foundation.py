"""Focused tests for Canonical Information Foundation normalization, linter, and pilot."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.canonical_information_foundation import lint_public_statement

REPO_ROOT = Path(__file__).resolve().parents[1]
AUDIT_DIR = REPO_ROOT / "data" / "audit"


def test_inventory_and_schema_artifacts() -> None:
    schema = json.loads((AUDIT_DIR / "canonical_evidence_schema_v1.json").read_text(encoding="utf-8"))
    assert schema["schema_version"] == "NORM-EVIDENCE-1.0"
    assert "verification_status" in schema["required_fields"]

    inv = json.loads((AUDIT_DIR / "canonical_evidence_inventory_and_coverage.json").read_text(encoding="utf-8"))
    assert inv["naruto"]["naruto_evaluated_60"]["total"] == 60
    assert inv["naruto"]["naruto_expansion_003_004"]["total"] == 148
    assert inv["naruto"]["naruto_batch_005_audited"]["total"] == 52
    assert inv["one_piece"]["audited_178"]["total"] == 178
    assert inv["one_piece"]["audited_178"]["unattached_original_research_profiles_available"] == 178
    assert inv["one_piece"]["supplemental_43"]["total"] == 43


def test_leakage_linter_and_pilot_dataset() -> None:
    findings = lint_public_statement(
        "Attacker 5: Top-tier character, score 95/100, sha256=abc, never fought.",
        forbidden_version_terms=("Kage Kakumei",),
    )
    codes = {f["code"] for f in findings}
    assert {"EMBEDDED_EVAL_TAG", "EXACT_RATING_NUMBER", "RATING_DERIVED_ADJECTIVE", "PRIVATE_METADATA_EXPOSURE", "UNSUPPORTED_NEGATIVE_CLAIM"}.issubset(codes)

    pilot = json.loads((AUDIT_DIR / "canonical_information_pilot_dataset.json").read_text(encoding="utf-8"))
    assert pilot["pilot_count"] == 14
    # Ensure no critical/major rating-leakage codes in any pilot public statement
    leak_codes = {"EMBEDDED_EVAL_TAG", "EXACT_RATING_NUMBER", "EVALUATOR_TERMINOLOGY", "RATING_DERIVED_ADJECTIVE", "PRIVATE_METADATA_EXPOSURE"}
    for rec in pilot["records"]:
        for stmt in rec["C_candidate_public_statements"]:
            live_findings = lint_public_statement(
                stmt["statement"],
                linked_evidence=rec["B_normalized_private_evidence"],
            )
            found = {f["code"] for f in live_findings}
            assert found.isdisjoint(leak_codes)
