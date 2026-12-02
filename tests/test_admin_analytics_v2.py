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


@pytest.mark.asyncio
async def test_analytics_populated_all_outcomes_ist_pagination_and_scope(tmp_path: Path) -> None:
    import time
    from datetime import datetime, timedelta, timezone
    from app.matches import MatchLifecycleStatus, MatchOutcomeReason, MatchOutcomeSummary
    from app.persistence.models import HistoricalMatchRecord
    from app.telegram.handlers.admin_analytics import compute_analytics_snapshot, render_analytics_screen

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ts = time.time()
    ist_midnight = datetime.now(ist).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    old_ts = ist_midnight - 3600

    all_reasons = [
        MatchOutcomeReason.NORMAL_MATCHUP_COUNT,
        MatchOutcomeReason.NORMAL_COMBINED_SCORE,
        MatchOutcomeReason.NORMAL_DRAW,
        MatchOutcomeReason.VOLUNTARY_FORFEITURE,
        MatchOutcomeReason.INACTIVITY_VICTORY,
        MatchOutcomeReason.MUTUAL_INACTIVITY_ABANDONMENT,
        MatchOutcomeReason.ADMINISTRATIVE_TERMINATION,
        MatchOutcomeReason.TECHNICAL_TERMINATION,
    ]
    # Populate 1,008 Naruto matches (exceeding 1,000 limit) + 2 One Piece matches
    def _mk_hist(mid: str, univ: str, gm: str, p1: str, p2: str, reason: MatchOutcomeReason, ts: float) -> HistoricalMatchRecord:
        no_win = reason in {
            MatchOutcomeReason.NORMAL_DRAW,
            MatchOutcomeReason.MUTUAL_INACTIVITY_ABANDONMENT,
            MatchOutcomeReason.ADMINISTRATIVE_TERMINATION,
            MatchOutcomeReason.TECHNICAL_TERMINATION,
        }
        status = (
            MatchLifecycleStatus.ABANDONED
            if reason is MatchOutcomeReason.MUTUAL_INACTIVITY_ABANDONMENT
            else (
                MatchLifecycleStatus.TERMINATED_ADMIN
                if reason is MatchOutcomeReason.ADMINISTRATIVE_TERMINATION
                else (
                    MatchLifecycleStatus.TERMINATED_TECHNICAL
                    if reason is MatchOutcomeReason.TECHNICAL_TERMINATION
                    else MatchLifecycleStatus.COMPLETED
                )
            )
        )
        winner = None if no_win else p1
        loser = None if no_win else p2
        return HistoricalMatchRecord(
            match_id=mid,
            universe_id=univ,
            game_mode=gm,
            dataset_version=f"{univ}-v1",
            resolution_version="RES-1.0",
            scoring_version="SCORE-1.0",
            player_1_id=p1,
            player_2_id=p2,
            status=status,
            outcome_reason=reason,
            winner_id=winner,
            loser_id=loser,
            affects_rating=(gm == "ranked" and winner is not None),
            wins_player_1=3 if winner else 0,
            wins_player_2=1 if winner else 0,
            draws=0,
            total_player_1=10,
            total_player_2=8,
            decided_by=reason.value,
            completed_at=ts,
            outcome=MatchOutcomeSummary(
                reason=reason,
                winner_id=winner,
                loser_id=loser,
                affects_rating=(gm == "ranked" and winner is not None),
            ),
        )

    for idx in range(1008):
        reason = all_reasons[idx % len(all_reasons)]
        ts = now_ts if idx < 8 else old_ts
        store._insert_history_in_tx(
            _mk_hist(f"m_nar_{idx:04d}", "naruto", "ranked" if idx % 2 == 0 else "friendly", "101", "202", reason, ts)
        )
    for idx in range(2):
        store._insert_history_in_tx(
            _mk_hist(f"m_op_{idx:02d}", "one_piece", "ranked", "303", "404", MatchOutcomeReason.NORMAL_MATCHUP_COUNT, now_ts)
        )
    store._conn.commit()

    owner_access = coord.get_effective_access(1001)
    all_snap = compute_analytics_snapshot(coord, owner_access, window="all")
    assert all_snap["matches_in_window"] == 1010
    assert all_snap["completed"] == 254  # 1008/8 * 2 + 2 OP
    assert all_snap["draws"] == 126
    assert all_snap["forfeited"] == 126
    assert all_snap["inactivity"] == 126
    assert all_snap["abandoned"] == 126
    assert all_snap["terminated"] == 252

    today_snap = compute_analytics_snapshot(coord, owner_access, window="today")
    assert today_snap["matches_in_window"] == 10  # 8 naruto + 2 op

    # Universe-scoped staff (one_piece only) must not see Naruto matches
    store.save_admin_role(
        RoleRecord(
            role_id="op_stats",
            name="OP Stats",
            emoji="🏴‍☠️",
            description="OP only",
            permissions=("overview.view", "overview.stats.view"),
            universe_scope="selected",
            allowed_universes=("one_piece",),
        )
    )
    store.save_admin_staff(
        StaffRecord(user_id=9292, display_name="OPViewer", username="opv", role_id="op_stats", status="active")
    )
    op_access = coord.get_effective_access(9292)
    op_snap = compute_analytics_snapshot(coord, op_access, window="all")
    assert op_snap["matches_in_window"] == 2
    assert op_snap["completed"] == 2

    doc = render_analytics_screen(coord, op_access, window="all")
    assert "Completed 2" in doc.render_native_html()

    await coord.shutdown()
    store.close()
    db.close()
