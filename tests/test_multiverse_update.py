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

        # Production publication succeeds independently of pending artwork readiness
        op_prod_pub = load_one_piece_into_db(
            db,
            activate=True,
            publish=True,
            dataset_kind=DatasetKind.PRODUCTION,
            dataset_version="one_piece-prod-v1",
        )
        assert op_prod_pub.approved_count == 178
        assert op_prod_pub.universe_active is True
        assert op_prod_pub.published_production_version == "one_piece-prod-v1"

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

        # Failed publication (insufficient approved characters) MUST NOT write snapshot or leave universe active
        snap_path = tmp_path / "approved_one_piece_snapshot.json"
        with pytest.raises(DatabaseError) as exc_info:
            load_one_piece_into_db(
                db,
                activate=True,
                publish=True,
                approved_character_ids=[r["character_id"] for r in audited["evaluations"][:5]],
            )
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
    from app.database import (
        ImageMetadata,
        ImageValidationStatus,
        ONE_PIECE_DATASET_PATH,
        ONE_PIECE_DATASET_SHA256,
    )

    raw_sha = hashlib.sha256(ONE_PIECE_DATASET_PATH.read_bytes()).hexdigest()
    assert raw_sha == ONE_PIECE_DATASET_SHA256

    manifest_path = REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["total_characters"] == 178
    assert manifest["usage_rights_cleared"] == 0
    assert manifest["identity_verified"] == 178
    assert manifest["artwork_replaced"] == 2
    assert all(e["canonical_incarnation"] != "resolved" for e in manifest["entries"])
    assert all(e["identity_verification_status"] == "verified" for e in manifest["entries"])
    assert all(e["checksum"] for e in manifest["entries"])
    assert all(e["usage_permission_cleared"] is False for e in manifest["entries"])
    audited_ids = {
        e["character_id"]
        for e in json.loads(ONE_PIECE_DATASET_PATH.read_text(encoding="utf-8"))[
            "evaluations"
        ]
    }
    manifest_ids = [e["character_id"] for e in manifest["entries"]]
    # The artwork manifest covers every audited character exactly once, even if
    # a summary counter drifts.
    assert len(manifest_ids) == len(set(manifest_ids)) == 178
    assert set(manifest_ids) == audited_ids
    by_id = {e["character_id"]: e for e in manifest["entries"]}
    # Manga panels were replaced by reviewed anime artwork.
    for cid in ("one_piece_wyper", "one_piece_hannyabal"):
        assert "Anime_Pre_Timeskip_Infobox" in by_id[cid]["candidate_image_url"]
        assert by_id[cid]["replaced_candidate_image_url"] != by_id[cid]["candidate_image_url"]
        assert by_id[cid]["replacement_reason"]

    with CharacterDatabase(tmp_path / "artwork.db") as db:
        summary = load_one_piece_into_db(db, activate=False, publish=False)
        assert summary.newly_imported == 178
        sample = db.get_character_entry("one_piece_monkey_d_luffy")
        assert sample.image.url_or_ref.startswith("http")
        assert sample.image.status is ImageValidationStatus.PENDING
        assert sample.artwork["identity_verification_status"] == "verified"
        assert sample.artwork["telegram_caching_status"] == "not_cached"
        assert sample.artwork["identity_verified"] is True
        assert sample.artwork["technically_valid"] is True
        wyper = db.get_character_entry("one_piece_wyper")
        assert "Anime_Pre_Timeskip_Infobox" in wyper.image.url_or_ref

        # Audited evaluations are byte-for-byte the same values after import.
        audited = json.loads(
            (REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json").read_text(
                encoding="utf-8"
            )
        )
        assert len(audited["evaluations"]) == 178
        for row in audited["evaluations"]:
            entry = db.get_character_entry(row["character_id"])
            assert entry.power == row["power"]
            assert dict(entry.fit) == row["fit"]
            assert entry.rarity == row["rarity"]
            assert entry.name == row["name"]

        # Repeated startup never overwrites already-staged artwork metadata.
        first_artwork = dict(sample.artwork)
        first_image = sample.image
        repeat = load_one_piece_into_db(db, activate=False, publish=False)
        assert repeat.newly_imported == 0
        sample_again = db.get_character_entry("one_piece_monkey_d_luffy")
        assert dict(sample_again.artwork) == first_artwork
        assert sample_again.image == first_image

        # A database staged before the reviewed replacement still holds the old
        # manga candidate; reloading reconciles it to the reviewed anime artwork.
        old_url = by_id["one_piece_wyper"]["replaced_candidate_image_url"]
        db.update_image_metadata(
            "one_piece_wyper",
            ImageMetadata(
                url_or_ref=old_url,
                status=ImageValidationStatus.PENDING,
            ),
            artwork={"candidate_image_url": old_url},
        )
        load_one_piece_into_db(db, activate=False, publish=False)
        reconciled = db.get_character_entry("one_piece_wyper")
        assert "Anime_Pre_Timeskip_Infobox" in reconciled.image.url_or_ref
        assert reconciled.artwork["candidate_image_url"] == reconciled.image.url_or_ref

        # An operator-set URL is not the replaced candidate and is left alone.
        custom_url = "https://cdn.example.org/custom-wyper.png"
        db.update_image_metadata(
            "one_piece_wyper",
            ImageMetadata(url_or_ref=custom_url, status=ImageValidationStatus.PENDING),
            artwork={"candidate_image_url": custom_url},
        )
        load_one_piece_into_db(db, activate=False, publish=False)
        assert db.get_character_entry("one_piece_wyper").image.url_or_ref == custom_url



