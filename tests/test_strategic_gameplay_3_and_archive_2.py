"""Comprehensive regression tests for Strategic Gameplay 3.0 & Character Archive 2.0."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.database.models import CharacterEntry, EvaluationStatus, ImageMetadata, ImageValidationStatus, SpeciesKind, Universe
from app.database.search import search_characters_offline
from app.database.browser import PublicUniverseSummary
from app.engine import PublicDraftView
from app.matches.models import (
    ManagedMatch,
    MatchDisplayState,
    MatchLifecycleStatus,
    MatchOutcomeReason,
    MatchOutcomeSummary,
)
from app.persistence.models import HistoricalMatchRecord, PlayerStatsSummary
from app.resolution import (
    DecidedBy,
    MatchOutcome,
    MatchResolutionSuccess,
    MatchupParticipant,
    MatchupWinner,
    ResolutionSummary,
    RoleMatchup,
)
from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.disclosure import (
    PublicCharacterInfo,
    VictoryMargin,
    classify_victory_margin,
    compute_role_and_margin_stats,
)
from app.telegram.keyboards import (
    build_archive_character_keyboard,
    build_archive_collection_keyboard,
    build_archive_home_keyboard,
    build_archive_universe_keyboard,
    build_detailed_results_keyboard,
    build_historical_breakdown_keyboard,
    build_profile_history_keyboard,
)
from app.telegram.texts import (
    render_archive_character_profile,
    render_archive_collection,
    render_archive_home,
    render_archive_universe,
    render_detailed_result_page,
    render_help_topic,
    render_historical_battle_breakdown,
    render_historical_match_details,
    render_match_results,
    render_profile_history,
    render_profile_statistics,
    render_revealed_character_card,
)


def _char(cid: str, name: str, rarity: str = "Rare", aliases: tuple[str, ...] = ()) -> CharacterEntry:
    return CharacterEntry(
        character_id=cid,
        universe_id="naruto",
        name=name,
        aliases=aliases,
        species=SpeciesKind.HUMAN,
        canonical_version="Shippuden",
        rarity=rarity,
        power=4,
        fit={"captain": 4, "strategist": 3, "attacker": 3, "tank": 2, "assassin": 2, "support": 2, "healer": 0},
        scores={"captain": 80, "strategist": 70, "attacker": 70, "tank": 60, "assassin": 60, "support": 60, "healer": 40},
        evidence=(),
        source_references=(),
        image=ImageMetadata(
            url_or_ref=f"https://example.com/{cid}.jpg",
            source_ref="test",
            mime_type="image/jpeg",
            width=512,
            height=512,
            checksum="abc",
            status=ImageValidationStatus.VERIFIED,
        ),
        status=EvaluationStatus.APPROVED,
        revision_ref="v1",
        scoring_version="SCORE-1.0",
        created_at="2026-11-29T00:00:00Z",
        updated_at="2026-11-29T00:00:00Z",
    )


def _sample_resolution(*, tiebreak: bool = False, draw: bool = False) -> MatchResolutionSuccess:
    roles = ["Captain", "Strategist", "Attacker", "Tank", "Assassin", "Support", "Healer"]
    matchups = []
    for idx, r in enumerate(roles):
        if draw:
            s1, s2, w = 70, 70, MatchupWinner.DRAW
        elif tiebreak:
            if idx < 3:
                s1, s2, w = 80, 75, MatchupWinner.PLAYER_1
            elif idx < 6:
                s1, s2, w = 50, 90, MatchupWinner.PLAYER_2
            else:
                s1, s2, w = 60, 60, MatchupWinner.DRAW
        else:
            if idx < 4:
                s1, s2, w = (85, 80, MatchupWinner.PLAYER_1) if idx == 0 else (90, 70, MatchupWinner.PLAYER_1)
            elif idx < 6:
                s1, s2, w = 50, 88, MatchupWinner.PLAYER_2
            else:
                s1, s2, w = 60, 60, MatchupWinner.DRAW
        matchups.append(
            RoleMatchup(
                role=r,
                player_1=MatchupParticipant(character_id=f"c1_{idx}", power=4, fit=3, score=s1),
                player_2=MatchupParticipant(character_id=f"c2_{idx}", power=3, fit=2, score=s2),
                winner=w,
                margin=abs(s1 - s2),
            )
        )
    w1 = sum(1 for m in matchups if m.winner is MatchupWinner.PLAYER_1)
    w2 = sum(1 for m in matchups if m.winner is MatchupWinner.PLAYER_2)
    dr = sum(1 for m in matchups if m.winner is MatchupWinner.DRAW)
    t1 = sum(m.player_1.score for m in matchups)
    t2 = sum(m.player_2.score for m in matchups)
    if draw:
        out, dec = MatchOutcome.DRAW, DecidedBy.NONE
    elif tiebreak:
        out, dec = MatchOutcome.PLAYER_2_WIN, DecidedBy.COMBINED_SCORE
    else:
        out, dec = MatchOutcome.PLAYER_1_WIN, DecidedBy.MATCHUP_COUNT
    return MatchResolutionSuccess(
        match_id="m1",
        universe_id="naruto",
        game_mode="ranked",
        starting_player="p1",
        players=("p1", "p2"),
        resolution_version="RES-1.0",
        scoring_version="SCORE-1.0",
        dataset_version="naruto-v1",
        outcome=out,
        decided_by=dec,
        matchups=tuple(matchups),
        summary=ResolutionSummary(
            wins_player_1=w1,
            wins_player_2=w2,
            draws=dr,
            total_player_1=t1,
            total_player_2=t2,
            total_margin=abs(t1 - t2),
        ),
    )


def test_victory_margin_exact_boundaries() -> None:
    assert classify_victory_margin(70, 70) is VictoryMargin.DRAW
    assert classify_victory_margin(71, 70) is VictoryMargin.CLOSE_VICTORY
    assert classify_victory_margin(80, 70) is VictoryMargin.CLOSE_VICTORY
    assert classify_victory_margin(81, 70) is VictoryMargin.CLEAR_VICTORY
    assert classify_victory_margin(100, 70) is VictoryMargin.CLEAR_VICTORY
    assert classify_victory_margin(100, 69) is VictoryMargin.DOMINANT_VICTORY


def test_arena_results_and_breakdown_hide_ratings_and_honor_tiebreaker() -> None:
    from types import SimpleNamespace
    from app.engine import MatchStatus as EngineStatus

    res_normal = _sample_resolution()
    snap = SimpleNamespace(active_player_id=None, phase="COMPLETED", status=EngineStatus.COMPLETED)
    pub = SimpleNamespace(skips_remaining={"p1": 2, "p2": 2})
    match = SimpleNamespace(
        match_id="m1",
        universe_id="naruto",
        game_mode="ranked",
        players=("p1", "p2"),
        outcome=MatchOutcomeSummary(
            reason=MatchOutcomeReason.NORMAL_MATCHUP_COUNT,
            winner_id="p1",
            loser_id="p2",
            affects_rating=True,
            resolution=res_normal,
        ),
    )
    chars = {f"c1_{i}": _char(f"c1_{i}", f"Shinobi A{i}") for i in range(7)}
    chars.update({f"c2_{i}": _char(f"c2_{i}", f"Shinobi B{i}") for i in range(7)})

    txt = render_match_results(match, universe_name="Naruto", player_names={"p1": "Zenkai", "p2": "Minato"}, char_lookup=chars)
    assert "/700" not in txt
    assert "85" not in txt and "90" not in txt
    assert "𝑐ʟᴏsᴇ ᴠɪᴄᴛᴏʀʏ" in txt or "ᴄʟᴏsᴇ ᴠɪᴄᴛᴏʀʏ" in txt
    assert len(txt) <= 4096

    # Tiebreaker must reveal /700
    res_tb = _sample_resolution(tiebreak=True)
    match_tb = SimpleNamespace(**{**match.__dict__, "outcome": MatchOutcomeSummary(reason=MatchOutcomeReason.NORMAL_COMBINED_SCORE, winner_id="p2", loser_id="p1", affects_rating=True, resolution=res_tb)})
    txt_tb = render_match_results(match_tb, universe_name="Naruto", player_names={"p1": "Zenkai", "p2": "Minato"}, char_lookup=chars)
    assert f"{res_tb.summary.total_player_1}/700" in txt_tb
    assert f"{res_tb.summary.total_player_2}/700" in txt_tb

    # Breakdown pagination (3 roles on page 0, green current page)
    bd0 = render_detailed_result_page(match, role_index=0, player_names={"p1": "Zenkai", "p2": "Minato"}, char_lookup=chars, universe_name="Naruto")
    assert "Power / Role Fit / Score" not in bd0
    assert "Captain" in bd0 and "Strategist" in bd0 and "Attacker" in bd0 and "Healer" not in bd0
    kb0 = build_detailed_results_keyboard("m1", 0)
    assert kb0.inline_keyboard[0][1].style == STYLE_SUCCESS


def test_role_stats_margin_profile_and_history_v3() -> None:
    res = _sample_resolution()
    rec1 = HistoricalMatchRecord(
        match_id="h1", universe_id="naruto", game_mode="ranked", dataset_version="v1",
        resolution_version="RES-1.0", scoring_version="SCORE-1.0",
        player_1_id="p1", player_2_id="p2", status=MatchLifecycleStatus.COMPLETED,
        outcome_reason=MatchOutcomeReason.NORMAL_MATCHUP_COUNT, winner_id="p1", loser_id="p2",
        affects_rating=True, wins_player_1=4, wins_player_2=2, draws=1,
        total_player_1=525, total_player_2=506, decided_by="matchup_count", completed_at=1700000000.0,
        outcome=MatchOutcomeSummary(reason=MatchOutcomeReason.NORMAL_MATCHUP_COUNT, winner_id="p1", loser_id="p2", affects_rating=True, resolution=res),
    )
    # Forfeit record has resolution=None -> must not fabricate role outcomes
    rec2 = HistoricalMatchRecord(
        match_id="h2", universe_id="naruto", game_mode="ranked", dataset_version="v1",
        resolution_version=None, scoring_version=None,
        player_1_id="p1", player_2_id="p2", status=MatchLifecycleStatus.FORFEITED,
        outcome_reason=MatchOutcomeReason.VOLUNTARY_FORFEITURE, winner_id="p1", loser_id="p2",
        affects_rating=True, wins_player_1=None, wins_player_2=None, draws=None,
        total_player_1=None, total_player_2=None, decided_by=None, completed_at=1735689600.0,
        outcome=MatchOutcomeSummary(reason=MatchOutcomeReason.VOLUNTARY_FORFEITURE, winner_id="p1", loser_id="p2", forfeiting_player_id="p2", affects_rating=True, resolution=None),
    )
    rm = compute_role_and_margin_stats([rec1, rec2], "p1")
    assert rm.has_resolved_roles is True
    assert rm.drawn_roles == 1
    assert rm.close_won == 1 and rm.clear_won == 3 and rm.dominant_lost == 2

    stats_txt = render_profile_statistics(
        player_id="p1", player_name="Zenkai", universe_label="All Universes", game_mode="ranked",
        stats=PlayerStatsSummary(battles_played=2, victories=2, defeats=0, draws=0, win_rate_pct=100.0, current_streak=2, best_streak=2),
        role_margin=rm,
    )
    assert "/700" not in stats_txt
    assert "Close" in stats_txt and "Clear" in stats_txt and "Dominant" in stats_txt

    hist_txt = render_profile_history(
        player_id="p1", player_name="Zenkai", universe_id="all", universe_label="All Universes",
        game_mode="ranked", records=[rec1, rec2], player_names={"p1": "Zenkai", "p2": "Minato"},
    )
    assert "2023" in hist_txt and "2025" in hist_txt  # year boundary handled unambiguously
    hist_kb = build_profile_history_keyboard(
        session_id="s1", revision=1, owner_id="p1", records=[rec1, rec2],
        page=0, total_pages=2, game_mode="ranked", universe_id="all", universe_label="All Universes",
    )
    # Match selection buttons must use default style regardless of outcome
    assert getattr(hist_kb.inline_keyboard[0][0], "style", None) is None
    assert getattr(hist_kb.inline_keyboard[1][0], "style", None) == STYLE_SUCCESS


def test_archive_2_screens_and_advanced_offline_search() -> None:
    roster = [
        _char("n1", "Naruto Uzumaki", "Legendary", ("7th Hokage",)),
        _char("n2", "Itachi Uchiha", "Epic"),
        _char("n3", "Sasuke Uchiha", "Legendary"),
        _char("n4", "Kakashi Hatake", "Epic", ("Copy Ninja",)),
        _char("n5", "Shikamaru Nara", "Rare"),
        _char("n6", "Minato Namikaze", "Legendary", ("4th Hokage", "Yellow Flash")),
        _char("op1", "Monkey D. Luffy", "Legendary"),
        _char("op2", "Roronoa Zoro", "Epic"),
    ]
    assert search_characters_offline(roster, "Naruto").matches[0].name == "Naruto Uzumaki"
    assert len(search_characters_offline(roster, "Uchiha").matches) == 2
    assert search_characters_offline(roster, "Uchiha Itachi").matches[0].name == "Itachi Uchiha"
    assert search_characters_offline(roster, "Kakasi").matches[0].name == "Kakashi Hatake"
    assert search_characters_offline(roster, "Shikamarro").matches[0].name == "Shikamaru Nara"
    assert search_characters_offline(roster, "Lufy").matches[0].name == "Monkey D. Luffy"
    assert search_characters_offline(roster, "Zorro").matches[0].name == "Roronoa Zoro"
    r_alias = search_characters_offline(roster, "4th Hokage")
    assert r_alias.exact_unique is True and r_alias.matches[0].name == "Minato Namikaze"
    assert search_characters_offline(roster, "").matches == ()
    assert search_characters_offline(roster, "zzzzunknown").matches == ()

    s = PublicUniverseSummary(
        universe_id="naruto", name="Naruto", emoji="🍥",
        dataset_version="naruto-v1", total_characters=236,
        draft_eligible_characters=236, temporarily_unavailable_characters=0,
        rarity_counts={"Common": 109, "Uncommon": 85, "Rare": 32, "Epic": 3, "Legendary": 7},
        artwork_available_count=236,
    )
    home_txt = render_archive_home([s])
    assert "236 characters" in home_txt and "/info" in home_txt and "/search" not in home_txt
    home_kb = build_archive_home_keyboard(session_id="a1", revision=1, summaries=[s])
    assert home_kb.inline_keyboard[0][0].style == STYLE_PRIMARY
    assert home_kb.inline_keyboard[1][0].style == STYLE_DANGER

    uni_kb = build_archive_universe_keyboard(session_id="a1", revision=1)
    assert uni_kb.inline_keyboard[0][0].style == STYLE_PRIMARY  # All Characters blue
    assert getattr(uni_kb.inline_keyboard[1][1], "style", None) is None  # Uncommon default
    assert getattr(uni_kb.inline_keyboard[2][0], "style", None) is None  # Rare default
    assert uni_kb.inline_keyboard[4][0].style == STYLE_PRIMARY  # Back blue

    col_kb = build_archive_collection_keyboard(session_id="a1", revision=1, count_on_page=32, page=0, total_pages=3, sort_mode="az")
    assert col_kb.inline_keyboard[0][0].style == STYLE_SUCCESS  # Current page green
    assert col_kb.inline_keyboard[1][0].style == STYLE_PRIMARY  # Sort blue
    assert col_kb.inline_keyboard[1][1].style == STYLE_PRIMARY  # Filter blue
    assert col_kb.inline_keyboard[2][0].style == STYLE_PRIMARY  # Back blue
    assert col_kb.inline_keyboard[2][1].style == STYLE_DANGER   # Close red

    # Two-column layout when short names fit; single-column fallback when long names present
    from dataclasses import replace

    short_chars = [replace(roster[0], character_id=f"s{i}", name=f"Shinobi {i}") for i in range(6)]
    two_col_txt = render_archive_collection(
        universe_name="Naruto", rarity_filter="all", characters=short_chars, page=1, total_count=40, page_size=32
    )
    assert "<pre>" in two_col_txt and "33." in two_col_txt and "⚪" not in two_col_txt and "/info" in two_col_txt
    long_chars = [replace(roster[3], name="Fourth Raikage (A) Extended")]
    one_col_txt = render_archive_collection(
        universe_name="Naruto", rarity_filter="Epic", characters=long_chars, page=0, total_count=1, page_size=32
    )
    assert "<pre>" not in one_col_txt and "01." in one_col_txt and "ᴇᴘɪᴄ ᴄᴏʟʟᴇᴄᴛɪᴏɴ" in one_col_txt

    prof_txt = render_archive_character_profile(
        character=roster[3],
        universe_name="Naruto",
        public_info=PublicCharacterInfo(
            character_id="n4",
            draft_description="A versatile ninja who uses the Sharingan, lightning techniques and Kamui to counter opponents and control the battlefield.",
            canonical_version_label="Fourth Shinobi World War Era",
            approved=True,
        ),
    )
    assert "𝐊𝐚𝐤𝐚𝐬𝐡𝐢 𝐇𝐚𝐭𝐚𝐤𝐞" in prof_txt and "ᴇᴘɪᴄ · ɴᴀʀᴜᴛᴏ" in prof_txt
    assert "Fourth Shinobi World War Era" not in prof_txt
    assert "Power" not in prof_txt and "Fit" not in prof_txt and len(prof_txt) <= 1024
    unverified_txt = render_archive_character_profile(character=roster[3], universe_name="Naruto", public_info=None)
    assert "Verified ability profile is not yet available" in unverified_txt
    help_5 = render_help_topic("5")
    assert "80" not in help_5 and "Close Victory" in help_5


@pytest.mark.asyncio
async def test_archive_2_e2e_coordinator_navigation_and_search() -> None:
    from app.database import CharacterDatabase
    from app.database.models import DatasetKind
    from app.matches import MatchManager
    from app.telegram import BotConfig, create_dispatcher
    from app.telegram.callbacks import encode_cb
    from tests.test_telegram_ui import (
        MockBotRecorder,
        _make_callback_update,
        _make_message_update,
        _make_user,
        _seed_naruto_db,
    )

    db = CharacterDatabase(":memory:")
    _seed_naruto_db(db)
    mgr = MatchManager(db, dataset_kind=DatasetKind.PRODUCTION)
    bot = MockBotRecorder()
    cfg = BotConfig(bot_token="fake:token", bot_username="KayiArenaBot")
    dp, coordinator = create_dispatcher(bot=bot, config=cfg, db=db, manager=mgr)
    user = _make_user(101, "Alex")

    # /list opens Character Archive Home
    await dp.feed_update(bot, _make_message_update(1, chat_id=101, chat_type="private", user=user, text="/list"))
    home_msg = bot.sent_messages[-1]
    assert "𝐂𝐇𝐀𝐑𝐀𝐂𝐓𝐄𝐑 𝐀𝐑𝐂𝐇𝐈𝐕𝐄" in home_msg["text"]
    un_cb = home_msg["reply_markup"].inline_keyboard[0][0].callback_data
    session = next(iter(coordinator._archive_sessions.values()))
    sid = session.session_id
    home_msg_id = session.message_id

    # Universe Archive -> All Characters -> Sort Menu -> Filter Menu -> Close
    await dp.feed_update(
        bot,
        _make_callback_update(
            2, chat_id=101, chat_type="private", message_id=home_msg_id, user=user, data=un_cb, recorder=bot
        ),
    )
    assert "𝐍𝐀𝐑𝐔𝐓𝐎 𝐀𝐑𝐂𝐇𝐈𝐕𝐄" in bot.edited_messages[-1]["text"]

    await dp.feed_update(
        bot,
        _make_callback_update(
            3,
            chat_id=101,
            chat_type="private",
            message_id=home_msg_id,
            user=user,
            data=encode_cb("ar", sid, 2, "co", "a"),
            recorder=bot,
        ),
    )
    assert "01." in bot.edited_messages[-1]["text"]
    assert "/info" in bot.edited_messages[-1]["text"]

    # Open dedicated Sort menu -> select Rarity: Low to High
    await dp.feed_update(
        bot,
        _make_callback_update(
            4,
            chat_id=101,
            chat_type="private",
            message_id=home_msg_id,
            user=user,
            data=encode_cb("ar", sid, 3, "sm"),
            recorder=bot,
        ),
    )
    assert "𝐒𝐎𝐑𝐓 𝐂𝐎𝐋𝐋𝐄𝐂𝐓𝐈𝐎𝐍" in bot.edited_messages[-1]["text"]
    await dp.feed_update(
        bot,
        _make_callback_update(
            5,
            chat_id=101,
            chat_type="private",
            message_id=home_msg_id,
            user=user,
            data=encode_cb("ar", sid, 4, "ss", "rl"),
            recorder=bot,
        ),
    )
    assert "ʀᴀʀɪᴛʏ: ʟᴏᴡ–ʜɪɢʜ" in bot.edited_messages[-1]["text"]

    # Open dedicated Filter menu -> select Epic
    await dp.feed_update(
        bot,
        _make_callback_update(
            6,
            chat_id=101,
            chat_type="private",
            message_id=home_msg_id,
            user=user,
            data=encode_cb("ar", sid, 5, "fm"),
            recorder=bot,
        ),
    )
    assert "𝐅𝐈𝐋𝐓𝐄𝐑 𝐁𝐘 𝐑𝐀𝐑𝐈𝐓𝐘" in bot.edited_messages[-1]["text"]
    await dp.feed_update(
        bot,
        _make_callback_update(
            7,
            chat_id=101,
            chat_type="private",
            message_id=home_msg_id,
            user=user,
            data=encode_cb("ar", sid, 6, "sf", "e"),
            recorder=bot,
        ),
    )
    assert "ᴇᴘɪᴄ ᴄᴏʟʟᴇᴄᴛɪᴏɴ" in bot.edited_messages[-1]["text"]

    await dp.feed_update(
        bot,
        _make_callback_update(
            8,
            chat_id=101,
            chat_type="private",
            message_id=home_msg_id,
            user=user,
            data=encode_cb("ar", sid, 7, "cl"),
            recorder=bot,
        ),
    )
    assert coordinator.get_archive_session(sid) is None

    # /info primary command + /search unadvertised alias + /history retired
    await dp.feed_update(bot, _make_message_update(9, chat_id=101, chat_type="private", user=user, text="/info"))
    assert "Usage: <code>/info" in bot.sent_messages[-1]["text"]
    await dp.feed_update(bot, _make_message_update(10, chat_id=101, chat_type="private", user=user, text="/info zzznone"))
    assert "No published characters found" in bot.sent_messages[-1]["text"]
    photos_before = len(bot.sent_photos)
    await dp.feed_update(bot, _make_message_update(11, chat_id=101, chat_type="private", user=user, text="/info Ninja 01"))
    info_hit = bot.sent_photos[-1] if len(bot.sent_photos) > photos_before else bot.sent_messages[-1]
    assert "𝐍𝐢𝐧𝐣𝐚 𝟎𝟏" in (info_hit.get("text") or info_hit.get("caption") or "")

    photos_before = len(bot.sent_photos)
    await dp.feed_update(bot, _make_message_update(12, chat_id=101, chat_type="private", user=user, text="/search Ninja 02"))
    alias_hit = bot.sent_photos[-1] if len(bot.sent_photos) > photos_before else bot.sent_messages[-1]
    assert "𝐍𝐢𝐧𝐣𝐚 𝟎𝟐" in (alias_hit.get("text") or alias_hit.get("caption") or "")

    sent_before_hist = len(bot.sent_messages)
    await dp.feed_update(bot, _make_message_update(13, chat_id=101, chat_type="private", user=user, text="/history"))
    assert len(bot.sent_messages) == sent_before_hist

    await coordinator.shutdown()
    db.close()
