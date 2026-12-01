"""Owner activation script for One Piece production gameplay.

Requires explicit --confirm-artwork-ready flag so unresolved artwork blockers
are never bypassed silently. Writes data/approved_one_piece_snapshot.json and
executes atomic bootstrap + publication on SQLite or MongoDB.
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
    bootstrap_one_piece_database,
    create_character_database,
)
from app.telegram.config import BotConfig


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

    payload = json.loads(ONE_PIECE_DATASET_PATH.read_text(encoding="utf-8"))
    ids = [row["character_id"] for row in payload.get("evaluations", [])]
    ONE_PIECE_SNAPSHOT_PATH.write_text(
        json.dumps(
            {
                "universe_id": "one_piece",
                "dataset_version": args.dataset_version,
                "approved_character_ids": ids,
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    config = BotConfig.from_env()
    with create_character_database(config) as db:
        summary = bootstrap_one_piece_database(db, snapshot_path=ONE_PIECE_SNAPSHOT_PATH)
        print(summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
