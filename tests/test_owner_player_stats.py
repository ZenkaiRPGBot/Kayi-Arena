"""Comprehensive tests for Owner-Only Player Statistics Management."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.matches.models import MatchLifecycleStatus, MatchOutcomeReason, MatchOutcomeSummary
from app.persistence.models import HistoricalMatchRecord
from app.persistence.mongo_store import MongoMatchStore
from app.persistence.store import SCHEMA_VERSION, SqliteMatchStore
from app.telegram.config import BotConfig
from app.telegram.handlers.admin_community import (
    _render_user_detail,
    handle_community_callback,
    handle_community_input,
)
from app.telegram.handlers.admin_quick_spec import QUICK_SPEC_BY_CMD, is_command_authorized
from app.telegram.handlers.owner_stats import (
    cmd_owner_adddraws,
    cmd_owner_addlosses,
    cmd_owner_addwins,
    cmd_owner_resetstats,
    cmd_owner_restorestats,
    cmd_owner_setdraws,
    cmd_owner_setlosses,
    cmd_owner_setstats,
    cmd_owner_setwins,
    render_user_stats_screen,
)
from app.telegram.permissions import EffectiveAccess
from app.telegram.service import ArenaTelegramCoordinator

OWNER_ID = 10001
ADMIN_ID = 20002
MOD_ID = 30003
PLAYER_ID = 50005


def _make_history_rec(
    match_id: str,
    p1: str,
    p2: str,
    winner_id: str | None,
    *,
    completed_at: float = 100.0,
) -> HistoricalMatchRecord:
    return HistoricalMatchRecord(
        match_id=match_id,
        universe_id="naruto",
        game_mode="ranked",
        dataset_version="naruto-1.0",
        resolution_version="res-1",
        scoring_version="score-1",
        player_1_id=p1,
        player_2_id=p2,
        status=MatchLifecycleStatus.COMPLETED,
        outcome_reason=MatchOutcomeReason.NORMAL_MATCHUP_COUNT,
        winner_id=winner_id,
        loser_id=(p2 if winner_id == p1 else (p1 if winner_id == p2 else None)),
        affects_rating=True,
        wins_player_1=4 if winner_id == p1 else (3 if winner_id == p2 else 3),
        wins_player_2=3 if winner_id == p1 else (4 if winner_id == p2 else 3),
        draws=0 if winner_id is not None else 1,
        total_player_1=400,
        total_player_2=390,
        decided_by="matchups",
        completed_at=completed_at,
        outcome=MatchOutcomeSummary(
            reason=MatchOutcomeReason.NORMAL_MATCHUP_COUNT,
            winner_id=winner_id,
            loser_id=(p2 if winner_id == p1 else (p1 if winner_id == p2 else None)),
            affects_rating=True,
            resolution=None,
        ),
    )


def _make_coordinator(db_path: str | Path = ":memory:") -> tuple[ArenaTelegramCoordinator, SqliteMatchStore]:
    store = SqliteMatchStore(db_path)
    store.upsert_player_profile(str(PLAYER_ID), "Naruto Uzumaki", "uzumaki_n")
    config = BotConfig(
        bot_token="123456:TESTTOKEN",
        owner_id=OWNER_ID,
        admin_ids=(OWNER_ID, ADMIN_ID),
    )
    bot = SimpleNamespace(
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=99)),
        edit_message_text=AsyncMock(),
        send_rich_message=AsyncMock(return_value=SimpleNamespace(message_id=100)),
        edit_message_rich_message=AsyncMock(),
        answer_callback_query=AsyncMock(),
    )
    coord = ArenaTelegramCoordinator(bot=bot, db=None, manager=None, config=config, store=store)
    coord._player_names[str(PLAYER_ID)] = "Naruto Uzumaki"
    coord._player_usernames[str(PLAYER_ID)] = "uzumaki_n"
    return coord, store


def _msg(
    text: str,
    *,
    user_id: int = OWNER_ID,
    chat_id: int = OWNER_ID,
    chat_type: str = "private",
    reply_user_id: int | None = None,
    reply_name: str = "Naruto Uzumaki",
) -> SimpleNamespace:
    reply = None
    if reply_user_id is not None:
        reply = SimpleNamespace(
            from_user=SimpleNamespace(id=reply_user_id, first_name=reply_name, last_name=None, username="uzumaki_n", is_bot=False),
            sender_chat=None,
        )
    return SimpleNamespace(
        text=text,
        from_user=SimpleNamespace(id=user_id, first_name="Actor", last_name=None, username="actor", is_bot=False),
        chat=SimpleNamespace(id=chat_id, type=chat_type),
        reply_to_message=reply,
        entities=[],
        sender_chat=None,
    )


def _cb(data: str, *, user_id: int = OWNER_ID) -> SimpleNamespace:
    return SimpleNamespace(
        id="cb-1",
        data=data,
        from_user=SimpleNamespace(id=user_id, first_name="Actor", last_name=None, username="actor", is_bot=False),
        message=SimpleNamespace(message_id=77, chat=SimpleNamespace(id=user_id, type="private")),
        answer=AsyncMock(),
    )


def _make_access(
    user_id: int,
    *,
    is_owner: bool = False,
    permissions: frozenset[str] = frozenset(),
) -> EffectiveAccess:
    return EffectiveAccess(
        user_id=user_id,
        is_owner=is_owner,
        is_active=True,
        role=None,
        permissions=permissions,
        universe_scope="all",
        allowed_universes=frozenset(),
    )


def test_sqlite_migration_v10_and_genuine_vs_adjusted_stats(tmp_path: Path) -> None:
    db_file = tmp_path / "stats_test.sqlite3"
    coord, store = _make_coordinator(db_file)
    assert store.current_schema_version() == SCHEMA_VERSION >= 10

    # 2 wins, 1 loss, 1 draw genuinely
    store._insert_history_in_tx(_make_history_rec("m1", str(PLAYER_ID), "9001", str(PLAYER_ID), completed_at=10.0))
    store._insert_history_in_tx(_make_history_rec("m2", str(PLAYER_ID), "9001", str(PLAYER_ID), completed_at=20.0))
    store._insert_history_in_tx(_make_history_rec("m3", str(PLAYER_ID), "9001", "9001", completed_at=30.0))
    store._insert_history_in_tx(_make_history_rec("m4", str(PLAYER_ID), "9001", None, completed_at=40.0))

    gen = store.compute_genuine_player_statistics(str(PLAYER_ID))
    assert (gen.victories, gen.defeats, gen.draws, gen.battles_played) == (2, 1, 1, 4)
    assert gen.is_customized is False

    # Set wins=10, losses=2, draws=0
    store.apply_player_stats_mutation(str(PLAYER_ID), mode="set", wins=10, losses=2, draws=0, updated_by=str(OWNER_ID))
    disp = store.compute_player_statistics(str(PLAYER_ID))
    assert (disp.victories, disp.defeats, disp.draws, disp.battles_played) == (10, 2, 0, 12)
    assert disp.win_rate_pct == pytest.approx(100.0 * 10 / 12)
    assert disp.is_customized is True

    # Genuine stats remain untouched
    gen_after = store.compute_genuine_player_statistics(str(PLAYER_ID))
    assert (gen_after.victories, gen_after.defeats, gen_after.draws) == (2, 1, 1)

    # Subsequent completed match updates displayed stats normally!
    store._insert_history_in_tx(_make_history_rec("m5", str(PLAYER_ID), "9001", str(PLAYER_ID), completed_at=50.0))
    disp_after_match = store.compute_player_statistics(str(PLAYER_ID))
    assert (disp_after_match.victories, disp_after_match.defeats, disp_after_match.draws, disp_after_match.battles_played) == (11, 2, 0, 13)

    # Persistence across restart (re-open store)
    store.close()
    reopened = SqliteMatchStore(db_file)
    disp_reopened = reopened.compute_player_statistics(str(PLAYER_ID))
    assert (disp_reopened.victories, disp_reopened.defeats, disp_reopened.draws, disp_reopened.is_customized) == (11, 2, 0, True)

    # Restore genuine lifetime stats
    reopened.apply_player_stats_mutation(str(PLAYER_ID), mode="restore", updated_by=str(OWNER_ID))
    restored = reopened.compute_player_statistics(str(PLAYER_ID))
    assert (restored.victories, restored.defeats, restored.draws, restored.battles_played, restored.is_customized) == (3, 1, 1, 5, False)
    reopened.close()


@pytest.mark.asyncio
async def test_all_owner_commands_targeting_validation_and_audit() -> None:
    coord, store = _make_coordinator()
    owner_access = _make_access(OWNER_ID, is_owner=True)

    # /setstats by ID
    await cmd_owner_setstats(_msg(f"/setstats {PLAYER_ID} 10 4 2"), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws, s.battles_played) == (10, 4, 2, 16)

    # /setwins by @username
    await cmd_owner_setwins(_msg("/setwins @uzumaki_n 12"), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws) == (12, 4, 2)

    # /setlosses by bare username
    await cmd_owner_setlosses(_msg("/setlosses uzumaki_n 5"), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws) == (12, 5, 2)

    # /setdraws by reply (user omitted!)
    await cmd_owner_setdraws(_msg("/setdraws 3", reply_user_id=PLAYER_ID), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws) == (12, 5, 3)

    # /addwins, /addlosses, /adddraws (positive & negative)
    await cmd_owner_addwins(_msg("/addwins -2", reply_user_id=PLAYER_ID), coord, owner_access)
    await cmd_owner_addlosses(_msg(f"/addlosses {PLAYER_ID} +3"), coord, owner_access)
    await cmd_owner_adddraws(_msg("/adddraws @uzumaki_n -1"), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws, s.battles_played) == (10, 8, 2, 20)

    # Reject negative resulting stats
    await cmd_owner_adddraws(_msg("/adddraws -10", reply_user_id=PLAYER_ID), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert s.draws == 2

    # Reject invalid / missing args
    await cmd_owner_setwins(_msg("/setwins"), coord, owner_access)
    await cmd_owner_setwins(_msg(f"/setwins {PLAYER_ID} -5"), coord, owner_access)
    assert store.compute_player_statistics(str(PLAYER_ID)).victories == 10

    # /resetstats then subsequent match, then /restorestats
    await cmd_owner_resetstats(_msg(f"/resetstats {PLAYER_ID}"), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws, s.battles_played) == (0, 0, 0, 0)

    store._insert_history_in_tx(_make_history_rec("m_after", str(PLAYER_ID), "9001", str(PLAYER_ID), completed_at=99.0))
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws, s.battles_played) == (1, 0, 0, 1)

    await cmd_owner_restorestats(_msg("/restorestats", reply_user_id=PLAYER_ID), coord, owner_access)
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws, s.is_customized) == (1, 0, 0, False)

    # Audit log recorded mutations with previous, new, genuine, timestamp
    audits = store.list_admin_audit_log(limit=20)
    assert any(a["action"] == "player_stats_set" and a["actor_id"] == str(OWNER_ID) for a in audits)
    assert any(a["action"] == "player_stats_reset" for a in audits)
    assert any(a["action"] == "player_stats_restored" for a in audits)
    store.close()


@pytest.mark.asyncio
async def test_strict_owner_only_security_across_commands_and_ui() -> None:
    coord, store = _make_coordinator()
    admin_access = _make_access(ADMIN_ID, is_owner=False, permissions=frozenset({"community.users.view", "community.users.edit"}))
    mod_access = _make_access(MOD_ID, is_owner=False, permissions=frozenset({"community.users.view"}))

    # Non-owner admins and moderators cannot run commands
    await cmd_owner_setwins(_msg(f"/setwins {PLAYER_ID} 99", user_id=ADMIN_ID), coord, admin_access)
    await cmd_owner_resetstats(_msg(f"/resetstats {PLAYER_ID}", user_id=MOD_ID), coord, mod_access)
    assert store.compute_player_statistics(str(PLAYER_ID)).victories == 0

    # Admin UI button only visible to owner
    owner_access = _make_access(OWNER_ID, is_owner=True)
    doc_owner = _render_user_detail(coord, str(PLAYER_ID), owner_access)
    doc_admin = _render_user_detail(coord, str(PLAYER_ID), admin_access)
    assert any("adm:comm:ustats:" in b.callback_data for row in doc_owner.top_buttons for b in row if b.callback_data)
    assert not any("adm:comm:ustats:" in b.callback_data for row in doc_admin.top_buttons for b in row if b.callback_data)

    # Non-owner callback and text input blocked
    cb_denied = _cb(f"adm:comm:ustats:{PLAYER_ID}", user_id=ADMIN_ID)
    await handle_community_callback(cb_denied, coord, admin_access, "comm", ["ustats", str(PLAYER_ID)])
    cb_denied.answer.assert_awaited()
    assert "Owner-only" in cb_denied.answer.call_args.kwargs.get("text", "")

    handled = await handle_community_input(
        _msg("50", user_id=ADMIN_ID), coord, admin_access, "comm_ustats_wins", str(PLAYER_ID)
    )
    assert handled is True
    assert store.compute_player_statistics(str(PLAYER_ID)).victories == 0

    # Quick command spec hides owner commands from non-owners
    for cmd in ("setwins", "setlosses", "setdraws", "addwins", "addlosses", "adddraws", "setstats", "resetstats", "restorestats"):
        spec = QUICK_SPEC_BY_CMD[cmd]
        assert spec.owner_only is True
        assert is_command_authorized(owner_access, spec) is True
        assert is_command_authorized(admin_access, spec) is False
    store.close()


@pytest.mark.asyncio
async def test_admin_ui_stats_flow_and_confirmations() -> None:
    coord, store = _make_coordinator()
    owner_access = _make_access(OWNER_ID, is_owner=True)

    screen = render_user_stats_screen(coord, str(PLAYER_ID))
    cbs = [b.callback_data for row in screen.top_buttons for b in row if b.callback_data]
    assert f"adm:comm:ustats_edit:{PLAYER_ID}:wins" in cbs
    assert f"adm:comm:ustats_edit:{PLAYER_ID}:losses" in cbs
    assert f"adm:comm:ustats_edit:{PLAYER_ID}:draws" in cbs
    assert f"adm:comm:ustats_edit:{PLAYER_ID}:all" in cbs
    assert f"adm:comm:ustats_reset:{PLAYER_ID}" in cbs
    assert f"adm:comm:ustats_rest:{PLAYER_ID}" in cbs

    # Trigger Edit All input state and submit "15 3 2"
    await handle_community_callback(
        _cb(f"adm:comm:ustats_edit:{PLAYER_ID}:all", user_id=OWNER_ID),
        coord,
        owner_access,
        "comm",
        ["ustats_edit", str(PLAYER_ID), "all"],
    )
    assert coord.get_admin_input_state(str(OWNER_ID)) == ("comm_ustats_all", str(PLAYER_ID))

    await handle_community_input(_msg("15 3 2"), coord, owner_access, "comm_ustats_all", str(PLAYER_ID))
    assert coord.get_admin_input_state(str(OWNER_ID)) is None
    s = store.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws, s.battles_played) == (15, 3, 2, 20)

    # Confirm Reset
    await handle_community_callback(
        _cb(f"adm:comm:ustats_resetc:{PLAYER_ID}", user_id=OWNER_ID),
        coord,
        owner_access,
        "comm",
        ["ustats_resetc", str(PLAYER_ID)],
    )
    assert store.compute_player_statistics(str(PLAYER_ID)).battles_played == 0

    # Confirm Restore
    await handle_community_callback(
        _cb(f"adm:comm:ustats_restc:{PLAYER_ID}", user_id=OWNER_ID),
        coord,
        owner_access,
        "comm",
        ["ustats_restc", str(PLAYER_ID)],
    )
    assert store.compute_player_statistics(str(PLAYER_ID)).is_customized is False
    store.close()


def test_sqlite_concurrent_updates_preserve_exact_deltas(tmp_path: Path) -> None:
    db_file = tmp_path / "concurrent_stats.sqlite3"
    s1 = SqliteMatchStore(db_file)
    s2 = SqliteMatchStore(db_file)
    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def _worker(store_inst: SqliteMatchStore, count: int) -> None:
        try:
            barrier.wait(timeout=5.0)
            for _ in range(count):
                store_inst.apply_player_stats_mutation(str(PLAYER_ID), mode="add", wins=1, updated_by=str(OWNER_ID))
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_worker, args=(s1, 10))
    t2 = threading.Thread(target=_worker, args=(s2, 10))
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)
    assert not errors
    assert s1.compute_player_statistics(str(PLAYER_ID)).victories == 20
    s1.close()
    s2.close()


def test_mongo_store_stats_adjustment_parity() -> None:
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

        def delete_one(self, flt: dict) -> None:
            self._docs.pop(str(flt.get("_id")), None)

    class _FakeDb:
        def __init__(self) -> None:
            self._cols: dict[str, _FakeCollection] = {}

        def __getitem__(self, name: str) -> _FakeCollection:
            return self._cols.setdefault(name, _FakeCollection())

    mstore = MongoMatchStore.__new__(MongoMatchStore)
    mstore._db = _FakeDb()
    mstore.apply_player_stats_mutation(str(PLAYER_ID), mode="set", wins=7, losses=2, draws=1, updated_by=str(OWNER_ID))
    s = mstore.compute_player_statistics(str(PLAYER_ID))
    assert (s.victories, s.defeats, s.draws, s.battles_played, s.is_customized) == (7, 2, 1, 10, True)
    mstore.apply_player_stats_mutation(str(PLAYER_ID), mode="restore", updated_by=str(OWNER_ID))
    s2 = mstore.compute_player_statistics(str(PLAYER_ID))
    assert (s2.victories, s2.defeats, s2.draws, s2.is_customized) == (0, 0, 0, False)
