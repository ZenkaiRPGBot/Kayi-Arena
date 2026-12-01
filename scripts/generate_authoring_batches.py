"""Generate clean, rating-free character inventories, balanced authoring batches, manifest, and ZIP bundle."""

from __future__ import annotations

import json
import re
import subprocess
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
OP_AUDIT_COMMIT = "162c4c9"
OP_RESEARCH_COMMIT = "b6e4493a76eba48a3e5497ed8d623dc3a4d8143a"

_PLACEHOLDER_VERSIONS = {"resolved", "unknown", "default", "n/a", "none", "tbd"}

_EVAL_TAG_STRIP = re.compile(
    r"\b(?:Captain|Strategist|Attacker|Tank|Assassin|Support|Healer|Power|Fit)\s*[:=]?\s*[0-5]\s*[:\-–]?\s*",
    re.IGNORECASE,
)

_EVAL_SENTENCE_RE = re.compile(
    r"(?:"
    r"^\s*unknown\s*:"
    r"|no demonstrated\s+\w+"
    r"|no formal\s+command\s+role"
    r"|power rated from\s+sparse\s+evidence"
    r"|role fit"
    r"|evaluation"
    r"|not\s+quantified\s+on\s+the\s+page"
    r"|only\s+the\s+actual\s+attack\s+and\s+charge\s+count\s+as\s+demonstrated"
    r"|explicitly\s+unknown"
    r"|presumed\s+deceased"
    r"|in\s+the\s+supplied\s+source"
    r"|anime-only\s+expansion"
    r"|war\s+command\s+roles?"
    r"|chief\s+strategist\s+of"
    r")",
    re.IGNORECASE,
)

_CIVILIAN_RE = re.compile(
    r"\b(?:civilian|non-combatant|ramen\s+chef|bridge\s+builder|shopkeeper|villager|elder\s+advisor|no\s+combat)\b",
    re.IGNORECASE,
)


def _git_json(commit: str, path: str) -> Any:
    raw = subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=REPO_ROOT)
    return json.loads(raw.decode("utf-8"))


def _clean_sentence(text: Any) -> str:
    cleaned = _EVAL_TAG_STRIP.sub("", str(text or "")).strip()
    return " ".join(cleaned.split())


def _sanitize_fact_sentences(raw_items: list[str]) -> tuple[list[str], bool]:
    """Filter out evaluation rationale, 'unknown:' boilerplate, and detect truncation."""
    clean: list[str] = []
    seen: set[str] = set()
    has_truncation = False

    for raw in raw_items:
        text = _clean_sentence(raw)
        if not text:
            continue
        # Split on sentence boundaries to drop individual eval/rationale sentences
        parts = re.split(r"(?<=[.!?])\s+", text)
        for part in parts:
            s = part.strip()
            if not s or len(s) < 8:
                continue
            if _EVAL_SENTENCE_RE.search(s):
                continue
            if s.endswith("...") or s.endswith("…"):
                has_truncation = True
            if s not in seen:
                seen.add(s)
                clean.append(s)
    return clean, has_truncation


def _extract_capability_facts(res: dict[str, Any] | None, eval_row: dict[str, Any] | None) -> tuple[list[str], bool]:
    raw_items: list[str] = []
    if res:
        for ab in (res.get("demonstrated_abilities") or [])[:8]:
            if isinstance(ab, str):
                raw_items.append(ab)
            elif isinstance(ab, dict):
                raw_items.append(str(ab.get("description") or ab.get("name") or ""))
        for eq in (res.get("weapons_and_equipment") or [])[:4]:
            if isinstance(eq, str):
                raw_items.append(eq)
            elif isinstance(eq, dict):
                raw_items.append(str(eq.get("description") or eq.get("name") or ""))
        cap = res.get("capability_summary")
        if isinstance(cap, str):
            raw_items.append(cap)
        elif isinstance(cap, dict):
            # Exclude biography, weaknesses, leadership, notes (often contain eval/bio commentary)
            for k in ("overview", "summary", "attack_power", "durability", "speed", "tactical_iq", "stealth", "support", "medical"):
                v = cap.get(k)
                if isinstance(v, str) and v.strip():
                    raw_items.append(v)

    if not raw_items and eval_row:
        for ev in (eval_row.get("evidence") or [])[:8]:
            if isinstance(ev, dict):
                s = ev.get("summary") or ev.get("fact") or ev.get("lead") or ""
                if s:
                    raw_items.append(str(s))

    return _sanitize_fact_sentences(raw_items)


