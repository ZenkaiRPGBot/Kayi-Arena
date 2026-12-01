"""Independent SQLite connections and backend-neutral generation contracts."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import pytest

from app.persistence import SqliteMatchStore, MongoMatchStore, PersistenceConflictError
from app.matches import MatchLifecycleStatus
from tests.mongo_fake import FakeMongoDatabase
from tests.test_mongo_replica_contracts import attempt


def test_challenge_transition_preserves_concurrently_written_message(monkeypatch):
    from app.matches.models import ChallengeStatus
    database = FakeMongoDatabase()
    store = MongoMatchStore(database=database)
    opened = attempt()[0]
    store.save_challenge(opened)
    collection = database["challenges"]
    update = collection.update_one
    def intervening(query, changes, **kwargs):
        if "status" in changes.get("$set", {}):
            update({"_id": opened.challenge_id}, {"$set": {"chat_id": "new-chat", "message_id": "latest"}})
        return update(query, changes, **kwargs)
    monkeypatch.setattr(collection, "update_one", intervening)
    store.save_challenge(replace(opened, status=ChallengeStatus.EXPIRED, generation=1))
    challenge, message = store.load_challenge(opened.challenge_id)
    assert message == "latest" and challenge.chat_id == "new-chat"


def test_sqlite_nested_auto_rollback_preserves_original_error():
    from app.database import CharacterDatabase
    with CharacterDatabase() as db:
        with pytest.raises(RuntimeError, match="original failure"):
            with db.transaction():
                with db.transaction():
                    db._manifest_cache["fixture"] = object()
                    db._conn.rollback()
                    raise RuntimeError("original failure")
        assert db._manifest_cache == {}


@pytest.mark.parametrize("mongo", [False, True])
def test_review_evaluation_import_has_backend_parity(mongo):
    from app.database import CharacterDatabase, MongoCharacterDatabase, import_catalogue_batch, import_evaluation_batch
    from tests.test_mongo_replica_contracts import catalogue
    db = MongoCharacterDatabase(database=FakeMongoDatabase()) if mongo else CharacterDatabase()
    try:
        db.create_universe("synthetic", "Synthetic", active=False)
        batch = catalogue()
        import_catalogue_batch(db, batch)
        db.submit_for_review("c0")
        result = import_evaluation_batch(db, dict(format_version="KA-IMPORT-1.0", batch_type="evaluation",
            universe_id="synthetic", evaluations=[dict(character_id="c0", power=3, fit=batch["characters"][0]["fit"])]))
        assert result.imported_count == 1
        assert db.get_character_entry("c0").status.value == "review"
        assert db.get_character_entry("c0").power == 3
    finally:
        db.close()


@pytest.mark.parametrize("mongo", [False, True])
@pytest.mark.parametrize("ratings", [{}, {"power": 3}, {"fit": {}}])
def test_incomplete_evaluation_import_is_rejected_without_changes(mongo, ratings):
    from app.database import CharacterDatabase, MongoCharacterDatabase, DatabaseError, import_catalogue_batch, import_evaluation_batch
    from tests.test_mongo_replica_contracts import catalogue
    db = MongoCharacterDatabase(database=FakeMongoDatabase()) if mongo else CharacterDatabase()
    try:
        db.create_universe("synthetic", "Synthetic", active=False)
        import_catalogue_batch(db, catalogue())
        before = db.get_character_entry("c0")
        with pytest.raises(DatabaseError):
            import_evaluation_batch(db, dict(format_version="KA-IMPORT-1.0", batch_type="evaluation",
                universe_id="synthetic", evaluations=[dict(character_id="c0", **ratings)]))
        assert db.get_character_entry("c0") == before
    finally:
        db.close()


@pytest.mark.asyncio
async def test_startup_rechecks_overdue_match_after_cas_conflict(tmp_path, monkeypatch):
    from app.matches import MatchManager
    from tests.test_persistence_recovery import _seed_db, FakeClock
    db = _seed_db(tmp_path / "characters.sqlite3")
    store = SqliteMatchStore(tmp_path / "recovery.sqlite3")
    clock = FakeClock()
    manager = MatchManager(db, store=store, clock=clock)
    try:
        matches = []
        for i in range(2):
            challenge = (await manager.create_challenge(challenger_id=f"a{i}", chat_id="chat", universe_id="naruto")).challenge
            matches.append((await manager.accept_challenge(challenge_id=challenge.challenge_id, player_id=f"b{i}")).match)
        clock.now = max(match.turn_deadline_at for match in matches) + 1
        save = store.save_match_transition
        injected = False

        def intervening(updated, **kwargs):
            nonlocal injected
            if updated.match_id == matches[0].match_id and not injected:
                injected = True
                first = store.load_match(updated.match_id)
                save(replace(first, generation=first.generation + 1,
                             turn_deadline_at=clock() + 500), expected_match=first)
            return save(updated, **kwargs)

        monkeypatch.setattr(store, "save_match_transition", intervening)
        recovering = MatchManager(db, store=store, clock=clock)
        report, _, _, restored, prompted, _ = await recovering.recover_from_store()
        assert injected
        assert report.restored_matches == 2 and len(restored) == 2
        assert recovering.get_match(matches[0].match_id).inactivity_claim_offered_to is None
        assert len(prompted) == 1 and prompted[0].match_id == matches[1].match_id
    finally:
        store.close()
        db.close()


def test_sqlite_competing_ui_writers_and_stale_gameplay(tmp_path):
    path = tmp_path / "writers.sqlite3"
    store = SqliteMatchStore(path)
    opened, accepted, original = attempt()
    store.save_challenge(opened)
    store.accept_challenge_and_create_match(accepted, original)
    barrier = Barrier(2)

    def write(i):
        writer = SqliteMatchStore(path)
        try:
            prior = writer.load_match(original.match_id)
            updated = replace(prior, display_state=replace(prior.display_state, media_ref=str(i)))
            barrier.wait(timeout=10)
            try:
                writer.save_match_transition(updated, expected_match=prior)
                return True
            except PersistenceConflictError:
                return False
        finally:
            writer.close()

    try:
        with ThreadPoolExecutor(2) as pool:
            assert sorted(pool.map(write, (0, 1))) == [False, True]
        winner = store.load_match(original.match_id)
        with pytest.raises(PersistenceConflictError):
            store.save_match_transition(replace(original, generation=1), expected_match=original)
        assert store.load_match(original.match_id) == winner
    finally:
        store.close()


def test_legacy_missing_optional_mongo_fields_remain_writable():
    db = FakeMongoDatabase()
    store = MongoMatchStore(database=db)
    original = attempt()[2]
    store.save_match_transition(original)
    db["matches"].update_one({"_id": original.match_id}, {"$unset": {"display_state": ""}})
    prior = store.load_match(original.match_id)
    updated = replace(prior, display_state=replace(prior.display_state, media_ref="new"))
    store.save_match_transition(updated, expected_match=prior)
    assert store.load_match(original.match_id) == updated
    with pytest.raises(PersistenceConflictError):
        store.save_match_transition(original, expected_match=prior)


@pytest.mark.asyncio
@pytest.mark.parametrize("mongo", [False, True])
async def test_terminal_message_then_display_update_preserves_completion_time(tmp_path, mongo):
    from app.database import CharacterDatabase
    from app.matches import MatchManager
    from app.matches.models import MatchOutcomeReason, MessageReference
    from tests.test_competitive_integrity import _terminal_match
    store = MongoMatchStore(database=FakeMongoDatabase()) if mongo else SqliteMatchStore(tmp_path / "terminal.sqlite3")
    db = CharacterDatabase()
    terminal = _terminal_match("terminal", MatchLifecycleStatus.COMPLETED,
                               MatchOutcomeReason.NORMAL_MATCHUP_COUNT)
    store.save_match_transition(terminal)
    manager = MatchManager(db, store=store, clock=lambda: terminal.updated_at + 100)
    manager._matches[terminal.match_id] = terminal
    try:
        result = await manager.replace_message_references(terminal.match_id, (MessageReference("chat", "message", "group"),))
        assert result.accepted
        result = await manager.update_display_state(terminal.match_id, media_ref="new")
        assert result.accepted
        assert store.load_match(terminal.match_id).updated_at == terminal.updated_at
        assert store.load_match(terminal.match_id).display_state.media_ref == "new"
    finally:
        db.close()
        store.close()


@pytest.mark.parametrize("mongo", [False, True])
def test_inconsistent_generation_and_deleted_state_are_rejected(tmp_path, mongo):
    store = MongoMatchStore(database=FakeMongoDatabase()) if mongo else SqliteMatchStore(tmp_path / "fences.sqlite3")
    original = replace(attempt()[2], generation=2)
    store.save_match_transition(original)
    try:
        with pytest.raises(PersistenceConflictError):
            store.save_match_transition(replace(original, generation=1), expected_match=original)
        with pytest.raises(PersistenceConflictError):
            store.save_match_transition(replace(original, generation=3), expected_match=original, expected_generation=1)
        missing = replace(original, match_id="absent")
        with pytest.raises(PersistenceConflictError):
            store.save_match_transition(missing, expected_match=missing)
        assert store.load_match("absent") is None
        assert store.load_match(original.match_id) == original
    finally:
        store.close()

@pytest.mark.asyncio
async def test_uncached_forfeit_preserves_concurrent_display_write(tmp_path, monkeypatch):
    from app.matches import MatchManager
    from tests.test_persistence_recovery import _seed_db

    store = SqliteMatchStore(tmp_path / "forfeit.sqlite3")
    try:
        with _seed_db(tmp_path / "characters-forfeit.sqlite3") as db:
            opened, accepted, match = attempt()
            store.save_challenge(opened)
            store.accept_challenge_and_create_match(accepted, match)
            manager = MatchManager(db, store=store)
            save = store.save_match_transition
            latest = replace(match, display_state=replace(match.display_state, media_ref="new"))
            def intervene(updated, **kwargs):
                save(latest, expected_match=match)
                save(updated, **kwargs)
            monkeypatch.setattr(store, "save_match_transition", intervene)
            with pytest.raises(PersistenceConflictError):
                await manager.forfeit_match(match_id=match.match_id, player_id="p1")
            assert store.load_match(match.match_id) == latest
    finally:
        store.close()

@pytest.mark.asyncio
async def test_acceptance_refreshes_stale_open_challenge_generation(tmp_path):
    from app.matches import MatchManager, MatchManagementErrorCode
    from tests.test_persistence_recovery import _seed_db

    store = SqliteMatchStore(tmp_path / "challenge-state.sqlite3")
    try:
        with _seed_db(tmp_path / "challenge-catalogue.sqlite3") as db:
            manager = MatchManager(db, store=store)
            original = (await manager.create_challenge(
                challenger_id="p1", chat_id="chat", universe_id="naruto"
            )).challenge
            updated = replace(original, game_mode="friendly", generation=original.generation + 1)
            store.save_challenge(updated)
            stale = await manager.accept_challenge(
                challenge_id=original.challenge_id, player_id="p2", expected_generation=original.generation
            )
            assert stale.error_code is MatchManagementErrorCode.STALE_CONTROL_GENERATION
            assert stale.challenge == updated
            accepted = await manager.accept_challenge(
                challenge_id=original.challenge_id, player_id="p2", expected_generation=updated.generation
            )
            assert accepted.accepted and accepted.match.game_mode == "friendly"
    finally:
        store.close()
