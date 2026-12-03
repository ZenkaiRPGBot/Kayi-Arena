"""Tests for One Piece media failure diagnostics (/mediafailed, View Failures, retry1) and authorized group commands."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from aiogram.types import Chat, Message, Update, User

from app.database import CharacterDatabase, ImageMetadata, ImageValidationStatus
from app.matches import MatchManager
from app.persistence.mongo_store import MongoMatchStore
from app.persistence.store import SqliteMatchStore
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.bot import create_dispatcher
from app.telegram.config import BotConfig
from app.telegram.handlers.admin_media_matches import (
    handle_media_match_callback,
    render_media_failures_doc,
    render_media_manager_v2,
)
from app.telegram.handlers.admin_quick_spec import QUICK_SPEC_BY_CMD, render_admin_help_detail_doc
from app.telegram.media import MediaPipeline, categorize_media_error
from app.telegram.permissions import EffectiveAccess, RoleRecord, StaffRecord

OWNER_ID = 1001
STAFF_ID = 2002
MEMBER_ID = 3003
ALLOWED_GROUP = -100111222333
UNALLOWED_GROUP = -100999888777


class _BotStub:
    def __init__(self) -> None:
        self.id = 999999
        self.sent: list[dict] = []
        self.edited: list[dict] = []
        self.docs: list[dict] = []
        self._mid = 500

    async def send_message(self, **kwargs):
        self._mid += 1
        self.sent.append(kwargs)
        return SimpleNamespace(message_id=self._mid)

    async def send_rich_message(self, **kwargs):
        self._mid += 1
        self.sent.append(kwargs)
        return SimpleNamespace(message_id=self._mid)

    async def edit_message_text(self, **kwargs):
        self.edited.append(kwargs)
        return SimpleNamespace(message_id=kwargs.get("message_id", 1))

    async def send_document(self, **kwargs):
        self.docs.append(kwargs)
        return SimpleNamespace(message_id=900)

    async def answer_callback_query(self, **kwargs):
        return True

    async def get_chat(self, chat_id):
        return SimpleNamespace(id=chat_id)


def _upd(uid: int, *, chat_id: int, chat_type: str, user_id: int, text: str) -> Update:
    return Update(
        update_id=uid,
        message=Message(
            message_id=100 + uid,
            date=1_700_000_000 + uid,
            chat=Chat(id=chat_id, type=chat_type, title="Group" if chat_type != "private" else None),
            from_user=User(id=user_id, is_bot=False, first_name=f"U{user_id}"),
            text=text,
        ),
    )


def _setup(tmp_path: Path):
    db = CharacterDatabase(tmp_path / "chars.sqlite3")
    db.create_universe("one_piece", "One Piece", active=True)
    for i in range(7):
        db.add_character(
            character_id=f"op_{i}",
            universe_id="one_piece",
            name=f"Pirate {i}",
            canonical_version="Base",
            rarity="Rare",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            image=ImageMetadata(url_or_ref=f"https://example.com/op_{i}.png", status=ImageValidationStatus.PENDING),
        )
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    store.save_admin_role(
        RoleRecord(
            role_id="ops_mod",
            name="OpsMod",
            emoji="🛡️",
            description="Media and audit",
            permissions=frozenset({"media.view", "media.sync", "media.edit", "overview.audit.view", "system.backup.export", "community.users.view"}),
            universe_scope="all",
            allowed_universes=frozenset(),
        )
    )
    store.save_admin_staff(
        StaffRecord(
            user_id=STAFF_ID,
            display_name="StaffMod",
            username="staffmod",
            role_id="ops_mod",
            status="active",
            added_by=OWNER_ID,
            created_at="2026-12-03T00:00:00Z",
            updated_at="2026-12-03T00:00:00Z",
        )
    )
    bot = _BotStub()
    cfg = BotConfig(bot_token="123:test", owner_id=OWNER_ID, admin_ids=(OWNER_ID,), media_channel_id=-100555)
    mgr = MatchManager(db, dataset_kind=DatasetKind.TEST, store=store)
    dp, coord = create_dispatcher(bot=bot, config=cfg, db=db, manager=mgr, store=store)
    return db, store, bot, dp, coord


def test_error_categorization_and_store_failed_listing(tmp_path: Path) -> None:
    assert categorize_media_error("HTTP 429 downloading media.")[0] == "Rate Limited"
    assert categorize_media_error("Media download timed out.")[0] == "Transient Network / Server"
    assert categorize_media_error("HTTP 403 downloading media.")[0] == "Access Denied (HTTP 403)"
    assert categorize_media_error("Artwork bytes do not match the reviewed checksum")[0] == "Checksum Mismatch"

    _db, store, _bot, _dp, _coord = _setup(tmp_path)
    store.upsert_media_asset(
        media_key="op_0:https://example.com/op_0.png",
        character_id="op_0",
        universe_id="one_piece",
        source_url="https://example.com/op_0.png",
        telegram_file_id="",
        upload_status="failed",
        last_error="HTTP 403 downloading media.",
    )
    store.upsert_media_asset(
        media_key="op_1:https://example.com/op_1.png",
        character_id="op_1",
        universe_id="one_piece",
        source_url="https://example.com/op_1.png",
        telegram_file_id="tg_ok",
        upload_status="uploaded",
        last_error="",
    )
    failed = store.list_failed_media_assets(universe_id="one_piece")
    assert len(failed) == 1
    assert failed[0]["character_id"] == "op_0"
    assert failed[0]["last_error"] == "HTTP 403 downloading media."
    store.close()


def test_mongo_list_failed_media_assets_parity() -> None:
    class _Col:
        def __init__(self):
            self.docs = {}

        def find(self, flt: dict):
            return [d for d in self.docs.values() if all(d.get(k) == v for k, v in flt.items())]

    class _Db:
        def __init__(self):
            self.cols = {"media_assets": _Col()}

        def __getitem__(self, name):
            return self.cols.setdefault(name, _Col())

    m = MongoMatchStore.__new__(MongoMatchStore)
    m._db = _Db()
    m._db["media_assets"].docs["k1"] = {
        "_id": "k1",
        "character_id": "op_0",
        "universe_id": "one_piece",
        "upload_status": "failed",
        "last_error": "HTTP 404 downloading media.",
        "updated_at": "2026-12-03T00:00:00Z",
    }
    res = m.list_failed_media_assets(universe_id="one_piece")
    assert len(res) == 1 and res[0]["character_id"] == "op_0"


@pytest.mark.asyncio
async def test_mediafailed_ui_pagination_and_single_retry(tmp_path: Path) -> None:
    _db, store, bot, dp, coord = _setup(tmp_path)
    errors = [
        "HTTP 403 downloading media.",
        "HTTP 429 downloading media.",
        "Media download timed out.",
        "Artwork bytes do not match the reviewed checksum",
        "HTTP 404 downloading media.",
        "Unexpected content-type: text/html",
        "Media download timed out.",
    ]
    for i, err in enumerate(errors):
        store.upsert_media_asset(
            media_key=f"op_{i}:https://example.com/op_{i}.png",
            character_id=f"op_{i}",
            universe_id="one_piece",
            source_url=f"https://example.com/op_{i}.png",
            telegram_file_id="",
            upload_status="failed",
            last_error=err,
        )

    owner_acc = EffectiveAccess(
        user_id=OWNER_ID, is_owner=True, is_active=True, role=None, permissions=frozenset(), universe_scope="all", allowed_universes=frozenset()
    )
    mgr_doc = render_media_manager_v2(coord, owner_acc)
    assert any(b.callback_data == "adm:med2:fail:one_piece:0" for row in mgr_doc.top_buttons for b in row)

    fail_doc = render_media_failures_doc(coord, owner_acc, universe_id="one_piece", page=0)
    assert "7 failed" in fail_doc.subtitle
    assert any(b.callback_data == "adm:med2:fail:one_piece:1" for row in fail_doc.top_buttons for b in row)
    assert any(b.callback_data.startswith("adm:med2:retry1:op_0:") for row in fail_doc.top_buttons for b in row)

    # /mediafailed command works in private chat
    await dp.feed_update(bot, _upd(1, chat_id=OWNER_ID, chat_type="private", user_id=OWNER_ID, text="/mediafailed one_piece"))
    sent_repr = repr(bot.sent[-1].get("rich_message", bot.sent[-1].get("text", "")))
    assert "Media Failure Diagnostics" in sent_repr or "𝐌𝐞𝐝𝐢𝐚 𝐅𝐚𝐢𝐥𝐮𝐫𝐞 𝐃𝐢𝐚𝐠𝐧𝐨𝐬𝐭𝐢𝐜𝐬" in sent_repr

    # Retry individual character
    cb = SimpleNamespace(
        id="cb-r1",
        data="adm:med2:retry1:op_0:one_piece:0",
        from_user=User(id=OWNER_ID, is_bot=False, first_name="Owner"),
        message=SimpleNamespace(message_id=10, chat=SimpleNamespace(id=OWNER_ID, type="private")),
        answer=AsyncMock(),
    )
    with patch.object(MediaPipeline, "upload_character_media_detailed", AsyncMock(return_value=("tg_new_0", None))):
        handled = await handle_media_match_callback(cb, coord, owner_acc, "med2", ["retry1", "op_0", "one_piece", "0"])
    assert handled is True
    cb.answer.assert_awaited()
    store.close()


@pytest.mark.asyncio
async def test_transient_retry_on_429_and_timeout(tmp_path: Path) -> None:
    from io import BytesIO
    from PIL import Image

    _db, store, _bot, _dp, _coord = _setup(tmp_path)
    pipeline = MediaPipeline(store)
    buf = BytesIO()
    Image.new("RGB", (64, 64), (10, 20, 30)).save(buf, format="PNG")
    png_bytes = buf.getvalue()

    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, content=b"rate limited")
        if calls == 2:
            raise httpx.ConnectTimeout("transient timeout")
        return httpx.Response(200, headers={"content-type": "image/png"}, content=png_bytes)

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    with patch("app.telegram.media.asyncio.sleep", AsyncMock()):
        standardized, digest = await pipeline.download_and_prepare(
            "https://example.com/op_0.png",
            rarity="Rare",
            client=client,
            resolve_dns=False,
        )
    await client.aclose()
    assert calls == 3
    assert len(standardized) > 0 and len(digest) == 64
    store.close()


@pytest.mark.asyncio
async def test_centralized_group_command_policy_and_confidential_dm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _db, store, bot, dp, coord = _setup(tmp_path)

    # 1. Unauthorized group blocks /mediastatus, /mediafailed, /backup, /audit
    await dp.feed_update(bot, _upd(10, chat_id=UNALLOWED_GROUP, chat_type="supergroup", user_id=OWNER_ID, text="/mediastatus"))
    assert "owner-authorized admin group" in bot.sent[-1]["text"]

    # 2. Owner runs /allowadmin in ALLOWED_GROUP
    await dp.feed_update(bot, _upd(11, chat_id=ALLOWED_GROUP, chat_type="supergroup", user_id=OWNER_ID, text="/allowadmin"))
    assert coord.is_admin_group_allowed(ALLOWED_GROUP) is True

    # 3. Ordinary member in ALLOWED_GROUP is still denied
    await dp.feed_update(bot, _upd(12, chat_id=ALLOWED_GROUP, chat_type="supergroup", user_id=MEMBER_ID, text="/mediastatus"))
    assert "not authorized" in bot.sent[-1]["text"].lower()

    # 4. Authorized staff CAN run /mediastatus & /mediafailed in ALLOWED_GROUP
    await dp.feed_update(bot, _upd(13, chat_id=ALLOWED_GROUP, chat_type="supergroup", user_id=STAFF_ID, text="/mediastatus one_piece"))
    assert "Media Cache Status" in bot.sent[-1]["text"]

    # 5. Confidential /backup & /audit initiated in ALLOWED_GROUP deliver output to requester's DM, NOT group!
    await dp.feed_update(bot, _upd(14, chat_id=ALLOWED_GROUP, chat_type="supergroup", user_id=STAFF_ID, text="/backup"))
    assert bot.docs[-1]["chat_id"] == STAFF_ID
    assert "sent to your private chat" in bot.sent[-1]["text"]

    await dp.feed_update(bot, _upd(15, chat_id=ALLOWED_GROUP, chat_type="supergroup", user_id=STAFF_ID, text="/audit"))
    assert any(m["chat_id"] == STAFF_ID and "Recent Audit Events" in m.get("text", "") for m in bot.sent)
    assert bot.sent[-1]["chat_id"] == ALLOWED_GROUP and "sent to your private chat" in bot.sent[-1]["text"]

    # 6. /denyadmin revokes group command access immediately
    await dp.feed_update(bot, _upd(16, chat_id=ALLOWED_GROUP, chat_type="supergroup", user_id=OWNER_ID, text="/denyadmin"))
    assert coord.is_admin_group_allowed(ALLOWED_GROUP) is False
    await dp.feed_update(bot, _upd(17, chat_id=ALLOWED_GROUP, chat_type="supergroup", user_id=STAFF_ID, text="/mediastatus"))
    assert "owner-authorized admin group" in bot.sent[-1]["text"]

    # 7. /adminhelp reflects authorized group access & mediafailed
    assert "mediafailed" in QUICK_SPEC_BY_CMD
    help_doc = render_admin_help_detail_doc(
        EffectiveAccess(user_id=OWNER_ID, is_owner=True, is_active=True, role=None, permissions=frozenset(), universe_scope="all", allowed_universes=frozenset()),
        "mediafailed",
    )
    assert "authorized admin groups" in repr(help_doc.blocks).lower()
    store.close()
