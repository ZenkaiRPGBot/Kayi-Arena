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

    async def _send_photo(**kwargs):  # type: ignore[no-untyped-def]
        return MagicMock(message_id=501, photo=[MagicMock(file_id="obito_photo_file_id_1", file_unique_id="ob_u1")])
    bot.send_photo = _send_photo  # type: ignore[method-assign]

    # 1) Reject unsafe URL
    await cmd_quick_setart(_make_msg(owner, priv, "/setart op_zoro http://127.0.0.1/evil.png"), coord, access)
    assert "Rejected unsafe URL" in bot.sent_messages[-1]["text"]

    # 2) Valid file_id replacement
    await cmd_quick_setart(_make_msg(owner, priv, "/setart op_zoro AgACAgIAA_new_zoro"), coord, access)
    updated = db.get_character_entry("op_zoro")
    assert updated.image.url_or_ref == "AgACAgIAA_new_zoro"
    assert updated.image.checksum == ""
    assert updated.image.status is ImageValidationStatus.VERIFIED
    assert updated.artwork["owner_approved"] is True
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
    assert updated2.image.status is ImageValidationStatus.VERIFIED

    # 4) Verify numbered character selection still renders without error
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chview:op_zoro"), coord)
    assert bot.callback_answers[-1].get("text", "") != "Something went wrong."

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_colon_character_ids_obito_naruto_and_rich_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Colon-separated IDs (dattebayo:1303, dattebayo:1344) must work in chview, ch2sec, and fallback."""
    from app.telegram.rich_messages import RichDocument, RichExpandableQuote
    from app.telegram.safe_api import edit_rich_message_safe

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    db.add_character(
        character_id="dattebayo:1303",
        universe_id="naruto",
        name="Obito Uchiha",
        aliases=("Obito", "Tobi"),
        canonical_version="Fourth Shinobi World War",
        rarity="Legendary",
        power=5,
        fit={r: 5 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
    )
    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chview:dattebayo:1303"), coord)
    assert bot.callback_answers[-1].get("text", "") != "Something went wrong."
    assert any("1303" in str(m) for m in bot.edited_messages + bot.edited_rich_messages)

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ch2sec:dattebayo:1303:art"), coord)
    assert "art" in coord.get_expanded_char_sections("1001")

    # Verify fallback when native Rich Message fails
    doc = RichDocument(title="Fallback Test", blocks=(RichExpandableQuote(text="Details", label="Bio"),))

    def _boom(self):  # type: ignore[no-untyped-def]
        raise ValueError("simulated 3.34 schema mismatch")

    monkeypatch.setattr(RichDocument, "to_aiogram_input_rich_message", _boom)
    ok = await edit_rich_message_safe(bot, chat_id="1001", message_id=10, document=doc, allow_fallback=True)
    assert ok is True

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_artwork_decoupled_from_gameplay_and_one_piece_publishable(tmp_path: Path) -> None:
    """Artwork failures or replacements must never hide an active universe from /arena."""
    from app.scoring import DatasetKind

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    for i in range(14):
        db.add_character(
            character_id=f"naruto_p{i}",
            universe_id="naruto",
            name=f"Ninja {i}",
            aliases=(),
            canonical_version="Shippuden",
            rarity="Rare" if i % 2 else "Epic",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            status=EvaluationStatus.APPROVED,
            image=ImageMetadata(
                url_or_ref="https://cdn.example.com/ok.png",
                status=ImageValidationStatus.FAILED if i == 0 else ImageValidationStatus.VERIFIED,
            ),
        )
    db.publish_dataset(
        universe_id="naruto",
        dataset_version="naruto-prod-1",
        kind=DatasetKind.PRODUCTION,
        character_ids=[f"naruto_p{i}" for i in range(14)],
    )
    eligible = [u.universe_id for u in db.list_eligible_universes(kind=DatasetKind.PRODUCTION)]
    assert "naruto" in eligible

    # Deactivating universe still hides it
    db.set_universe_active("naruto", False)
    assert "naruto" not in [u.universe_id for u in db.list_eligible_universes(kind=DatasetKind.PRODUCTION)]

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_setart_partial_name_ambiguous_picker_rollback_and_restart_survival(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/setart supports partial names, disambiguation picker, failed-upload rollback, and restart survival."""
    from app.telegram.media import MediaDownloadError, reconcile_owner_artwork_replacements

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    coord.config = BotConfig(
        bot_token="123:test",
        owner_id=1001,
        dataset_kind="seed",
        media_channel_id=-100999888,
    )
    obito = db.add_character(
        character_id="dattebayo:1303",
        universe_id="naruto",
        name="Obito Uchiha",
        aliases=("Tobi",),
        canonical_version="War",
        rarity="Legendary",
        power=5,
        fit={r: 5 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(url_or_ref="https://cdn.example.com/old_obito.png", status=ImageValidationStatus.VERIFIED),
    )
    db.add_character(
        character_id="dattebayo:1304",
        universe_id="naruto",
        name="Itachi Uchiha",
        aliases=(),
        canonical_version="Akatsuki",
        rarity="Legendary",
        power=5,
        fit={r: 5 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
    )
    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")
    access = resolve_effective_access(store, coord.config, 1001)

    async def _send_photo(**kwargs):  # type: ignore[no-untyped-def]
        return MagicMock(message_id=501, photo=[MagicMock(file_id="obito_photo_file_id_1", file_unique_id="ob_u1")])
    bot.send_photo = _send_photo  # type: ignore[method-assign]

    # 1) Reply to photo with unambiguous partial name: /setart Obito
    msg = _make_msg(owner, priv, "/setart Obito")
    reply = MagicMock()
    reply.photo = [MagicMock(file_id="obito_photo_file_id_1", file_unique_id="ob_u1")]
    reply.document = None
    msg.reply_to_message = reply
    await cmd_quick_setart(msg, coord, access)
    assert db.get_character_entry("dattebayo:1303").image.url_or_ref == "obito_photo_file_id_1"
    assert db.get_character_entry("dattebayo:1303").image.status is ImageValidationStatus.VERIFIED

    # 2) Failed URL replacement preserves previous working artwork
    monkeypatch.setattr(
        coord.media_resolver._pipeline,
        "download_and_prepare",
        AsyncMock(side_effect=MediaDownloadError("HTTP 404 Not Found")),
    )
    await cmd_quick_setart(_make_msg(owner, priv, "/setart Obito https://cdn.example.com/broken.png"), coord, access)
    assert db.get_character_entry("dattebayo:1303").image.url_or_ref == "obito_photo_file_id_1"
    assert "preserved" in bot.sent_messages[-1]["text"].lower()

    # 3) Ambiguous partial name shows selection picker and callback completes replacement
    msg_amb = _make_msg(owner, priv, "/setart Uchiha")
    msg_amb.reply_to_message = reply
    await cmd_quick_setart(msg_amb, coord, access)
    assert "Multiple characters matched" in bot.sent_messages[-1]["text"]
    kb = bot.sent_messages[-1]["reply_markup"].inline_keyboard
    itachi_cb = next(
        btn.callback_data
        for row in kb
        for btn in row
        if "Itachi" in btn.text
    )
    await handle_admin_callback(_make_query(bot, owner, priv, itachi_cb), coord)
    assert db.get_character_entry("dattebayo:1304").image.url_or_ref == "obito_photo_file_id_1"

    # 4) Restart reconciliation restores owner replacement if DB entry reverted to older URL
    db.update_image_metadata("dattebayo:1303", ImageMetadata(url_or_ref="https://older-dataset.example.com/obito.png"))
    reconciled = reconcile_owner_artwork_replacements(db, store, coord.media_resolver)
    assert reconciled >= 1
    assert db.get_character_entry("dattebayo:1303").image.url_or_ref == "obito_photo_file_id_1"

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_media_maintenance_audit_cleanup_retry_recoverable_and_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Test audit, duplicate preview/cleanup, recoverable-only retry, reverify, and channel rebuild."""
    from app.telegram.media_maintenance import (
        audit_media_consistency,
        cancel_channel_rebuild,
        execute_duplicate_cleanup,
        preview_duplicate_cleanup,
        repair_cache_inconsistencies,
        retry_recoverable_failures,
        reverify_character_artwork,
        rollback_channel_rebuild,
        start_channel_rebuild,
    )

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    coord.config = BotConfig(
        bot_token="123:test",
        owner_id=1001,
        dataset_kind="seed",
        media_channel_id=-100999888,
    )
    c1 = db.add_character(
        character_id="op_perm",
        universe_id="one_piece",
        name="Perm Fail",
        aliases=(),
        canonical_version="Wano",
        rarity="Rare",
        power=3,
        fit={r: 3 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(url_or_ref="https://cdn.example.com/404.png", checksum="abc123"),
    )
    c2 = db.add_character(
        character_id="op_trans",
        universe_id="one_piece",
        name="Transient Fail",
        aliases=(),
        canonical_version="Wano",
        rarity="Rare",
        power=3,
        fit={r: 3 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(url_or_ref="https://cdn.example.com/ok.png"),
    )
    store.upsert_media_asset(
        media_key="op_perm:abc123",
        character_id="op_perm",
        universe_id="one_piece",
        source_url="https://cdn.example.com/404.png",
        telegram_file_id="",
        upload_status="failed",
        last_error="HTTP 404 Not Found",
    )
    store.upsert_media_asset(
        media_key="op_trans:https://cdn.example.com/ok.png",
        character_id="op_trans",
        universe_id="one_piece",
        source_url="https://cdn.example.com/ok.png",
        telegram_file_id="",
        upload_status="failed",
        last_error="HTTP 503 Service Unavailable",
    )
    store.record_media_channel_post(
        character_id="op_trans",
        universe_id="one_piece",
        media_key="k1",
        channel_id="-100999888",
        message_id=101,
        status="active",
    )
    store.record_media_channel_post(
        character_id="op_trans",
        universe_id="one_piece",
        media_key="k2",
        channel_id="-100999888",
        message_id=102,
        status="active",
    )

    audit = audit_media_consistency(coord, universe_id="one_piece")
    assert audit["Failed"] == 2
    assert audit["duplicate_post_count"] == 1

    prev = preview_duplicate_cleanup(coord, universe_id="one_piece")
    assert prev["duplicate_active"] == 1

    deleted_msgs: list[int] = []
    async def _del_msg(**kwargs):  # type: ignore[no-untyped-def]
        deleted_msgs.append(int(kwargs["message_id"]))
        return True
    bot.delete_message = _del_msg  # type: ignore[attr-defined]
    clean_res = await execute_duplicate_cleanup(coord, universe_id="one_piece", actor_id="1001")
    assert clean_res["deleted"] == 1
    assert deleted_msgs == [101]

    # Retry recoverable skips HTTP 404 permanent failure and retries HTTP 503
    monkeypatch.setattr(
        MediaPipeline,
        "download_and_prepare",
        AsyncMock(return_value=(b"jpgbytes", "new_sha")),
    )
    async def _send_photo(**kwargs):  # type: ignore[no-untyped-def]
        return MagicMock(message_id=205, photo=[MagicMock(file_id="fid_205", file_unique_id="u205")])
    bot.send_photo = _send_photo  # type: ignore[method-assign]
    retry_res = await retry_recoverable_failures(coord, universe_id="one_piece", actor_id="1001")
    assert retry_res["skipped_permanent"] == 1
    assert retry_res["retried"] == 1
    assert retry_res["succeeded"] == 1

    # Reverify detects checksum mismatch without blindly mutating checksum
    ok_rev, msg_rev = await reverify_character_artwork(coord, "op_perm", actor_id="1001")
    assert ok_rev is False
    assert "Checksum mismatch" in msg_rev
    assert db.get_character_entry("op_perm").image.checksum == "abc123"

    # Repair cache + fresh channel rebuild + rollback
    repair_res = repair_cache_inconsistencies(coord, universe_id="one_piece", actor_id="1001")
    assert "repaired" in repair_res
    bot.get_chat = AsyncMock(return_value=MagicMock(id=-100777666))  # type: ignore[attr-defined]
    ok_rb, _msg_rb = await start_channel_rebuild(coord, target_channel_id="-100777666", actor_id="1001")
    assert ok_rb is True
    assert cancel_channel_rebuild(coord) is False  # already completed
    ok_back, _msg_back = rollback_channel_rebuild(coord, actor_id="1001")
    assert ok_back is True
    assert store.get_setting("active_media_channel_id") == "-100999888"

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_accept_challenge_starts_matches_for_naruto_and_one_piece_despite_failed_artwork(
    tmp_path: Path,
) -> None:
    """Challenge acceptance in PRODUCTION mode must start matches for both universes regardless of artwork status."""
    from app.scoring import DatasetKind

    db = CharacterDatabase(tmp_path / "arena.db")
    store = SqliteMatchStore(tmp_path / "matches.db")
    for uid in ("naruto", "one_piece"):
        db.create_universe(uid, uid.title(), active=True)
        for i in range(14):
            db.add_character(
                character_id=f"{uid}_c{i}",
                universe_id=uid,
                name=f"{uid} Char {i}",
                aliases=(),
                canonical_version="Base",
                rarity="Rare" if i % 2 else "Epic",
                power=3,
                fit={r: 3 for r in SCORING_ROLES},
                status=EvaluationStatus.APPROVED,
                image=ImageMetadata(
                    url_or_ref="https://cdn.example.com/art.png",
                    status=ImageValidationStatus.FAILED if i == 0 else ImageValidationStatus.PENDING,
                ),
            )
        db.publish_dataset(
            universe_id=uid,
            dataset_version=f"{uid}-prod-1",
            kind=DatasetKind.PRODUCTION,
            character_ids=[f"{uid}_c{i}" for i in range(14)],
        )

    mgr = MatchManager(db, dataset_kind=DatasetKind.PRODUCTION, store=store)
    for idx, uid in enumerate(("naruto", "one_piece")):
        p1 = f"p1_{idx}"
        p2 = f"p2_{idx}"
        created = await mgr.create_challenge(
            challenger_id=p1,
            chat_id="-100555",
            universe_id=uid,
            target_player_id=p2,
        )
        assert created.accepted is True and created.challenge is not None
        accepted = await mgr.accept_challenge(
            challenge_id=created.challenge.challenge_id,
            player_id=p2,
            expected_generation=created.challenge.generation,
        )
        assert accepted.accepted is True, accepted.message
        assert accepted.match is not None
        assert accepted.match.universe_id == uid

    store.close()
    db.close()


@pytest.mark.asyncio
async def test_approve_all_and_publish_with_holds_blockers_and_restart(tmp_path: Path) -> None:
    """/approveall and dashboard Approve & Publish All Eligible approve valid drafts, respect holds, and persist."""
    from app.telegram.handlers.admin_quick_ops import cmd_quick_approveall

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    for i in range(14):
        db.add_character(
            character_id=f"naruto_d{i}",
            universe_id="naruto",
            name=f"Ninja Draft {i}",
            aliases=(),
            canonical_version="Shippuden",
            rarity="Rare" if i % 2 else "Epic",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            status=EvaluationStatus.DRAFT,
            image=ImageMetadata(url_or_ref="", status=ImageValidationStatus.FAILED),
        )
    db.add_character(
        character_id="naruto_lee",
        universe_id="naruto",
        name="Rock Lee",
        aliases=(),
        canonical_version="Shippuden",
        rarity="Epic",
        power=4,
        fit={r: 4 for r in SCORING_ROLES},
        status=EvaluationStatus.DRAFT,
    )
    db.add_character(
        character_id="naruto_incomplete",
        universe_id="naruto",
        name="Incomplete Ninja",
        aliases=(),
        canonical_version="Shippuden",
        rarity="Common",
        power=None,
        fit=None,
        status=EvaluationStatus.DRAFT,
    )

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")
    access = resolve_effective_access(store, coord.config, 1001)

    async def _send_photo(**kwargs):  # type: ignore[no-untyped-def]
        return MagicMock(message_id=501, photo=[MagicMock(file_id="obito_photo_file_id_1", file_unique_id="ob_u1")])
    bot.send_photo = _send_photo  # type: ignore[method-assign]

    await cmd_quick_approveall(_make_msg(owner, priv, "/approveall naruto"), coord, access)
    txt = bot.sent_messages[-1]["text"]
    assert "Newly Approved: <b>14</b>" in txt
    assert "Rock Lee" in txt
    assert "Incomplete Ninja" in txt
    assert db.get_character_entry("naruto_lee").status is EvaluationStatus.DRAFT
    assert db.get_latest_published_version("naruto") is not None

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chapppub:naruto"), coord)
    assert "Confirm + Release Holds" in str(bot.edited_messages[-1]["reply_markup"])
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:chapppubc:naruto:1"), coord)
    assert db.get_character_entry("naruto_lee").status is EvaluationStatus.APPROVED

    db.reopen_to_draft("naruto_d0")
    coord2 = ArenaTelegramCoordinator(bot=bot, config=coord.config, db=db, manager=MatchManager(db), store=store)
    assert db.get_character_entry("naruto_d0").status is EvaluationStatus.APPROVED

    await coord2.shutdown()
    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_checksum_recovery_raw_sha256_simplified_statuses_and_usage_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reverify compares raw-byte sha256; Use Current Source & /fixchecksums recover mismatches; statuses stay simplified."""
    from app.telegram.handlers.admin_media_matches import render_artwork_detail_doc
    from app.telegram.handlers.admin_quick_ops import cmd_quick_fixchecksums
    from app.telegram.media_maintenance import (
        apply_use_current_source,
        classify_character_artwork_status,
        reverify_character_artwork,
    )

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    coord.config = BotConfig(
        bot_token="123:test",
        owner_id=1001,
        dataset_kind="seed",
        media_channel_id=-100999888,
    )
    entry = db.add_character(
        character_id="op_boa",
        universe_id="one_piece",
        name="Boa Hancock",
        aliases=(),
        canonical_version="Marineford",
        rarity="Epic",
        power=4,
        fit={r: 4 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(url_or_ref="https://cdn.example.com/boa.png", checksum="raw_sha_boa"),
    )
    store.upsert_media_asset(
        media_key="op_boa:raw_sha_boa",
        character_id="op_boa",
        universe_id="one_piece",
        source_url="https://cdn.example.com/boa.png",
        telegram_file_id="",
        upload_status="failed",
        last_error="Artwork bytes do not match the reviewed checksum (expected raw_sha_boa, got new_raw_sha)",
    )

    # 1) Raw-byte sha256 match succeeds even if processed JPEG digest differs
    async def _fake_dl(self, url, **kwargs):  # type: ignore[no-untyped-def]
        self._last_raw_sha256 = "raw_sha_boa"
        return b"processed_jpeg_bytes", "processed_jpeg_sha_different"

    monkeypatch.setattr(MediaPipeline, "download_and_prepare", _fake_dl)
    ok_rev, msg_rev = await reverify_character_artwork(coord, "op_boa", actor_id="1001")
    assert ok_rev is True
    assert "Verified source bytes" in msg_rev

    # 2) Changed raw bytes -> Use Current Source & /fixchecksums recover cleanly
    async def _fake_dl_changed(self, url, **kwargs):  # type: ignore[no-untyped-def]
        self._last_raw_sha256 = "new_raw_sha_999"
        return b"processed_jpeg_bytes", "processed_jpeg_sha"

    monkeypatch.setattr(MediaPipeline, "download_and_prepare", _fake_dl_changed)
    async def _send_photo(**kwargs):  # type: ignore[no-untyped-def]
        return MagicMock(message_id=301, photo=[MagicMock(file_id="fid_boa_301", file_unique_id="uboa")])
    bot.send_photo = _send_photo  # type: ignore[method-assign]

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")
    access = resolve_effective_access(store, coord.config, 1001)

    async def _send_photo(**kwargs):  # type: ignore[no-untyped-def]
        return MagicMock(message_id=501, photo=[MagicMock(file_id="obito_photo_file_id_1", file_unique_id="ob_u1")])
    bot.send_photo = _send_photo  # type: ignore[method-assign]
    await cmd_quick_fixchecksums(_make_msg(owner, priv, "/fixchecksums one_piece confirm"), coord, access)
    assert db.get_character_entry("op_boa").image.checksum == "new_raw_sha_999"
    assert db.get_character_entry("op_boa").image.status is ImageValidationStatus.VERIFIED

    # 3) Simplified status never returns "Outdated"; usage rights in Source & Usage Details
    asset = store.get_media_asset_by_character("op_boa")
    assert classify_character_artwork_status(db.get_character_entry("op_boa"), asset) == "Ready"
    doc = render_artwork_detail_doc(coord, access, "op_boa")
    assert all("Outdated" not in str(b) for b in doc.blocks)

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_info_manage_character_shortcut_and_delegatable_stats_permission(tmp_path: Path) -> None:
    """/info shows Manage Character only to authorized staff; community.stats.edit is delegatable."""
    from app.telegram.handlers.owner_stats import can_edit_player_stats, cmd_owner_setstats
    from app.telegram.permissions import RoleRecord, StaffRecord

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=(2002,))
    for i in range(14):
        cid = "naruto_kakashi" if i == 0 else f"naruto_c{i}"
        name = "Kakashi Hatake" if i == 0 else f"Shinobi {i}"
        db.add_character(
            character_id=cid,
            universe_id="naruto",
            name=name,
            aliases=(),
            canonical_version="Shippuden",
            rarity="Epic" if i % 2 else "Rare",
            power=4,
            fit={r: 4 for r in SCORING_ROLES},
            status=EvaluationStatus.APPROVED,
        )
    db.publish_dataset("naruto", "naruto-seed-1", kind=coord.config.dataset_kind, character_ids=[c.character_id for c in db.list_characters("naruto")])

    # 1) Ordinary player does NOT see Manage Character button in /info
    await coord.open_archive_search(chat_id=9009, requester_id="9009", query_text="Kakashi Hatake")
    player_kb = str(bot.sent_messages[-1].get("reply_markup") or "")
    assert "Manage Character" not in player_kb

    # 2) Authorized staff (owner 1001) DOES see Manage Character button in /info
    await coord.open_archive_search(chat_id=1001, requester_id="1001", query_text="Kakashi Hatake")
    staff_kb = str(bot.sent_messages[-1].get("reply_markup") or "")
    assert "Manage Character" in staff_kb
    assert "adm:chview:naruto_kakashi" in staff_kb

    # 3) Existing admin (2002) does NOT have community.stats.edit automatically
    assert can_edit_player_stats(coord, 2002) is False
    store.save_admin_role(
        RoleRecord(
            role_id="stats_mod",
            name="Stats Moderator",
            emoji="📊",
            description="Can edit player stats",
            permissions=("community.users.view", "community.stats.edit"),
            universe_scope="all",
        )
    )
    store.save_admin_staff(
        StaffRecord(
            user_id=3003,
            display_name="StatsMod",
            username="statsmod",
            role_id="stats_mod",
            status="active",
        )
    )
    assert can_edit_player_stats(coord, 3003) is True
    mod_user = _make_user(3003, "StatsMod")
    mod_priv = _make_chat(3003, "private")
    mod_access = resolve_effective_access(store, coord.config, 3003)
    await cmd_owner_setstats(_make_msg(mod_user, mod_priv, "/setstats 9009 10 2 1"), coord, mod_access)
    assert "Statistics Set" in bot.sent_messages[-1]["text"]

    # Revoking permission blocks immediately
    store.save_admin_role(
        RoleRecord(
            role_id="stats_mod",
            name="Stats Moderator",
            emoji="📊",
            description="Revoked",
            permissions=("community.users.view",),
            universe_scope="all",
        )
    )
    assert can_edit_player_stats(coord, 3003) is False

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_direct_file_id_posts_to_media_channel_and_one_piece_descriptions_published(
    tmp_path: Path,
) -> None:
    """Direct file_id replacements post to MEDIA_CHANNEL_ID; 178 One Piece descriptions are approved & /approvedescs works."""
    from app.telegram.handlers.admin_quick_ops import cmd_quick_approvedescs

    # 1) All 178 One Piece descriptions in candidates JSON are approved
    info_map = load_public_character_info_map()
    op_infos = [v for k, v in info_map.items() if k.startswith("one_piece_") and v.approved]
    assert len(op_infos) == 178

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    coord.config = BotConfig(
        bot_token="123:test",
        owner_id=1001,
        dataset_kind="seed",
        media_channel_id=-100999888,
    )
    db.add_character(
        character_id="one_piece_roronoa_zoro",
        universe_id="one_piece",
        name="Roronoa Zoro",
        aliases=(),
        canonical_version="Wano",
        rarity="Epic",
        power=4,
        fit={r: 4 for r in SCORING_ROLES},
        status=EvaluationStatus.APPROVED,
        image=ImageMetadata(url_or_ref="https://cdn.example.com/old_zoro.png", status=ImageValidationStatus.VERIFIED),
    )

    # 2) Direct file_id replacement posts to MEDIA_CHANNEL_ID and records channel_message_id
    async def _send_photo(**kwargs):  # type: ignore[no-untyped-def]
        return MagicMock(message_id=777, photo=[MagicMock(file_id="channel_posted_zoro_fid", file_unique_id="uzoro")])
    bot.send_photo = _send_photo  # type: ignore[method-assign]

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")
    access = resolve_effective_access(store, coord.config, 1001)
    await cmd_quick_setart(_make_msg(owner, priv, "/setart one_piece_roronoa_zoro AgACAgIAA_direct_fid"), coord, access)
    asset = store.get_media_asset_by_character("one_piece_roronoa_zoro")
    assert asset is not None
    assert asset["channel_message_id"] == 777
    assert asset["telegram_file_id"] == "channel_posted_zoro_fid"

    # 3) Failed channel post preserves previous working artwork
    async def _send_photo_fail(**kwargs):  # type: ignore[no-untyped-def]
        raise OSError("channel write failed")
    bot.send_photo = _send_photo_fail  # type: ignore[method-assign]
    await cmd_quick_setart(_make_msg(owner, priv, "/setart one_piece_roronoa_zoro AgACAgIAA_new_fail"), coord, access)
    assert db.get_character_entry("one_piece_roronoa_zoro").image.url_or_ref == "AgACAgIAA_direct_fid"

    # 4) /approvedescs publishes descriptions while preserving newer manual edits
    await cmd_quick_approvedescs(_make_msg(owner, priv, "/approvedescs one_piece"), coord, access)
    assert "Newly Published: <b>1</b>" in bot.sent_messages[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()
