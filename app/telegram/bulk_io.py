"""Bulk Management & Publication Center core engine (JSON/CSV, Starter Kit, Diff)."""

from __future__ import annotations

import csv
import io
import json
import uuid
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from app.database import (
    EvaluationStatus,
    ImageMetadata,
    ImageValidationStatus,
    SpeciesKind,
)
from app.scoring import SCORING_ROLES
from app.scoring.rarity_v02 import classify_rarity_v02
from app.telegram.permissions import EffectiveAccess

BULK_SCHEMA_VERSION = "2.0"

EXPORT_LEVELS = ("basic", "standard", "complete")


def build_export_payload(
    coordinator: Any,
    access: EffectiveAccess,
    *,
    universe_id: str | None = None,
    level: str = "standard",
) -> dict[str, Any]:
    """Build a permission-filtered versioned JSON catalogue export."""
    if level not in EXPORT_LEVELS:
        raise ValueError(f"Unsupported export level: {level}")
    include_eval = level == "complete" and access.has("characters.view")
    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
        and (universe_id is None or u.universe_id == universe_id)
    ]
    records: list[dict[str, Any]] = []
    for u in universes:
        for ch in coordinator.db.list_characters(u.universe_id):
            rec: dict[str, Any] = {
                "character_id": ch.character_id,
                "universe_id": ch.universe_id,
                "name": ch.name,
                "aliases": list(ch.aliases),
                "canonical_version": ch.canonical_version,
                "species": ch.species.value,
                "rarity": ch.rarity,
                "revision_ref": ch.revision_ref,
            }
            if level in {"standard", "complete"}:
                info = coordinator.public_info_map.get(ch.character_id)
                desc_st = (
                    coordinator.store.get_character_description_state(ch.character_id)
                    if coordinator.store
                    else None
                )
                rec["description"] = (
                    (desc_st["published_text"] if desc_st and desc_st.get("approved") else "")
                    or (info.draft_description if info and info.approved else "")
                )
                rec["image_url"] = ch.image.url_or_ref
            if include_eval:
                rec["power"] = ch.power
                rec["fit"] = dict(ch.fit) if ch.fit is not None else None
                rec["status"] = ch.status.value
                rec["source_references"] = list(ch.source_references)
            records.append(rec)

    return {
        "schema_version": BULK_SCHEMA_VERSION,
        "export_level": level,
        "universe_id": universe_id or "all",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "count": len(records),
        "characters": records,
    }


def export_csv_bytes(payload: Mapping[str, Any]) -> bytes:
    """Serialize a bulk export payload into flat CSV bytes."""
    buf = io.StringIO()
    cols = [
        "character_id",
        "universe_id",
        "name",
        "aliases",
        "canonical_version",
        "species",
        "rarity",
        "revision_ref",
        "description",
        "image_url",
        "power",
        "fit_json",
    ]
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for rec in payload.get("characters", []):
        writer.writerow(
            {
                "character_id": rec.get("character_id", ""),
                "universe_id": rec.get("universe_id", ""),
                "name": rec.get("name", ""),
                "aliases": ";".join(rec.get("aliases", [])),
                "canonical_version": rec.get("canonical_version", ""),
                "species": rec.get("species", "human"),
                "rarity": rec.get("rarity", "Common"),
                "revision_ref": rec.get("revision_ref", ""),
                "description": rec.get("description", ""),
                "image_url": rec.get("image_url", ""),
                "power": rec.get("power", ""),
                "fit_json": json.dumps(rec["fit"]) if rec.get("fit") else "",
            }
        )
    return buf.getvalue().encode("utf-8")


def build_import_template(universe_id: str) -> dict[str, Any]:
    return {
        "schema_version": BULK_SCHEMA_VERSION,
        "universe_id": universe_id,
        "characters": [
            {
                "character_id": f"{universe_id}_example_hero",
                "name": "Example Hero",
                "aliases": ["Hero Alias"],
                "canonical_version": "Standard",
                "species": "human",
                "description": "Concise ability-focused public description.",
                "image_url": "https://example.com/image.png",
                "power": 3,
                "fit": {r: 3 for r in SCORING_ROLES},
            }
        ],
    }


