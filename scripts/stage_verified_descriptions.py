"""Stage verified character descriptions into public_character_info_candidates.json.

Never modifies character ratings, rarity, or scoring, and never sets approved=True.
Publication remains strictly subject to explicit owner approval.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.validate_authoring_submissions import validate_submission_payload
DEFAULT_MANIFEST = REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json"
DEFAULT_CANDIDATES = REPO_ROOT / "data" / "audit" / "public_character_info_candidates.json"


def stage_verified_submissions(
    submission_paths: list[Path],
    *,
    manifest_path: Path = DEFAULT_MANIFEST,
    candidates_path: Path = DEFAULT_CANDIDATES,
    dry_run: bool = False,
) -> dict[str, int]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    candidates_doc = json.loads(candidates_path.read_text(encoding="utf-8"))

    by_id: dict[str, dict[str, Any]] = {}
    for key in ("naruto_candidates", "one_piece_candidates"):
        for row in candidates_doc.get(key, []):
            by_id[row["character_id"]] = row

    staged = 0
    skipped_unresolved = 0

    for sub_path in submission_paths:
        sub = json.loads(sub_path.read_text(encoding="utf-8"))
        batch_id = str(sub.get("batch_id") or "").strip()
        batch_entry = next((b for b in manifest.get("batches", []) if b.get("batch_id") == batch_id), None)
        batch_records: dict[str, dict[str, Any]] | None = None
        if batch_entry and batch_entry.get("file"):
            b_path = REPO_ROOT / batch_entry["file"]
            if b_path.exists():
                b_data = json.loads(b_path.read_text(encoding="utf-8"))
                batch_records = {c["character_id"]: c for c in b_data.get("characters", [])}

        report = validate_submission_payload(sub, manifest, batch_records=batch_records)
        if not report.passed:
            raise ValueError(f"Submission {sub_path.name} failed validation: {report.errors}")

        for item in sub.get("submissions", []):
            cid = item["character_id"]
            desc = (item.get("proposed_description") or "").strip()
            unresolved = item.get("unresolved_claims") or []
            blocking = item.get("blocking_issues") or []
            v_status = str(item.get("verification_status") or "").strip().lower()
            refs = [str(r).strip() for r in (item.get("supporting_references") or []) if str(r).strip()]
            # Empty unresolved_claims alone NEVER establishes verification; require explicit verified status + refs.
            is_verified = (
                v_status == "verified"
                and not blocking
                and not unresolved
                and bool(desc)
                and bool(refs)
            )
            if cid not in by_id or not is_verified:
                skipped_unresolved += 1
                continue
            target = by_id[cid]
            target["draft_description"] = desc
            target["overview"] = desc
            target["supporting_references"] = refs
            target["verification_status"] = "verified_pending_approval"
            # Never auto-approve or alter ratings/rarity/scoring
            target["approved"] = False
            staged += 1

    if not dry_run:
        candidates_path.write_text(json.dumps(candidates_doc, indent=2, ensure_ascii=False), encoding="utf-8")

    return {"staged": staged, "skipped_unresolved": skipped_unresolved}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage verified descriptions without auto-approving.")
    parser.add_argument("submissions", nargs="+", type=Path, help="Verified submission JSON files.")
    parser.add_argument("--dry-run", action="store_true", help="Validate and count without writing.")
    args = parser.parse_args(argv)

    summary = stage_verified_submissions(args.submissions, dry_run=args.dry_run)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
