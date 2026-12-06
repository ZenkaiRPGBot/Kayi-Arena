"""Audit roster, evaluation, description and artwork coverage for the research
universes.

This is a read-only audit. It writes machine-readable JSON audits and a short
markdown report per universe. It never modifies the source datasets.

Usage:
    python scripts/audit_roster_coverage.py
"""

from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.scoring.engine import score_record  # noqa: E402
from app.scoring.models import RatingInput  # noqa: E402
from app.scoring.rarity_v02 import classify_rarity_v02  # noqa: E402

PUBLIC = ROOT / "data" / "audit" / "public_character_info_candidates.json"
NARUTO_EVAL_SOURCES = (
    ROOT / "data" / "naruto_evaluated_60_dataset.resolved.json",
    ROOT / "data" / "naruto_expansion_003_004_evaluated_dataset.json",
    ROOT / "data" / "naruto_batch_003_evaluated_dataset.json",
    ROOT / "data" / "naruto_batch_005_audited_evaluations.json",
)
NARUTO_CANDIDATES = ROOT / "data" / "naruto_candidates.json"
NARUTO_UNRESOLVED = ROOT / "data" / "naruto_batch_005_unresolved_candidates.json"
ONE_PIECE_EVALS = ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json"
ONE_PIECE_ART = ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json"
NARUTO_ART = (
    ROOT / "data" / "naruto_initial_60_image_manifest.json",
    ROOT / "data" / "naruto_batch_003_image_manifest.json",
    ROOT / "data" / "naruto_expansion_003_004_image_manifest.json",
    ROOT / "data" / "naruto_batch_005_image_manifest.json",
)
FIT_ROLES = ("captain", "strategist", "attacker", "tank", "assassin", "support", "healer")


def is_sequel_era(debut: str | None) -> bool:
    """True for Boruto-era debuts, including post-chapter-700 Naruto numbering."""
    if not debut:
        return False
    if "boruto" in debut.lower() or "#700+" in debut:
        return True
    match = re.search(r"#(\d+)", debut)
    return bool(match and int(match.group(1)) > 700)


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def records_of(document: Any) -> list[dict]:
    if isinstance(document, list):
        return document
    for key in ("characters", "evaluations", "records"):
        if isinstance(document.get(key), list):
            return document[key]
    raise ValueError("no record list found")


def merge_evaluations(paths: tuple[Path, ...]) -> dict[str, dict]:
    merged: dict[str, dict] = {}
    for path in paths:
        for record in records_of(load(path)):
            merged.setdefault(record["character_id"], record)
    return merged


def naruto_artwork_ids() -> set[str]:
    ids: set[str] = set()
    for path in NARUTO_ART:
        document = load(path)
        if isinstance(document.get("characters"), list):
            for item in document["characters"]:
                if any(
                    image.get("status") == "valid" for image in item.get("images", [])
                ):
                    ids.add(item.get("candidate_id") or item.get("character_id"))
        for image in document.get("images", []):
            if image.get("status") == "valid":
                ids.add(image.get("candidate_id") or image.get("character_id"))
    return ids


def check_evaluation(record: dict, universe: str) -> list[str]:
    issues: list[str] = []
    power = record.get("power")
    if (
        not isinstance(power, int)
        or isinstance(power, bool)
        or not 1 <= power <= 5
    ):
        issues.append("power_out_of_range")
    fit = record.get("fit") or {}
    if not isinstance(fit, dict):
        issues.append("fit_not_mapping")
    elif set(fit) != set(FIT_ROLES):
        issues.append("fit_roles_incomplete")
    elif not all(
        isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 5
        for v in fit.values()
    ):
        issues.append("fit_values_invalid")
    if not record.get("evidence"):
        issues.append("evidence_missing")
    if universe == "naruto" and isinstance(fit, dict):
        try:
            scored = dict(score_record(RatingInput(
                character_id=record["character_id"],
                power=record["power"],
                fit=fit,
            )).scores)
            rarity = classify_rarity_v02(
                power=record["power"],
                role_fits=fit,
                role_scores=scored,
                apply_naruto_healer_floor=True,
            ).final_rarity
            stored_scores = record.get("scores")
            if stored_scores is None:
                issues.append("scores_missing")
            elif stored_scores != scored:
                issues.append("scores_stale")
            stored_rarity = record.get("rarity")
            if isinstance(stored_rarity, dict):
                stored_rarity = stored_rarity.get("final_rarity")
            if not stored_rarity:
                issues.append("rarity_missing")
            elif stored_rarity != rarity:
                issues.append("rarity_stale")
        except Exception:  # noqa: BLE001 - recorded as an issue
            issues.append("score_engine_error")
    return issues


