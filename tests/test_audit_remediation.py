"""Focused regression tests for audit findings AUD-04, AUD-07, AUD-09 and AUD-10."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.database import CharacterBrowserService, CharacterDatabase
from app.persistence import StartupRecoveryReport
from app.scoring import DatasetKind
from app.matches import (
    ChallengeStatus,
    MatchLifecycleStatus,
    MatchManagementErrorCode,
    MatchManager,
)
from app.matches.service import (
    _MAX_RETAINED_TERMINAL_MATCHES,
    _TERMINAL_RUNTIME_TTL_SECONDS,
)
from app.telegram import media
from app.telegram.media import (
    MediaDownloadError,
    MediaPipeline,
    UnsafeMediaURLError,
)
from app.telegram.web import build_health_app
from tests.test_database_foundation import _populate_approved_universe


_ONE_PIXEL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00"
    b"\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _StubMediaResponse:
    """Minimal httpx response surface for pinned-backend unit tests."""

    def __init__(self, payload: bytes = _ONE_PIXEL_PNG) -> None:
        self.status_code = 200
        self.headers = {"content-type": "image/png"}
        self._payload = payload

    async def __aenter__(self) -> "_StubMediaResponse":
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def aiter_bytes(self):
        yield self._payload


@pytest.mark.asyncio
async def test_readiness_reflects_transport_and_recovery() -> None:
    from app.main import _build_readiness_check

    class FakeStore:
        healthy = True

        def integrity_check(self) -> tuple[bool, str]:
            return self.healthy, "ok" if self.healthy else "database unavailable"

    store = FakeStore()
    status: dict[str, object] = {
        "transport_ready": False,
        "recovery_complete": False,
        "recovery_errors": 0,
    }
    readiness = _build_readiness_check(store, status)
    assert readiness() == (False, "startup recovery incomplete")

    status["recovery_complete"] = True
    assert readiness() == (False, "telegram transport not initialized")

    # Persistent per-match recovery errors are surfaced in the status payload
    # without failing readiness, so an unrecoverable match cannot place the
    # process into a permanent health-check restart loop.
    status["recovery_errors"] = 1
    status["transport_ready"] = True
    assert readiness() == (True, "ok")

    status["recovery_errors"] = 0
    status["transport_ready"] = True
    assert readiness() == (True, "ok")

    store.healthy = False
    assert readiness() == (False, "database unavailable")

    store.healthy = True
    status["transport_ready"] = True
    app = build_health_app(extra_status=status, readiness_check=readiness)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/health")
        assert resp.status == 200
        assert (await resp.json())["status"] == "ok"

        status["transport_ready"] = False
        resp = await client.get("/health")
        assert resp.status == 503
        assert (await resp.json())["status"] == "degraded"


@pytest.mark.asyncio
async def test_media_stream_rejects_oversize_before_full_buffer() -> None:
    pipeline = MediaPipeline()
    consumed = 0

    async def body():
        nonlocal consumed
        for _ in range(64):
            consumed += 1
            yield b"x" * 256

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=body(),
            headers={"content-type": "image/png"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MediaDownloadError, match="exceeds"):
            await pipeline.download_and_prepare(
                "https://example.com/large.png",
                max_bytes=1024,
                client=client,
                resolve_dns=False,
            )
    # The 1024-byte limit is crossed by the fifth 256-byte chunk. Buffering the
    # entire body before checking would consume all 64 chunks.
    assert consumed < 64


@pytest.mark.asyncio
async def test_media_rejects_encoded_response_before_reading_body() -> None:
    pipeline = MediaPipeline()
    consumed = False

    async def body():
        nonlocal consumed
        consumed = True
        yield b"x"

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=body(),
            headers={
                "content-type": "image/png",
                "content-encoding": "gzip",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MediaDownloadError, match="content-encoding"):
            await pipeline.download_and_prepare(
                "https://example.com/encoded.png",
                client=client,
                resolve_dns=False,
            )
    assert consumed is False


@pytest.mark.asyncio
async def test_media_stream_enforces_total_request_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media, "_MAX_MEDIA_REQUEST_SECONDS", 0.01)
    pipeline = MediaPipeline()

    async def handler(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(200, content=b"x", headers={"content-type": "image/png"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(MediaDownloadError, match="timed out"):
            await pipeline.download_and_prepare(
                "https://example.com/slow.png",
                client=client,
                resolve_dns=False,
            )


@pytest.mark.asyncio
async def test_media_deadline_cancels_slow_dns_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media, "_MAX_MEDIA_REQUEST_SECONDS", 0.05)
    cancelled = asyncio.Event()

    async def slow_resolve(*_args, **_kwargs):
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.set()

    monkeypatch.setattr(media.dns.asyncresolver.Resolver, "resolve", slow_resolve)
    pipeline = MediaPipeline()
    with pytest.raises(MediaDownloadError, match="timed out"):
        await pipeline.download_and_prepare("https://example.com/slow-dns.png")
    assert cancelled.is_set()
    assert not hasattr(media, "_MEDIA_DNS_EXECUTOR")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/image.png",
        "https://10.0.0.5/image.png",
        "http://[::1]/image.png",
    ],
)
async def test_async_media_validation_rejects_private_ip_literals(url: str) -> None:
    with pytest.raises(UnsafeMediaURLError):
        await media.validate_media_url_async(url)


@pytest.mark.asyncio
async def test_async_media_validation_keeps_ascii_underscore_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queried: list[tuple[str, str]] = []

    async def fake_resolve(_self, host, rdtype, **_kwargs):
        queried.append((host, rdtype))
        return SimpleNamespace(rrset=["8.8.8.8"] if rdtype == "A" else [])

    monkeypatch.setattr(media.dns.asyncresolver.Resolver, "resolve", fake_resolve)
    cleaned, addresses = await media.validate_media_addresses_async(
        "https://cdn_1.example.com/card.png"
    )
    assert cleaned == "https://cdn_1.example.com/card.png"
    assert addresses == ("8.8.8.8",)
    assert queried == [
        ("cdn_1.example.com", "A"),
        ("cdn_1.example.com", "AAAA"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://cdn.example.com:99999/card.png",
        "https://cdn.example.com:abc/card.png",
    ],
)
async def test_async_media_validation_rejects_invalid_port(
    url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail_resolve(*_args, **_kwargs):
        raise AssertionError("DNS lookup must not run for an invalid port")

    monkeypatch.setattr(media.dns.asyncresolver.Resolver, "resolve", fail_resolve)
    with pytest.raises(UnsafeMediaURLError, match="Invalid media URL port"):
        await media.validate_media_addresses_async(url)


@pytest.mark.asyncio
async def test_media_download_rejects_invalid_port_from_pin_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = "https://cdn.example.com:99999/card.png"

    async def fake_validate(_target: str, *, resolve_dns: bool):
        return target, ("8.8.8.8",)

    monkeypatch.setattr(media, "validate_media_addresses_async", fake_validate)
    async with media._build_media_http_client() as client:
        with pytest.raises(UnsafeMediaURLError, match="Invalid media URL port"):
            await MediaPipeline().download_and_prepare(target, client=client)


def test_media_download_pins_validated_address() -> None:
    backend = media._PinnedNetworkBackend()
    assert backend.resolve_address("cdn.example.com", 443) == "cdn.example.com"
    backend.set_pin("cdn.example.com", 443, "203.0.113.10")
    assert backend.resolve_address("cdn.example.com", 443) == "203.0.113.10"
    backend.set_pin("cdn.example.com", 443, "198.51.100.7")
    assert backend.resolve_address("cdn.example.com", 443) == "203.0.113.10"
    # Trailing-dot hostnames must normalize to the same pin key.
    backend.set_pin("media.attacker.example", 443, "203.0.113.10")
    assert backend.resolve_address("MEDIA.ATTACKER.EXAMPLE.", 443) == "203.0.113.10"
    assert backend.resolve_address("media.attacker.example", 8443) == "media.attacker.example"


def test_media_client_uses_pinned_network_backend() -> None:
    client = media._build_media_http_client()
    pool = client._transport._pool  # type: ignore[attr-defined]
    backend = pool._network_backend  # type: ignore[attr-defined]
    assert isinstance(backend, media._PinnedNetworkBackend)


@pytest.mark.asyncio
async def test_media_download_pins_installed_backend_with_idna_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = media._build_media_http_client()
    pool = client._transport._pool  # type: ignore[attr-defined]
    installed = pool._network_backend  # type: ignore[attr-defined]
    assert isinstance(installed, media._PinnedNetworkBackend)
    snapshots: list[tuple[object, dict, bool]] = []

    async def fake_validate(_target: str, *, resolve_dns: bool):
        assert resolve_dns is True
        return "https://tést.example/card.png", ("203.0.113.10",)

    def fake_stream(_method, _url, *, follow_redirects, headers):
        assert follow_redirects is False
        snapshots.append((installed, dict(installed._pins), installed.require_pin))
        return _StubMediaResponse()

    monkeypatch.setattr(media, "validate_media_addresses_async", fake_validate)
    async with client:
        monkeypatch.setattr(client, "stream", fake_stream)
        await MediaPipeline().download_and_prepare(
            "https://tést.example/card.png", client=client
        )

    assert snapshots
    active_backend, pins, require_pin = snapshots[0]
    assert active_backend is installed
    assert require_pin is True
    ascii_host = httpx.URL("https://tést.example/card.png").raw_host.decode("ascii")
    assert pins[(ascii_host, 443)] == ("203.0.113.10",)
    # Idle clients must not retain pins from an earlier validated download.
    assert installed._pins == {}
    assert installed.require_pin is False


@pytest.mark.asyncio
async def test_media_download_preserves_ascii_hostname_with_underscore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://cdn_1.example.com/card.png"
    snapshots: list[dict] = []

    async def fake_validate(target: str, *, resolve_dns: bool):
        return target, ("8.8.8.8",)

    monkeypatch.setattr(media, "validate_media_addresses_async", fake_validate)
    async with media._build_media_http_client() as client:
        pool = client._transport._pool  # type: ignore[attr-defined]
        installed = pool._network_backend  # type: ignore[attr-defined]

        def capture_stream(_method, _url, *, follow_redirects, headers):
            snapshots.append(dict(installed._pins))  # type: ignore[attr-defined]
            return _StubMediaResponse()

        monkeypatch.setattr(client, "stream", capture_stream)
        await MediaPipeline().download_and_prepare(url, client=client)

    assert snapshots
    assert snapshots[0][("cdn_1.example.com", 443)] == ("8.8.8.8",)


@pytest.mark.asyncio
async def test_media_download_supports_ip_literal_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_validate(_target: str, *, resolve_dns: bool):
        return "http://93.184.216.34/card.png", ("93.184.216.34",)

    def fake_stream(_method, _url, *, follow_redirects, headers):
        return _StubMediaResponse()

    monkeypatch.setattr(media, "validate_media_addresses_async", fake_validate)
    async with media._build_media_http_client() as client:
        monkeypatch.setattr(client, "stream", fake_stream)
        jpg_bytes, _digest = await MediaPipeline().download_and_prepare(
            "http://93.184.216.34/card.png", client=client
        )
    assert jpg_bytes.startswith(b"\xff\xd8\xff")


@pytest.mark.asyncio
async def test_media_shared_client_discards_stale_pins_between_downloads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    addresses = {
        "https://first.example/a.png": ("203.0.113.10",),
        "https://second.example/b.png": ("198.51.100.20",),
    }
    snapshots: list[set] = []

    async def fake_validate(target: str, *, resolve_dns: bool):
        return target, addresses[target]

    monkeypatch.setattr(media, "validate_media_addresses_async", fake_validate)
    async with media._build_media_http_client() as client:
        pool = client._transport._pool  # type: ignore[attr-defined]
        installed = pool._network_backend  # type: ignore[attr-defined]

        def capture_stream(_method, url, *, follow_redirects, headers):
            snapshots.append(
                {
                    host
                    for host, _port in installed._pins  # type: ignore[attr-defined]
                }
            )
            return _StubMediaResponse()

        monkeypatch.setattr(client, "stream", capture_stream)
        pipeline = MediaPipeline()
        for url in addresses:
            await pipeline.download_and_prepare(url, client=client)

    assert snapshots == [{"first.example"}, {"second.example"}]


@pytest.mark.asyncio
async def test_media_rejects_real_transport_without_pinning_backend() -> None:
    transport = httpx.AsyncHTTPTransport()
    delattr(transport._pool, "_network_backend")  # type: ignore[attr-defined]
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(MediaDownloadError, match="pinning backend unavailable"):
            media._attach_pinned_backend(client, media._PinnedNetworkBackend())


@pytest.mark.asyncio
async def test_media_rejects_client_with_mounted_transport() -> None:
    async with httpx.AsyncClient(
        mounts={"https://example.com": httpx.AsyncHTTPTransport()}
    ) as client:
        with pytest.raises(MediaDownloadError, match="mounted transports"):
            media._attach_pinned_backend(client, media._PinnedNetworkBackend())
        with pytest.raises(MediaDownloadError, match="mounted transports"):
            await MediaPipeline().download_and_prepare(
                "https://example.com/card.png", client=client
            )


@pytest.mark.asyncio
async def test_media_client_build_fails_without_pinning_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _NoPinningPool:
        pass

    class _NoPinningTransport:
        _pool = _NoPinningPool()

    monkeypatch.setattr(media.httpx, "AsyncHTTPTransport", _NoPinningTransport)
    with pytest.raises(MediaDownloadError, match="pinning backend unavailable"):
        media._build_media_http_client()


@pytest.mark.asyncio
async def test_media_deadline_covers_semaphore_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(media, "_MAX_MEDIA_REQUEST_SECONDS", 0.01)
    monkeypatch.setattr(media, "_MEDIA_DOWNLOAD_SEMAPHORE", asyncio.Semaphore(1))
    pipeline = MediaPipeline()

    async def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"x", headers={"content-type": "image/png"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with media._MEDIA_DOWNLOAD_SEMAPHORE:
            with pytest.raises(MediaDownloadError, match="timed out"):
                await pipeline.download_and_prepare(
                    "https://example.com/queued.png",
                    client=client,
                    resolve_dns=False,
                )


def test_manager_prunes_terminal_state_but_keeps_active_matches() -> None:
    manager = MatchManager(CharacterDatabase(":memory:"))
    manager._store = SimpleNamespace(load_match=lambda _mid: None)  # type: ignore[assignment]
    now = 10_000.0
    active = SimpleNamespace(
        match_id="active",
        status=MatchLifecycleStatus.DRAFTING,
        updated_at=now,
        players=("a", "b"),
    )
    manager._matches["active"] = active  # type: ignore[assignment]
    for i in range(_MAX_RETAINED_TERMINAL_MATCHES + 5):
        mid = f"done-{i}"
        manager._matches[mid] = SimpleNamespace(  # type: ignore[assignment]
            match_id=mid,
            status=MatchLifecycleStatus.COMPLETED,
            updated_at=now - (i + 1),
            players=(f"p{i}a", f"p{i}b"),
        )
        manager._match_locks[mid] = asyncio.Lock()
    for i in range(80):
        cid = f"chl-{i}"
        manager._challenges[cid] = SimpleNamespace(  # type: ignore[assignment]
            challenge_id=cid,
            status=ChallengeStatus.EXPIRED,
            created_at=now - i,
        )
    manager._active_match_by_player.update({"a": "active", "b": "active", "z": "done-0"})

    stats = manager.prune_runtime_state(now=now)
    assert "active" in manager._matches
    assert stats["retained_matches"] <= _MAX_RETAINED_TERMINAL_MATCHES + 1
    assert len(manager._challenges) <= 64
    assert not manager._match_locks
    assert manager._active_match_by_player["a"] == "active"
    assert "z" not in manager._active_match_by_player
    assert _TERMINAL_RUNTIME_TTL_SECONDS > 0


@pytest.mark.asyncio
async def test_recovery_retries_transient_manifest_load() -> None:
    manager = MatchManager(CharacterDatabase(":memory:"), clock=lambda: 1000.0)
    match = SimpleNamespace(
        match_id="retry-match",
        challenge_id="retry-chl",
        players=("a", "b"),
        universe_id="naruto",
        game_mode="ranked",
        dataset_version="naruto-v1",
        status=MatchLifecycleStatus.DRAFTING,
        inactivity_claim_offered_to=None,
        inactivity_claim_expires_at=None,
        turn_deadline_at=2000.0,
        draft_snapshot=SimpleNamespace(),
        generation=1,
    )
    manager._store = SimpleNamespace(  # type: ignore[assignment]
        load_active_matches=lambda: [match],
        load_match=lambda _mid: match,
        load_open_challenges=lambda: [],
        load_challenge=lambda _cid: None,
        load_active_player_locks=lambda: {},
        load_terminal_matches_missing_history=lambda: [],
        save_match_transition=lambda *_a, **_k: None,
        save_challenge=lambda *_a, **_k: None,
        release_match_locks=lambda *_a, **_k: None,
    )
    attempts = 0

    def flaky_manifest(_version: str):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("transient")
        return object()

    manager.db.load_manifest = flaky_manifest  # type: ignore[method-assign]
    report, _, _, restored, _, _ = await manager.recover_from_store()
    assert attempts == 3
    assert report.recovery_errors == ()
    assert [m.match_id for m in restored] == ["retry-match"]


@pytest.mark.asyncio
async def test_expired_inactivity_claim_is_rejected() -> None:
    manager = MatchManager(CharacterDatabase(":memory:"), clock=lambda: 1000.0)
    match = SimpleNamespace(
        match_id="expired-claim",
        players=("p1", "p2"),
        status=MatchLifecycleStatus.DRAFTING,
        generation=2,
        inactivity_claim_offered_to="p1",
        inactivity_claim_expires_at=999.0,
    )
    manager._matches[match.match_id] = match  # type: ignore[assignment]

    result = await manager.claim_inactivity_victory(
        match_id=match.match_id, player_id="p1"
    )
    assert result.accepted is False
    assert result.error_code is MatchManagementErrorCode.NO_INACTIVITY_CLAIM_PENDING
    assert result.match is match


@pytest.mark.asyncio
async def test_startup_recovery_restores_ui_from_current_match() -> None:
    from app.telegram.service import ArenaTelegramCoordinator

    coordinator = object.__new__(ArenaTelegramCoordinator)
    coordinator.store = None
    coordinator._player_names = {}
    coordinator._challenge_messages = {}
    stale = SimpleNamespace(
        match_id="m1",
        status=MatchLifecycleStatus.DRAFTING,
        inactivity_claim_offered_to=None,
    )
    current = SimpleNamespace(
        match_id="m1",
        status=MatchLifecycleStatus.DRAFTING,
        inactivity_claim_offered_to=None,
    )
    restored: list[object] = []
    scheduled: list[object] = []

    class FakeManager:
        async def recover_from_store(self):
            return StartupRecoveryReport(), [], [], [stale], [], []

        def get_match(self, match_id: str):
            assert match_id == "m1"
            return current

    coordinator.manager = FakeManager()
    coordinator._restore_match_ui_from_refs = restored.append  # type: ignore[method-assign]
    coordinator.schedule_turn_timeout = scheduled.append  # type: ignore[method-assign]
    coordinator.schedule_claim_window_timeout = lambda _match: None  # type: ignore[method-assign]

    await coordinator.recover_on_startup()
    assert len(restored) == 1 and restored[0] is current
    assert len(scheduled) == 1 and scheduled[0] is current


@pytest.mark.asyncio
async def test_startup_recovery_skips_timer_arming_after_ui_sync_race() -> None:
    from app.telegram.service import ArenaTelegramCoordinator

    coordinator = object.__new__(ArenaTelegramCoordinator)
    coordinator.store = None
    coordinator._player_names = {}
    coordinator._challenge_messages = {}

    prompted = SimpleNamespace(
        match_id="m1",
        status=MatchLifecycleStatus.DRAFTING,
        inactivity_claim_offered_to=None,
    )
    advanced = SimpleNamespace(
        match_id="m1",
        status=MatchLifecycleStatus.COMPLETED,
        inactivity_claim_offered_to=None,
    )
    state = {"advanced": False}
    restored: list[object] = []
    scheduled: list[object] = []

    class FakeManager:
        async def recover_from_store(self):
            return (
                StartupRecoveryReport(inactivity_prompted_matches=1),
                [],
                [],
                [prompted],
                [prompted],
                [],
            )

        def get_match(self, match_id: str):
            assert match_id == "m1"
            return advanced if state["advanced"] else prompted

    coordinator.manager = FakeManager()
    coordinator._restore_match_ui_from_refs = restored.append  # type: ignore[method-assign]
    coordinator.schedule_turn_timeout = scheduled.append  # type: ignore[method-assign]
    coordinator.schedule_claim_window_timeout = scheduled.append  # type: ignore[method-assign]

    async def fake_sync(_match: object, **_kwargs: object) -> None:
        state["advanced"] = True

    coordinator.sync_match_ui = fake_sync  # type: ignore[method-assign]

    await coordinator.recover_on_startup()
    assert len(scheduled) == 0


@pytest.mark.asyncio
async def test_idempotent_resolution_survives_runtime_eviction() -> None:
    manager = MatchManager(CharacterDatabase(":memory:"))
    persisted = SimpleNamespace(
        match_id="evicted",
        status=MatchLifecycleStatus.COMPLETED,
        players=("a", "b"),
    )
    manager._store = SimpleNamespace(load_match=lambda _mid: persisted)  # type: ignore[assignment]
    result = await manager.resolve_match_now("evicted")
    assert result.accepted is True
    assert result.idempotent is True


@pytest.mark.asyncio
async def test_startup_closes_acquired_resources_on_bootstrap_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.main as main_module

    closed: list[str] = []

    class FakeDb:
        def close(self) -> None:
            closed.append("db")

    class FakeStore:
        def close(self) -> None:
            closed.append("store")

    config = SimpleNamespace(
        db_backend="sqlite",
        mongodb_uri="",
        mongodb_database="",
        bootstrap_snapshot_path="",
        dataset_kind=DatasetKind.PRODUCTION,
        transport_mode="polling",
        webhook_url="",
        host="127.0.0.1",
        port=10000,
        log_level="INFO",
        enable_self_ping=False,
        ping_url="",
    )

    def fail_bootstrap(*_args, **_kwargs):
        raise RuntimeError("bootstrap failed")

    monkeypatch.setattr(main_module, "BotConfig", SimpleNamespace(from_env=lambda: config))
    monkeypatch.setattr(main_module, "validate_startup_config", lambda _config: [])
    monkeypatch.setattr(main_module, "create_character_database", lambda _config: FakeDb())
    monkeypatch.setattr(main_module, "create_match_store", lambda _config: FakeStore())
    monkeypatch.setattr(main_module, "bootstrap_naruto_database", fail_bootstrap)

    with pytest.raises(RuntimeError, match="bootstrap failed"):
        await main_module.run_bot()
    assert closed == ["store", "db"]


@pytest.mark.asyncio
async def test_startup_closes_all_resources_when_webhook_registration_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.main as main_module

    closed: list[str] = []

    class FakeSession:
        async def close(self) -> None:
            closed.append("session")

    class FakeBot:
        def __init__(self) -> None:
            self.session = FakeSession()
            self.webhook_attempts = 0

        async def get_me(self):
            return SimpleNamespace(username="kayi_bot")

        async def set_webhook(self, **_kwargs):
            self.webhook_attempts += 1
            raise RuntimeError("telegram unavailable")

    class FakeDb:
        def close(self) -> None:
            closed.append("db")

    class FakeStore:
        def close(self) -> None:
            closed.append("store")

        def integrity_check(self) -> tuple[bool, str]:
            return True, "ok"

    class FakeCoordinator:
        config = SimpleNamespace()

        async def recover_on_startup(self):
            return SimpleNamespace(
                restored_matches=0,
                pending_challenges=0,
                expired_challenges=0,
                abandoned_matches=0,
                recovery_errors=(),
            )

        async def shutdown(self) -> None:
            closed.append("coordinator")

    class FakeRunner:
        async def cleanup(self) -> None:
            closed.append("runner")

    class FakeNotifier:
        async def notify_once(self, **_kwargs) -> None:
            return None

    bot = FakeBot()
    config = SimpleNamespace(
        db_backend="sqlite",
        mongodb_uri="",
        mongodb_database="",
        bootstrap_snapshot_path="",
        dataset_kind=DatasetKind.PRODUCTION,
        transport_mode="webhook",
        webhook_url="https://example.test/hook",
        webhook_path="/hook",
        webhook_secret="secret",
        drop_pending_updates=False,
        host="127.0.0.1",
        port=10000,
        log_level="INFO",
        enable_self_ping=False,
        ping_url="",
    )

    async def fake_start_http_server(*_args, **_kwargs):
        return FakeRunner(), SimpleNamespace()

    async def fake_register_bot_commands(*_args, **_kwargs) -> None:
        return None

    async def no_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(main_module, "BotConfig", SimpleNamespace(from_env=lambda: config))
    monkeypatch.setattr(main_module, "validate_startup_config", lambda _config: [])
    monkeypatch.setattr(main_module, "create_character_database", lambda _config: FakeDb())
    monkeypatch.setattr(main_module, "create_match_store", lambda _config: FakeStore())
    monkeypatch.setattr(
        main_module,
        "bootstrap_one_piece_database",
        lambda *_args, **_kwargs: SimpleNamespace(
            total_in_dataset=0, newly_imported=0, draft_count=0, approved_count=0,
            universe_active=False, published_production_version=None,
        ),
    )
    monkeypatch.setattr(
        main_module,
        "bootstrap_naruto_database",
        lambda *_args, **_kwargs: SimpleNamespace(
            total_loaded=0,
            expansion_loaded=0,
            draft_count=0,
            held_count=0,
            published_testing_version=None,
            published_production_version=None,
        ),
    )
    monkeypatch.setattr(main_module, "create_bot", lambda _config: bot)
    monkeypatch.setattr(
        main_module,
        "create_dispatcher",
        lambda **_kwargs: (SimpleNamespace(), FakeCoordinator()),
    )
    monkeypatch.setattr(main_module, "build_health_app", lambda **_kwargs: object())
    monkeypatch.setattr(main_module, "start_http_server", fake_start_http_server)
    monkeypatch.setattr(main_module, "register_bot_commands", fake_register_bot_commands)
    monkeypatch.setattr(
        main_module, "build_restart_notifier", lambda *_args: FakeNotifier()
    )
    monkeypatch.setattr(main_module.asyncio, "sleep", no_sleep)

    with pytest.raises(RuntimeError, match="webhook_registration_failed"):
        await main_module.run_bot()
    assert bot.webhook_attempts == 2
    assert {"session", "coordinator", "runner", "store", "db"} <= set(closed)


@pytest.mark.asyncio
async def test_startup_propagates_polling_failure_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.main as main_module

    closed: list[str] = []

    class FakeSession:
        async def close(self) -> None:
            closed.append("session")

    class FakeBot:
        session = FakeSession()

        async def get_me(self):
            return SimpleNamespace(username=None)

        async def delete_webhook(self, **_kwargs) -> None:
            return None

    class FakeDb:
        def close(self) -> None:
            closed.append("db")

    class FakeStore:
        def close(self) -> None:
            closed.append("store")

        def integrity_check(self) -> tuple[bool, str]:
            return True, "ok"

    class FakeCoordinator:
        config = SimpleNamespace()

        async def recover_on_startup(self):
            return SimpleNamespace(
                restored_matches=0,
                pending_challenges=0,
                expired_challenges=0,
                abandoned_matches=0,
                recovery_errors=(),
            )

        async def shutdown(self) -> None:
            closed.append("coordinator")

    class FailingDispatcher:
        async def start_polling(self, *_args, **_kwargs) -> None:
            raise RuntimeError("polling failed")

        async def stop_polling(self) -> None:
            return None

    class FakeRunner:
        async def cleanup(self) -> None:
            closed.append("runner")

    class FakeNotifier:
        async def notify_once(self, **_kwargs) -> None:
            return None

    config = SimpleNamespace(
        db_backend="sqlite",
        mongodb_uri="",
        mongodb_database="",
        bootstrap_snapshot_path="",
        dataset_kind=DatasetKind.PRODUCTION,
        transport_mode="polling",
        webhook_url="",
        webhook_path="/hook",
        webhook_secret="secret",
        host="127.0.0.1",
        port=10000,
        log_level="INFO",
        enable_self_ping=False,
        ping_url="",
        drop_pending_updates=False,
    )

    async def fake_start_http_server(*_args, **_kwargs):
        return FakeRunner(), SimpleNamespace()

    async def fake_register_bot_commands(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(main_module, "BotConfig", SimpleNamespace(from_env=lambda: config))
    monkeypatch.setattr(main_module, "validate_startup_config", lambda _config: [])
    monkeypatch.setattr(main_module, "create_character_database", lambda _config: FakeDb())
    monkeypatch.setattr(main_module, "create_match_store", lambda _config: FakeStore())
    monkeypatch.setattr(
        main_module,
        "bootstrap_one_piece_database",
        lambda *_args, **_kwargs: SimpleNamespace(
            total_in_dataset=0, newly_imported=0, draft_count=0, approved_count=0,
            universe_active=False, published_production_version=None,
        ),
    )
    monkeypatch.setattr(
        main_module,
        "bootstrap_naruto_database",
        lambda *_args, **_kwargs: SimpleNamespace(
            total_loaded=0,
            expansion_loaded=0,
            draft_count=0,
            held_count=0,
            published_testing_version=None,
            published_production_version=None,
        ),
    )
    monkeypatch.setattr(main_module, "create_bot", lambda _config: FakeBot())
    monkeypatch.setattr(
        main_module,
        "create_dispatcher",
        lambda **_kwargs: (FailingDispatcher(), FakeCoordinator()),
    )
    monkeypatch.setattr(main_module, "build_health_app", lambda **_kwargs: object())
    monkeypatch.setattr(main_module, "start_http_server", fake_start_http_server)
    monkeypatch.setattr(main_module, "register_bot_commands", fake_register_bot_commands)
    monkeypatch.setattr(
        main_module, "build_restart_notifier", lambda *_args: FakeNotifier()
    )

    with pytest.raises(RuntimeError, match="polling failed"):
        await main_module.run_bot()
    assert {"session", "coordinator", "runner", "store", "db"} <= set(closed)


@pytest.mark.asyncio
async def test_http_server_start_failure_cleans_up_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.telegram import web

    cleaned = False

    class FakeRunner:
        def __init__(self, _app) -> None:
            pass

        async def setup(self) -> None:
            return None

        async def cleanup(self) -> None:
            nonlocal cleaned
            cleaned = True

    class FailingSite:
        def __init__(self, _runner, *, host: str, port: int) -> None:
            pass

        async def start(self) -> None:
            raise RuntimeError("bind failed")

    monkeypatch.setattr(web.web, "AppRunner", FakeRunner)
    monkeypatch.setattr(web.web, "TCPSite", FailingSite)

    with pytest.raises(RuntimeError, match="bind failed"):
        await web.start_http_server(object(), host="127.0.0.1", port=0)
    assert cleaned is True


def test_browser_accepts_combined_page_token_for_universe_detail(tmp_path) -> None:
    with CharacterDatabase(tmp_path / "chars.db") as db:
        _populate_approved_universe(db)
        _populate_approved_universe(db, "uni_beta")
        db.publish_dataset("uni_alpha", "alpha-v1", kind=DatasetKind.PRODUCTION)
        db.publish_dataset("uni_beta", "beta-v1", kind=DatasetKind.PRODUCTION)
        browser = CharacterBrowserService(db)
        combined_page = browser.browse_characters()
        assert len(combined_page.items) > 1
        target = combined_page.items[0]
        token = combined_page.token_for(0)
        assert token is not None

        detail = browser.get_character_detail(
            target.character_id,
            universe_id=target.universe_id,
            expected_catalogue_version=combined_page.catalogue_version,
            selection_token=token,
        )
        assert detail is not None
        assert detail.summary.character_id == target.character_id


def test_browser_rejects_combined_token_after_new_universe_publishes(
    tmp_path,
) -> None:
    with CharacterDatabase(tmp_path / "chars.db") as db:
        _populate_approved_universe(db)
        db.publish_dataset("uni_alpha", "alpha-v1", kind=DatasetKind.PRODUCTION)
        browser = CharacterBrowserService(db)
        combined_page = browser.browse_characters()
        target = combined_page.items[0]
        token = combined_page.token_for(0)
        assert token is not None

        def _lookup():
            return browser.get_character_detail(
                target.character_id,
                universe_id=target.universe_id,
                expected_catalogue_version=combined_page.catalogue_version,
                selection_token=token,
            )

        assert _lookup() is not None

        _populate_approved_universe(db, "uni_beta")
        db.publish_dataset("uni_beta", "beta-v1", kind=DatasetKind.PRODUCTION)
        assert _lookup() is None


def test_browser_rejects_stale_catalogue_selection(tmp_path) -> None:
    with CharacterDatabase(tmp_path / "chars.db") as db:
        _populate_approved_universe(db)
        db.publish_dataset("uni_alpha", "alpha-v1", kind=DatasetKind.PRODUCTION)
        browser = CharacterBrowserService(db)
        page = browser.browse_characters(universe_id="uni_alpha")
        token = page.token_for(0)
        assert token is not None
        assert (
            browser.get_character_detail(
                page.items[0].character_id,
                universe_id="uni_alpha",
                expected_catalogue_version=page.catalogue_version,
                selection_token=token,
            )
            is not None
        )
        db.publish_dataset("uni_alpha", "alpha-v2", kind=DatasetKind.PRODUCTION)
        assert (
            browser.get_character_detail(
                page.items[0].character_id,
                universe_id="uni_alpha",
                expected_catalogue_version=page.catalogue_version,
                selection_token=token,
            )
            is None
        )
