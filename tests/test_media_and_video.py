"""Tests for Phase 3-5: SSRF-safe media pipeline, 960x540 standardization, Media Manager, and Welcome Video."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import SendPhoto, SendVideo
from aiogram.types import BufferedInputFile
from PIL import Image

from app.database import (
    CharacterDatabase,
    ImageMetadata,
    ImageValidationStatus,
)
from app.matches import MatchManager
from app.persistence import SqliteMatchStore
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.bot import create_dispatcher
from app.telegram.config import BotConfig
from app.telegram.media import (
    CharacterMediaResolver,
    MediaPipeline,
    MediaSyncResult,
    UnsafeMediaURLError,
    validate_media_url,
)
from app.telegram.service import ArenaTelegramCoordinator


def _make_png_bytes(width: int = 320, height: int = 480, color: tuple[int, int, int] = (220, 40, 40)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeMediaBot:
    def __init__(self, *, fail_video: bool = False, fail_preflight: bool = False) -> None:
        self.id = 999999
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._msg_seq = 100
        self.fail_video = fail_video
        self.fail_preflight = fail_preflight
        self.fail_delete = False

    def _next_id(self) -> int:
        self._msg_seq += 1
        return self._msg_seq

    async def get_chat(self, chat_id: int | str) -> Any:
        self.calls.append(("get_chat", {"chat_id": chat_id}))
        if self.fail_preflight:
            raise RuntimeError("channel inaccessible")
        return SimpleNamespace(id=chat_id)

    async def send_message(self, chat_id: int | str, text: str, **kwargs: Any) -> Any:
        mid = self._next_id()
        self.calls.append(("send_message", {"chat_id": chat_id, "text": text, **kwargs}))
        return SimpleNamespace(message_id=mid, chat=SimpleNamespace(id=chat_id), text=text)

    async def edit_message_text(self, **kwargs: Any) -> Any:
        self.calls.append(("edit_message_text", kwargs))
        return True

    async def answer_callback_query(self, **kwargs: Any) -> Any:
        self.calls.append(("answer_callback_query", kwargs))
        return True

    async def send_photo(self, chat_id: int | str, photo: Any, caption: str | None = None, **kwargs: Any) -> Any:
        mid = self._next_id()
        self.calls.append(("send_photo", {"chat_id": chat_id, "photo": photo, "caption": caption, **kwargs}))
        return SimpleNamespace(
            message_id=mid,
            chat=SimpleNamespace(id=chat_id),
            photo=[SimpleNamespace(file_id=f"tg_file_{mid}", file_unique_id=f"uniq_{mid}")],
        )

    async def send_video(self, chat_id: int | str, video: Any, caption: str | None = None, **kwargs: Any) -> Any:
        self.calls.append(("send_video", {"chat_id": chat_id, "video": video, "caption": caption, **kwargs}))
        if self.fail_video:
            raise TelegramBadRequest(method=SendVideo(chat_id=chat_id, video=str(video)), message="wrong file identifier")
        mid = self._next_id()
        return SimpleNamespace(
            message_id=mid,
            chat=SimpleNamespace(id=chat_id),
            video=SimpleNamespace(file_id=f"cached_vid_{mid}"),
        )

    async def delete_message(self, chat_id: int | str, message_id: int) -> bool:
        self.calls.append(("delete_message", {"chat_id": chat_id, "message_id": message_id}))
        if self.fail_delete:
            raise RuntimeError("telegram delete failed")
        return True


def _setup_env(tmp_path: Path, *, media_channel_id: int = -100999888, fail_video: bool = False):
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = CharacterDatabase(tmp_path / "chars.sqlite3")
    db.create_universe("naruto", "Naruto", active=True)
    entry = db.add_character(
        character_id="naruto_uzumaki",
        universe_id="naruto",
        name="Naruto Uzumaki",
        canonical_version="Shippuden",
        rarity="Epic",
        power=4,
        fit={role: 4 for role in SCORING_ROLES},
        image=ImageMetadata(
            url_or_ref="https://cdn.example.org/naruto.png",
            status=ImageValidationStatus.PENDING,
        ),
    )
    entry = db.submit_for_review(entry.character_id)
    entry = db.approve_character(entry.character_id)

    store = SqliteMatchStore(tmp_path / "state.sqlite3")
    manager = MatchManager(db, store=store)
    bot = FakeMediaBot(fail_video=fail_video)
    config = BotConfig(
        bot_token="123456:FAKE_TOKEN",
        owner_id=1,
        admin_ids=(1,),
        media_channel_id=media_channel_id,
    )
    dp, coordinator = create_dispatcher(
        bot=bot, config=config, db=db, manager=manager, store=store
    )
    return db, store, coordinator, dp, bot, entry


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://localhost/img.png",
        "http://127.0.0.1/img.png",
        "http://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/secret.png",
        "https://192.168.1.10/a.jpg",
        "file:///etc/passwd",
        "ftp://example.com/a.png",
        "https://user:pass@example.com/a.png",
        "https://metadata.google.internal/computeMetadata/v1/",
    ],
)
def test_ssrf_blocks_unsafe_urls(bad_url: str) -> None:
    with pytest.raises(UnsafeMediaURLError):
        validate_media_url(bad_url, resolve_dns=False)


def test_ssrf_allows_public_https_url() -> None:
    url = "https://static.wikia.nocookie.net/naruto/images/d/d6/Naruto_Part_II.png"
    assert validate_media_url(url, resolve_dns=False) == url


@pytest.mark.asyncio
async def test_media_pipeline_standardizes_uploads_and_skips_cached(tmp_path: Path) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    png_bytes = _make_png_bytes(300, 500)

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    transport = httpx.MockTransport(_handler)
    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=transport) as client:
        file_id = await pipeline.upload_character_media(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
        )

    assert file_id == "tg_file_101"
    photo_calls = [c for c in bot.calls if c[0] == "send_photo"]
    assert len(photo_calls) == 1
    uploaded_buf = photo_calls[0][1]["photo"]
    assert isinstance(uploaded_buf, BufferedInputFile)
    with Image.open(BytesIO(uploaded_buf.data)) as img:
        assert img.size == (960, 540)
        assert img.format == "JPEG"

    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["telegram_file_id"] == "tg_file_101"
    assert asset["upload_status"] == "uploaded"

    # Resolver now hits persistent cache directly without HTTP
    resolver = CharacterMediaResolver(store)
    assert resolver.resolve_media_ref(entry) == "tg_file_101"
    cached_photo = await resolver.resolve_card_photo_async(bot, entry, channel_id=-100999888)
    assert cached_photo == "tg_file_101"
    assert len([c for c in bot.calls if c[0] == "send_photo"]) == 1


def test_legacy_cache_row_without_source_checksum_is_not_served(
    tmp_path: Path,
) -> None:
    _, store, _, _, _, entry = _setup_env(tmp_path)
    reviewed = replace(
        entry, image=replace(entry.image, checksum="a" * 64)
    )
    url = reviewed.image.url_or_ref
    key = f"{reviewed.character_id}:{reviewed.image.checksum}"
    # Rows written by the pre-checksum upload path carry no source checksum.
    store.save_media_cache(key, "tg_legacy_media_cache", character_id=reviewed.character_id)
    store.upsert_media_asset(
        media_key=key,
        character_id=reviewed.character_id,
        universe_id=reviewed.universe_id,
        source_url=url,
        telegram_file_id="tg_legacy_asset",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        verification_status=reviewed.image.status.value,
        upload_status="uploaded",
        attribution="",
        last_error="",
    )
    assert CharacterMediaResolver(store).resolve_media_ref(reviewed) is None

    # A row that records the reviewed checksum is served.
    store.upsert_media_asset(
        media_key=key,
        character_id=reviewed.character_id,
        universe_id=reviewed.universe_id,
        source_url=url,
        telegram_file_id="tg_reviewed_asset",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        source_checksum=reviewed.image.checksum,
        verification_status=reviewed.image.status.value,
        upload_status="uploaded",
        attribution="",
        last_error="",
    )
    assert (
        CharacterMediaResolver(store).resolve_media_ref(reviewed)
        == "tg_reviewed_asset"
    )


def test_admin_photo_replacement_does_not_claim_the_reviewed_checksum(
    tmp_path: Path,
) -> None:
    _, store, _, _, _, entry = _setup_env(tmp_path)
    reviewed = replace(entry, image=replace(entry.image, checksum="a" * 64))
    resolver = CharacterMediaResolver(store)
    resolver.record_telegram_file_id(
        reviewed, "tg_admin_replacement", source_checksum=""
    )

    asset = store.get_media_asset_by_character(reviewed.character_id)
    assert asset is not None
    assert asset["telegram_file_id"] == "tg_admin_replacement"
    # The replacement bytes were never hashed against the reviewed artwork.
    assert asset["source_checksum"] == ""
    assert resolver.resolve_media_ref(reviewed) is None


def test_unknown_file_id_does_not_erase_a_verified_checksum(
    tmp_path: Path,
) -> None:
    _, store, _, _, _, entry = _setup_env(tmp_path)
    checksum = "a" * 64
    reviewed = replace(entry, image=replace(entry.image, checksum=checksum))
    store.upsert_media_asset(
        media_key=f"{reviewed.character_id}:{checksum}",
        character_id=reviewed.character_id,
        universe_id=reviewed.universe_id,
        source_url=reviewed.image.url_or_ref,
        telegram_file_id="tg_verified_artwork",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        source_checksum=checksum,
        verification_status="verified",
        upload_status="uploaded",
        attribution="",
        last_error="",
    )
    resolver = CharacterMediaResolver(store)

    # A match-card file id of unknown origin must not overwrite the verified row.
    resolver.record_telegram_file_id(reviewed, "tg_match_card")

    asset = store.get_media_asset_by_character(reviewed.character_id)
    assert asset is not None
    assert asset["telegram_file_id"] == "tg_verified_artwork"
    assert asset["source_checksum"] == checksum
    assert resolver.resolve_media_ref(reviewed) == "tg_verified_artwork"


@pytest.mark.asyncio
async def test_unrecorded_reload_failure_is_counted_separately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    pipeline = MediaPipeline(store)

    async def _no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("app.telegram.media.asyncio.sleep", _no_sleep)
    monkeypatch.setattr(
        pipeline, "_record_sync_failure", lambda *args, **kwargs: "unavailable"
    )

    def _boom(_cid: str) -> None:
        raise RuntimeError("catalogue offline")

    res = await pipeline.sync_universe_media(
        bot,
        [entry],
        channel_id=-100999888,
        bot_username="KayiArenaBot",
        entry_loader=_boom,
        delay_seconds=0,
    )

    # Nothing was persisted, so Retry Failed cannot select this character;
    # Upload Missing is the recovery action.
    assert res.failed == 0
    assert res.unrecorded == 1
    assert res.artwork_changed == 0


@pytest.mark.asyncio
async def test_missing_character_is_reported_as_superseded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    pipeline = MediaPipeline(store)

    async def _no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("app.telegram.media.asyncio.sleep", _no_sleep)

    res = await pipeline.sync_universe_media(
        bot,
        [entry],
        channel_id=-100999888,
        bot_username="KayiArenaBot",
        entry_loader=lambda _cid: None,
        delay_seconds=0,
    )

    # A removed character cannot be retried by a later batch.
    assert res.artwork_changed == 1
    assert res.failed == 0
    assert res.unrecorded == 0
    assert store.get_media_asset_by_character(entry.character_id) is None


@pytest.mark.asyncio
async def test_unrecorded_download_failure_is_not_a_retryable_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    requests: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, content=b"server error")

    pipeline = MediaPipeline(store)
    monkeypatch.setattr(
        pipeline, "_record_sync_failure", lambda *args, **kwargs: "unavailable"
    )
    monkeypatch.setattr(
        "app.telegram.media._build_media_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )

    res = await pipeline.sync_universe_media(
        bot,
        [entry],
        channel_id=-100999888,
        bot_username="KayiArenaBot",
        delay_seconds=0,
        resolve_dns=False,
    )

    # The HTTP 500 actually reached the download path; the failure was not a
    # URL-validation rejection.
    assert len(requests) == 1
    assert res.failed == 0
    assert res.unrecorded == 1
    assert store.get_media_asset_by_character(entry.character_id) is None


def _store_other_upload(store: Any, entry: Any) -> str:
    other_url = "https://cdn.example.org/other.webp"
    other_checksum = hashlib.sha256(b"other").hexdigest()
    store.upsert_media_asset(
        media_key=f"{entry.character_id}:{other_checksum}",
        character_id=entry.character_id,
        universe_id=entry.universe_id,
        source_url=other_url,
        telegram_file_id="tg_other",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        source_checksum=other_checksum,
        verification_status="verified",
        upload_status="uploaded",
        attribution="",
        last_error="",
    )
    return other_checksum


def test_current_artwork_failure_is_recorded_despite_a_different_upload(
    tmp_path: Path,
) -> None:
    _, store, _, _, _, entry = _setup_env(tmp_path)
    _store_other_upload(store, entry)

    status = MediaPipeline(store)._record_sync_failure(
        entry,
        entry.image.url_or_ref,
        channel_id=-100999888,
        bot_username="KayiArenaBot",
        reason="download failed",
        entry_loader=lambda _cid: entry,
    )

    # The catalogue still points at the failed artwork, so the failure must be
    # retryable even though an older upload has a different checksum.
    assert status == "failed"
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["upload_status"] == "failed"
    assert asset["source_url"] == entry.image.url_or_ref


def test_sync_failure_preserves_a_working_upload_when_catalogue_is_unreadable(
    tmp_path: Path,
) -> None:
    _, store, _, _, _, entry = _setup_env(tmp_path)
    _store_other_upload(store, entry)

    def _boom(_cid: str) -> Any:
        raise RuntimeError("database unavailable")

    status = MediaPipeline(store)._record_sync_failure(
        entry,
        entry.image.url_or_ref,
        channel_id=-100999888,
        bot_username="KayiArenaBot",
        reason="character reload failed",
        entry_loader=_boom,
    )

    # Without a readable catalogue revision, never hide a working upload.
    assert status == "superseded"
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["telegram_file_id"] == "tg_other"
    assert asset["upload_status"] == "uploaded"


@pytest.mark.asyncio
async def test_unconfirmed_post_send_revision_removes_the_message(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    loads = {"count": 0}

    def _loader(_cid: str) -> Any:
        loads["count"] += 1
        if loads["count"] <= 2:
            return entry
        raise RuntimeError("catalogue offline")

    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=_loader,
            force=True,
        )

    assert file_id is None
    assert err is not None and "unconfirmed" in err
    # The unconfirmed message is removed so a rerun cannot duplicate it, and a
    # retryable failure row is recorded so Retry Failed can find the character.
    deletes = [c for c in bot.calls if c[0] == "delete_message"]
    assert len(deletes) == 1
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["upload_status"] == "failed"


@pytest.mark.asyncio
async def test_unconfirmed_upload_keeps_the_message_id_when_deletion_fails(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    bot.fail_delete = True
    loads = {"count": 0}

    def _loader(_cid: str) -> Any:
        loads["count"] += 1
        if loads["count"] <= 2:
            return entry
        raise RuntimeError("catalogue offline")

    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=_loader,
            force=True,
        )

    assert file_id is None
    assert err is not None and "retained" in err
    # The orphaned message is recorded for cleanup without marking the artwork
    # uploaded.
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["upload_status"] == "failed"
    assert asset["channel_message_id"] is not None
    assert asset["telegram_file_id"] == ""


def _seed_failed_retained_upload(store: Any, entry: Any, message_id: int = 555) -> None:
    store.upsert_media_asset(
        media_key=f"{entry.character_id}:{entry.image.url_or_ref}",
        character_id=entry.character_id,
        universe_id=entry.universe_id,
        source_url=entry.image.url_or_ref,
        telegram_file_id="",
        channel_id="-100999888",
        channel_message_id=message_id,
        bot_username="KayiArenaBot",
        source_checksum=entry.image.checksum or "",
        verification_status=entry.image.status.value,
        upload_status="failed",
        attribution="",
        last_error="previous failure",
    )


@pytest.mark.asyncio
async def test_successful_retry_deletes_the_retained_message(tmp_path: Path) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    _seed_failed_retained_upload(store, entry)
    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=lambda _cid: entry,
            force=True,
        )

    assert err is None and file_id
    deletes = [c for c in bot.calls if c[0] == "delete_message"]
    assert [c[1]["message_id"] for c in deletes] == [555]
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["upload_status"] == "uploaded"
    assert asset["channel_message_id"] == 101


@pytest.mark.asyncio
async def test_failed_retained_message_deletion_keeps_the_id(tmp_path: Path) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    _seed_failed_retained_upload(store, entry)
    bot.fail_delete = True
    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=lambda _cid: entry,
            force=True,
        )

    assert err is None and file_id
    # Keep the current upload id; record the old id for later cleanup so the
    # working upload is never lost.
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["upload_status"] == "uploaded"
    assert asset["channel_message_id"] == 101
    assert asset["last_error"] == "pending_delete_channel_message_id:555"


@pytest.mark.asyncio
async def test_failed_retry_keeps_the_retained_message_id(tmp_path: Path) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    _seed_failed_retained_upload(store, entry)
    pipeline = MediaPipeline(store)
    pipeline._store = store

    status = pipeline._record_sync_failure(
        entry,
        entry.image.url_or_ref,
        channel_id=-100999888,
        bot_username="KayiArenaBot",
        reason="another failure",
        entry_loader=lambda _cid: entry,
    )

    assert status == "failed"
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset is not None
    assert asset["channel_message_id"] == 555


@pytest.mark.asyncio
async def test_media_pipeline_handles_403_with_browser_headers_and_telegram_url_fallback(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    png_bytes = _make_png_bytes(300, 300)

    # Case 1: Default UA gets 403, browser fallback UA gets 200
    def _ua_handler(request: httpx.Request) -> httpx.Response:
        if "Mozilla/5.0" in request.headers.get("user-agent", ""):
            return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})
        return httpx.Response(403, content=b"Forbidden")

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_ua_handler)) as client:
        file_id = await pipeline.upload_character_media(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
        )
    assert file_id == "tg_file_101"

    # Case 2: Both HTTP attempts return 403 (datacenter IP block) -> falls back to Telegram URL fetch
    def _always_403(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=b"Forbidden")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_always_403)) as client:
        file_id_2 = await pipeline.upload_character_media(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            force=True,
            client=client,
            resolve_dns=False,
        )
    assert file_id_2 == "tg_file_102"
    photo_calls = [c for c in bot.calls if c[0] == "send_photo"]
    assert photo_calls[-1][1]["photo"] == entry.image.url_or_ref


@pytest.mark.asyncio
async def test_media_upload_rejects_bytes_that_do_not_match_reviewed_checksum(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    png_bytes = _make_png_bytes(300, 300)
    reviewed = replace(
        entry, image=replace(entry.image, checksum="0" * 64)
    )

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            reviewed,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
        )

    assert file_id is None
    assert err is not None and "reviewed checksum" in err
    assert not [c for c in bot.calls if c[0] == "send_photo"]
    asset = store.get_media_asset_by_character(reviewed.character_id)
    assert asset["upload_status"] == "failed"


@pytest.mark.asyncio
async def test_failed_forced_refresh_keeps_matching_cached_upload(tmp_path: Path) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    url = entry.image.url_or_ref
    reviewed_checksum = "0" * 64
    # The working upload is cached under the entry's current media key, so a
    # failed refresh must not overwrite it with a blank failed row.
    store.upsert_media_asset(
        media_key=f"{entry.character_id}:{reviewed_checksum}",
        character_id=entry.character_id,
        universe_id=entry.universe_id,
        source_url=url,
        telegram_file_id="tg_existing",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        verification_status=entry.image.status.value,
        source_checksum=reviewed_checksum,
        upload_status="uploaded",
        attribution="",
        last_error="",
    )
    reviewed = replace(
        entry, image=replace(entry.image, checksum=reviewed_checksum)
    )
    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            reviewed,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            force=True,
        )

    assert file_id is None
    assert err is not None and "checksum" in err
    assert not [c for c in bot.calls if c[0] == "send_photo"]
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset["upload_status"] == "uploaded"
    assert asset["telegram_file_id"] == "tg_existing"


@pytest.mark.asyncio
async def test_media_upload_does_not_use_url_fallback_when_checksum_is_reviewed(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    reviewed = replace(
        entry, image=replace(entry.image, checksum=hashlib.sha256(b"x").hexdigest())
    )

    def _always_403(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=b"Forbidden")

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_always_403)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            reviewed,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
        )

    assert file_id is None
    assert err is not None and "HTTP 403" in err
    # The unhashed Telegram URL fetch must not substitute for reviewed bytes.
    assert not [c for c in bot.calls if c[0] == "send_photo"]


@pytest.mark.asyncio
async def test_reload_failure_keeps_an_existing_uploaded_asset(tmp_path: Path) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    url = entry.image.url_or_ref
    store.upsert_media_asset(
        media_key=f"{entry.character_id}:{url}",
        character_id=entry.character_id,
        universe_id=entry.universe_id,
        source_url=url,
        telegram_file_id="tg_existing",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        verification_status=entry.image.status.value,
        upload_status="uploaded",
        attribution="",
        last_error="",
    )

    def _boom(_cid: str) -> None:
        raise RuntimeError("database unavailable")

    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=_boom,
            force=True,
        )

    assert file_id is None
    assert err is not None and "reload failed" in err
    assert not [c for c in bot.calls if c[0] == "send_photo"]
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset["upload_status"] == "uploaded"
    assert asset["telegram_file_id"] == "tg_existing"


@pytest.mark.asyncio
async def test_presend_reload_failure_after_retry_after_aborts_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    async def _no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("app.telegram.media.asyncio.sleep", _no_sleep)

    sends = {"count": 0}

    async def _retry_once(chat_id: int | str, photo: Any, caption: str | None = None, **kwargs: Any) -> Any:
        sends["count"] += 1
        raise TelegramRetryAfter(
            method=SendPhoto(chat_id=chat_id, photo="tg_file"),
            message="Too Many Requests",
            retry_after=1,
        )

    bot.send_photo = _retry_once
    loads = {"count": 0}

    def _loader(_cid: str) -> Any:
        loads["count"] += 1
        # First reload after download, then the pre-send check; the second
        # pre-send check happens after the rate-limit wait.
        if loads["count"] <= 2:
            return entry
        raise RuntimeError("catalogue offline")

    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=_loader,
            force=True,
        )

    assert file_id is None
    assert err is not None and "reload failed" in err
    # The second send was abandoned before it could upload a superseded image.
    assert sends["count"] == 1
    assert loads["count"] == 3
    asset = store.get_media_asset_by_character(entry.character_id)
    assert asset["upload_status"] == "failed"


@pytest.mark.asyncio
async def test_stale_artwork_download_failure_keeps_current_upload(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    current_url = entry.image.url_or_ref
    # The channel already holds the current artwork (B) uploaded.
    store.upsert_media_asset(
        media_key=f"{entry.character_id}:{current_url}",
        character_id=entry.character_id,
        universe_id=entry.universe_id,
        source_url=current_url,
        telegram_file_id="tg_current",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        verification_status=entry.image.status.value,
        upload_status="uploaded",
        attribution="",
        last_error="",
    )
    # This batch is processing a superseded revision (A) whose download fails.
    stale = replace(
        entry,
        image=replace(
            entry.image,
            url_or_ref="https://cdn.example.org/naruto-stale.png",
            checksum="",
        ),
    )

    def _current(_cid: str) -> Any:
        return entry

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, content=b"", headers={"content-type": "text/html"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            stale,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=_current,
            force=True,
        )

    assert file_id is None
    assert err == "artwork changed during upload"
    asset = store.get_media_asset_by_character(entry.character_id)
    # The current uploaded artwork must not be displaced by a failed stale row.
    assert asset["upload_status"] == "uploaded"
    assert asset["telegram_file_id"] == "tg_current"
    assert asset["source_url"] == current_url


@pytest.mark.asyncio
async def test_mismatched_stored_upload_does_not_block_failure_record(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    old_url = "https://cdn.example.org/naruto-old.png"
    store.upsert_media_asset(
        media_key=f"{entry.character_id}:{old_url}",
        character_id=entry.character_id,
        universe_id=entry.universe_id,
        source_url=old_url,
        telegram_file_id="tg_old",
        channel_id="-100999888",
        bot_username="KayiArenaBot",
        verification_status=entry.image.status.value,
        upload_status="uploaded",
        attribution="",
        last_error="",
    )

    def _boom(_cid: str) -> Any:
        raise RuntimeError("database unavailable")

    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        file_id, err = await pipeline.upload_character_media_detailed(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
            entry_loader=_boom,
            force=True,
        )

    assert file_id is None
    assert err is not None and "reload failed" in err
    asset = store.get_media_asset_by_character(entry.character_id)
    # The stale upload for a different URL must not mask the retryable failure
    # for the current artwork.
    assert asset["upload_status"] == "failed"
    assert asset["source_url"] == entry.image.url_or_ref


@pytest.mark.asyncio
async def test_media_sync_skips_existing_and_deletes_duplicate_channel_messages(
    tmp_path: Path,
) -> None:
    _, store, _, _, bot, entry = _setup_env(tmp_path)
    png_bytes = _make_png_bytes(300, 300)

    def _handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"})

    pipeline = MediaPipeline(store)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        first_id = await pipeline.upload_character_media(
            bot,
            entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            client=client,
            resolve_dns=False,
        )
    assert first_id == "tg_file_101"

    # Re-sync without force (matching cache_key) -> skipped!
    res_skip = await pipeline.sync_universe_media(
        bot,
        [entry],
        channel_id=-100999888,
        bot_username="KayiArenaBot",
        force=False,
        delay_seconds=0.0,
        resolve_dns=False,
    )
    assert res_skip.skipped == 1
    assert res_skip.uploaded == 0

    # Changed checksum at unchanged URL -> triggers new upload (even with force=False) and deletes old channel message 101
    reviewed_checksum = hashlib.sha256(png_bytes).hexdigest()
    updated_entry = replace(
        entry, image=replace(entry.image, checksum=reviewed_checksum)
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        changed_id, changed_err = await pipeline.upload_character_media_detailed(
            bot,
            updated_entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            force=False,
            client=client,
            resolve_dns=False,
        )
    assert changed_err is None
    assert changed_id == "tg_file_102"
    del_calls = [c for c in bot.calls if c[0] == "delete_message"]
    assert len(del_calls) == 1
    assert del_calls[0][1]["message_id"] == 101

    # Force re-upload deletes previous channel message 102
    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        second_id, _ = await pipeline.upload_character_media_detailed(
            bot,
            updated_entry,
            channel_id=-100999888,
            bot_username="KayiArenaBot",
            force=True,
            client=client,
            resolve_dns=False,
        )
    assert second_id == "tg_file_103"
    del_calls = [c for c in bot.calls if c[0] == "delete_message"]
    assert len(del_calls) == 2
    assert del_calls[1][1]["message_id"] == 102


@pytest.mark.asyncio
async def test_welcome_video_send_and_fallback_and_admin_media_manager(tmp_path: Path) -> None:
    _, store, coordinator, dp, bot, entry = _setup_env(tmp_path)
    now = datetime.now(timezone.utc)

    # 1. Admin opens Media Manager -> Media Status
    upd_media = {
        "update_id": 1001,
        "callback_query": {
            "id": "cb_m1",
            "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
            "chat_instance": "ci1",
            "data": "adm:media",
            "message": {
                "message_id": 10,
                "date": int(now.timestamp()),
                "chat": {"id": 1, "type": "private"},
                "text": "Admin",
            },
        },
    }
    await dp.feed_raw_update(bot, upd_media)
    edits = [
        c[1].get("text") or repr(c[1].get("rich_message", ""))
        for c in bot.calls
        if c[0] == "edit_message_text"
    ]
    assert any("Media Manager" in t or "𝐌𝐞𝐝𝐢𝐚 𝐌𝐚𝐧𝐚𝐠𝐞𝐫" in t for t in edits)

    # 2. Admin sets welcome video via video message
    upd_wvidset = {
        "update_id": 1002,
        "callback_query": {
            "id": "cb_w1",
            "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
            "chat_instance": "ci1",
            "data": "adm:wvidset",
            "message": {
                "message_id": 10,
                "date": int(now.timestamp()),
                "chat": {"id": 1, "type": "private"},
                "text": "Admin",
            },
        },
    }
    await dp.feed_raw_update(bot, upd_wvidset)

    upd_video_msg = {
        "update_id": 1003,
        "message": {
            "message_id": 11,
            "date": int(now.timestamp()),
            "chat": {"id": 1, "type": "private"},
            "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
            "video": {
                "file_id": "BAACAgUAAxkBAA_WELCOME_VID",
                "file_unique_id": "uniq_vid",
                "width": 1280,
                "height": 720,
                "duration": 10,
            },
        },
    }
    await dp.feed_raw_update(bot, upd_video_msg)
    assert coordinator.get_welcome_video_file_id() == "BAACAgUAAxkBAA_WELCOME_VID"
    assert store.get_setting("welcome_video_file_id") == "BAACAgUAAxkBAA_WELCOME_VID"

    # 3. Private /start sends video (preserving audio via send_video)
    upd_start = {
        "update_id": 1004,
        "message": {
            "message_id": 12,
            "date": int(now.timestamp()),
            "chat": {"id": 42, "type": "private"},
            "from": {"id": 42, "is_bot": False, "first_name": "Player"},
            "text": "/start",
        },
    }
    await dp.feed_raw_update(bot, upd_start)
    vid_calls = [c for c in bot.calls if c[0] == "send_video"]
    assert len(vid_calls) == 1
    assert vid_calls[0][1]["video"] == "BAACAgUAAxkBAA_WELCOME_VID"

    # 4. If send_video fails, /start safely falls back to text
    _, _, _, dp2, bot2, _ = _setup_env(tmp_path / "fallback", fail_video=True)
    dp2["coordinator"].set_welcome_video_file_id("BAD_VIDEO_ID")
    await dp2.feed_raw_update(
        bot2,
        {
            "update_id": 1005,
            "message": {
                "message_id": 13,
                "date": int(now.timestamp()),
                "chat": {"id": 42, "type": "private"},
                "from": {"id": 42, "is_bot": False, "first_name": "Player"},
                "text": "/start",
            },
        },
    )
    assert any(c[0] == "send_video" for c in bot2.calls)
    assert any(c[0] == "send_message" and "Welcome to" in c[1]["text"] for c in bot2.calls)


@pytest.mark.asyncio
async def test_admin_manage_characters_filters_profile_and_retry_failed(tmp_path: Path) -> None:
    _, store, coordinator, dp, bot, entry = _setup_env(tmp_path)
    now = datetime.now(timezone.utc)

    # Record one failed media asset
    store.upsert_media_asset(
        media_key=f"{entry.character_id}:{entry.image.url_or_ref}",
        character_id=entry.character_id,
        universe_id=entry.universe_id,
        source_url=entry.image.url_or_ref,
        telegram_file_id="",
        upload_status="failed",
        last_error="HTTP 403",
    )

    # 1. Media Manager shows Retry Failed button
    await dp.feed_raw_update(
        bot,
        {
            "update_id": 2001,
            "callback_query": {
                "id": "cb_mm1",
                "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
                "chat_instance": "ci1",
                "data": "adm:media",
                "message": {
                    "message_id": 20,
                    "date": int(now.timestamp()),
                    "chat": {"id": 1, "type": "private"},
                    "text": "Admin",
                },
            },
        },
    )
    media_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    media_txt = media_edit.get("text") or repr(media_edit.get("rich_message", ""))
    assert "Media Manager" in media_txt or "𝐌𝐞𝐝𝐢𝐚 𝐌𝐚𝐧𝐚𝐠𝐞𝐫" in media_txt
    flat_cbs = [
        btn.callback_data
        for row in media_edit["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert "adm:med2:mgr:naruto:0" in flat_cbs
    assert "adm:med2:cleanprev:naruto" in flat_cbs

    # 2. Manage Characters browser & filter cycling & profile view
    await dp.feed_raw_update(
        bot,
        {
            "update_id": 2002,
            "callback_query": {
                "id": "cb_mc1",
                "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
                "chat_instance": "ci1",
                "data": "adm:chars:naruto:all:0",
                "message": {
                    "message_id": 20,
                    "date": int(now.timestamp()),
                    "chat": {"id": 1, "type": "private"},
                    "text": "Admin",
                },
            },
        },
    )
    chars_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    chars_txt = chars_edit.get("text") or repr(chars_edit.get("rich_message", ""))
    assert "Manage Characters" in chars_txt or "𝐧𝐚𝐫𝐮𝐭𝐨 𝐂𝐡𝐚𝐫𝐚𝐜𝐭𝐞𝐫𝐬" in chars_txt
    assert "Naruto Uzumaki" in chars_txt

    await dp.feed_raw_update(
        bot,
        {
            "update_id": 2003,
            "callback_query": {
                "id": "cb_mc2",
                "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
                "chat_instance": "ci1",
                "data": f"adm:chview:{entry.character_id}",
                "message": {
                    "message_id": 20,
                    "date": int(now.timestamp()),
                    "chat": {"id": 1, "type": "private"},
                    "text": "Admin",
                },
            },
        },
    )
    profile_calls = [
        c[1] for c in bot.calls if c[0] in {"send_photo", "send_message", "edit_message_text"}
    ]
    assert any(
        "Role Fit" in (c.get("caption") or c.get("text") or repr(c.get("rich_message", "")))
        for c in profile_calls
    )

@pytest.mark.asyncio
async def test_media_manager_universe_scoped_upload_does_not_touch_other_universes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, store, coordinator, dp, bot, naruto_entry = _setup_env(tmp_path)
    db.create_universe("one_piece", "One Piece", active=True)
    one_piece_entry = db.add_character(
        character_id="one_piece_luffy",
        universe_id="one_piece",
        name="Monkey D. Luffy",
        canonical_version="Manga canon",
        rarity="Legendary",
        power=5,
        fit={role: 5 for role in SCORING_ROLES},
        image=ImageMetadata(
            url_or_ref="https://cdn.example.org/luffy.png",
            status=ImageValidationStatus.PENDING,
        ),
    )
    db.submit_for_review(one_piece_entry.character_id)

    naruto_key = f"{naruto_entry.character_id}:{naruto_entry.image.url_or_ref}"
    store.upsert_media_asset(
        media_key=naruto_key,
        character_id=naruto_entry.character_id,
        universe_id="naruto",
        source_url=naruto_entry.image.url_or_ref,
        telegram_file_id="tg_cached_naruto",
        channel_id="-100999888",
        channel_message_id=41,
        upload_status="uploaded",
    )
    one_piece_key = f"{one_piece_entry.character_id}:{one_piece_entry.image.url_or_ref}"
    store.upsert_media_asset(
        media_key=one_piece_key,
        character_id=one_piece_entry.character_id,
        universe_id="one_piece",
        source_url=one_piece_entry.image.url_or_ref,
        telegram_file_id="tg_cached_one_piece",
        channel_id="-100999888",
        channel_message_id=42,
        upload_status="uploaded",
    )
    naruto_before = store.get_media_asset_by_character(naruto_entry.character_id)

    captured: dict[str, list[str]] = {}
    real_sync = MediaPipeline.sync_universe_media

    async def spy_sync(self: MediaPipeline, sync_bot: Any, entries: Any, **kwargs: Any) -> MediaSyncResult:
        captured["ids"] = [e.character_id for e in entries]
        return await real_sync(self, sync_bot, entries, **kwargs)

    monkeypatch.setattr(MediaPipeline, "sync_universe_media", spy_sync)
    now = datetime.now(timezone.utc)

    def _callback(update_id: int, data: str) -> dict[str, Any]:
        return {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb_{update_id}",
                "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
                "chat_instance": "ci1",
                "data": data,
                "message": {
                    "message_id": 30,
                    "date": int(now.timestamp()),
                    "chat": {"id": 1, "type": "private"},
                    "text": "Admin",
                },
            },
        }

    # The Media Manager exposes a per-universe upload scoped to One Piece.
    await dp.feed_raw_update(bot, _callback(3001, "adm:media"))
    media_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    flat_cbs = [
        btn.callback_data
        for row in media_edit["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert "adm:med2:sync:one_piece" in flat_cbs
    assert "adm:med2:sync:naruto" in flat_cbs

    # Confirmation keeps the universe scope.
    await dp.feed_raw_update(bot, _callback(3002, "adm:mup:one_piece"))
    confirm_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    confirm_cbs = [
        btn.callback_data
        for row in confirm_edit["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert "adm:mupc:0:one_piece" in confirm_cbs

    # Only One Piece entries are handed to the media pipeline.
    await dp.feed_raw_update(bot, _callback(3003, "adm:mupc:0:one_piece"))
    assert captured["ids"] == ["one_piece_luffy"]
    assert naruto_entry.character_id not in captured["ids"]
    # The real sync ran: the cached One Piece asset was skipped, and the
    # Naruto cache row is untouched by the scoped upload.
    assert store.get_media_cache(one_piece_key) == "tg_cached_one_piece"
    assert store.get_media_asset_by_character(naruto_entry.character_id) == naruto_before
    result_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    assert "Total scanned: <b>1</b>" in result_edit["text"]
    assert "Skipped (cached): <b>1</b>" in result_edit["text"]


@pytest.mark.asyncio
async def test_preflight_failure_followup_keeps_confirmed_mode_and_scope(
    tmp_path: Path,
) -> None:
    db, store, coordinator, dp, bot, entry = _setup_env(tmp_path)
    # The real pipeline reports the channel preflight failure itself.
    bot.fail_preflight = True
    now = datetime.now(timezone.utc)

    def _callback(update_id: int, data: str) -> dict[str, Any]:
        return {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb_{update_id}",
                "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
                "chat_instance": "ci1",
                "data": data,
                "message": {
                    "message_id": 31,
                    "date": int(now.timestamp()),
                    "chat": {"id": 1, "type": "private"},
                    "text": "Admin",
                },
            },
        }

    # A forced, universe-scoped sync that fails before upload must offer the
    # same force-sync action and scope again, not a plain "Upload Missing".
    await dp.feed_raw_update(bot, _callback(4001, "adm:mupc:1:naruto"))
    result_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    # No character was scanned, so the selection is reported separately.
    assert "Selected: <b>1</b>" in result_edit["text"]
    assert "Total scanned" not in result_edit["text"]
    follow_cbs = [
        btn.callback_data
        for row in result_edit["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert "adm:msync:naruto" in follow_cbs
    assert "adm:mup:naruto" not in follow_cbs

    # The retry mode stays within the confirmed set as well.
    await dp.feed_raw_update(bot, _callback(4002, "adm:mupc:2"))
    retry_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    retry_cbs = [
        btn.callback_data
        for row in retry_edit["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert "adm:mretry" in retry_cbs


@pytest.mark.asyncio
async def test_retry_failed_followup_keeps_universe_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, store, coordinator, dp, bot, naruto_entry = _setup_env(tmp_path)
    db.create_universe("one_piece", "One Piece", active=True)
    one_piece_entry = db.add_character(
        character_id="one_piece_luffy",
        universe_id="one_piece",
        name="Monkey D. Luffy",
        canonical_version="Manga canon",
        rarity="Legendary",
        power=5,
        fit={role: 5 for role in SCORING_ROLES},
        image=ImageMetadata(
            url_or_ref="https://cdn.example.org/luffy.png",
            status=ImageValidationStatus.PENDING,
        ),
    )
    db.submit_for_review(one_piece_entry.character_id)
    for entry in (naruto_entry, one_piece_entry):
        store.upsert_media_asset(
            media_key=f"{entry.character_id}:{entry.image.url_or_ref}",
            character_id=entry.character_id,
            universe_id=entry.universe_id,
            source_url=entry.image.url_or_ref,
            telegram_file_id="",
            channel_id="-100999888",
            upload_status="failed",
            last_error="boom",
        )

    captured: dict[str, Any] = {}

    async def spy_sync(
        self: MediaPipeline, sync_bot: Any, entries: Any, **kwargs: Any
    ) -> MediaSyncResult:
        captured["ids"] = [e.character_id for e in entries]
        captured["only_failed"] = kwargs.get("only_failed")
        result = MediaSyncResult(total=len(captured["ids"]), failed=1)
        result.error_counts["boom"] = 1
        return result

    monkeypatch.setattr(MediaPipeline, "sync_universe_media", spy_sync)
    now = datetime.now(timezone.utc)

    def _callback(update_id: int, data: str) -> dict[str, Any]:
        return {
            "update_id": update_id,
            "callback_query": {
                "id": f"cb_{update_id}",
                "from": {"id": 1, "is_bot": False, "first_name": "Owner"},
                "chat_instance": "ci1",
                "data": data,
                "message": {
                    "message_id": 32,
                    "date": int(now.timestamp()),
                    "chat": {"id": 1, "type": "private"},
                    "text": "Admin",
                },
            },
        }

    await dp.feed_raw_update(bot, _callback(5001, "adm:mupc:2:one_piece"))
    assert captured["only_failed"] is True
    assert captured["ids"] == ["one_piece_luffy"]
    retry_edit = [c[1] for c in bot.calls if c[0] == "edit_message_text"][-1]
    retry_cbs = [
        btn.callback_data
        for row in retry_edit["reply_markup"].inline_keyboard
        for btn in row
    ]
    assert "adm:mretry:one_piece" in retry_cbs
    assert "adm:mretry" not in retry_cbs
