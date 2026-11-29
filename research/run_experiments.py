"""CLI runner for the Strategic Gameplay Research Lab (checkpoints + report)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from research.datasets import load_naruto_dataset
from research.reconstruction import run_reconstruction_analysis
from research.simulator import run_policy_matrix


def run_all_experiments(
    *,
    datasets: tuple[str, ...] = ("naruto_60", "naruto_184", "naruto_236"),
    num_paired_seeds: int = 200,
    output_dir: Path = REPO_ROOT / "research" / "results",
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    summary: dict[str, Any] = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "num_paired_seeds_per_experiment": num_paired_seeds,
        "matches_per_experiment": 2 * num_paired_seeds,
        "datasets": {},
    }

    for ds_name in datasets:
        ds = load_naruto_dataset(ds_name)
        recon = run_reconstruction_analysis(ds)
        matrix = run_policy_matrix(ds, num_paired_seeds=num_paired_seeds)
        ds_payload = {
            "dataset_name": ds.dataset_name,
            "source_files": list(ds.source_files),
            "checksum_sha256": ds.checksum_sha256,
            "character_count": len(ds.characters),
            "reconstruction": recon,
            "experiments": [m.to_dict() for m in matrix],
        }
        checkpoint_path = output_dir / f"{ds_name}_checkpoint.json"
        checkpoint_path.write_text(
            json.dumps(ds_payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        summary["datasets"][ds_name] = ds_payload

    master_path = output_dir / "summary_results.json"
    master_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Strategic Gameplay Research Lab experiments.")
    parser.add_argument("--paired-seeds", type=int, default=200)
    args = parser.parse_args()
    summary = run_all_experiments(num_paired_seeds=args.paired_seeds)
    for ds_name, payload in summary["datasets"].items():
        print(f"=== {ds_name} ({payload['character_count']} chars, sha={payload['checksum_sha256']}) ===")
        print("  Power-from-Rarity mode accuracy:", payload["reconstruction"]["power_from_rarity"]["mode_accuracy"])
        print("  Score reconstruction MAE:", {k: v["mae"] for k, v in payload["reconstruction"]["role_score_reconstruction_error"].items()})
        for exp in payload["experiments"]:
            print(
                f"  {exp['label']}: P1_win={exp['p1_win_rate']:.3f} P2_win={exp['p2_win_rate']:.3f} "
                f"draw={exp['draw_rate']:.3f} s1={exp['p1_mean_score']:.1f} s2={exp['p2_mean_score']:.1f}"
            )


if __name__ == "__main__":
    main()