def build_chatgpt_starter_kit_zip(
    coordinator: Any, access: EffectiveAccess, universe_id: str
) -> bytes:
    """Create a mobile-friendly ChatGPT Starter Kit ZIP for non-coders."""
    catalogue = build_export_payload(coordinator, access, universe_id=universe_id, level="standard")
    template = build_import_template(universe_id)
    guidelines = (
        f"KAYI ARENA CANON & EVALUATION GUIDELINES ({universe_id})\n"
        "=====================================================\n"
        "1. Keep character_id permanent and lowercase_underscore.\n"
        "2. Missing fields NEVER erase existing data.\n"
        "3. Power is integer 1..5; all 7 role fits are integers 0..5:\n"
        f"   Roles: {', '.join(SCORING_ROLES)}\n"
        "4. Rarity is automatically calculated from Power + Fits.\n"
        "5. Descriptions must be natural, ability-focused, and spoiler/rating-free.\n"
        "6. Never include fabricated stats or unverified transformations.\n"
    )
    prompt_txt = (
        "You are helping me prepare character updates for Kayi Arena.\n"
        f"Target universe_id: {universe_id}\n"
        "Using the attached catalogue JSON, import template JSON, and guidelines:\n"
        "- Follow schema_version 2.0 exactly.\n"
        "- Only include characters I ask to add or update.\n"
        "- Preserve existing character_id and revision_ref for updates.\n"
        "- Output a downloadable valid JSON file matching the template.\n"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{universe_id}_catalogue.json", json.dumps(catalogue, indent=2))
        zf.writestr(f"{universe_id}_import_template.json", json.dumps(template, indent=2))
        zf.writestr("GUIDELINES.txt", guidelines)
        zf.writestr("CHATGPT_PROMPT.txt", prompt_txt)
    return buf.getvalue()


@dataclass(slots=True)
class BulkImportPreview:
    import_id: str
    universe_id: str
    new_records: list[dict[str, Any]] = field(default_factory=list)
    updated_records: list[dict[str, Any]] = field(default_factory=list)
    unchanged_ids: list[str] = field(default_factory=list)
    invalid_records: list[dict[str, Any]] = field(default_factory=list)
    conflicting_records: list[dict[str, Any]] = field(default_factory=list)

    def correction_payload(self) -> dict[str, Any]:
        return {
            "schema_version": BULK_SCHEMA_VERSION,
            "universe_id": self.universe_id,
            "invalid": self.invalid_records,
            "conflicts": self.conflicting_records,
        }


def parse_bulk_upload(raw_bytes: bytes, *, filename: str = "") -> list[dict[str, Any]]:
    text = raw_bytes.decode("utf-8-sig")
    if filename.lower().endswith(".csv"):
        reader = csv.DictReader(io.StringIO(text))
        rows: list[dict[str, Any]] = []
        for row in reader:
            item: dict[str, Any] = {}
            for k in ("character_id", "universe_id", "name", "canonical_version", "species", "revision_ref", "description", "image_url"):
                if row.get(k) not in (None, ""):
                    item[k] = str(row[k]).strip()
            if row.get("aliases"):
                item["aliases"] = [a.strip() for a in str(row["aliases"]).split(";") if a.strip()]
            if row.get("power"):
                item["power"] = int(row["power"])
            if row.get("fit_json"):
                item["fit"] = json.loads(row["fit_json"])
            rows.append(item)
        return rows
    data = json.loads(text)
    if isinstance(data, dict) and "characters" in data:
        return list(data["characters"])
    if isinstance(data, list):
        return list(data)
    raise ValueError("JSON must be a list or contain a 'characters' array.")


def preview_bulk_import(
    coordinator: Any,
    access: EffectiveAccess,
    universe_id: str,
    records: Sequence[Mapping[str, Any]],
) -> BulkImportPreview:
    """Validate records, detect duplicates/conflicts, and classify changes without saving."""
    preview = BulkImportPreview(
        import_id=f"imp_{uuid.uuid4().hex[:10]}",
        universe_id=universe_id,
    )
    seen_ids: set[str] = set()
    for idx, raw in enumerate(records):
        rec = dict(raw)
        cid = str(rec.get("character_id", "")).strip()
        if not cid:
            preview.invalid_records.append({"index": idx, "record": rec, "error": "Missing character_id"})
            continue
        if cid in seen_ids:
            preview.invalid_records.append({"index": idx, "record": rec, "error": f"Duplicate character_id {cid} in file"})
            continue
        seen_ids.add(cid)

        rec_univ = str(rec.get("universe_id") or universe_id).strip()
        if rec_univ != universe_id:
            preview.invalid_records.append({"index": idx, "record": rec, "error": f"Universe mismatch ({rec_univ} != {universe_id})"})
            continue
        if not access.can_access_universe(rec_univ):
            preview.invalid_records.append({"index": idx, "record": rec, "error": "Universe access denied"})
            continue

        # Validate power & fit if supplied
        if "power" in rec and rec["power"] is not None:
            try:
                pwr = int(rec["power"])
                if pwr < 1 or pwr > 5:
                    raise ValueError
            except (TypeError, ValueError):
                preview.invalid_records.append({"index": idx, "record": rec, "error": "power must be integer 1..5"})
                continue
        if "fit" in rec and rec["fit"] is not None:
            fit_map = rec["fit"]
            if not isinstance(fit_map, Mapping) or set(fit_map.keys()) != set(SCORING_ROLES):
                preview.invalid_records.append({"index": idx, "record": rec, "error": f"fit must contain exact keys {SCORING_ROLES}"})
                continue
            try:
                if any(int(fit_map[r]) < 0 or int(fit_map[r]) > 5 for r in SCORING_ROLES):
                    raise ValueError
            except (TypeError, ValueError):
                preview.invalid_records.append({"index": idx, "record": rec, "error": "fit values must be integers 0..5"})
                continue

        # Check existing record
        existing = None
        try:
            existing = coordinator.db.get_character_entry(cid)
        except Exception:
            existing = None

        if existing is None:
            if not str(rec.get("name", "")).strip():
                preview.invalid_records.append({"index": idx, "record": rec, "error": "New character requires name"})
                continue
            preview.new_records.append(rec)
            continue

        # Stale revision check if caller provided expected revision_ref
        exp_rev = rec.get("expected_revision_ref") or rec.get("revision_ref")
        if exp_rev and str(exp_rev) != existing.revision_ref:
            preview.conflicting_records.append(
                {
                    "index": idx,
                    "character_id": cid,
                    "expected_revision_ref": str(exp_rev),
                    "actual_revision_ref": existing.revision_ref,
                    "record": rec,
                }
            )
            continue

        # Check if any supplied field actually differs
        changed = False
        if "name" in rec and str(rec["name"]).strip() and str(rec["name"]).strip() != existing.name:
            changed = True
        if "aliases" in rec and list(rec["aliases"]) != list(existing.aliases):
            changed = True
        if "canonical_version" in rec and str(rec["canonical_version"]).strip() != existing.canonical_version:
            changed = True
        if "description" in rec and str(rec["description"]).strip():
            changed = True
        if "image_url" in rec and str(rec["image_url"]).strip() != existing.image.url_or_ref:
            changed = True
        if "power" in rec and rec["power"] is not None and int(rec["power"]) != existing.power:
            changed = True
        if "fit" in rec and rec["fit"] is not None and (existing.fit is None or {r: int(rec["fit"][r]) for r in SCORING_ROLES} != dict(existing.fit)):
            changed = True

        if changed:
            preview.updated_records.append(rec)
        else:
            preview.unchanged_ids.append(cid)

    return preview


def apply_bulk_import(
    coordinator: Any,
    access: EffectiveAccess,
    preview: BulkImportPreview,
    actor_id: str,
) -> dict[str, int]:
    """Commit validated new & updated records, recording undo snapshot.

    Never deletes missing characters; never lets uploaded status='approved'
    bypass verification or permissions.
    """
    if not access.has("characters.import", universe_id=preview.universe_id):
        raise PermissionError("Missing characters.import permission")

    undo_snapshots: list[dict[str, Any]] = []
    created = 0
    updated = 0

    for rec in preview.new_records:
        cid = str(rec["character_id"]).strip()
        pwr = int(rec["power"]) if rec.get("power") is not None else None
        fit = {r: int(rec["fit"][r]) for r in SCORING_ROLES} if rec.get("fit") else None
        rarity = (
            classify_rarity_v02(power=pwr, role_fits=fit).final_rarity
            if pwr is not None and fit is not None
            else str(rec.get("rarity") or "Common")
        )
        img = ImageMetadata(
            url_or_ref=str(rec.get("image_url") or ""),
            status=ImageValidationStatus.PENDING,
        )
        coordinator.db.add_character(
            character_id=cid,
            universe_id=preview.universe_id,
            name=str(rec["name"]).strip(),
            aliases=tuple(str(a) for a in rec.get("aliases", ())),
            canonical_version=str(rec.get("canonical_version") or "Standard"),
            species=SpeciesKind(str(rec.get("species") or "human")),
            rarity=rarity,
            power=pwr,
            fit=fit,
            image=img,
            status=EvaluationStatus.DRAFT,  # Uploaded approval claims never bypass verification
        )
        if rec.get("description") and coordinator.store:
            coordinator.store.save_character_description_state(
                cid,
                draft_text=str(rec["description"]),
                published_text="",
                approved=False,
                updated_by=actor_id,
            )
        undo_snapshots.append({"action": "created", "character_id": cid})
        created += 1

    for rec in preview.updated_records:
        cid = str(rec["character_id"]).strip()
        before = coordinator.db.get_character_entry(cid)
        undo_snapshots.append(
            {
                "action": "updated",
                "character_id": cid,
                "before": before.to_dict(),
            }
        )
        name_arg = str(rec["name"]).strip() if rec.get("name") else None
        aliases_arg = [str(a) for a in rec["aliases"]] if "aliases" in rec and rec["aliases"] is not None else None
        ver_arg = str(rec["canonical_version"]).strip() if rec.get("canonical_version") else None
        if name_arg is not None or aliases_arg is not None or ver_arg is not None:
            coordinator.db.update_character_identity(
                cid, name=name_arg, aliases=aliases_arg, canonical_version=ver_arg
            )
        if "image_url" in rec and rec["image_url"]:
            coordinator.db.update_image_metadata(
                cid,
                ImageMetadata(
                    url_or_ref=str(rec["image_url"]),
                    source_ref=before.image.source_ref,
                    status=ImageValidationStatus.PENDING,
                ),
            )
        if "power" in rec or "fit" in rec:
            new_p = int(rec["power"]) if rec.get("power") is not None else before.power
            new_f = (
                {r: int(rec["fit"][r]) for r in SCORING_ROLES}
                if rec.get("fit") is not None
                else (dict(before.fit) if before.fit is not None else None)
            )
            if new_p is not None and new_f is not None:
                was_approved = before.status is EvaluationStatus.APPROVED
                if was_approved:
                    coordinator.db.reopen_to_draft(cid)
                new_rar = classify_rarity_v02(power=new_p, role_fits=new_f).final_rarity
                coordinator.db.update_character_evaluation(
                    cid,
                    power=new_p,
                    fit=new_f,
                    rarity=new_rar,
                    revision_ref=f"{before.revision_ref}+imp",
                )
        if rec.get("description") and coordinator.store:
            prev_desc = coordinator.store.get_character_description_state(cid)
            coordinator.store.save_character_description_state(
                cid,
                draft_text=str(rec["description"]),
                published_text=prev_desc["published_text"] if prev_desc else "",
                approved=bool(prev_desc["approved"]) if prev_desc else False,
                updated_by=actor_id,
            )
        coordinator.invalidate_character_cache(cid)
        updated += 1

    if coordinator.store:
        coordinator.store.record_bulk_import(
            import_id=preview.import_id,
            universe_id=preview.universe_id,
            actor_id=actor_id,
            summary={"created": created, "updated": updated, "unchanged": len(preview.unchanged_ids)},
            undo_payload={"items": undo_snapshots},
        )
    coordinator.record_admin_audit(
        actor_id,
        "bulk_import_committed",
        target_type="universe",
        target_id=preview.universe_id,
        details={"import_id": preview.import_id, "created": created, "updated": updated},
    )
    return {"created": created, "updated": updated}


def undo_bulk_import(
    coordinator: Any, access: EffectiveAccess, import_id: str, actor_id: str
) -> dict[str, int]:
    """Safely revert updated characters via corrective revisions and archive created ones."""
    if coordinator.store is None:
        raise RuntimeError("Persistent store unavailable")
    rec = coordinator.store.get_bulk_import(import_id)
    if rec is None or rec.get("undone"):
        raise ValueError("Import record not found or already undone.")
    if not access.has("characters.import", universe_id=rec["universe_id"]):
        raise PermissionError("Missing characters.import permission")

    reverted = 0
    archived = 0
    for item in rec["undo_payload"].get("items", []):
        cid = item["character_id"]
        if item["action"] == "created":
            coordinator.store.set_character_archive_state(
                cid, is_archived=True, gameplay_enabled=False, updated_by=actor_id
            )
            archived += 1
        elif item["action"] == "updated":
            before = item["before"]
            coordinator.db.update_character_identity(
                cid,
                name=before["name"],
                aliases=before.get("aliases", ()),
                canonical_version=before["canonical_version"],
            )
            if before.get("power") is not None and before.get("fit") is not None:
                cur = coordinator.db.get_character_entry(cid)
                if cur.status is EvaluationStatus.APPROVED:
                    coordinator.db.reopen_to_draft(cid)
                coordinator.db.update_character_evaluation(
                    cid,
                    power=int(before["power"]),
                    fit=before["fit"],
                    rarity=before["rarity"],
                    revision_ref=f"{before['revision_ref']}+undo",
                )
            coordinator.invalidate_character_cache(cid)
            reverted += 1
    coordinator.store.mark_bulk_import_undone(import_id)
    coordinator.record_admin_audit(
        actor_id,
        "bulk_import_undone",
        target_type="bulk_import",
        target_id=import_id,
        details={"reverted": reverted, "archived": archived},
    )
    return {"reverted": reverted, "archived": archived}


def compute_publication_diff(coordinator: Any, universe_id: str) -> dict[str, Any]:
    """Compare current approved eligible characters vs latest published dataset."""
    latest = coordinator.db.get_latest_published_version(
        universe_id, kind=coordinator.config.dataset_kind
    )
    archived_ids = (
        coordinator.store.list_archived_character_ids() if coordinator.store else set()
    )
    approved = [
        c
        for c in coordinator.db.list_characters(universe_id, status=EvaluationStatus.APPROVED)
        if c.character_id not in archived_ids
    ]
    approved_map = {c.character_id: c for c in approved}

    if not latest:
        return {
            "latest_version": None,
            "added": sorted(approved_map.keys()),
            "removed": [],
            "modified": [],
            "unchanged": 0,
        }
    manifest = coordinator.db.load_manifest(latest)
    prev_map = {r.character_id: r for r in manifest.records}
    added = sorted(cid for cid in approved_map if cid not in prev_map)
    removed = sorted(cid for cid in prev_map if cid not in approved_map)
    modified = sorted(
        cid
        for cid, cur in approved_map.items()
        if cid in prev_map
        and (
            prev_map[cid].power != cur.power
            or dict(prev_map[cid].fit) != (dict(cur.fit) if cur.fit else {})
        )
    )
    unchanged = len(approved_map) - len(added) - len(modified)
    return {
        "latest_version": latest,
        "added": added,
        "removed": removed,
        "modified": modified,
        "unchanged": unchanged,
    }
