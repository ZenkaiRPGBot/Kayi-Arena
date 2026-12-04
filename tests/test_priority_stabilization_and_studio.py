"""Functional verification tests for Priorities 1-8:
- Actual command handlers (/errors, /error, /retest, /resolveerror, /exporterrors, /testerror, /studio)
- Actual callback handlers (adm:err:..., adm:studio:...)
- RichDocument serialization (including RichExpandableQuote label=)
- Error Center SQLite persistence, sanitization, deduplication, and real retesting
- Studio V1 fixes (SCORING_ROLES, missing role_fits rejection)
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.database import RARITY_TIERS, Universe
from app.persistence.store import SqliteMatchStore
from app.scoring import SCORING_ROLES
from app.telegram.error_center import capture_error, safe_retest_error, sanitize_error_text
from app.telegram.handlers.admin_quick_ops import (
    cmd_quick_error,
    cmd_quick_errors,
    cmd_quick_exporterrors,
    cmd_quick_resolveerror,
    cmd_quick_retest,
    cmd_quick_studio,
    cmd_quick_testerror,
    cmd_quick_version,
)
from app.telegram.handlers.admin_studio import (
    handle_studio_callback,
    render_studio_home,
    render_studio_job,
    render_studio_universe_picker,
)
from app.telegram.handlers.admin_system import handle_error_center_callback, render_error_center, render_error_detail
from app.telegram.permissions import EffectiveAccess, resolve_effective_access
from tools.character_studio.engine import recompute_candidate_scoring, save_job
from tools.character_studio.models import StudioCandidate, StudioJob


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
        is_admin_group_allowed=lambda _cid: True,
        register_admin_dashboard_owner=lambda *a, **kw: None,
        record_admin_audit=lambda *a, **kw: None,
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


def test_error_center_commands_and_callbacks_end_to_end(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "err_e2e.db")
    try:
        assert store.current_schema_version() == 15
        coord = _make_coordinator(store)
        access = _owner_access(store, coord)

        async def _run() -> None:
            # 1. /testerror records an error and notifies owner
            await cmd_quick_testerror(_make_message("/testerror"), coord, access)
            events = store.list_error_events(status="open")
            assert len(events) == 1
            eid = events[0]["error_id"]

            # 2. /errors and /error (with and without arg)
            await cmd_quick_errors(_make_message("/errors"), coord, access)
            await cmd_quick_error(_make_message("/error"), coord, access)
            await cmd_quick_error(_make_message(f"/error {eid}"), coord, access)

            # 3. Render & serialize detail (verifies RichExpandableQuote label=)
            detail_doc = render_error_detail(coord, eid)
            assert eid in detail_doc.title
            assert "Status:" in detail_doc.render_conventional()[0]
            list_doc = render_error_center(coord, status_filter="open")
            assert eid in list_doc.render_conventional()[0]

            # 4. /retest and adm:err:retest
            await cmd_quick_retest(_make_message(f"/retest {eid}"), coord, access)
            retest_res = await safe_retest_error(coord, eid)
            assert "ok" in retest_res and "status" in retest_res

            # 5. /resolveerror & adm:err:reopen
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

            # 6. /exporterrors from group sends to owner DM
            await cmd_quick_exporterrors(_make_message("/exporterrors", chat_id=-100, chat_type="supergroup"), coord, access)
            coord.bot.send_document.assert_awaited()

        asyncio.run(_run())
    finally:
        store.close()


def test_studio_commands_and_callbacks_end_to_end(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "studio_e2e.db")
    try:
        coord = _make_coordinator(store)
        access = _owner_access(store, coord)
        job = StudioJob(
            job_id="studio_test1",
            universe_id="naruto",
            mode="discover_missing",
            status="completed",
            candidates=[
                StudioCandidate(
                    character_id="naruto:test_char",
                    universe_id="naruto",
                    name="Test Char",
                    canonical_version="Shippuden",
                    description="A test character.",
                    power=4,
                    fit={r: 3 for r in SCORING_ROLES},
                    source_references=["https://example.com"],
                )
            ],
        )
        save_job(job)

        async def _run() -> None:
            await cmd_quick_studio(_make_message("/studio"), coord, access)
            home_doc = render_studio_home(coord, access)
            assert "Provider:" in home_doc.render_conventional()[0]
            job_doc = render_studio_job(coord, access, "studio_test1", page=0)
            assert "studio_test1" in job_doc.title
            assert "naruto" in job_doc.render_conventional()[0]

            await handle_studio_callback(
                coordinator=coord,
                query=_make_query("adm:studio:cand:studio_test1:0:approve"),
                access=access,
                actor_id=1,
                chat_id=1,
                msg_id=55,
                args=["cand", "studio_test1", "0", "approve"],
            )
            await handle_studio_callback(
                coordinator=coord,
                query=_make_query("adm:studio:cancel:studio_test1"),
                access=access,
                actor_id=1,
                chat_id=1,
                msg_id=55,
                args=["cancel", "studio_test1"],
            )

        asyncio.run(_run())
    finally:
        store.close()


def test_studio_scoring_roles_and_missing_fit_rejected() -> None:
    cand = StudioCandidate(
        character_id="naruto:test_char",
        universe_id="naruto",
        name="Test Char",
        canonical_version="Shippuden",
        description="A test character.",
        power=4,
        fit={"captain": 3, "strategist": 2},
        source_references=["https://example.com"],
    )
    recompute_candidate_scoring(cand)
    assert set(cand.fit.keys()) == set(SCORING_ROLES)
    assert any("Incomplete role fit ratings" in issue for issue in cand.validation_issues)


def test_error_center_dedup_and_not_reproducible_ok_false(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "err_dedup.db")
    try:
        coord = _make_coordinator(store)

        async def _run() -> None:
            e1 = await capture_error(
                RuntimeError("same error"),
                coordinator=coord,
                module="tests",
                handler="h1",
                notify_owner=False,
            )
            e2 = await capture_error(
                RuntimeError("same error"),
                coordinator=coord,
                module="tests",
                handler="h1",
                notify_owner=False,
            )
            assert e1 == e2
            rec = store.get_error_event(e1)
            assert rec is not None and rec["occurrence_count"] == 2
            res = await safe_retest_error(coord, e1)
            assert res["status"] == "Not Reproducible"
            assert res["ok"] is False

        asyncio.run(_run())
    finally:
        store.close()


def test_studio_universe_picker_and_version_real_models(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "studio_univ.db")
    try:
        coord = _make_coordinator(store)
        access = _owner_access(store, coord)

        async def _run() -> None:
            picker = render_studio_universe_picker(coord, "discover_missing", access=access)
            rendered = picker.render_conventional()[0]
            assert "Choose a universe" in rendered
            await handle_studio_callback(
                coordinator=coord,
                query=_make_query("adm:studio:new:discover_missing"),
                access=access,
                actor_id=1,
                chat_id=1,
                msg_id=55,
                args=["new", "discover_missing"],
            )
            await cmd_quick_version(_make_message("/version"), coord, access)
            coord.bot.send_message.assert_awaited()

        asyncio.run(_run())
    finally:
        store.close()


def test_media_cache_requires_channel_post_and_sync_overlap_guard(tmp_path: Path) -> None:
    import json as _json
    import os
    from app.database import CharacterEntry, EvaluationStatus, ImageMetadata, ImageValidationStatus
    from app.telegram.media import _cached_file_id_for_entry
    from app.telegram.handlers.admin_media_matches import _run_universe_media_sync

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

        import app.telegram.handlers.admin_media_matches as amm

        amm._MEDIA_BOOT_ID = getattr(amm, "_MEDIA_BOOT_ID", "testboot")
        coord = _make_coordinator(store)
        store.set_setting(
            "media_sync_job",
            _json.dumps({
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


def test_gemini_model_default_ignores_obsolete_and_testerror_retest(tmp_path: Path, monkeypatch) -> None:
    from app.telegram.handlers.admin_studio import _get_gemini_model

    store = SqliteMatchStore(tmp_path / "gemini_cfg.db")
    try:
        coord = _make_coordinator(store)
        monkeypatch.delenv("GEMINI_MODEL", raising=False)
        store.set_setting("studio_gemini_model", "gemini-2.5-flash")
        assert _get_gemini_model(coord) == "gemini-3.5-flash-lite"
        monkeypatch.setenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
        assert _get_gemini_model(coord) == "gemini-3.5-flash-lite"

        async def _run() -> None:
            eid = await capture_error(
                RuntimeError("Synthetic /testerror diagnostic event"),
                coordinator=coord,
                command="/testerror",
                notify_owner=False,
            )
            res = await safe_retest_error(coord, eid)
            assert res["status"] == "Passed"
            assert res["ok"] is True

        asyncio.run(_run())
    finally:
        store.close()
