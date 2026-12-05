"""Reusable, interruption-safe release loader for the Attack on Titan universe."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.database.io import import_catalogue_batch, import_evaluation_batch
from app.database.models import EvaluationStatus
from app.scoring import DatasetKind

_AOT_DIR = Path("data/research/attack_on_titan")


def release_attack_on_titan_universe(
    db: Any,
    *,
    store: Any = None,
    activate: bool = True,
    dataset_version: str = "attack_on_titan-v1",
    actor_id: str = "system",
    base_dir: Path = _AOT_DIR,
) -> dict[str, Any]:
    """Import, approve, stage descriptions, publish, and optionally activate Attack on Titan."""
    manifest_data = json.loads((base_dir / "integration_manifest.json").read_text(encoding="utf-8"))
    u_cfg = manifest_data["universe"]
    uid = str(u_cfg["universe_id"])

    existing_univs = {u.universe_id for u in db.list_universes(active_only=False)}
    if uid not in existing_univs:
        db.create_universe(
            uid,
            str(u_cfg["name"]),
            rarity_weights=dict(u_cfg["rarity_weights"]),
            min_pool_size=int(u_cfg["min_pool_size"]),
            policy_version=str(u_cfg["policy_version"]),
            active=False,
        )

    cat_payload = json.loads((base_dir / "attack_on_titan_catalogue.json").read_text(encoding="utf-8"))
    eval_payload = json.loads((base_dir / "attack_on_titan_evaluations.json").read_text(encoding="utf-8"))
    art_path = base_dir / "artwork_manifest.json"
    art_raw = json.loads(art_path.read_text(encoding="utf-8")) if art_path.exists() else {}
    art_records = art_raw if isinstance(art_raw, dict) else {}
    target_ids = {str(c["character_id"]) for c in cat_payload["characters"]}

    existing_chars = {c.character_id: c for c in db.list_characters(uid)}
    new_cat = [c for c in cat_payload["characters"] if c["character_id"] not in existing_chars]
    if new_cat:
        import_catalogue_batch(db, {**cat_payload, "characters": new_cat})

    new_evals = [
        e
        for e in eval_payload["evaluations"]
        if e["character_id"] not in existing_chars or existing_chars[e["character_id"]].power is None
    ]
    if new_evals:
        import_evaluation_batch(db, {**eval_payload, "evaluations": new_evals})

    desc_count = 0
    if store is not None and hasattr(store, "save_character_description_state"):
        for item in cat_payload["characters"]:
            cid = str(item["character_id"])
            desc = str(item.get("description") or "").strip()
            if not desc:
                continue
            existing_desc = (
                store.get_character_description_state(cid)
                if hasattr(store, "get_character_description_state")
                else None
            )
            if existing_desc and (existing_desc.get("published_text") or existing_desc.get("draft_text")):
                desc_count += 1
                continue
            store.save_character_description_state(
                cid,
                draft_text=desc,
                published_text=desc,
                approved=True,
                updated_by=actor_id,
            )
            desc_count += 1

    approved_ids: list[str] = []
    for c in db.list_characters(uid):
        if c.character_id not in target_ids:
            continue
        if c.status is EvaluationStatus.DRAFT:
            db.submit_for_review(c.character_id)
            db.approve_character(c.character_id)
            approved_ids.append(c.character_id)
        elif c.status is EvaluationStatus.REVIEW:
            db.approve_character(c.character_id)
            approved_ids.append(c.character_id)
        elif c.status is EvaluationStatus.APPROVED:
            approved_ids.append(c.character_id)

    pub_version = ""
    if activate:
        was_active = bool(db.get_universe(uid).active)
        if not was_active:
            db.set_universe_active(uid, True)
        try:
            pub_manifest, _ = db.publish_dataset(
                uid,
                dataset_version,
                kind=DatasetKind.PRODUCTION,
                character_ids=approved_ids,
            )
            pub_version = pub_manifest.dataset_version
        except Exception as exc:
            if "VERSION_EXISTS" in str(exc) or "already exists" in str(exc).lower():
                if hasattr(db, "list_published_datasets"):
                    pubs = db.list_published_datasets(uid)
                    if not any(getattr(p, "dataset_version", "") == dataset_version for p in pubs):
                        raise
                pub_version = dataset_version
            else:
                if not was_active:
                    db.set_universe_active(uid, False)
                raise

    return {
        "universe_id": uid,
        "total_characters": len(approved_ids),
        "descriptions_published": desc_count,
        "artwork_records": len(art_records),
        "published_version": pub_version,
        "active": bool(db.get_universe(uid).active),
    }
