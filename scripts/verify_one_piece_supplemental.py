"""Independent Research Audit of 43 Previously Unresolved One Piece Candidates."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PKG_DIR = REPO_ROOT / "data" / "audit" / "supplemental_pkg_input"
RESEARCH_COMMIT = "b6e4493a76eba48a3e5497ed8d623dc3a4d8143a"

VERIFIED_UPDATES: dict[str, dict[str, Any]] = {
    "one_piece_braham": {
        "new_disposition": "VERIFIED_CHAPTER_CITED",
        "verified_chapters": ["Ch. 259"],
        "species_fix": "Skypiean (Shandia)",
        "note": "Flash Gun & Milky Dial skates demonstrated vs Zoro in Ch. 259.",
    },
    "one_piece_gan_fall": {
        "new_disposition": "VERIFIED_CHAPTER_CITED",
        "verified_chapters": ["Ch. 248", "Ch. 249", "Ch. 250"],
        "species_fix": "Skypiean",
        "note": "Knight of the Sky aerial lance/Pierre rescue & Shura battle in Ch. 248-250.",
    },
    "one_piece_spandam": {
        "new_disposition": "VERIFIED_CHAPTER_CITED",
        "verified_chapters": ["Ch. 355", "Ch. 365", "Ch. 375"],
        "note": "Debut conflict resolved: Ch. 355 is Spandam's debut; Ch. 365 is Funkfreed's debut.",
    },
    "one_piece_bello_betty": {
        "new_disposition": "IDENTITY_REMAP_AND_VERIFIED",
        "verified_chapters": ["Ch. 904"],
        "proposed_id": "one_piece_belo_betty",
        "proposed_name": "Belo Betty",
        "note": "Kobu Kobu no Mi rally & Lulusia victory over Peachbeard Pirates verified in Ch. 904.",
    },
    "one_piece_rakuyo": {
        "new_disposition": "NEEDS_PRIMARY_CHAPTER_CONFIRMATION",
        "verified_chapters": ["Ch. 567"],
        "note": "Ch. 567 spiked snake-chain flail assault on Kizaru is confirmed as 1st ability; held under 2-ability gate until a second chapter-supported substantive ability is verified.",
    },
    "one_piece_charlotte_mont_dor": {
        "new_disposition": "VERIFIED_CHAPTER_CITED",
        "verified_chapters": ["Ch. 846", "Ch. 847", "Ch. 872"],
        "note": "Upgraded: Ch. 846 World of Books & levitation, Ch. 847 Prisoner Library, Ch. 872 post-collapse mobilization.",
    },
    "one_piece_charlotte_streusen": {
        "new_disposition": "IDENTITY_REMAP_AND_VERIFIED",
        "verified_chapters": ["Ch. 872", "Ch. 873"],
        "proposed_id": "one_piece_streusen",
        "proposed_name": "Streusen",
        "note": "Upgraded: Ch. 872 Kuku Kuku no Mi chateau-to-cake rescue & Ch. 873 aftermath; not a Charlotte.",
    },
    "one_piece_oars": {
        "new_disposition": "HELD_VERSION_POLICY_DECISION",
        "verified_chapters": ["Ch. 456", "Ch. 457"],
        "note": "Zombie #900 animated by Luffy's shadow (Ch. 456-457). Moria's Kage Kakumei stretching excluded; requires owner policy decision on shadow-animated corpses.",
    },
    "one_piece_ryuma_disambiguation": {
        "new_disposition": "IDENTITY_REMAP_AND_HELD_VERSION_POLICY",
        "verified_chapters": ["Ch. 450", "Ch. 466", "Ch. 467"],
        "proposed_id": "one_piece_ryuma_zombie",
        "proposed_name": "Ryuma (Zombie)",
        "note": "General Zombie animated by Brook's shadow (Ch. 450, 466-467). Requires owner confirmation on disambiguation remap & zombie version eligibility.",
    },
    "one_piece_toko": {
        "new_disposition": "REMAIN_INSUFFICIENT_CANON",
        "verified_chapters": ["Ch. 927"],
        "note": "Resolved from HELD: Ch. 927 debut as Wano attendant (kamuro); non-combatant child with zero combat/role abilities.",
    },
    "one_piece_lonz": {
        "new_disposition": "REMAIN_INSUFFICIENT_CANON",
        "verified_chapters": ["Marineford"],
        "note": "Downgraded from NEEDS_PRIMARY_CHAPTER_CONFIRMATION: only a single interrupted battle-axe charge on Whitebeard.",
    },
}


def _git_json(path: str) -> Any:
    raw = subprocess.check_output(["git", "show", f"{RESEARCH_COMMIT}:{path}"], cwd=REPO_ROOT)
    return json.loads(raw.decode("utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Independent audit of 43 unresolved One Piece candidates.")
    parser.add_argument(
        "--pkg-dir",
        type=Path,
        default=Path(os.environ.get("ONE_PIECE_SUPPLEMENTAL_PKG", str(DEFAULT_PKG_DIR))),
        help="Path to extracted one_piece_supplemental_research_package directory.",
    )
    args = parser.parse_args()
    pkg_dir: Path = args.pkg_dir
    if not (pkg_dir / "one_piece_unresolved_resolution.json").exists():
        raise FileNotFoundError(
            f"Missing supplemental package in {pkg_dir}; pass --pkg-dir <extracted_pkg_path> or set ONE_PIECE_SUPPLEMENTAL_PKG."
        )

    master_reg = _git_json("data/one_piece_master_registry.json")
    master_by_id = {c["character_id"]: c for c in master_reg["characters"]}
    ready_183 = {c["character_id"] for c in master_reg["characters"] if c.get("research_status") == "RESEARCH_READY"}
    unresolved_43 = {c["character_id"] for c in master_reg["characters"] if c.get("research_status") == "INSUFFICIENT_EVIDENCE"}
    assert len(ready_183) == 183 and len(unresolved_43) == 43

    # Verify Tobi Roppo members in 183 RESEARCH_READY
    tobi_members = ["Black Maria", "Page One", "Sasaki", "Ulti", "Who's-Who", "X Drake"]
    ready_names = {c["canonical_name"] for c in master_reg["characters"] if c.get("research_status") == "RESEARCH_READY"}
    tobi_present = {m: (m in ready_names) for m in tobi_members}
    assert all(tobi_present.values())

    # Load Batch 001-003 image manifests from authoritative commit
    img_by_cid: dict[str, dict[str, Any]] = {}
    for b in ("001", "002", "003"):
        m = _git_json(f"data/one_piece_batch_{b}_image_manifest.json")
        for item in m.get("images", []):
            cid = item.get("candidate_id")
            if cid:
                img_by_cid[cid] = item

    # Load Claude's supplemental resolution JSON
    supp_res = json.loads((pkg_dir / "one_piece_unresolved_resolution.json").read_text(encoding="utf-8"))
    supp_records = {r["candidate_id"]: r for r in supp_res["records"]}
    assert set(supp_records.keys()) == unresolved_43, "43 IDs must reconcile 1:1"

    verified_candidates: list[dict[str, Any]] = []
    held_records: list[dict[str, Any]] = []
    evidence_audit: list[dict[str, Any]] = []
    artwork_audit: list[dict[str, Any]] = []

    disp_map = {
        "PROMOTE_PROVISIONAL": "PROVISIONAL_VERIFIED",
        "IDENTITY_REMAP_AND_PROMOTE_PROVISIONAL": "IDENTITY_REMAP_AND_VERIFIED",
    }

    for cid in sorted(unresolved_43):
        rec = supp_records[cid]
        orig_disp = rec["final_disposition"]
        name = rec["registry_canonical_name"]
        upd = VERIFIED_UPDATES.get(cid, {})
        final_disp = upd.get("new_disposition") or disp_map.get(orig_disp, orig_disp)

        img = img_by_cid.get(cid)
        art_tech = (
            "valid"
            if img and (img.get("status") == "valid" or img.get("technical_validation") == "valid")
            else "missing"
        )
        artwork_audit.append(
            {
                "character_id": cid,
                "name": name,
                "technical_status": art_tech,
                "image_url": img.get("image_url") if img else None,
                "sha256": img.get("sha256") if img else None,
                "visual_identity_verified": False,
                "version_verified": False,
                "publication_rights_cleared": False,
            }
        )

        entry = {
            "character_id": cid,
            "name": name,
            "batch": rec.get("original_batch"),
            "original_supplemental_disposition": orig_disp,
            "independent_disposition": final_disp,
            "verified_chapters": upd.get("verified_chapters", []),
            "proposed_remap": (
                {"new_id": upd["proposed_id"], "new_name": upd["proposed_name"]}
                if "proposed_id" in upd
                else None
            ),
            "species_fix": upd.get("species_fix"),
            "artwork_technical_status": art_tech,
            "audit_note": upd.get("note", rec.get("disposition_reason", "")),
        }
        evidence_audit.append(entry)

        if final_disp in {"PROVISIONAL_VERIFIED", "VERIFIED_CHAPTER_CITED", "IDENTITY_REMAP_AND_VERIFIED"}:
            verified_candidates.append(entry)
        else:
            held_records.append(entry)

    corrections = {
        "identity_remaps": [
            {
                "character_id": "one_piece_ryuma_disambiguation",
                "current_name": "Ryuma (Disambiguation)",
                "proposed_id": "one_piece_ryuma_zombie",
                "proposed_name": "Ryuma (Zombie)",
                "verified_correct": True,
                "requires_owner_approval": True,
                "note": "Disambiguation page is not a character; Zombie Ryuma (Brook's shadow, Ch. 450/466-467) is the Thriller Bark combatant.",
            },
            {
                "character_id": "one_piece_charlotte_streusen",
                "current_name": "Charlotte Streusen",
                "proposed_id": "one_piece_streusen",
                "proposed_name": "Streusen",
                "verified_correct": True,
                "requires_owner_approval": True,
                "note": "Fandom title is Streusen; he is Big Mom's co-founder/chef, not a Charlotte child.",
            },
            {
                "character_id": "one_piece_bello_betty",
                "current_name": "Bello Betty",
                "proposed_id": "one_piece_belo_betty",
                "proposed_name": "Belo Betty",
                "verified_correct": True,
                "requires_owner_approval": True,
                "note": "Official English Fandom title & romanization is Belo Betty (Ch. 904).",
            },
            {
                "character_id": "one_piece_charlotte_chibou",
                "current_name": "Charlotte Chibou",
                "proposed_id": "one_piece_charlotte_chiboust",
                "proposed_name": "Charlotte Chiboust",
                "verified_correct": True,
                "requires_owner_approval": True,
                "note": "Truncated registry alias for Charlotte Chiboust (Ch. 894); still REMAIN_INSUFFICIENT_CANON.",
            },
        ],
        "species_corrections": [
            {"character_id": "one_piece_braham", "name": "Braham", "current_species": "Fish-man", "proposed_species": "Skypiean (Shandia)"},
            {"character_id": "one_piece_gan_fall", "name": "Gan Fall", "current_species": "Fish-man", "proposed_species": "Skypiean"},
            {"character_id": "one_piece_conis", "name": "Conis", "current_species": "Fish-man", "proposed_species": "Skypiean"},
        ],
        "tobi_roppo_group_reconciliation": {"group_id": "one_piece_tobi_roppo", "members_in_183_ready": tobi_present},
    }

    disp_counts = dict(Counter(e["independent_disposition"] for e in evidence_audit))
    art_counts = dict(Counter(a["technical_status"] for a in artwork_audit))
    checkpoint = {
        "total_unresolved_reconciled": len(evidence_audit),
        "verified_supplemental_count": len(verified_candidates),
        "held_or_excluded_count": len(held_records),
        "disposition_counts": disp_counts,
        "artwork_technical_counts": art_counts,
        "main_183_untouched": True,
    }

    audit_dir = REPO_ROOT / "data" / "audit"
    audit_dir.mkdir(parents=True, exist_ok=True)
    (audit_dir / "one_piece_verified_supplemental_candidates.json").write_text(
        json.dumps(verified_candidates, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_supplemental_held_records.json").write_text(
        json.dumps(held_records, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_registry_correction_proposals.json").write_text(
        json.dumps(corrections, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_supplemental_evidence_audit.json").write_text(
        json.dumps(evidence_audit, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_supplemental_artwork_verification.json").write_text(
        json.dumps(artwork_audit, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    (audit_dir / "one_piece_supplemental_checkpoint.json").write_text(
        json.dumps(checkpoint, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    print("Checkpoint:", json.dumps(checkpoint, indent=2))


if __name__ == "__main__":
    main()
