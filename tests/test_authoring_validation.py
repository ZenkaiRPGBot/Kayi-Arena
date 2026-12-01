"""Tests for the Character Description Authoring Foundation and submission validator."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from scripts.validate_authoring_submissions import validate_submission_payload

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_authoring_batches_manifest_zip_and_quality_gates() -> None:
    manifest = json.loads((REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["naruto_total"] == 236
    assert manifest["one_piece_audited_total"] == 178
    assert manifest["total_batches"] == 16

    for entry in manifest["batches"]:
        b_path = REPO_ROOT / entry["file"]
        assert b_path.exists()
        batch = json.loads(b_path.read_text(encoding="utf-8"))
        for ch in batch["characters"]:
            # Zero leaked ratings / evaluation fields
            for forbidden in ("power", "fit", "scores", "rationale"):
                assert forbidden not in ch
            # No placeholder canonical incarnation like "resolved"
            assert ch["selected_canonical_incarnation"].lower() not in {"resolved", "unknown", "default"}
            if not ch["selected_canonical_incarnation"]:
                assert "missing_canonical_incarnation" in ch["missing_information"]
            # No "unknown: no demonstrated..." evaluation leaks in facts
            for fact in ch["available_canonical_research"]:
                assert "unknown:" not in fact.lower()
                assert "power rated from" not in fact.lower()

    zip_path = REPO_ROOT / "data" / "authoring" / "kayi_arena_character_description_authoring_kit.zip"
    assert zip_path.exists()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "CHARACTER_DESCRIPTION_STYLE_GUIDE.md" in names
        assert "validate_authoring_submissions.py" in names
        assert "batches/naruto-desc-batch-001.json" in names
        assert "batches/one_piece-desc-batch-001.json" in names


def test_submission_validator_catches_leaks_and_accepts_clean_payload() -> None:
    manifest = json.loads((REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json").read_text(encoding="utf-8"))
    b1_entry = manifest["batches"][0]
    b1_data = json.loads((REPO_ROOT / b1_entry["file"]).read_text(encoding="utf-8"))
    records = {c["character_id"]: c for c in b1_data["characters"]}

    clean_subs = [
        {
            "character_id": c["character_id"],
            "character_name": c["display_name"],
            "proposed_description": "A disciplined specialist who uses signature techniques, sharp tools and tactical positioning to control close engagements.",
            "supporting_references": ["https://naruto.fandom.com/wiki/Test"],
            "verification_notes": "Verified against canonical profile.",
            "unresolved_claims": [],
        }
        for c in b1_data["characters"]
    ]
    clean_report = validate_submission_payload(
        {
            "batch_id": b1_entry["batch_id"],
            "universe": "naruto",
            "style": "style_1_direct_capability",
            "submissions": clean_subs,
        },
        manifest,
        batch_records=records,
    )
    assert clean_report.passed is True
    assert clean_report.errors == ()

    # Inject a role-tag + hype leak and check rejection
    bad_subs = list(clean_subs)
    bad_subs[0] = {
        **bad_subs[0],
        "proposed_description": "A legendary Attacker who fights with unstoppable chakra blasts in ch. 500.",
    }
    bad_report = validate_submission_payload(
        {
            "batch_id": b1_entry["batch_id"],
            "universe": "naruto",
            "style": "style_1_direct_capability",
            "submissions": bad_subs,
        },
        manifest,
        batch_records=records,
    )
    assert bad_report.passed is False
    assert any("rating/role" in e for e in bad_report.errors)
    assert any("hype" in e for e in bad_report.errors)
    assert any("era/bio" in e for e in bad_report.errors)


def test_phase_1_verified_batches_and_staging_preserves_approval_gate() -> None:
    from scripts.stage_verified_descriptions import stage_verified_submissions

    manifest = json.loads((REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json").read_text(encoding="utf-8"))
    for num in tuple(f"{i:03d}" for i in range(1, 10)):
        sub_path = REPO_ROOT / "data" / "authoring" / "submissions" / f"naruto-desc-batch-{num}-verified.json"
        assert sub_path.exists()
        sub = json.loads(sub_path.read_text(encoding="utf-8"))
        b_path = REPO_ROOT / "data" / "authoring" / "batches" / f"naruto-desc-batch-{num}.json"
        records = {c["character_id"]: c for c in json.loads(b_path.read_text(encoding="utf-8"))["characters"]}
        report = validate_submission_payload(sub, manifest, batch_records=records)
        assert report.passed is True
        assert report.warnings == ()

    summary = stage_verified_submissions(
        [
            REPO_ROOT / "data" / "authoring" / "submissions" / f"naruto-desc-batch-{i:03d}-verified.json"
            for i in range(1, 10)
        ],
        dry_run=True,
    )
    assert summary == {"staged": 236, "skipped_unresolved": 0}

    # Empty unresolved_claims alone (without verification_status="verified") MUST NOT stage
    b1_unverified = json.loads(
        (REPO_ROOT / "data" / "authoring" / "submissions" / "naruto-desc-batch-001-verified.json").read_text(encoding="utf-8")
    )
    b1_unverified["submissions"][0]["verification_status"] = "blocked"
    tmp_sub = REPO_ROOT / "data" / "authoring" / "submissions" / "_tmp_test_unverified.json"
    try:
        tmp_sub.write_text(json.dumps(b1_unverified), encoding="utf-8")
        bypass_summary = stage_verified_submissions([tmp_sub], dry_run=True)
        assert bypass_summary == {"staged": 26, "skipped_unresolved": 1}
    finally:
        tmp_sub.unlink(missing_ok=True)

    candidates = json.loads((REPO_ROOT / "data" / "audit" / "public_character_info_candidates.json").read_text(encoding="utf-8"))
    assert all(
        row.get("approved") is True
        and row.get("verification_status") == "owner_approved"
        and row.get("verification_provenance")
        for row in candidates["naruto_candidates"]
    )

    for num in tuple(f"{i:03d}" for i in range(1, 8)):
        sub_path = REPO_ROOT / "data" / "authoring" / "submissions" / f"one_piece-desc-batch-{num}-verified.json"
        assert sub_path.exists()
        sub = json.loads(sub_path.read_text(encoding="utf-8"))
        b_path = REPO_ROOT / "data" / "authoring" / "batches" / f"one_piece-desc-batch-{num}.json"
        records = {c["character_id"]: c for c in json.loads(b_path.read_text(encoding="utf-8"))["characters"]}
        report = validate_submission_payload(sub, manifest, batch_records=records)
        assert report.passed is True
        assert report.warnings == ()

    op_summary = stage_verified_submissions(
        [
            REPO_ROOT / "data" / "authoring" / "submissions" / f"one_piece-desc-batch-{i:03d}-verified.json"
            for i in range(1, 8)
        ],
        dry_run=True,
    )
    assert op_summary == {"staged": 178, "skipped_unresolved": 0}
    assert all(row.get("approved") is False for row in candidates["one_piece_candidates"])


def test_review_studio_builder_sanitizes_ratings_and_embeds_414_entries() -> None:
    from scripts.build_review_studio import OUTPUT_HTML, build_studio_data

    records = build_studio_data()
    assert len(records) == 414
    assert sum(1 for r in records if r["universe"] == "naruto") == 236
    assert sum(1 for r in records if r["universe"] == "one_piece") == 178

    forbidden_keys = {"power", "role_fit", "role_fits", "score", "scores", "rarity", "rating"}
    for rec in records:
        assert not (forbidden_keys & set(rec.keys()))
        if rec["universe"] == "naruto":
            assert rec["approved"] is True
        else:
            assert rec["approved"] is False
        assert rec["author_verification"]
        assert rec["independent_verification"]

    assert OUTPUT_HTML.exists()
    html_text = OUTPUT_HTML.read_text(encoding="utf-8")
    assert "kayi_arena_desc_review_studio_v1" in html_text
    assert "auto_publish: false" in html_text
    assert "Arena Draft Card" in html_text
