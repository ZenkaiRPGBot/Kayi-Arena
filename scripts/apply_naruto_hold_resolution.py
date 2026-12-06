"""Apply the reviewed Naruto held-character overlay to a copy of the base dataset.

This never mutates the base research dataset. It writes a separate, clearly
named output that integration review can inspect and import.

Usage:
    python scripts/apply_naruto_hold_resolution.py
    python scripts/apply_naruto_hold_resolution.py --base <in.json> --overlay <in.json> --out <out.json>
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# Make the documented `python scripts/apply_naruto_hold_resolution.py`
# invocation work from a checkout without an installed `app` package.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.scoring.engine import score_record
from app.scoring.models import RatingInput
from app.scoring.rarity_v02 import classify_rarity_v02
DEFAULT_BASE = ROOT / "data" / "naruto_evaluated_60_dataset.json"
DEFAULT_OVERLAY = ROOT / "data" / "research" / "naruto" / "resolved_evaluations_overlay.json"
DEFAULT_OUT = ROOT / "data" / "naruto_evaluated_60_dataset.resolved.json"

OVERLAY_FIELDS = (
    "evaluation_status",
    "held",
    "canonical_version",
    "canonical_policy_version",
    "confidence",
    "review_flags",
    "evidence",
    "alternative_ratings",
    "power",
    "fit",
    "scores",
    "rarity",
    "rarity_detail",
    "rarity_rule_trace",
    "hold_reason",
)

RATING_FIELDS = ("power", "fit", "scores", "rarity", "rarity_detail")
FIT_ROLES = (
    "captain",
    "strategist",
    "attacker",
    "tank",
    "assassin",
    "support",
    "healer",
)
# Every field the overlay can overwrite must be fingerprinted. Otherwise a
# regenerated base could be silently reverted to an older review decision.
REVIEW_STATE_FIELDS = OVERLAY_FIELDS


def _has_reason(reasons: dict[str, Any], key: str) -> bool:
    value = reasons.get(key)
    return isinstance(value, str) and bool(value.strip())


def accepted_links(record: dict[str, Any]) -> set[str]:
    """Return the `role:value` links backed by accepted Tier-1 evidence."""
    return {
        link
        for item in record.get("evidence") or []
        if item.get("source_tier") == 1
        and item.get("evidence_grade") in {"A", "B"}
        and item.get("verification_status") == "chapter_locator_verified"
        and str(item.get("source_locator") or "").strip()
        for link in item.get("supports") or []
    }


def review_state_digest(record: dict[str, Any]) -> str:
    """Stable fingerprint of the review-relevant fields of a base record."""
    payload = {key: record.get(key) for key in REVIEW_STATE_FIELDS}
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def merge(base: dict[str, Any], overlay: dict[str, Any], overlay_source: str | None = None) -> dict[str, Any]:
    """Return a new dataset with the overlay records applied by character_id.

    The overlay is only valid for the exact base review state it was written
    against. Both the rating fields and a fingerprint of the base review state
    are checked, so a regenerated record with different evidence cannot be
    silently overwritten by a stale overlay.
    """
    for label, document in (("base dataset", base), ("overlay", overlay)):
        if document.get("universe_id") != "naruto":
            raise ValueError(
                f"{label} must declare universe_id 'naruto', got "
                f"{document.get('universe_id')!r}")
    characters = base.get("characters") or []
    if "record_count" in base and base["record_count"] != len(characters):
        raise ValueError(
            "base dataset record_count does not match its characters: "
            f"{base['record_count']} != {len(characters)}")
    result = json.loads(json.dumps(base))
    by_id: dict[str, dict[str, Any]] = {}
    duplicates = []
    for character in result["characters"]:
        cid = character["character_id"]
        if cid in by_id:
            duplicates.append(cid)
        by_id[cid] = character
    if duplicates:
        raise ValueError(f"base dataset contains duplicate character_ids: {sorted(set(duplicates))}")
    missing = [cid for cid in overlay["records"] if cid not in by_id]
    if missing:
        raise KeyError(f"overlay character_ids not present in base: {missing}")

    state_conflicts = []
    undocumented_changes = []
    missing_fingerprints = []
    for cid, patch in overlay["records"].items():
        record = by_id[cid]
        if patch.get("character_id") not in (None, cid):
            undocumented_changes.append({
                "character_id": cid,
                "field": "character_id",
                "problem": f"patch declares character_id {patch['character_id']!r}",
            })
        reviewed_from = patch.get("reviewed_from") or {}
        expected = reviewed_from.get("state_sha256")
        if not expected:
            missing_fingerprints.append(cid)
        else:
            actual = review_state_digest(record)
            if expected != actual:
                state_conflicts.append({
                    "character_id": cid,
                    "expected": expected,
                    "actual": actual,
                })

        # A Fit patch must carry the complete seven-role map.
        if "fit" in patch and set(patch["fit"]) != set(FIT_ROLES):
            undocumented_changes.append({
                "character_id": cid,
                "field": "fit",
                "problem": f"fit must contain exactly {list(FIT_ROLES)}",
            })

        # A rating may only change when the overlay records the before/after
        # values and an explicit reason for each changed role. Every declared
        # change is validated, even when the applied value matches the base.
        changes = patch.get("rating_changes") or {}
        reasons = patch.get("rating_changes_reason") or {}
        for field, declared in changes.items():
            if field not in RATING_FIELDS:
                undocumented_changes.append({
                    "character_id": cid, "field": field, "problem": "unknown rating field"})
                continue
            if field not in patch:
                undocumented_changes.append({
                    "character_id": cid,
                    "field": field,
                    "problem": "declared rating field is not present in the patch",
                })
                continue
            expected_change = {"before": record.get(field), "after": patch.get(field)}
            if not isinstance(declared, dict):
                undocumented_changes.append({
                    "character_id": cid,
                    "field": field,
                    "problem": "rating_changes entry is not an object",
                })
                continue
            if declared != expected_change:
                undocumented_changes.append({
                    "character_id": cid,
                    "field": field,
                    "problem": "rating_changes entry does not match base and patch",
                })
            if declared.get("before") == declared.get("after"):
                undocumented_changes.append({
                    "character_id": cid,
                    "field": field,
                    "problem": "rating_changes entry records no change",
                })
        for field in RATING_FIELDS:
            if field not in patch or patch[field] == record.get(field):
                continue
            if changes.get(field) != {"before": record.get(field), "after": patch[field]}:
                undocumented_changes.append({
                    "character_id": cid, "field": field, "problem": "missing rating_changes entry"})
            if field == "power" and not _has_reason(reasons, "power"):
                undocumented_changes.append({
                    "character_id": cid, "field": field, "problem": "missing rating_changes_reason"})
            if field == "fit":
                before = record.get("fit") or {}
                after = patch[field] or {}
                for role, value in after.items():
                    if before.get(role) == value:
                        continue
                    if not _has_reason(reasons, f"fit.{role}"):
                        undocumented_changes.append({
                            "character_id": cid,
                            "field": f"fit.{role}",
                            "problem": "missing rating_changes_reason",
                        })
    if missing_fingerprints:
        raise ValueError(
            "every hold-resolution overlay record must carry "
            f"reviewed_from.state_sha256: {missing_fingerprints}")
    if state_conflicts:
        raise ValueError(
            "overlay was written against a different base review state; "
            f"reconcile the overlay before applying: {state_conflicts}")
    if undocumented_changes:
        raise ValueError(
            "overlay changes a rating without recording the before/after values "
            f"and a reason: {undocumented_changes}")

    base_held = {
        cid for cid, record in by_id.items()
        if record.get("evaluation_status") == "held"
    }
    non_held_overlay = sorted(set(overlay["records"]) - base_held)
    if non_held_overlay:
        raise ValueError(
            "overlay contains records that were not held in the base dataset: "
            f"{non_held_overlay}")

    for cid, patch in overlay["records"].items():
        record = by_id[cid]
        for field in OVERLAY_FIELDS:
            if field not in patch:
                continue
            value = copy.deepcopy(patch[field])
            if field == "hold_reason":
                if value:
                    record[field] = value
                else:
                    record.pop(field, None)
            else:
                record[field] = value

    invalid_states = []
    for cid in overlay["records"]:
        record = by_id[cid]
        status = record.get("evaluation_status")
        held = record.get("held")
        reason = record.get("hold_reason")
        if status == "draft":
            if held is not False or reason:
                invalid_states.append({"character_id": cid, "status": status,
                                       "held": held, "hold_reason": reason})
        elif status == "held":
            if held is not True or not isinstance(reason, str) or not reason.strip():
                invalid_states.append({"character_id": cid, "status": status,
                                       "held": held, "hold_reason": reason})
        else:
            invalid_states.append({"character_id": cid, "status": status,
                                   "held": held, "hold_reason": reason})
    if invalid_states:
        raise ValueError(
            "merged records have inconsistent evaluation_status, held and "
            f"hold_reason: {invalid_states}")

    unsupported_fits = []
    for cid in overlay["records"]:
        record = by_id[cid]
        if record.get("evaluation_status") != "draft":
            continue
        supported = accepted_links(record)
        for role, value in (record.get("fit") or {}).items():
            if value and f"{role}:{value}" not in supported:
                unsupported_fits.append(
                    {"character_id": cid, "role": role, "value": value})
    if unsupported_fits:
        raise ValueError(
            "draft records have nonzero Fit values without accepted Tier-1 "
            f"evidence links: {unsupported_fits}")

    # A held record may only be lifted to draft on verified Tier-1 Grade A
    # evidence for the adopted Power. Retained holds stay exempt.
    lifted_without_grade_a = []
    grade_a_links = {
        cid: {
            link
            for item in by_id[cid].get("evidence") or []
            if item.get("source_tier") == 1
            and item.get("evidence_grade") == "A"
            and item.get("verification_status") == "chapter_locator_verified"
            and str(item.get("source_locator") or "").strip()
            for link in item.get("supports") or []
        }
        for cid in overlay["records"]
        if cid in base_held
        and by_id[cid].get("evaluation_status") == "draft"
    }
    for cid, links in grade_a_links.items():
        record = by_id[cid]
        if f"power:{record.get('power')}" not in links:
            lifted_without_grade_a.append({
                "character_id": cid,
                "power": record.get("power"),
            })
    if lifted_without_grade_a:
        raise ValueError(
            "a held record may only be lifted to draft with verified Tier-1 "
            f"Grade A evidence for its Power: {lifted_without_grade_a}")

    # Power 5 is an exception rating: require more than one accepted showing
    # (two Grade A items, or one Grade A plus Grade B corroboration).
    power_five_without_corroboration = []
    for cid in grade_a_links:
        record = by_id[cid]
        if record.get("power") != 5:
            continue
        accepted = [
            item for item in record.get("evidence") or []
            if item.get("source_tier") == 1
            and item.get("evidence_grade") in {"A", "B"}
            and item.get("verification_status") == "chapter_locator_verified"
            and str(item.get("source_locator") or "").strip()
            and "power:5" in (item.get("supports") or [])
        ]
        distinct: dict[str, dict] = {}
        for item in accepted:
            key = str(item.get("evidence_id") or json.dumps(
                item, sort_keys=True, ensure_ascii=False))
            distinct.setdefault(key, item)
        accepted = list(distinct.values())
        grade_a_count = sum(
            1 for item in accepted if item.get("evidence_grade") == "A")
        grade_b_count = sum(
            1 for item in accepted if item.get("evidence_grade") == "B")
        if grade_a_count < 2 and not (grade_a_count >= 1 and grade_b_count >= 1):
            power_five_without_corroboration.append({
                "character_id": cid,
                "grade_a_items": grade_a_count,
                "grade_b_items": grade_b_count,
            })
    if power_five_without_corroboration:
        raise ValueError(
            "Power 5 lifts require corroborated Tier-1 evidence: "
            f"{power_five_without_corroboration}")

    derived_conflicts = []
    for cid in overlay["records"]:
        record = by_id[cid]
        scored_result = score_record(
            RatingInput(character_id=cid, power=record["power"], fit=record["fit"]))
        scored = dict(scored_result.scores)
        rarity = classify_rarity_v02(
            power=record["power"],
            role_fits=record["fit"],
            role_scores=scored,
            apply_naruto_healer_floor=True,
        )
        expected_detail = {
            "version": rarity.version,
            "rarity_points": rarity.rarity_points,
            "base_rarity": rarity.base_rarity,
            "final_rarity": rarity.final_rarity,
            "highest_role_score": rarity.highest_role_score,
            "combat_bonus": rarity.combat_bonus,
            "specialist_bonus": rarity.specialist_bonus,
            "versatility_bonus": rarity.versatility_bonus,
            "floor_applied": rarity.floor_applied,
        }
        if (
            record.get("scores") != scored
            or record.get("rarity") != rarity.final_rarity
            or record.get("rarity_detail") != expected_detail
            or record.get("scoring_version") != scored_result.scoring_version
        ):
            derived_conflicts.append({
                "character_id": cid,
                "scores_match": record.get("scores") == scored,
                "rarity_match": record.get("rarity") == rarity.final_rarity,
                "rarity_detail_match": record.get("rarity_detail") == expected_detail,
                "scoring_version_match": (
                    record.get("scoring_version") == scored_result.scoring_version),
            })
    if derived_conflicts:
        raise ValueError(
            "merged scores/rarity/rarity_detail do not match the scoring engine: "
            f"{derived_conflicts}")

    result["held_count"] = sum(1 for c in result["characters"] if c.get("held"))
    tiers = list((result.get("rarity_distribution") or {}).keys())
    for character in result["characters"]:
        tier = character.get("rarity")
        if tier and tier not in tiers:
            tiers.append(tier)
    counts = {tier: 0 for tier in tiers}
    for character in result["characters"]:
        tier = character.get("rarity")
        if tier:
            counts[tier] += 1
    result["rarity_distribution"] = counts
    result["resolved_overlay"] = {
        "source": overlay_source
        or "data/research/naruto/resolved_evaluations_overlay.json",
        "applied_records": len(overlay["records"]),
        "applied_on": overlay.get("generated"),
    }
    return result


def _same_file(left: Path, right: Path) -> bool:
    """True when two paths identify the same file, including aliases."""
    if left.resolve() == right.resolve():
        return True
    try:
        return os.path.samefile(left, right)
    except OSError:
        return False


def _provenance_path(path: Path) -> str:
    """ROOT-relative path when possible, else an absolute path (other drive)."""
    try:
        return os.path.relpath(path, ROOT).replace(os.sep, "/")
    except ValueError:
        return str(path.resolve())


def _write_atomic(destination: Path, text: str) -> None:
    """Write text to a sibling temp file, then replace the destination.

    A failed write leaves any existing resolved dataset untouched.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=destination.parent,
        prefix=f".{destination.name}.",
        suffix=".tmp",
        delete=False,
    )
    temp_path = Path(handle.name)
    try:
        with handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, destination)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=DEFAULT_BASE)
    parser.add_argument("--overlay", type=Path, default=DEFAULT_OVERLAY)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    base = json.loads(args.base.read_text(encoding="utf-8"))
    overlay = json.loads(args.overlay.read_text(encoding="utf-8"))
    for label, source in (
        ("base dataset", args.base),
        ("overlay", args.overlay),
        ("tracked base dataset", DEFAULT_BASE),
        ("tracked overlay", DEFAULT_OVERLAY),
    ):
        if _same_file(args.out, source):
            raise SystemExit(
                f"Refusing to write merged output over the {label}: {args.out}")
    merged = merge(base, overlay, overlay_source=_provenance_path(args.overlay))
    _write_atomic(args.out, json.dumps(merged, indent=2, ensure_ascii=False) + "\n")

    resolved = [c for c in merged["characters"] if c["character_id"] in overlay["records"]]
    print(f"Wrote {args.out}")
    print(f"Applied {len(resolved)} overlay records; held_count={merged['held_count']}")
    for record in resolved:
        print(f"  {record['character_id']} {record['name']}: {record['evaluation_status']}")


if __name__ == "__main__":
    main()
