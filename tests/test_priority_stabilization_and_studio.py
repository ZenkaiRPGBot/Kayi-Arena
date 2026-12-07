"""Functional verification tests for Error Center, Health Center, Media Sync, and Retired Studio handling."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.database import CharacterEntry, EvaluationStatus, ImageMetadata, ImageValidationStatus, RARITY_TIERS, Universe
from app.persistence.store import SqliteMatchStore
from app.scoring import SCORING_ROLES
from app.telegram.error_center import capture_error, safe_retest_error
from app.telegram.handlers.admin_media_matches import _run_universe_media_sync
from app.telegram.handlers.admin_quick_ops import (
    cmd_quick_error,
    cmd_quick_errors,
    cmd_quick_exporterrors,
    cmd_quick_healthcheck,
    cmd_quick_healthfix,
    cmd_quick_resolveerror,
    cmd_quick_retest,
    cmd_quick_retestall,
    cmd_quick_testerror,
    cmd_quick_version,
)
from app.telegram.handlers.admin_system import handle_error_center_callback, render_error_center, render_error_detail
from app.telegram.media import _cached_file_id_for_entry
from app.telegram.permissions import EffectiveAccess, resolve_effective_access


def _make_coordinator(store: SqliteMatchStore) -> SimpleNamespace:
    bot = MagicMock()
    bot.send_message = AsyncMock(return_value=SimpleNamespace(message_id=101))
    bot.edit_message_text = AsyncMock(return_value=True)
    bot.send_document = AsyncMock(return_value=SimpleNamespace(message_id=102))
    bot.answer_callback_query = AsyncMock(return_value=True)
    config = SimpleNamespace(
        owner_id=1,
        is_owner=lambda uid: int(uid) == 1,
        transport_mode="polling",
        dataset_kind=SimpleNamespace(value="production"),
    )
    db = MagicMock()
    db.list_universes.return_value = [
        Universe(
            universe_id="naruto",
            name="Naruto",
            rarity_weights={r: 1.0 for r in RARITY_TIERS},
            min_pool_size=24,
            policy_version="1.0",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            active=True,
        ),
        Universe(
            universe_id="one_piece",
            name="One Piece",
            rarity_weights={r: 1.0 for r in RARITY_TIERS},
            min_pool_size=24,
            policy_version="1.0",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
            active=True,
        ),
    ]
    return SimpleNamespace(
        bot=bot,
        store=store,
        config=config,
        db=db,
        manager=MagicMock(),
        uptime_seconds=lambda: 42.0,
        latency_percentiles=lambda: {},
        is_admin_group_allowed=lambda _cid: True,
        register_admin_dashboard_owner=lambda *a, **kw: None,
        record_admin_audit=lambda *a, **kw: None,
        set_admin_last_chat=lambda *a, **kw: None,
        get_effective_access=lambda uid: _owner_access(store, SimpleNamespace(config=config)),
    )


def _owner_access(store: SqliteMatchStore, coord: SimpleNamespace) -> EffectiveAccess:
    return resolve_effective_access(store, coord.config, 1)


def _make_message(text: str, chat_id: int = 1, chat_type: str = "private") -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        chat=SimpleNamespace(id=chat_id, type=chat_type),
        from_user=SimpleNamespace(id=1, username="owner", full_name="Owner"),
    )


def _make_query(data: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="q1",
        data=data,
        from_user=SimpleNamespace(id=1),
        message=SimpleNamespace(chat=SimpleNamespace(id=1, type="private"), message_id=55),
        answer=AsyncMock(return_value=True),
    )


def test_error_center_and_health_commands_end_to_end(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "err_e2e.db")
    try:
        assert store.current_schema_version() == 15
        coord = _make_coordinator(store)
        access = _owner_access(store, coord)

        async def _run() -> None:
            await cmd_quick_testerror(_make_message("/testerror"), coord, access)
            events = store.list_error_events(status="open")
            assert len(events) == 1
            eid = events[0]["error_id"]

            await cmd_quick_errors(_make_message("/errors"), coord, access)
            await cmd_quick_error(_make_message("/error"), coord, access)
            await cmd_quick_error(_make_message(f"/error {eid}"), coord, access)

            detail_doc = render_error_detail(coord, eid)
            assert eid in detail_doc.title
            list_doc = render_error_center(coord, status_filter="open")
            assert eid in list_doc.render_conventional()[0]

            await cmd_quick_retest(_make_message(f"/retest {eid}"), coord, access)
            retest_res = await safe_retest_error(coord, eid)
            assert retest_res["status"] == "Passed" and retest_res["ok"] is True

            await cmd_quick_resolveerror(_make_message(f"/resolveerror {eid}"), coord, access)
            assert store.get_error_event(eid)["status"] == "resolved"
            await handle_error_center_callback(
                coordinator=coord,
                query=_make_query(f"adm:err:reopen:{eid}"),
                access=access,
                actor_id=1,
                chat_id=1,
                msg_id=55,
                args=["reopen", eid],
            )
            assert store.get_error_event(eid)["status"] == "open"

            await cmd_quick_exporterrors(_make_message("/exporterrors", chat_id=-100, chat_type="supergroup"), coord, access)
            coord.bot.send_document.assert_awaited()

            await cmd_quick_healthcheck(_make_message("/healthcheck"), coord, access)
            await cmd_quick_retestall(_make_message("/retestall"), coord, access)
            await cmd_quick_healthfix(_make_message("/healthfix"), coord, access)
            await cmd_quick_version(_make_message("/version"), coord, access)

        asyncio.run(_run())
    finally:
        store.close()


def test_retired_studio_error_retest_safe(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "retired_studio.db")
    try:
        coord = _make_coordinator(store)

        async def _run() -> None:
            eid = await capture_error(
                RuntimeError("Gemini API HTTP 404"),
                coordinator=coord,
                callback_data="adm:studio:home",
                notify_owner=False,
            )
            res = await safe_retest_error(coord, eid)
            assert res["status"] == "Not Reproducible"
            assert res["ok"] is False

        asyncio.run(_run())
    finally:
        store.close()


def test_media_cache_requires_channel_post_and_sync_overlap_guard(tmp_path: Path) -> None:
    import app.telegram.handlers.admin_media_matches as amm

    store = SqliteMatchStore(tmp_path / "media_sync.db")
    try:
        store.upsert_media_asset(
            media_key="k1",
            character_id="naruto:test",
            universe_id="naruto",
            source_url="https://example.com/a.png",
            source_checksum="abc",
            telegram_file_id="file_123",
            upload_status="uploaded",
            channel_id="-100123",
            channel_message_id=None,
        )
        entry = CharacterEntry(
            character_id="naruto:test",
            universe_id="naruto",
            name="Test",
            aliases=(),
            canonical_version="Shippuden",
            species="Human",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            scores={r: 3.0 for r in SCORING_ROLES},
            scoring_version="SCORE-1.0",
            rarity="Rare",
            evidence=(),
            source_references=(),
            revision_ref="rev1",
            status=EvaluationStatus.APPROVED,
            image=ImageMetadata(
                url_or_ref="https://example.com/a.png",
                checksum="abc",
                status=ImageValidationStatus.VERIFIED,
            ),
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
        assert _cached_file_id_for_entry(store, entry, "k1", "https://example.com/a.png", require_channel_post=False) == "file_123"
        assert _cached_file_id_for_entry(store, entry, "k1", "https://example.com/a.png", require_channel_post=True) is None

        amm._MEDIA_BOOT_ID = getattr(amm, "_MEDIA_BOOT_ID", "testboot")
        coord = _make_coordinator(store)
        store.set_setting(
            "media_sync_job",
            json.dumps({
                "status": "running",
                "pid": os.getpid(),
                "boot_id": amm._MEDIA_BOOT_ID,
                "universe_id": "naruto",
                "owner_id": "1",
            }),
        )
        res = asyncio.run(_run_universe_media_sync(coord, universe_id="naruto", mode="sync", actor_id="1"))
        assert res["status"] == "already_running"
    finally:
        store.close()


def test_health_center_repairs_stale_job(tmp_path: Path) -> None:
    from app.telegram.health_center import apply_safe_health_repairs, run_health_checks

    store = SqliteMatchStore(tmp_path / "health_stale.db")
    try:
        coord = _make_coordinator(store)
        store.set_setting(
            "media_sync_job",
            json.dumps({"status": "running", "pid": 99999999, "universe_id": "naruto"}),
        )
        report = run_health_checks(coord)
        assert report["warnings"] >= 1
        repair = apply_safe_health_repairs(coord)
        assert repair["repaired_count"] == 0
        assert json.loads(store.get_setting("media_sync_job", "{}"))["status"] == "running"
    finally:
        store.close()


def test_new_universe_aot_lifecycle_isolated(tmp_path: Path) -> None:
    from app.database import CharacterDatabase
    from app.database.io import import_catalogue_batch
    from app.scoring import DatasetKind

    db = CharacterDatabase(tmp_path / "aot_test.db")
    try:
        db.create_universe("aot", "Attack on Titan", active=False)
        batch = {
            "format_version": "KA-IMPORT-1.0",
            "batch_type": "catalogue",
            "universe_id": "aot",
            "characters": [
                {
                    "character_id": f"aot:char_{i}",
                    "name": f"Scout {i}",
                    "canonical_version": "Season 4",
                    "species": "human",
                    "power": 3,
                    "rarity": "Rare",
                    "fit": {r: 3 for r in SCORING_ROLES},
                    "evidence": [{"target": "combat", "grade": "B", "source_ref": "https://example.com", "summary": "Test"}],
                    "source_references": ["https://example.com"],
                    "image": {"url_or_ref": "https://example.com/a.png", "checksum": "abc"},
                }
                for i in range(24)
            ],
        }
        import_catalogue_batch(db, batch)
        for i in range(24):
            cid = f"aot:char_{i}"
            db.submit_for_review(cid)
            db.approve_character(cid)
        db.set_universe_active("aot", True)
        manifest, _ = db.publish_dataset("aot", "aot-v1", kind=DatasetKind.PRODUCTION, character_ids=[f"aot:char_{i}" for i in range(24)])
        assert manifest.dataset_version == "aot-v1"
        assert db.get_universe("aot").active is True
        approved = db.list_characters("aot", status=EvaluationStatus.APPROVED)
        assert len(approved) == 24
    finally:
        db.close()


def test_universe_readiness_and_elo_baseline(tmp_path: Path) -> None:
    from app.competitive.simulation import (
        ConfigurableEloFormula,
        EloConfig,
        SyntheticMatch,
        run_offline_simulation,
        summarize_simulation_metrics,
    )
    from app.telegram.handlers.admin_chars import compute_universe_readiness
    from app.telegram.health_center import send_post_deploy_health_summary

    store = SqliteMatchStore(tmp_path / "readiness.db")
    try:
        coord = _make_coordinator(store)
        coord.db.get_universe.return_value = coord.db.list_universes()[0]
        coord.db.list_characters.return_value = []
        coord.public_info_map = {}
        r = compute_universe_readiness(coord, "naruto")
        assert r["gameplay_ready"] is False
        assert r["gameplay_blockers"]

        ok1 = asyncio.run(send_post_deploy_health_summary(coord, commit_id="ad8c928"))
        ok2 = asyncio.run(send_post_deploy_health_summary(coord, commit_id="ad8c928"))
        assert ok1 is True and ok2 is False

        formula = ConfigurableEloFormula(EloConfig(initial_rating=1000.0, k_factor=32.0))
        res = run_offline_simulation(
            [SyntheticMatch(match_id="m1", player_1_id="p1", player_2_id="p2", winner_id="p1", completed_at=1700000000.0)],
            formula=formula,
            player_ids=("p1", "p2"),
        )
        assert res.final_state["ratings"]["p1"] > 1000.0
        assert res.final_state["ratings"]["p2"] < 1000.0
        metrics = summarize_simulation_metrics(res)
        assert metrics["players"] == 2 and metrics["matches_processed"] == 1
    finally:
        store.close()


def test_attack_on_titan_full_170_release_isolated(tmp_path: Path) -> None:
    from collections import Counter
    from app.database import CharacterDatabase
    from app.database.aot_loader import release_attack_on_titan_universe

    db = CharacterDatabase(tmp_path / "aot_full.db")
    store = SqliteMatchStore(tmp_path / "aot_full_store.db")
    try:
        res = release_attack_on_titan_universe(db, store=store, activate=True)
        assert res["universe_id"] == "attack_on_titan"
        assert res["total_characters"] == 170
        assert res["descriptions_published"] == 170
        assert res["artwork_records"] == 170
        assert res["artwork_verified"] == 162
        assert res["artwork_attached"] == 162
        assert res["artwork_missing"] == 8
        assert res["active"] is True
        assert res["published_version"] == "attack_on_titan-v1"

        chars = db.list_characters("attack_on_titan", status=EvaluationStatus.APPROVED)
        assert len(chars) == 170
        dist = Counter(c.rarity for c in chars)
        assert dist["Legendary"] == 6
        assert dist["Epic"] == 4
        assert dist["Rare"] == 5
        assert dist["Uncommon"] == 38
        assert dist["Common"] == 117

        # Idempotent retry + owner description preservation
        first_cid = chars[0].character_id
        store.save_character_description_state(
            first_cid,
            draft_text="Owner custom edit",
            published_text="Owner custom edit",
            approved=True,
            updated_by="1",
        )
        res2 = release_attack_on_titan_universe(db, store=store, activate=True)
        assert res2["total_characters"] == 170
        assert store.get_character_description_state(first_cid)["published_text"] == "Owner custom edit"

        # /releaseuniverse command execution
        from app.telegram.handlers.admin_quick_ops import cmd_quick_releaseuniverse

        coord = _make_coordinator(store)
        coord.db = db
        access = _owner_access(store, coord)
        asyncio.run(cmd_quick_releaseuniverse(_make_message("/releaseuniverse attack_on_titan"), coord, access))
        coord.bot.send_message.assert_awaited()
    finally:
        db.close()
        store.close()


def test_bulk_artwork_manifest_protects_kiyomi_and_archived(tmp_path: Path) -> None:
    from app.telegram.media_maintenance import apply_bulk_artwork_manifest

    store = SqliteMatchStore(tmp_path / "bulk_art.db")
    try:
        coord = _make_coordinator(store)
        base_entry = CharacterEntry(
            character_id="attack_on_titan_eren_yeager",
            universe_id="attack_on_titan",
            name="Eren",
            aliases=(),
            canonical_version="S4",
            species="human",
            power=5,
            fit={r: 3 for r in SCORING_ROLES},
            scores={r: 3.0 for r in SCORING_ROLES},
            scoring_version="SCORE-1.0",
            rarity="Legendary",
            evidence=(),
            source_references=(),
            revision_ref="r1",
            status=EvaluationStatus.APPROVED,
            image=ImageMetadata(url_or_ref="https://old.example/a.png", checksum="old", status=ImageValidationStatus.VERIFIED),
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
        kiyomi = CharacterEntry(
            character_id="attack_on_titan_kiyomi",
            universe_id="attack_on_titan",
            name="Kiyomi",
            aliases=(),
            canonical_version="S4",
            species="human",
            power=2,
            fit={r: 3 for r in SCORING_ROLES},
            scores={r: 3.0 for r in SCORING_ROLES},
            scoring_version="SCORE-1.0",
            rarity="Common",
            evidence=(),
            source_references=(),
            revision_ref="r1",
            status=EvaluationStatus.APPROVED,
            image=ImageMetadata(url_or_ref="https://custom.example/kiyomi.png", checksum="k1", status=ImageValidationStatus.VERIFIED),
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
        store.set_character_archive_state("attack_on_titan_kiyomi_archived", is_archived=True, updated_by="1")
        coord.db.get_character_entry.side_effect = lambda cid: kiyomi if cid == "attack_on_titan_kiyomi" else base_entry

        manifest = {
            "attack_on_titan_eren_yeager": {"image_url": "https://new.example/eren.png", "sha256": "new1"},
            "attack_on_titan_kiyomi": {"image_url": "https://new.example/kiyomi.png", "sha256": "new2"},
            "attack_on_titan_kiyomi_archived": {"image_url": "https://new.example/kiyomi_arch.png", "sha256": "new3"},
        }
        prev = asyncio.run(apply_bulk_artwork_manifest(coord, manifest, dry_run=True))
        assert prev["eligible"] == 1
        assert prev["skipped_owner"] == 1
        assert prev["skipped_archived"] == 1

        applied = asyncio.run(apply_bulk_artwork_manifest(coord, manifest, dry_run=False))
        assert applied["updated"] == 1
        assert applied["skipped_owner"] == 1
        assert applied["skipped_archived"] == 1
        coord.db.update_image_metadata.assert_called_once()
        assert coord.db.update_image_metadata.call_args.kwargs["artwork"]["owner_replaced"] is False

        from app.telegram.handlers.admin_quick_ops import cmd_quick_reconcilemedia

        coord.db.list_characters.return_value = [base_entry]
        access = _owner_access(store, coord)
        asyncio.run(cmd_quick_reconcilemedia(_make_message("/reconcilemedia"), coord, access))
        coord.bot.send_message.assert_awaited()
    finally:
        store.close()


def test_restart_notifier_selects_newest_release_and_same_build(tmp_path: Path) -> None:
    from app.telegram.restart_notify import RestartNotifier, RestartState

    notifier = RestartNotifier(
        bot=MagicMock(),
        manifest_path=Path("data/release_notes.json"),
        state_path=tmp_path / "restart_state.json",
    )
    items, rid = notifier._resolve_whats_new(
        prev_state=RestartState(),
        current_build="409172c",
        manual_note="",
    )
    assert rid == "2026.12.07-chapters-1-4-closeout"
    joined = " ".join(items)
    assert "Character Studio" not in joined
    assert "/importstudio" not in joined

    same_items, _ = notifier._resolve_whats_new(
        prev_state=RestartState(last_announced_build="409172c", last_announced_release_id=rid),
        current_build="409172c",
        manual_note="",
    )
    assert same_items == ["No new updates in this restart."]


def test_color_replacement_manifest_recognizes_153_urls(tmp_path: Path) -> None:
    from app.telegram.media_maintenance import apply_bulk_artwork_manifest

    store = SqliteMatchStore(tmp_path / "aot_color_prev.db")
    try:
        coord = _make_coordinator(store)
        dummy = CharacterEntry(
            character_id="attack_on_titan_eren_yeager",
            universe_id="attack_on_titan",
            name="Eren",
            aliases=(),
            canonical_version="S4",
            species="human",
            power=5,
            fit={r: 3 for r in SCORING_ROLES},
            scores={r: 3.0 for r in SCORING_ROLES},
            scoring_version="SCORE-1.0",
            rarity="Legendary",
            evidence=(),
            source_references=(),
            revision_ref="r1",
            status=EvaluationStatus.APPROVED,
            image=ImageMetadata(url_or_ref="https://old.example/a.png", checksum="old", status=ImageValidationStatus.VERIFIED),
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
        coord.db.get_character_entry.return_value = dummy
        manifest = json.loads(Path("data/research/attack_on_titan/color_replacement_manifest.json").read_text(encoding="utf-8"))
        prev = asyncio.run(apply_bulk_artwork_manifest(coord, manifest, dry_run=True))
        assert prev["total"] == 169
        assert prev["eligible"] == 153
        assert prev["unavailable"] == 16

        from app.telegram.media_maintenance import render_bulk_art_progress, run_bulk_artwork_manifest_job

        small_manifest = {
            "attack_on_titan_eren_yeager": {"replacement_url": "https://new.example/eren.png", "sha256": "new1"}
        }
        job_res = asyncio.run(run_bulk_artwork_manifest_job(coord, small_manifest, chat_id=1, message_id=55))
        assert job_res["status"] == "completed"
        assert job_res["updated"] == 1
        doc = render_bulk_art_progress(job_res)
        assert "COMPLETED" in doc.render_conventional()[0]
        fail_doc = render_bulk_art_progress({**job_res, "failed": 2, "failed_items": {"c1": "HTTP 404"}})
        assert "View Failures" in str(fail_doc.top_buttons)
        assert "Fix Checksums" in str(fail_doc.top_buttons)

        from app.telegram.handlers.admin_quick_ops import cmd_quick_artjob

        access = _owner_access(store, coord)
        asyncio.run(cmd_quick_artjob(_make_message("/artjob"), coord, access))
        coord.bot.send_message.assert_awaited()

        from app.telegram.handlers.admin import handle_admin_callback

        store.set_setting("bulk_art_job", json.dumps({**job_res, "failed": 1, "failed_items": {"c1": "HTTP 404"}}))
        asyncio.run(handle_admin_callback(_make_query("adm:artjob:failures"), coord))
        store.set_setting("bulk_art_job", json.dumps({**job_res, "failed": 0, "failed_items": {}}))
        asyncio.run(handle_admin_callback(_make_query("adm:artjob:failures"), coord))

        from unittest.mock import patch

        store.set_setting(
            "bulk_art_job",
            json.dumps({**job_res, "failed": 1, "failed_items": {"attack_on_titan_eren_yeager": "checksum mismatch"}}),
        )
        with patch("app.telegram.media.MediaPipeline.download_and_prepare", new=AsyncMock(return_value=(b"jpg", "d", 100, 100))), \
             patch("app.telegram.media.MediaPipeline._last_raw_sha256", "fixedsha256", create=True):
            asyncio.run(handle_admin_callback(_make_query("adm:artjob:fixchecksums"), coord))
    finally:
        store.close()


def test_naruto_resolved_overlay_six_characters(tmp_path: Path) -> None:
    from app.database import CharacterDatabase
    from app.database.io import import_catalogue_batch
    from app.database.naruto_loader import apply_naruto_resolved_overlay

    db = CharacterDatabase(tmp_path / "naruto_overlay.db")
    store = SqliteMatchStore(tmp_path / "naruto_overlay_store.db")
    try:
        db.create_universe("naruto", "Naruto", active=True)
        six_ids = [
            ("dattebayo:739", "Rock Lee"),
            ("dattebayo:1296", "Izuna Uchiha"),
            ("dattebayo:934", "Asura Otsutsuki"),
            ("dattebayo:938", "Indra Otsutsuki"),
            ("dattebayo:935", "Hagoromo Otsutsuki"),
            ("dattebayo:936", "Hamura Otsutsuki"),
        ]
        import_catalogue_batch(
            db,
            {
                "format_version": "KA-IMPORT-1.0",
                "batch_type": "catalogue",
                "universe_id": "naruto",
                "characters": [
                    {
                        "character_id": cid,
                        "name": name,
                        "canonical_version": "Draft",
                        "species": "human",
                        "power": 3,
                        "rarity": "Rare",
                        "fit": {r: 3 for r in SCORING_ROLES},
                        "evidence": [],
                        "source_references": [],
                        "image": {"url_or_ref": "https://example.com/a.png", "checksum": "abc"},
                    }
                    for cid, name in six_ids + [(f"naruto:filler_{i}", f"Filler {i}") for i in range(10)]
                ],
            },
        )
        for i in range(10):
            db.submit_for_review(f"naruto:filler_{i}")
            db.approve_character(f"naruto:filler_{i}")
        res = apply_naruto_resolved_overlay(db, store=store)
        assert res["target_count"] == 6
        assert res["approved"] == 6
        assert res["descriptions_published"] == 6
        assert store.get_character_description_state("dattebayo:739")["published_text"]

        # Preserve owner edit on repeated execution
        store.save_character_description_state(
            "dattebayo:739",
            draft_text="Owner Lee",
            published_text="Owner Lee",
            approved=True,
            updated_by="1",
        )
        res2 = apply_naruto_resolved_overlay(db, store=store)
        assert res2["approved"] == 6
        assert store.get_character_description_state("dattebayo:739")["published_text"] == "Owner Lee"

        from app.telegram.handlers.admin_quick_ops import cmd_quick_releaseuniverse

        coord = _make_coordinator(store)
        coord.db = db
        access = _owner_access(store, coord)
        asyncio.run(cmd_quick_releaseuniverse(_make_message("/releaseuniverse naruto"), coord, access))
        coord.bot.send_message.assert_awaited()
    finally:
        db.close()
        store.close()


def test_backup_restore_and_fixchecksums_retest(tmp_path: Path) -> None:
    src_db = tmp_path / "src_state.db"
    bak_db = tmp_path / "bak_state.db"
    store = SqliteMatchStore(src_db)
    try:
        store.set_setting("k_bak", "v_bak")
        store.backup_to(bak_db)
        assert bak_db.exists()
        restored = SqliteMatchStore(bak_db)
        try:
            assert restored.get_setting("k_bak") == "v_bak"
        finally:
            restored.close()

        coord = _make_coordinator(store)
        eid = asyncio.run(
            capture_error(
                ImportError("test"),
                coordinator=coord,
                callback_data="adm:artjob:fixchecksums",
                notify_owner=False,
            )
        )
        res = asyncio.run(safe_retest_error(coord, eid))
        assert res["status"] == "Partial"
        assert res["method"] == "bulk_art_progress_and_pipeline_check"

        from app.telegram.handlers.admin_quick_ops import cmd_quick_reconcileroster

        access = _owner_access(store, coord)
        asyncio.run(cmd_quick_reconcileroster(_make_message("/reconcileroster naruto"), coord, access))
        asyncio.run(cmd_quick_reconcileroster(_make_message("/reconcileroster one_piece"), coord, access))
        coord.bot.send_message.assert_awaited()

        from app.telegram.handlers.admin_quick_ops import cmd_quick_publish

        coord.db.get_universe.side_effect = KeyError("unknown")
        asyncio.run(cmd_quick_publish(_make_message("/publish naruto-v1-bad"), coord, access))
        assert "Unknown universe" in coord.bot.send_message.call_args.kwargs["text"]
    finally:
        store.close()
