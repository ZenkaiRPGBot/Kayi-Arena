"""Real replica-set contracts. Opt in with KAYI_TEST_MONGO_URI (loopback only).

These tests create/drop only a unique kayi_contract_* database. No .env loading,
production configuration, private characters or player records are used.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from dataclasses import replace
import os
from pathlib import Path
import tempfile
from threading import Barrier, Event
from uuid import uuid4
from urllib.parse import urlsplit

import pytest
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

from app.database import (
    DatabaseError, MongoCharacterDatabase, ImageMetadata, ImageValidationStatus,
    import_catalogue_batch, import_evaluation_batch,
)
from app.engine import CatalogEntry, SeededDrawSource, start_draft, project_public_view
from app.matches import ManagedMatch, MatchLifecycleStatus, TimeoutPolicy
from app.matches.models import ChallengeRecord, ChallengeStatus, ChallengeType
from app.persistence import MongoMatchStore, PersistenceConflictError
from app.persistence.models import PersistenceError
from app.scoring import SCORING_ROLES


@pytest.fixture
def replica_db():
    uri = os.environ.get("KAYI_TEST_MONGO_URI")
    if not uri:
        pytest.skip("real replica set not requested; set KAYI_TEST_MONGO_URI")
    parsed = urlsplit(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    assert parsed.username is None and parsed.password is None and "," not in parsed.netloc
    name = "kayi_contract_" + uuid4().hex
    client = MongoClient(uri, serverSelectionTimeoutMS=5000, appname=name, directConnection=True)
    try:
        hello = client.admin.command("hello")
        assert hello.get("setName") and hello.get("isWritablePrimary"), "loopback endpoint must be a replica-set primary"
        yield client[name]
    finally:
        assert name.startswith("kayi_contract_") and len(name) == len("kayi_contract_") + 32
        client.drop_database(name)
        client.close()


@pytest.fixture
def exclusive_failpoint(replica_db):
    """Serialize this suite's server-wide failpoint configuration across processes."""
    with (Path(tempfile.gettempdir()) / "kayi-contract-failpoint.lock").open("a+b") as lock:
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def attempt(mid="m1", cid="challenge", players=("p1", "p2")):
    challenge = ChallengeRecord(challenge_id=cid, challenge_type=ChallengeType.OPEN,
        challenger_id=players[0], target_player_id=None, universe_id="synthetic", game_mode="ranked",
        chat_id="synthetic-chat", status=ChallengeStatus.OPEN, created_at=1., expires_at=1000., generation=0)
    snap = start_draft(match_id=mid, players=players, universe_id="synthetic", mode="ranked",
        catalog=tuple(CatalogEntry(f"c{i}", "Common") for i in range(14)), rarity_weights={"Common":100.},
        dataset_version="synthetic-v1", draw_source=SeededDrawSource(1)).snapshot
    match = ManagedMatch(match_id=mid, challenge_id=cid, players=players, universe_id="synthetic",
        game_mode="ranked", dataset_version="synthetic-v1", status=MatchLifecycleStatus.DRAFTING,
        draft_snapshot=snap, public_view=project_public_view(snap), generation=0,
        turn_started_at=1., turn_deadline_at=121., turn_number_at_start=snap.turn_number or 1,
        extensions_remaining={p:1 for p in players}, timeout_policy=TimeoutPolicy(), created_at=1., updated_at=1.)
    accepted = replace(challenge, status=ChallengeStatus.ACCEPTED, generation=1, accepted_by=players[1], match_id=mid)
    return challenge, accepted, match


def catalogue(n=2):
    return dict(format_version="KA-IMPORT-1.0", batch_type="catalogue", universe_id="synthetic",
        characters=[dict(character_id=f"c{i}",name=f"Synthetic {i}",canonical_version="v1",rarity="Common",
                         power=2,fit={r:2 for r in SCORING_ROLES}) for i in range(n)])


