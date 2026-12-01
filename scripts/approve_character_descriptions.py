"""Owner approval workflow for staged public character descriptions.

Supports:
1) Applying exported owner decisions from CHARACTER_DESCRIPTION_REVIEW_STUDIO.html
   (--decisions <path>), validating any owner-suggested replacement text before
   approval.
2) Universe-level owner approval (--universe naruto --approve-verified
   --confirm-owner-approval) so the owner does not have to click Approve 236 times,
   while preserving verification provenance and never auto-approving unverified items.

Never modifies ratings, rarity, or scoring.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.validate_authoring_submissions import (
    _ERA_BIO_RE,
    _HTML_RE,
    _HYPE_RE,
    _RATING_ROLE_RE,
)

CANDIDATES_PATH = REPO_ROOT / "data" / "audit" / "public_character_info_candidates.json"


def validate_replacement_description(text: str) -> list[str]:
    """Validate an owner-suggested replacement description before approval."""
    errors: list[str] = []
    cleaned = text.strip()
    if not cleaned:
        return ["Replacement description must not be empty"]
    words = len(cleaned.split())
    if words < 12 or words > 34:
        errors.append(f"Word count {words} outside strict bounds (12-34)")
    if _RATING_ROLE_RE.search(cleaned):
        errors.append("Contains forbidden rating/role leak")
    if _HYPE_RE.search(cleaned):
        errors.append("Contains forbidden hype adjective")
    if _ERA_BIO_RE.search(cleaned):
        errors.append("Contains forbidden era/biography reference")
    if _HTML_RE.search(cleaned):
        errors.append("Contains forbidden raw HTML character (<, >, &)")
    return errors


def apply_review_export(
    export_path: Path,
    *,
    candidates_path: Path = CANDIDATES_PATH,
    dry_run: bool = False,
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
            if target.get("verification_status") not in ("verified_pending_approval", "owner_approved"):
                continue
            suggested = (item.get("suggested_description") or "").strip()
            if suggested:
                errs = validate_replacement_description(suggested)
                if errs:
                    raise ValueError(f"Invalid replacement description for {cid}: {'; '.join(errs)}")
                target["draft_description"] = suggested
                target["overview"] = suggested
            target.setdefault("verification_provenance", target.get("verification_status", "verified_pending_approval"))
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

    if not dry_run:
        candidates_path.write_text(json.dumps(candidates_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"approved": approved, "revision_requested": revision, "flagged_for_research": flagged}


def approve_universe_verified(
    universe: str,
    *,
    candidates_path: Path = CANDIDATES_PATH,
    dry_run: bool = False,
) -> dict[str, int]:
    """Approve all verified_pending_approval entries for a universe without touching ratings."""
    key_map = {"naruto": "naruto_candidates", "one_piece": "one_piece_candidates"}
    if universe not in key_map:
        raise ValueError(f"Unsupported universe: {universe!r}")

    candidates_doc = json.loads(candidates_path.read_text(encoding="utf-8"))
    rows = candidates_doc.get(key_map[universe], [])

    approved = 0
    skipped = 0
    for row in rows:
        desc = (row.get("draft_description") or row.get("overview") or "").strip()
        status = row.get("verification_status")
        if status in ("verified_pending_approval", "owner_approved") and desc and not validate_replacement_description(desc):
            row.setdefault("verification_provenance", status)
            row["approved"] = True
            row["verification_status"] = "owner_approved"
            approved += 1
        else:
            skipped += 1

    if not dry_run:
        candidates_path.write_text(json.dumps(candidates_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"approved": approved, "skipped": skipped, "total": len(rows)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply owner description approval decisions.")
    parser.add_argument("--decisions", type=Path, help="Exported review decisions JSON.")
    parser.add_argument("--universe", choices=["naruto", "one_piece"], help="Universe for bulk verified approval.")
    parser.add_argument("--approve-verified", action="store_true", help="Approve all verified_pending_approval entries in --universe.")
    parser.add_argument("--confirm-owner-approval", action="store_true", help="Required explicit owner confirmation for bulk approval.")
    parser.add_argument("--dry-run", action="store_true", help="Preview counts without writing.")
    args = parser.parse_args()

    if args.decisions:
        summary = apply_review_export(args.decisions, dry_run=args.dry_run)
        print(json.dumps(summary, indent=2))
        return 0

    if args.universe and args.approve_verified:
        if not args.confirm_owner_approval:
            print("BLOCKED: Pass --confirm-owner-approval to confirm explicit owner release.", file=sys.stderr)
            return 2
        summary = approve_universe_verified(args.universe, dry_run=args.dry_run)
        print(json.dumps(summary, indent=2))
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
