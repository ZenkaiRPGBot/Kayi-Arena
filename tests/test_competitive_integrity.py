"""Focused tests for competitive integrity foundation."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.competitive import (
    AuditResult,
    CompetitiveResultEvent,
    NullRatingFormula,
    ReconciliationReport,
    SyntheticMatch,
    audit_competitive_records,
    build_competitive_result_events,
    build_telemetry_report,
    classify_competitive_result,
    demo_records,
    reconcile_player_statistics,
    run_offline_simulation,
)
from app.competitive.eligibility import (
    CATEGORY_ABANDONED,
    CATEGORY_ADMIN,
    CATEGORY_ACTIVE,
    CATEGORY_FORFEIT,
    CATEGORY_FRIENDLY,
    CATEGORY_INACTIVITY,
    CATEGORY_INVALID,
    CATEGORY_RANKED_DRAW,
    CATEGORY_RANKED_LOSS,
    CATEGORY_RANKED_WIN,
)
from app.database import CharacterDatabase
from app.engine import CatalogEntry, SeededDrawSource, project_public_view, start_draft
from app.matches import (
    MatchLifecycleStatus,
    ManagedMatch,
    MatchOutcomeReason,
    MatchOutcomeSummary,
    TimeoutPolicy,
)
from app.persistence import PersistenceConflictError, SqliteMatchStore
from app.persistence.models import PlayerStatsSummary, summarize_player_records


def _history(match_id: str, **kwargs):
    from app.competitive.fixtures import make_history_record

    return make_history_record(match_id=match_id, **kwargs)


def _terminal_match(
    match_id: str,
    status: MatchLifecycleStatus,
    reason: MatchOutcomeReason,
    *,
    generation: int = 2,
    winner_id: str | None = "p2",
) -> ManagedMatch:
    catalog = tuple(CatalogEntry(f"c{i:02d}", "Common") for i in range(14))
    snap = start_draft(
        match_id=match_id,
        players=("p1", "p2"),
        universe_id="naruto",
        mode="ranked",
        catalog=catalog,
        rarity_weights={"Common": 100.0},
        dataset_version="naruto-v1",
        draw_source=SeededDrawSource(seed=1),
    ).snapshot
    loser_id = "p1" if winner_id == "p2" else "p2"
    outcome = MatchOutcomeSummary(
        reason=reason,
        winner_id=winner_id,
        loser_id=loser_id if winner_id is not None else None,
        affects_rating=True,
    )
    return ManagedMatch(
        match_id=match_id,
        challenge_id="c1",
        players=("p1", "p2"),
        universe_id="naruto",
        game_mode="ranked",
        dataset_version="naruto-v1",
        status=status,
        draft_snapshot=snap,
        public_view=project_public_view(snap),
        generation=generation,
        turn_started_at=1.0,
        turn_deadline_at=121.0,
        turn_number_at_start=0,
        extensions_remaining={"p1": 1, "p2": 1},
        timeout_policy=TimeoutPolicy(),
        created_at=1.0,
        updated_at=2.0,
        outcome=outcome,
    )


def test_eligibility_contract_distinguishes_outcomes() -> None:
    assert classify_competitive_result(_history("a")).category == CATEGORY_RANKED_WIN
    assert (
        classify_competitive_result(_history("b", winner_id="p2", loser_id="p1")).category
        == CATEGORY_RANKED_LOSS
    )
    assert classify_competitive_result(_history("c", winner_id=None, loser_id=None, outcome_reason="normal_draw")).category == CATEGORY_RANKED_DRAW
    assert classify_competitive_result(_history("d", game_mode="friendly")).category == CATEGORY_FRIENDLY
    assert (
        classify_competitive_result(
            _history("e", status=MatchLifecycleStatus.FORFEITED, outcome_reason="voluntary_forfeiture")
        ).category
        == CATEGORY_FORFEIT
    )
    assert (
        classify_competitive_result(
            _history("f", status=MatchLifecycleStatus.INACTIVITY_WIN, outcome_reason="inactivity_victory")
        ).category
        == CATEGORY_INACTIVITY
    )
    assert (
        classify_competitive_result(
            _history("g", status=MatchLifecycleStatus.ABANDONED, outcome_reason="mutual_inactivity_abandonment")
        ).category
        == CATEGORY_ABANDONED
    )
    assert classify_competitive_result(_history("h", winner_id="outsider")).category == CATEGORY_INVALID


def test_only_completed_ranked_results_are_ranking_eligible() -> None:
    ranked = classify_competitive_result(_history("r"))
    friendly = classify_competitive_result(_history("f", game_mode="friendly"))
    forfeit = classify_competitive_result(
        _history("x", status=MatchLifecycleStatus.FORFEITED, outcome_reason="voluntary_forfeiture")
    )
    assert ranked.ranking_eligible is True
    assert friendly.ranking_eligible is False
    assert forfeit.ranking_eligible is False
    assert friendly.statistics_eligible is True
    assert forfeit.statistics_eligible is True


def test_events_are_deduplicated_and_immutable() -> None:
    first = _history("same")
    duplicate = _history("same")
    events = build_competitive_result_events([first, duplicate])
    assert len(events) == 1
    assert isinstance(events[0], CompetitiveResultEvent)
    assert events[0].event_id == "same"
    payload = events[0].to_dict()
    payload["winner_id"] = "mutated"
    assert events[0].winner_id == "p1"


def test_audit_detects_expected_findings() -> None:
    result = audit_competitive_records(demo_records())
    assert isinstance(result, AuditResult)
    codes = {f.code for f in result.findings}
    assert "ABANDONED_COUNTED_AS_VICTORY" in codes
    assert result.severity_counts["critical"] >= 1
    assert result.records_checked == 6


def test_audit_detects_duplicate_and_impossible_records() -> None:
    bad = _history("dupe")
    conflicting = _history("dupe", status=MatchLifecycleStatus.ABANDONED, winner_id=None)
    impossible = _history("bad-score")
    result = audit_competitive_records([bad, conflicting, impossible])
    codes = {f.code for f in result.findings}
    assert "CONTRADICTORY_TERMINAL_OUTCOMES" in codes or "DUPLICATE_STATISTICS_ACCOUNTING_RISK" in codes


def test_reconciliation_separates_legacy_missing_records() -> None:
    records = [_history("r1")]
    aggregates = {
        ("p1", "ranked", "all"): PlayerStatsSummary(
            battles_played=3, victories=2, defeats=1, draws=0
        )
    }
    report = reconcile_player_statistics(records, aggregates)
    assert isinstance(report, ReconciliationReport)
    assert report.differences
    assert "missing_legacy_records" in {d.classification for d in report.differences}


def test_telemetry_indicators_are_read_only() -> None:
    records = [
        _history("t1", completed_at=1000.0),
        _history("t2", completed_at=1001.0),
        _history("t3", completed_at=1002.0),
        _history("t4", status=MatchLifecycleStatus.FORFEITED, outcome_reason="voluntary_forfeiture", completed_at=1003.0),
    ]
    report = build_telemetry_report(
        records, durations_seconds={"t1": 5.0}, short_match_seconds=10.0
    )
    assert ("p1", "p2") in [tuple(pair) for pair, _ in report.repeated_pairs]
    assert "t1" in report.short_completed_matches
    assert report.repeated_forfeits["p2"] == 1


def test_offline_simulation_interface_does_not_invent_ratings() -> None:
    records = [_history("s1"), _history("s2")]
    synthetic = SyntheticMatch(
        match_id="s3",
        player_1_id="p1",
        player_2_id="p2",
        winner_id="p1",
        completed_at=2000.0,
    )
    result = run_offline_simulation(
        records, formula=NullRatingFormula(), player_ids=("p1", "p2"), synthetic_matches=(synthetic,)
    )
    assert result.events_processed == 3
    assert result.final_state == {"p1": {}, "p2": {}}


def test_sqlite_terminal_writes_are_exactly_once(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    try:
        terminal = _terminal_match(
            "m1", MatchLifecycleStatus.COMPLETED, MatchOutcomeReason.NORMAL_MATCHUP_COUNT
        )
        from app.persistence.models import HistoricalMatchRecord

        history = HistoricalMatchRecord.from_managed_match(terminal)
        store.save_match_transition(
            terminal, release_players=True, history_record=history, expected_generation=1
        )
        # Replayed identical terminal callback is a no-op, not a second accounting.
        store.save_match_transition(
            terminal, release_players=True, history_record=history, expected_generation=1
        )
        assert len(store.list_match_history(limit=100)) == 1
        assert store.compute_player_statistics("p2", game_mode="ranked").battles_played == 1

        conflicting = _terminal_match(
            "m1", MatchLifecycleStatus.FORFEITED, MatchOutcomeReason.VOLUNTARY_FORFEITURE, generation=3
        )
        with pytest.raises(PersistenceConflictError):
            store.save_match_transition(conflicting, release_players=True, expected_generation=2)
        assert len(store.list_match_history(limit=100)) == 1
    finally:
        store.close()


def test_terminal_replay_inserts_missing_history(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    try:
        terminal = _terminal_match(
            "m-replay", MatchLifecycleStatus.COMPLETED, MatchOutcomeReason.NORMAL_MATCHUP_COUNT
        )
        store.save_match_transition(terminal, release_players=True, expected_generation=1)
        assert store.get_historical_match("m-replay") is None
        from app.persistence.models import HistoricalMatchRecord

        store.save_match_transition(
            terminal,
            release_players=True,
            history_record=HistoricalMatchRecord.from_managed_match(terminal),
        )
        assert store.get_historical_match("m-replay") is not None
        assert len(store.list_match_history(limit=100)) == 1
    finally:
        store.close()


def test_terminal_metadata_updates_are_persisted(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    try:
        terminal = _terminal_match(
            "m-meta", MatchLifecycleStatus.COMPLETED, MatchOutcomeReason.NORMAL_MATCHUP_COUNT
        )
        store.save_match_transition(terminal, expected_generation=1)
        from app.matches.models import MatchDisplayState

        updated = ManagedMatch(
            **{
                **{f: getattr(terminal, f) for f in terminal.__slots__},
                "display_state": MatchDisplayState(media_ref="tg-file-1"),
            }
        )
        store.save_match_transition(updated)
        reloaded = store.load_match("m-meta")
        assert reloaded is not None
        assert reloaded.display_state.media_ref == "tg-file-1"
        assert reloaded.status is MatchLifecycleStatus.COMPLETED
    finally:
        store.close()


def test_terminal_conflict_refreshes_cached_match(tmp_path: Path) -> None:
    from app.matches import MatchManager

    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    db = CharacterDatabase(":memory:")
    mgr = MatchManager(db, store=store)
    stored = _terminal_match(
        "m-conflict", MatchLifecycleStatus.COMPLETED, MatchOutcomeReason.NORMAL_MATCHUP_COUNT
    )
    store.save_match_transition(stored, expected_generation=1)
    stale = _terminal_match(
        "m-conflict",
        MatchLifecycleStatus.COMPLETED,
        MatchOutcomeReason.NORMAL_MATCHUP_COUNT,
        generation=1,
    )
    mgr._matches["m-conflict"] = stale
    with pytest.raises(PersistenceConflictError):
        mgr._persist_terminal_match(
            stale, release_players=True, expected_generation=0
        )
    assert mgr._matches["m-conflict"].generation == 2
    db.close()
    store.close()


@pytest.mark.asyncio
async def test_startup_repairs_missing_terminal_history(tmp_path: Path) -> None:
    from app.matches import MatchManager

    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    db = CharacterDatabase(":memory:")
    terminal = _terminal_match(
        "m-startup", MatchLifecycleStatus.COMPLETED, MatchOutcomeReason.NORMAL_MATCHUP_COUNT
    )
    store.save_match_transition(terminal, expected_generation=1)
    assert store.get_historical_match("m-startup") is None
    mgr = MatchManager(db, store=store)
    report, _, _, _, _, _ = await mgr.recover_from_store()
    assert report.history_repairs == 1
    assert store.get_historical_match("m-startup") is not None
    db.close()
    store.close()


def test_stale_generation_is_rejected(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    try:
        match = _terminal_match(
            "m2", MatchLifecycleStatus.COMPLETED, MatchOutcomeReason.NORMAL_MATCHUP_COUNT, generation=2
        )
        store.save_match_transition(match, expected_generation=1)
        stale = _terminal_match(
            "m2", MatchLifecycleStatus.COMPLETED, MatchOutcomeReason.NORMAL_MATCHUP_COUNT, generation=1
        )
        with pytest.raises(PersistenceConflictError):
            store.save_match_transition(stale, expected_generation=0)
    finally:
        store.close()


@pytest.mark.asyncio
async def test_concurrent_terminal_actions_are_serialized(tmp_path: Path) -> None:
    from app.database import CharacterDatabase, ImageMetadata, ImageValidationStatus, SpeciesKind
    from app.matches import MatchManager
    from app.scoring import SCORING_ROLES, DatasetKind

    db = CharacterDatabase(tmp_path / "chars.sqlite3")
    db.create_universe("naruto", "Naruto", active=True)
    for i in range(16):
        cid = f"c{i}"
        db.add_character(
            character_id=cid,
            universe_id="naruto",
            name=f"C{i}",
            species=SpeciesKind.HUMAN,
            rarity="Common",
            power=2,
            fit={role: 2 for role in SCORING_ROLES},
            canonical_version="v1",
            image=ImageMetadata(url_or_ref=f"https://example.com/{i}.png", status=ImageValidationStatus.VERIFIED),
        )
        db.submit_for_review(cid)
        db.approve_character(cid)
    db.publish_dataset("naruto", "naruto-v1", kind=DatasetKind.PRODUCTION)
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    mgr = MatchManager(
        db,
        store=store,
        clock=lambda: 1000.0,
        draw_source=SeededDrawSource(seed=7),
    )
    challenge = (
        await mgr.create_challenge(
            challenger_id="p1", chat_id="chat", universe_id="naruto"
        )
    ).challenge
    assert challenge is not None
    accepted = await mgr.accept_challenge(
        challenge_id=challenge.challenge_id, player_id="p2"
    )
    assert accepted.match is not None
    mid = accepted.match.match_id
    results = await asyncio.gather(
        mgr.forfeit_match(match_id=mid, player_id="p1"),
        mgr.forfeit_match(match_id=mid, player_id="p1"),
    )
    assert all(r.accepted for r in results)
    assert len(store.list_match_history(limit=100)) == 1
    db.close()
    store.close()


def test_historical_evaluations_are_not_recomputed(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    try:
        record = _history("immutable")
        from app.persistence.models import outcome_to_dict

        store._insert_history_in_tx(record)
        row = store._conn.execute(
            "SELECT outcome_json, total_player_1 FROM match_history WHERE match_id = ?",
            ("immutable",),
        ).fetchone()
        assert row["total_player_1"] == 420
        assert "normal_matchup_count" in row["outcome_json"]
        assert outcome_to_dict(record.outcome)["reason"] is not None
    finally:
        store.close()
