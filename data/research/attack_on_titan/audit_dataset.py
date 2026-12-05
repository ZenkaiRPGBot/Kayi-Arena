"""Goal-7 completeness audit for the Attack on Titan research dataset.

Produces data/research/attack_on_titan/audit_report.json, prints exact counts,
and exits nonzero when the audit fails.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from dataset_digest import inputs_sha256  # noqa: E402

ALLOWED = {"evaluated", "held", "excluded"}
ROLES = {"captain", "strategist", "attacker", "tank", "assassin", "support", "healer"}
HEADINGS = {
    "surveycorps", "militarypolice", "garrison", "trainingcorps", "marleyanmilitary",
    "military", "nobility", "civilians", "yeagerists", "titans", "legends",
}


def _load(name: str) -> tuple[dict, bytes]:
    raw = (HERE / name).read_bytes()
    return json.loads(raw.decode("utf-8")), raw


def _words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9'\-]+", text))


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _is_int(value: object) -> bool:
    # bool is a subclass of int; ratings must be real integers only.
    return isinstance(value, int) and not isinstance(value, bool)


def _coverage_problems(census: list[dict]) -> list[str]:
    """Every identity in the source census must have a disposition."""
    source_path = HERE / "sources" / "aot_wiki_census_raw.json"
    if not source_path.exists():
        return ["census source snapshot missing: sources/aot_wiki_census_raw.json"]
    source = json.loads(source_path.read_text(encoding="utf-8"))
    disposed = {_norm(c["name"]) for c in census}
    # Explicit spelling variants between the wiki source and our records.
    aliases = {"hangezo": "hangezoe"}
    missing: list[str] = []
    for rec in source:
        name = rec.get("name", "")
        key = _norm(name)
        if not key or key in HEADINGS:
            continue
        if aliases.get(key, key) in disposed:
            continue
        missing.append(name)
    return [f"discovered identity without disposition: {m}" for m in missing]


def main() -> None:
    start_digest = inputs_sha256(HERE)
    census, _ = _load("census.json")
    catalogue, _ = _load("attack_on_titan_catalogue.json")
    evaluations, _ = _load("attack_on_titan_evaluations.json")
    manifest_path = HERE / "artwork_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    problems: list[str] = []
    dispositions = {c["disposition"] for c in census}
    if not dispositions <= ALLOWED:
        problems.append(f"invalid dispositions: {dispositions - ALLOWED}")

    ids = [c["character_id"] for c in census if c["character_id"]]
    if len(ids) != len(set(ids)):
        problems.append("duplicate character_id in census")

    evaluated = [c for c in census if c["disposition"] == "evaluated"]
    held = [c for c in census if c["disposition"] == "held"]
    excluded = [c for c in census if c["disposition"] == "excluded"]

    for c in held:
        if not c.get("reason"):
            problems.append(f"held without reason: {c['name']}")
    for c in excluded:
        if not c.get("reason"):
            problems.append(f"excluded without reason: {c['name']}")

    problems.extend(_coverage_problems(census))

    cat_ids = [c["character_id"] for c in catalogue["characters"]]
    ev_ids = [e["character_id"] for e in evaluations["evaluations"]]
    if len(cat_ids) != len(set(cat_ids)):
        problems.append("duplicate character_id in catalogue")
    if len(ev_ids) != len(set(ev_ids)):
        problems.append("duplicate character_id in evaluations")
    cat_by_id = {c["character_id"]: c for c in catalogue["characters"]}
    ev_by_id = {e["character_id"]: e for e in evaluations["evaluations"]}
    evaluated_ids = {c["character_id"] for c in evaluated}
    if set(cat_by_id) != evaluated_ids:
        problems.append("catalogue id set does not equal evaluated census")
    if set(ev_by_id) != evaluated_ids:
        problems.append("evaluation id set does not equal evaluated census")

    bad_desc: list[str] = []
    bad_evidence: list[str] = []
    bad_alias_dupes: list[str] = []
    for c in evaluated:
        entry = cat_by_id.get(c["character_id"])
        if not entry:
            problems.append(f"missing catalogue record: {c['name']}")
            continue
        wc = _words(entry.get("description", ""))
        if not (15 <= wc <= 30):
            bad_desc.append(f"{c['name']} ({wc})")
        if not entry.get("evidence"):
            bad_evidence.append(f"catalogue:{c['name']}")
        if len(set(entry.get("aliases", []))) != len(entry.get("aliases", [])):
            bad_alias_dupes.append(c["name"])
        fit = entry.get("fit")
        if not isinstance(fit, dict):
            problems.append(f"malformed fit object: {c['name']}")
            fit = {}
        if set(fit) != ROLES:
            problems.append(f"bad fit keys: {c['name']}")
        for role, value in fit.items():
            if not _is_int(value) or not 0 <= value <= 5:
                problems.append(f"fit out of range: {c['name']}.{role}={value!r}")
        if not _is_int(entry.get("power")) or not 0 <= entry["power"] <= 5:
            problems.append(f"bad power: {c['name']}")

        # Catalogue and evaluation must agree on the shared rating fields.
        ev = ev_by_id.get(c["character_id"])
        if ev:
            if not ev.get("evidence"):
                bad_evidence.append(f"evaluation:{c['name']}")
            if not _is_int(ev.get("power")) or not 0 <= ev["power"] <= 5:
                problems.append(f"bad evaluation power: {c['name']}")
            ev_fit = ev.get("fit")
            if not isinstance(ev_fit, dict):
                problems.append(f"malformed evaluation fit: {c['name']}")
                ev_fit = {}
            for role, value in ev_fit.items():
                if not _is_int(value) or not 0 <= value <= 5:
                    problems.append(f"evaluation fit out of range: {c['name']}.{role}={value!r}")
            if ev.get("power") != entry.get("power"):
                problems.append(f"power mismatch catalogue/evaluation: {c['name']}")
            if ev_fit != fit:
                problems.append(f"fit mismatch catalogue/evaluation: {c['name']}")
            if ev.get("rarity") != entry.get("rarity"):
                problems.append(f"rarity mismatch catalogue/evaluation: {c['name']}")

    if bad_desc:
        problems.append(f"description word-count out of 15-30: {len(bad_desc)}")
    if bad_evidence:
        problems.append(f"records missing evidence: {len(bad_evidence)}")
    if bad_alias_dupes:
        problems.append(f"duplicate aliases: {len(bad_alias_dupes)}")

    verified_images = {
        cid for cid, m in manifest.items() if m.get("status") == "verified"
    }
    invalid_images = [cid for cid, m in manifest.items() if m.get("status") not in ("verified", "missing")]
    evaluated_ids_list = [c["character_id"] for c in evaluated]
    available = [cid for cid in evaluated_ids_list if cid in verified_images]
    # Missing includes explicit "missing" entries and any evaluated character
    # that has no manifest disposition at all.
    missing = [
        c["name"]
        for c in evaluated
        if manifest.get(c["character_id"], {}).get("status") != "verified"
        and c["character_id"] not in invalid_images
    ]

    rarity_counts: dict[str, int] = {}
    for e in evaluations["evaluations"]:
        rarity_counts[e["rarity"]] = rarity_counts.get(e["rarity"], 0) + 1

    structural_ok = not problems
    meets_minimum = len(evaluated) >= 14
    report = {
        "universe_id": "attack_on_titan",
        "inputs_sha256": start_digest,
        "policy": "docs/ATTACK_ON_TITAN_UNIVERSE_POLICY.md",
        "scoring": "SCORE-1.0",
        "rarity": "RARITY-0.2",
        "counts": {
            "discovered": len(census),
            "eligible": len(evaluated) + len(held),
            "evaluated": len(evaluated),
            "held": len(held),
            "excluded": len(excluded),
            "catalogue_records": len(catalogue["characters"]),
            "evaluation_records": len(evaluations["evaluations"]),
        },
        "gaps": {
            "held_without_ratings": [c["name"] for c in held],
            "records_with_problems": problems,
            "descriptions_out_of_range": bad_desc,
            "missing_evidence": bad_evidence,
        },
        "artwork": {
            "available": len(available),
            "missing": len(missing),
            "missing_names": missing,
            "invalid": invalid_images,
            "policy": "copyrighted-reference-only-not-for-redistribution",
        },
        "rarity_distribution": rarity_counts,
        "min_pool_size": 14,
        # All records are drafts; approval is a separate release gate.
        "publication_ready": False,
        "structural_ready": structural_ok and meets_minimum,
        # The audit only succeeds when every structural check passes and the
        # policy's 14-character release minimum is met.
        "ok": structural_ok and meets_minimum,
    }

    if inputs_sha256(HERE) != start_digest:
        raise SystemExit("inputs changed during audit; rerun")

    (HERE / "audit_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print("ATTACK ON TITAN - GOAL 7 AUDIT")
    for k, v in report["counts"].items():
        print(f"  {k:22} {v}")
    print("  artwork available    ", report["artwork"]["available"])
    print("  artwork missing      ", report["artwork"]["missing"])
    print("  artwork invalid      ", len(report["artwork"]["invalid"]))
    print("  rarity               ", rarity_counts)
    print("  problems             ", len(problems))
    for p in problems:
        print("    -", p)
    print("  structural_ready     ", report["structural_ready"])
    print("  publication_ready    ", report["publication_ready"])
    print("  OK" if report["ok"] else "  NOT OK")
    if not report["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
