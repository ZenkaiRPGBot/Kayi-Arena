"""Validate the generated AoT catalogue/evaluation batches against a temp DB.

Runs the real application import path (KA-IMPORT-1.0) on an isolated SQLite
database, then checks counts, rarity consistency and scoring integrity.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from app.database import CharacterDatabase  # noqa: E402
from app.database.io import import_catalogue_batch, import_evaluation_batch  # noqa: E402
from app.scoring.rarity_v02 import classify_rarity_v02  # noqa: E402
from dataset_digest import inputs_sha256  # noqa: E402


def main() -> None:
    start_digest = inputs_sha256(HERE)
    catalogue = json.loads((HERE / "attack_on_titan_catalogue.json").read_text(encoding="utf-8"))
    evaluations = json.loads((HERE / "attack_on_titan_evaluations.json").read_text(encoding="utf-8"))
    census = json.loads((HERE / "census.json").read_text(encoding="utf-8"))
    evaluated_ids = {c["character_id"] for c in census if c["disposition"] == "evaluated"}
    catalogue_ids = {c["character_id"] for c in catalogue["characters"]}
    evaluation_ids = {e["character_id"] for e in evaluations["evaluations"]}

    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "aot_validation.sqlite3"
        db = CharacterDatabase(str(db_path))
        db.create_universe("attack_on_titan", "Attack on Titan", min_pool_size=14)

        cat_summary = import_catalogue_batch(db, catalogue)
        eval_summary = import_evaluation_batch(db, evaluations)

        print(f"catalogue imported: {cat_summary.imported_count}")
        print(f"evaluations imported: {eval_summary.imported_count}")

        mismatched_rarity = []
        missing_scores = []
        for ev in evaluations["evaluations"]:
            entry = db.get_character_entry(ev["character_id"])
            if entry.scores is None:
                missing_scores.append(ev["character_id"])
                continue
            expected = classify_rarity_v02(power=ev["power"], role_fits=ev["fit"]).final_rarity
            if entry.rarity != expected:
                mismatched_rarity.append((ev["character_id"], entry.rarity, expected))

        universe = db.get_universe("attack_on_titan")
        print(f"universe active: {universe.active}, min_pool: {universe.min_pool_size}")
        print(f"character count: {len(db.list_characters('attack_on_titan'))}")
        print(f"missing scores: {len(missing_scores)}")
        print(f"rarity mismatches: {len(mismatched_rarity)}")
        if mismatched_rarity:
            print(mismatched_rarity[:5])
        if missing_scores:
            print(missing_scores[:5])

        if cat_summary.imported_count != len(catalogue["characters"]):
            raise SystemExit("catalogue import count mismatch")
        if eval_summary.imported_count != len(evaluations["evaluations"]):
            raise SystemExit("evaluation import count mismatch")
        # Every evaluated census character must appear in both import batches,
        # and neither batch may contain records absent from the census.
        if catalogue_ids != evaluated_ids:
            raise SystemExit(
                f"catalogue/census mismatch: missing {sorted(evaluated_ids - catalogue_ids)}, "
                f"extra {sorted(catalogue_ids - evaluated_ids)}"
            )
        if evaluation_ids != evaluated_ids:
            raise SystemExit(
                f"evaluation/census mismatch: missing {sorted(evaluated_ids - evaluation_ids)}, "
                f"extra {sorted(evaluation_ids - evaluated_ids)}"
            )
        if missing_scores:
            raise SystemExit(f"missing scores: {missing_scores[:5]}")
        if mismatched_rarity:
            raise SystemExit(f"rarity mismatches: {mismatched_rarity[:5]}")
        db.close()

        if inputs_sha256(HERE) != start_digest:
            raise SystemExit("inputs changed during validation; rerun")
        (HERE / "validation_status.json").write_text(
            json.dumps(
                {
                    "ok": True,
                    "inputs_sha256": start_digest,
                    "catalogue_imported": cat_summary.imported_count,
                    "evaluations_imported": eval_summary.imported_count,
                    "rarity_mismatches": len(mismatched_rarity),
                    "missing_scores": len(missing_scores),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print("VALIDATION OK")


if __name__ == "__main__":
    main()
