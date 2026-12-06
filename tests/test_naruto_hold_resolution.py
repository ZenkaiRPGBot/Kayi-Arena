"""Regression tests for the Naruto held-character resolution package.

Validates the seven-character hold review without touching production
universes, live archives, or the network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from app.scoring.engine import score_record
from app.scoring.models import RatingInput
from app.scoring.rarity_v02 import classify_rarity_v02

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "research" / "naruto"
RESOLUTION = json.loads((DATA / "held_character_resolution.json").read_text(encoding="utf-8"))
OVERLAY = json.loads((DATA / "resolved_evaluations_overlay.json").read_text(encoding="utf-8"))
BASE = json.loads((ROOT / "data" / "naruto_evaluated_60_dataset.json").read_text(encoding="utf-8"))

ROLES = {"captain", "strategist", "attacker", "tank", "assassin", "support", "healer"}
EXPECTED_IDS = {
    "dattebayo:739",  # Rock Lee
    "dattebayo:377",  # Sakumo Hatake
    "dattebayo:1296",  # Izuna Uchiha
    "dattebayo:934",  # Asura Otsutsuki
    "dattebayo:938",  # Indra Otsutsuki
    "dattebayo:935",  # Hagoromo Otsutsuki
    "dattebayo:936",  # Hamura Otsutsuki
}
CHAPTER = re.compile(r"chapters?\s+\d", re.IGNORECASE)


def test_resolution_scope_covers_the_seven_held_records() -> None:
    assert RESOLUTION["universe_id"] == "naruto"
    assert RESOLUTION["canonical_policy"] == "NARUTO-CANON-0.1"
    assert set(RESOLUTION["records"]) == EXPECTED_IDS
    previous = {cid: rec["evaluation_status"] for cid, rec in RESOLUTION["records"].items() if rec}
    # every reviewed character was previously held in the base dataset
    base = {c["character_id"]: c for c in BASE["characters"]}
    for cid in EXPECTED_IDS:
        assert base[cid]["evaluation_status"] == "held"
        assert base[cid]["held"] is True
    assert previous


def test_summary_counts_match_records() -> None:
    summary = RESOLUTION["summary"]
    records = RESOLUTION["records"]
    assert summary["reviewed"] == 7
    assert summary["resolved_to_draft"] == sum(
        1 for r in records.values() if r["resolution"]["disposition"] == "resolved_to_draft")
    assert summary["retained_hold"] == sum(
        1 for r in records.values() if r["resolution"]["disposition"] == "retained_hold")
    assert summary["resolved_to_draft"] + summary["retained_hold"] == 7
    assert summary["rating_changes"] == sum(
        1 for r in records.values() if r["resolution"]["rating_changes"])


def test_resolved_records_become_draft_with_evidence() -> None:
    for cid, rec in RESOLUTION["records"].items():
        if rec["resolution"]["disposition"] == "resolved_to_draft":
            assert rec["evaluation_status"] == "draft"
            assert rec["held"] is False
            assert rec["evidence"], f"{cid} resolved without evidence"
            has_grade_a = any(
                item["source_tier"] == 1
                and item["evidence_grade"] == "A"
                and f"power:{rec['power']}" in item["supports"]
                for item in rec["evidence"]
            )
            assert has_grade_a, (
                f"{cid} resolved without Tier-1 Grade A evidence for power {rec['power']}")
        else:
            assert rec["evaluation_status"] == "held"
            assert rec["held"] is True
            assert rec.get("hold_reason"), f"{cid} retained without a reason"


def test_every_evidence_item_has_a_valid_grade_and_source() -> None:
    for cid, rec in RESOLUTION["records"].items():
        for item in rec["evidence"]:
            assert item["evidence_id"]
            assert item["source_title"]
            assert item["evidence_grade"] in {"A", "B", "C"}
            assert item["source_tier"] >= 1
            assert isinstance(item["supports"], list)
            if item["evidence_grade"] in {"A", "B"}:
                assert item["source_title"].startswith("Naruto (manga)"), (
                    cid, item["evidence_id"])
                assert CHAPTER.search(item["source_locator"]), (cid, item["evidence_id"])
                assert item["verification_status"] == "chapter_locator_verified"


def _accepted_links(record: dict) -> set[str]:
    return {
        link
        for item in record["evidence"]
        if item["source_tier"] == 1
        and item["evidence_grade"] in {"A", "B"}
        and item["verification_status"] == "chapter_locator_verified"
        for link in item["supports"]
    }


def test_every_non_zero_fit_has_accepted_evidence() -> None:
    for cid, rec in RESOLUTION["records"].items():
        if rec["evaluation_status"] != "draft":
            continue
        supported = _accepted_links(rec)
        for role, value in rec["fit"].items():
            if value > 0:
                assert f"{role}:{value}" in supported, (cid, role, value)


def test_unverified_evidence_cannot_support_a_fit() -> None:
    item = {
        "source_tier": 1,
        "evidence_grade": "A",
        "verification_status": "unverified",
        "supports": ["attacker:3"],
    }
    assert "attacker:3" not in _accepted_links({"evidence": [item]})
    item["verification_status"] = "chapter_locator_verified"
    assert "attacker:3" in _accepted_links({"evidence": [item]})


def test_secondary_sources_never_support_a_rating() -> None:
    for cid, rec in RESOLUTION["records"].items():
        for item in rec["evidence"]:
            if item["source_tier"] > 1:
                assert item["evidence_grade"] == "C", (cid, item["evidence_id"])
                assert item["supports"] == [], (cid, item["evidence_id"])
                assert item["verification_status"] == "secondary_source_excluded"
                assert "exclusion" in item["verification_method"]


def test_ratings_match_scoring_engine_and_rarity() -> None:
    for cid, rec in RESOLUTION["records"].items():
        assert set(rec["fit"]) == ROLES
        assert 1 <= rec["power"] <= 5
        assert all(0 <= v <= 5 for v in rec["fit"].values())
        scored = score_record(
            RatingInput(character_id=cid, power=rec["power"], fit=rec["fit"]))
        assert rec["scores"] == dict(scored.scores)
        expected = classify_rarity_v02(
            power=rec["power"], role_fits=rec["fit"], role_scores=dict(scored.scores),
            apply_naruto_healer_floor=True)
        assert rec["rarity"] == expected.final_rarity


def test_ratings_are_not_inflated() -> None:
    base = {c["character_id"]: c for c in BASE["characters"]}
    for cid, rec in RESOLUTION["records"].items():
        assert rec["power"] == base[cid]["power"], f"{cid} power changed"
        changed = {
            role: (base[cid]["fit"][role], value)
            for role, value in rec["fit"].items()
            if base[cid]["fit"][role] != value
        }
        # A downward correction is allowed only when it is documented.
        for role, (before, after) in changed.items():
            assert after < before, f"{cid} {role} inflated from {before} to {after}"
            reason = rec["resolution"].get("rating_changes_reason", {}).get(f"fit.{role}")
            assert reason, f"{cid} {role} changed without a documented reason"


def test_unsupported_healer_fits_are_unevidenced_zeros() -> None:
    for cid in ("dattebayo:934", "dattebayo:935"):
        rec = RESOLUTION["records"][cid]
        assert rec["fit"]["healer"] == 0, cid
        assert rec["resolution"]["rating_changes"]["fit"]["after"]["healer"] == 0, cid
        assert "fit.healer" in rec["resolution"]["rating_changes_reason"], cid
        assert not any(
            link.startswith("healer:") and link != "healer:0"
            for item in rec["evidence"]
            for link in item["supports"]
        ), cid


def test_retained_hold_documents_evidence_ceiling() -> None:
    sakumo = RESOLUTION["records"]["dattebayo:377"]
    assert sakumo["resolution"]["disposition"] == "retained_hold"
    assert "Grade C" in sakumo["hold_reason"]
    assert "NO_COMBAT_DEMONSTRATION" in sakumo["review_flags"]
    assert all(item["evidence_grade"] in {"B", "C"} for item in sakumo["evidence"])


def test_overlay_matches_resolution_records() -> None:
    assert set(OVERLAY["records"]) == EXPECTED_IDS
    for cid, overlay in OVERLAY["records"].items():
        rec = RESOLUTION["records"][cid]
        assert overlay["evaluation_status"] == rec["evaluation_status"]
        assert overlay["held"] == rec["held"]
        assert overlay["evidence"] == rec["evidence"]
        assert overlay["power"] == rec["power"]
        assert overlay["fit"] == rec["fit"]
        assert overlay["scores"] == rec["scores"]
        assert overlay["rarity"] == rec["rarity"]
        assert overlay["rarity_detail"] == rec["rarity_detail"]
        assert overlay.get("hold_reason") == rec.get("hold_reason")
        for field in (
            "confidence",
            "canonical_version",
            "canonical_policy_version",
            "review_flags",
            "alternative_ratings",
        ):
            assert overlay[field] == rec[field], (cid, field)
        resolution = rec["resolution"]
        assert overlay["reviewed_from"] == resolution["reviewed_from"], cid
        assert overlay["rating_changes"] == resolution.get("rating_changes", {}), cid
        assert (overlay.get("rating_changes_reason") or {}) == (
            resolution.get("rating_changes_reason") or {}), cid


def test_overlay_merge_produces_expected_records() -> None:
    import importlib.util

    script = ROOT / "scripts" / "apply_naruto_hold_resolution.py"
    spec = importlib.util.spec_from_file_location("apply_naruto_hold_resolution", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    merged = module.merge(BASE, OVERLAY)
    by_id = {c["character_id"]: c for c in merged["characters"]}
    base = {c["character_id"]: c for c in BASE["characters"]}

    lee = by_id["dattebayo:739"]
    assert lee["evaluation_status"] == "draft"
    assert lee["held"] is False
    assert "hold_reason" not in lee

    sakumo = by_id["dattebayo:377"]
    assert sakumo["evaluation_status"] == "held"
    assert sakumo["held"] is True
    assert sakumo.get("hold_reason")

    expected_draft = EXPECTED_IDS - {"dattebayo:377"}
    for cid in expected_draft:
        assert by_id[cid]["evaluation_status"] == "draft", cid
        assert by_id[cid]["held"] is False, cid
        assert "hold_reason" not in by_id[cid], cid
    assert [cid for cid in EXPECTED_IDS if by_id[cid]["held"]] == ["dattebayo:377"]

    for cid in EXPECTED_IDS:
        assert by_id[cid]["power"] == base[cid]["power"], cid
        assert by_id[cid]["rarity"] == base[cid]["rarity"], cid
        overlay_fit = OVERLAY["records"][cid]["fit"]
        assert by_id[cid]["fit"] == overlay_fit, cid
        reasons = RESOLUTION["records"][cid]["resolution"].get("rating_changes_reason", {})
        for role, value in by_id[cid]["fit"].items():
            before = base[cid]["fit"][role]
            if before != value:
                assert value < before, (cid, role)
                assert reasons.get(f"fit.{role}"), (cid, role)
    assert merged["held_count"] == sum(1 for c in merged["characters"] if c["held"])


def _merge_module():
    import importlib.util

    script = ROOT / "scripts" / "apply_naruto_hold_resolution.py"
    spec = importlib.util.spec_from_file_location("apply_naruto_hold_resolution", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_committed_resolved_dataset_matches_a_fresh_merge() -> None:
    module = _merge_module()
    committed = json.loads(
        (ROOT / "data" / "naruto_evaluated_60_dataset.resolved.json").read_text(encoding="utf-8"))
    fresh = module.merge(
        BASE,
        OVERLAY,
        overlay_source="data/research/naruto/resolved_evaluations_overlay.json",
    )
    assert committed == fresh


def test_merge_rejects_an_undocumented_rating_change() -> None:
    import copy

    module = _merge_module()
    stale = copy.deepcopy(OVERLAY)
    stale["records"]["dattebayo:739"]["power"] = 4
    try:
        module.merge(BASE, stale)
    except ValueError as exc:
        assert "without recording the before/after values" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("stale overlay rating was silently accepted")


def test_merge_requires_a_review_state_fingerprint() -> None:
    import copy

    module = _merge_module()
    legacy = copy.deepcopy(OVERLAY)
    del legacy["records"]["dattebayo:739"]["reviewed_from"]["state_sha256"]
    try:
        module.merge(BASE, legacy)
    except ValueError as exc:
        assert "must carry reviewed_from.state_sha256" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("overlay without a review-state fingerprint was accepted")


def test_merge_requires_a_reason_for_each_changed_fit_role() -> None:
    import copy

    module = _merge_module()
    unrelated = copy.deepcopy(OVERLAY)
    reasons = unrelated["records"]["dattebayo:934"]["rating_changes_reason"]
    reasons["fit.captain"] = reasons.pop("fit.healer")
    try:
        module.merge(BASE, unrelated)
    except ValueError as exc:
        assert "fit.healer" in str(exc)
        assert "missing rating_changes_reason" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("an unrelated fit reason satisfied a changed role")


def test_merge_rejects_unverified_evidence_for_a_fit() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    record = bad["records"]["dattebayo:739"]
    for item in record["evidence"]:
        if item["evidence_id"] == "LEE-5":
            item["verification_status"] = "unverified"
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "without accepted Tier-1 evidence links" in str(exc)
        assert "support" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("unverified evidence supported a Fit")

    # The unchanged overlay is the passing control.
    module.merge(BASE, OVERLAY)


def test_merge_rejects_downgrading_grade_a_power_evidence() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    record = bad["records"]["dattebayo:739"]
    for item in record["evidence"]:
        if item["evidence_id"] in {"LEE-1", "LEE-3", "LEE-5"}:
            item["evidence_grade"] = "B"
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "Grade A evidence for its Power" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a hold was lifted without Grade A Power evidence")


def test_merge_rejects_an_overlay_for_a_record_that_was_not_held() -> None:
    import copy

    module = _merge_module()
    draft = next(
        record for record in BASE["characters"]
        if record.get("evaluation_status") != "held")
    bad = copy.deepcopy(OVERLAY)
    bad["records"][draft["character_id"]] = {
        "character_id": draft["character_id"],
        "reviewed_from": {
            "state_sha256": module.review_state_digest(draft),
        },
    }
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "were not held in the base dataset" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("an overlay patched a record that was never held")


def test_merge_rejects_lifting_a_hold_without_a_locator() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    record = bad["records"]["dattebayo:936"]
    for item in record["evidence"]:
        if item["evidence_id"] == "HAM-2":
            item["source_locator"] = ""
            item["supports"] = ["power:3"]
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "Grade A evidence for its Power" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a hold was lifted without a chapter locator")


def test_merge_rejects_an_embedded_character_id_mismatch() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    bad["records"]["dattebayo:739"]["character_id"] = "dattebayo:377"
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "patch declares character_id" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a mismatched embedded character_id was accepted")


def test_merge_rejects_a_nonzero_fit_without_an_accepted_link() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    record = bad["records"]["dattebayo:739"]
    record["evidence"] = [
        item for item in record["evidence"] if item["evidence_id"] != "LEE-5"]
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "without accepted Tier-1 evidence links" in str(exc)
        assert "support" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("an unevidenced Support fit was accepted")


def test_merge_rejects_a_stale_record_count() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(BASE)
    bad["record_count"] += 1
    try:
        module.merge(bad, OVERLAY)
    except ValueError as exc:
        assert "record_count does not match" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a stale record_count was accepted")


def test_merge_rejects_a_non_text_hold_reason() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    bad["records"]["dattebayo:377"]["hold_reason"] = True
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "inconsistent evaluation_status" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a boolean hold reason was accepted")


def test_merge_rejects_a_non_naruto_universe() -> None:
    import copy

    module = _merge_module()
    wrong_base = copy.deepcopy(BASE)
    wrong_base["universe_id"] = "one_piece"
    try:
        module.merge(wrong_base, OVERLAY)
    except ValueError as exc:
        assert "must declare universe_id 'naruto'" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a non-naruto base was accepted")

    wrong_overlay = copy.deepcopy(OVERLAY)
    wrong_overlay["universe_id"] = "one_piece"
    try:
        module.merge(BASE, wrong_overlay)
    except ValueError as exc:
        assert "must declare universe_id 'naruto'" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a non-naruto overlay was accepted")


def test_merge_rejects_a_non_text_reason() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    bad["records"]["dattebayo:934"]["rating_changes_reason"]["fit.healer"] = True
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "fit.healer" in str(exc)
        assert "missing rating_changes_reason" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a boolean rating reason was accepted")


def test_merge_rejects_duplicate_base_character_ids() -> None:
    import copy

    module = _merge_module()
    duplicated = copy.deepcopy(BASE)
    duplicated["characters"].append(copy.deepcopy(duplicated["characters"][0]))
    if "record_count" in duplicated:
        duplicated["record_count"] = len(duplicated["characters"])
    try:
        module.merge(duplicated, OVERLAY)
    except ValueError as exc:
        assert "duplicate character_ids" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("duplicate base ids were accepted")


def test_merge_rejects_an_incomplete_fit_map() -> None:
    import copy

    module = _merge_module()
    incomplete = copy.deepcopy(OVERLAY)
    incomplete["records"]["dattebayo:934"]["fit"].pop("healer")
    try:
        module.merge(BASE, incomplete)
    except ValueError as exc:
        assert "fit must contain exactly" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("incomplete fit map was accepted")


def test_merge_validates_declared_changes_even_if_values_match() -> None:
    import copy

    module = _merge_module()
    base_fit = {c["character_id"]: c["fit"] for c in BASE["characters"]}
    stale = copy.deepcopy(OVERLAY)
    record = stale["records"]["dattebayo:934"]
    record["fit"] = copy.deepcopy(base_fit["dattebayo:934"])
    try:
        module.merge(BASE, stale)
    except ValueError as exc:
        assert "does not match base and patch" in str(exc) or "records no change" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a stale declared rating change was accepted")


def test_merge_rejects_an_unrecognized_status() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    bad["records"]["dattebayo:739"]["evaluation_status"] = "draf"
    bad["records"]["dattebayo:739"]["held"] = False
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "inconsistent evaluation_status" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("an unrecognized status was accepted")


def test_merge_rejects_derived_ratings_that_do_not_match() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    record = bad["records"]["dattebayo:934"]
    record.pop("scores")
    record["rating_changes"].pop("scores")
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "do not match the scoring engine" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("stale derived scores were accepted")


def test_merge_rejects_stale_rarity_detail() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    record = bad["records"]["dattebayo:739"]
    before = copy.deepcopy(record["rarity_detail"])
    record["rarity_detail"]["rarity_points"] += 5
    record["rating_changes"]["rarity_detail"] = {
        "before": before, "after": record["rarity_detail"]}
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "rarity_detail_match" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("stale rarity_detail was accepted")


def test_merge_rejects_a_declared_change_for_an_omitted_field() -> None:
    import copy

    module = _merge_module()
    bad = copy.deepcopy(OVERLAY)
    record = bad["records"]["dattebayo:739"]
    record.pop("power")
    record["rating_changes"]["power"] = {"before": 3, "after": 3}
    try:
        module.merge(BASE, bad)
    except ValueError as exc:
        assert "not present in the patch" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("a declared change for an omitted field was accepted")


def test_write_atomic_keeps_existing_output_on_failure(tmp_path: Path, monkeypatch) -> None:
    module = _merge_module()
    out = tmp_path / "out.json"
    out.write_text("original", encoding="utf-8")

    def fail_replace(source, destination):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(module.os, "replace", fail_replace)
    try:
        module._write_atomic(out, "replacement")
    except OSError as exc:
        assert "simulated replace failure" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("replace failure was swallowed")
    assert out.read_text(encoding="utf-8") == "original"
    assert [path.name for path in tmp_path.iterdir()] == ["out.json"]


def test_merge_recomputes_rarity_distribution() -> None:
    import copy

    module = _merge_module()
    stale_base = copy.deepcopy(BASE)
    stale_base["rarity_distribution"] = {"Common": 999}
    merged = module.merge(stale_base, OVERLAY)
    counts = {}
    for character in merged["characters"]:
        counts[character["rarity"]] = counts.get(character["rarity"], 0) + 1
    distribution = merged["rarity_distribution"]
    for tier, count in counts.items():
        assert distribution[tier] == count
    assert distribution["Common"] == 0
    assert sum(distribution.values()) == len(merged["characters"])
    assert 999 not in distribution.values()


def test_merge_rejects_a_changed_base_review_state() -> None:
    import copy

    module = _merge_module()
    changed_base = copy.deepcopy(BASE)
    by_id = {c["character_id"]: c for c in changed_base["characters"]}
    by_id["dattebayo:739"]["evidence"] = [
        {"evidence_id": "NEW-1", "summary": "regenerated evidence", "supports": []}]
    try:
        module.merge(changed_base, OVERLAY)
    except ValueError as exc:
        assert "different base review state" in str(exc)
    else:  # pragma: no cover - the guard must fail
        raise AssertionError("overlay applied to a changed base review state")


def test_cli_keeps_inputs_intact_and_rejects_output_aliases(tmp_path: Path) -> None:
    import subprocess
    import sys

    base_path = tmp_path / "base.json"
    overlay_path = tmp_path / "overlay.json"
    out_path = tmp_path / "out.json"
    base_path.write_text(json.dumps(BASE), encoding="utf-8")
    overlay_path.write_text(json.dumps(OVERLAY), encoding="utf-8")
    before_base = base_path.read_bytes()
    before_overlay = overlay_path.read_bytes()

    script = ROOT / "scripts" / "apply_naruto_hold_resolution.py"
    ok = subprocess.run(
        [sys.executable, str(script), "--base", str(base_path),
         "--overlay", str(overlay_path), "--out", str(out_path)],
        capture_output=True, text=True, cwd=str(tmp_path),
    )
    assert ok.returncode == 0, ok.stderr
    assert out_path.exists()
    assert base_path.read_bytes() == before_base
    assert overlay_path.read_bytes() == before_overlay

    # Rerunning against an existing output replaces it without touching inputs.
    first_output = out_path.read_bytes()
    out_path.write_bytes(b"stale output")
    rerun = subprocess.run(
        [sys.executable, str(script), "--base", str(base_path),
         "--overlay", str(overlay_path), "--out", str(out_path)],
        capture_output=True, text=True,
    )
    assert rerun.returncode == 0, rerun.stderr
    assert out_path.read_bytes() == first_output
    assert base_path.read_bytes() == before_base
    assert overlay_path.read_bytes() == before_overlay

    # An output that aliases the overlay must be rejected without changing it.
    bad = subprocess.run(
        [sys.executable, str(script), "--base", str(base_path),
         "--overlay", str(overlay_path), "--out", str(overlay_path)],
        capture_output=True, text=True,
    )
    assert bad.returncode != 0
    assert "Refusing to write merged output over the overlay" in bad.stderr
    assert overlay_path.read_bytes() == before_overlay
    assert base_path.read_bytes() == before_base
