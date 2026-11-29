"""Synthetic defect reproducers. Strict xfails document unfixed guarantees.

Run with --runxfail to observe the defects as failures; no production data needed.
"""
from dataclasses import replace

import pytest

from app.database import CharacterDatabase, DatabaseError, import_catalogue_batch, import_evaluation_batch
from app.database.browser import CharacterBrowserService
from app.matches import MatchManager, MatchLifecycleStatus, MatchOutcomeReason
from app.persistence import PersistenceConflictError, SqliteMatchStore
from app.scoring import SCORING_ROLES
from test_competitive_integrity import _terminal_match
from test_database_foundation import _populate_approved_universe


def _item(cid: str) -> dict[str, object]:
    return dict(character_id=cid, name="Synthetic", canonical_version="v1",
                rarity="Common", power=2, fit={r: 2 for r in SCORING_ROLES})


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="AUD-02: nested connection contexts commit catalogue prefix")
def test_catalogue_batch_rolls_back_valid_prefix(tmp_path):
    with CharacterDatabase(tmp_path / "chars.db") as db:
        db.create_universe("synthetic", "Synthetic")
        bad = _item("bad")
        bad["power"] = 99
        with pytest.raises(DatabaseError):
            import_catalogue_batch(db, dict(format_version="KA-IMPORT-1.0", batch_type="catalogue",
                universe_id="synthetic", characters=[_item("good"), bad]))
        assert db.list_characters("synthetic") == ()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="AUD-02: evaluation import commits each record")
def test_evaluation_batch_rolls_back_valid_prefix(tmp_path):
    with CharacterDatabase(tmp_path / "chars.db") as db:
        db.create_universe("synthetic", "Synthetic")
        for cid in ("first", "second"):
            db.add_character(universe_id="synthetic", **_item(cid))
        evaluations = [dict(character_id="first", power=4, fit={r: 2 for r in SCORING_ROLES}),
                       dict(character_id="second", power=99, fit={r: 2 for r in SCORING_ROLES})]
        with pytest.raises(DatabaseError):
            import_evaluation_batch(db, dict(format_version="KA-IMPORT-1.0", batch_type="evaluation",
                universe_id="synthetic", evaluations=evaluations))
        assert db.get_character_entry("first").power == 2


@pytest.mark.asyncio
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="AUD-01: stale UI write replaces newer active gameplay state")
async def test_stale_manager_ui_write_preserves_newer_generation(tmp_path):
    with CharacterDatabase(tmp_path / "chars.db") as db:
        store = SqliteMatchStore(tmp_path / "matches.db")
        try:
            stale = replace(_terminal_match("synthetic-match", MatchLifecycleStatus.DRAFTING,
                            MatchOutcomeReason.VOLUNTARY_FORFEITURE),
                            outcome=None, generation=1)
            store.save_match_transition(stale)
            manager = MatchManager(db, store=store)
            manager._matches[stale.match_id] = stale
            newer = replace(stale, generation=2, turn_deadline_at=999.0)
            store.save_match_transition(newer, expected_generation=1)
            try:
                await manager.update_display_state(stale.match_id, media_ref="synthetic-media")
            except PersistenceConflictError:
                pass  # A rejected stale write also satisfies the persistence guarantee.
            persisted = store.load_match(stale.match_id)
            assert persisted.generation == 2
            assert persisted.turn_deadline_at == 999.0
        finally:
            store.close()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="AUD-04: token is checked against supplied old version, not current catalogue")
def test_browser_rejects_old_catalogue_selection(tmp_path):
    with CharacterDatabase(tmp_path / "chars.db") as db:
        _populate_approved_universe(db)
        db.publish_dataset("uni_alpha", "v1")
        browser = CharacterBrowserService(db)
        page = browser.browse_characters(universe_id="uni_alpha")
        db.publish_dataset("uni_alpha", "v2")
        detail = browser.get_character_detail(page.items[0].character_id, universe_id="uni_alpha",
            expected_catalogue_version=page.catalogue_version, selection_token=page.item_tokens[0])
        assert detail is None


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="AUD-03: startup reconciliation deletes a fresh pending accept")
def test_mongo_recovery_preserves_inflight_accept():
    import time
    from app.persistence import MongoMatchStore
    from test_mongo_and_migration import _FakeMongoDatabase
    fake = _FakeMongoDatabase()
    fake["matches"].insert_one({"_id": "inflight", "match_id": "inflight",
        "status": "drafting", "pending_commit": True, "pending_since": time.time()})
    fake["active_player_locks"].insert_one({"_id": "synthetic-player", "match_id": "inflight"})
    store = MongoMatchStore(database=fake)
    store.reconcile_orphan_locks()
    assert fake["matches"].find_one({"_id": "inflight"}) is not None


@pytest.mark.xfail(strict=True, raises=AttributeError, reason="AUD-05: Mongo catalogue import accesses SQLite _conn")
def test_catalogue_import_supports_mongo_backend():
    from app.database import MongoCharacterDatabase
    from test_mongo_and_migration import _FakeMongoDatabase
    db = MongoCharacterDatabase(database=_FakeMongoDatabase())
    db.create_universe("synthetic", "Synthetic")
    result = import_catalogue_batch(db, dict(format_version="KA-IMPORT-1.0", batch_type="catalogue",
        universe_id="synthetic", characters=[_item("good")]))
    assert result.imported_count == 1