def audit_naruto() -> dict:
    public = load(PUBLIC)["naruto_candidates"]
    roster_ids = [item["character_id"] for item in public]
    evaluations = merge_evaluations(NARUTO_EVAL_SOURCES)
    artwork = naruto_artwork_ids()

    missing_eval = [cid for cid in roster_ids if cid not in evaluations]
    missing_desc = [
        item["character_id"]
        for item in public
        if not (item.get("overview") or "").strip()
        or not (item.get("draft_description") or "").strip()
    ]
    missing_art = [cid for cid in roster_ids if cid not in artwork]

    name_counts = collections.Counter(item["name"] for item in public)
    duplicate_names = sorted(name for name, count in name_counts.items() if count > 1)
    eval_names = collections.Counter(
        evaluations[cid].get("name") for cid in roster_ids if cid in evaluations)
    duplicate_eval_names = sorted(name for name, count in eval_names.items() if count > 1)

    issue_counts: collections.Counter[str] = collections.Counter()
    for cid in roster_ids:
        record = evaluations.get(cid)
        if record is None:
            continue
        for issue in check_evaluation(record, "naruto"):
            issue_counts[issue] += 1

    candidates = load(NARUTO_CANDIDATES)["candidates"]
    unresolved = load(NARUTO_UNRESOLVED)["candidates"]
    unresolved_ids = {item["candidate_id"] for item in unresolved}
    excluded_elsewhere = {
        "dattebayo:1309": "boruto_continuity_arc_identity",
    }

    absent: list[dict] = []
    for candidate in candidates:
        cid = candidate["candidate_id"]
        if cid in roster_ids:
            continue
        absent.append({
            "character_id": cid,
            "name": candidate["name"],
            "canonical_eligibility": candidate.get("canonical_eligibility"),
            "manga_debut": (candidate.get("debut") or {}).get("manga"),
            "has_source_image": bool(candidate.get("images")),
            "in_unresolved_triage": cid in unresolved_ids,
            "triage_note": excluded_elsewhere.get(cid),
        })

    absent_by_debut_series = collections.Counter(
        "boruto" if "boruto" in (item["manga_debut"] or "").lower()
        else "naruto" if item["manga_debut"]
        else "no_manga_debut"
        for item in absent
    )
    eligible_absent = [
        item for item in absent
        if item["canonical_eligibility"] == "eligible"
        and not is_sequel_era(item["manga_debut"])
    ]
    absent_without_triage = [
        item for item in eligible_absent
        if not item["in_unresolved_triage"] and not item["triage_note"]
    ]
    triaged_unresolved = [
        item for item in absent if item["in_unresolved_triage"]
    ]

    curated = load(ROOT / "data" / "naruto_curated_candidates.json")["groups"]
    curated_group: dict[str, str] = {}
    for group, items in curated.items():
        for item in items:
            if isinstance(item, dict):
                curated_group.setdefault(item.get("candidate_id"), group)

    def classify_absent(item: dict) -> str:
        if item["in_unresolved_triage"]:
            return "preserved_unresolved_triage"
        if item["triage_note"]:
            return "recorded_continuity_exclusion"
        if item["character_id"] in curated_group:
            return f"curated_{curated_group[item['character_id']]}"
        debut = item["manga_debut"] or ""
        if not debut:
            return "adaptation_only_no_manga_debut"
        if is_sequel_era(debut):
            return "boruto_era"
        match = re.search(r"#(\d+)", debut)
        chapter = int(match.group(1)) if match else -1
        if chapter == 700:
            return "naruto_chapter_700_epilogue"
        if "retsuden" in debut.lower() or "shinden" in debut.lower():
            return "novel_spin_off_only"
        return "unclassified"

    absence_classes = collections.Counter(
        classify_absent(item) for item in absent)

    coverage_gaps = {
        "evaluations": len(missing_eval),
        "descriptions": len(missing_desc),
        "artwork": len(missing_art),
    }
    if any(coverage_gaps.values()):
        coverage_note = (
            "Coverage gaps remain: "
            + ", ".join(f"{count} {label}" for label, count in coverage_gaps.items())
            + ".")
    else:
        coverage_note = (
            "Every roster character has an evaluation shell, a description and a "
            "valid artwork candidate.")
    evidence_missing_count = issue_counts.get("evidence_missing", 0)
    evidence_note = (
        f"Records without evidence arrays: {evidence_missing_count}. The initial "
        "60-character batch predates the evidence-array requirement; their "
        "Power/Fit ratings are unchanged and no evidence has been invented."
        if evidence_missing_count
        else "No roster record is missing evidence."
    )
    notes = " ".join([
        coverage_note,
        evidence_note,
        "Candidates absent from the roster are counted separately; only those "
        "with a research-ready triage record would justify new work.",
    ])

    return {
        "universe_id": "naruto",
        "canonical_policy": "NARUTO-CANON-0.1",
        "roster_size": len(roster_ids),
        "evaluated": len(roster_ids) - len(missing_eval),
        "described": len(roster_ids) - len(missing_desc),
        "artwork": len(roster_ids) - len(missing_art),
        "held_in_roster": sum(
            1 for cid in roster_ids
            if evaluations.get(cid, {}).get("evaluation_status") == "held"
        ),
        "missing_evaluation": missing_eval,
        "missing_description": missing_desc,
        "missing_artwork": missing_art,
        "duplicate_names": duplicate_names,
        "duplicate_evaluation_names": duplicate_eval_names,
        "evaluation_issue_counts": dict(issue_counts),
        "candidate_universe_size": len(candidates),
        "absent_candidates": len(absent),
        "absent_by_debut_series": dict(absent_by_debut_series),
        "eligible_non_boruto_absent_count": len(eligible_absent),
        "absent_without_unresolved_triage_scope": (
            "Eligible, non-sequel-era candidates absent from the roster with no "
            "preserved unresolved-triage record and no recorded exclusion note."),
        "absent_without_unresolved_triage": [
            {"character_id": item["character_id"], "name": item["name"],
             "manga_debut": item["manga_debut"]}
            for item in absent_without_triage
        ],
        "triaged_unresolved_absent_count": len(triaged_unresolved),
        "triaged_unresolved_absent_scope": (
            "All absent candidates with a preserved unresolved triage record, "
            "regardless of canonical eligibility or debut series. This is not a "
            "subset of eligible_non_boruto_absent_count."),
        "absence_classification": dict(absence_classes),
        "unclassified_absent": [
            item for item in absent if classify_absent(item) == "unclassified"
        ],
        "notes": notes,
    }


