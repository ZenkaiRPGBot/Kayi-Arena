"""Independent validator for incoming Claude character description submissions.

Validates schema, batch identity, word counts, rating/role/bio/hype/HTML leaks,
supporting references, and unresolved-claim honesty. Never auto-approves entries.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json"

_RATING_ROLE_RE = re.compile(
    r"\b(?:power\s*[:=]?\s*\d|role\s*fit|captain|strategist|attacker|tank|assassin|healer|tier\s*[sabcdf1-5]|rating\s*[:=]?\s*\d)\b",
    re.IGNORECASE,
)
_HYPE_RE = re.compile(
    r"\b(?:legendary|unstoppable|godlike|almighty|fearsome|terrifying|incredible|unmatched|omnipotent)\b",
    re.IGNORECASE,
)
_ERA_BIO_RE = re.compile(
    r"\b(?:ch\.?\s*\d+|chapter\s+\d+|war-era|post-timeskip|pre-timeskip|born\s+in|later\s+becomes)\b",
    re.IGNORECASE,
)
_HTML_RE = re.compile(r"[<>&]")


@dataclass(frozen=True, slots=True)
class ValidationReport:
    batch_id: str
    total_expected: int
    total_submitted: int
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    unresolved_count: int

    @property
    def passed(self) -> bool:
        return not self.errors


def validate_submission_payload(
    submission: dict[str, Any],
    manifest: dict[str, Any],
    *,
    batch_records: dict[str, dict[str, Any]] | None = None,
) -> ValidationReport:
    errors: list[str] = []
    warnings: list[str] = []

    batch_id = str(submission.get("batch_id") or "").strip()
    batch_entry = next((b for b in manifest.get("batches", []) if b.get("batch_id") == batch_id), None)
    if batch_entry is None:
        return ValidationReport(
            batch_id=batch_id or "<missing>",
            total_expected=0,
            total_submitted=len(submission.get("submissions") or []),
            errors=(f"Unknown or missing batch_id: {batch_id!r}",),
            warnings=(),
            unresolved_count=0,
        )

    if submission.get("universe") != batch_entry.get("universe"):
        errors.append(
            f"Universe mismatch: got {submission.get('universe')!r}, expected {batch_entry.get('universe')!r}"
        )
    if submission.get("style") != "style_1_direct_capability":
        errors.append(f"Unexpected style: {submission.get('style')!r}")

    expected_ids: list[str] = list(batch_entry.get("character_ids") or [])
    items = submission.get("submissions")
    if not isinstance(items, list):
        return ValidationReport(
            batch_id=batch_id,
            total_expected=len(expected_ids),
            total_submitted=0,
            errors=("'submissions' must be a list",),
            warnings=(),
            unresolved_count=0,
        )

    seen_ids: set[str] = set()
    unresolved_count = 0

    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            errors.append(f"submissions[{idx}] is not an object")
            continue
        cid = str(item.get("character_id") or "").strip()
        cname = str(item.get("character_name") or "").strip()
        desc = str(item.get("proposed_description") or "").strip()
        refs = item.get("supporting_references")
        notes = str(item.get("verification_notes") or "").strip()
        unresolved = item.get("unresolved_claims")
        v_status = str(item.get("verification_status") or "").strip().lower()
        blocking = item.get("blocking_issues")

        if not cid:
            errors.append(f"submissions[{idx}] missing character_id")
            continue
        if cid in seen_ids:
            errors.append(f"Duplicate character_id in submission: {cid}")
            continue
        seen_ids.add(cid)

        if cid not in expected_ids:
            errors.append(f"Unexpected character_id {cid} not in batch {batch_id}")

        if batch_records and cid in batch_records:
            expected_name = batch_records[cid].get("display_name", "")
            if expected_name and cname != expected_name:
                errors.append(f"{cid}: character_name {cname!r} != expected {expected_name!r}")

        if not isinstance(refs, list):
            errors.append(f"{cid}: supporting_references must be a list")
            refs = []
        if not isinstance(unresolved, list):
            errors.append(f"{cid}: unresolved_claims must be a list")
            unresolved = []
        if blocking is not None and not isinstance(blocking, list):
            errors.append(f"{cid}: blocking_issues must be a list")
            blocking = []

        if v_status == "verified" and (blocking or unresolved):
            errors.append(f"{cid}: verification_status='verified' cannot have blocking_issues or unresolved_claims")

        if unresolved or blocking:
            unresolved_count += 1
        if not notes:
            warnings.append(f"{cid}: empty verification_notes")

        if not desc:
            if not unresolved:
                errors.append(f"{cid}: empty proposed_description without unresolved_claims")
            continue

        words = desc.split()
        if len(words) < 12 or len(words) > 34:
            errors.append(f"{cid}: description word count {len(words)} outside strict [12, 34] bounds")
        elif len(words) < 15 or len(words) > 30:
            warnings.append(f"{cid}: description word count {len(words)} outside target [15, 30]")

        if _RATING_ROLE_RE.search(desc):
            errors.append(f"{cid}: description contains forbidden rating/role term")
        if _HYPE_RE.search(desc):
            errors.append(f"{cid}: description contains forbidden hype adjective")
        if _ERA_BIO_RE.search(desc):
            errors.append(f"{cid}: description contains forbidden era/bio/chapter marker")
        if _HTML_RE.search(desc):
            errors.append(f"{cid}: description contains raw HTML characters (<, >, &)")
        if not refs and not unresolved:
            errors.append(f"{cid}: non-empty description requires supporting_references or unresolved_claims")

    missing_ids = [cid for cid in expected_ids if cid not in seen_ids]
    for cid in missing_ids:
        errors.append(f"Missing submission for character_id: {cid}")

    return ValidationReport(
        batch_id=batch_id,
        total_expected=len(expected_ids),
        total_submitted=len(items),
        errors=tuple(errors),
        warnings=tuple(warnings),
        unresolved_count=unresolved_count,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate Claude character description submission JSON.")
    parser.add_argument("submission", type=Path, help="Path to submission JSON file.")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST, help="Path to batch manifest JSON.")
    args = parser.parse_args(argv)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    submission = json.loads(args.submission.read_text(encoding="utf-8"))
    batch_id = str(submission.get("batch_id") or "").strip()
    batch_entry = next((b for b in manifest.get("batches", []) if b.get("batch_id") == batch_id), None)
    batch_records: dict[str, dict[str, Any]] | None = None
    if batch_entry and batch_entry.get("file"):
        b_path = REPO_ROOT / batch_entry["file"]
        if b_path.exists():
            b_data = json.loads(b_path.read_text(encoding="utf-8"))
            batch_records = {c["character_id"]: c for c in b_data.get("characters", [])}

    report = validate_submission_payload(submission, manifest, batch_records=batch_records)
    print(
        json.dumps(
            {
                "batch_id": report.batch_id,
                "passed": report.passed,
                "total_expected": report.total_expected,
                "total_submitted": report.total_submitted,
                "unresolved_count": report.unresolved_count,
                "errors": list(report.errors),
                "warnings": list(report.warnings),
            },
            indent=2,
        )
    )
    return 0 if report.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
