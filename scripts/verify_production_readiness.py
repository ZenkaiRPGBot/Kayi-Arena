"""Read-only production readiness verification CLI."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import create_character_database
from app.ops import build_verification_report
from app.persistence import create_match_store
from app.telegram.config import BotConfig


def main() -> None:
    config = BotConfig.from_env()
    db = create_character_database(config)
    store = create_match_store(config)
    try:
        report = build_verification_report(config, db, store)
    finally:
        store.close()
        db.close()
    Path("data").mkdir(exist_ok=True)
    out = Path("data/production_readiness_report.json")
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
