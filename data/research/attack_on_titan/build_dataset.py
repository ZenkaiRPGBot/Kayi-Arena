"""Build the Attack on Titan research dataset from the curated rosters.

Outputs (all under data/research/attack_on_titan/):
  census.json             - every discovered character with a final disposition
  progress.json           - batch progress tracker
  held.json               - eligible but unevidenced records
  excluded.json           - unnamed/generic/non-canon records
  attack_on_titan_catalogue.json   - KA-IMPORT-1.0 catalogue batch (drafts)
  attack_on_titan_evaluations.json - KA-IMPORT-1.0 evaluation batch
  artwork_manifest.json   - artwork provenance and validation records

The script is intentionally deterministic: ratings and rarity are computed from
the curated roster so re-running produces identical files.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT))

import dispositions  # noqa: E402
import roster_core  # noqa: E402
import roster_minor  # noqa: E402
import roster_support  # noqa: E402

from app.scoring.rarity_v02 import classify_rarity_v02  # noqa: E402
from dataset_digest import inputs_sha256  # noqa: E402


UNIVERSE_ID = "attack_on_titan"
ROLES = ("captain", "strategist", "attacker", "tank", "assassin", "support", "healer")


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _records() -> list[tuple]:
    return list(roster_core.CORE) + list(roster_support.SUPPORT) + list(roster_minor.MINOR)


def _category_for(affiliation: str) -> str:
    a = affiliation.lower()
    if "survey corps" in a and "titan" not in a:
        return "survey_corps"
    if "military police" in a:
        return "military_police"
    if "garrison" in a:
        return "garrison"
    if "training" in a:
        return "training_corps"
    if "volunteer" in a or "hizuru" in a:
        return "volunteers"
    if "marley" in a or "warrior" in a or "tybur" in a:
        return "marley"
    if "yeagerist" in a:
        return "yeagerists"
    if "reiss" in a or "royal" in a or "nobility" in a or "fritz" in a:
        return "nobility"
    if "titan" in a or "pure" in a:
        return "titans"
    if "civilian" in a or "reeves" in a or "press" in a or "order of the walls" in a:
        return "civilians"
    return "other"


def _evidence(items: list[str] | str, confidence: str, sources: list[str] | None = None) -> list[dict]:
    # A roster record supplies one consolidated power+fit rationale string.
    if isinstance(items, str):
        items = [items]
    grade = "A" if confidence == "high" else "B" if confidence == "medium" else "C"
    source_ref = "; ".join(sources or [])
    out: list[dict] = []
    for i, summary in enumerate(items):
        out.append(
            {
                "target": "power" if i == 0 else "fit",
                "grade": grade,
                "source_ref": source_ref,
                "summary": summary,
            }
        )
    return out


def build() -> dict:
    records = _records()
    census: list[dict] = []
    catalogue: list[dict] = []
    evaluations: list[dict] = []

    for order, rec in enumerate(records):
        (name, slug, species, affiliation, power, fits, canon_version,
         confidence, description, evidence, sources, aliases) = rec
        cid = f"{UNIVERSE_ID}_{slug}"
        fit = dict(zip(ROLES, fits))
        rarity = classify_rarity_v02(power=power, role_fits=fit).final_rarity

        status = "evaluated"
        census.append(
            {
                "character_id": cid,
                "name": name,
                "slug": slug,
                "aliases": list(aliases),
                "species": species,
                "affiliation": affiliation,
                "category": _category_for(affiliation),
                "canonical_version": canon_version,
                "disposition": status,
                "confidence": confidence,
                "order": order,
                "source_dir": "data/research/attack_on_titan",
            }
        )

        catalogue.append(
            {
                "character_id": cid,
                "name": name,
                "aliases": list(aliases),
                "species": species,
                "canonical_version": canon_version,
                "rarity": rarity,
                "power": power,
                "fit": fit,
                "evidence": _evidence(evidence, confidence, sources),
                "source_references": list(sources),
                "description": description,
                "revision_ref": "aot-import-1",
                "artwork": {
                    "affiliation": affiliation,
                    "category": _category_for(affiliation),
                    "confidence": confidence,
                },
            }
        )

        evaluations.append(
            {
                "character_id": cid,
                "universe_id": UNIVERSE_ID,
                "name": name,
                "canonical_version": canon_version,
                "rarity": rarity,
                "power": power,
                "fit": fit,
                "aliases": list(aliases),
                "species": species,
                "evidence": _evidence(evidence, confidence, sources),
                "source_references": list(sources),
                "revision_ref": "aot-import-1",
            }
        )

    # Held records carry no ratings; they are catalogued as "held".
    for item in dispositions.HELD:
        census.append(
            {
                "character_id": f"{UNIVERSE_ID}_{item['slug']}",
                "name": item["name"],
                "slug": item["slug"],
                "aliases": [],
                "species": item["species"],
                "affiliation": item["affiliation"],
                "category": _category_for(item["affiliation"]),
                "canonical_version": "held",
                "disposition": "held",
                "confidence": "unrated",
                "reason": item["reason"],
                "references": item["references"],
                "source_dir": "data/research/attack_on_titan",
            }
        )

    # Excluded records: unnamed roles, generic groups and non-canon material.
    for name, reason in dispositions.EXCLUDED:
        census.append(
            {
                "character_id": "",
                "name": name,
                "slug": "",
                "aliases": [],
                "species": "",
                "affiliation": "",
                "category": "excluded",
                "canonical_version": "excluded",
                "disposition": "excluded",
                "confidence": "n/a",
                "reason": reason,
                "source_dir": "data/research/attack_on_titan",
            }
        )

    summary = {
        "discovered": len(census),
        "evaluated": sum(1 for c in census if c["disposition"] == "evaluated"),
        "held": sum(1 for c in census if c["disposition"] == "held"),
        "excluded": sum(1 for c in census if c["disposition"] == "excluded"),
    }
    assert summary["discovered"] == len(records) + len(dispositions.HELD) + len(dispositions.EXCLUDED)

    (HERE / "census.json").write_text(json.dumps(census, indent=2, ensure_ascii=False), encoding="utf-8")
    (HERE / "held.json").write_text(json.dumps(dispositions.HELD, indent=2, ensure_ascii=False), encoding="utf-8")
    (HERE / "excluded.json").write_text(json.dumps(
        [{"name": n, "reason": r} for n, r in dispositions.EXCLUDED], indent=2, ensure_ascii=False), encoding="utf-8")

    (HERE / "attack_on_titan_catalogue.json").write_text(
        json.dumps(
            {
                "format_version": "KA-IMPORT-1.0",
                "batch_type": "catalogue",
                "universe_id": UNIVERSE_ID,
                "characters": catalogue,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (HERE / "attack_on_titan_evaluations.json").write_text(
        json.dumps(
            {
                "format_version": "KA-IMPORT-1.0",
                "batch_type": "evaluation",
                "universe_id": UNIVERSE_ID,
                "evaluations": evaluations,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    rarity_counts: dict[str, int] = {}
    for e in evaluations:
        rarity_counts[e["rarity"]] = rarity_counts.get(e["rarity"], 0) + 1

    manifest_path = HERE / "artwork_manifest.json"
    artwork_manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
    audit_path = HERE / "audit_report.json"
    audit = json.loads(audit_path.read_text(encoding="utf-8")) if audit_path.exists() else None
    validation_path = HERE / "validation_status.json"
    validation = json.loads(validation_path.read_text(encoding="utf-8")) if validation_path.exists() else None

    inputs_sha256_value = inputs_sha256(HERE)

    finished = [
        "Repository/architecture inspection",
        "Canon census reconciliation (Fandom list + Wikipedia)",
        "Core/elite evaluations",
        "Support/military evaluations",
        "Minor/nobility/civilian/Titan evaluations",
        "Import-ready catalogue and evaluation batches generated",
    ]
    pending = [
        "Artwork download, checksum and identity validation",
        "Local database import validation",
        "Goal-7 completeness audit",
    ]
    evaluated_ids = {e["character_id"] for e in evaluations}
    verified_ids = {
        cid for cid, m in artwork_manifest.items()
        if m.get("status") == "verified" and cid in evaluated_ids
    }
    missing_ids = {
        cid for cid, m in artwork_manifest.items()
        if m.get("status") == "missing" and cid in evaluated_ids
    }
    artwork_dispositioned = bool(evaluated_ids) and (verified_ids | missing_ids) == evaluated_ids
    if artwork_dispositioned:
        finished.append(
            f"Artwork validation run ({len(verified_ids)} verified, {len(missing_ids)} recorded missing)"
        )
        pending = [p for p in pending if not p.startswith("Artwork")]
    if audit and audit.get("ok") and audit.get("inputs_sha256") == inputs_sha256_value:
        finished.append("Goal-7 completeness audit")
        pending = [p for p in pending if not p.startswith("Goal-7")]
    if validation and validation.get("ok") and validation.get("inputs_sha256") == inputs_sha256_value:
        finished.append("Local database import validation")
        pending = [p for p in pending if not p.startswith("Local")]

    progress = {
        "universe_id": UNIVERSE_ID,
        "status": "complete" if not pending else "census-complete",
        "summary": summary,
        "rarity_distribution": rarity_counts,
        "artwork": {
            "verified_records": len(verified_ids),
            "missing": len(missing_ids),
            "unrecorded": len(evaluated_ids - (verified_ids | missing_ids)),
            "local_note": "reference images are gitignored; verify locally with fetch_artwork.py",
        },
        "finished": finished,
        "pending": pending,
    }
    (HERE / "progress.json").write_text(json.dumps(progress, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"summary": summary, "rarity": rarity_counts, "catalogue": catalogue}


if __name__ == "__main__":
    result = build()
    print(json.dumps({"summary": result["summary"], "rarity": result["rarity"]}, indent=2))
