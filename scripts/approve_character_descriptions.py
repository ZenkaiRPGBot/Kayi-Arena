"""Owner approval workflow for staged public character descriptions.

Applies exported owner decisions from CHARACTER_DESCRIPTION_REVIEW_STUDIO.html
(or explicit universe-level owner approval) to data/audit/public_character_info_candidates.json.
Never modifies ratings, rarity, or scoring.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CANDIDATES_PATH = REPO_ROOT / "data" / "audit" / "public_character_info_candidates.json"


def apply_review_export(
    export_path: Path,
    *,
    candidates_path: Path = CANDIDATES_PATH,
) -> dict[str, int]:
    export_doc = json.loads(export_path.read_text(encoding="utf-8"))
    candidates_doc = json.loads(candidates_path.read_text(encoding="utf-8"))
    by_id = {}
    for key in ("naruto_candidates", "one_piece_candidates"):
        for row in candidates_doc.get(key, []):
            by_id[row["character_id"]] = row

    approved = 0
    revision = 0
    flagged = 0
    for item in export_doc.get("decisions", []):
        cid = item.get("character_id")
        if cid not in by_id:
            continue
        target = by_id[cid]
        dec = item.get("decision")
        if dec == "approved":
            if target.get("verification_status") != "verified_pending_approval" and not target.get("approved"):
                continue
            suggested = (item.get("suggested_description") or "").strip()
            if suggested:
                target["draft_description"] = suggested
                target["overview"] = suggested
            target["approved"] = True
            target["verification_status"] = "owner_approved"
            approved += 1
        elif dec == "revision_requested":
            target["approved"] = False
            target["verification_status"] = "revision_requested"
            revision += 1
        elif dec == "flagged_for_research":
            target["approved"] = False
            target["verification_status"] = "flagged_for_research"
            flagged += 1

    candidates_path.write_text(json.dumps(candidates_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"approved": approved, "revision_requested": revision, "flagged_for_research": flagged}


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply owner description review decisions.")
    parser.add_argument("--decisions", type=Path, required=True, help="Exported review decisions JSON.")
    args = parser.parse_args()
    summary = apply_review_export(args.decisions)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
