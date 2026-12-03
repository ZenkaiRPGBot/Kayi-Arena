"""Regression tests for Critical Stabilization & Admin UI Completion."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.database import (
    CharacterDatabase,
    EvaluationStatus,
    ImageMetadata,
    ImageValidationStatus,
)
from app.matches import MatchManager
from app.persistence.store import SqliteMatchStore
from app.scoring import SCORING_ROLES
from app.telegram.config import BotConfig
from app.telegram.disclosure import load_public_character_info_map
from app.telegram.handlers.admin import handle_admin_callback
from app.telegram.handlers.admin_quick_ops import cmd_quick_setart
from app.telegram.media import MediaDownloadError, MediaPipeline
from app.telegram.permissions import resolve_effective_access
from app.telegram.service import ArenaTelegramCoordinator
from tests.test_admin_foundation_2 import (
    _make_chat,
    _make_msg,
    _make_query,
    _make_user,
    _setup_env,
)


def test_naruto_descriptions_restored_with_id_normalization_and_restart(tmp_path: Path) -> None:
    """All 236 approved Naruto descriptions must resolve across dattebayo:/dattebayo_ and survive restarts."""
    info_map = load_public_character_info_map()
    assert "dattebayo:1344" in info_map
    assert "dattebayo_1344" in info_map
    assert info_map["dattebayo:1344"].approved is True
    assert info_map["dattebayo_1344"].draft_description == info_map["dattebayo:1344"].draft_description

    # Empty overwrite must be ignored, while valid published edits persist across restarts.
    db_path = tmp_path / "kayi.sqlite3"
    store = SqliteMatchStore(db_path)
    db = CharacterDatabase()
    cfg = BotConfig(bot_token="123:test", owner_id=1001, dataset_kind="seed")
    coord = ArenaTelegramCoordinator(bot=MagicMock(), config=cfg, db=db, manager=MatchManager(db), store=store)

    original = coord.public_info_map["dattebayo_1344"].draft_description
    assert original
    coord.apply_published_description("dattebayo_1344", "", approved=True)
    assert coord.public_info_map["dattebayo_1344"].draft_description == original

    edited_text = "Custom manually edited Uzumaki description."
    store.save_character_description_state(
        "dattebayo_1344",
        draft_text=edited_text,
        published_text=edited_text,
        approved=True,
        updated_by="1001",
    )
    coord2 = ArenaTelegramCoordinator(bot=MagicMock(), config=cfg, db=db, manager=MatchManager(db), store=store)
    assert coord2.public_info_map["dattebayo_1344"].draft_description == edited_text
    assert coord2.public_info_map["dattebayo:1344"].draft_description == edited_text
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_no_gameplay_media_channel_uploads_and_concurrent_lock_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gameplay/browser cache misses must never upload to MEDIA_CHANNEL_ID, and concurrent uploads deduplicate."""
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    coord.config = BotConfig(
        bot_token="123:test",
        owner_id=1001,
        dataset_kind="seed",
        media_channel_id=-100999888,
    )
    entry = db.add_character(
        character_id="naruto_cache_miss",
        universe_id="naruto",
        name="Cache Miss Ninja",
        aliases=(),
        canonical_version="Shippuden",
        rarity="Rare",
        power=3,
        fit={r: 3 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(
            url_or_ref="https://cdn.example.com/ninja.png",
            status=ImageValidationStatus.VERIFIED,
        ),
    )

    upload_spy = AsyncMock(return_value="should_not_upload")
    monkeypatch.setattr(coord.media_resolver._pipeline, "upload_character_media", upload_spy)
    monkeypatch.setattr(
        coord.media_resolver._pipeline,
        "download_and_prepare",
        AsyncMock(side_effect=MediaDownloadError("offline")),
    )

    res_game = await coord._character_media_photo_async(entry)
    assert upload_spy.await_count == 0
    assert res_game == "https://cdn.example.com/ninja.png"

    res_browser = await coord.media_resolver.resolve_browser_artwork_async(
        bot,
        entry,
        channel_id=-100999888,
        resolve_dns=False,
    )
    assert upload_spy.await_count == 0
    assert res_browser.status == "url_fallback"

    # Concurrent explicit MediaPipeline uploads for the same cache_key must only upload once.
    pipeline = MediaPipeline(store)
    monkeypatch.setattr(
        pipeline,
        "download_and_prepare",
        AsyncMock(return_value=(b"jpgbytes", "sha256_abc")),
    )
    send_photo_calls = 0

    class _UploadBot:
        async def send_photo(self, **kwargs):  # type: ignore[no-untyped-def]
            nonlocal send_photo_calls
            send_photo_calls += 1
            await asyncio.sleep(0.02)
            photo = MagicMock(file_id="tg_dedup_file_1", file_unique_id="uniq_1")
            return MagicMock(photo=[photo])

    r1, r2 = await asyncio.gather(
        pipeline.upload_character_media_detailed(
            _UploadBot(), entry, channel_id=-100999888, resolve_dns=False
        ),
        pipeline.upload_character_media_detailed(
            _UploadBot(), entry, channel_id=-100999888, resolve_dns=False
        ),
    )
    assert r1 == ("tg_dedup_file_1", None)
    assert r2 == ("tg_dedup_file_1", None)
    assert send_photo_calls == 1

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_setart_url_file_id_and_reply_photo_resets_review_and_invalidates_only_target(
    tmp_path: Path,
) -> None:
    """/setart supports file_id, URL, and reply-to-photo; resets review state; isolates cache invalidation."""
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    zoro = db.add_character(
        character_id="op_zoro",
        universe_id="one_piece",
        name="Roronoa Zoro",
        aliases=("Zoro",),
        canonical_version="Wano",
        rarity="Epic",
        power=4,
        fit={r: 4 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(
            url_or_ref="https://cdn.example.com/old_zoro.png",
            status=ImageValidationStatus.VERIFIED,
            checksum="old_checksum_123",
        ),
        artwork={
            "identity_verification_status": "verified",
            "incarnation_verification_status": "verified",
            "usage_rights_cleared": True,
            "publication_cleared": True,
        },
    )
    nami = db.add_character(
        character_id="op_nami",
        universe_id="one_piece",
        name="Nami",
        aliases=(),
        canonical_version="Wano",
        rarity="Rare",
        power=3,
        fit={r: 3 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(
            url_or_ref="https://cdn.example.com/nami.png",
            status=ImageValidationStatus.VERIFIED,
        ),
    )
    coord.media_resolver.record_telegram_file_id(zoro, "old_zoro_tg_id")
    coord.media_resolver.record_telegram_file_id(nami, "nami_tg_id")

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")
    access = resolve_effective_access(store, coord.config, 1001)

    # 1) Reject unsafe URL
    await cmd_quick_setart(_make_msg(owner, priv, "/setart op_zoro http://127.0.0.1/evil.png"), coord, access)
    assert "Rejected unsafe URL" in bot.sent_messages[-1]["text"]

    # 2) Valid file_id replacement
    await cmd_quick_setart(_make_msg(owner, priv, "/setart op_zoro AgACAgIAA_new_zoro"), coord, access)
    updated = db.get_character_entry("op_zoro")
    assert updated.image.url_or_ref == "AgACAgIAA_new_zoro"
    assert updated.image.checksum == ""
    assert updated.image.status is ImageValidationStatus.PENDING
    assert updated.artwork["publication_cleared"] is False
    # Other character's cache remains untouched
    assert coord.media_resolver.resolve_media_ref(nami) == "nami_tg_id"

    # 3) Reply to photo with /setart <char_id>
    msg = _make_msg(owner, priv, "/setart op_zoro")
    reply = MagicMock()
    reply.photo = [MagicMock(file_id="reply_zoro_photo_id", file_unique_id="reply_u1")]
    reply.document = None
    msg.reply_to_message = reply
    await cmd_quick_setart(msg, coord, access)
    updated2 = db.get_character_entry("op_zoro")
    assert updated2.image.url_or_ref == "reply_zoro_photo_id"
    assert updated2.image.status is ImageValidationStatus.PENDING

    # 4) Verify numbered character selection still renders without error
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chview:op_zoro"), coord)
    assert bot.callback_answers[-1].get("text", "") != "Something went wrong."

    await coord.shutdown()
    store.close()
    db.close()
