"""Tests for Admin Quick Commands, Universal Target Resolution, Confirmations, /adminhelp, and User Identity Standard."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from aiogram.types import Chat, Message, MessageEntity, Update, User

from app.database import EvaluationStatus, ImageMetadata, ImageValidationStatus
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.bot import create_dispatcher
from app.telegram.config import BotConfig
from app.telegram.handlers.admin_quick_core import parse_duration_token
from app.telegram.identity import format_user_identity, format_user_link
from app.telegram.permissions import RoleRecord, StaffRecord
from app.telegram.ports import LeaderboardEntryView
from app.telegram.texts import render_leaderboard
from tests.test_admin_foundation_2 import _setup_env
from tests.test_admin_operations import _cb_upd


def _rich_msg_upd(
    update_id: int,
    *,
    chat_id: int,
    chat_type: str,
    user: User,
    text: str,
    reply_to_message: Message | None = None,
    entities: list[MessageEntity] | None = None,
) -> Update:
    return Update(
        update_id=update_id,
        message=Message(
            message_id=200 + update_id,
            date=1_700_000_000 + update_id,
            chat=Chat(id=chat_id, type=chat_type),
            from_user=user,
            text=text,
            reply_to_message=reply_to_message,
            entities=entities,
        ),
    )


def test_hyperlinked_identity_standard_escaping_and_leaderboard(tmp_path: Path) -> None:
    _db, store, _bot, coord = _setup_env(tmp_path, admin_ids=())
    u = User(id=4242, is_bot=False, first_name='Naruto <"Hero">', last_name="Uzumaki & Co")
    coord.register_user(u)

    ident = format_user_identity(4242, coordinator=coord, show_id=True)
    assert '<a href="tg://user?id=4242">Naruto &lt;&quot;Hero&quot;&gt; Uzumaki &amp; Co</a>' in ident
    assert "<code>4242</code>" in ident

    # Missing identity gracefully falls back
    missing = format_user_link("999999", None, show_id=True)
    assert '<a href="tg://user?id=999999">Unknown User</a>' in missing
    assert "<code>999999</code>" in missing

    # Leaderboard applies hyperlinked full display names
    lb_html = render_leaderboard(
        [LeaderboardEntryView(position=1, player_id="4242", display_name='Naruto <"Hero"> Uzumaki', rating=1500)],
        scope="g",
        requester_position=1,
        available=True,
    )
    assert '<a href="tg://user?id=4242">Naruto &lt;&quot;Hero&quot;&gt; Uzumaki</a>' in lb_html
    store.close()
    _db.close()


def test_duration_parser() -> None:
    assert parse_duration_token("30m") == (False, 1800, "30 minutes")
    assert parse_duration_token("12h") == (False, 43200, "12 hours")
    assert parse_duration_token("7d") == (False, 604800, "7 days")
    assert parse_duration_token("permanent") == (True, None, "permanent")
    assert parse_duration_token("invalid") is None


@pytest.mark.asyncio
async def test_quick_moderation_target_resolution_and_group_rules(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    dp, coord = create_dispatcher(
        bot=bot,
        config=coord.config,
        db=db,
        manager=coord.manager,
        store=store,
    )

    owner = User(id=1001, is_bot=False, first_name="Owner", last_name="One")
    player = User(id=5555, is_bot=False, first_name="Monkey D.", last_name="Luffy", username="strawhat")
    other = User(id=6666, is_bot=False, first_name="Roronoa", last_name="Zoro", username="mosshead")
    coord.register_user(player)
    coord.register_user(other)

    # 1. Reply-based moderation in group (omits target, defaults to 24h when duration omitted)
    replied = Message(
        message_id=99,
        date=1_700_000_001,
        chat=Chat(id=-10099, type="supergroup"),
        from_user=player,
        text="hello",
    )
    await dp.feed_update(
        bot,
        _rich_msg_upd(1, chat_id=-10099, chat_type="supergroup", user=owner, text="/restrict Spamming", reply_to_message=replied),
    )
    txt = bot.sent_messages[-1]["text"]
    assert "Monkey D. Luffy" in txt
    assert "24 hours" in txt
    assert bot.sent_messages[-1]["reply_markup"] is None

    # 2. Conflicting explicit target vs replied target is rejected
    await dp.feed_update(
        bot,
        _rich_msg_upd(2, chat_id=-10099, chat_type="supergroup", user=owner, text="/unrestrict @mosshead", reply_to_message=replied),
    )
    assert "Conflicting targets" in bot.sent_messages[-1]["text"]

    # 3. Unknown username is rejected without guessing
    await dp.feed_update(
        bot,
        _rich_msg_upd(3, chat_id=1001, chat_type="private", user=owner, text="/userinfo @nobody_known"),
    )
    assert "Unknown username" in bot.sent_messages[-1]["text"]

    # 4. Anonymous / channel reply is rejected safely
    anon_reply = Message(
        message_id=100,
        date=1_700_000_002,
        chat=Chat(id=-10099, type="supergroup"),
        sender_chat=Chat(id=-10099, type="supergroup", title="Channel"),
        text="anon",
    )
    await dp.feed_update(
        bot,
        _rich_msg_upd(4, chat_id=-10099, chat_type="supergroup", user=owner, text="/warn Test", reply_to_message=anon_reply),
    )
    assert "anonymous" in bot.sent_messages[-1]["text"].lower()

    # 5. Permanent restriction requires explicit confirmation; single-use prevents duplicate execution
    await dp.feed_update(
        bot,
        _rich_msg_upd(5, chat_id=1001, chat_type="private", user=owner, text="/restrict @strawhat permanent Cheating"),
    )
    confirm_msg = bot.sent_messages[-1]
    assert confirm_msg["reply_markup"] is not None
    cb_data = confirm_msg["reply_markup"].inline_keyboard[0][0].callback_data
    msg_id = 300 + len(bot.sent_messages)

    # Non-actor cannot click confirmation
    await dp.feed_update(bot, _cb_upd(6, chat_id=1001, chat_type="private", msg_id=msg_id, user=other, data=cb_data))
    assert "Only the initiating admin" in bot.callback_answers[-1]["text"]

    # Actor confirms -> executed
    await dp.feed_update(bot, _cb_upd(7, chat_id=1001, chat_type="private", msg_id=msg_id, user=owner, data=cb_data))
    assert "User Restricted" in bot.edited_messages[-1]["text"]
    assert store.get_user_moderation("5555")["restriction_type"] == "bot_access"

    # Duplicate click rejected
    await dp.feed_update(bot, _cb_upd(8, chat_id=1001, chat_type="private", msg_id=msg_id, user=owner, data=cb_data))
    assert "expired or already used" in bot.callback_answers[-1]["text"]

    # 6. Private-only /note blocked in group
    await dp.feed_update(
        bot,
        _rich_msg_upd(9, chat_id=-10099, chat_type="supergroup", user=owner, text="/note 5555 secret"),
    )
    assert "private chat" in bot.sent_messages[-1]["text"].lower()

    # 7. Group /id works for authorized staff
    await dp.feed_update(
        bot,
        _rich_msg_upd(10, chat_id=-10099, chat_type="supergroup", user=owner, text="/id", reply_to_message=replied),
    )
    assert "<code>5555</code>" in bot.sent_messages[-1]["text"]
    assert "<code>-10099</code>" in bot.sent_messages[-1]["text"]

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_staff_group_reply_private_confirmation_and_adminhelp_rbac(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    dp, coord = create_dispatcher(
        bot=bot,
        config=coord.config,
        db=db,
        manager=coord.manager,
        store=store,
    )

    owner = User(id=1001, is_bot=False, first_name="Owner", last_name="Admin")
    candidate = User(id=7777, is_bot=False, first_name="Nami", last_name="Navigator", username="nami")
    coord.register_user(candidate)

    # Create a limited custom role via /createrole + grant community.users.view
    store.save_admin_role(
        RoleRecord(
            role_id="mod_role",
            name="Moderator",
            emoji="🛡️",
            description="Mod role",
            permissions=("community.users.view", "community.users.edit"),
            universe_scope="all",
        )
    )

    # Owner replies in group with /promote Moderator -> confirmation sent privately to owner DM!
    replied = Message(
        message_id=50,
        date=1_700_000_005,
        chat=Chat(id=-10055, type="supergroup"),
        from_user=candidate,
        text="ready to help",
    )
    await dp.feed_update(
        bot,
        _rich_msg_upd(1, chat_id=-10055, chat_type="supergroup", user=owner, text="/promote Moderator", reply_to_message=replied),
    )
    dm_confirm = next(m for m in bot.sent_messages if m["chat_id"] == 1001 and m.get("reply_markup") is not None)
    assert "Nami Navigator" in dm_confirm["text"]
    cb_data = dm_confirm["reply_markup"].inline_keyboard[0][0].callback_data
    dm_msg_id = 300 + bot.sent_messages.index(dm_confirm) + 1
    await dp.feed_update(bot, _cb_upd(2, chat_id=1001, chat_type="private", msg_id=dm_msg_id, user=owner, data=cb_data))
    assert store.get_admin_staff(7777) is not None
    assert store.get_admin_staff(7777).role_id == "mod_role"

    # Candidate opens /adminhelp -> native Rich Message showing ONLY authorized commands (moderation), NOT /promote or /publish
    await dp.feed_update(
        bot,
        _rich_msg_upd(3, chat_id=7777, chat_type="private", user=candidate, text="/adminhelp"),
    )
    help_html = bot.sent_messages[-1]["text"]
    assert "<details>" in help_html
    assert "/restrict" in help_html
    assert "/promote" not in help_html
    assert "/publish" not in help_html

    # /adminhelp restrict shows detailed usage + reply example
    await dp.feed_update(
        bot,
        _rich_msg_upd(4, chat_id=7777, chat_type="private", user=candidate, text="/adminhelp restrict"),
    )
    assert "/restrict 7d Spamming" in bot.sent_messages[-1]["text"]

    # Unauthorized user blocked from /restrict and /adminhelp
    outsider = User(id=8888, is_bot=False, first_name="Outsider")
    await dp.feed_update(
        bot,
        _rich_msg_upd(5, chat_id=8888, chat_type="private", user=outsider, text="/restrict 7777"),
    )
    assert "not authorized" in bot.sent_messages[-1]["text"].lower()

    await coord.shutdown()
    store.close()
    db.close()


@pytest.mark.asyncio
async def test_content_staging_preserves_published_snapshot_and_publish_confirm(tmp_path: Path) -> None:
    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    db.add_character(
        character_id="naruto_test",
        universe_id="naruto",
        name="Naruto Uzumaki",
        canonical_version="Shippuden",
        rarity="Legendary",
        power=5,
        fit={r: 4 for r in SCORING_ROLES},
        image=ImageMetadata(url_or_ref="https://example.com/n.png", status=ImageValidationStatus.VERIFIED),
        status=EvaluationStatus.APPROVED,
    )
    for i in range(1, 14):
        db.add_character(
            character_id=f"naruto_fill_{i:02d}",
            universe_id="naruto",
            name=f"Shinobi {i:02d}",
            canonical_version="Shippuden",
            rarity="Rare",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            image=ImageMetadata(url_or_ref=f"https://example.com/{i}.png", status=ImageValidationStatus.VERIFIED),
            status=EvaluationStatus.APPROVED,
        )
    v1, _ = db.publish_dataset("naruto", dataset_version="naruto-v1", kind=DatasetKind.PRODUCTION)
    dp, coord = create_dispatcher(
        bot=bot,
        config=coord.config,
        db=db,
        manager=coord.manager,
        store=store,
    )
    owner = User(id=1001, is_bot=False, first_name="Owner")

    # Stage power change -> live character updated in draft/db, published snapshot v1 untouched!
    await dp.feed_update(
        bot,
        _rich_msg_upd(1, chat_id=1001, chat_type="private", user=owner, text="/setpower naruto_test 3"),
    )
    assert "Staged power" in bot.sent_messages[-1]["text"]
    snap = next(s for s in db.load_manifest("naruto-v1").records if s.character_id == "naruto_test")
    assert snap.power == 5

    # Production publish requires confirmation
    await dp.feed_update(
        bot,
        _rich_msg_upd(2, chat_id=1001, chat_type="private", user=owner, text="/publish naruto prod"),
    )
    assert "Confirm Production Publication" in bot.sent_messages[-1]["text"]
    assert bot.sent_messages[-1]["reply_markup"] is not None

    # /botstats works cleanly
    await dp.feed_update(
        bot,
        _rich_msg_upd(3, chat_id=1001, chat_type="private", user=owner, text="/botstats"),
    )
    assert "Bot Statistics" in bot.sent_messages[-1]["text"]

    # /richtest sends native InputRichMessage with table, details, colored buttons, quote, and runs native edit
    await dp.feed_update(
        bot,
        _rich_msg_upd(4, chat_id=1001, chat_type="private", user=owner, text="/richtest"),
    )
    assert len(bot.sent_rich_messages) >= 1
    assert len(bot.edited_rich_messages) >= 1
    rt_html = bot.edited_rich_messages[-1]["rich_message"].html
    assert "<table>" in rt_html
    assert "<details open>" in rt_html
    assert '<tg-button type="callback_data" data="admrichtest:blue" style="primary">Blue</tg-button>' in rt_html
    assert '<tg-button type="callback_data" data="admrichtest:green" style="success">Green</tg-button>' in rt_html
    assert '<tg-button type="callback_data" data="admrichtest:red" style="danger">Red</tg-button>' in rt_html
    assert "<blockquote expandable>" in rt_html

    await coord.shutdown()
    store.close()
    db.close()
