"""One Piece 178-character audited dataset loader and idempotent bootstrap.

Never automatically approves or activates One Piece for production gameplay.
Preserves exact audited ratings, rarity classifications, and evaluation evidence.
Uses a single atomic_operation transaction across catalogue, evaluation,
activation, and publication on both SQLite and MongoDB.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.database.errors import DatabaseError, DatabaseErrorCode
from app.database.io import import_catalogue_batch, import_evaluation_batch
from app.database.models import EvaluationStatus
from app.scoring import DatasetKind

ONE_PIECE_UNIVERSE_ID = "one_piece"
ONE_PIECE_UNIVERSE_NAME = "One Piece"
ONE_PIECE_DATASET_PATH = Path("data/audit/one_piece_audited_candidate_dataset.json")
ONE_PIECE_DATASET_SHA256 = "d5ff3a8846eff6075fb096d7deb4c13f2c0f545e8b7cd60a47eaa2977e71999b"
ONE_PIECE_ARTWORK_MANIFEST_PATH = Path("docs/ONE_PIECE_ARTWORK_MANIFEST.json")
ONE_PIECE_SNAPSHOT_PATH = Path("data/approved_one_piece_snapshot.json")


@dataclass(frozen=True, slots=True)
class OnePieceLoadSummary:
    """Summary of an idempotent One Piece bootstrap/import run."""

    total_in_dataset: int
    newly_imported: int
    recovered_evaluations: int
    existing_count: int
    draft_count: int
    approved_count: int
    universe_active: bool
    published_production_version: str | None


def _ensure_one_piece_universe(db: Any, *, active: bool) -> Any:
    try:
        univ = db.get_universe(ONE_PIECE_UNIVERSE_ID)
    except DatabaseError as exc:
        if exc.code is not DatabaseErrorCode.UNIVERSE_NOT_FOUND:
            raise
        return db.create_universe(ONE_PIECE_UNIVERSE_ID, ONE_PIECE_UNIVERSE_NAME, active=active)

    if active and not univ.active:
        if hasattr(db, "set_universe_active"):
            univ = db.set_universe_active(ONE_PIECE_UNIVERSE_ID, True)
        elif hasattr(db, "update_universe"):
            univ = db.update_universe(ONE_PIECE_UNIVERSE_ID, active=True)
    return univ


def _validate_approved_ids(
    approved_character_ids: Sequence[str] | None,
    valid_ids: set[str],
    *,
    require_non_empty: bool,
) -> list[str] | None:
    if approved_character_ids is None:
        return None
    cleaned = [str(cid).strip() for cid in approved_character_ids if str(cid).strip()]
    if len(cleaned) != len(approved_character_ids):
        raise ValueError("approved_character_ids contains empty values")
    if len(set(cleaned)) != len(cleaned):
        raise ValueError("approved_character_ids contains duplicate character_id values")
    unknown = [cid for cid in cleaned if cid not in valid_ids]
    if unknown:
        raise ValueError(f"Unknown character_id(s) in approved_character_ids: {unknown[:5]}")
    if require_non_empty and not cleaned:
        raise ValueError("approved_character_ids must not be empty when publishing")
    return cleaned


def _load_artwork_lookup(artwork_manifest_path: Path | None) -> dict[str, dict[str, Any]]:
    path = artwork_manifest_path if artwork_manifest_path is not None else ONE_PIECE_ARTWORK_MANIFEST_PATH
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {
            str(e["character_id"]): e
            for e in doc.get("entries", [])
            if isinstance(e, dict) and e.get("character_id")
        }
    except Exception:
        return {}


def _attach_artwork_metadata(
    rows: list[dict[str, Any]],
    artwork_by_cid: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach separate artwork metadata without mutating the audited dataset."""
    if not artwork_by_cid:
        return rows
    enriched: list[dict[str, Any]] = []
    for row in rows:
        art = artwork_by_cid.get(row["character_id"])
        if not art:
            enriched.append(row)
            continue
        unresolved_usage = "unresolved_wiki_fair_use_pending_owner_clearance"
        usage_rights_status = (
            str(art.get("usage_rights_status") or "").strip() or unresolved_usage
        )
        is_cleared = bool(
            art.get("publication_cleared")
            and art.get("technical_validation_status") == "technically_valid_candidate"
            and art.get("identity_verification_status") in {"verified", "correctly_matched"}
            and bool(art.get("candidate_image_url"))
            and usage_rights_status not in {
                unresolved_usage,
                "unresolved",
                "unknown",
            }
        )
        technically_valid = art.get("technical_validation_status") == "technically_valid_candidate"
        identity_verified = art.get("identity_verification_status") in {"verified", "correctly_matched"}
        copy_row = dict(row)
        # Separate artwork metadata; audited evaluation values are never touched.
        copy_row["image"] = {
            "url_or_ref": art.get("candidate_image_url") or "",
            "source_ref": art.get("source_attribution", ""),
            "mime_type": art.get("mime_type", ""),
            "width": art.get("width"),
            "height": art.get("height"),
            "checksum": art.get("checksum", art.get("sha256", "")),
            "status": "verified" if is_cleared else "pending",
        }
        copy_row["artwork"] = {
            "canonical_incarnation": art.get("canonical_incarnation", ""),
            "wiki_page_title": art.get("wiki_page_title", ""),
            "source_attribution": art.get("source_attribution", ""),
            "candidate_image_url": art.get("candidate_image_url") or "",
            "technical_validation_status": art.get("technical_validation_status", "unreviewed"),
            "technical_validation": art.get("technical_validation", {}),
            "identity_verification_status": art.get("identity_verification_status", "unreviewed"),
            "appropriate_visual_representation": art.get("appropriate_visual_representation"),
            "unrelated_characters_absent": art.get("unrelated_characters_absent"),
            "incorrect_transformations_absent": art.get("incorrect_transformations_absent"),
            "naruto_presentation_consistent": art.get("naruto_presentation_consistent"),
            "usage_rights_status": usage_rights_status,
            "usage_permission_cleared": bool(art.get("usage_permission_cleared") or art.get("usage_rights_cleared")),
            "publication_cleared": bool(art.get("publication_cleared")),
            "telegram_caching_status": art.get("telegram_caching_status", "not_cached"),
            "telegram_file_id_present": bool(art.get("telegram_file_id")),
            "technically_valid": technically_valid,
            "identity_verified": identity_verified,
        }
        enriched.append(copy_row)
        continue
    return enriched


