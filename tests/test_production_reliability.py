"""Focused tests for production reliability fixes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramRetryAfter

from app.database import CharacterDatabase
from app.matches import MatchManager
from app.ops import build_verification_report
from app.persistence import SqliteMatchStore
from app.telegram import safe_api
from app.telegram.config import BotConfig, validate_startup_config
from app.telegram.service import ArenaTelegramCoordinator


def test_startup_config_validation_reports_without_values() -> None:
    config = BotConfig(bot_token="", transport_mode="webhook", webhook_base_url="https://example.test", db_backend="mongodb")
    issues = validate_startup_config(config)
    codes = {issue.code for issue in issues}
    assert {"MISSING_BOT_TOKEN", "MISSING_WEBHOOK_SECRET", "MISSING_MONGODB_URI"} <= codes
    assert all("example.test" not in issue.message for issue in issues)
    no_base = validate_startup_config(
        BotConfig(bot_token="token", transport_mode="webhook", webhook_base_url="")
    )
    assert "MISSING_WEBHOOK_BASE_URL" in {i.code for i in no_base}


def test_startup_config_valid_full_config() -> None:
    config = BotConfig(
        bot_token="token",
        owner_id=1,
        transport_mode="polling",
        db_backend="sqlite",
        port=10000,
    )
    assert validate_startup_config(config) == ()


@pytest.mark.asyncio
async def test_retry_after_above_cap_aborts(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(safe_api.asyncio, "sleep", sleep)
    attempts = 0

    def factory():
        nonlocal attempts
        attempts += 1
        raise TelegramRetryAfter(method=None, message="flood", retry_after=20)

    with pytest.raises(TelegramRetryAfter):
        await safe_api._call_with_retry(factory, max_attempts=3)
    assert attempts == 1
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_retry_after_within_cap_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(safe_api.asyncio, "sleep", sleep)
    attempts = 0

    async def factory():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise TelegramRetryAfter(method=None, message="flood", retry_after=5)
        return "ok"

    assert await safe_api._call_with_retry(factory, max_attempts=3) == "ok"
    sleep.assert_awaited_once_with(5.0)


def test_character_cache_is_bounded_lru() -> None:
    db = CharacterDatabase(":memory:")
    store = SqliteMatchStore(":memory:")
    manager = MatchManager(db, store=store)
    coordinator = ArenaTelegramCoordinator(
        bot=SimpleNamespace(), config=BotConfig(), db=db, manager=manager, store=store
    )
    calls: list[str] = []

    def fake_get(cid: str):
        calls.append(cid)
        return SimpleNamespace(character_id=cid)

    db.get_character_entry = fake_get  # type: ignore[method-assign]
    for i in range(600):
        coordinator.get_character_entry(f"c{i}")
    assert len(coordinator._char_cache) == 512
    assert "c0" not in coordinator._char_cache
    coordinator.get_character_entry("c599")
    assert list(coordinator._char_cache)[-1] == "c599"
    store.close()
    db.close()


def test_verification_report_is_read_only_and_sanitized(tmp_path: Path) -> None:
    db = CharacterDatabase(":memory:")
    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    config = BotConfig(bot_token="SECRET_VALUE", transport_mode="polling", owner_id=1)
    report = build_verification_report(config, db, store)
    assert report["read_only"] is True
    assert report["secret_values_exposed"] is False
    assert len(report["checks"]) == 8
    assert "SECRET_VALUE" not in json.dumps(report)
    store.close()
    db.close()


def test_performance_report_present() -> None:
    report = json.loads(Path("data/production_performance_report.json").read_text(encoding="utf-8"))
    assert report["not_live_production_capacity"] is True
    for key in (
        "concurrent_drafts_40",
        "profile_renders_40",
        "catalogue_search_100",
        "statistics_100",
        "startup_reconciliation_10",
    ):
        assert report[key]["count"] > 0
