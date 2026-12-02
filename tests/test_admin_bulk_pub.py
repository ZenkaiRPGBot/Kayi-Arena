"""Tests for Stage 2: Bulk Management and Publication Center."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from app.database import EvaluationStatus, ImageMetadata, ImageValidationStatus
from app.persistence.store import SCHEMA_VERSION
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.bulk_io import (
    apply_bulk_import,
    build_chatgpt_starter_kit_zip,
    build_export_payload,
    compute_publication_diff,
    export_csv_bytes,
    parse_bulk_upload,
    preview_bulk_import,
    undo_bulk_import,
)
from app.telegram.handlers.admin import handle_admin_callback
from app.telegram.permissions import RoleRecord, StaffRecord, resolve_effective_access
from tests.test_admin_foundation_2 import _make_chat, _make_query, _make_user, _setup_env


def _seed_naruto_min_pool(db) -> None:
    for i in range(1, 21):
        db.add_character(
            character_id=f"naruto_p{i:02d}",
            universe_id="naruto",
            name=f"Ninja {i:02d}",
            canonical_version="Shippuden",
            rarity="Rare",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            image=ImageMetadata(
                url_or_ref=f"https://example.com/p{i:02d}.png",
                status=ImageValidationStatus.VERIFIED,
            ),
            status=EvaluationStatus.APPROVED,
        )


def test_bulk_export_csv_starter_kit_import_preview_commit_and_undo(tmp_path: Path) -> None:
    db, store, _bot, coord = _setup_env(tmp_path, admin_ids=())
    assert SCHEMA_VERSION >= 7
    db.add_character(
        character_id="op_luffy",
        universe_id="one_piece",
        name="Monkey D. Luffy",
        aliases=("Straw Hat",),
        canonical_version="Gear 5",
        rarity="Legendary",
        power=5,
        fit={r: 4 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
    )
    owner_acc = resolve_effective_access(store, coord.config, 1001)

    # Permission-filtered exports
    basic = build_export_payload(coord, owner_acc, universe_id="one_piece", level="basic")
    assert "power" not in basic["characters"][0]
    complete = build_export_payload(coord, owner_acc, universe_id="one_piece", level="complete")
    assert complete["characters"][0]["power"] == 5

    csv_bytes = export_csv_bytes(complete)
    parsed_csv = parse_bulk_upload(csv_bytes, filename="op.csv")
    assert parsed_csv[0]["character_id"] == "op_luffy"

    # ChatGPT Starter Kit ZIP
    kit_bytes = build_chatgpt_starter_kit_zip(coord, owner_acc, "one_piece")
    with zipfile.ZipFile(io.BytesIO(kit_bytes), "r") as zf:
        names = set(zf.namelist())
        assert "one_piece_catalogue.json" in names
        assert "one_piece_import_template.json" in names
        assert "GUIDELINES.txt" in names
        assert "CHATGPT_PROMPT.txt" in names

    # Import preview: new + partial update + unchanged + invalid + conflict
    # Note: uploaded status="approved" must NOT bypass verification!
    luffy_rev = db.get_character_entry("op_luffy").revision_ref
    upload_records = [
        {"character_id": "op_nami", "name": "Nami", "power": 2, "fit": {r: 2 for r in SCORING_ROLES}, "status": "approved"},
        {"character_id": "op_luffy", "aliases": ["Straw Hat", "Sun God"], "revision_ref": luffy_rev},
        {"character_id": "op_luffy", "aliases": ["Duplicate In File"]},
        {"character_id": "op_bad", "name": "Bad", "power": 99},
        {"character_id": "op_luffy_conflict", "name": ""},
    ]
    preview = preview_bulk_import(coord, owner_acc, "one_piece", upload_records)
    assert len(preview.new_records) == 1
    assert len(preview.updated_records) == 1
    assert len(preview.invalid_records) == 3

    res = apply_bulk_import(coord, owner_acc, preview, "1001")
    assert res == {"created": 1, "updated": 1}
    # Uploaded approved claim stayed draft; partial update kept Luffy's power=5 & name
    assert db.get_character_entry("op_nami").status is EvaluationStatus.DRAFT
    luffy_after = db.get_character_entry("op_luffy")
    assert luffy_after.power == 5
    assert luffy_after.aliases == ("Straw Hat", "Sun God")

    # Stale revision_ref conflict detection
    conflict_preview = preview_bulk_import(
        coord,
        owner_acc,
        "one_piece",
        [{"character_id": "op_luffy", "name": "Changed", "expected_revision_ref": "stale-rev"}],
    )
    assert len(conflict_preview.conflicting_records) == 1

    # Repeated identical import is unchanged
    repeat_preview = preview_bulk_import(
        coord,
        owner_acc,
        "one_piece",
        [{"character_id": "op_luffy", "aliases": ["Straw Hat", "Sun God"], "revision_ref": luffy_after.revision_ref}],
    )
    assert repeat_preview.unchanged_ids == ["op_luffy"]

    # Corrective undo reverts update and archives created
    undo_res = undo_bulk_import(coord, owner_acc, preview.import_id, "1001")
    assert undo_res == {"reverted": 1, "archived": 1}
    assert db.get_character_entry("op_luffy").aliases == ("Straw Hat",)
    assert "op_nami" in store.list_archived_character_ids()

    store.close()
    db.close()


@pytest.mark.asyncio
async def test_publication_center_diff_history_restore_and_rbac(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    _seed_naruto_min_pool(db)
    v1_manifest, _ = db.publish_dataset("naruto", dataset_version="naruto-prod-v1", kind=DatasetKind.PRODUCTION)
    v1 = v1_manifest.dataset_version

    # Add a new approved character after v1
    db.add_character(
        character_id="naruto_new",
        universe_id="naruto",
        name="New Shinobi",
        canonical_version="Boruto",
        rarity="Rare",
        power=3,
        fit={r: 3 for r in SCORING_ROLES},
        image=ImageMetadata(
            url_or_ref="https://example.com/new.png",
            status=ImageValidationStatus.VERIFIED,
        ),
        status=EvaluationStatus.APPROVED,
    )
    diff = compute_publication_diff(coord, "naruto")
    assert diff["latest_version"] == v1
    assert diff["added"] == ["naruto_new"]

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:dsets"), coord)
    assert "𝐏𝐮𝐛𝐥𝐢𝐜𝐚𝐭𝐢𝐨𝐧 𝐂𝐞𝐧𝐭𝐞𝐫" in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, f"adm:pub:rest:naruto:{v1}"), coord)
    assert "Published" in bot.callback_answers[-1]["text"]
    assert len(db.list_published_versions("naruto")) == 2

    # RBAC: viewer without characters.export/import cannot open bulk home
    store.save_admin_role(
        RoleRecord(
            role_id="no_bulk",
            name="No Bulk",
            emoji="🔒",
            description="No bulk",
            permissions=("overview.view",),
            universe_scope="all",
        )
    )
    store.save_admin_staff(
        StaffRecord(user_id=5005, display_name="NoBulk", username="nb", role_id="no_bulk", status="active")
    )
    u5 = _make_user(5005, "NoBulk")
    p5 = _make_chat(5005, "private")
    await handle_admin_callback(_make_query(bot, u5, p5, "adm:blk:home"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()