def test_real_active_and_ui_cas_with_concurrent_writers(replica_db):
    stores = [MongoMatchStore(database=replica_db) for _ in range(2)]
    opened, accepted, original = attempt()
    stores[0].save_challenge(opened)
    stores[0].accept_challenge_and_create_match(accepted, original)
    barrier = Barrier(2)
    def write(i):
        current = stores[i].load_match(original.match_id)
        newer = replace(current, display_state=replace(current.display_state, media_ref=f"fixture-{i}"))
        barrier.wait(timeout=10)
        try:
            stores[i].save_match_transition(newer, expected_match=current)
            return True
        except PersistenceConflictError:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(write, (0,1))) == [False, True]
    stored = stores[0].load_match(original.match_id)
    advanced = replace(stored, generation=1, turn_deadline_at=500.)
    stores[0].save_match_transition(advanced, expected_match=stored, expected_generation=0)
    with pytest.raises(PersistenceConflictError):
        stores[1].save_match_transition(replace(original, generation=1), expected_match=original)
    assert stores[0].load_match(original.match_id) == advanced
    # Replaying an acknowledged acceptance must not replace advanced gameplay/UI.
    stores[1].accept_challenge_and_create_match(accepted, original)
    assert stores[0].load_match(original.match_id) == advanced


@pytest.mark.parametrize("same_challenge", [True, False])
def test_real_acceptance_competition_and_cancel_fence(replica_db, same_challenge):
    stores = [MongoMatchStore(database=replica_db) for _ in range(2)]
    attempts = [attempt(f"m{i}", "shared" if same_challenge else f"ch{i}") for i in range(2)]
    stores[0].save_challenge(attempts[0][0])
    if not same_challenge: stores[1].save_challenge(attempts[1][0])
    barrier = Barrier(2)
    def accept(i):
        barrier.wait(timeout=10)
        try:
            stores[i].accept_challenge_and_create_match(*attempts[i][1:])
            return True
        except PersistenceError:
            return False
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(accept, (0,1))) == [False, True]
    assert replica_db.matches.count_documents({}) == 1
    assert replica_db.active_player_locks.count_documents({}) == 2
    winner = replica_db.matches.find_one({})
    if not same_challenge:
        losing = next(opened for opened, _, _ in attempts if opened.challenge_id != winner["challenge_id"])
        assert stores[0].load_challenge(losing.challenge_id)[0] == losing
    opened = next(x[0] for x in attempts if x[0].challenge_id == winner["challenge_id"])
    with pytest.raises(PersistenceConflictError):
        stores[0].save_challenge(replace(opened,status=ChallengeStatus.CANCELLED,generation=1))
    assert stores[0].load_challenge(opened.challenge_id)[0].status is ChallengeStatus.ACCEPTED


class InjectedInterruption(RuntimeError):
    pass


class InterruptingDatabase:
    """Inject AFTER an actual server write, still inside the real transaction."""
    def __init__(self, db, after):
        self.client = db.client
        self.db = db
        self.after = after
        self.writes = 0

    def command(self, *args, **kwargs):
        return self.db.command(*args, **kwargs)

    def __getitem__(self, name):
        owner = self
        collection = self.db[name]
        class Collection:
            def __getattr__(self, method):
                target = getattr(collection,method)
                if method not in {"insert_one", "replace_one", "update_one"}: return target
                def write(*args, **kwargs):
                    result = target(*args, **kwargs)
                    owner.writes += 1
                    if owner.writes == owner.after: raise InjectedInterruption("synthetic interruption")
                    return result
                return write
        return Collection()