def load_one_piece_into_db(
    db: Any,
    *,
    dataset_path: Path | None = None,
    artwork_manifest_path: Path | None = None,
    verify_sha256: bool = True,
    activate: bool = False,
    publish: bool = False,
    approved_character_ids: Sequence[str] | None = None,
    dataset_kind: DatasetKind = DatasetKind.PRODUCTION,
    dataset_version: str = "one_piece-v1.0.0",
    now: str | None = None,
) -> OnePieceLoadSummary:
    """Atomically and idempotently stage/publish the 178 audited One Piece characters.

    - Wraps universe setup, catalogue import, evaluation recovery/import,
      approvals, and publication in a single ``db.atomic_operation`` transaction.
    - Recovers missing evaluations for existing catalogue entries from interrupted imports.
    - Validates and respects exact ``approved_character_ids`` when provided.
    - If publication fails, the transaction rolls back cleanly with no partial activation.
    """
    if publish and not activate:
        raise ValueError("Cannot publish One Piece production dataset without activate=True")

    src = dataset_path or ONE_PIECE_DATASET_PATH
    raw = src.read_bytes()
    if verify_sha256:
        digest = hashlib.sha256(raw).hexdigest()
        if digest != ONE_PIECE_DATASET_SHA256:
            raise ValueError(
                f"One Piece audited dataset SHA-256 mismatch: expected {ONE_PIECE_DATASET_SHA256}, got {digest}"
            )

    payload = json.loads(raw.decode("utf-8"))
    rows: list[dict[str, Any]] = list(payload.get("evaluations") or [])
    artwork_by_cid = _load_artwork_lookup(artwork_manifest_path)
    valid_ids = {r["character_id"] for r in rows}
    validated_ids = _validate_approved_ids(
        approved_character_ids, valid_ids, require_non_empty=publish
    )

    def _run_atomic(view: Any) -> tuple[int, int, int]:
        _ensure_one_piece_universe(view, active=activate)

        existing = {c.character_id: c for c in view.list_characters(ONE_PIECE_UNIVERSE_ID)}
        missing_cat_rows = [r for r in rows if r["character_id"] not in existing]
        recovered_eval_rows = [
            r
            for r in rows
            if r["character_id"] in existing
            and (
                existing[r["character_id"]].power is None
                or not existing[r["character_id"]].fit
            )
        ]
        eval_rows_to_import = missing_cat_rows + recovered_eval_rows

        newly_imported = 0
        if missing_cat_rows:
            cat_batch = {
                "format_version": payload["format_version"],
                "batch_type": "catalogue",
                "universe_id": ONE_PIECE_UNIVERSE_ID,
                "characters": _attach_artwork_metadata(missing_cat_rows, artwork_by_cid),
            }
            cat_res = import_catalogue_batch(view, cat_batch)
            newly_imported = cat_res.imported_count

        if eval_rows_to_import:
            eval_batch = {
                "format_version": payload["format_version"],
                "batch_type": "evaluation",
                "universe_id": ONE_PIECE_UNIVERSE_ID,
                "evaluations": eval_rows_to_import,
            }
            import_evaluation_batch(view, eval_batch)

        if publish:
            target_ids = validated_ids if validated_ids is not None else [r["character_id"] for r in rows]
            for cid in target_ids:
                entry = view.get_character_entry(cid)
                if entry.status is EvaluationStatus.DRAFT:
                    view.submit_for_review(cid, now=now)
                    entry = view.get_character_entry(cid)
                if entry.status is EvaluationStatus.REVIEW:
                    view.approve_character(cid, now=now)

            latest_ver = view.get_latest_published_version(ONE_PIECE_UNIVERSE_ID, kind=dataset_kind)
            should_publish = latest_ver is None
            if latest_ver is not None:
                manifest = view.load_manifest(latest_ver)
                if set(manifest.character_ids) != set(target_ids):
                    if dataset_version == latest_ver:
                        raise ValueError(
                            f"Published dataset {latest_ver!r} has a different character selection; "
                            "provide a new dataset_version to publish updated selection."
                        )
                    should_publish = True
            if should_publish:
                view.publish_dataset(
                    universe_id=ONE_PIECE_UNIVERSE_ID,
                    dataset_version=dataset_version,
                    kind=dataset_kind,
                    character_ids=target_ids,
                    now=now,
                )

        return newly_imported, len(recovered_eval_rows), len(existing)

    newly_imported, recovered_evals, existing_count = db.atomic_operation(_run_atomic)

    final_entries = db.list_characters(ONE_PIECE_UNIVERSE_ID)
    final_univ = db.get_universe(ONE_PIECE_UNIVERSE_ID)
    return OnePieceLoadSummary(
        total_in_dataset=len(rows),
        newly_imported=newly_imported,
        recovered_evaluations=recovered_evals,
        existing_count=existing_count,
        draft_count=sum(1 for e in final_entries if e.status is EvaluationStatus.DRAFT),
        approved_count=sum(1 for e in final_entries if e.status is EvaluationStatus.APPROVED),
        universe_active=bool(final_univ.active),
        published_production_version=db.get_latest_published_version(
            ONE_PIECE_UNIVERSE_ID, kind=dataset_kind
        ),
    )


