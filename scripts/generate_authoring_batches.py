"""Generate rating-free character inventories, balanced authoring batches, manifest, and ZIP bundle."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
OP_AUDIT_COMMIT = "162c4c9"
OP_RESEARCH_COMMIT = "b6e4493a76eba48a3e5497ed8d623dc3a4d8143a"

_EVAL_TAG_STRIP = re.compile(
    r"\b(?:Captain|Strategist|Attacker|Tank|Assassin|Support|Healer|Power|Fit)\s*[:=]?\s*[0-5]\s*[:\-–]?\s*",
    re.IGNORECASE,
)


def _git_json(commit: str, path: str) -> Any:
    raw = subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=REPO_ROOT)
    return json.loads(raw.decode("utf-8"))


def _clean_text(text: Any) -> str:
    if isinstance(text, dict):
        text = text.get("overview") or text.get("summary") or " ".join(
            str(v) for v in text.values() if isinstance(v, str)
        )
    elif isinstance(text, list):
        text = " ".join(str(x) for x in text if x)
    cleaned = _EVAL_TAG_STRIP.sub("", str(text or "")).strip()
    return " ".join(cleaned.split())


def _extract_refs(obj: dict[str, Any] | None) -> list[str]:
    if not obj:
        return []
    refs: list[str] = []
    seen: set[str] = set()
    for key in ("source_references", "sources", "references"):
        val = obj.get(key)
        if isinstance(val, list):
            for item in val:
                s = ""
                if isinstance(item, str):
                    s = item.strip()
                elif isinstance(item, dict):
                    s = str(item.get("url") or item.get("source") or item.get("title") or item.get("ref") or "").strip()
                if s and s not in seen:
                    seen.add(s)
                    refs.append(s)
    for ev in obj.get("evidence") or []:
        if isinstance(ev, dict):
            s = str(ev.get("source_ref") or ev.get("chapter") or ev.get("lead") or "").strip()
            if s and s not in seen:
                seen.add(s)
                refs.append(s)
    return refs[:12]


def _classify_complexity(research_facts: list[str], refs: list[str], missing: list[str]) -> str:
    if missing and ("no_canonical_research" in missing or len(research_facts) <= 1):
        return "high"
    if missing or len(research_facts) < 3 or not refs:
        return "medium"
    return "low"


def _build_naruto_inventory() -> list[dict[str, Any]]:
    n60 = json.loads((REPO_ROOT / "data" / "naruto_evaluated_60_dataset.json").read_text(encoding="utf-8"))["characters"]
    n148 = json.loads((REPO_ROOT / "data" / "naruto_expansion_003_004_evaluated_dataset.json").read_text(encoding="utf-8"))["characters"]
    n52 = json.loads((REPO_ROOT / "data" / "naruto_batch_005_audited_evaluations.json").read_text(encoding="utf-8"))["evaluations"]
    n5_res = {
        c["name"]: c
        for c in json.loads((REPO_ROOT / "data" / "naruto_batch_005_research.json").read_text(encoding="utf-8")).get("candidates", [])
    }

    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for src_name, rows in (("initial_60", n60), ("exp_003_004", n148), ("batch_005", n52)):
        for r in rows:
            cid = r["character_id"]
            if cid in seen or r.get("status") == "held" or r.get("evaluation_status") == "held":
                continue
            seen.add(cid)
            name = r.get("name", cid)
            res = n5_res.get(name)
            facts: list[str] = []
            if res:
                cap = _clean_text(res.get("capability_summary") or "")
                if cap:
                    facts.append(cap)
                for ab in (res.get("demonstrated_abilities") or [])[:6]:
                    s = ab if isinstance(ab, str) else (ab.get("name") or ab.get("description") or "")
                    s = _clean_text(s)
                    if s and s not in facts:
                        facts.append(s)
                refs = _extract_refs(res) or _extract_refs(r)
            else:
                for ev in (r.get("evidence") or [])[:6]:
                    if isinstance(ev, dict):
                        s = _clean_text(ev.get("summary") or ev.get("fact") or ev.get("lead") or "")
                        if s and s not in facts:
                            facts.append(s)
                refs = _extract_refs(r)

            missing: list[str] = []
            if not facts:
                missing.append("no_canonical_research")
            elif len(facts) < 2:
                missing.append("sparse_ability_evidence")
            if not refs:
                missing.append("no_source_references")
            if not (r.get("canonical_version") or "").strip():
                missing.append("missing_canonical_incarnation")

            records.append(
                {
                    "character_id": cid,
                    "display_name": name,
                    "universe": "naruto",
                    "publication_status": "published",
                    "selected_canonical_incarnation": (r.get("canonical_version") or "").strip(),
                    "available_canonical_research": facts,
                    "source_references": refs,
                    "missing_information": missing,
                    "research_complexity": _classify_complexity(facts, refs, missing),
                    "source_batch": src_name,
                }
            )
    return records


def _build_one_piece_inventory() -> list[dict[str, Any]]:
    op_audit_rows = _git_json(OP_AUDIT_COMMIT, "data/audit/one_piece_audited_candidate_dataset.json")["evaluations"]
    op_research: dict[str, dict[str, Any]] = {}
    for b in ("001", "002", "003"):
        for c in _git_json(OP_RESEARCH_COMMIT, f"data/one_piece_batch_{b}_research.json").get("candidates", []):
            op_research[c["candidate_id"]] = c

    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for r in op_audit_rows:
        cid = r["character_id"]
        if cid in seen:
            continue
        seen.add(cid)
        res = op_research.get(cid, {})
        facts: list[str] = []
        cap = _clean_text(res.get("capability_summary") or "")
        if cap:
            facts.append(cap)
        for ab in (res.get("demonstrated_abilities") or [])[:6]:
            s = ab if isinstance(ab, str) else (ab.get("name") or ab.get("description") or "")
            s = _clean_text(s)
            if s and s not in facts:
                facts.append(s)
        if not facts:
            for ev in (r.get("evidence") or [])[:6]:
                if isinstance(ev, dict):
                    s = _clean_text(ev.get("summary") or ev.get("fact") or ev.get("lead") or "")
                    if s and s not in facts:
                        facts.append(s)
        refs = _extract_refs(res) or _extract_refs(r)

        missing: list[str] = []
        if not facts:
            missing.append("no_canonical_research")
        elif len(facts) < 2:
            missing.append("sparse_ability_evidence")
        if not refs:
            missing.append("no_source_references")
        incarnation = (r.get("canonical_version") or res.get("canonical_version") or "").strip()
        if not incarnation:
            missing.append("missing_canonical_incarnation")

        records.append(
            {
                "character_id": cid,
                "display_name": r.get("name", cid),
                "universe": "one_piece",
                "publication_status": "unpublished_audited",
                "selected_canonical_incarnation": incarnation,
                "available_canonical_research": facts,
                "source_references": refs,
                "missing_information": missing,
                "research_complexity": _classify_complexity(facts, refs, missing),
                "source_batch": "one_piece_audited",
            }
        )
    return records


def _distribute_balanced_batches(
    records: list[dict[str, Any]],
    *,
    prefix: str,
    target_size: int = 26,
) -> list[dict[str, Any]]:
    num_batches = max(1, round(len(records) / target_size))
    # Sort by complexity (high -> medium -> low) then display_name, then deal round-robin
    order_rank = {"high": 0, "medium": 1, "low": 2}
    ordered = sorted(
        records,
        key=lambda x: (order_rank.get(x["research_complexity"], 9), x["display_name"].casefold()),
    )
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(num_batches)]
    for idx, rec in enumerate(ordered):
        buckets[idx % num_batches].append(rec)

    batches: list[dict[str, Any]] = []
    for b_idx, items in enumerate(buckets, start=1):
        items_sorted = sorted(items, key=lambda x: x["display_name"].casefold())
        batch_id = f"{prefix}-desc-batch-{b_idx:03d}"
        comp_counts = dict(Counter(x["research_complexity"] for x in items_sorted))
        batches.append(
            {
                "batch_id": batch_id,
                "universe": items_sorted[0]["universe"],
                "publication_status": items_sorted[0]["publication_status"],
                "character_count": len(items_sorted),
                "complexity_breakdown": comp_counts,
                "authoring_rules": {
                    "word_count_target": "15-30 words",
                    "style": "style_1_direct_capability",
                    "forbidden": [
                        "biographies",
                        "era_summaries",
                        "numerical_ratings",
                        "recommended_roles",
                        "hype_adjectives",
                        "unverified_claims",
                    ],
                },
                "output_schema": {
                    "batch_id": batch_id,
                    "universe": items_sorted[0]["universe"],
                    "style": "style_1_direct_capability",
                    "submissions": [
                        {
                            "character_id": "string",
                            "character_name": "string",
                            "proposed_description": "string (15-30 words)",
                            "supporting_references": ["string"],
                            "verification_notes": "string",
                            "unresolved_claims": ["string"],
                        }
                    ],
                },
                "characters": items_sorted,
            }
        )
    return batches


def main() -> None:
    naruto = _build_naruto_inventory()
    one_piece = _build_one_piece_inventory()

    n_batches = _distribute_balanced_batches(naruto, prefix="naruto", target_size=26)
    op_batches = _distribute_balanced_batches(one_piece, prefix="one_piece", target_size=26)
    all_batches = n_batches + op_batches

    # Strict zero-duplicate & zero-missing assertions
    n_ids = [c["character_id"] for b in n_batches for c in b["characters"]]
    op_ids = [c["character_id"] for b in op_batches for c in b["characters"]]
    assert len(n_ids) == len(set(n_ids)) == len(naruto), "Naruto batch mismatch!"
    assert len(op_ids) == len(set(op_ids)) == len(one_piece), "One Piece batch mismatch!"

    batches_dir = REPO_ROOT / "data" / "authoring" / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    for old in batches_dir.glob("*.json"):
        old.unlink()

    manifest_batches: list[dict[str, Any]] = []
    for b in all_batches:
        b_path = batches_dir / f"{b['batch_id']}.json"
        b_path.write_text(json.dumps(b, indent=2, ensure_ascii=False), encoding="utf-8")
        manifest_batches.append(
            {
                "batch_id": b["batch_id"],
                "universe": b["universe"],
                "publication_status": b["publication_status"],
                "character_count": b["character_count"],
                "complexity_breakdown": b["complexity_breakdown"],
                "file": f"data/authoring/batches/{b['batch_id']}.json",
                "character_ids": [c["character_id"] for c in b["characters"]],
            }
        )

    manifest = {
        "schema_version": 1,
        "naruto_total": len(naruto),
        "naruto_batch_count": len(n_batches),
        "one_piece_audited_total": len(one_piece),
        "one_piece_batch_count": len(op_batches),
        "total_characters": len(naruto) + len(one_piece),
        "total_batches": len(all_batches),
        "batches": manifest_batches,
    }
    manifest_path = REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    # Bundle everything into one ZIP
    zip_path = REPO_ROOT / "data" / "authoring" / "kayi_arena_character_description_authoring_kit.zip"
    doc_files = [
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_STYLE_GUIDE.md",
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_STYLE_COMPARISON.md",
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json",
        REPO_ROOT / "docs" / "CLAUDE_CHARACTER_AUTHORING_PROMPT.md",
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_VERIFICATION_GUIDE.md",
    ]
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for df in doc_files:
            if df.exists():
                zf.write(df, arcname=df.name)
        for bf in sorted(batches_dir.glob("*.json")):
            zf.write(bf, arcname=f"batches/{bf.name}")

    print(
        f"Generated {len(n_batches)} Naruto batches ({len(naruto)} chars) and "
        f"{len(op_batches)} One Piece batches ({len(one_piece)} chars). "
        f"ZIP: {zip_path}"
    )


if __name__ == "__main__":
    main()
