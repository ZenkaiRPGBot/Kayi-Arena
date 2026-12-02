"""Tests for Stage 5: Community Management & Support Center."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.persistence.store import SCHEMA_VERSION
from app.telegram.handlers.admin import handle_admin_callback, handle_admin_input
from app.telegram.handlers.admin_community import (
    create_support_ticket,
    get_active_user_restriction,
)
from app.telegram.permissions import RoleRecord, StaffRecord
from tests.test_admin_foundation_2 import _make_chat, _make_msg, _make_query, _make_user, _setup_env


@pytest.mark.asyncio
async def test_community_users_groups_moderation_and_support_center(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    assert SCHEMA_VERSION >= 9
    store.upsert_player_profile("8008", "LuffyPlayer", "luffy_p")
    store.upsert_known_chat("-100555", "supergroup", "Grand Line Arena")

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    # 1. Users directory -> inspect -> warn -> temporary restriction -> auto-expiration
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:comm:users"), coord)
    assert "LuffyPlayer" in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:comm:uwarn:8008"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Keep chat respectful"), coord)
    assert len(store.get_user_moderation("8008")["warnings"]) == 1

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:comm:urest:8008:ranked_only:7"), coord)
    rtype, _reason = get_active_user_restriction(coord, "8008")
    assert rtype == "ranked_only"

    # Simulate expiration -> clears automatically
    store.save_user_moderation(
        "8008",
        restriction_type="ranked_only",
        restricted_until=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
    )
    assert get_active_user_restriction(coord, "8008") == ("none", "")

    # 2. Groups directory -> toggle settings
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:comm:groups"), coord)
    assert "Grand Line Arena" in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:comm:gtog:-100555:ranked_enabled"), coord)
    assert store.get_group_settings("-100555")["ranked_enabled"] is False

    # 3. Support Center: create ticket -> anonymous reply -> resolve
    t = create_support_ticket(
        coord,
        user_id="8008",
        category="bug",
        subject="Draft timer froze",
        body="Timer stuck at 0s",
    )
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:comm:support:open"), coord)
    assert t["ticket_id"] in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, f"adm:comm:treply:{t['ticket_id']}"), coord)
    await handle_admin_input(_make_msg(owner, priv, "We have fixed the timer."), coord)
    assert "Kayi Arena Support" in bot.sent_messages[-2]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, f"adm:comm:tstat:{t['ticket_id']}:resolved"), coord)
    assert store.get_support_ticket(t["ticket_id"])["status"] == "resolved"

    # 4. RBAC: support-only staff cannot edit users or groups
    store.save_admin_role(
        RoleRecord(
            role_id="support_agent",
            name="Support Agent",
            emoji="🎫",
            description="Support only",
            permissions=("overview.view", "community.support.view"),
            universe_scope="all",
        )
    )
    store.save_admin_staff(
        StaffRecord(user_id=9009, display_name="Agent", username="agent", role_id="support_agent", status="active")
    )
    ag = _make_user(9009, "Agent")
    ap = _make_chat(9009, "private")
    await handle_admin_callback(_make_query(bot, ag, ap, "adm:comm:urest:8008:bot_access:0"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]
    await handle_admin_callback(_make_query(bot, ag, ap, "adm:comm:gtog:-100555:is_restricted"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()