def _extract_refs(res: dict[str, Any] | None, eval_row: dict[str, Any] | None) -> list[str]:
    refs: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        s = " ".join(val.split()).strip()
        if s and s.lower() not in {"unknown", "none", "n/a", "manga"} and s not in seen:
            seen.add(s)
            refs.append(s)

    for obj in (res, eval_row):
        if not obj:
            continue
        for url_key in ("source_url", "ability_profile_url", "fandom_url"):
            u = obj.get(url_key)
            if isinstance(u, str):
                _add(u)
        for key in ("source_references", "sources", "references", "supporting_evidence"):
            val = obj.get(key)
            if isinstance(val, list):
                for item in val:
                    if isinstance(item, str):
                        _add(item)
                    elif isinstance(item, dict):
                        title = str(item.get("source_title") or item.get("source") or item.get("title") or "").strip()
                        loc = str(item.get("source_locator") or item.get("chapter") or item.get("locator") or item.get("ref") or "").strip()
                        url = str(item.get("url") or "").strip()
                        if url:
                            _add(url)
                        elif title and loc:
                            _add(f"{title} — {loc}")
                        elif title or loc:
                            _add(title or loc)
        for ev in obj.get("evidence") or []:
            if isinstance(ev, dict):
                url = str(ev.get("url") or "").strip()
                title = str(ev.get("source_title") or "").strip()
                loc = str(ev.get("source_locator") or ev.get("source_ref") or ev.get("chapter") or ev.get("lead") or "").strip()
                if url:
                    _add(url)
                if title and loc:
                    _add(f"{title} — {loc}")
                elif loc:
                    _add(loc)
    return refs[:12]


def _resolve_incarnation(res: dict[str, Any] | None, eval_row: dict[str, Any] | None) -> tuple[str, list[str]]:
    flags: list[str] = []
    candidates: list[str] = []
    for obj in (res, eval_row):
        if not obj:
            continue
        for key in ("canonical_version", "canonical_incarnation", "era"):
            v = str(obj.get(key) or "").strip()
            if v and v.lower() not in _PLACEHOLDER_VERSIONS and v not in candidates:
                candidates.append(v)

    if not candidates:
        return "", ["missing_canonical_incarnation"]
    chosen = candidates[0]
    if chosen.lower().startswith("uncited ") or "ambiguous" in chosen.lower():
        flags.append("ambiguous_or_uncited_canonical_incarnation")
    return chosen, flags


def _classify_complexity(facts: list[str], refs: list[str], missing: list[str]) -> str:
    if "no_canonical_research" in missing or len(facts) <= 1:
        return "high"
    if missing or len(facts) < 3 or not refs:
        return "medium"
    return "low"


def _build_naruto_inventory() -> dict[str, dict[str, Any]]:
    n60 = json.loads((REPO_ROOT / "data" / "naruto_evaluated_60_dataset.json").read_text(encoding="utf-8"))["characters"]
    n148 = json.loads((REPO_ROOT / "data" / "naruto_expansion_003_004_evaluated_dataset.json").read_text(encoding="utf-8"))["characters"]
    n52 = json.loads((REPO_ROOT / "data" / "naruto_batch_005_audited_evaluations.json").read_text(encoding="utf-8"))["evaluations"]
    n5_res = {
        c["name"]: c
        for c in json.loads((REPO_ROOT / "data" / "naruto_batch_005_research.json").read_text(encoding="utf-8")).get("candidates", [])
    }

    records: dict[str, dict[str, Any]] = {}
    for src_name, rows in (("initial_60", n60), ("exp_003_004", n148), ("batch_005", n52)):
        for r in rows:
            cid = r["character_id"]
            if cid in records or r.get("status") == "held" or r.get("evaluation_status") == "held":
                continue
            name = r.get("name", cid)
            res = n5_res.get(name)
            facts, has_trunc = _extract_capability_facts(res, r)
            refs = _extract_refs(res, r)
            incarnation, inc_flags = _resolve_incarnation(res, r)

            missing: list[str] = []
            if not facts:
                missing.append("no_canonical_research")
            elif len(facts) < 2:
                missing.append("sparse_ability_evidence")
            if has_trunc:
                missing.append("truncated_evidence")
            if not refs:
                missing.append("no_source_references")
            missing.extend(inc_flags)

            profile_text = " ".join([
                str((res or {}).get("classification") or ""),
                str((res or {}).get("rank") or ""),
                " ".join(facts),
            ])
            char_type = "civilian_or_non_combatant" if _CIVILIAN_RE.search(profile_text) else "combatant"

            records[cid] = {
                "character_id": cid,
                "display_name": name,
                "universe": "naruto",
                "publication_status": "published",
                "character_profile_type": char_type,
                "selected_canonical_incarnation": incarnation,
                "available_canonical_research": facts,
                "source_references": refs,
                "missing_information": missing,
                "research_complexity": _classify_complexity(facts, refs, missing),
                "source_batch": src_name,
            }
    return records


