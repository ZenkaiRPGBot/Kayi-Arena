"""Tests for Stage 3: Dynamic Universe Management."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.persistence.store import SCHEMA_VERSION
from app.telegram.handlers.admin import handle_admin_callback, handle_admin_input
from app.telegram.permissions import RoleRecord, StaffRecord
from tests.test_admin_foundation_2 import _make_chat, _make_msg, _make_query, _make_user, _setup_env


@pytest.mark.asyncio
async def test_dynamic_universe_lifecycle_weights_pool_archive_and_rbac(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    assert SCHEMA_VERSION >= 8

    owner = _make_user(1001, "Owner")
    priv = _make_chat(1001, "private")

    # 1. Open Universe Management home & create a new dynamic universe
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:univ"), coord)
    assert "Universe Management" in bot.edited_messages[-1]["text"]

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:create"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Bleach"), coord)
    bleach = db.get_universe("bleach")
    assert bleach.name == "Bleach"
    assert bleach.active is False

    # 2. Rename, emoji, aliases, canon guidelines, ranked/friendly toggles
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:rename:bleach"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Bleach: TYBW"), coord)
    assert db.get_universe("bleach").name == "Bleach: TYBW"

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:emoji:bleach"), coord)
    await handle_admin_input(_make_msg(owner, priv, "⚔️"), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:aliases:bleach"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Shinigami, Soul Society"), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:guide:bleach"), coord)
    await handle_admin_input(_make_msg(owner, priv, "Manga canon only."), coord)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:ranked:bleach"), coord)
    meta = store.get_universe_metadata("bleach")
    assert meta["emoji"] == "⚔️"
    assert meta["aliases"] == ["Shinigami", "Soul Society"]
    assert meta["canon_guidelines"] == "Manga canon only."
    assert meta["ranked_enabled"] is False

    # 3. Update rarity weights & min pool size (respecting MIN_POOL_SIZE)
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:weights:bleach"), coord)
    await handle_admin_input(_make_msg(owner, priv, "40 25 20 10 5"), coord)
    assert db.get_universe("bleach").rarity_weights["Common"] == 40.0

    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:pool:bleach"), coord)
    await handle_admin_input(_make_msg(owner, priv, "25"), coord)
    assert db.get_universe("bleach").min_pool_size == 25

    # 4. Archive & restore universe
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:arch:bleach"), coord)
    assert store.get_universe_metadata("bleach")["is_archived"] is True
    await handle_admin_callback(_make_query(bot, owner, priv, "adm:u2:unarch:bleach"), coord)
    assert store.get_universe_metadata("bleach")["is_archived"] is False

    # 5. RBAC: viewer without universes.create/edit/archive cannot mutate
    store.save_admin_role(
        RoleRecord(
            role_id="univ_viewer",
            name="Univ Viewer",
            emoji="👁️",
            description="View only",
            permissions=("overview.view", "universes.view"),
            universe_scope="selected",
            allowed_universes=("naruto",),
        )
    )
    store.save_admin_staff(
        StaffRecord(user_id=6006, display_name="UViewer", username="uv", role_id="univ_viewer", status="active")
    )
    uv = _make_user(6006, "UViewer")
    up = _make_chat(6006, "private")
    await handle_admin_callback(_make_query(bot, uv, up, "adm:u2:create"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]
    await handle_admin_callback(_make_query(bot, uv, up, "adm:u2:rename:naruto"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()