@pytest.mark.parametrize("after", [1,2,3,4])
def test_real_acceptance_rolls_back_each_interruption(replica_db, after):
    normal = MongoMatchStore(database=replica_db)
    opened, accepted, match = attempt()
    normal.save_challenge(opened)
    injected = InterruptingDatabase(replica_db, after)
    broken = MongoMatchStore(database=injected)
    with pytest.raises(PersistenceError) as failure:
        broken.accept_challenge_and_create_match(accepted, match)
    assert injected.writes == after
    assert isinstance(failure.value.__cause__, InjectedInterruption)
    assert normal.load_challenge(opened.challenge_id)[0] == opened
    assert replica_db.matches.count_documents({}) == 0
    assert replica_db.active_player_locks.count_documents({}) == 0
    normal.accept_challenge_and_create_match(accepted,match)
    assert normal.load_match(match.match_id) == match


def test_real_commit_connection_loss_and_recovery_do_not_delete_owner(replica_db, exclusive_failpoint):
    store = MongoMatchStore(database=replica_db)
    opened, accepted, match = attempt()
    store.save_challenge(opened)
    # Test-only mongod startup flag enables this command; no simulation of driver replies.
    initial = replica_db.client.admin.command({"configureFailPoint":"failCommand","mode":{"times":1},
        "data":{"failCommands":["commitTransaction"],"closeConnection":True,"appName":replica_db.name}})
    try:
        store.accept_challenge_and_create_match(accepted,match)
    finally:
        final = replica_db.client.admin.command({"configureFailPoint":"failCommand","mode":"off"})
    assert final["count"] == initial["count"] + 1
    assert store.load_match(match.match_id) == match
    assert store.load_active_player_locks() == {"p1":"m1","p2":"m1"}
    replica_db.matches.insert_one({"_id":"legacy","pending_commit":True,"pending_since":0.})
    replica_db.active_player_locks.insert_one({"_id":"legacy-player","player_id":"legacy-player","match_id":"legacy"})
    store.reconcile_orphan_locks()
    assert replica_db.matches.find_one({"_id":"legacy"}) is not None
    assert store.load_active_player_locks()["legacy-player"] == "legacy"
    assert store.load_match(match.match_id) == match


def test_real_atomic_import_rollback_and_duplicate_validation(replica_db):
    db = MongoCharacterDatabase(database=replica_db)
    db.create_universe("synthetic","Synthetic",active=False)
    bad = catalogue()
    bad["characters"][1]["power"] = 99
    with pytest.raises(DatabaseError): import_catalogue_batch(db,bad)
    assert db.list_characters("synthetic") == ()
    assert import_catalogue_batch(db,catalogue()).imported_count == 2
    evaluations = dict(format_version="KA-IMPORT-1.0",batch_type="evaluation",universe_id="synthetic",
        evaluations=[dict(character_id="c0",power=4,fit={r:2 for r in SCORING_ROLES}),
                     dict(character_id="c1",power=99,fit={r:2 for r in SCORING_ROLES})])
    with pytest.raises(DatabaseError): import_evaluation_batch(db,evaluations)
    assert db.get_character_entry("c0").power == 2
    with pytest.raises(DatabaseError): import_catalogue_batch(db,catalogue())
    assert len(db.list_characters("synthetic")) == 2
    assert db.list_eligible_universes() == ()


def test_real_publication_snapshot_is_immutable_under_competing_writers(replica_db):
    db = MongoCharacterDatabase(database=replica_db)
    db.create_universe("synthetic","Synthetic",active=True)
    import_catalogue_batch(db,catalogue(14))
    for entry in db.list_characters("synthetic"):
        db.update_image_metadata(entry.character_id,ImageMetadata(url_or_ref="https://example.invalid/fixture.png",status=ImageValidationStatus.VERIFIED))
        db.submit_for_review(entry.character_id)
        db.approve_character(entry.character_id)
    barrier = Barrier(2)
    def publish(_):
        other = MongoCharacterDatabase(database=replica_db)
        barrier.wait(timeout=10)
        try:
            return other.publish_dataset("synthetic","fixture-v1")[0].content_hash
        except (DatabaseError,DuplicateKeyError):
            return None
    with ThreadPoolExecutor(2) as pool:
        hashes = list(pool.map(publish,(0,1)))
    assert sum(h is not None for h in hashes) == 1
    assert replica_db.published_datasets.count_documents({}) == 1
    assert db.load_manifest("fixture-v1").content_hash == next(h for h in hashes if h)