def _build_one_piece_inventory() -> dict[str, dict[str, Any]]:
    op_audit_rows = _git_json(OP_AUDIT_COMMIT, "data/audit/one_piece_audited_candidate_dataset.json")["evaluations"]
    op_research: dict[str, dict[str, Any]] = {}
    for b in ("001", "002", "003"):
        for c in _git_json(OP_RESEARCH_COMMIT, f"data/one_piece_batch_{b}_research.json").get("candidates", []):
            op_research[c["candidate_id"]] = c

    records: dict[str, dict[str, Any]] = {}
    for r in op_audit_rows:
        cid = r["character_id"]
        if cid in records:
            continue
        res = op_research.get(cid, {})
        facts, has_trunc = _extract_capability_facts(res, r)
        refs = _extract_refs(res, r)
        incarnation, inc_flags = _resolve_incarnation(res, r)

        missing: list[str] = []
        if not facts:
            missing.append("no_canonical_research")
        elif len(facts) < 2:
            missing.append("sparse_ability_evidence")
        if has_trunc:
            missing.append("truncated_evidence")
        if not refs:
            missing.append("no_source_references")
        missing.extend(inc_flags)

        profile_text = " ".join([str(res.get("faction") or ""), " ".join(facts)])
        char_type = "civilian_or_non_combatant" if _CIVILIAN_RE.search(profile_text) else "combatant"

        records[cid] = {
            "character_id": cid,
            "display_name": r.get("name", cid),
            "universe": "one_piece",
            "publication_status": "unpublished_audited",
            "character_profile_type": char_type,
            "selected_canonical_incarnation": incarnation,
            "available_canonical_research": facts,
            "source_references": refs,
            "missing_information": missing,
            "research_complexity": _classify_complexity(facts, refs, missing),
            "source_batch": "one_piece_audited",
        }
    return records


def _make_batch_payload(batch_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    comp_counts = dict(Counter(x["research_complexity"] for x in items))
    return {
        "batch_id": batch_id,
        "universe": items[0]["universe"],
        "publication_status": items[0]["publication_status"],
        "character_count": len(items),
        "complexity_breakdown": comp_counts,
        "authoring_rules": {
            "word_count_target": "15-30 words",
            "style": "style_1_direct_capability",
            "civilian_non_combatant_rule": "Describe canonical trade, craft, or specialist role honestly without inventing combat moves.",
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
            "universe": items[0]["universe"],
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
        "characters": items,
    }


def main() -> None:
    naruto = _build_naruto_inventory()
    one_piece = _build_one_piece_inventory()
    all_records = {**naruto, **one_piece}

    manifest_path = REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json"
    existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    batches_dir = REPO_ROOT / "data" / "authoring" / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)

    manifest_batches: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for entry in existing_manifest["batches"]:
        batch_id = entry["batch_id"]
        cids = entry["character_ids"]
        items = [all_records[cid] for cid in cids]
        seen_ids.update(cids)
        payload = _make_batch_payload(batch_id, items)
        b_path = batches_dir / f"{batch_id}.json"
        b_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        manifest_batches.append(
            {
                "batch_id": batch_id,
                "universe": payload["universe"],
                "publication_status": payload["publication_status"],
                "character_count": payload["character_count"],
                "complexity_breakdown": payload["complexity_breakdown"],
                "file": f"data/authoring/batches/{batch_id}.json",
                "character_ids": cids,
            }
        )

    assert len(seen_ids) == len(all_records), f"Inventory mismatch: {len(seen_ids)} != {len(all_records)}"

    manifest = {
        "schema_version": 1,
        "naruto_total": len(naruto),
        "naruto_batch_count": sum(1 for b in manifest_batches if b["universe"] == "naruto"),
        "one_piece_audited_total": len(one_piece),
        "one_piece_batch_count": sum(1 for b in manifest_batches if b["universe"] == "one_piece"),
        "total_characters": len(all_records),
        "total_batches": len(manifest_batches),
        "batches": manifest_batches,
    }
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    zip_path = REPO_ROOT / "data" / "authoring" / "kayi_arena_character_description_authoring_kit.zip"
    doc_files = [
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_STYLE_GUIDE.md",
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_STYLE_COMPARISON.md",
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_BATCH_MANIFEST.json",
        REPO_ROOT / "docs" / "CLAUDE_CHARACTER_AUTHORING_PROMPT.md",
        REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_VERIFICATION_GUIDE.md",
        REPO_ROOT / "scripts" / "validate_authoring_submissions.py",
    ]
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for df in doc_files:
            if df.exists():
                zf.write(df, arcname=df.name)
        for bf in sorted(batches_dir.glob("*.json")):
            zf.write(bf, arcname=f"batches/{bf.name}")

    print(
        f"Regenerated {manifest['naruto_batch_count']} Naruto batches ({len(naruto)} chars) and "
        f"{manifest['one_piece_batch_count']} One Piece batches ({len(one_piece)} chars). ZIP: {zip_path}"
    )


if __name__ == "__main__":
    main()