def bootstrap_one_piece_database(
    db: Any,
    *,
    dataset_path: Path | None = None,
    snapshot_path: Path | None = None,
    now: str | None = None,
) -> OnePieceLoadSummary:
    """Idempotent startup bootstrap for One Piece.

    - Stages the 178 audited records into DRAFT status if missing.
    - Never auto-approves or activates One Piece on its own.
    - Restores owner-approved activation/publication ONLY if `snapshot_path` exists
      and lists valid `approved_character_ids`.
    """
    snap = snapshot_path if snapshot_path is not None else ONE_PIECE_SNAPSHOT_PATH
    if snap.exists():
        snap_data = json.loads(snap.read_text(encoding="utf-8"))
        approved_ids = snap_data.get("approved_character_ids")
        if snap_data.get("universe_id") == ONE_PIECE_UNIVERSE_ID and approved_ids:
            ver = str(snap_data.get("dataset_version") or "one_piece-v1.0.0")
            return load_one_piece_into_db(
                db,
                dataset_path=dataset_path,
                activate=True,
                publish=True,
                approved_character_ids=approved_ids,
                dataset_version=ver,
                now=now,
            )

    return load_one_piece_into_db(
        db,
        dataset_path=dataset_path,
        activate=False,
        publish=False,
        now=now,
    )