def test_real_legacy_recovery_requires_maintenance_and_preserves_archive(replica_db):
    store = MongoMatchStore(database=replica_db)
    opened, accepted, match = attempt()
    store.save_challenge(opened)
    store.accept_challenge_and_create_match(accepted, match)
    with pytest.raises(PersistenceConflictError):
        store.recover_legacy_pending_acceptance(match.match_id, writers_stopped=True)
    replica_db.matches.update_one({"_id": match.match_id}, {"$set": {"pending_commit": True}})
    with pytest.raises(PersistenceConflictError):
        store.recover_legacy_pending_acceptance(match.match_id)
    assert store.recover_legacy_pending_acceptance(match.match_id, writers_stopped=True)
    assert not store.recover_legacy_pending_acceptance(match.match_id, writers_stopped=True)
    assert store.load_match(match.match_id) is None
    assert store.load_active_player_locks() == {}
    challenge = store.load_challenge(opened.challenge_id)[0]
    assert challenge.status is ChallengeStatus.OPEN and challenge.generation == 2
    assert replica_db.acceptance_recovery_archive.count_documents({}) == 1
    assert replica_db.match_history.count_documents({}) == 0


def test_real_reconciliation_cannot_recreate_lock_after_completion(replica_db):
    normal = MongoMatchStore(database=replica_db)
    opened, accepted, original = attempt()
    normal.save_challenge(opened)
    normal.accept_challenge_and_create_match(accepted, original)
    replica_db.active_player_locks.delete_many({})
    ready, resume = Event(), Event()

    class PausingDatabase:
        client = replica_db.client
        def __getitem__(self, name):
            collection = replica_db[name]
            class Collection:
                def __getattr__(self, method):
                    target = getattr(collection, method)
                    if name != "matches" or method != "update_one":
                        return target
                    def update(*args, **kwargs):
                        if not ready.is_set():
                            ready.set()
                            assert resume.wait(10)
                        return target(*args, **kwargs)
                    return update
            return Collection()

    recovery = MongoMatchStore(database=PausingDatabase())
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(recovery.reconcile_orphan_locks)
        try:
            assert ready.wait(10)
            normal.save_match_transition(replace(original, status=MatchLifecycleStatus.ABANDONED, generation=1),
                                         expected_match=original, release_players=True)
        finally:
            resume.set()
        future.result(timeout=20)
    assert normal.load_active_player_locks() == {}


def test_real_caught_nested_import_failure_aborts_outer_transaction(replica_db):
    db = MongoCharacterDatabase(database=replica_db)
    db.create_universe("synthetic", "Synthetic", active=False)
    bad = catalogue()
    bad["characters"][1]["power"] = 99
    def outer(view):
        try:
            import_catalogue_batch(view, bad)
        except DatabaseError:
            pass
    with pytest.raises(RuntimeError, match="nested operation failed"):
        db.atomic_operation(outer)
    assert db.list_characters("synthetic") == ()