def audit_one_piece() -> dict:
    public = load(PUBLIC)["one_piece_candidates"]
    roster_ids = [item["character_id"] for item in public]
    evaluations = {
        record["character_id"]: record
        for record in records_of(load(ONE_PIECE_EVALS))
    }
    artwork = {
        entry["character_id"] for entry in load(ONE_PIECE_ART)["entries"]
    }

    missing_eval = [cid for cid in roster_ids if cid not in evaluations]
    missing_desc = [
        item["character_id"]
        for item in public
        if not (item.get("overview") or "").strip()
        or not (item.get("draft_description") or "").strip()
    ]
    missing_art = [cid for cid in roster_ids if cid not in artwork]

    name_counts = collections.Counter(item["name"] for item in public)
    duplicate_names = sorted(name for name, count in name_counts.items() if count > 1)

    issue_counts: collections.Counter[str] = collections.Counter()
    for cid in roster_ids:
        record = evaluations.get(cid)
        if record is None:
            continue
        for issue in check_evaluation(record, "one_piece"):
            issue_counts[issue] += 1

    evaluations_no_public = sorted(set(evaluations) - set(roster_ids))

    return {
        "universe_id": "one_piece",
        "canonical_policy": "ONE-PIECE-CANON (audited 178-character candidate set)",
        "roster_size": len(roster_ids),
        "evaluated": len(roster_ids) - len(missing_eval),
        "described": len(roster_ids) - len(missing_desc),
        "artwork": len(roster_ids) - len(missing_art),
        "missing_evaluation": missing_eval,
        "missing_description": missing_desc,
        "missing_artwork": missing_art,
        "duplicate_names": duplicate_names,
        "evaluation_issue_counts": dict(issue_counts),
        "evaluations_without_public_candidate": evaluations_no_public,
        "absent_candidates": 0,
        "notes": (
            "The audited One Piece candidate set is the roster of record; no "
            "separate canon census exists in this repository, so no additional "
            "absent-candidate enumeration is claimed."
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()

    naruto = audit_naruto()
    one_piece = audit_one_piece()

    out_dir = ROOT / "data" / "research"
    for name, payload in (("naruto", naruto), ("one_piece", one_piece)):
        path = out_dir / name / f"roster_coverage_audit.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {path}")

    for name, payload in (("naruto", naruto), ("one_piece", one_piece)):
        lines = [
            f"# {name.replace('_', ' ').title()} Roster Coverage Audit",
            "",
            f"- Roster: **{payload['roster_size']}**",
            f"- Evaluated: **{payload['evaluated']}**",
            f"- Described: **{payload['described']}**",
            f"- Artwork{'' if name == 'naruto' else ' candidates in manifest'}: "
            f"**{payload['artwork']}**",
            f"- Missing evaluations: **{len(payload['missing_evaluation'])}**",
            f"- Missing descriptions: **{len(payload['missing_description'])}**",
            f"- Missing artwork: **{len(payload['missing_artwork'])}**",
            f"- Duplicate names: **{len(payload['duplicate_names'])}**",
            "",
            "## Evaluation integrity",
        ]
        if payload["evaluation_issue_counts"]:
            for issue, count in sorted(payload["evaluation_issue_counts"].items()):
                lines.append(f"- `{issue}`: {count}")
        else:
            lines.append("- No structural evaluation issues found.")
        if "held_in_roster" in payload:
            lines.append(f"- Held in roster: {payload['held_in_roster']}")
            lines.append("")
            lines.append("## Absent candidates")
            lines.append(
                f"- Catalogued candidates absent from the roster: "
                f"{payload['absent_candidates']}")
            for group, count in sorted(payload["absent_by_debut_series"].items()):
                lines.append(f"- {group}: {count}")
            lines.append(
                f"- Eligible, non-Boruto candidates still absent: "
                f"{payload['eligible_non_boruto_absent_count']}")
            lines.append(
                f"- Absent candidates with a preserved unresolved triage record "
                f"(all eligibility/debut scopes, not a subset of the line above): "
                f"{payload['triaged_unresolved_absent_count']}")
            lines.append(
                f"- Absent eligible records without an unresolved-triage entry: "
                f"{len(payload['absent_without_unresolved_triage'])}")
            lines.append("")
            lines.append("Absence classification:")
            for group, count in sorted(payload["absence_classification"].items()):
                lines.append(f"- {group}: {count}")
            if payload["unclassified_absent"]:
                lines.append("")
                lines.append("Unclassified absent candidates (need an owner decision):")
                for item in payload["unclassified_absent"]:
                    lines.append(f"- {item['character_id']} — {item['name']}")
        lines.append("")
        lines.append(payload["notes"])
        lines.append("")
        report = ROOT / "docs" / f"{name.upper()}_ROSTER_COVERAGE_REPORT.md"
        report.write_text("\n".join(lines), encoding="utf-8")
        print(f"Wrote {report}")


if __name__ == "__main__":
    main()
