"""One Piece 178-character audited dataset loader and idempotent bootstrap.

Never automatically approves or activates One Piece for production gameplay.
Preserves exact audited ratings, rarity classifications, and evaluation evidence.
Uses a single atomic_operation transaction across catalogue, evaluation,
activation, and publication on both SQLite and MongoDB.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.database.errors import DatabaseError, DatabaseErrorCode
from app.database.io import import_catalogue_batch, import_evaluation_batch
from app.database.models import EvaluationStatus, ImageMetadata, ImageValidationStatus
from app.scoring import DatasetKind

logger = logging.getLogger(__name__)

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


UNRESOLVED_USAGE = "unresolved_wiki_fair_use_pending_owner_clearance"
# A negative rights decision must never be treated as clearance just because the
# free-text status is non-empty.
DENIED_USAGE_STATUSES = {
    "denied",
    "prohibited",
    "rejected",
    "not_permitted",
    "no_permission",
    "forbidden",
}


def _artwork_is_cleared(art: Mapping[str, Any]) -> bool:
    """Whether the reviewed metadata can mark a stored image as verified."""
    usage_rights_status = (
        str(art.get("usage_rights_status") or "").strip().lower() or UNRESOLVED_USAGE
    )
    return bool(
        art.get("publication_cleared")
        and not art.get("publication_blocked_reason")
        and not art.get("checksum_changed_since_review")
        and not art.get("checksum_review_required")
        and art.get("checksum_recheck_status") != "bytes_changed"
        and (art.get("usage_permission_cleared") or art.get("usage_rights_cleared"))
        and art.get("technical_validation_status") == "technically_valid_candidate"
        and art.get("identity_verification_status") in {"verified", "correctly_matched"}
        and art.get("incarnation_verification_status") in {"verified", "correctly_matched"}
        and art.get("candidate_image_url")
        and usage_rights_status
        not in {UNRESOLVED_USAGE, "unresolved", "unknown", ""}
        and usage_rights_status not in DENIED_USAGE_STATUSES
        # Reviewed metadata that records other visible characters cannot be
        # published, matching the collector's contact-sheet rule.
        and art.get("unrelated_characters_absent") is not False
    )


def _matching_digest_satisfies_baseline_flag(
    stored: ImageMetadata,
    stored_art: Mapping[str, Any],
    art: Mapping[str, Any],
) -> bool:
    """Whether a matching stored digest proves the flagged bytes were reviewed.

    A collector can record the unreviewed-baseline flag for bytes an operator
    already verified. The stored digest matching the manifest digest is the
    proof; the flag then only records that the collector did not re-review the
    bytes this run. Every other clearance input must still agree once the flag
    is set aside.
    """
    manifest_checksum = str(art.get("checksum") or art.get("sha256") or "")
    baseline_cleared = _artwork_is_cleared(
        {**art, "checksum_review_required": False}
    )
    return bool(
        baseline_cleared
        and stored.status is ImageValidationStatus.VERIFIED
        and stored.checksum
        and manifest_checksum
        and stored.checksum == manifest_checksum
        and _artwork_is_cleared(
            {**stored_art, "checksum_review_required": False}
        )
    )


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
        usage_rights_status = (
            str(art.get("usage_rights_status") or "").strip() or UNRESOLVED_USAGE
        )
        is_cleared = _artwork_is_cleared(art)
        technically_valid = art.get("technical_validation_status") == "technically_valid_candidate"
        identity_verified = art.get("identity_verification_status") in {"verified", "correctly_matched"}
        checksum = str(art.get("checksum") or art.get("sha256") or "")
        copy_row = dict(row)
        # Separate artwork metadata; audited evaluation values are never touched.
        copy_row["image"] = {
            "url_or_ref": art.get("candidate_image_url") or "",
            "source_ref": art.get("source_attribution", ""),
            "mime_type": art.get("mime_type", ""),
            "width": art.get("width"),
            "height": art.get("height"),
            "checksum": checksum,
            "status": "verified" if is_cleared else "pending",
        }
        artwork_payload = {
            "canonical_incarnation": art.get("canonical_incarnation", ""),
            "wiki_page_title": art.get("wiki_page_title", ""),
            "source_attribution": art.get("source_attribution", ""),
            "candidate_image_url": art.get("candidate_image_url") or "",
            "rejected_candidate_image_url": art.get("rejected_candidate_image_url", ""),
            "withdrawn_candidate_image_url": art.get(
                "withdrawn_candidate_image_url", ""
            ),
            "checksum": checksum,
            "checksum_changed_since_review": bool(
                art.get("checksum_changed_since_review")
            ),
            "checksum_review_required": bool(art.get("checksum_review_required")),
            "checksum_recheck_status": str(art.get("checksum_recheck_status") or ""),
            "technical_validation_status": art.get("technical_validation_status", "unreviewed"),
            "technical_validation": art.get("technical_validation", {}),
            "identity_verification_status": art.get("identity_verification_status", "unreviewed"),
            "identity_verification_method": art.get("identity_verification_method", ""),
            "identity_verified_on": art.get("identity_verified_on", ""),
            "incarnation_verification_status": art.get("incarnation_verification_status", "unreviewed"),
            "verification_notes": art.get("verification_notes", ""),
            "replacement_reason": art.get("replacement_reason", ""),
            "appropriate_visual_representation": art.get("appropriate_visual_representation"),
            "unrelated_characters_absent": art.get("unrelated_characters_absent"),
            "incorrect_transformations_absent": art.get("incorrect_transformations_absent"),
            "naruto_presentation_consistent": art.get("naruto_presentation_consistent"),
            "usage_rights_status": usage_rights_status,
            "usage_permission_cleared": bool(art.get("usage_permission_cleared") or art.get("usage_rights_cleared")),
            "publication_cleared": bool(art.get("publication_cleared")),
            "publication_blocked_reason": str(art.get("publication_blocked_reason") or ""),
            "telegram_caching_status": art.get("telegram_caching_status", "not_cached"),
            "telegram_file_id_present": bool(art.get("telegram_file_id")),
            "technically_valid": technically_valid,
            "identity_verified": identity_verified,
        }
        if art.get("checksum_changed_since_review") or art.get(
            "checksum_recheck_status"
        ) == "bytes_changed":
            # The initial import consumes this revision too, so a later
            # operator verification is not treated as stale on the next load.
            artwork_payload["checksum_change_applied"] = checksum
        copy_row["artwork"] = artwork_payload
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

        # Reconcile auto-staged artwork that the reviewed manifest owns:
        # - an image the manifest explicitly replaced, or
        # - a candidate whose bytes changed at the same URL (the old review and
        #   checksum no longer describe what the URL now serves).
        # Operator-set artwork (any other URL) is left untouched.
        if artwork_by_cid:
            def _reconcile_kind(row: dict[str, Any]) -> str | None:
                """Return "image"/"metadata" when the stored row is stale."""
                art = artwork_by_cid.get(row["character_id"]) or {}
                current = existing.get(row["character_id"])
                if current is None:
                    return None
                stored = current.image
                replaced_urls = {
                    str(item)
                    for item in (art.get("replaced_candidate_image_urls") or [])
                    if item
                }
                if art.get("replaced_candidate_image_url"):
                    replaced_urls.add(str(art["replaced_candidate_image_url"]))
                # The current candidate is never a "replaced" predecessor, even
                # if history still lists it (A -> B -> A).
                replaced_urls.discard(str(art.get("candidate_image_url") or ""))
                if stored.url_or_ref and stored.url_or_ref in replaced_urls:
                    return "image"
                rejected = str(art.get("rejected_candidate_image_url") or "")
                withdrawn = str(art.get("withdrawn_candidate_image_url") or "")
                if stored.url_or_ref and stored.url_or_ref in {rejected, withdrawn}:
                    # The collector no longer treats this stored URL as
                    # renderable artwork. It is collector-owned, not an
                    # operator selection, so its review must be invalidated.
                    # ``withdrawn`` records a retained URL even when an earlier
                    # rejection marker is still present.
                    return "image"
                if not stored.url_or_ref:
                    # A later manifest candidate may be adopted only when the
                    # empty reference came from manifest staging (the stored
                    # artwork also has no candidate) or from this manifest's
                    # rejection; an operator-cleared reference stays untouched.
                    stored_art_pre = dict(current.artwork or {})
                    rejected = str(art.get("rejected_candidate_image_url") or "")
                    candidate = str(art.get("candidate_image_url") or "")
                    staged_empty = not str(
                        stored_art_pre.get("candidate_image_url") or ""
                    )
                    if candidate and staged_empty:
                        # The initial manifest had no candidate, so the empty
                        # image was never an operator decision; adopt the first
                        # candidate now that one exists.
                        return "image"
                    if (
                        candidate
                        and rejected
                        and str(
                            stored_art_pre.get("rejected_candidate_image_url") or ""
                        )
                        == rejected
                    ):
                        return "image"
                    return None
                if stored.url_or_ref != art.get("candidate_image_url"):
                    # Operator-set URL: never overwrite it.
                    return None
                manifest_checksum = str(art.get("checksum") or art.get("sha256") or "")
                if manifest_checksum and stored.checksum:
                    if stored.checksum != manifest_checksum:
                        # The same URL serves different bytes than the stored
                        # review attests. A missing stored checksum is "unknown"
                        # (e.g. an operator verified manually), not a mismatch.
                        return "image"
                elif (
                    art.get("checksum_recheck_status") == "bytes_changed"
                    or art.get("checksum_changed_since_review")
                ) and not stored.checksum:
                    # The collector explicitly observed new bytes. Apply each
                    # observed revision once so an operator's later verification
                    # is not invalidated again by the same stale event.
                    marker = str(manifest_checksum or "")
                    if str((current.artwork or {}).get("checksum_change_applied") or "") != marker:
                        return "image"
                stored_art = dict(current.artwork or {})
                valid_review = {"verified", "correctly_matched"}
                if stored_art.get("identity_verification_status") in valid_review and (
                    art.get("identity_verification_status") not in valid_review
                ):
                    # A revoked identity review invalidates the stored image even
                    # when unresolved usage rights already made it unpublishable.
                    return "image"
                if stored_art.get(
                    "incarnation_verification_status"
                ) in valid_review and (
                    art.get("incarnation_verification_status") not in valid_review
                ):
                    # The selected incarnation review was revoked; the stored
                    # image may depict a different incarnation.
                    return "image"
                if (
                    stored_art.get("technical_validation_status")
                    == "technically_valid_candidate"
                    and art.get("technical_validation_status")
                    != "technically_valid_candidate"
                ):
                    return "image"
                if (
                    stored_art.get("unrelated_characters_absent") is not False
                    and art.get("unrelated_characters_absent") is False
                ):
                    # A newly recorded visible character invalidates the review.
                    return "image"
                stored_usage = (
                    str(stored_art.get("usage_rights_status") or "").strip().lower()
                )
                manifest_usage = (
                    str(art.get("usage_rights_status") or "").strip().lower()
                )
                if (
                    manifest_usage in DENIED_USAGE_STATUSES
                    and stored_usage not in DENIED_USAGE_STATUSES
                ):
                    # An explicit rights denial must revoke a manually verified
                    # image even though unresolved rights already made both
                    # aggregate clearance predicates false.
                    return "image"
                if (
                    stored.status is ImageValidationStatus.VERIFIED
                    and bool(stored_art.get("publication_cleared"))
                    and not _artwork_is_cleared(stored_art)
                    and not _artwork_is_cleared(art)
                    and not art.get("checksum_changed_since_review")
                    and not stored_art.get("checksum_changed_since_review")
                    and art.get("checksum_recheck_status") != "bytes_changed"
                    and not _matching_digest_satisfies_baseline_flag(
                        stored, stored_art, art
                    )
                ):
                    # A legacy import (or a manual verification) marked this
                    # image verified without the approvals the current rule
                    # requires. With no revoked review input left to explain the
                    # difference, the stored verification is unsupported.
                    return "image"
                if _artwork_is_cleared(stored_art) != _artwork_is_cleared(art):
                    # Usage rights or the clearance flag changed the effective
                    # verified state. A matching stored digest still satisfies an
                    # unreviewed-baseline flag; every other change revokes.
                    if not _matching_digest_satisfies_baseline_flag(
                        stored, stored_art, art
                    ):
                        return "image"
                if (
                    stored.status is ImageValidationStatus.VERIFIED
                    and art.get("checksum_review_required")
                ):
                    # The collector recorded an unreviewed baseline digest for
                    # the current bytes. A VERIFIED image may publish only after
                    # an operator confirms those exact bytes, recorded as a
                    # matching stored checksum; otherwise it must stay pending.
                    manifest_checksum = str(
                        art.get("checksum") or art.get("sha256") or ""
                    )
                    if not (
                        stored.checksum
                        and manifest_checksum
                        and stored.checksum == manifest_checksum
                    ):
                        return "image"
                stored_block = str(stored_art.get("publication_blocked_reason") or "")
                manifest_block = str(art.get("publication_blocked_reason") or "")
                if stored_block != manifest_block:
                    return "image"
                expected = _attach_artwork_metadata([row], artwork_by_cid)[0]["artwork"]
                stored_compare = {
                    k: v
                    for k, v in stored_art.items()
                    if k != "checksum_change_applied"
                }
                expected_compare = {
                    k: v
                    for k, v in expected.items()
                    if k != "checksum_change_applied"
                }
                if stored_compare != expected_compare:
                    # New descriptive review fields (e.g. verification notes on
                    # an upgraded database) still need to be backfilled.
                    return "metadata"
                if (
                    expected.get("checksum_change_applied")
                    and not stored_art.get("checksum_change_applied")
                ):
                    # Existing rows receive the one-time marker; this is a
                    # metadata-only write and must not repeat on later loads.
                    return "metadata"
                return None

            for row in rows:
                kind = _reconcile_kind(row)
                if kind is None:
                    continue
                enriched = _attach_artwork_metadata([row], artwork_by_cid)[0]
                current = existing[row["character_id"]]
                art = artwork_by_cid.get(row["character_id"]) or {}
                artwork_payload = dict(enriched.get("artwork") or {})
                applied_marker = str(
                    (current.artwork or {}).get("checksum_change_applied") or ""
                )
                manifest_digest = str(art.get("checksum") or art.get("sha256") or "")
                manifest_url = str(enriched["image"].get("url_or_ref") or "")
                if (
                    applied_marker
                    and str(current.image.url_or_ref or "") == manifest_url
                    and applied_marker == manifest_digest
                ):
                    # Keep the one-time marker only for the same candidate and
                    # the same reviewed bytes. A replacement URL or a new digest
                    # must not inherit an applied-change marker.
                    artwork_payload["checksum_change_applied"] = applied_marker
                if kind == "metadata":
                    # Only descriptive fields changed: keep the operator's image
                    # metadata, status, and checksum untouched.
                    image_obj = current.image
                else:
                    img = enriched["image"]
                    if art.get("checksum_changed_since_review") or (
                        art.get("checksum_recheck_status") == "bytes_changed"
                    ):
                        artwork_payload["checksum_change_applied"] = str(
                            art.get("checksum") or art.get("sha256") or ""
                        )
                    image_obj = ImageMetadata(
                        url_or_ref=str(img.get("url_or_ref", "")),
                        source_ref=str(img.get("source_ref", "")),
                        mime_type=str(img.get("mime_type", "")),
                        width=img.get("width"),
                        height=img.get("height"),
                        checksum=str(img.get("checksum", "")),
                        status=ImageValidationStatus(
                            str(img.get("status") or ImageValidationStatus.PENDING.value)
                        ),
                    )
                view.update_image_metadata(
                    row["character_id"],
                    image_obj,
                    artwork=artwork_payload,
                    now=now,
                )

        if eval_rows_to_import:
            eval_batch = {
                "format_version": payload["format_version"],
                "batch_type": "evaluation",
                "universe_id": ONE_PIECE_UNIVERSE_ID,
                "evaluations": eval_rows_to_import,
            }
            import_evaluation_batch(view, eval_batch)

        target_ids: list[str] | None = None
        if publish:
            target_ids = (
                validated_ids
                if validated_ids is not None
                else [r["character_id"] for r in rows]
            )
        elif validated_ids is not None:
            # An explicit owner-approved selection is applied even when this
            # call only restores activation (startup fallback after a blocked
            # publication). Publication itself stays gated below.
            target_ids = validated_ids
        if target_ids is not None:
            for cid in target_ids:
                entry = view.get_character_entry(cid)
                if entry.status is EvaluationStatus.DRAFT:
                    view.submit_for_review(cid, now=now)
                    entry = view.get_character_entry(cid)
                if entry.status is EvaluationStatus.REVIEW:
                    view.approve_character(cid, now=now)

        if publish:
            assert target_ids is not None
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
                elif dataset_kind is DatasetKind.PRODUCTION:
                    # The immutable version is reused below without republishing,
                    # so verify the live catalogue still passes the image gate.
                    blocked = [
                        cid
                        for cid in target_ids
                        if view.get_character_entry(cid).image.status
                        is not ImageValidationStatus.VERIFIED
                    ]
                    if blocked:
                        raise DatabaseError(
                            DatabaseErrorCode.PUBLICATION_BLOCKED,
                            "Production publication blocked: "
                            f"{blocked[0]!r} image is "
                            f"{view.get_character_entry(blocked[0]).image.status.value}",
                        )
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


def _is_artwork_publication_block(exc: DatabaseError) -> bool:
    """Whether a publication failure is the artwork verification gate.

    Both SQLite and MongoDB report the image gate as
    ``Production publication blocked: <id> image is <status>``. Every other
    publication failure (pool size, duplicate selection, wrong universe,
    evaluation status) is an operator action, not pending artwork.
    """
    return "image is" in str(exc)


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
            try:
                return load_one_piece_into_db(
                    db,
                    dataset_path=dataset_path,
                    activate=True,
                    publish=True,
                    approved_character_ids=approved_ids,
                    dataset_version=ver,
                    now=now,
                )
            except DatabaseError as exc:
                if exc.code is not DatabaseErrorCode.PUBLICATION_BLOCKED:
                    raise
                if not _is_artwork_publication_block(exc):
                    # An undersized selection or another publication problem is
                    # an operator decision, not pending artwork. Surface it
                    # instead of activating a selection the publisher rejected.
                    raise
                # One pending image (e.g. artwork awaiting rights clearance)
                # must not stop startup for every universe. The transaction
                # rolled back, so restore the approved activation without
                # publishing; publication resumes once the image is verified.
                logger.warning(
                    "One Piece publication skipped at startup: %s. "
                    "Activating without a published dataset.",
                    exc,
                )
                return load_one_piece_into_db(
                    db,
                    dataset_path=dataset_path,
                    activate=True,
                    publish=False,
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
