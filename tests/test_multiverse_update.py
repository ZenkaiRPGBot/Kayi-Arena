"""Integration tests and full match simulations for the Multiverse Update."""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from app.database import (
    CharacterBrowserService,
    CharacterDatabase,
    DatabaseError,
    DatabaseErrorCode,
    EvaluationStatus,
    bootstrap_naruto_database,
    bootstrap_one_piece_database,
    load_one_piece_into_db,
)
from app.matches import MatchManager
from app.persistence import SqliteMatchStore
from app.scoring import DatasetKind
from app.telegram.constants import ROLE_ORDER
from app.telegram.disclosure import PublicCharacterInfo, load_public_character_info_map
from app.telegram.texts import (
    render_archive_character_profile,
    render_revealed_character_card,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


async def _play_complete_match(
    manager: MatchManager,
    *,
    creator_id: str,
    opponent_id: str,
    universe_id: str,
    game_mode: str,
    use_skip_once: bool = True,
) -> object:
    c_res = await manager.create_challenge(
        challenger_id=creator_id,
        target_player_id=opponent_id,
        universe_id=universe_id,
        game_mode=game_mode,
        chat_id="group-1",
    )
    assert c_res.challenge is not None
    acc = await manager.accept_challenge(challenge_id=c_res.challenge.challenge_id, player_id=opponent_id)
    assert acc.match is not None
    current = acc.match
    assert current.universe_id == universe_id
    assert current.game_mode == game_mode

    skipped_done = False
    for _ in range(20):
        if current.status.value == "completed":
            break
        active = current.draft_snapshot.active_player_id
        assert active in (creator_id, opponent_id)
        shuf = await manager.shuffle_match(
            match_id=current.match_id,
            player_id=active,
            expected_revision=current.draft_snapshot.revision,
        )
        assert shuf.match is not None
        current = shuf.match
        assert current.draft_snapshot.held_character is not None

        if use_skip_once and not skipped_done and current.public_view.skips_remaining.get(active, 0) > 0:
            sk = await manager.skip_match_character(
                match_id=current.match_id,
                player_id=active,
                expected_revision=current.draft_snapshot.revision,
            )
            assert sk.match is not None
            current = sk.match
            assert current.draft_snapshot.held_character is None
            skipped_done = True
            shuf2 = await manager.shuffle_match(
                match_id=current.match_id,
                player_id=active,
                expected_revision=current.draft_snapshot.revision,
            )
            assert shuf2.match is not None
            current = shuf2.match
            assert current.draft_snapshot.held_character is not None

        avail = [r for r in ROLE_ORDER if current.draft_snapshot.teams[active].get(r) is None]
        assert avail, "Expected at least one available role"
        asg = await manager.assign_match_role(
            match_id=current.match_id,
            player_id=active,
            role=avail[0],
            expected_revision=current.draft_snapshot.revision,
        )
        assert asg.match is not None
        current = asg.match

    assert current.status.value == "completed"
    assert current.outcome is not None and current.outcome.resolution is not None
    return current


async def test_public_character_info_shared_source_and_approval_gate(tmp_path: Path) -> None:
    info_map = load_public_character_info_map()
    assert len(info_map) == 414
    assert sum(1 for k in info_map if k.startswith("dattebayo:")) == 236
    assert sum(1 for k in info_map if k.startswith("one_piece_")) == 178
    assert all(v.approved is True for k, v in info_map.items() if k.startswith("dattebayo:"))
    assert all(v.approved is False for k, v in info_map.items() if k.startswith("one_piece_"))

    with CharacterDatabase() as db:
        bootstrap_naruto_database(db, dataset_kind=DatasetKind.TEST, include_expansion=False)
        sample_char = db.list_characters("naruto", status=EvaluationStatus.APPROVED)[0]

        # Unapproved description must NOT leak onto /info or Draft Card
        unapproved = PublicCharacterInfo(
            character_id=sample_char.character_id,
            draft_description="Unapproved draft text",
            overview="Unapproved draft text",
            approved=False,
        )
        profile_unapproved = render_archive_character_profile(
            character=sample_char, universe_name="Naruto", public_info=unapproved
        )
        assert "Unapproved draft text" not in profile_unapproved
        assert "not yet available" in profile_unapproved.lower()

        # Approved description renders identically on both /info and Draft Card without ratings
        approved = PublicCharacterInfo(
            character_id=sample_char.character_id,
            draft_description="Uses signature jutsu and tactical positioning to control close-range engagements.",
            overview="Uses signature jutsu and tactical positioning to control close-range engagements.",
            approved=True,
        )
        profile_approved = render_archive_character_profile(
            character=sample_char, universe_name="Naruto", public_info=approved
        )
        assert approved.draft_description in profile_approved
        assert "Power" not in profile_approved and "Role Fit" not in profile_approved

        store = SqliteMatchStore(tmp_path / "matches.db")
        mgr = MatchManager(db, dataset_kind=DatasetKind.TEST, store=store)
        c_res = await mgr.create_challenge(
            challenger_id="u1", target_player_id="u2", universe_id="naruto", game_mode="friendly", chat_id="g1"
        )
        acc = await mgr.accept_challenge(challenge_id=c_res.challenge.challenge_id, player_id="u2")
        shuf = await mgr.shuffle_match(
            match_id=acc.match.match_id,
            player_id=acc.match.draft_snapshot.active_player_id,
            expected_revision=acc.match.draft_snapshot.revision,
        )
        draft_card = render_revealed_character_card(
            shuf.match,
            character=sample_char,
            universe_name="Naruto",
            player_names={"u1": "Alice", "u2": "Bob"},
            seconds_remaining=90,
            public_info=approved,
        )
        assert approved.draft_description in draft_card
        assert "Power" not in draft_card and "Role Fit" not in draft_card
        store.close()


async def test_one_piece_staging_idempotency_and_full_multiverse_matches(tmp_path: Path) -> None:
    db_path = tmp_path / "arena.db"
    store_path = tmp_path / "matches.db"

    with CharacterDatabase(db_path) as db:
        naruto_boot = bootstrap_naruto_database(db, dataset_kind=DatasetKind.TEST, include_expansion=False)
        assert naruto_boot.published_testing_version is not None

        # Default bootstrap stages 178 One Piece characters as inactive DRAFTs
        op_staged = bootstrap_one_piece_database(db, snapshot_path=tmp_path / "nonexistent.json")
        assert op_staged.total_in_dataset == 178
        assert op_staged.newly_imported == 178
        assert op_staged.draft_count == 178
        assert op_staged.universe_active is False
        assert op_staged.published_production_version is None
        assert [u.universe_id for u in db.list_eligible_universes(kind=DatasetKind.PRODUCTION)] == []

        # Repeatable / idempotent re-run creates 0 duplicates
        op_repeat = load_one_piece_into_db(db, activate=False, publish=False)
        assert op_repeat.newly_imported == 0
        assert len(db.list_characters("one_piece")) == 178

        # Production publication MUST block while One Piece images are pending
        with pytest.raises(DatabaseError) as exc_info:
            load_one_piece_into_db(db, activate=True, publish=True, dataset_kind=DatasetKind.PRODUCTION)
        assert exc_info.value.code is DatabaseErrorCode.PUBLICATION_BLOCKED

        # Test-kind publication preserves audited ratings and enables full multiverse simulation
        op_pub = load_one_piece_into_db(
            db,
            activate=True,
            publish=True,
            dataset_kind=DatasetKind.TEST,
            dataset_version="one_piece-test-v1",
        )
        assert op_pub.approved_count == 178
        assert op_pub.universe_active is True
        assert op_pub.published_production_version == "one_piece-test-v1"

        # Verify One Piece ratings match audited dataset verbatim
        audited = json.loads((REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json").read_text(encoding="utf-8"))
        for row in audited["evaluations"][:10]:
            entry = db.get_character_entry(row["character_id"])
            assert entry.power == row["power"]
            assert dict(entry.fit) == row["fit"]
            assert entry.rarity == row["rarity"]

        # Verify both Naruto and One Piece are eligible in TEST mode
        eligible = {u.universe_id for u in db.list_eligible_universes(kind=DatasetKind.TEST)}
        assert eligible == {"naruto", "one_piece"}

        # Verify One Piece Character Archive & /info search
        browser = CharacterBrowserService(db, dataset_kind=DatasetKind.TEST)
        luffy_res = browser.search_characters("Luffy", universe_id="one_piece")
        assert any(c.character_id == "one_piece_monkey_d_luffy" for c in luffy_res.items)

        # Simulate complete Ranked & Friendly matches in One Piece AND Naruto
        store = SqliteMatchStore(store_path)
        mgr = MatchManager(db, dataset_kind=DatasetKind.TEST, store=store)

        op_ranked = await _play_complete_match(
            mgr, creator_id="p1", opponent_id="p2", universe_id="one_piece", game_mode="ranked"
        )
        op_friendly = await _play_complete_match(
            mgr, creator_id="p1", opponent_id="p2", universe_id="one_piece", game_mode="friendly"
        )
        naruto_ranked = await _play_complete_match(
            mgr, creator_id="p5", opponent_id="p6", universe_id="naruto", game_mode="ranked"
        )

        # Cross-universe isolation & character uniqueness within each match
        for match in (op_ranked, op_friendly):
            all_cids = [
                slot
                for pid in ("p1", "p2")
                for slot in match.draft_snapshot.teams[pid].values()
                if slot is not None
            ]
            assert len(all_cids) == 14
            assert len(set(all_cids)) == 14
            assert all(cid.startswith("one_piece_") for cid in all_cids)

        naruto_cids = [
            slot
            for pid in ("p5", "p6")
            for slot in naruto_ranked.draft_snapshot.teams[pid].values()
            if slot is not None
        ]
        assert len(naruto_cids) == 14
        assert all(cid.startswith("dattebayo:") for cid in naruto_cids)

        # Simulate restart & active match recovery mid-draft
        c_mid = await mgr.create_challenge(
            challenger_id="p3", target_player_id="p4", universe_id="one_piece", game_mode="ranked", chat_id="g2"
        )
        acc_mid = await mgr.accept_challenge(challenge_id=c_mid.challenge.challenge_id, player_id="p4")
        shuf_mid = await mgr.shuffle_match(
            match_id=acc_mid.match.match_id,
            player_id=acc_mid.match.draft_snapshot.active_player_id,
            expected_revision=acc_mid.match.draft_snapshot.revision,
        )
        mid_id = shuf_mid.match.match_id
        store.close()

        reopened_store = SqliteMatchStore(store_path)
        reopened_mgr = MatchManager(db, dataset_kind=DatasetKind.TEST, store=reopened_store)
        report, _, _, resumed, _, _ = await reopened_mgr.recover_from_store()
        assert report is not None
        recovered = [m for m in resumed if m.match_id == mid_id]
        assert len(recovered) == 1
        assert recovered[0].universe_id == "one_piece"
        assert recovered[0].dataset_version == "one_piece-test-v1"

        # Verify match history persistence for p1
        hist = reopened_store.list_match_history(player_id="p1")
        assert len(hist) == 2
        assert all(h.universe_id == "one_piece" for h in hist)
        reopened_store.close()


def test_interrupted_import_recovery_atomic_rollback_and_approval_validation(tmp_path: Path) -> None:
    from app.database.io import import_catalogue_batch
    from scripts.activate_one_piece import activate_one_piece
    from scripts.approve_character_descriptions import (
        apply_review_export,
        approve_universe_verified,
        validate_replacement_description,
    )

    with CharacterDatabase(tmp_path / "recovery.db") as db:
        db.create_universe("one_piece", "One Piece", active=False)
        audited = json.loads((REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json").read_text(encoding="utf-8"))
        # Simulate interrupted import: first 5 catalogue entries exist WITHOUT evaluations
        cat_only = [
            {k: v for k, v in row.items() if k not in ("power", "fit", "evidence")}
            for row in audited["evaluations"][:5]
        ]
        import_catalogue_batch(
            db,
            {
                "format_version": audited["format_version"],
                "batch_type": "catalogue",
                "universe_id": "one_piece",
                "characters": cat_only,
            },
        )
        assert db.get_character_entry(audited["evaluations"][0]["character_id"]).power is None

        summary = load_one_piece_into_db(db, activate=False, publish=False)
        assert summary.newly_imported == 173
        assert summary.recovered_evaluations == 5
        assert db.get_character_entry(audited["evaluations"][0]["character_id"]).power is not None

        # Failed publication MUST NOT write snapshot or leave universe active
        snap_path = tmp_path / "approved_one_piece_snapshot.json"
        with pytest.raises(DatabaseError) as exc_info:
            activate_one_piece(db, snapshot_path=snap_path)
        assert exc_info.value.code is DatabaseErrorCode.PUBLICATION_BLOCKED
        assert not snap_path.exists()
        assert db.get_universe("one_piece").active is False

        # Unknown approved_character_ids must be rejected
        with pytest.raises(ValueError, match="Unknown character_id"):
            load_one_piece_into_db(
                db,
                activate=True,
                publish=True,
                approved_character_ids=["one_piece_does_not_exist"],
                dataset_kind=DatasetKind.TEST,
            )

        # Exact subset of approved_character_ids is respected
        subset_ids = [r["character_id"] for r in audited["evaluations"][:55]]
        sub_summary = load_one_piece_into_db(
            db,
            activate=True,
            publish=True,
            approved_character_ids=subset_ids,
            dataset_kind=DatasetKind.TEST,
            dataset_version="one_piece-subset-v1",
        )
        assert sub_summary.approved_count == 55
        assert sub_summary.draft_count == 123

    # Owner replacement validation rejects leaks & bad word counts
    assert validate_replacement_description("A legendary Attacker in ch. 500.")
    cand_doc = json.loads((REPO_ROOT / "data" / "audit" / "public_character_info_candidates.json").read_text(encoding="utf-8"))
    sample_cid = cand_doc["naruto_candidates"][0]["character_id"]
    bad_export = tmp_path / "bad_decisions.json"
    bad_export.write_text(
        json.dumps(
            {
                "decisions": [
                    {
                        "character_id": sample_cid,
                        "decision": "approved",
                        "suggested_description": "An unstoppable Attacker.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Invalid replacement description"):
        apply_review_export(bad_export, dry_run=True)

    # Universe-level Naruto approval dry-run approves all 236 verified entries
    naruto_dry = approve_universe_verified("naruto", dry_run=True)
    assert naruto_dry == {"approved": 236, "skipped": 0, "total": 236}


def test_one_piece_artwork_metadata_import_and_checksum_preservation(tmp_path: Path) -> None:
    import hashlib
    from app.database import ImageValidationStatus, ONE_PIECE_DATASET_PATH, ONE_PIECE_DATASET_SHA256

    raw_sha = hashlib.sha256(ONE_PIECE_DATASET_PATH.read_bytes()).hexdigest()
    assert raw_sha == ONE_PIECE_DATASET_SHA256

    manifest_path = REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["total_characters"] == 178
    assert manifest["usage_rights_cleared"] == 0
    assert all(e["canonical_incarnation"] != "resolved" for e in manifest["entries"])

    with CharacterDatabase(tmp_path / "artwork.db") as db:
        summary = load_one_piece_into_db(db, activate=False, publish=False)
        assert summary.newly_imported == 178
        sample = db.get_character_entry("one_piece_monkey_d_luffy")
        assert sample.image.url_or_ref.startswith("http")
        assert sample.image.status is ImageValidationStatus.PENDING


def test_one_piece_mongo_replica_set_transaction_if_configured() -> None:
    import os
    from urllib.parse import urlsplit
    from uuid import uuid4

    uri = os.environ.get("KAYI_TEST_MONGO_URI")
    if not uri:
        pytest.skip("KAYI_TEST_MONGO_URI not set (no local MongoDB replica set in this environment)")

    parsed = urlsplit(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}

    from pymongo import MongoClient
    from app.database import MongoCharacterDatabase

    db_name = f"kayi_test_multiverse_{uuid4().hex[:8]}"
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    try:
        with MongoCharacterDatabase(uri=uri, database_name=db_name, client=client) as mdb:
            staged = bootstrap_one_piece_database(mdb, snapshot_path=Path("nonexistent_snap.json"))
            assert staged.total_in_dataset == 178
            assert staged.universe_active is False

            with pytest.raises(DatabaseError) as exc_info:
                load_one_piece_into_db(mdb, activate=True, publish=True, dataset_kind=DatasetKind.PRODUCTION)
            assert exc_info.value.code is DatabaseErrorCode.PUBLICATION_BLOCKED
            assert mdb.get_universe("one_piece").active is False

            pub = load_one_piece_into_db(
                mdb,
                activate=True,
                publish=True,
                dataset_kind=DatasetKind.TEST,
                dataset_version="one_piece-mongo-test-v1",
            )
            assert pub.approved_count == 178
            assert pub.published_production_version == "one_piece-mongo-test-v1"
    finally:
        client.drop_database(db_name)
        client.close()