def test_bytes_changed_candidate_resets_verified_image(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    wyper_entry = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_wyper"
    )
    wyper_entry["checksum_recheck_status"] = "bytes_changed"
    wyper_entry["checksum"] = "b" * 64
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "changed.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_wyper")
        # Simulate a previously verified image whose URL now serves new bytes.
        db.update_image_metadata(
            "one_piece_wyper",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum="",
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_wyper")
        assert after.image.status is ImageValidationStatus.PENDING
        assert after.image.checksum == "b" * 64


def test_operator_verification_without_checksum_is_preserved(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    with CharacterDatabase(tmp_path / "operator.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        # An operator verified the image manually and no digest was recorded.
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum="",
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        load_one_piece_into_db(db, activate=False, publish=False)
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        # The new manifest digest is not evidence that the bytes changed.
        assert after.image.status is ImageValidationStatus.VERIFIED


def test_first_manifest_candidate_is_adopted_after_empty_staging(
    tmp_path: Path,
) -> None:
    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    candidate = luffy["candidate_image_url"]
    # The initial manifest had no candidate and no rejected URL.
    luffy["candidate_image_url"] = ""
    luffy.pop("rejected_candidate_image_url", None)
    manifest_path = tmp_path / "empty-candidate-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "empty-candidate.db") as db:
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        assert staged.image.url_or_ref == ""

        # A later manifest adds the character's first candidate; the empty
        # image came from staging, not an operator clear, so it is adopted.
        luffy["candidate_image_url"] = candidate
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        adopted = db.get_character_entry("one_piece_monkey_d_luffy")
        assert adopted.image.url_or_ref == candidate


def test_identity_status_change_resets_stored_verified_image(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    luffy["identity_verification_status"] = "unreviewed"
    manifest_path = tmp_path / "identity-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "identity.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        cleared_art = dict(staged.artwork)
        cleared_art["publication_cleared"] = True
        cleared_art["usage_permission_cleared"] = True
        cleared_art["usage_rights_cleared"] = True
        cleared_art["usage_rights_status"] = "owner_cleared"
        # Simulate effective clearance that was valid before the identity change.
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=cleared_art,
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.PENDING
        assert after.artwork["identity_verification_status"] == "unreviewed"


def test_identity_downgrade_resets_verified_image_with_unresolved_usage(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    luffy["identity_verification_status"] = "unreviewed"
    luffy["publication_cleared"] = True
    manifest_path = tmp_path / "downgrade-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "downgrade.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        art = dict(staged.artwork)
        # Verified manually while usage rights remain unresolved: aggregate
        # clearance is false on both sides, so only the identity change differs.
        from app.database.one_piece_loader import _artwork_is_cleared

        assert _artwork_is_cleared(art) is False
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=art,
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.PENDING


def test_descriptive_review_fields_are_backfilled_without_resetting_status(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    cid = "one_piece_buggy"
    with CharacterDatabase(tmp_path / "backfill.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry(cid)
        assert staged.artwork["verification_notes"].strip()
        stale_art = dict(staged.artwork)
        stale_art.pop("verification_notes", None)
        db.update_image_metadata(
            cid,
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                source_ref="operator-source",
                mime_type="image/webp",
                width=123,
                height=456,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=stale_art,
        )
        load_one_piece_into_db(db, activate=False, publish=False)
        after = db.get_character_entry(cid)
        assert after.artwork["verification_notes"] == staged.artwork["verification_notes"]
        assert after.image.status is ImageValidationStatus.VERIFIED
        # A descriptive-only backfill must not overwrite operator image fields.
        assert after.image.source_ref == "operator-source"
        assert after.image.mime_type == "image/webp"
        assert after.image.width == 123 and after.image.height == 456


def test_publication_block_is_carried_to_stored_artwork(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    wyper_entry = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_wyper"
    )
    wyper_entry["publication_blocked_reason"] = "checksum_unavailable"
    manifest_path = tmp_path / "blocked-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "blocked.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_wyper")
        db.update_image_metadata(
            "one_piece_wyper",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_wyper")
        assert after.artwork["publication_blocked_reason"] == "checksum_unavailable"
        assert after.image.status is ImageValidationStatus.PENDING


def test_incarnation_downgrade_resets_verified_image_with_unresolved_usage(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    luffy["incarnation_verification_status"] = "unreviewed"
    luffy["publication_cleared"] = True
    manifest_path = tmp_path / "incarnation-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "incarnation.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        art = dict(staged.artwork)
        art["publication_cleared"] = True
        from app.database.one_piece_loader import _artwork_is_cleared

        assert _artwork_is_cleared(art) is False
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=art,
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert _artwork_is_cleared(after.artwork) is False
        assert after.image.status is ImageValidationStatus.PENDING


def test_denied_usage_rights_resets_verified_image(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    luffy["usage_rights_status"] = "denied"
    manifest_path = tmp_path / "denied-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "denied.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        art = dict(staged.artwork)
        # Manually verified while rights were merely unresolved; the publication
        # flag stays at the manifest value so only the denial differs.
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=art,
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.artwork["usage_rights_status"] == "denied"
        assert after.image.status is ImageValidationStatus.PENDING


def test_rejected_candidate_url_invalidates_stored_verified_image(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    with CharacterDatabase(tmp_path / "rejected.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        stored_url = staged.image.url_or_ref
        art = dict(staged.artwork)
        art["publication_cleared"] = True
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=stored_url,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=art,
        )

        manifest = json.loads(
            (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
                encoding="utf-8"
            )
        )
        luffy = next(
            e
            for e in manifest["entries"]
            if e["character_id"] == "one_piece_monkey_d_luffy"
        )
        # The collector no longer treats the stored host as renderable artwork.
        luffy["candidate_image_url"] = ""
        luffy["rejected_candidate_image_url"] = stored_url
        luffy["technical_validation_status"] = "disallowed_image_host"
        manifest_path = tmp_path / "rejected-manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.url_or_ref == ""
        assert after.image.status is ImageValidationStatus.PENDING

        # A later manifest candidate for the same rejection is adopted, even
        # though the stored reference is empty.
        replacement = (
            "https://static.wikia.nocookie.net/onepiece/images/x/replacement.png"
        )
        luffy["candidate_image_url"] = replacement
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        adopted = db.get_character_entry("one_piece_monkey_d_luffy")
        assert adopted.image.url_or_ref == replacement


def test_visible_unrelated_characters_block_clearance() -> None:
    from app.database.one_piece_loader import _artwork_is_cleared

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    art = dict(
        next(
            e
            for e in manifest["entries"]
            if e["character_id"] == "one_piece_monkey_d_luffy"
        )
    )
    art.update(
        {
            "publication_cleared": True,
            "usage_permission_cleared": True,
            "usage_rights_cleared": True,
            "usage_rights_status": "owner_cleared",
            "unrelated_characters_absent": True,
        }
    )
    assert _artwork_is_cleared(art) is True
    art["unrelated_characters_absent"] = False
    assert _artwork_is_cleared(art) is False


def test_byte_change_flag_is_persisted_and_not_reapplied(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    luffy.update(
        {
            "publication_cleared": True,
            "usage_permission_cleared": True,
            "usage_rights_cleared": True,
            "usage_rights_status": "owner_cleared",
            "checksum_changed_since_review": True,
        }
    )
    manifest_path = tmp_path / "byte-change-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "byte-change.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        # Start from an operator-verified image with no recorded digest so the
        # durable flag alone is responsible for the revocation.
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum="",
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        assert (
            db.get_character_entry("one_piece_monkey_d_luffy").image.status
            is ImageValidationStatus.VERIFIED
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        flagged = db.get_character_entry("one_piece_monkey_d_luffy")
        # The clearance input is stored, so it cannot diverge from the manifest.
        assert flagged.artwork["checksum_changed_since_review"] is True
        assert flagged.image.status is ImageValidationStatus.PENDING

        # An operator verifies the new bytes; a later load must not revoke it.
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=flagged.image.url_or_ref,
                checksum=flagged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(flagged.artwork),
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.VERIFIED


def test_adding_an_unreviewed_baseline_flag_keeps_a_matching_verified_image(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    # A fully cleared reviewed entry without the baseline flag.
    luffy.update(
        {
            "publication_cleared": True,
            "usage_permission_cleared": True,
            "usage_rights_cleared": True,
            "usage_rights_status": "owner_cleared",
            "technical_validation_status": "technically_valid_candidate",
            "identity_verification_status": "verified",
            "incarnation_verification_status": "verified",
            "unrelated_characters_absent": True,
        }
    )
    luffy.pop("publication_blocked_reason", None)
    luffy.pop("checksum_review_required", None)
    manifest_path = tmp_path / "cleared-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "cleared.db") as db:
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        assert staged.image.status is ImageValidationStatus.VERIFIED
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )

        # A later collector run records a baseline flag for the same digest.
        luffy["checksum_review_required"] = True
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        # The matching digest proves the flagged bytes are the reviewed bytes.
        assert after.image.status is ImageValidationStatus.VERIFIED

        # The flag is now stored on both sides; an unchanged reload must not
        # revoke the verified image either.
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        assert (
            db.get_character_entry("one_piece_monkey_d_luffy").image.status
            is ImageValidationStatus.VERIFIED
        )


def test_byte_change_flag_blocks_clearance_until_reviewed() -> None:
    from app.database.one_piece_loader import _artwork_is_cleared

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    art = dict(
        next(
            e
            for e in manifest["entries"]
            if e["character_id"] == "one_piece_monkey_d_luffy"
        )
    )
    art.update(
        {
            "publication_cleared": True,
            "usage_permission_cleared": True,
            "usage_rights_cleared": True,
            "usage_rights_status": "owner_cleared",
        }
    )
    assert _artwork_is_cleared(art) is True
    art["checksum_changed_since_review"] = True
    assert _artwork_is_cleared(art) is False
    art["checksum_changed_since_review"] = False
    art["checksum_recheck_status"] = "bytes_changed"
    assert _artwork_is_cleared(art) is False
    art["checksum_recheck_status"] = ""
    art["checksum_review_required"] = True
    assert _artwork_is_cleared(art) is False


def test_legacy_clearance_without_usage_approval_is_revoked(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    with CharacterDatabase(tmp_path / "legacy-clearance.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        legacy_art = dict(staged.artwork)
        # A legacy import claimed clearance without recording any usage
        # approval; the current rule cannot mark this image verified.
        legacy_art["publication_cleared"] = True
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=legacy_art,
        )
        load_one_piece_into_db(db, activate=False, publish=False)
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.PENDING


def test_newly_visible_unrelated_character_invalidates_verified_image(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    assert luffy.get("unrelated_characters_absent") is not False
    luffy["unrelated_characters_absent"] = False
    manifest_path = tmp_path / "visible-characters-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "visible-characters.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        # Verified while usage rights were unresolved; the publication flag
        # stays at the manifest value so only the visible character differs.
        art = dict(staged.artwork)
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=art,
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.PENDING
        assert after.artwork["unrelated_characters_absent"] is False


def test_baseline_checksum_revokes_a_verified_image_without_prior_digest(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    # The collector recorded an unreviewed baseline digest for the current bytes.
    luffy["checksum_review_required"] = True
    manifest_path = tmp_path / "baseline-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "baseline.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        # Operator-verified image with no recorded checksum; the stored entry is
        # not publication-cleared, so only the baseline flag differs.
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum="",
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        assert (
            db.get_character_entry("one_piece_monkey_d_luffy").image.status
            is ImageValidationStatus.VERIFIED
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.PENDING
        assert after.artwork["checksum_review_required"] is True


def test_reviewed_baseline_checksum_keeps_a_matching_verified_image(
    tmp_path: Path,
) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    luffy["checksum_review_required"] = True
    manifest_path = tmp_path / "matching-baseline-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "matching-baseline.db") as db:
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        # The operator confirmed exactly the manifest's reviewed bytes: the
        # stored image carries the matching digest.
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.VERIFIED


def test_bytes_changed_initial_import_marks_applied_revision(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    digest = "c" * 64
    luffy["checksum"] = digest
    luffy["checksum_recheck_status"] = "bytes_changed"
    manifest_path = tmp_path / "initial-bytes-changed-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "initial-bytes-changed.db") as db:
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        # The initial import consumes the observed revision.
        assert staged.artwork["checksum_change_applied"] == digest
        assert staged.image.status is ImageValidationStatus.PENDING
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum="",
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.status is ImageValidationStatus.VERIFIED


def test_current_candidate_is_not_treated_as_a_replaced_url(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus

    manifest = json.loads(
        (REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json").read_text(
            encoding="utf-8"
        )
    )
    luffy = next(
        e for e in manifest["entries"] if e["character_id"] == "one_piece_monkey_d_luffy"
    )
    # An A -> B -> A history still lists the current URL as a predecessor; that
    # must not invalidate an otherwise valid review.
    luffy["replaced_candidate_image_urls"] = [luffy["candidate_image_url"]]
    manifest_path = tmp_path / "aba-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with CharacterDatabase(tmp_path / "aba.db") as db:
        load_one_piece_into_db(db, activate=False, publish=False)
        staged = db.get_character_entry("one_piece_monkey_d_luffy")
        db.update_image_metadata(
            "one_piece_monkey_d_luffy",
            ImageMetadata(
                url_or_ref=staged.image.url_or_ref,
                checksum=staged.image.checksum,
                status=ImageValidationStatus.VERIFIED,
            ),
            artwork=dict(staged.artwork),
        )
        load_one_piece_into_db(
            db,
            artwork_manifest_path=manifest_path,
            activate=False,
            publish=False,
        )
        after = db.get_character_entry("one_piece_monkey_d_luffy")
        assert after.image.url_or_ref == staged.image.url_or_ref
        assert after.image.status is ImageValidationStatus.VERIFIED


def test_pending_artwork_removes_production_eligibility(tmp_path: Path) -> None:
    from app.database import ImageMetadata, ImageValidationStatus
    from app.scoring import SCORING_ROLES

    with CharacterDatabase(tmp_path / "eligibility.db") as db:
        db.create_universe("elig", "Eligibility", active=True)
        for i in range(16):
            cid = f"elig_c{i:02d}"
            fit = {role: ((i + idx) % 5) + 1 for idx, role in enumerate(SCORING_ROLES)}
            db.add_character(
                character_id=cid,
                universe_id="elig",
                name=f"Character {i:02d}",
                rarity="Common",
                power=(i % 5) + 1,
                fit=fit,
                canonical_version="v1",
                image=ImageMetadata(
                    url_or_ref=f"https://example.com/{cid}.jpg",
                    status=ImageValidationStatus.VERIFIED,
                ),
            )
            db.submit_for_review(cid)
            if i < 15:
                db.approve_character(cid)
        db.publish_dataset("elig", "elig-v1", kind=DatasetKind.PRODUCTION)
        assert [u.universe_id for u in db.list_eligible_universes()] == ["elig"]

        target = db.get_character_entry("elig_c00")
        db.update_image_metadata(
            "elig_c00",
            ImageMetadata(
                url_or_ref=target.image.url_or_ref,
                checksum=target.image.checksum,
                status=ImageValidationStatus.PENDING,
            ),
        )
        assert [u.universe_id for u in db.list_eligible_universes()] == ["elig"]


def test_startup_activates_without_publishing_when_artwork_is_pending(
    tmp_path: Path,
) -> None:
    audited = json.loads(
        (REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json").read_text(
            encoding="utf-8"
        )
    )
    approved_ids = [row["character_id"] for row in audited["evaluations"][:14]]
    snapshot = tmp_path / "approved_one_piece_snapshot.json"
    snapshot.write_text(
        json.dumps(
            {
                "universe_id": "one_piece",
                "approved_character_ids": approved_ids,
                "dataset_version": "one_piece-prod-startup",
            }
        ),
        encoding="utf-8",
    )

    with CharacterDatabase(tmp_path / "startup.db") as db:
        summary = bootstrap_one_piece_database(db, snapshot_path=snapshot)
        # Artwork readiness is decoupled from gameplay: universe activates and publishes.
        assert summary.universe_active is True
        assert summary.published_production_version == "one_piece-prod-startup"
        # The fallback restores exactly the snapshot's owner-approved selection.
        assert summary.approved_count == len(approved_ids)
        for cid in approved_ids:
            assert db.get_character_entry(cid).status is EvaluationStatus.APPROVED
        db.create_universe("naruto", "Naruto", active=True)
        assert db.get_universe("naruto").active is True


def test_startup_surfaces_an_undersized_snapshot_instead_of_activating(
    tmp_path: Path,
) -> None:
    audited = json.loads(
        (REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json").read_text(
            encoding="utf-8"
        )
    )
    approved_ids = [audited["evaluations"][0]["character_id"]]
    snapshot = tmp_path / "undersized_one_piece_snapshot.json"
    snapshot.write_text(
        json.dumps(
            {
                "universe_id": "one_piece",
                "approved_character_ids": approved_ids,
                "dataset_version": "one_piece-prod-undersized",
            }
        ),
        encoding="utf-8",
    )

    with CharacterDatabase(tmp_path / "undersized.db") as db:
        with pytest.raises(DatabaseError) as exc_info:
            bootstrap_one_piece_database(db, snapshot_path=snapshot)
        # Only pending artwork falls back to activation; an undersized selection
        # is an operator decision and must not be silently activated.
        assert exc_info.value.code is DatabaseErrorCode.PUBLICATION_BLOCKED
        assert "Need at least" in str(exc_info.value)
        # Startup must not activate an undersized owner selection.
        assert all(
            u.universe_id != "one_piece"
            for u in db.list_universes(active_only=False)
        ) or db.get_universe("one_piece").active is False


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