def test_real_approval_fences_a_concurrent_evaluation_editor(replica_db):
    db = MongoCharacterDatabase(database=replica_db)
    db.create_universe("synthetic", "Synthetic", active=False)
    import_catalogue_batch(db, catalogue())
    db.submit_for_review("c0")
    read, resume, editing = Event(), Event(), Event()
    class PausingApproval(MongoCharacterDatabase):
        def get_character_entry(self, cid):
            entry = super().get_character_entry(cid)
            if not read.is_set():
                read.set()
                assert resume.wait(10)
            return entry
    approver = PausingApproval(database=replica_db)
    from pymongo.monitoring import CommandListener
    class FenceListener(CommandListener):
        def started(self, event):
            if (event.command_name == "update" and event.command.get("update") == "transaction_fences"
                    and "txnNumber" in event.command and "autocommit" in event.command):
                editing.set()
        def succeeded(self, event):
            pass
        def failed(self, event):
            pass
    editor_client = MongoClient(os.environ["KAYI_TEST_MONGO_URI"], directConnection=True,
                                event_listeners=[FenceListener()], serverSelectionTimeoutMS=5000)
    def edit():
        try:
            editor_db = MongoCharacterDatabase(database=editor_client[replica_db.name])
            return editor_db.update_character_evaluation("c0", power=4, fit={r: 2 for r in SCORING_ROLES})
        finally:
            editor_client.close()
    with ThreadPoolExecutor(2) as pool:
        approving = pool.submit(approver.approve_character, "c0")
        try:
            assert read.wait(10)
            editor = pool.submit(edit)
            assert editing.wait(10)
            with pytest.raises(TimeoutError):
                editor.result(timeout=0.2)
        finally:
            resume.set()
        approving.result(timeout=20)
        with pytest.raises(DatabaseError):
            editor.result(timeout=20)
    stored = db.get_character_entry("c0")
    assert stored.power == 2 and stored.status.value == "approved"

def test_real_legacy_generation_default_fences_acceptance(replica_db):
    store = MongoMatchStore(database=replica_db)
    opened, accepted, match = attempt()
    store.save_challenge(opened)
    replica_db.challenges.update_one({"_id": opened.challenge_id}, {"$unset": {"generation": ""}})
    assert store.load_challenge(opened.challenge_id)[0].generation == 1
    with pytest.raises(PersistenceConflictError):
        store.accept_challenge_and_create_match(accepted, match)
    store.accept_challenge_and_create_match(replace(accepted, generation=2), match)
    assert store.load_challenge(opened.challenge_id)[0].generation == 2


def test_real_direct_add_and_batch_import_share_name_fence(replica_db):
    db = MongoCharacterDatabase(database=replica_db)
    db.create_universe("synthetic", "Synthetic", active=False)
    batch = catalogue(1)
    gate = Barrier(2)

    def add(direct):
        gate.wait(timeout=10)
        try:
            if direct:
                db.add_character(character_id="other", universe_id="synthetic", name="synthetic 0",
                                 canonical_version="v1", rarity="Common")
            else:
                import_catalogue_batch(db, batch)
            return True
        except DatabaseError:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(add, (True, False))) == [False, True]
    assert len(db.list_characters("synthetic")) == 1

@pytest.mark.asyncio
async def test_real_committed_acceptance_recovered_after_caller_loses_result(replica_db, tmp_path):
    from app.matches import MatchManager
    from tests.test_persistence_recovery import _seed_db

    class LostResultStore(MongoMatchStore):
        fail_readback = False

        def accept_challenge_and_create_match(self, challenge, match):
            super().accept_challenge_and_create_match(challenge, match)
            self.fail_readback = True
            raise PersistenceError("synthetic result lost after actual commit")

        def load_challenge(self, challenge_id):
            if self.fail_readback:
                self.fail_readback = False
                raise PersistenceError("synthetic readback outage")
            return super().load_challenge(challenge_id)

    store = LostResultStore(database=replica_db)
    with _seed_db(tmp_path / "catalogue.sqlite3") as catalogue_db:
        manager = MatchManager(catalogue_db, store=store)
        challenge = (await manager.create_challenge(
            challenger_id="p1", chat_id="chat", universe_id="naruto"
        )).challenge
        with pytest.raises(PersistenceError):
            await manager.accept_challenge(challenge_id=challenge.challenge_id, player_id="p2")
        result = await manager.accept_challenge(challenge_id=challenge.challenge_id, player_id="p2")
        assert result.accepted and manager.get_active_match_for_player("p2") == result.match
        replay = await manager.accept_challenge(challenge_id=challenge.challenge_id, player_id="p2")
        assert not replay.accepted
        assert replica_db.matches.count_documents({}) == 1
        assert store.load_active_player_locks() == {"p1": result.match.match_id, "p2": result.match.match_id}
