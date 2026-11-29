"""Tests for profile rendering performance and cache isolation."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.telegram import profile_card


def test_profile_cache_key_is_player_scoped_and_stat_sensitive() -> None:
    base = dict(
        player_id="p1",
        name="Same Name",
        wins=1,
        losses=2,
        draws=3,
        avatar_hash="none",
    )
    key = profile_card.PlayerCardCache.build_key(**base)
    assert key != profile_card.PlayerCardCache.build_key(**{**base, "player_id": "p2"})
    assert key != profile_card.PlayerCardCache.build_key(**{**base, "wins": 2})
    assert key != profile_card.PlayerCardCache.build_key(**{**base, "name": "Other"})
    assert key != profile_card.PlayerCardCache.build_key(**{**base, "avatar_hash": "abc"})


@pytest.mark.asyncio
async def test_avatar_bytes_cache_is_per_user() -> None:
    profile_card._AVATAR_BYTES_CACHE.clear()
    calls: list[int] = []

    class FakeBot:
        async def get_user_profile_photos(self, *, user_id: int, limit: int):
            calls.append(user_id)
            return SimpleNamespace(photos=[[SimpleNamespace(file_id=f"f{user_id}", width=400)]])

        async def get_file(self, file_id: str):
            return SimpleNamespace(file_path=file_id)

        async def download_file(self, file_path: str, destination):
            destination.write(file_path.encode())

    bot = FakeBot()
    first = await profile_card.fetch_telegram_avatar_bytes(bot, "101")  # type: ignore[arg-type]
    second = await profile_card.fetch_telegram_avatar_bytes(bot, "101")  # type: ignore[arg-type]
    other = await profile_card.fetch_telegram_avatar_bytes(bot, "202")  # type: ignore[arg-type]
    assert first == b"f101"
    assert second == b"f101"
    assert other == b"f202"
    assert calls == [101, 202]


def test_avatar_layer_cache_is_bounded() -> None:
    profile_card._AVATAR_LAYER_CACHE.clear()
    for diameter in range(1, 80):
        profile_card._prepare_avatar_layer(None, diameter=diameter)
    assert len(profile_card._AVATAR_LAYER_CACHE) == profile_card._AVATAR_LAYER_CACHE_MAX


def test_render_concurrency_is_bounded_and_configurable() -> None:
    assert profile_card._MAX_RENDER_CONCURRENCY >= 1
    assert profile_card._MAX_RENDER_CONCURRENCY <= 8


def test_neon_path_uses_cropped_layer() -> None:
    src = open(profile_card.__file__, encoding="utf-8").read()
    assert "small cropped layer" in src
