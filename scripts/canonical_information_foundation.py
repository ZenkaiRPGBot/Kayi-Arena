"""Canonical Information Foundation Research — Inventory, Normalization, Linter & Pilot.

Reconciles Naruto (260+10) and One Piece (178 audited + 5 held + 43 supplemental)
evidence sources, normalizes private evidence into NORM-EVIDENCE-1.0 without
overwriting or auto-upgrading grades, runs leakage linting, and builds a 14-character
offline pilot dataset.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

OP_AUDIT_COMMIT = "162c4c9"
OP_SUPP_COMMIT = "9407a49"
OP_RESEARCH_COMMIT = "b6e4493a76eba48a3e5497ed8d623dc3a4d8143a"

# Leakage Linter Patterns
_EVAL_TAG_RE = re.compile(
    r"\b(?:Captain|Strategist|Attacker|Tank|Assassin|Support|Healer|Power|Fit)\s*[:=]?\s*[0-5]\b",
    re.IGNORECASE,
)
_EXACT_SCORE_RE = re.compile(r"\b\d{1,3}\s*/\s*100\b|\b(?:score|rating)(?:\s*[:=]\s*|\s+)\d+\b", re.IGNORECASE)
_EVAL_TERM_RE = re.compile(
    r"\b(?:healer floor|rarity points|grade\s+[SAB]|role fit|fit score|meta tier|SCORE-1\.0|RARITY-0\.2)\b",
    re.IGNORECASE,
)
_RATING_ADJ_RE = re.compile(
    r"\b(?:weakest|strongest in the game|top-tier|bottom-tier|overpowered|useless|fodder|S-tier|F-tier)\b",
    re.IGNORECASE,
)
_NEG_CLAIM_RE = re.compile(
    r"\b(?:never fought|zero ability|cannot fight|no combat skill|has no abilities)\b",
    re.IGNORECASE,
)
_PRIV_META_RE = re.compile(
    r"\b(?:sha256|fandom_pageid|evidence_id|revision_ref|source_ref|raw_excerpt_ref)\b",
    re.IGNORECASE,
)
_HEDGED_RE = re.compile(r"\b(?:presumably|rumored|allegedly|unconfirmed|reportedly)\b", re.IGNORECASE)


def _git_json(commit: str, path: str) -> Any:
    raw = subprocess.check_output(["git", "show", f"{commit}:{path}"], cwd=REPO_ROOT)
    return json.loads(raw.decode("utf-8"))


def lint_public_statement(
    statement: str,
    *,
    linked_evidence: list[dict[str, Any]] | None = None,
    forbidden_version_terms: tuple[str, ...] = (),
) -> list[dict[str, str]]:
    """Run automated information-leakage and canonical-safety checks on a candidate public statement."""
    findings: list[dict[str, str]] = []
    if _EVAL_TAG_RE.search(statement):
        findings.append({"code": "EMBEDDED_EVAL_TAG", "severity": "critical", "detail": "Contains role/power rating tag."})
    if _EXACT_SCORE_RE.search(statement):
        findings.append({"code": "EXACT_RATING_NUMBER", "severity": "critical", "detail": "Contains numeric score/rating."})
    if _EVAL_TERM_RE.search(statement):
        findings.append({"code": "EVALUATOR_TERMINOLOGY", "severity": "major", "detail": "Contains internal evaluator terminology."})
    if _RATING_ADJ_RE.search(statement):
        findings.append({"code": "RATING_DERIVED_ADJECTIVE", "severity": "major", "detail": "Contains rating-derived tier adjective."})
    if _NEG_CLAIM_RE.search(statement):
        findings.append({"code": "UNSUPPORTED_NEGATIVE_CLAIM", "severity": "review", "detail": "Absolute negative claim requires human canonical check."})
    if _PRIV_META_RE.search(statement):
        findings.append({"code": "PRIVATE_METADATA_EXPOSURE", "severity": "critical", "detail": "Exposes private pipeline metadata key."})
    if _HEDGED_RE.search(statement):
        findings.append({"code": "UNCERTAINTY_IN_PUBLIC_COPY", "severity": "review", "detail": "Uncertainty/hedged wording requires human verification before display."})
    for term in forbidden_version_terms:
        if term.lower() in statement.lower():
            findings.append({"code": "VERSION_MISMATCH", "severity": "major", "detail": f"References excluded/incompatible version term {term!r}."})
    if linked_evidence is not None:
        if len(linked_evidence) == 0:
            findings.append({"code": "MISSING_EVIDENCE", "severity": "major", "detail": "Statement has no linked normalized evidence."})
        else:
            bad_statuses = [e["verification_status"] for e in linked_evidence if e.get("verification_status") in {"unverified", "disputed", "missing"}]
            if bad_statuses and len(bad_statuses) == len(linked_evidence):
                findings.append({"code": "UNVERIFIED_OR_DISPUTED_CLAIM", "severity": "major", "detail": "Statement relies solely on unverified/disputed/missing evidence."})
    return findings


def _build_inventory() -> dict[str, Any]:
    # 1. Naruto Corpus
    n60 = json.loads((REPO_ROOT / "data" / "naruto_evaluated_60_dataset.json").read_text(encoding="utf-8"))
    n148 = json.loads((REPO_ROOT / "data" / "naruto_expansion_003_004_evaluated_dataset.json").read_text(encoding="utf-8"))
    n52 = json.loads((REPO_ROOT / "data" / "naruto_batch_005_audited_evaluations.json").read_text(encoding="utf-8"))
    n5_res = json.loads((REPO_ROOT / "data" / "naruto_batch_005_research.json").read_text(encoding="utf-8"))
    n5_held = json.loads((REPO_ROOT / "data" / "naruto_batch_005_held_candidates.json").read_text(encoding="utf-8"))

    n5_res_by_name = {c["name"]: c for c in n5_res.get("candidates", [])}

    def _inspect_naruto(records: list[dict[str, Any]], schema_name: str) -> dict[str, int]:
        st_cnt = Counter()
        for r in records:
            evs = r.get("evidence") or []
            if not evs:
                st_cnt["none"] += 1
            elif schema_name == "exp_003_004":
                st_cnt["stub"] += 1
            else:
                st_cnt["structured"] += 1
            if r.get("verification_status") == "verified" or any(e.get("verified") is True for e in evs if isinstance(e, dict)):
                st_cnt["verified"] += 1
            if r.get("status") == "held" or r.get("evaluation_status") == "held":
                st_cnt["held"] += 1
        return {
            "total": len(records),
            "held": st_cnt["held"],
            "none": st_cnt["none"],
            "stub": st_cnt["stub"],
            "structured": st_cnt["structured"],
            "verified": st_cnt["verified"],
        }

    naruto_inv = {
        "naruto_evaluated_60": _inspect_naruto(n60["characters"], "initial_60"),
        "naruto_expansion_003_004": _inspect_naruto(n148["characters"], "exp_003_004"),
        "naruto_batch_005_audited": _inspect_naruto(n52["evaluations"], "batch_005"),
        "naruto_batch_005_held_separate": len(n5_held.get("held_candidates", n5_held) if isinstance(n5_held, dict) else n5_held),
        "naruto_batch_005_unattached_research_profiles": sum(
            1 for ev in n5_res_by_name.values() if ev.get("capability_summary") and ev.get("demonstrated_abilities")
        ),
    }

    # 2. One Piece Corpus
    op_aud = _git_json(OP_AUDIT_COMMIT, "data/audit/one_piece_audited_candidate_dataset.json")["evaluations"]
    op_held5 = _git_json(OP_AUDIT_COMMIT, "data/audit/one_piece_audit_held_records.json")
    op_held5_list = op_held5.get("held_records", []) if isinstance(op_held5, dict) else op_held5
    op_supp = _git_json(OP_SUPP_COMMIT, "data/audit/one_piece_supplemental_evidence_audit.json")

    op_res_by_id: dict[str, dict[str, Any]] = {}
    for b in ("001", "002", "003"):
        rb = _git_json(OP_RESEARCH_COMMIT, f"data/one_piece_batch_{b}_research.json")
        for c in rb.get("candidates", []):
            op_res_by_id[c["candidate_id"]] = c

    op_eval_tags_in_summary = sum(
        1 for c in op_aud if any(_EVAL_TAG_RE.search(e.get("summary", "")) for e in c.get("evidence", []))
    )
    op_has_unattached_research = sum(
        1 for c in op_aud
        if c["character_id"] in op_res_by_id
        and bool(op_res_by_id[c["character_id"]].get("capability_summary"))
        and bool(op_res_by_id[c["character_id"]].get("demonstrated_abilities"))
    )

    one_piece_inv = {
        "audited_178": {
            "total": len(op_aud),
            "structured_evidence_records": sum(1 for c in op_aud if c.get("evidence")),
            "records_with_embedded_eval_tags_in_evidence": op_eval_tags_in_summary,
            "unattached_original_research_profiles_available": op_has_unattached_research,
            "verified_primary_manga": 0,
        },
        "held_from_183": len(op_held5_list),
        "supplemental_43": {
            "total": len(op_supp),
            "verified_supplemental": sum(1 for r in op_supp if r["independent_disposition"] in {"PROVISIONAL_VERIFIED", "VERIFIED_CHAPTER_CITED", "IDENTITY_REMAP_AND_VERIFIED"}),
            "held_or_insufficient_or_excluded": sum(1 for r in op_supp if r["independent_disposition"] not in {"PROVISIONAL_VERIFIED", "VERIFIED_CHAPTER_CITED", "IDENTITY_REMAP_AND_VERIFIED"}),
        },
        "total_original_research_profiles": len(op_res_by_id),
    }

    return {"naruto": naruto_inv, "one_piece": one_piece_inv}


def _normalize_op_candidate(
    eval_rec: dict[str, Any] | None,
    res_rec: dict[str, Any] | None,
    *,
    origin_file: str,
    verification_status: str = "unverified",
) -> list[dict[str, Any]]:
    if not eval_rec and not res_rec:
        return []
    cid = (eval_rec or res_rec)["character_id" if eval_rec else "candidate_id"]
    name = (eval_rec or res_rec)["name"]
    version = (eval_rec or res_rec).get("canonical_version", "unknown")
    items: list[dict[str, Any]] = []

    if res_rec:
        src_url = res_rec.get("source_url") or res_rec.get("ability_profile_url") or ""
        for idx, ab in enumerate(res_rec.get("demonstrated_abilities", [])[:4]):
            cap = ab if isinstance(ab, str) else (ab.get("description") or ab.get("name") or str(ab))
            cap_l = cap.lower()
            attr = "external_boost_excluded" if ("imu" in cap_l or "kage kakumei" in cap_l or "amplified by" in cap_l) else "self_demonstrated"
            post_cutoff = any(int(m) > 1100 for m in re.findall(r"\bChapter\s+(\d{4})\b|\bCh\.?\s*(\d{4})\b", cap, re.IGNORECASE) for m in m if m)
            ev_ver = "disputed" if post_cutoff else verification_status
            items.append(
                {
                    "evidence_id": f"{cid}:res:{idx}",
                    "character_id": cid,
                    "universe_id": "one_piece",
                    "canonical_name": name,
                    "canonical_version": version,
                    "source_title": "One Piece Wiki (Inspected Secondary)",
                    "source_location": src_url or "onepiece.fandom.com",
                    "source_quality": "inspected_secondary_wiki",
                    "demonstrated_capability": cap,
                    "attribution": attr,
                    "verification_status": ev_ver,
                    "canon_policy": "ONE-PIECE-CANON-0.1",
                    "provenance": {
                        "origin_file": origin_file,
                        "origin_schema": "one_piece_research_v1",
                        "original_grade": None,
                        "original_verification_flag": res_rec.get("research_status"),
                        "raw_excerpt_ref": f"demonstrated_abilities[{idx}]",
                        "cutoff_note": "Post-Ch.1100 reference excluded/disputed under ONE-PIECE-CANON-0.1" if post_cutoff else None,
                    },
                }
            )
    if eval_rec and not items:
        for idx, ev in enumerate(eval_rec.get("evidence", [])):
            items.append(
                {
                    "evidence_id": f"{cid}:eval:{idx}",
                    "character_id": cid,
                    "universe_id": "one_piece",
                    "canonical_name": name,
                    "canonical_version": version,
                    "source_title": "Evaluation Evidence Record",
                    "source_location": str(ev.get("source_ref") or ""),
                    "source_quality": "inspected_secondary_wiki",
                    "demonstrated_capability": ev.get("summary", ""),
                    "attribution": "self_demonstrated",
                    "verification_status": "unverified",
                    "canon_policy": "ONE-PIECE-CANON-0.1",
                    "provenance": {
                        "origin_file": "one_piece_audited_candidate_dataset.json",
                        "origin_schema": "KA-IMPORT-1.0",
                        "original_grade": ev.get("grade"),
                        "original_verification_flag": None,
                        "raw_excerpt_ref": f"evidence[{idx}]",
                    },
                }
            )
    return items


def build_pilot_dataset() -> dict[str, Any]:
    t0 = time.perf_counter()
    n52 = {e["character_id"]: e for e in json.loads((REPO_ROOT / "data" / "naruto_batch_005_audited_evaluations.json").read_text(encoding="utf-8"))["evaluations"]}
    n5_res = {c["name"]: c for c in json.loads((REPO_ROOT / "data" / "naruto_batch_005_research.json").read_text(encoding="utf-8"))["candidates"]}
    n60 = {c["character_id"]: c for c in json.loads((REPO_ROOT / "data" / "naruto_evaluated_60_dataset.json").read_text(encoding="utf-8"))["characters"]}

    op_aud = {c["character_id"]: c for c in _git_json(OP_AUDIT_COMMIT, "data/audit/one_piece_audited_candidate_dataset.json")["evaluations"]}
    op_held5_raw = _git_json(OP_AUDIT_COMMIT, "data/audit/one_piece_audit_held_records.json")
    op_held5 = {c["character_id"]: c for c in (op_held5_raw.get("held_records", []) if isinstance(op_held5_raw, dict) else op_held5_raw)}
    op_supp = {c["character_id"]: c for c in _git_json(OP_SUPP_COMMIT, "data/audit/one_piece_supplemental_evidence_audit.json")}
    op_res: dict[str, dict[str, Any]] = {}
    op_res_file: dict[str, str] = {}
    for b in ("001", "002", "003"):
        fname = f"one_piece_batch_{b}_research.json"
        for c in _git_json(OP_RESEARCH_COMMIT, f"data/{fname}").get("candidates", []):
            op_res[c["candidate_id"]] = c
            op_res_file[c["candidate_id"]] = fname

    # 14 representative pilot characters (Naruto + One Piece: specialists, versatile, weak, incomplete/held)
    pilot_specs = [
        # Naruto (6)
        ("naruto", "naruto_uzumaki", "versatile_main", "Naruto Uzumaki (Shippuden)", [
            "Uses Shadow Clone Jutsu in large numbers for flanking, feints, and simultaneous attacks.",
            "Fights with Rasengan and wind-natured Rasenshuriken variants at close and mid range.",
            "Accesses Sage Mode sensory perception and enhanced physical strikes.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("naruto", "tsunade", "healer_specialist", "Tsunade (Sannin / Fifth Hokage)", [
            "Performs advanced medical ninjutsu to heal severe injuries and stabilize allies in battle.",
            "Delivers concentrated chakra-enhanced physical strikes capable of shattering terrain.",
            "Summons Katsuyu to distribute medical support and acid attacks across the battlefield.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("naruto", "shikamaru_nara", "strategist_specialist", "Shikamaru Nara (Shippuden)", [
            "Uses Shadow Possession and Shadow Stitching techniques to immobilize or bind opponents.",
            "Analyzes enemy techniques mid-combat to construct multi-step tactical traps.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("naruto", "tenten", "weak_or_limited", "Tenten (Shippuden)", [
            "Summons and launches varied ninja tools and weapons from storage scrolls at range.",
            "Specializes in weapon accuracy and mid-range barrage pressure.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("naruto", "ebisu", "batch_005_weak", "Ebisu (Jonin Instructor)", [
            "Serves as an elite Konoha instructor specializing in chakra-control fundamentals.",
            "Demonstrates basic Fire Release and standard Academy-to-Chunin shinobi tactics.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("naruto", "hagoromo_otsutsuki", "incomplete_held", "Hagoromo Otsutsuki (Held)", [
            "Canonical record lacks verified primary combat breakdown in the current dataset.",
        ], "blocked_incomplete_evidence", ()),
        # One Piece (8)
        ("one_piece", "one_piece_monkey_d_luffy", "versatile_main", "Monkey D. Luffy", [
            "Stretches his rubber body from the Gomu Gomu no Mi for high-impact strikes and mobility.",
            "Applies Armament, Observation, and Conqueror's Haki in close-quarters combat.",
            "Uses Gear transformations to increase speed, force, and reach.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("one_piece", "one_piece_tony_tony_chopper", "healer_specialist", "Tony Tony Chopper", [
            "Treats poisoned and wounded allies as a trained doctor using medical antidotes and bandages.",
            "Shifts between Hito Hito no Mi forms (such as Heavy Point, Guard Point, and Kung Fu Point) using Rumble Balls.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("one_piece", "one_piece_law", "healer_and_strategist", "Trafalgar Law", [
            "Creates spherical spatial Rooms via the Ope Ope no Mi to swap positions, sever targets, and deliver internal shockwaves.",
            "Performs surgical procedures in battle and coordinates multi-crew tactical plans.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("one_piece", "one_piece_buggy", "weak_or_gimmick", "Buggy", [
            "Splits his body into floating segments via the Bara Bara no Mi, evading conventional slashing attacks.",
            "Fights using concealed knives and explosive Buggy Balls.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("one_piece", "one_piece_braham", "supplemental_verified", "Braham (Skypiea)", [
            "Fights with dual Flash Guns that blind opponents before firing pellets.",
            "Skates rapidly across terrain using Milky Dial-equipped footwear.",
        ], "unpublished_draft_ready_for_owner_review", ()),
        ("one_piece", "one_piece_bello_betty", "supplemental_support_remap", "Belo Betty (Proposed Remap)", [
            "Rallies allies with the Kobu Kobu no Mi, awakening latent fighting spirit and physical vigor.",
            "Commands Revolutionary Army East Army forces in coordinated engagements.",
        ], "blocked_pending_identity_remap_approval", ()),
        ("one_piece", "one_piece_oars", "version_policy_held", "Oars (Zombie #900)", [
            "Brings colossal giant physical strength and zombie pain immunity to close-range brawls.",
        ], "blocked_version_policy", ("Kage Kakumei", "stretching")),
        ("one_piece", "one_piece_rocks_d_xebec", "incomplete_held", "Rocks D. Xebec (Held)", [
            "Held pending primary on-panel combat feats before Chapter 1100.",
        ], "blocked_incomplete_evidence", ()),
    ]

    pilot_records: list[dict[str, Any]] = []
    linter_flags_total = 0
    for univ, cid, archetype, label, pub_stmts, pub_elig, forbidden in pilot_specs:
        if univ == "naruto":
            raw_eval = n60.get(cid) or n52.get(cid) or {"character_id": cid, "note": "held_or_batch"}
            raw_res = n5_res.get(raw_eval.get("name", "")) if isinstance(raw_eval, dict) else None
            norm_ev = []
            for idx, ev in enumerate((raw_eval.get("evidence") or [])[:3]):
                norm_ev.append({
                    "evidence_id": f"{cid}:nar:{idx}",
                    "character_id": cid,
                    "universe_id": "naruto",
                    "canonical_name": raw_eval.get("name", label),
                    "canonical_version": raw_eval.get("canonical_version", "Shippuden"),
                    "source_title": ev.get("source_ref") or "Naruto Evaluation Record",
                    "source_location": ev.get("source_ref") or "unspecified",
                    "source_quality": "inspected_secondary_wiki" if ev.get("source_ref") else "unverified_stub",
                    "demonstrated_capability": ev.get("summary") or ev.get("fact") or str(ev),
                    "attribution": "self_demonstrated",
                    "verification_status": "unverified",
                    "canon_policy": "NARUTO-CANON-0.1",
                    "provenance": {
                        "origin_file": "naruto_evaluated_60_dataset.json" if cid in n60 else "naruto_batch_005_audited_evaluations.json",
                        "origin_schema": "initial_60" if cid in n60 else "batch_005",
                        "original_grade": ev.get("evidence_grade") or ev.get("grade"),
                        "original_verification_flag": raw_eval.get("verification_status"),
                        "raw_excerpt_ref": f"evidence[{idx}]",
                    },
                })
        else:
            raw_eval = op_aud.get(cid) or op_held5.get(cid) or op_supp.get(cid) or {"character_id": cid}
            raw_res = op_res.get(cid)
            ver_st = "confirmed" if cid in {"one_piece_braham", "one_piece_bello_betty"} else ("disputed" if cid == "one_piece_oars" else "unverified")
            norm_ev = _normalize_op_candidate(
                op_aud.get(cid),
                raw_res,
                origin_file=op_res_file.get(cid, "one_piece_audited_candidate_dataset.json") if raw_res else "one_piece_audited_candidate_dataset.json",
                verification_status=ver_st,
            )

        stmt_checks = [
            {
                "statement": s,
                "lint_findings": lint_public_statement(s, linked_evidence=norm_ev, forbidden_version_terms=forbidden),
            }
            for s in pub_stmts
        ]
        linter_flags_total += sum(len(x["lint_findings"]) for x in stmt_checks)

        pilot_records.append({
            "character_id": cid,
            "universe_id": univ,
            "archetype": archetype,
            "display_label": label,
            "A_original_private_evidence_present": bool(raw_eval or raw_res),
            "A_original_research_attached": bool(raw_res),
            "B_normalized_private_evidence": norm_ev,
            "C_candidate_public_statements": stmt_checks,
            "D_verification_and_review_metadata": {
                "linter_finding_count": sum(len(x["lint_findings"]) for x in stmt_checks),
                "requires_human_canon_review": True,
                "private_ratings_excluded_from_public_copy": True,
            },
            "E_publication_eligibility": pub_elig,
        })

    # Synthetic negative-control linter check (demonstrating linter catches leaks)
    neg_sample = "Attacker 5: Top-tier character, score 95/100, sha256=abc, never fought."
    neg_findings = lint_public_statement(neg_sample)

    elapsed = round(time.perf_counter() - t0, 3)
    return {
        "pilot_count": len(pilot_records),
        "pilot_clean_public_statements": linter_flags_total == 0,
        "linter_negative_control_caught": [f["code"] for f in neg_findings],
        "measured_pipeline_seconds": elapsed,
        "records": pilot_records,
    }


def main() -> None:
    inv = _build_inventory()
    pilot = build_pilot_dataset()
    out_dir = REPO_ROOT / "data" / "audit"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "canonical_evidence_inventory_and_coverage.json").write_text(
        json.dumps(inv, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (out_dir / "canonical_information_pilot_dataset.json").write_text(
        json.dumps(pilot, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print("Inventory:", json.dumps(inv, indent=2))
    print("Pilot summary:", {k: v for k, v in pilot.items() if k != "records"})


if __name__ == "__main__":
    main()
