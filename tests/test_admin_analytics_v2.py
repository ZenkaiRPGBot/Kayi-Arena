"""Tests for Stage 6: Overview, Analytics & Universal Search."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.database import EvaluationStatus, ImageMetadata, ImageValidationStatus
from app.scoring import SCORING_ROLES
from app.telegram.handlers.admin import handle_admin_callback, handle_admin_input
from app.telegram.permissions import RoleRecord, StaffRecord
from tests.test_admin_foundation_2 import _make_chat, _make_msg, _make_query, _make_user, _setup_env


@pytest.mark.asyncio
async def test_analytics_windows_universal_search_and_rbac(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    db.add_character(
        character_id="naruto_kakashi",
        universe_id="naruto",
        name="Kakashi Hatake",
        canonical_version="Part I",
        rarity="Epic",
        power=4,
        fit={r: 3 for r in SCORING_ROLES},
        image=ImageMetadata(url_or_ref="https://example.com/kakashi.png", status=ImageValidationStatus.VERIFIED),
        status=EvaluationStatus.APPROVED,
    )
    store.upsert_player_profile("111", "KakashiFan", "kfan")

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:stats"), coord)
    assert "𝐀𝐧𝐚𝐥𝐲𝐭𝐢𝐜𝐬 · 𝐀𝐥𝐥 𝐓𝐢𝐦𝐞" in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ov:win:7d"), coord)
    assert "𝐀𝐧𝐚𝐥𝐲𝐭𝐢𝐜𝐬 · 𝟕 𝐃𝐚𝐲𝐬" in bot.edited_messages[-1]["text"]

    # Universal search finds both character and user
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:ov:search"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Kakashi"), coord)
    srch_txt = bot.sent_messages[-1]["text"]
    assert "Kakashi Hatake" in srch_txt
    assert "KakashiFan" in srch_txt

    # RBAC: staff without overview.stats.view is denied
    store.save_admin_role(
        RoleRecord(
            role_id="no_stats",
            name="No Stats",
            emoji="🔒",
            description="No stats",
            permissions=("overview.view",),
            universe_scope="all",
        )
    )
    store.save_admin_staff(
        StaffRecord(user_id=9191, display_name="NoStats", username="ns", role_id="no_stats", status="active")
    )
    u = _make_user(9191, "NoStats")
    p = _make_chat(9191, "private")
    await handle_admin_callback(_make_query(bot, u, p, "adm:stats"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()
