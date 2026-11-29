"""Reusable Canonical Content Preparation Pipeline (Phase C).

Generates candidate public character info (concise draft_description, archive
overview, demonstrated abilities, canonical_version_label, affiliation, and
breakdown_context) for Naruto and audited One Piece characters separately.

Never derives text from Power/Fit, never copies Role Fit tags, and never
auto-upgrades verification_status to verified.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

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
        text = text.get("overview") or text.get("summary") or " ".join(str(v) for v in text.values() if isinstance(v, str))
    elif isinstance(text, list):
        text = " ".join(str(x) for x in text if x)
    cleaned = _EVAL_TAG_STRIP.sub("", str(text or "")).strip()
    return " ".join(cleaned.split())


def main() -> None:
    # 1. Naruto Sources
    n60 = json.loads((REPO_ROOT / "data" / "naruto_evaluated_60_dataset.json").read_text(encoding="utf-8"))["characters"]
    n148 = json.loads((REPO_ROOT / "data" / "naruto_expansion_003_004_evaluated_dataset.json").read_text(encoding="utf-8"))["characters"]
    n52 = json.loads((REPO_ROOT / "data" / "naruto_batch_005_audited_evaluations.json").read_text(encoding="utf-8"))["evaluations"]
    n5_res = {
        c["name"]: c
        for c in json.loads((REPO_ROOT / "data" / "naruto_batch_005_research.json").read_text(encoding="utf-8")).get("candidates", [])
    }

    naruto_candidates: list[dict[str, Any]] = []
    seen_naruto: set[str] = set()
    for src_name, rows in (("initial_60", n60), ("exp_003_004", n148), ("batch_005", n52)):
        for r in rows:
            cid = r["character_id"]
            if cid in seen_naruto or r.get("status") == "held" or r.get("evaluation_status") == "held":
                continue
            seen_naruto.add(cid)
            res = n5_res.get(r.get("name", ""))
            abilities: list[str] = []
            overview = ""
            affiliation = ""
            if res:
                overview = _clean_text(res.get("capability_summary") or "")
                affiliation = ", ".join(res.get("affiliation") or []) if isinstance(res.get("affiliation"), list) else str(res.get("affiliation") or "")
                for ab in (res.get("demonstrated_abilities") or [])[:5]:
                    s = ab if isinstance(ab, str) else (ab.get("name") or ab.get("description") or "")
                    s = _clean_text(s)
                    if s:
                        abilities.append(s[:120])
            else:
                for ev in (r.get("evidence") or [])[:4]:
                    if isinstance(ev, dict):
                        s = _clean_text(ev.get("summary") or ev.get("fact") or ev.get("lead") or "")
                        if s:
                            abilities.append(s[:120])
                overview = abilities[0] if abilities else ""

            has_reusable = bool(overview or abilities)
            naruto_candidates.append(
                {
                    "character_id": cid,
                    "universe_id": "naruto",
                    "name": r.get("name", cid),
                    "canonical_version_label": r.get("canonical_version") or "",
                    "draft_description": overview[:220] if overview else "",
                    "overview": overview,
                    "abilities": abilities,
                    "affiliation": affiliation,
                    "breakdown_context": overview[:180] if overview else "",
                    "source_batch": src_name,
                    "has_reusable_content": has_reusable,
                    "needs_additional_research": not has_reusable,
                    "verification_status": "unverified",
                    "approved": False,
                }
            )

    # 2. One Piece Audited (178) — kept strictly separate!
    op_aud = _git_json(OP_AUDIT_COMMIT, "data/audit/one_piece_audited_candidate_dataset.json")["evaluations"]
    op_res: dict[str, dict[str, Any]] = {}
    for b in ("001", "002", "003"):
        for c in _git_json(OP_RESEARCH_COMMIT, f"data/one_piece_batch_{b}_research.json").get("candidates", []):
            op_res[c["candidate_id"]] = c

    op_candidates: list[dict[str, Any]] = []
    for r in op_aud:
        cid = r["character_id"]
        res = op_res.get(cid, {})
        overview = _clean_text(res.get("capability_summary") or "")
        abilities = [
            _clean_text(ab if isinstance(ab, str) else (ab.get("name") or ab.get("description") or ""))[:120]
            for ab in (res.get("demonstrated_abilities") or [])[:5]
        ]
        abilities = [a for a in abilities if a]
        aff = res.get("faction") or ""
        op_candidates.append(
            {
                "character_id": cid,
                "universe_id": "one_piece",
                "name": r.get("name", cid),
                "canonical_version_label": res.get("canonical_version") or r.get("canonical_version") or "",
                "draft_description": overview[:220] if overview else "",
                "overview": overview,
                "abilities": abilities,
                "affiliation": aff if isinstance(aff, str) else ", ".join(aff),
                "breakdown_context": overview[:180] if overview else "",
                "source_batch": "one_piece_audited_178",
                "has_reusable_content": bool(overview or abilities),
                "needs_additional_research": not bool(overview or abilities),
                "verification_status": "unverified",
                "approved": False,
            }
        )

    out_dir = REPO_ROOT / "data" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "naruto_count": len(naruto_candidates),
        "naruto_reusable_count": sum(1 for c in naruto_candidates if c["has_reusable_content"]),
        "naruto_needs_research_count": sum(1 for c in naruto_candidates if c["needs_additional_research"]),
        "one_piece_audited_count": len(op_candidates),
        "one_piece_reusable_count": sum(1 for c in op_candidates if c["has_reusable_content"]),
        "one_piece_needs_research_count": sum(1 for c in op_candidates if c["needs_additional_research"]),
        "naruto_candidates": naruto_candidates,
        "one_piece_candidates": op_candidates,
    }
    out_path = out_dir / "public_character_info_candidates.json"
    out_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(
        f"Prepared {payload['naruto_count']} Naruto ({payload['naruto_reusable_count']} reusable, {payload['naruto_needs_research_count']} need research) "
        f"and {payload['one_piece_audited_count']} One Piece ({payload['one_piece_reusable_count']} reusable)"
    )


if __name__ == "__main__":
    main()
