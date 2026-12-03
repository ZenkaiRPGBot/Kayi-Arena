"""Tests for Stage 1: Character Management 2.0."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiogram.types import Document

from app.database import EvaluationStatus, ImageValidationStatus, SpeciesKind
from app.matches import MatchManager
from app.persistence.store import SCHEMA_VERSION, SqliteMatchStore
from app.scoring import SCORING_ROLES
from app.telegram.config import BotConfig
from app.telegram.handlers.admin import handle_admin_callback, handle_admin_input
from app.telegram.permissions import RoleRecord, StaffRecord
from app.telegram.service import ArenaTelegramCoordinator
from tests.test_admin_foundation_2 import (
    _make_chat,
    _make_msg,
    _make_query,
    _make_user,
    _setup_env,
)
from tests.test_admin_operations import MockAdminBot


@pytest.mark.asyncio
async def test_character_browser_48_per_page_ranges_search_and_filters(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    assert store._conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='character_descriptions'"
    ).fetchone() is not None
    assert SCHEMA_VERSION >= 6

    # Populate 55 characters in naruto to test 48/page + 4 ranges of 12 + page 2
    for i in range(1, 56):
        db.add_character(
            character_id=f"naruto_c{i:02d}",
            universe_id="naruto",
            name=f"Shinobi {i:02d}",
            aliases=(f"Alias{i:02d}",),
            canonical_version="Shippuden",
            rarity="Rare",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            status=EvaluationStatus.DRAFT,
        )

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chars:menu"), coord)
    assert "𝐂𝐡𝐚𝐫𝐚𝐜𝐭𝐞𝐫 𝐌𝐚𝐧𝐚𝐠𝐞𝐦𝐞𝐧𝐭 𝟐.𝟎" in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chars:naruto:all:0"), coord)
    page1_msg = bot.edited_messages[-1]
    assert "<b>1.</b> Shinobi 01  ·  <b>2.</b> Shinobi 02" in page1_msg["text"]
    labels = [b.text for row in page1_msg["reply_markup"].inline_keyboard for b in row]
    assert "1–12" in labels and "13–24" in labels and "25–36" in labels and "37–48" in labels
    # Must NOT display 48 or 12 individual character buttons on main browser screen
    assert not any("Shinobi" in lbl for lbl in labels)
    # Current page indicator is green, arrows are default
    page_btn = next(b for row in page1_msg["reply_markup"].inline_keyboard for b in row if b.text.startswith("Page "))
    assert (getattr(page_btn, "style", None) or (page_btn.model_extra or {}).get("style")) == "success"

    # Select range 2 (13-24) -> opens numbered selection for 13..24
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chrange:naruto:1:0"), coord)
    r2_labels = [b.text for row in bot.edited_messages[-1]["reply_markup"].inline_keyboard for b in row]
    assert "13" in r2_labels and "24" in r2_labels

    # Separate combined filter screen
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chfltscreen:naruto"), coord)
    assert "𝐅𝐢𝐥𝐭𝐞𝐫𝐬" in bot.edited_messages[-1]["text"]

    # Page 2 continuous numbering (49..55)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chars:naruto:all:1"), coord)
    assert "<b>49.</b> Shinobi 49" in bot.edited_messages[-1]["text"]
    assert "<b>55.</b> Shinobi 55" in bot.edited_messages[-1]["text"]

    # Search by alias
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chsearch:naruto"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Alias52"), coord)
    assert "Matching 1" in bot.sent_messages[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_character_profile_edits_description_publish_artwork_eval_and_wizard(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    db.add_character(
        character_id="op_zoro",
        universe_id="one_piece",
        name="Roronoa Zoro",
        aliases=("Pirate Hunter",),
        canonical_version="Wano",
        rarity="Epic",
        power=4,
        fit={r: 3 for r in SCORING_ROLES},
        status=EvaluationStatus.DRAFT,
    )

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    # Open profile & toggle identity, update aliases without dataset publication
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chview:op_zoro"), coord)
    assert "𝐑𝐨𝐫𝐨𝐧𝐨𝐚 𝐙𝐨𝐫𝐨" in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:aliases:op_zoro"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Pirate Hunter, King of Hell"), coord)
    assert db.get_character_entry("op_zoro").aliases == ("Pirate Hunter", "King of Hell")

    # Description draft -> publish live -> persists across coordinator restart
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:descedit:op_zoro"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Master three-sword style swordsman."), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:descpub:op_zoro"), coord)
    assert coord.public_info_map["op_zoro"].approved is True
    assert "three-sword style" in coord.public_info_map["op_zoro"].draft_description

    # Fresh coordinator picks up published description from store
    coord2 = ArenaTelegramCoordinator(
        bot=bot, db=db, manager=MatchManager(db, store=store), config=coord.config, store=store
    )
    assert coord2.public_info_map["op_zoro"].approved is True
    assert "three-sword style" in coord2.public_info_map["op_zoro"].draft_description
    await coord2.shutdown()

    # Description revision & restore
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:descedit:op_zoro"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Temporary draft text."), coord)
    revs = store.list_character_revisions("op_zoro", revision_kind="description")
    assert len(revs) >= 1
    await handle_admin_callback(
        _make_query(bot, owner, priv, f"adm:ch2:restore:op_zoro:{revs[0]['revision_id']}"),
        coord,
    )
    assert "three-sword style" in store.get_character_description_state("op_zoro")["draft_text"]

    # Artwork upload via Telegram Document + revision recorded
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:mrep:op_zoro"), coord)
    doc_msg = _make_msg(owner, priv, "")
    doc_msg.document = MagicMock(spec=Document)
    doc_msg.document.file_id = "doc_file_zoro_123"
    doc_msg.document.file_unique_id = "uniq_zoro_123"
    doc_msg.document.mime_type = "image/png"
    await handle_admin_input(doc_msg, coord)
    assert store.get_media_asset_by_character("op_zoro")["telegram_file_id"] == "doc_file_zoro_123"
    assert len(store.list_character_revisions("op_zoro", revision_kind="artwork")) >= 1
    # The replacement photo was never hashed against the reviewed artwork, so
    # the image must go back to review instead of reusing the old approvals.
    replaced = db.get_character_entry("op_zoro")
    assert replaced.image.url_or_ref == "doc_file_zoro_123"
    assert replaced.image.status is ImageValidationStatus.PENDING
    assert replaced.artwork["identity_verification_status"] == "unreviewed"
    assert replaced.artwork["incarnation_verification_status"] == "unreviewed"
    assert replaced.artwork["usage_rights_cleared"] is False
    assert replaced.artwork["publication_cleared"] is False

    # Power & all 7 Role Fits editing with auto-rarity calculation
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:power:op_zoro"), coord)
    await handle_admin_input(_make_msg(owner, priv, "5"), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:fits:op_zoro"), coord)
    await handle_admin_input(_make_msg(owner, priv, "5 5 5 5 4 4 4"), coord)
    updated_zoro = db.get_character_entry("op_zoro")
    assert updated_zoro.power == 5
    assert updated_zoro.rarity == "Legendary"

    # Archive & Restore
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:arch:op_zoro"), coord)
    assert "op_zoro" in store.list_archived_character_ids()
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2:unarch:op_zoro"), coord)
    assert "op_zoro" not in store.list_archived_character_ids()

    # Add Character Setup Wizard
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chwiz:start:one_piece"), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chwiz:name:one_piece"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Nami"), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chwiz:save:one_piece"), coord)
    assert db.get_character_entry("one_piece_nami").name == "Nami"

    # RBAC check: viewer-only staff cannot create or edit characters
    store.save_admin_role(
        RoleRecord(
            role_id="viewer_only",
            name="Viewer",
            emoji="👁️",
            description="View only",
            permissions=("overview.view", "characters.view"),
            universe_scope="all",
        )
    )
    store.save_admin_staff(
        StaffRecord(
            user_id=4004,
            display_name="Viewer",
            username="viewer",
            role_id="viewer_only",
            status="active",
        )
    )
    viewer = _make_user(4004, "Viewer")
    v_priv = _make_chat(4004, "private")
    await handle_admin_callback(_make_query(bot, viewer, v_priv, "adm:chwiz:start:one_piece"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]
    await handle_admin_callback(_make_query(bot, viewer, v_priv, "adm:ch2:name:op_zoro"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_chview_numbered_selection_with_file_id_media(tmp_path: Path) -> None:
    """Clicking a numbered character button in Admin Browser must render profile without ValidationError."""
    from app.database import ImageMetadata
    from app.telegram.rich_messages import RichDocument, RichExpandableQuote

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    db.add_character(
        character_id="op_luffy",
        universe_id="one_piece",
        name="Monkey D. Luffy",
        aliases=("Luffy",),
        canonical_version="Wano",
        rarity="Legendary",
        power=5,
        fit={r: 5 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(url_or_ref="AgACAgIAAxkBAAIB_file_id", status=ImageValidationStatus.VERIFIED),
    )
    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    sent_photos: list[dict] = []
    orig_send_photo = bot.send_photo

    async def _capture_photo(**kwargs):
        sent_photos.append(kwargs)
        return await orig_send_photo(**kwargs)

    bot.send_photo = _capture_photo  # type: ignore[method-assign]

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chview:op_luffy"), coord)
    assert bot.callback_answers[-1].get("text", "") != "Something went wrong."
    assert any(
        "Wano" in str(m)
        for m in bot.sent_messages + bot.edited_messages + bot.sent_rich_messages + bot.edited_rich_messages + sent_photos
    )

    # Also verify direct RichDocument -> aiogram blocks conversion for expandable quote
    doc = RichDocument(title="Test", blocks=(RichExpandableQuote(text="Lore text", label="Bio"),))
    blocks = doc.to_aiogram_typed_blocks()
    assert len(blocks) >= 1
    assert any(getattr(b, "text", None) == "Lore text" for b in blocks)

    await coord.shutdown()
    store.close()
    db.close()
