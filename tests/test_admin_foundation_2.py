"""Tests for Kayi Arena Admin Foundation 2.0 (Rich Messages, RBAC, Staff, Security)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from aiogram.types import CallbackQuery, Chat, Message, User

from app.database import CharacterDatabase
from app.matches import MatchManager
from app.persistence.store import SCHEMA_VERSION, SqliteMatchStore
from app.telegram.config import BotConfig
from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.handlers.admin import (
    _render_dashboard,
    cmd_admin,
    handle_admin_callback,
    handle_admin_input,
)
from app.telegram.permissions import (
    ALL_PERMISSION_KEYS,
    ASSIGNABLE_PERMISSION_KEYS,
    LEGACY_ADMIN_PERMISSION_KEYS,
    PERMISSION_REGISTRY,
    RoleRecord,
    StaffRecord,
    resolve_effective_access,
    sanitize_role_permissions,
)
from app.telegram.rich_messages import (
    RichButton,
    RichCollapsibleSection,
    RichDocument,
    RichExpandableQuote,
    RichParagraph,
    RichTable,
    installed_aiogram_version,
    supports_native_rich_messages,
)
from app.telegram.safe_api import edit_rich_message_safe, send_rich_message_safe
from app.telegram.service import ArenaTelegramCoordinator
from tests.test_admin_operations import MockAdminBot


def _btn_style(btn: object) -> str | None:
    return getattr(btn, "style", None) or (getattr(btn, "model_extra", None) or {}).get("style")


def _make_user(uid: int, name: str = "User") -> MagicMock:
    u = MagicMock(spec=User)
    u.id = uid
    u.full_name = name
    u.username = f"u{uid}"
    return u


def _make_chat(cid: int, ctype: str = "private") -> MagicMock:
    c = MagicMock(spec=Chat)
    c.id = cid
    c.type = ctype
    return c


def _make_query(bot: MockAdminBot, user: User, chat: Chat, data: str, msg_id: int = 101) -> MagicMock:
    q = MagicMock(spec=CallbackQuery)
    q.id = "cbq-test"
    q.from_user = user
    q.data = data
    q.message = MagicMock(spec=Message)
    q.message.chat = chat
    q.message.message_id = msg_id

    async def _answer(text: str | None = None, show_alert: bool = False) -> bool:
        bot.callback_answers.append({"text": text, "show_alert": show_alert})
        return True

    q.answer = _answer
    return q


def _make_msg(user: User, chat: Chat, text: str = "") -> MagicMock:
    m = MagicMock(spec=Message)
    m.from_user = user
    m.chat = chat
    m.text = text
    m.video = None
    m.photo = None
    return m


def _setup_env(tmp_path: Path, *, admin_ids: tuple[int, ...] = (2002,)) -> tuple[CharacterDatabase, SqliteMatchStore, MockAdminBot, ArenaTelegramCoordinator]:
    db = CharacterDatabase(tmp_path / "chars.sqlite3")
    db.create_universe("naruto", "Naruto")
    db.create_universe("one_piece", "One Piece")
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    manager = MatchManager(db, store=store)
    bot = MockAdminBot()
    cfg = BotConfig(
        bot_token="123456:TESTTOKEN",
        owner_id=1001,
        admin_ids=admin_ids,
    )
    coord = ArenaTelegramCoordinator(bot=bot, db=db, manager=manager, config=cfg, store=store)
    return db, store, bot, coord


def test_rich_messages_rendering_limits_and_fallback() -> None:
    assert installed_aiogram_version()
    assert isinstance(supports_native_rich_messages(), bool)

    doc = RichDocument(
        title="Roles Overview",
        subtitle="Compact layout",
        blocks=(
            RichParagraph("Custom roles default to denied.", bold_label="Policy"),
            RichTable(headers=("Role", "Perms"), rows=(("Mod", "4/20"),)),
            RichExpandableQuote("Line 1\nLine 2", label="Effective Preview"),
            RichCollapsibleSection(
                summary="Universes",
                count_label="1/2",
                expanded=True,
                toggle_callback="adm:rcat:r1:universes",
                blocks=(RichParagraph("Toggle below"),),
                embedded_buttons=((RichButton("Grant All", callback_data="adm:rgrant:r1:universes", style=STYLE_SUCCESS),),),
            ),
            RichCollapsibleSection(
                summary="Matches",
                count_label="0/2",
                expanded=False,
                toggle_callback="adm:rcat:r1:matches",
                embedded_buttons=((RichButton("Hidden When Collapsed", callback_data="adm:hidden"),),),
            ),
        ),
        footer_buttons=((RichButton("« Back", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )

    text, markup, _media = doc.render_conventional()
    assert "<b>𝐑𝐨𝐥𝐞𝐬 𝐎𝐯𝐞𝐫𝐯𝐢𝐞𝐰</b>" in text
    assert "<blockquote expandable>" in text
    assert "• <b>Mod:</b> 4/20" in text
    assert markup is not None
    all_btns = [b for row in markup.inline_keyboard for b in row]
    labels = [b.text for b in all_btns]
    assert "Grant All" in labels
    assert "Hidden When Collapsed" not in labels
    assert labels[-1] == "« Back"
    assert _btn_style(all_btns[-1]) == STYLE_PRIMARY

    native_html = doc.render_native_html()
    assert "<details open>" in native_html
    assert "<tg-button-row>" in native_html
    assert '<tg-button type="callback_data" data="adm:rgrant:r1:universes" style="success">Grant All</tg-button>' in native_html
    assert '<tg-button callback=' not in native_html
    assert "<table>" in native_html

    from aiogram.types import InputRichMessage
    rich_obj = doc.to_aiogram_input_rich_message()
    assert isinstance(rich_obj, InputRichMessage)
    assert rich_obj.html == native_html

    url_btn = RichButton("Docs", url="https://example.com", style=STYLE_PRIMARY)
    assert url_btn.to_native_html() == '<tg-button type="url" url="https://example.com" style="primary">Docs</tg-button>'

    multi = RichDocument(
        title="Guide",
        blocks=(
            RichParagraph("Line 1\nLine 2\n\nLine 3"),
            RichExpandableQuote("1. Step one\n2. Step two", label="Checklist"),
        ),
    )
    m_html = multi.render_native_html()
    assert "<p>Line 1<br/>Line 2</p><p>Line 3</p>" in m_html
    assert "<p><b>Checklist</b></p><blockquote expandable>1. Step one<br/>2. Step two</blockquote>" in m_html

    with pytest.raises(ValueError, match="64 bytes"):
        RichButton("Too long", callback_data="x" * 65).to_inline_button()


@pytest.mark.asyncio
async def test_rich_message_safe_send_and_edit_fallback() -> None:
    bot = MockAdminBot()
    doc = RichDocument(
        title="Test Rich",
        blocks=(
            RichCollapsibleSection(
                summary="Details",
                expanded=True,
                blocks=(RichParagraph("Hello"),),
                embedded_buttons=((RichButton("Action", callback_data="adm:act"),),),
            ),
        ),
        footer_buttons=((RichButton("Close", callback_data="adm:close", style=STYLE_DANGER),),),
    )
    sent = await send_rich_message_safe(bot, chat_id=1001, document=doc, prefer_native=True, reply_to_message_id=42)
    assert sent is not None
    assert len(bot.sent_rich_messages) == 1
    assert "<details open>" in bot.sent_rich_messages[0]["rich_message"].html
    assert '<tg-button type="callback_data" data="adm:act">Action</tg-button>' in bot.sent_rich_messages[0]["rich_message"].html

    # Verify native send/edit kwargs strictly match real aiogram 3.34.0 Bot signatures
    import inspect
    from aiogram import Bot
    from aiogram.types import ReplyParameters

    send_sig = inspect.signature(Bot.send_rich_message)
    send_sig.bind(None, **bot.sent_rich_messages[0])
    assert isinstance(bot.sent_rich_messages[0]["reply_parameters"], ReplyParameters)
    assert bot.sent_rich_messages[0]["reply_parameters"].message_id == 42

    ok = await edit_rich_message_safe(bot, chat_id=1001, message_id=1, document=doc, prefer_native=True)
    assert ok is True
    assert len(bot.edited_rich_messages) == 1
    assert "rich_message" in bot.edited_rich_messages[0]
    edit_sig = inspect.signature(Bot.edit_message_text)
    edit_sig.bind(None, **bot.edited_rich_messages[0])

    # Verify fallback logs and succeeds if native send_rich_message fails
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.methods import SendMessage

    async def _fail_rich(**_kwargs):
        raise TelegramBadRequest(method=SendMessage(chat_id=1001, text="x"), message="Rich unsupported")

    bot.send_rich_message = _fail_rich  # type: ignore[method-assign]
    fallback_sent = await send_rich_message_safe(bot, chat_id=1001, document=doc)
    assert fallback_sent is not None
    assert len(bot.sent_messages) == 2


def test_rbac_registry_defaults_and_safe_admin_migration(tmp_path: Path) -> None:
    db, store, _bot, coord = _setup_env(tmp_path, admin_ids=(2002,))
    tables = {
        r[0]
        for r in store._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert {"admin_roles", "admin_staff"}.issubset(tables)

    # New/custom role defaults all permissions to denied; owner-only perms cannot be injected
    sanitized = sanitize_role_permissions(["universes.view", "access.roles.manage", "unknown.perm"])
    assert sanitized == ("universes.view",)
    assert "access.roles.manage" not in ASSIGNABLE_PERMISSION_KEYS
    assert "characters.archive" in PERMISSION_REGISTRY  # planned permission exists

    # Legacy configured ADMIN_IDS (2002) safely migrated without owner-only or planned perms
    access_2002 = resolve_effective_access(store, coord.config, 2002)
    assert access_2002.is_active is True
    assert access_2002.is_owner is False
    assert access_2002.permissions == LEGACY_ADMIN_PERMISSION_KEYS
    assert not access_2002.has("access.roles.manage")
    assert not access_2002.has("access.staff.manage")
    assert not access_2002.has("characters.archive")

    # Owner retains full access
    access_owner = resolve_effective_access(store, coord.config, 1001)
    assert access_owner.is_owner is True
    assert access_owner.permissions == ALL_PERMISSION_KEYS

    # Suspending or removing a migrated admin persists across restarts (not re-granted!)
    staff_2002 = store.get_admin_staff(2002)
    assert staff_2002 is not None
    store.save_admin_staff(
        StaffRecord(
            user_id=2002,
            display_name=staff_2002.display_name,
            username=None,
            role_id=staff_2002.role_id,
            status="suspended",
            expires_at=None,
            added_by=1001,
            created_at=staff_2002.created_at,
            updated_at=staff_2002.updated_at,
        )
    )
    store.close()
    reopened = SqliteMatchStore(tmp_path / "state.sqlite3")
    after_restart = resolve_effective_access(reopened, coord.config, 2002)
    assert after_restart.is_active is False
    assert "suspended" in after_restart.denial_reason.lower()
    reopened.close()
    db.close()


@pytest.mark.asyncio
async def test_owner_roles_staff_ui_preview_and_execution_time_enforcement(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    store.upsert_player_profile("3003", "Sakura", "sakura_op")

    owner = _make_user(1001, "Owner")
    staff_user = _make_user(3003, "Sakura")
    priv_owner = _make_chat(1001, "private")
    priv_staff = _make_chat(3003, "private")

    # 1. Owner opens System tab -> sees Roles & Permissions and Staff embedded in native Rich Message
    await handle_admin_callback(_make_query(bot, owner, priv_owner, "adm:tab:system"), coord)
    sys_html = bot.edited_messages[-1]["text"]
    assert "🛡️ Roles &amp; Permissions" in sys_html or "🛡️ Roles & Permissions" in sys_html
    assert "👥 Staff" in sys_html

    # 2. Owner creates a role from preset, renames it, scopes to one_piece only
    await handle_admin_callback(_make_query(bot, owner, priv_owner, "adm:rpreset:analyst"), coord)
    roles = store.list_admin_roles()
    assert len(roles) == 1
    rid = roles[0].role_id

    await handle_admin_callback(_make_query(bot, owner, priv_owner, f"adm:rname:{rid}"), coord)
    await handle_admin_input(_make_msg(owner, priv_owner, "OP Analyst"), coord)
    assert store.get_admin_role(rid).name == "OP Analyst"
    role_html = bot.sent_messages[-1]["text"]
    assert f"adm:rgrant:{rid}:" in role_html
    assert f"adm:rclear:{rid}:" in role_html
    assert f"adm:rperm:{rid}:" in role_html

    await handle_admin_callback(_make_query(bot, owner, priv_owner, f"adm:runivtog:{rid}:one_piece"), coord)
    role_updated = store.get_admin_role(rid)
    assert role_updated.universe_scope == "selected"
    assert role_updated.allowed_universes == ("one_piece",)

    # 3. Owner previews the role UI on dashboard, then exits preview
    await handle_admin_callback(_make_query(bot, owner, priv_owner, f"adm:rprev:{rid}"), coord)
    prev_text = bot.edited_messages[-1]["text"]
    assert "Previewing Role" in prev_text
    await handle_admin_callback(_make_query(bot, owner, priv_owner, "adm:rprev:exit"), coord)
    assert "Previewing Role" not in bot.edited_messages[-1]["text"]

    # 4. Owner assigns user 3003 to OP Analyst
    await handle_admin_callback(_make_query(bot, owner, priv_owner, f"adm:ssetrole:3003:{rid}"), coord)
    assert store.get_admin_staff(3003).role_id == rid

    # 5. Staff 3003 opens /admin -> personalized dashboard hides unauthorized buttons (maintenance, backup, roles, staff)
    await cmd_admin(_make_msg(staff_user, priv_staff, "/admin"), coord)
    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:tab:system"), coord)
    staff_sys_html = bot.edited_messages[-1]["text"]
    assert "🩺 Diagnostics" in staff_sys_html
    assert "🔧 Maintenance" not in staff_sys_html
    assert "🛡️ Roles &amp; Permissions" not in staff_sys_html and "🛡️ Roles & Permissions" not in staff_sys_html

    # 6. Server-side enforcement: 3003 cannot execute hidden maintenance, roles, or naruto universe callbacks
    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:maint"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]
    assert bot.callback_answers[-1]["show_alert"] is True

    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:roles"), coord)
    assert "protected bot owner" in bot.callback_answers[-1]["text"]

    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:chars:naruto:all:0"), coord)
    assert "Permission denied" in bot.callback_answers[-1]["text"]

    # Viewer without characters.approve cannot confirm approval; without media.sync cannot force-sync
    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:chconf:op_luffy"), coord)
    assert "characters.approve" in bot.callback_answers[-1]["text"]

    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:mupc:1"), coord)
    assert "media.sync" in bot.callback_answers[-1]["text"]

    # Allowed universe works
    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:chars:one_piece:all:0"), coord)
    assert "𝐨𝐧𝐞_𝐩𝐢𝐞𝐜𝐞" in bot.edited_messages[-1]["text"]

    # 7. Expiration check invalidates access at execution time
    st = store.get_admin_staff(3003)
    store.save_admin_staff(
        StaffRecord(
            user_id=st.user_id,
            display_name=st.display_name,
            username=st.username,
            role_id=st.role_id,
            status="active",
            expires_at=(datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
            added_by=1001,
            created_at=st.created_at,
            updated_at=st.updated_at,
        )
    )
    await handle_admin_callback(_make_query(bot, staff_user, priv_staff, "adm:tab:overview"), coord)
    assert "expired" in bot.callback_answers[-1]["text"].lower()

    # Audit log recorded denials and mutations
    audits = store.list_admin_audit_log(limit=20)
    actions = {a["action"] for a in audits}
    assert "role_created" in actions
    assert "staff_role_assigned" in actions
    assert "permission_denied" in actions

    await coord.shutdown()
    store.close()
    db.close()
