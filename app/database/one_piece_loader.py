"""One Piece 178-character audited dataset loader and idempotent bootstrap.

Never automatically approves or activates One Piece for production gameplay.
Preserves exact audited ratings, rarity classifications, and evaluation evidence.
Compatible with both SQLite CharacterDatabase and MongoCharacterDatabase.
"""

from __future__ import annotations

import hashlib
import json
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
ONE_PIECE_SNAPSHOT_PATH = Path("data/approved_one_piece_snapshot.json")


@dataclass(frozen=True, slots=True)
class OnePieceLoadSummary:
    """Summary of an idempotent One Piece bootstrap/import run."""

    total_in_dataset: int
    newly_imported: int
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


def load_one_piece_into_db(
    db: Any,
    *,
    dataset_path: Path | None = None,
    verify_sha256: bool = True,
    activate: bool = False,
    publish: bool = False,
    dataset_kind: DatasetKind = DatasetKind.PRODUCTION,
    dataset_version: str = "one_piece-v1.0.0",
    now: str | None = None,
) -> OnePieceLoadSummary:
    """Atomically and idempotently stage the 178 audited One Piece characters.

    - Leaves One Piece inactive and in DRAFT status by default.
    - Never recalculates or modifies audited power, fit, or rarity values.
    - Only activates/publishes when explicitly requested by owner workflow.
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
    univ = _ensure_one_piece_universe(db, active=activate)

    existing = {c.character_id: c for c in db.list_characters(ONE_PIECE_UNIVERSE_ID)}
    missing_rows = [r for r in rows if r["character_id"] not in existing]
    newly_imported = 0

    if missing_rows:
        cat_batch = {
            "format_version": payload["format_version"],
            "batch_type": "catalogue",
            "universe_id": ONE_PIECE_UNIVERSE_ID,
            "characters": missing_rows,
        }
        eval_batch = {
            "format_version": payload["format_version"],
            "batch_type": "evaluation",
            "universe_id": ONE_PIECE_UNIVERSE_ID,
            "evaluations": missing_rows,
        }
        cat_res = import_catalogue_batch(db, cat_batch)
        import_evaluation_batch(db, eval_batch)
        newly_imported = cat_res.imported_count

    if publish:
        for r in rows:
            cid = r["character_id"]
            entry = db.get_character_entry(cid)
            if entry.status is EvaluationStatus.DRAFT:
                db.submit_for_review(cid, now=now)
                entry = db.get_character_entry(cid)
            if entry.status is EvaluationStatus.REVIEW:
                db.approve_character(cid, now=now)

        if db.get_latest_published_version(ONE_PIECE_UNIVERSE_ID, kind=dataset_kind) is None:
            db.publish_dataset(
                universe_id=ONE_PIECE_UNIVERSE_ID,
                dataset_version=dataset_version,
                kind=dataset_kind,
                now=now,
            )

    final_entries = db.list_characters(ONE_PIECE_UNIVERSE_ID)
    final_univ = db.get_universe(ONE_PIECE_UNIVERSE_ID)
    return OnePieceLoadSummary(
        total_in_dataset=len(rows),
        newly_imported=newly_imported,
        existing_count=len(existing),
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
    - Restores owner-approved activation/publication ONLY if `snapshot_path` exists.
    """
    snap = snapshot_path if snapshot_path is not None else ONE_PIECE_SNAPSHOT_PATH
    if snap.exists():
        snap_data = json.loads(snap.read_text(encoding="utf-8"))
        if snap_data.get("universe_id") == ONE_PIECE_UNIVERSE_ID and snap_data.get("approved_character_ids"):
            ver = str(snap_data.get("dataset_version") or "one_piece-v1.0.0")
            return load_one_piece_into_db(
                db,
                dataset_path=dataset_path,
                activate=True,
                publish=True,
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
