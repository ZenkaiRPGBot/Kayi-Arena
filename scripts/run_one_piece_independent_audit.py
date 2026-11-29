"""Independent structural, mathematical, rarity, and canonical audit of Claude's 183 One Piece evaluations."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.database import CharacterDatabase, IMPORT_FORMAT_VERSION, import_catalogue_batch, import_evaluation_batch
from app.scoring import RatingInput, SCORING_ROLES, classify_rarity_v02, score_record

DEFAULT_SRC_DIR = Path(
    r"C:\Users\2024\.gemini\antigravity\brain\85bffff8-c67c-4e68-b944-553a0b250064\scratch\op_audit_src\complete_zip"
)

HELD_REASONS: dict[str, str] = {
    "one_piece_rocks_d_xebec": "All feats via secondhand statements (Ch. 957); zero direct combat demonstration before Ch. 1100 cutoff.",
    "one_piece_benn_beckman": "Power 4 inferred from Kizaru standdown and Emperor First Mate rank/reputation; direct combat not depicted.",
    "one_piece_yasopp": "Primary evidence relies on reputation/descriptor without primary manga chapter verification for sniper feats.",
    "one_piece_babe": "Misidentified as 'Minor Marine character' (actually Baroque Works Officer Agent Mr. 4 with Alabasta combat feats).",
    "one_piece_gem": "Misidentified as 'Minor Marine character' (actually Baroque Works Officer Agent Mr. 5 with Bomu Bomu no Mi feats).",
}

PROPOSED_CORRECTIONS: dict[str, dict[str, Any]] = {
    "one_piece_charlotte_br_l_e": {
        "field": "fit.healer",
        "original": 4,
        "proposed": 0,
        "reason": "Mira Mira no Mi creates mirror worlds/reflections and has zero healing capability.",
    },
    "one_piece_queen": {
        "field": "fit.healer",
        "original": 1,
        "proposed": 0,
        "reason": "Plague Rounds and Ice Oni are biological weapons, not ally healing.",
    },
    "one_piece_hogback": {
        "field": "fit.healer",
        "original": 2,
        "proposed": 1,
        "reason": "Medical knowledge is used for corpse/zombie creation rather than ally healing.",
    },
    "one_piece_hiriluk": {
        "field": "fit.healer",
        "original": 2,
        "proposed": 1,
        "reason": "Self-taught quack doctor whose treatments failed; aspirational rather than effective field healing.",
    },
    "one_piece_kouzuki_hiyori": {
        "field": "fit.healer",
        "original": 2,
        "proposed": 1,
        "reason": "Bandaged Zoro once; 'trained in healing arts by Toko' is inaccurate (Toko is a child).",
    },
    "one_piece_perona": {
        "field": "fit.healer",
        "original": 1,
        "proposed": 0,
        "reason": "Horo Horo no Mi does not heal allies.",
    },
    "one_piece_otohime": {
        "field": "fit.healer",
        "original": 1,
        "proposed": 0,
        "reason": "Peace advocate with zero healing feats.",
    },
    "one_piece_vegapunk": {
        "field": "fit.healer",
        "original": 1,
        "proposed": 0,
        "reason": "Scientific/medical research is not in-battle ally healing (also review Strategist 5 scientific vs combat).",
    },
    "one_piece_vinsmoke_reiju": {
        "field": "fit.healer",
        "original": 4,
        "proposed": 2,
        "reason": "Poison extraction via Poison Pink immunity is narrow detoxification, not Healer 4 above Law (Healer 3).",
    },
}


def _git_show_json(spec: str) -> Any:
    raw = subprocess.check_output(["git", "show", spec], cwd=REPO_ROOT)
    return json.loads(raw.decode("utf-8"))


def run_audit(src_dir: Path = DEFAULT_SRC_DIR) -> dict[str, Any]:
    source_commit = subprocess.check_output(
        ["git", "rev-parse", "content/one-piece-batch-001"], cwd=REPO_ROOT, text=True
    ).strip()

    det = json.loads((src_dir / "one_piece_master_evaluation_details.json").read_text(encoding="utf-8"))
    imp = json.loads((src_dir / "one_piece_import_ready.json").read_text(encoding="utf-8"))
    rar_doc = json.loads((src_dir / "one_piece_derived_rarity_advisory.json").read_text(encoding="utf-8"))
    scores_doc = json.loads((src_dir / "one_piece_derived_role_scores.json").read_text(encoding="utf-8"))

    reg = _git_show_json(f"{source_commit}:data/one_piece_master_registry.json")
    img_manifests: dict[str, dict[str, Any]] = {}
    for b in ("001", "002", "003"):
        m = _git_show_json(f"{source_commit}:data/one_piece_batch_{b}_image_manifest.json")
        for item in m.get("images", m.get("items", m.get("entries", []))):
            if isinstance(item, dict) and item.get("character_id"):
                img_manifests[item["character_id"]] = item

    reg_by_id = {c["character_id"]: c for c in reg.get("characters", [])}
    ready_ids = {cid for cid, c in reg_by_id.items() if c.get("research_status") == "RESEARCH_READY"}
    eval_ids = {ev["character_id"] for ev in det["evaluations"]}
    if len(eval_ids) != len(det["evaluations"]):
        raise ValueError("Duplicate character_id in evaluation details")

    rar_ids = [x["character_id"] for x in rar_doc["rarities"]]
    if len(set(rar_ids)) != len(rar_ids) or set(rar_ids) != eval_ids:
        raise ValueError("Rarity advisory IDs contain duplicates or do not match evaluations")
    score_ids = [x["character_id"] for x in scores_doc["scores"]]
    if len(set(score_ids)) != len(score_ids) or set(score_ids) != eval_ids:
        raise ValueError("Derived score IDs contain duplicates or do not match evaluations")

    claude_rar_map = {x["character_id"]: x["rarity"] for x in rar_doc["rarities"]}
    claude_scores_map = {x["character_id"]: x for x in scores_doc["scores"]}

    audit_records: list[dict[str, Any]] = []
    rarity_recon: list[dict[str, Any]] = []
    corrections_out: list[dict[str, Any]] = []
    held_out: list[dict[str, Any]] = []
    audited_import_chars: list[dict[str, Any]] = []

    claude_rar_dist: Counter[str] = Counter()
    v02_rar_dist: Counter[str] = Counter()
    pwr_dist: Counter[int] = Counter()
    disp_counts: Counter[str] = Counter()
    score_mismatches = 0
    rarity_mismatches = 0

    for idx, ev in enumerate(det["evaluations"], start=1):
        cid = ev["character_id"]
        pwr = int(ev["power"])
        fit = {r: int(ev["fit"][r]) for r in SCORING_ROLES}
        scored = score_record(RatingInput(character_id=cid, power=pwr, fit=fit))

        # Check derived scores
        srec = claude_scores_map[cid]
        for r in SCORING_ROLES:
            if srec.get(f"score_{r}") != scored.scores[r]:
                score_mismatches += 1

        # Check RARITY-0.2 (no Naruto floor)
        v02 = classify_rarity_v02(power=pwr, role_fits=fit, apply_naruto_healer_floor=False)
        claude_rar = claude_rar_map[cid]
        claude_rar_dist[claude_rar] += 1
        v02_rar_dist[v02.final_rarity] += 1
        pwr_dist[pwr] += 1
        if claude_rar != v02.final_rarity:
            rarity_mismatches += 1

        rarity_recon.append(
            {
                "character_id": cid,
                "name": ev["name"],
                "power": pwr,
                "claude_rarity": claude_rar,
                "rarity_v02": v02.final_rarity,
                "rarity_points": v02.rarity_points,
                "mismatch": claude_rar != v02.final_rarity,
            }
        )

        # Disposition
        raw_reg = reg_by_id.get(cid, {})
        raw_sp = str(raw_reg.get("species", "")).strip().lower()
        mapped_species = "human" if raw_sp in {"human", "cyborg human"} else "non_human"
        aliases = list(raw_reg.get("aliases", []))

        if cid in HELD_REASONS:
            disposition = "held"
            held_out.append(
                {
                    "character_id": cid,
                    "name": ev["name"],
                    "batch": ev.get("batch"),
                    "original_power": pwr,
                    "original_fit": fit,
                    "reason": HELD_REASONS[cid],
                }
            )
        elif cid in PROPOSED_CORRECTIONS:
            disposition = "correction_proposed"
            corr = PROPOSED_CORRECTIONS[cid]
            new_fit = dict(fit)
            if corr["field"].startswith("fit."):
                new_fit[corr["field"].split(".", 1)[1]] = corr["proposed"]
            new_v02 = classify_rarity_v02(power=pwr, role_fits=new_fit, apply_naruto_healer_floor=False)
            corrections_out.append(
                {
                    "character_id": cid,
                    "name": ev["name"],
                    **corr,
                    "original_rarity_v02": v02.final_rarity,
                    "corrected_rarity_v02": new_v02.final_rarity,
                }
            )
            audited_summary = (
                f"Audited {ev['name']}: Power {pwr}, {corr['field']} corrected from "
                f"{corr['original']} to {corr['proposed']} ({corr['reason']})."
            )
            audited_import_chars.append(
                {
                    "character_id": cid,
                    "universe_id": "one_piece",
                    "name": ev["name"],
                    "canonical_version": ev.get("canonical_version") or "Prime through Ch. 1100",
                    "rarity": new_v02.final_rarity,
                    "power": pwr,
                    "fit": new_fit,
                    "aliases": aliases,
                    "species": mapped_species,
                    "evidence": [
                        {
                            "target": "power",
                            "grade": "B",
                            "source_ref": "independent_audit_correction",
                            "summary": audited_summary,
                        }
                    ],
                    "source_references": ["independent_audit_correction", "one_piece_wiki"],
                }
            )
        else:
            disposition = "accepted"
            audited_import_chars.append(
                {
                    "character_id": cid,
                    "universe_id": "one_piece",
                    "name": ev["name"],
                    "canonical_version": ev.get("canonical_version") or "Prime through Ch. 1100",
                    "rarity": v02.final_rarity,
                    "power": pwr,
                    "fit": fit,
                    "aliases": aliases,
                    "species": mapped_species,
                    "evidence": [
                        {
                            "target": "power",
                            "grade": "B",
                            "source_ref": ",".join(str(x) for x in ev.get("evidence_leads", [])[:3]) or "one_piece_wiki",
                            "summary": ev.get("justification", ""),
                        }
                    ],
                    "source_references": [str(x) for x in ev.get("evidence_leads", [])[:5]] or ["one_piece_wiki"],
                }
            )

        disp_counts[disposition] += 1
        audit_records.append(
            {
                "index": idx,
                "character_id": cid,
                "name": ev["name"],
                "batch": ev.get("batch"),
                "confidence": ev.get("confidence"),
                "disposition": disposition,
                "power": pwr,
                "fit": fit,
                "claude_rarity": claude_rar,
                "rarity_v02": v02.final_rarity,
                "in_master_registry_ready": cid in ready_ids,
                "review_flags": ev.get("review_flags", []),
            }
        )

    # Test real KA-IMPORT-1.0 compatibility of audited_import_chars in :memory: SQLite
    db = CharacterDatabase(":memory:")
    db.create_universe("one_piece", "One Piece", active=False)
    cat_payload = {
        "format_version": IMPORT_FORMAT_VERSION,
        "batch_type": "catalogue",
        "universe_id": "one_piece",
        "characters": [
            {
                "character_id": c["character_id"],
                "universe_id": "one_piece",
                "name": c["name"],
                "canonical_version": c["canonical_version"],
                "rarity": c["rarity"],
                "aliases": c["aliases"],
                "species": c["species"],
                "source_references": c["source_references"],
            }
            for c in audited_import_chars
        ],
    }
    eval_payload = {
        "format_version": IMPORT_FORMAT_VERSION,
        "batch_type": "evaluation",
        "universe_id": "one_piece",
        "evaluations": audited_import_chars,
    }
    cat_res = import_catalogue_batch(db, cat_payload)
    eval_res = import_evaluation_batch(db, eval_payload)
    db.close()

    # Verify original import_ready schema gap
    orig_first_keys = sorted(imp["characters"][0].keys())
    orig_has_ka_format = imp.get("format_version") == IMPORT_FORMAT_VERSION

    audit_dir = REPO_ROOT / "data" / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)

    summary = {
        "audit_timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_research_branch": "content/one-piece-batch-001",
        "source_research_commit": source_commit,
        "total_evaluated_in_package": len(det["evaluations"]),
        "total_research_ready_in_registry": len(ready_ids),
        "identity_reconciliation_exact": {r["character_id"] for r in det["evaluations"]} == ready_ids,
        "score_1_0_mismatches": score_mismatches,
        "rarity_v02_mismatches": rarity_mismatches,
        "claude_rarity_distribution": dict(claude_rar_dist),
        "rarity_v02_distribution": dict(v02_rar_dist),
        "power_distribution": {str(k): v for k, v in sorted(pwr_dist.items())},
        "disposition_counts": dict(disp_counts),
        "original_import_ready_schema": {
            "has_ka_import_format_version": orig_has_ka_format,
            "keys": orig_first_keys,
            "directly_importable": False,
        },
        "audited_ka_import_test": {
            "catalogue": asdict(cat_res),
            "evaluations": asdict(eval_res),
            "audited_candidate_count": len(audited_import_chars),
            "held_count": len(held_out),
        },
    }

    (audit_dir / "one_piece_independent_audit.json").write_text(
        json.dumps({"summary": summary, "records": audit_records}, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_audited_candidate_dataset.json").write_text(
        json.dumps(eval_payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_audit_corrections.json").write_text(
        json.dumps({"count": len(corrections_out), "corrections": corrections_out}, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    (audit_dir / "one_piece_audit_held_records.json").write_text(
        json.dumps({"count": len(held_out), "held_records": held_out}, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_rarity_reconciliation.json").write_text(
        json.dumps(
            {
                "claude_distribution": dict(claude_rar_dist),
                "rarity_v02_distribution": dict(v02_rar_dist),
                "mismatches": rarity_mismatches,
                "records": rarity_recon,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (audit_dir / "one_piece_audit_validation_report.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_audit_checkpoint.json").write_text(
        json.dumps(
            {
                "status": "COMPLETE",
                "audited_count": len(audit_records),
                "remaining_count": 0,
                "source_commit": source_commit,
                "dispositions": dict(disp_counts),
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run One Piece independent evaluation audit.")
    parser.add_argument("--src-dir", type=Path, default=DEFAULT_SRC_DIR)
    args = parser.parse_args()
    res = run_audit(src_dir=args.src_dir)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
