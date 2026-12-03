"""Comprehensive tests for Owner-Controlled Admin Group Access."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.persistence.mongo_store import MongoMatchStore
from app.persistence.store import SCHEMA_VERSION, SqliteMatchStore
from app.telegram.config import BotConfig
from app.telegram.handlers.admin import (
    _render_dashboard_doc,
    cmd_admin,
    handle_admin_callback,
    handle_admin_input,
)
from app.telegram.handlers.admin_groups import (
    cmd_admingroups,
    cmd_allowadmin,
    cmd_denyadmin,
    handle_admin_groups_callback,
    handle_admin_groups_input,
    render_admin_groups_screen,
)
from app.telegram.handlers.admin_quick_spec import QUICK_SPEC_BY_CMD, is_command_authorized
from app.telegram.permissions import EffectiveAccess, RoleRecord, StaffRecord
from app.telegram.service import ArenaTelegramCoordinator

OWNER_ID = 10001
ADMIN_ID = 20002
STAFF_ID = 30003
MEMBER_ID = 40004
GROUP_ID = -1001234567890
OTHER_GROUP_ID = -1009876543210


def _make_coord(db_path: str | Path = ":memory:") -> tuple[ArenaTelegramCoordinator, SqliteMatchStore]:
    store = SqliteMatchStore(db_path)
    store.save_admin_role(
        RoleRecord(
            role_id="mod_role",
            name="Moderator",
            emoji="🛡️",
            description="Limited mod",
            permissions=frozenset({"overview.view", "community.users.view"}),
            universe_scope="all",
            allowed_universes=frozenset(),
        )
    )
    store.save_admin_staff(
        StaffRecord(
            user_id=STAFF_ID,
            display_name="StaffMod",
            username="staffmod",
            role_id="mod_role",
            status="active",
            added_by=OWNER_ID,
            created_at="2026-12-03T00:00:00Z",
            updated_at="2026-12-03T00:00:00Z",
        )
    )
    config = BotConfig(
        bot_token="123456:TESTTOKEN",
        owner_id=OWNER_ID,
        admin_ids=(OWNER_ID, ADMIN_ID),
    )
    bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=555)),
        edit_message_text=AsyncMock(),
        send_rich_message=AsyncMock(return_value=SimpleNamespace(message_id=777)),
        edit_message_rich_message=AsyncMock(),
        answer_callback_query=AsyncMock(),
    )
    coord = ArenaTelegramCoordinator(
        bot=bot,
        db=SimpleNamespace(
            list_universes=lambda **_kw: (),
            list_eligible_universes=lambda **_kw: (),
            list_characters=lambda *_a, **_kw: (),
        ),
        manager=SimpleNamespace(_matches={}),
        config=config,
        store=store,
    )
    return coord, store


def _msg(
    text: str,
    *,
    user_id: int = OWNER_ID,
    chat_id: int = OWNER_ID,
    chat_type: str = "private",
    chat_title: str = "Kayi Staff HQ",
) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        from_user=SimpleNamespace(id=user_id, first_name="User", last_name=None, username="user", is_bot=False),
        chat=SimpleNamespace(id=chat_id, type=chat_type, title=chat_title),
        sender_chat=None,
    )


def _cb(
    data: str,
    *,
    user_id: int = OWNER_ID,
    chat_id: int = GROUP_ID,
    chat_type: str = "supergroup",
    message_id: int = 777,
) -> SimpleNamespace:
    return SimpleNamespace(
        id="cb-1",
        data=data,
        from_user=SimpleNamespace(id=user_id, first_name="User", last_name=None, username="user", is_bot=False),
        message=SimpleNamespace(message_id=message_id, chat=SimpleNamespace(id=chat_id, type=chat_type)),
        answer=AsyncMock(),
    )


def _access(user_id: int, *, is_owner: bool = False, permissions: frozenset[str] = frozenset()) -> EffectiveAccess:
    return EffectiveAccess(
        user_id=user_id,
        is_owner=is_owner,
        is_active=True,
        role=None,
        permissions=permissions,
        universe_scope="all",
        allowed_universes=frozenset(),
    )


@pytest.mark.asyncio
async def test_owner_allow_deny_admingroups_and_persistence(tmp_path: Path) -> None:
    db_file = tmp_path / "admin_groups.sqlite3"
    coord, store = _make_coord(db_file)
    assert store.current_schema_version() == SCHEMA_VERSION >= 11

    owner_acc = _access(OWNER_ID, is_owner=True)
    admin_acc = _access(ADMIN_ID, is_owner=False, permissions=frozenset({"system.settings.edit"}))

    # Non-owner cannot manage allowlist
    await cmd_allowadmin(_msg("/allowadmin", user_id=ADMIN_ID, chat_id=GROUP_ID, chat_type="supergroup"), coord, admin_acc)
    assert coord.is_admin_group_allowed(GROUP_ID) is False
    await cmd_admingroups(_msg("/admingroups", user_id=ADMIN_ID), coord, admin_acc)

    # Owner allows current group
    await cmd_allowadmin(_msg("/allowadmin", user_id=OWNER_ID, chat_id=GROUP_ID, chat_type="supergroup", chat_title="Arena Staff"), coord, owner_acc)
    assert coord.is_admin_group_allowed(GROUP_ID) is True

    # Duplicate allow reports already allowed
    await cmd_allowadmin(_msg("/allowadmin", user_id=OWNER_ID, chat_id=GROUP_ID, chat_type="supergroup", chat_title="Arena Staff"), coord, owner_acc)
    assert "Already Allowed" in coord.bot.send_message.call_args.kwargs["text"]

    # Owner remotely allows another group and lists groups
    await cmd_allowadmin(_msg(f"/allowadmin {OTHER_GROUP_ID}", user_id=OWNER_ID), coord, owner_acc)
    await cmd_admingroups(_msg("/admingroups", user_id=OWNER_ID), coord, owner_acc)
    listed_txt = coord.bot.send_message.call_args.kwargs["text"]
    assert str(GROUP_ID) in listed_txt
    assert str(OTHER_GROUP_ID) in listed_txt
    assert "Arena Staff" in listed_txt

    # Persistence across restart
    store.close()
    reopened = SqliteMatchStore(db_file)
    assert reopened.is_admin_group_allowed(GROUP_ID) is True
    assert reopened.is_admin_group_allowed(OTHER_GROUP_ID) is True

    # Audit log recorded allowlist addition
    audits = reopened.list_admin_audit_log(limit=20)
    assert any(a["action"] == "admin_group_allowed" and a["target_id"] == str(GROUP_ID) for a in audits)
    reopened.close()


@pytest.mark.asyncio
async def test_group_admin_access_dashboard_ownership_and_revocation() -> None:
    coord, store = _make_coord()
    owner_acc = _access(OWNER_ID, is_owner=True)

    # Unauthorized group rejects /admin
    await cmd_admin(_msg("/admin", user_id=OWNER_ID, chat_id=GROUP_ID, chat_type="supergroup"), coord)
    assert "private chats and owner-authorized groups" in coord.bot.send_message.call_args.kwargs["text"]

    # Authorize group
    await cmd_allowadmin(_msg("/allowadmin", user_id=OWNER_ID, chat_id=GROUP_ID, chat_type="supergroup"), coord, owner_acc)

    # Ordinary member in authorized group is STILL denied!
    await cmd_admin(_msg("/admin", user_id=MEMBER_ID, chat_id=GROUP_ID, chat_type="supergroup"), coord)
    assert "Unauthorized" in coord.bot.send_message.call_args.kwargs["text"]

    # Existing Kayi Arena staff member CAN open /admin in authorized group
    await cmd_admin(_msg("/admin", user_id=STAFF_ID, chat_id=GROUP_ID, chat_type="supergroup"), coord)
    assert coord.get_admin_dashboard_owner(GROUP_ID, 777) == str(STAFF_ID)

    # Another user (even ADMIN_ID) cannot click STAFF_ID's group dashboard!
    cb_other = _cb("adm:tab:game", user_id=ADMIN_ID, chat_id=GROUP_ID, chat_type="supergroup", message_id=777)
    await handle_admin_callback(cb_other, coord)
    cb_other.answer.assert_awaited()
    assert "who opened this dashboard" in cb_other.answer.call_args.kwargs["text"]

    # Private audit records / backups blocked in group chats
    cb_audit = _cb("adm:sys:audit", user_id=STAFF_ID, chat_id=GROUP_ID, chat_type="supergroup", message_id=777)
    await handle_admin_callback(cb_audit, coord)
    assert "restricted to private chat" in cb_audit.answer.call_args.kwargs["text"]

    # Pending input flow works in authorized group, then is invalidated on /denyadmin
    coord.set_admin_input_state(str(STAFF_ID), "comm_usearch", "", chat_id=GROUP_ID)
    await cmd_denyadmin(_msg(f"/denyadmin {GROUP_ID}", user_id=OWNER_ID), coord, owner_acc)
    assert coord.get_admin_input_state(str(STAFF_ID)) is None
    assert coord.get_admin_dashboard_owner(GROUP_ID, 777) is None

    # Stale dashboard callback in revoked group is rejected
    cb_stale = _cb("adm:tab:overview", user_id=STAFF_ID, chat_id=GROUP_ID, chat_type="supergroup", message_id=777)
    await handle_admin_callback(cb_stale, coord)
    assert "private chats and owner-authorized groups" in cb_stale.answer.call_args.kwargs["text"]

    # Pending input in revoked group is ignored & cleared
    coord.set_admin_input_state(str(STAFF_ID), "comm_usearch", "", chat_id=GROUP_ID)
    await handle_admin_input(_msg("naruto", user_id=STAFF_ID, chat_id=GROUP_ID, chat_type="supergroup"), coord)
    assert coord.get_admin_input_state(str(STAFF_ID)) is None
    store.close()


@pytest.mark.asyncio
async def test_admin_ui_group_access_and_adminhelp_rbac() -> None:
    coord, store = _make_coord()
    owner_acc = _access(OWNER_ID, is_owner=True)
    admin_acc = _access(ADMIN_ID, is_owner=False, permissions=frozenset({"system.settings.edit"}))

    # System tab shows Admin Group Access to owner, not to regular admin
    dash_owner = _render_dashboard_doc(coord, tab="system", user_id=OWNER_ID)
    dash_admin = _render_dashboard_doc(coord, tab="system", user_id=ADMIN_ID)
    assert any("adm:agrp" == b.callback_data for blk in dash_owner.blocks for row in getattr(blk, "embedded_buttons", ()) for b in row)
    assert not any("adm:agrp" == b.callback_data for blk in dash_admin.blocks for row in getattr(blk, "embedded_buttons", ()) for b in row)

    # Non-owner blocked from UI callback & input
    cb_denied = _cb("adm:agrp", user_id=ADMIN_ID, chat_id=ADMIN_ID, chat_type="private")
    await handle_admin_groups_callback(cb_denied, coord, admin_acc, "agrp", [])
    assert "Owner-only" in cb_denied.answer.call_args.kwargs["text"]

    # Owner adds group via UI input, then removes with confirmation
    cb_add = _cb("adm:agrp:add", user_id=OWNER_ID, chat_id=OWNER_ID, chat_type="private")
    await handle_admin_groups_callback(cb_add, coord, owner_acc, "agrp", ["add"])
    assert coord.get_admin_input_state(str(OWNER_ID)) == ("agrp_add", "")

    await handle_admin_groups_input(_msg(str(GROUP_ID), user_id=OWNER_ID), coord, owner_acc, "agrp_add", "")
    assert coord.is_admin_group_allowed(GROUP_ID) is True
    assert coord.get_admin_input_state(str(OWNER_ID)) is None

    screen = render_admin_groups_screen(coord)
    assert any(b.callback_data == f"adm:agrp:rem:{GROUP_ID}" for row in screen.top_buttons for b in row)

    cb_remc = _cb(f"adm:agrp:remc:{GROUP_ID}", user_id=OWNER_ID, chat_id=OWNER_ID, chat_type="private")
    await handle_admin_groups_callback(cb_remc, coord, owner_acc, "agrp", ["remc", str(GROUP_ID)])
    assert coord.is_admin_group_allowed(GROUP_ID) is False

    # /adminhelp specs are owner_only=True
    for cmd in ("allowadmin", "denyadmin", "admingroups"):
        spec = QUICK_SPEC_BY_CMD[cmd]
        assert spec.owner_only is True
        assert is_command_authorized(owner_acc, spec) is True
        assert is_command_authorized(admin_acc, spec) is False
    store.close()


def test_mongo_admin_allowed_groups_parity() -> None:
    class _FakeCollection:
        def __init__(self) -> None:
            self._docs: dict[str, dict] = {}

        def find_one(self, flt: dict) -> dict | None:
            return self._docs.get(str(flt.get("_id")))

        def find(self, _flt: dict | None = None) -> list[dict]:
            return list(self._docs.values())

        def replace_one(self, flt: dict, doc: dict, upsert: bool = False) -> None:
            _ = upsert
            self._docs[str(flt.get("_id"))] = dict(doc)

        def delete_one(self, flt: dict) -> SimpleNamespace:
            existed = self._docs.pop(str(flt.get("_id")), None) is not None
            return SimpleNamespace(deleted_count=1 if existed else 0)

    class _FakeDb:
        def __init__(self) -> None:
            self._cols: dict[str, _FakeCollection] = {}

        def __getitem__(self, name: str) -> _FakeCollection:
            return self._cols.setdefault(name, _FakeCollection())

    mstore = MongoMatchStore.__new__(MongoMatchStore)
    mstore._db = _FakeDb()
    assert mstore.allow_admin_group(GROUP_ID, title="Arena HQ", added_by=str(OWNER_ID)) is True
    assert mstore.allow_admin_group(GROUP_ID, title="Arena HQ", added_by=str(OWNER_ID)) is False
    assert mstore.is_admin_group_allowed(GROUP_ID) is True
    assert len(mstore.list_admin_allowed_groups()) == 1
    assert mstore.deny_admin_group(GROUP_ID) is True
    assert mstore.is_admin_group_allowed(GROUP_ID) is False
