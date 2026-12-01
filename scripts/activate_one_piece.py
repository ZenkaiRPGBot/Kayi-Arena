"""Owner activation script for One Piece production gameplay.

Requires explicit --confirm-artwork-ready flag so unresolved artwork blockers
are never bypassed silently. Publishes FIRST inside an atomic transaction and
writes data/approved_one_piece_snapshot.json ONLY AFTER publication succeeds.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from app.database import (
    ONE_PIECE_DATASET_PATH,
    ONE_PIECE_SNAPSHOT_PATH,
    create_character_database,
    load_one_piece_into_db,
)
from app.scoring import DatasetKind
from app.telegram.config import BotConfig


def activate_one_piece(
    db: object,
    *,
    dataset_version: str = "one_piece-v1.0.0",
    snapshot_path: Path = ONE_PIECE_SNAPSHOT_PATH,
    dataset_path: Path = ONE_PIECE_DATASET_PATH,
) -> dict[str, object]:
    """Publish One Piece atomically and write snapshot ONLY after success."""
    payload = json.loads(dataset_path.read_text(encoding="utf-8"))
    ids = [row["character_id"] for row in payload.get("evaluations", [])]

    summary = load_one_piece_into_db(
        db,
        dataset_path=dataset_path,
        activate=True,
        publish=True,
        approved_character_ids=ids,
        dataset_kind=DatasetKind.PRODUCTION,
        dataset_version=dataset_version,
    )
    if not summary.published_production_version or not summary.universe_active:
        raise RuntimeError("One Piece publication did not complete; snapshot not written.")

    snapshot_path.write_text(
        json.dumps(
            {
                "universe_id": "one_piece",
                "dataset_version": summary.published_production_version,
                "approved_character_ids": ids,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return {
        "universe_id": "one_piece",
        "published_production_version": summary.published_production_version,
        "approved_count": summary.approved_count,
        "snapshot_path": str(snapshot_path),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Activate and publish One Piece 178-character pool.")
    parser.add_argument(
        "--confirm-artwork-ready",
        action="store_true",
        help="Confirm all 178 One Piece artwork assets and usage rights are resolved.",
    )
    parser.add_argument("--dataset-version", default="one_piece-v1.0.0")
    args = parser.parse_args()

    if not args.confirm_artwork_ready:
        print(
            "BLOCKED: Artwork readiness prerequisite not confirmed. "
            "See docs/ONE_PIECE_ARTWORK_READINESS_AUDIT.json for the 178 unresolved artwork blockers.",
            file=sys.stderr,
        )
        return 2

    config = BotConfig.from_env()
    with create_character_database(config) as db:
        result = activate_one_piece(db, dataset_version=args.dataset_version)
        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
