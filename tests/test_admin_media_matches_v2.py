"""Tests for Stage 4: Bulk Media Manager & Match Management."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.database import EvaluationStatus, ImageMetadata, ImageValidationStatus
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.handlers.admin import handle_admin_callback, handle_admin_input
from app.telegram.permissions import RoleRecord, StaffRecord
from tests.test_admin_foundation_2 import _make_chat, _make_msg, _make_query, _make_user, _setup_env


@pytest.mark.asyncio
async def test_media_manager_v2_sync_skip_cancel_resume_and_attribution(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    db.add_character(
        character_id="naruto_sasuke",
        universe_id="naruto",
        name="Sasuke Uchiha",
        canonical_version="Shippuden",
        rarity="Epic",
        power=4,
        fit={r: 3 for r in SCORING_ROLES},
        image=ImageMetadata(
            url_or_ref="https://example.com/sasuke.png",
            source_ref="Dattebayo CC-BY",
            status=ImageValidationStatus.VERIFIED,
        ),
        status=EvaluationStatus.APPROVED,
    )
    # Pre-cache naruto_sasuke as uploaded
    cache_key = coord.media_resolver._cache_key(db.get_character_entry("naruto_sasuke"), "https://example.com/sasuke.png")
    store.upsert_media_asset(
        media_key=cache_key,
        character_id="naruto_sasuke",
        universe_id="naruto",
        source_url="https://example.com/sasuke.png",
        telegram_file_id="cached_fid_sasuke",
        telegram_file_unique_id="uniq_sasuke",
        channel_id="-1001",
        bot_username="testbot",
        verification_status="verified",
        upload_status="uploaded",
        attribution="Dattebayo CC-BY",
    )

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:media"), coord)
    assert "Bulk Media Manager" in bot.edited_messages[-1]["text"]

    # Sync naruto skips already cached sasuke
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:med2:sync:naruto"), coord)
    assert "1 skipped" in bot.callback_answers[-1]["text"]

    # Cancel & Resume flow
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:med2:cancel"), coord)
    assert "cancelled" in bot.callback_answers[-1]["text"].lower()
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:med2:resume"), coord)
    assert "completed" in bot.callback_answers[-1]["text"].lower()

    # Attribution view
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:med2:attr:naruto"), coord)
    assert "Dattebayo CC-BY" in bot.edited_messages[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_match_management_v2_browse_search_inspect_terminate_and_rbac(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    for i in range(1, 21):
        db.add_character(
            character_id=f"naruto_m{i:02d}",
            universe_id="naruto",
            name=f"Fighter {i:02d}",
            canonical_version="Shippuden",
            rarity="Rare",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            image=ImageMetadata(url_or_ref=f"https://example.com/{i}.png", status=ImageValidationStatus.VERIFIED),
            status=EvaluationStatus.APPROVED,
        )
    db.publish_dataset("naruto", dataset_version="naruto-prod-m1", kind=DatasetKind.PRODUCTION)

    chl = (await coord.manager.create_challenge(challenger_id="101", universe_id="naruto", game_mode="ranked", chat_id="-1001")).challenge
    match = (await coord.manager.accept_challenge(challenge_id=chl.challenge_id, player_id="202")).match
    assert match is not None

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:matches"), coord)
    assert "Match Management (Active)" in bot.edited_messages[-1]["text"]
    assert match.match_id[:12] in bot.edited_messages[-1]["text"]

    # Search by player ID
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:m2:search"), coord)
    await handle_admin_input(_make_msg(owner, priv, "202"), coord)
    assert match.match_id[:12] in bot.sent_messages[-1]["text"]

    # Inspect match
    await handle_admin_callback(_make_query(bot, owner, priv, f"adm:m2:view:{match.match_id}"), coord)
    assert "naruto-prod-m1" in bot.edited_messages[-1]["text"]

    # RBAC: viewer cannot terminate
    store.save_admin_role(
        RoleRecord(
            role_id="match_viewer",
            name="Match Viewer",
            emoji="👁️",
            description="View matches only",
            permissions=("overview.view", "matches.view"),
            universe_scope="all",
        )
    )
    store.save_admin_staff(
        StaffRecord(user_id=7007, display_name="MViewer", username="mv", role_id="match_viewer", status="active")
    )
    mv = _make_user(7007, "MViewer")
    mp = _make_chat(7007, "private")
    await handle_admin_callback(_make_query(bot, mv, mp, f"adm:mterm:{match.match_id}"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    # Owner terminates -> moves to history
    await handle_admin_callback(_make_query(bot, owner, priv, f"adm:mtermc:{match.match_id}"), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:m2:tab:history:0"), coord)
    assert "Match Management (History)" in bot.edited_messages[-1]["text"]
    assert match.match_id[:12] in bot.edited_messages[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()
