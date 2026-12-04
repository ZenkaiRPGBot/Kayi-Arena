"""Character media resolution, SSRF-safe download, 960x540 standardization, and Telegram file_id caching.

Never auto-promotes technically validated images to identity-verified, and
never lets media resolution failures interrupt drafting gameplay.
"""

from __future__ import annotations

import asyncio
import hashlib
import httpcore
import ipaddress
import logging
import socket
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from io import BytesIO
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlparse

import dns.asyncresolver
import dns.exception
import dns.resolver
import httpx
import idna

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import BufferedInputFile
from PIL import Image, ImageOps, UnidentifiedImageError

from app.database import CharacterEntry
if TYPE_CHECKING:
    from app.persistence.store import SqliteMatchStore

# Appended to a failure reason when the failed attempt could not be persisted,
# so the batch can offer Upload Missing instead of a Retry Failed that would
# skip the character.
UNRECORDED_FAILURE_SUFFIX = " (unrecorded)"

logger = logging.getLogger(__name__)

_RARITY_BORDER_RGB: dict[str, tuple[int, int, int]] = {
    "Common": (148, 163, 184),
    "Uncommon": (34, 197, 94),
    "Rare": (59, 130, 246),
    "Epic": (168, 85, 247),
    "Legendary": (234, 179, 8),
}

_BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
    }
)
_MAX_MEDIA_BYTES = 10 * 1024 * 1024
_MAX_MEDIA_REQUEST_SECONDS = 20.0
_MAX_MEDIA_DNS_SECONDS = 8.0
_MAX_REDIRECTS = 3
_MEDIA_DOWNLOAD_SEMAPHORE = asyncio.Semaphore(4)
_DEFAULT_HEADERS = {
    "User-Agent": "KayiArenaMediaBot/1.0",
    "Accept": "*/*",
    "Accept-Encoding": "identity",
}
_FALLBACK_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
}


class UnsafeMediaURLError(ValueError):
    """Raised when a media URL fails SSRF or scheme validation."""


class MediaDownloadError(RuntimeError):
    """Raised when downloading or decoding a remote character image fails."""


class _PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """Async network backend that only connects to media-validated addresses.

    The media download validates the resolved addresses with bounded DNS and
    SSRF checks, then pins the accepted addresses on the connection so a DNS
    rebinding change between validation and connect cannot route the request to
    a private or loopback address. TLS SNI, certificate validation and the Host
    header still use the validated hostname.
    """

    def __init__(self) -> None:
        self._backend = httpcore.AnyIOBackend()
        self._pins: dict[tuple[str, int], tuple[str, ...]] = {}
        self._active_sessions = 0
        self._required_sessions = 0
        self.require_pin = False

    def begin_session(self) -> None:
        """Track one in-flight download that may add pins to this backend."""
        self._active_sessions += 1

    def mark_required(self) -> None:
        """Record one download whose connections must use validated pins."""
        self._required_sessions += 1
        self.require_pin = True

    def end_session(self, *, required: bool) -> None:
        """Release a download's pin requirement and clear idle pin state."""
        if required:
            self._required_sessions = max(0, self._required_sessions - 1)
        self._active_sessions = max(0, self._active_sessions - 1)
        if self._active_sessions == 0:
            self._pins.clear()
            self._required_sessions = 0
        self.require_pin = self._required_sessions > 0

    @staticmethod
    def _normalize_host(host: str) -> str:
        return (host or "").strip().lower().rstrip(".")

    def set_pin(self, host: str, port: int, address: str) -> None:
        key = (self._normalize_host(host), port)
        addresses = self._pins.get(key) or ()
        if address not in addresses:
            self._pins[key] = (*addresses, address)

    def resolve_address(self, host: str, port: int) -> str:
        addresses = self._pins.get((self._normalize_host(host), port))
        if not addresses:
            normalized = self._normalize_host(host)
            if self.require_pin:
                raise UnsafeMediaURLError(f"Media address pin missing for {host}:{port}.")
            return normalized
        return addresses[0]

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> Any:
        addresses = self._pins.get((self._normalize_host(host), port))
        if addresses:
            candidates = list(addresses)
        elif self.require_pin:
            raise UnsafeMediaURLError(f"Media address pin missing for {host}:{port}.")
        else:
            candidates = [self._normalize_host(host)]
        last_error: Exception | None = None
        for address in candidates:
            try:
                return await self._backend.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise RuntimeError("Media DNS pin backend could not resolve a route.")

    async def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ) -> Any:
        return await self._backend.connect_unix_socket(
            path, timeout=timeout, socket_options=socket_options
        )

    async def sleep(self, seconds: float) -> None:
        await self._backend.sleep(seconds)


def _pinning_pool(transport: object) -> Any | None:
    """Return a transport pool that supports address pinning, or ``None``."""
    pool = getattr(transport, "_pool", None)
    if pool is None:
        return None
    if not hasattr(pool, "_network_backend"):
        # A real httpx transport without this attribute cannot be pinned. Do not
        # silently fall back to system DNS if a dependency update renames it.
        raise MediaDownloadError("Media address pinning backend unavailable.")
    return pool


def _build_media_http_client() -> httpx.AsyncClient:
    """Create a media client whose connections use SSRF-validated address pins."""
    transport = httpx.AsyncHTTPTransport()
    pool = _pinning_pool(transport)
    if pool is None:
        raise MediaDownloadError("Media address pinning backend unavailable.")
    pool._network_backend = _PinnedNetworkBackend()  # type: ignore[attr-defined]
    return httpx.AsyncClient(
        transport=transport,
        timeout=httpx.Timeout(15.0, connect=8.0),
        headers=_DEFAULT_HEADERS,
    )


def _attach_pinned_backend(
    client: httpx.AsyncClient, backend: _PinnedNetworkBackend
) -> _PinnedNetworkBackend:
    """Attach a pinned network backend when the client uses a real transport."""
    mounts = getattr(client, "_mounts", {}) or {}
    if any(mounted is not None for mounted in mounts.values()):
        # httpx prefers mounted transports over the client transport. Pinning
        # only the default transport would leave mounted routes on system DNS.
        raise MediaDownloadError("Media client with mounted transports is not supported.")
    transport = getattr(client, "_transport", None)
    pool = _pinning_pool(transport)
    if pool is None:
        if isinstance(transport, httpx.AsyncHTTPTransport):
            raise MediaDownloadError("Media address pinning backend unavailable.")
        # Mock transports perform no network resolution and cannot be pinned.
        return backend
    existing = getattr(pool, "_network_backend", None)
    if isinstance(existing, _PinnedNetworkBackend):
        # Reuse the backend the client already uses so per-download pins and
        # state stay attached to the connections that serve this client.
        return existing
    pool._network_backend = backend  # type: ignore[attr-defined]
    return backend


def _is_global_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return bool(
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


def _canonical_media_host(host: str) -> str:
    """Return the ASCII hostname form used by httpx and DNS lookups.

    ASCII hosts are passed through unchanged: the `idna` package rejects valid
    DNS labels containing underscores, while the synchronous validator accepts
    them. Unicode hosts are encoded with the same package httpx uses.
    """
    normalized = (host or "").strip().lower().rstrip(".")
    if not normalized or normalized.isascii():
        return normalized
    return idna.encode(normalized).decode("ascii")


def _media_port(parsed: Any, default_port: int) -> int:
    """Read a URL port with the media error contract for malformed values."""
    try:
        return parsed.port or default_port
    except ValueError as exc:
        raise UnsafeMediaURLError(f"Invalid media URL port: {exc}") from exc


def validate_media_url(url: str, *, resolve_dns: bool = True) -> str:
    """Validate that a remote image URL is HTTP(S) and does not target private/local networks."""
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise UnsafeMediaURLError(f"Unsupported URL scheme: {parsed.scheme!r}")
    if parsed.username or parsed.password:
        raise UnsafeMediaURLError("Credentials in media URLs are not allowed.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeMediaURLError("Media URL is missing a hostname.")
    if host in _BLOCKED_HOSTNAMES or host.endswith((".local", ".internal", ".localhost")):
        raise UnsafeMediaURLError(f"Blocked internal hostname: {host}")

    try:
        ipaddress.ip_address(host)
    except ValueError:
        is_literal_ip = False
    else:
        is_literal_ip = True

    if is_literal_ip:
        if not _is_global_ip(host):
            raise UnsafeMediaURLError(f"Blocked non-public IP address: {host}")
        return cleaned

    if resolve_dns:
        port = _media_port(
            parsed, 443 if parsed.scheme.lower() == "https" else 80
        )
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise MediaDownloadError(f"DNS resolution failed for {host}: {exc}") from exc
        resolved_ips = {str(info[4][0]) for info in infos if info[4]}
        if not resolved_ips or any(not _is_global_ip(ip) for ip in resolved_ips):
            raise UnsafeMediaURLError(f"Hostname {host} resolved to non-public IP address.")
    return cleaned


async def validate_media_addresses_async(
    url: str, *, resolve_dns: bool = True
) -> tuple[str, tuple[str, ...]]:
    """Validate a media URL and return the cleaned URL plus resolved global IPs.

    Async DNS validation uses bounded per-query lifetimes. A timed-out lookup is
    cancelled by the surrounding request deadline instead of leaving a worker
    thread occupied. The synchronous helper remains for callers that are not
    inside the download deadline.
    """
    cleaned = validate_media_url(url, resolve_dns=False)
    parsed = urlparse(cleaned)
    # Reject an invalid port before any DNS work; a redirect can introduce one
    # after the original URL has already been validated.
    _media_port(parsed, 443 if parsed.scheme.lower() == "https" else 80)
    if not resolve_dns:
        return cleaned, ()

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not _is_global_ip(str(literal_ip)):
            raise UnsafeMediaURLError(
                f"Hostname {host} resolved to non-public IP address."
            )
        return cleaned, (str(literal_ip),)

    try:
        ascii_host = _canonical_media_host(host)
    except UnicodeError as exc:
        raise UnsafeMediaURLError(f"Invalid hostname: {host}") from exc

    resolver = dns.asyncresolver.Resolver()
    resolver.timeout = _MAX_MEDIA_DNS_SECONDS
    resolver.lifetime = _MAX_MEDIA_DNS_SECONDS
    resolved: set[str] = set()
    for rdtype in ("A", "AAAA"):
        try:
            answer = await resolver.resolve(
                ascii_host,
                rdtype,
                raise_on_no_answer=False,
                lifetime=_MAX_MEDIA_DNS_SECONDS,
            )
        except dns.resolver.NXDOMAIN as exc:
            raise MediaDownloadError(
                f"DNS resolution failed for {host}: NXDOMAIN"
            ) from exc
        except dns.exception.Timeout as exc:
            raise MediaDownloadError(
                f"DNS resolution timed out for {host}"
            ) from exc
        except dns.exception.DNSException as exc:
            raise MediaDownloadError(
                f"DNS resolution failed for {host}: {type(exc).__name__}"
            ) from exc
        if answer.rrset is not None:
            resolved.update(str(rdata) for rdata in answer.rrset)

    if not resolved or any(not _is_global_ip(ip) for ip in resolved):
        raise UnsafeMediaURLError(f"Hostname {host} resolved to non-public IP address.")
    return cleaned, tuple(sorted(resolved))


async def validate_media_url_async(url: str, *, resolve_dns: bool = True) -> str:
    """Async DNS validation with per-query timeouts and no shared thread pool."""
    cleaned, _addresses = await validate_media_addresses_async(url, resolve_dns=resolve_dns)
    return cleaned


def standardize_card_image(
    raw_bytes: bytes,
    *,
    rarity: str = "Common",
    target_size: tuple[int, int] = (960, 540),
    border_px: int = 8,
) -> bytes:
    """Standardize character artwork onto a 960x540 landscape canvas without stretching."""
    with Image.open(BytesIO(raw_bytes)) as src:
        rgb = src.convert("RGB")
        inner_w = max(1, target_size[0] - 2 * border_px)
        inner_h = max(1, target_size[1] - 2 * border_px)
        padded = ImageOps.pad(
            rgb,
            (inner_w, inner_h),
            method=Image.Resampling.LANCZOS,
            color=(15, 23, 42),
        )
        border_color = _RARITY_BORDER_RGB.get(rarity, (148, 163, 184))
        canvas = Image.new("RGB", target_size, border_color)
        canvas.paste(padded, (border_px, border_px))
        out = BytesIO()
        canvas.save(out, format="JPEG", quality=90, optimize=True)
        return out.getvalue()


@dataclass(slots=True)
class MediaSyncResult:
    total: int = 0
    uploaded: int = 0
    skipped: int = 0
    artwork_changed: int = 0
    failed: int = 0
    unrecorded: int = 0
    deleted_duplicates: int = 0
    preflight_failed: bool = False
    errors: list[str] = field(default_factory=list)
    error_counts: dict[str, int] = field(default_factory=dict)


def _artwork_revision_changed(
    original: CharacterEntry, latest: CharacterEntry | None
) -> bool:
    """Whether the catalogue artwork changed URL or bytes since ``original``."""
    if latest is None:
        return True
    return (
        latest.image.url_or_ref.strip(),
        latest.image.checksum or "",
    ) != (
        original.image.url_or_ref.strip(),
        original.image.checksum or "",
    )


def _cached_file_id_for_entry(
    store: Any,
    entry: CharacterEntry,
    cache_key: str,
    raw_ref: str,
    *,
    require_channel_post: bool = False,
) -> str | None:
    """Return a cached file id only when it belongs to the reviewed bytes.

    The store lookup is by media key, which is not proof that the uploaded
    bytes matched the entry's reviewed checksum. A row written before source
    checksums were recorded therefore cannot serve checksummed artwork.
    """
    asset = store.get_media_asset_by_character(entry.character_id)
    if (
        asset
        and asset.get("upload_status") == "uploaded"
        and asset.get("telegram_file_id")
        and str(asset.get("source_url") or "").strip() == raw_ref
        and str(asset.get("media_key") or "") == cache_key
        and CharacterMediaResolver._asset_matches_reviewed_checksum(entry, asset)
        and (not require_channel_post or asset.get("channel_message_id") is not None)
    ):
        return str(asset["telegram_file_id"])
    if require_channel_post or entry.image.checksum.strip():
        # The legacy media_cache table has no checksum or channel_message_id,
        # so it cannot satisfy a reviewed-artwork or channel-post lookup.
        return None
    return store.get_media_cache(cache_key)


def categorize_media_error(last_error: str) -> tuple[str, str]:
    """Classify a stored media upload error into `(category, recommended_action)`."""
    low = (last_error or "").strip().lower()
    if not low:
        return "Unknown Error", "Retry upload or inspect character artwork URL."
    if "429" in low or "retry_after" in low or "flood" in low or "rate limit" in low:
        return "Rate Limited", "Retry after cooldown; automatic backoff retries are enabled."
    if any(k in low for k in ("timed out", "timeout", "connecterror", "remoteprotocolerror", "http download error", "http 500", "http 502", "http 503", "http 504")):
        return "Transient Network / Server", "Retry failed character; transient retries are automatic."
    if "403" in low:
        return "Access Denied (HTTP 403)", "Verify source URL accessibility or replace via /setart / Replace Image."
    if "404" in low or "410" in low:
        return "Not Found (HTTP 404/410)", "Source URL is dead; replace artwork URL via /setart."
    if "checksum" in low:
        return "Checksum Mismatch", "Source bytes changed; re-verify artwork bytes and update manifest checksum."
    if any(k in low for k in ("unexpected content-type", "invalid image payload", "unsupported content-encoding", "empty media")):
        return "Invalid Media Payload", "Source URL did not return a valid image; replace artwork via /setart."
    if any(k in low for k in ("unsafemediaurlerror", "blocked", "missing source url")):
        return "Blocked / Missing URL", "Provide a valid public HTTPS image URL via /setart."
    if "channel inaccessible" in low:
        return "Media Channel Error", "Check MEDIA_CHANNEL_ID and bot admin permissions in the media channel."
    return "Other Error", "Inspect recorded error and retry or replace artwork via /setart."


_SHARED_UPLOAD_LOCKS: dict[str, asyncio.Lock] = {}


class MediaPipeline:
    """SSRF-safe image downloader, 960x540 standardizer, and Telegram media channel uploader."""

    def __init__(self, store: SqliteMatchStore | Any | None = None) -> None:
        self._store = store
        self._upload_locks: dict[str, asyncio.Lock] = {}

    async def download_and_prepare(
        self,
        url: str,
        *,
        rarity: str = "Common",
        max_bytes: int = _MAX_MEDIA_BYTES,
        client: httpx.AsyncClient | None = None,
        resolve_dns: bool = True,
        expected_sha256: str | None = None,
    ) -> tuple[bytes, str]:
        current_url = url
        owns_client = client is None
        pinned_backend = _PinnedNetworkBackend()
        if client is None:
            client = _build_media_http_client()
        pinned_backend = _attach_pinned_backend(client, pinned_backend)

        pinned_backend.begin_session()
        pin_required = False

        async def _validate_url(target: str) -> tuple[str, tuple[str, ...]]:
            # Async DNS queries are cancellable by the overall request deadline
            # and do not occupy a shared worker pool.
            return await validate_media_addresses_async(target, resolve_dns=resolve_dns)

        async def _pin_target(target: str, addresses: tuple[str, ...]) -> None:
            # Connect only to addresses that passed the SSRF validation for this
            # URL, while preserving the validated hostname for SNI/Host/TLS.
            nonlocal pin_required
            if not addresses:
                # SSRF validation was disabled for this hop; no pin is required.
                return
            parsed_target = urlparse(target)
            host = (parsed_target.hostname or "").strip().lower().rstrip(".")
            port = _media_port(
                parsed_target, 443 if parsed_target.scheme.lower() == "https" else 80
            )
            try:
                ascii_host = _canonical_media_host(host)
            except UnicodeError as exc:
                raise UnsafeMediaURLError(f"Invalid hostname: {host}") from exc
            if not pin_required:
                pinned_backend.mark_required()
                pin_required = True
            for address in addresses:
                pinned_backend.set_pin(ascii_host, port, address)

        async def _stream_once(
            stream_url: str, headers: dict[str, str]
        ) -> tuple[int, str, bytes, str]:
            # Stream instead of buffering response.content so an oversized body
            # is rejected as soon as the limit is crossed.
            async with client.stream(
                "GET",
                stream_url,
                follow_redirects=False,
                headers=headers,
            ) as response:
                content_type = response.headers.get("content-type", "").lower()
                location = response.headers.get("location", "").strip()
                if response.status_code in {301, 302, 303, 307, 308}:
                    return response.status_code, content_type, b"", location
                if response.status_code >= 400:
                    return response.status_code, content_type, b"", location
                if content_type and not content_type.startswith("image/"):
                    return response.status_code, content_type, b"", location
                content_encoding = (
                    response.headers.get("content-encoding", "").strip().lower()
                )
                if content_encoding and content_encoding != "identity":
                    # httpx decodes a compressed read before our byte counter
                    # sees it, so reject encoded bodies before reading.
                    raise MediaDownloadError(
                        f"Unsupported content-encoding: {content_encoding}"
                    )
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise MediaDownloadError(
                            f"Media exceeds {max_bytes} bytes limit."
                        )
                    chunks.append(chunk)
                return response.status_code, content_type, b"".join(chunks), location

        async def _download_chain() -> bytes:
            nonlocal current_url
            # DNS validation is offloaded so it cannot block the event loop, and
            # is included in the same bounded request deadline.
            current_url, addresses = await _validate_url(url)
            final_bytes = b""
            for _ in range(_MAX_REDIRECTS + 1):
                await _pin_target(current_url, addresses)
                status = 0
                content_type = ""
                payload = b""
                location = ""
                for transient_attempt in range(3):
                    try:
                        status, content_type, payload, location = await _stream_once(
                            current_url, _DEFAULT_HEADERS
                        )
                        if status == 403:
                            retry_headers = dict(_FALLBACK_HEADERS)
                            retry_headers.setdefault("Accept-Encoding", "identity")
                            host = (urlparse(current_url).hostname or "").lower()
                            if "wikia.nocookie.net" in host or "fandom.com" in host:
                                if "/onepiece/" in current_url.lower() or "onepiece.fandom" in host:
                                    retry_headers["Referer"] = "https://onepiece.fandom.com/"
                                else:
                                    retry_headers["Referer"] = "https://naruto.fandom.com/"
                            status, content_type, payload, location = await _stream_once(
                                current_url, retry_headers
                            )
                    except (httpx.TimeoutException, httpx.TransportError):
                        if transient_attempt < 2:
                            await asyncio.sleep(0.4 * (transient_attempt + 1))
                            continue
                        raise
                    if status in {429, 502, 503, 504} and transient_attempt < 2:
                        await asyncio.sleep(0.5 * (transient_attempt + 1))
                        continue
                    break
                if status in {301, 302, 303, 307, 308}:
                    if not location:
                        raise MediaDownloadError("Redirect missing Location header.")
                    current_url, addresses = await _validate_url(urljoin(current_url, location))
                    continue
                if status >= 400:
                    raise MediaDownloadError(f"HTTP {status} downloading media.")
                if content_type and not content_type.startswith("image/"):
                    raise MediaDownloadError(f"Unexpected content-type: {content_type}")
                final_bytes = payload
                break
            else:
                raise MediaDownloadError("Too many redirects while downloading media.")
            if not final_bytes:
                raise MediaDownloadError("Downloaded empty media payload.")
            return final_bytes

        async def _download_with_slot() -> bytes:
            # Hold a bounded download slot for the entire lookup+request chain,
            # including DNS resolution, so stalled lookups cannot accumulate.
            async with _MEDIA_DOWNLOAD_SEMAPHORE:
                return await _download_chain()

        try:
            # One overall deadline covers both waiting for a download slot and
            # the request chain, so queued calls cannot exceed the bound.
            raw_bytes = await asyncio.wait_for(
                _download_with_slot(), timeout=_MAX_MEDIA_REQUEST_SECONDS
            )
        except asyncio.TimeoutError as exc:
            raise MediaDownloadError("Media download timed out.") from exc
        except httpx.HTTPError as exc:
            raise MediaDownloadError(
                f"HTTP download error ({type(exc).__name__}): {exc}"
            ) from exc
        finally:
            pinned_backend.end_session(required=pin_required)
            if owns_client:
                await client.aclose()

        try:
            with Image.open(BytesIO(raw_bytes)) as img:
                img.verify()
            standardized = standardize_card_image(raw_bytes, rarity=rarity)
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            raise MediaDownloadError(f"Invalid image payload: {exc}") from exc

        raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        self._last_raw_sha256 = raw_sha256
        if expected_sha256:
            # The reviewed checksum describes the source bytes. A URL that now
            # serves different bytes must never be cached under the old key.
            if raw_sha256.lower() != expected_sha256.strip().lower():
                raise MediaDownloadError(
                    "Artwork bytes do not match the reviewed checksum "
                    f"(expected {expected_sha256[:12]}..., got {raw_sha256[:12]}...)."
                )

        digest = hashlib.sha256(standardized).hexdigest()
        return standardized, digest

    async def upload_character_media_detailed(
        self,
        bot: Bot,
        entry: CharacterEntry,
        *,
        channel_id: int | str,
        bot_username: str = "",
        force: bool = False,
        client: httpx.AsyncClient | None = None,
        resolve_dns: bool = True,
        entry_loader: Callable[[str], CharacterEntry | None] | None = None,
    ) -> tuple[str | None, str | None]:
        raw_ref = entry.image.url_or_ref.strip()
        if not raw_ref:
            return None, "missing source URL"
        cache_key = CharacterMediaResolver._cache_key(entry, raw_ref)
        lock_key = f"{entry.character_id}:{channel_id}"
        lock = _SHARED_UPLOAD_LOCKS.setdefault(lock_key, asyncio.Lock())
        async with lock:
            import uuid as _uuid

            lock_owner = _uuid.uuid4().hex
            acquired_store_lock = False
            if self._store is not None and hasattr(self._store, "acquire_media_upload_lock"):
                for _attempt in range(3):
                    acquired_store_lock = self._store.acquire_media_upload_lock(
                        lock_key, lock_owner, ttl_seconds=60.0
                    )
                    if acquired_store_lock:
                        break
                    await asyncio.sleep(0.25)
                if not acquired_store_lock:
                    return None, "upload already in progress"
            try:
                return await self._upload_character_media_detailed_locked(
                    bot,
                    entry,
                    raw_ref=raw_ref,
                    cache_key=cache_key,
                    channel_id=channel_id,
                    bot_username=bot_username,
                    force=force,
                    client=client,
                    resolve_dns=resolve_dns,
                    entry_loader=entry_loader,
                )
            finally:
                if acquired_store_lock and hasattr(self._store, "release_media_upload_lock"):
                    self._store.release_media_upload_lock(lock_key, lock_owner)

    async def _upload_character_media_detailed_locked(
        self,
        bot: Bot,
        entry: CharacterEntry,
        *,
        raw_ref: str,
        cache_key: str,
        channel_id: int | str,
        bot_username: str = "",
        force: bool = False,
        client: httpx.AsyncClient | None = None,
        resolve_dns: bool = True,
        entry_loader: Callable[[str], CharacterEntry | None] | None = None,
    ) -> tuple[str | None, str | None]:
        existing_asset = (
            self._store.get_media_asset_by_character(entry.character_id)
            if self._store is not None
            else None
        )

        def _artwork_revision_state() -> str:
            """Classify the catalogue relative to ``entry``."""
            if entry_loader is None:
                return "unknown"
            try:
                latest = entry_loader(entry.character_id)
            except Exception:
                # Unknown: never discard a working upload on a read error.
                return "unknown"
            if latest is None or _artwork_revision_changed(entry, latest):
                return "superseded"
            return "current"

        if not force and self._store is not None:
            existing = _cached_file_id_for_entry(
                self._store, entry, cache_key, raw_ref, require_channel_post=bool(channel_id)
            )
            if existing:
                return existing, None

        caption = (
            f"Kayi Arena Media | {entry.name} ({entry.character_id})\n"
            f"Universe: {entry.universe_id} | Rarity: {entry.rarity}"
        )
        file_obj: Any = None
        digest = entry.image.checksum or ""
        if not raw_ref.startswith(("http://", "https://")) and ":" not in raw_ref:
            if not channel_id:
                if self._store is not None:
                    self._store.upsert_media_asset(
                        media_key=cache_key,
                        character_id=entry.character_id,
                        universe_id=entry.universe_id,
                        source_url=raw_ref,
                        telegram_file_id=raw_ref,
                        channel_id=str(channel_id),
                        bot_username=bot_username,
                        source_checksum=entry.image.checksum or "",
                        verification_status=entry.image.status.value,
                        upload_status="uploaded",
                        attribution=entry.image.source_ref,
                        last_error="",
                    )
                return raw_ref, None
            file_obj = raw_ref
        try:
            if file_obj is None:
                jpg_bytes, digest = await self.download_and_prepare(
                    raw_ref,
                    rarity=entry.rarity,
                    client=client,
                    resolve_dns=resolve_dns,
                    expected_sha256=entry.image.checksum or None,
                )
                file_obj = BufferedInputFile(jpg_bytes, filename=f"{entry.character_id}.jpg")
        except UnsafeMediaURLError as exc:
            err_msg = str(exc)
            if _artwork_revision_state() == "superseded":
                return None, "artwork changed during upload"
            logger.warning("Media URL rejected for %s: %s", entry.character_id, err_msg)
            status = self._record_sync_failure(
                entry,
                raw_ref,
                channel_id=channel_id,
                bot_username=bot_username,
                reason=err_msg,
                entry_loader=entry_loader,
            )
            if status == "unavailable":
                err_msg += UNRECORDED_FAILURE_SUFFIX
            return None, err_msg
        except MediaDownloadError as exc:
            err_msg = str(exc)
            if "HTTP 403" in err_msg and not entry.image.checksum:
                # Datacenter IP blocked by CDN: let Telegram fetch the
                # SSRF-validated URL directly. Only when no reviewed checksum
                # exists, because a Telegram-side fetch cannot be hash-verified.
                try:
                    file_obj = validate_media_url(raw_ref, resolve_dns=resolve_dns)
                    logger.info(
                        "HTTP 403 downloading %s locally; falling back to Telegram URL fetch",
                        entry.character_id,
                    )
                except (UnsafeMediaURLError, MediaDownloadError) as val_exc:
                    err_msg = str(val_exc)
                    logger.warning("Fallback URL validation failed for %s: %s", entry.character_id, err_msg)
            if file_obj is None:
                if _artwork_revision_state() == "superseded":
                    return None, "artwork changed during upload"
                logger.warning("Media download failed for %s: %s", entry.character_id, err_msg)
                status = self._record_sync_failure(
                    entry,
                    raw_ref,
                    channel_id=channel_id,
                    bot_username=bot_username,
                    reason=err_msg,
                    entry_loader=entry_loader,
                )
                if status == "unavailable":
                    err_msg += UNRECORDED_FAILURE_SUFFIX
                return None, err_msg

        if entry_loader is not None:
            try:
                latest = entry_loader(entry.character_id)
            except Exception as exc:
                reason = f"character reload failed ({type(exc).__name__})"
                status = self._record_sync_failure(
                    entry,
                    raw_ref,
                    channel_id=channel_id,
                    bot_username=bot_username,
                    reason=reason,
                )
                if status == "unavailable":
                    reason += UNRECORDED_FAILURE_SUFFIX
                return None, reason
            if _artwork_revision_changed(entry, latest):
                return None, "artwork changed during upload"

        msg = None
        last_err = "Telegram upload failed"
        for attempt in range(2):
            if entry_loader is not None:
                # The artwork may have been replaced during a rate-limit wait.
                # Never send old bytes because the catalogue could not be read.
                try:
                    latest = entry_loader(entry.character_id)
                except Exception as exc:
                    reason = f"character reload failed ({type(exc).__name__})"
                    status = self._record_sync_failure(
                        entry,
                        raw_ref,
                        channel_id=channel_id,
                        bot_username=bot_username,
                        reason=reason,
                    )
                    if status == "unavailable":
                        reason += UNRECORDED_FAILURE_SUFFIX
                    return None, reason
                if _artwork_revision_changed(entry, latest):
                    return None, "artwork changed during upload"
            try:
                msg = await bot.send_photo(chat_id=channel_id, photo=file_obj, caption=caption)
                break
            except TelegramRetryAfter as exc:
                last_err = f"TelegramRetryAfter ({exc.retry_after}s)"
                if attempt == 0:
                    await asyncio.sleep(min(float(exc.retry_after) + 0.5, 30.0))
                    continue
                logger.warning("TelegramRetryAfter exhausted for %s", entry.character_id)
            except (TelegramAPIError, TelegramBadRequest, TelegramNetworkError, OSError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                logger.warning("Media channel upload failed for %s: %s", entry.character_id, last_err)
                break

        if msg is not None and entry_loader is not None:
            latest = None
            reload_failed = True
            for _ in range(2):
                try:
                    latest = entry_loader(entry.character_id)
                    reload_failed = False
                    break
                except Exception:
                    reload_failed = True
            if reload_failed:
                # Both reads failed: the uploaded bytes may already be stale.
                # Remove the unconfirmed message so a later upload cannot create
                # a duplicate channel upload.
                removed = False
                if hasattr(bot, "delete_message"):
                    try:
                        await bot.delete_message(
                            chat_id=channel_id, message_id=int(msg.message_id)
                        )
                        removed = True
                    except Exception as exc:
                        logger.warning(
                            "Could not delete unconfirmed upload for %s: %s",
                            entry.character_id,
                            type(exc).__name__,
                        )
                reason = (
                    "artwork revision unconfirmed; uploaded message removed"
                    if removed
                    else "artwork revision unconfirmed; uploaded message retained"
                )
                if not removed:
                    # Keep the orphaned message id on the failure record so a
                    # later job can clean it up; never mark it uploaded.
                    status = self._record_sync_failure(
                        entry,
                        raw_ref,
                        channel_id=channel_id,
                        bot_username=bot_username,
                        reason=reason,
                        channel_message_id=int(msg.message_id),
                        entry_loader=entry_loader,
                    )
                else:
                    status = self._record_sync_failure(
                        entry,
                        raw_ref,
                        channel_id=channel_id,
                        bot_username=bot_username,
                        reason=reason,
                        entry_loader=entry_loader,
                    )
                if status != "failed":
                    reason += UNRECORDED_FAILURE_SUFFIX
                logger.warning(
                    "Could not confirm %s after upload: %s",
                    entry.character_id,
                    reason,
                )
                return None, reason
            elif _artwork_revision_changed(entry, latest):
                # The artwork was replaced while Telegram was uploading. Remove
                # the superseded channel message and do not record its asset.
                if hasattr(bot, "delete_message"):
                    try:
                        await bot.delete_message(
                            chat_id=channel_id, message_id=int(msg.message_id)
                        )
                    except Exception as exc:
                        logger.debug(
                            "Could not delete superseded upload for %s: %s",
                            entry.character_id,
                            type(exc).__name__,
                        )
                return None, "artwork changed during upload"

        if msg is None or not getattr(msg, "photo", None):
            if entry_loader is not None and _artwork_revision_state() == "superseded":
                # The catalogue replaced this revision while send_photo waited;
                # this is a superseded attempt, not a retryable failure.
                return None, "artwork changed during upload"
            # Route this through the shared failure recorder: a store write can
            # fail without aborting the batch, a matching working upload is
            # retained, and an unrecorded write is reported as such.
            status = self._record_sync_failure(
                entry,
                raw_ref,
                channel_id=channel_id,
                bot_username=bot_username,
                reason=last_err,
                entry_loader=entry_loader,
            )
            if status == "unavailable":
                last_err += UNRECORDED_FAILURE_SUFFIX
            elif status in {"preserved", "superseded"}:
                logger.warning(
                    "Keeping existing upload for %s after send failure: %s",
                    entry.character_id,
                    last_err,
                )
            return None, last_err

        best_photo = msg.photo[-1]
        file_id = str(best_photo.file_id)
        file_unique_id = str(getattr(best_photo, "file_unique_id", "") or "")
        new_msg_id = int(msg.message_id)
        old_msg_id = (
            existing_asset.get("channel_message_id")
            if existing_asset
            else None
        )
        old_ch_id = existing_asset.get("channel_id") if existing_asset else None
        # Delete a retained or duplicate message before replacing the row. If
        # deletion fails, keep the current upload id so the working upload is
        # never lost; record the old id for a later cleanup attempt.
        message_id_to_store = new_msg_id
        pending_delete_msg_id: int | None = None
        if (
            old_msg_id is not None
            and int(old_msg_id) != new_msg_id
            and str(old_ch_id or channel_id) == str(channel_id)
            and hasattr(bot, "delete_message")
        ):
            try:
                await bot.delete_message(chat_id=channel_id, message_id=int(old_msg_id))
                self._last_deleted_duplicate = True
            except Exception as exc:
                pending_delete_msg_id = int(old_msg_id)
                logger.debug(
                    "Could not delete duplicate media message %s: %s",
                    old_msg_id,
                    type(exc).__name__,
                )
        last_error = ""
        if pending_delete_msg_id is not None:
            last_error = f"pending_delete_channel_message_id:{pending_delete_msg_id}"
        if self._store is not None:
            self._store.upsert_media_asset(
                media_key=cache_key,
                character_id=entry.character_id,
                universe_id=entry.universe_id,
                source_url=raw_ref,
                telegram_file_id=file_id,
                telegram_file_unique_id=file_unique_id,
                channel_id=str(channel_id),
                channel_message_id=message_id_to_store,
                bot_username=bot_username,
                image_hash=digest,
                source_checksum=entry.image.checksum or "",
                verification_status=entry.image.status.value,
                upload_status="uploaded",
                attribution=entry.image.source_ref,
                last_error=last_error,
            )
            if hasattr(self._store, "record_media_channel_post"):
                self._store.record_media_channel_post(
                    character_id=entry.character_id,
                    universe_id=entry.universe_id,
                    media_key=cache_key,
                    channel_id=str(channel_id),
                    message_id=message_id_to_store,
                    telegram_file_id=file_id,
                    status="active",
                )
                superseded = self._store.mark_channel_post_superseded(
                    character_id=entry.character_id,
                    keep_message_id=message_id_to_store,
                    channel_id=str(channel_id),
                    reason="replaced",
                )
                for old_post in superseded:
                    old_pid = int(old_post["message_id"])
                    if old_pid == old_msg_id and pending_delete_msg_id is None:
                        self._store.mark_channel_post_deleted(str(channel_id), old_pid)
                    elif old_pid == pending_delete_msg_id:
                        self._store.record_channel_post_delete_failure(
                            str(channel_id), old_pid, "delete_failed"
                        )
        return file_id, None

    async def upload_character_media(
        self,
        bot: Bot,
        entry: CharacterEntry,
        *,
        channel_id: int | str,
        bot_username: str = "",
        force: bool = False,
        client: httpx.AsyncClient | None = None,
        resolve_dns: bool = True,
    ) -> str | None:
        file_id, _ = await self.upload_character_media_detailed(
            bot,
            entry,
            channel_id=channel_id,
            bot_username=bot_username,
            force=force,
            client=client,
            resolve_dns=resolve_dns,
        )
        return file_id

    async def _cleanup_pending_delete(
        self,
        bot: Bot,
        asset: dict[str, Any] | None,
        channel_id: int | str,
    ) -> None:
        if not asset or self._store is None or not hasattr(bot, "delete_message"):
            return
        last_error = str(asset.get("last_error") or "")
        marker = "pending_delete_channel_message_id:"
        if not last_error.startswith(marker):
            return
        raw_id = last_error[len(marker):].strip()
        if not raw_id.isdigit():
            return
        msg_id = int(raw_id)
        asset_channel = str(asset.get("channel_id") or channel_id)
        try:
            await bot.delete_message(chat_id=asset_channel, message_id=msg_id)
        except Exception:
            return
        # Clear the marker but keep the working upload intact.
        try:
            self._store.upsert_media_asset(
                media_key=str(asset.get("media_key") or ""),
                character_id=str(asset.get("character_id") or ""),
                universe_id=str(asset.get("universe_id") or ""),
                source_url=str(asset.get("source_url") or ""),
                telegram_file_id=str(asset.get("telegram_file_id") or ""),
                telegram_file_unique_id=str(asset.get("telegram_file_unique_id") or ""),
                channel_id=asset_channel,
                channel_message_id=asset.get("channel_message_id"),
                bot_username=str(asset.get("bot_username") or ""),
                image_hash=str(asset.get("image_hash") or ""),
                source_checksum=str(asset.get("source_checksum") or ""),
                verification_status=str(asset.get("verification_status") or "verified"),
                upload_status=str(asset.get("upload_status") or "uploaded"),
                attribution=str(asset.get("attribution") or ""),
                last_error="",
            )
        except Exception:
            logger.debug(
                "Could not clear pending-delete marker for %s",
                asset.get("character_id"),
                exc_info=True,
            )

    def _record_sync_failure(
        self,
        entry: CharacterEntry,
        raw_ref: str,
        *,
        channel_id: int | str,
        bot_username: str,
        reason: str,
        channel_message_id: int | None = None,
        entry_loader: Callable[[str], CharacterEntry | None] | None = None,
    ) -> str:
        """Persist a failed attempt so a scoped Retry Failed can select it.

        The catalogue is the authority for whether the failed artwork or a
        stored upload is current. When ``entry_loader`` is available it is
        consulted; an attempt for a superseded revision is not recorded.

        Returns ``"failed"`` when a retryable failure row was written,
        ``"preserved"`` when a matching working upload was kept,
        ``"superseded"`` when a different working upload was kept, and
        ``"unavailable"`` when nothing could be persisted.
        """
        if self._store is None or not raw_ref:
            return "unavailable"
        authoritative = entry
        catalogue_unknown = entry_loader is None
        if entry_loader is not None:
            try:
                loaded = entry_loader(entry.character_id)
            except Exception:
                loaded = None
            if loaded is not None:
                authoritative = loaded
                catalogue_unknown = False
            else:
                catalogue_unknown = True
        try:
            existing = self._store.get_media_asset_by_character(entry.character_id)
            current_ref = authoritative.image.url_or_ref.strip() or raw_ref
            if not catalogue_unknown and current_ref != raw_ref:
                # The catalogue moved to a different candidate while this
                # attempt was in flight; the failure describes stale artwork.
                return "superseded"
            cache_key = CharacterMediaResolver._cache_key(authoritative, current_ref)
            if (
                existing
                and existing.get("upload_status") == "uploaded"
                and existing.get("telegram_file_id")
                and str(existing.get("source_url") or "").strip() == current_ref
                and str(existing.get("media_key") or "") == cache_key
                and CharacterMediaResolver._asset_matches_reviewed_checksum(
                    authoritative, existing
                )
            ):
                # Never replace a working upload for this exact artwork with a
                # blank failed record; the failure is still visible in the sync
                # result and logs.
                logger.warning(
                    "Keeping existing upload for %s after sync failure: %s",
                    entry.character_id,
                    reason,
                )
                return "preserved"
            if channel_message_id is None and existing:
                # A retained message id from an earlier failed upload must
                # survive this write so a later successful retry can delete it.
                # Only inherit when the message belongs to the same channel;
                # otherwise cleanup could target an unrelated message id.
                existing_ch = str(existing.get("channel_id") or "")
                if not existing_ch or existing_ch == str(channel_id):
                    channel_message_id = existing.get("channel_message_id")
            existing_checksum = str((existing or {}).get("source_checksum") or "")
            if (
                catalogue_unknown
                and existing
                and existing.get("upload_status") == "uploaded"
                and existing.get("telegram_file_id")
                and existing_checksum
                and existing_checksum != (authoritative.image.checksum or "")
            ):
                # Without a readable catalogue revision we cannot prove the
                # stored upload is stale. Keep it rather than hiding a working
                # artwork behind a failed row.
                logger.warning(
                    "Keeping unverified artwork upload for %s after sync failure: %s",
                    entry.character_id,
                    reason,
                )
                return "superseded"
            self._store.upsert_media_asset(
                media_key=cache_key,
                character_id=authoritative.character_id,
                universe_id=authoritative.universe_id,
                source_url=current_ref,
                telegram_file_id="",
                channel_id=str(channel_id),
                channel_message_id=channel_message_id,
                bot_username=bot_username,
                source_checksum=authoritative.image.checksum or "",
                verification_status=authoritative.image.status.value,
                upload_status="failed",
                attribution=authoritative.image.source_ref,
                last_error=reason,
            )
            if not catalogue_unknown:
                # A known-current failure must be the visible character asset,
                # not hidden behind a stale uploaded row for different artwork.
                conn = getattr(self._store, "_conn", None)
                if conn is not None:
                    try:
                        conn.execute(
                            "DELETE FROM media_assets WHERE character_id = ? AND media_key != ?",
                            (authoritative.character_id, cache_key),
                        )
                        conn.commit()
                    except Exception:
                        logger.debug(
                            "Could not demote stale media rows for %s",
                            authoritative.character_id,
                            exc_info=True,
                        )
                else:
                    db = getattr(self._store, "_db", None)
                    if db is not None and hasattr(db, "__getitem__"):
                        try:
                            db["media_assets"].delete_many(
                                {
                                    "character_id": authoritative.character_id,
                                    "media_key": {"$ne": cache_key},
                                }
                            )
                        except Exception:
                            logger.debug(
                                "Could not demote stale media rows for %s",
                                authoritative.character_id,
                                exc_info=True,
                            )
            return "failed"
        except Exception as exc:
            logger.warning(
                "Could not record media sync failure for %s: %s: %s",
                entry.character_id,
                type(exc).__name__,
                exc,
            )
            return "unavailable"

    async def sync_universe_media(
        self,
        bot: Bot,
        entries: Sequence[CharacterEntry],
        *,
        channel_id: int | str,
        bot_username: str = "",
        force: bool = False,
        only_failed: bool = False,
        delay_seconds: float = 0.25,
        resolve_dns: bool = True,
        entry_loader: Callable[[str], CharacterEntry | None] | None = None,
    ) -> MediaSyncResult:
        result = MediaSyncResult(total=len(entries))

        # Preflight check on media channel accessibility
        if hasattr(bot, "get_chat"):
            try:
                await bot.get_chat(channel_id)
            except Exception as exc:
                reason = f"Media channel inaccessible ({type(exc).__name__}): {exc}"
                result.failed = len(entries)
                result.preflight_failed = True
                result.errors.append(reason)
                result.error_counts[reason[:80]] = len(entries)
                return result

        async with _build_media_http_client() as client:
            for entry in entries:
                raw_ref = entry.image.url_or_ref.strip()
                if only_failed and self._store is not None:
                    # Decide retry membership before touching the catalogue, so
                    # a transient read failure on a healthy cached character is
                    # not turned into a new failed upload.
                    current_asset = self._store.get_media_asset_by_character(
                        entry.character_id
                    )
                    if not current_asset or current_asset.get("upload_status") != "failed":
                        result.skipped += 1
                        continue
                if entry_loader is not None:
                    # An admin may replace artwork while this batch awaits the
                    # network; never upload the superseded URL.
                    try:
                        refreshed = entry_loader(entry.character_id)
                    except Exception as exc:
                        reason = f"character reload failed ({type(exc).__name__})"
                        status = self._record_sync_failure(
                            entry,
                            raw_ref,
                            channel_id=channel_id,
                            bot_username=bot_username,
                            reason=reason,
                        )
                        if status == "failed":
                            result.failed += 1
                            result.errors.append(f"{entry.character_id}: {reason}")
                            result.error_counts[reason] = (
                                result.error_counts.get(reason, 0) + 1
                            )
                        elif status == "preserved":
                            result.skipped += 1
                        else:
                            # Nothing could be persisted, so Retry Failed would
                            # skip this character; Upload Missing can find it.
                            result.unrecorded += 1
                            result.errors.append(f"{entry.character_id}: {reason}")
                            result.error_counts[reason] = (
                                result.error_counts.get(reason, 0) + 1
                            )
                        continue
                    if refreshed is None:
                        # The character disappeared from the catalogue; the
                        # batch selection is stale, so a retry row would never
                        # be selectable again.
                        result.artwork_changed += 1
                        continue
                    if _artwork_revision_changed(entry, refreshed):
                        result.artwork_changed += 1
                        continue
                    entry = refreshed
                    raw_ref = entry.image.url_or_ref.strip()
                if not raw_ref:
                    result.failed += 1
                    reason = "missing source URL"
                    result.errors.append(f"{entry.character_id}: {reason}")
                    result.error_counts[reason] = result.error_counts.get(reason, 0) + 1
                    continue

                cache_key = CharacterMediaResolver._cache_key(entry, raw_ref)
                existing_asset = (
                    self._store.get_media_asset_by_character(entry.character_id)
                    if self._store is not None
                    else None
                )
                if not force and self._store is not None:
                    if _cached_file_id_for_entry(
                        self._store, entry, cache_key, raw_ref
                    ):
                        await self._cleanup_pending_delete(bot, existing_asset, channel_id)
                        result.skipped += 1
                        continue

                if only_failed and self._store is not None:
                    if not existing_asset or existing_asset.get("upload_status") != "failed":
                        result.skipped += 1
                        continue

                self._last_deleted_duplicate = False
                file_id, err_reason = await self.upload_character_media_detailed(
                    bot,
                    entry,
                    channel_id=channel_id,
                    bot_username=bot_username,
                    force=force,
                    client=client,
                    resolve_dns=resolve_dns,
                    entry_loader=entry_loader,
                )
                if getattr(self, "_last_deleted_duplicate", False):
                    result.deleted_duplicates += 1
                if file_id:
                    result.uploaded += 1
                elif err_reason == "artwork changed during upload":
                    # The administrator replaced the artwork mid-flight; this is
                    # not an upload failure, just a superseded attempt.
                    result.artwork_changed += 1
                    continue
                elif err_reason and err_reason.endswith(UNRECORDED_FAILURE_SUFFIX):
                    # Nothing was persisted, so Retry Failed cannot select the
                    # character; Upload Missing remains the recovery action.
                    clean_reason = err_reason[: -len(UNRECORDED_FAILURE_SUFFIX)]
                    result.unrecorded += 1
                    result.errors.append(f"{entry.character_id}: {clean_reason}")
                    bucket = clean_reason.split("\n")[0][:70]
                    result.error_counts[bucket] = result.error_counts.get(bucket, 0) + 1
                    continue
                else:
                    # A reload failure can preserve an already-uploaded asset;
                    # Retry Failed would skip that character, so it is not a
                    # retryable failure.
                    current_asset = (
                        self._store.get_media_asset_by_character(entry.character_id)
                        if self._store is not None
                        else None
                    )
                    current_key = CharacterMediaResolver._cache_key(entry, raw_ref)
                    preserved_upload = bool(
                        current_asset
                        and current_asset.get("upload_status") == "uploaded"
                        and current_asset.get("telegram_file_id")
                        and str(current_asset.get("source_url") or "").strip() == raw_ref
                        and str(current_asset.get("media_key") or "") == current_key
                        and CharacterMediaResolver._asset_matches_reviewed_checksum(
                            entry, current_asset
                        )
                    )
                    if preserved_upload:
                        # The existing upload is still valid; nothing to retry.
                        result.skipped += 1
                        continue
                    current_checksum = (
                        str(current_asset.get("source_checksum") or "")
                        if current_asset
                        else ""
                    )
                    superseded_upload = bool(
                        current_asset
                        and current_asset.get("upload_status") == "uploaded"
                        and current_asset.get("telegram_file_id")
                        and current_checksum
                        and current_checksum != (entry.image.checksum or "")
                    )
                    if superseded_upload:
                        # The failure was not recorded because a different
                        # working artwork was kept for this character.
                        result.skipped += 1
                        continue
                    result.failed += 1
                    msg = err_reason or "upload failed"
                    result.errors.append(f"{entry.character_id}: {msg}")
                    bucket = msg.split("\n")[0][:70]
                    result.error_counts[bucket] = result.error_counts.get(bucket, 0) + 1
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
        return result


@dataclass(frozen=True, slots=True)
class ArtworkResolutionResult:
    """Result of resolving character artwork for Character Browser or media delivery."""

    status: str  # "cached_file_id" | "uploaded_file_id" | "direct_photo" | "url_fallback" | "unavailable"
    media_ref: str | BufferedInputFile | None
    is_cached: bool = False
    error: str = ""


def inspect_artwork_bytes(raw_bytes: bytes) -> dict[str, Any]:
    """Technically validate image bytes (format, dimensions, sha256) without claiming visual identity."""
    if not raw_bytes:
        return {"valid": False, "error": "empty_bytes"}
    sha = hashlib.sha256(raw_bytes).hexdigest()
    try:
        with Image.open(BytesIO(raw_bytes)) as im:
            im.verify()
        with Image.open(BytesIO(raw_bytes)) as im2:
            fmt = (im2.format or "").upper()
            width, height = im2.size
        if width <= 0 or height <= 0:
            return {"valid": False, "sha256": sha, "error": "invalid_dimensions"}
        return {
            "valid": True,
            "format": fmt,
            "width": width,
            "height": height,
            "sha256": sha,
            "size_bytes": len(raw_bytes),
        }
    except Exception as exc:
        return {"valid": False, "sha256": sha, "error": type(exc).__name__}


class CharacterMediaResolver:
    """Resolves character artwork via persistent Telegram file_id cache, media channel, or SSRF-safe fallback."""

    def __init__(
        self,
        store: SqliteMatchStore | Any | None = None,
        *,
        max_memory_cache: int = 512,
        max_concurrent_downloads: int = 4,
    ) -> None:
        self._store = store
        self._pipeline = MediaPipeline(store)
        self._max_memory_cache = max(16, int(max_memory_cache))
        self._memory_cache: OrderedDict[str, str] = OrderedDict()
        self._browser_semaphore = asyncio.Semaphore(max(1, int(max_concurrent_downloads)))

    def _mem_get(self, cache_key: str) -> str | None:
        val = self._memory_cache.get(cache_key)
        if val is not None:
            self._memory_cache.move_to_end(cache_key)
        return val

    def _mem_put(self, cache_key: str, file_id: str) -> None:
        self._memory_cache[cache_key] = file_id
        self._memory_cache.move_to_end(cache_key)
        while len(self._memory_cache) > self._max_memory_cache:
            self._memory_cache.popitem(last=False)

    def invalidate_character_cache(self, entry: CharacterEntry | None) -> None:
        """Evict cached Telegram file_id entries for a character (e.g. on dataset/artwork change or invalid file_id)."""
        if entry is None:
            return
        prefix = f"{entry.character_id}:"
        for k in [key for key in self._memory_cache if key.startswith(prefix)]:
            self._memory_cache.pop(k, None)
        raw_ref = entry.image.url_or_ref.strip()
        if raw_ref and self._store is not None:
            cache_key = self._cache_key(entry, raw_ref)
            if hasattr(self._store, "set_media_cache"):
                self._store.set_media_cache(cache_key, "")
            if hasattr(self._store, "upsert_media_asset"):
                self._store.upsert_media_asset(
                    media_key=cache_key,
                    character_id=entry.character_id,
                    universe_id=entry.universe_id,
                    source_url=raw_ref,
                    telegram_file_id="",
                    verification_status=entry.image.status.value,
                    upload_status="invalidated",
                    attribution=entry.image.source_ref,
                    last_error="invalidated_file_id",
                )

    def resolve_media_ref(self, entry: CharacterEntry | None) -> str | None:
        if entry is None:
            return None
        raw_ref = entry.image.url_or_ref.strip()
        if not raw_ref:
            return None
        cache_key = self._cache_key(entry, raw_ref)
        mem = self._mem_get(cache_key)
        if mem:
            return mem
        if self._store is not None:
            cached = _cached_file_id_for_entry(
                self._store, entry, cache_key, raw_ref
            )
            if cached:
                self._mem_put(cache_key, cached)
                return cached
        if raw_ref.startswith(("http://", "https://")):
            if entry.image.checksum:
                # Without a verified cache entry, a raw URL would let the CDN
                # serve different bytes than the reviewed checksum describes.
                return None
            try:
                return validate_media_url(raw_ref, resolve_dns=False)
            except UnsafeMediaURLError:
                return None
        if ":" not in raw_ref:
            return raw_ref
        return None

    async def resolve_browser_artwork_async(
        self,
        bot: Bot,
        entry: CharacterEntry | None,
        *,
        channel_id: int | str = 0,
        bot_username: str = "",
        timeout: float = 5.0,
        resolve_dns: bool = True,
    ) -> ArtworkResolutionResult:
        """Resolve artwork for Character Browser with bounded concurrency, timeout, and truthful fallback."""
        if entry is None:
            return ArtworkResolutionResult(status="unavailable", media_ref=None, error="missing_entry")
        raw_ref = entry.image.url_or_ref.strip()
        if not raw_ref:
            return ArtworkResolutionResult(status="unavailable", media_ref=None, error="missing_artwork_ref")

        cache_key = self._cache_key(entry, raw_ref)
        mem = self._mem_get(cache_key)
        if mem:
            return ArtworkResolutionResult(status="cached_file_id", media_ref=mem, is_cached=True)

        if self._store is not None:
            cached = _cached_file_id_for_entry(
                self._store, entry, cache_key, raw_ref
            )
            if cached:
                self._mem_put(cache_key, cached)
                return ArtworkResolutionResult(
                    status="cached_file_id", media_ref=cached, is_cached=True
                )

        async def _guarded_resolve() -> str | BufferedInputFile | None:
            async with self._browser_semaphore:
                return await self.resolve_card_photo_async(
                    bot,
                    entry,
                    channel_id=channel_id,
                    bot_username=bot_username,
                    resolve_dns=resolve_dns,
                    allow_channel_upload=False,
                )

        try:
            resolved = await asyncio.wait_for(_guarded_resolve(), timeout=timeout)
        except asyncio.TimeoutError:
            return ArtworkResolutionResult(
                status="unavailable",
                media_ref=None,
                error="artwork_resolution_timeout",
            )
        except Exception as exc:
            return ArtworkResolutionResult(
                status="unavailable",
                media_ref=None,
                error=type(exc).__name__,
            )

        if resolved is None:
            return ArtworkResolutionResult(status="unavailable", media_ref=None, error="unresolvable_media")
        if isinstance(resolved, BufferedInputFile):
            return ArtworkResolutionResult(status="direct_photo", media_ref=resolved, is_cached=False)
        if isinstance(resolved, str) and resolved.startswith(("http://", "https://")):
            return ArtworkResolutionResult(status="url_fallback", media_ref=resolved, is_cached=False)
        return ArtworkResolutionResult(status="uploaded_file_id", media_ref=resolved, is_cached=False)

    async def resolve_card_photo_async(
        self,
        bot: Bot,
        entry: CharacterEntry | None,
        *,
        channel_id: int | str = 0,
        bot_username: str = "",
        resolve_dns: bool = True,
        allow_channel_upload: bool = False,
    ) -> str | BufferedInputFile | None:
        """Resolve a character card photo with fallback order:
        1. Cached Telegram file_id
        2. Download + standardize + upload to MEDIA_CHANNEL_ID (if configured)
        3. Download + standardize to BufferedInputFile (direct upload fallback)
        4. SSRF-validated URL or None
        """
        if entry is None:
            return None
        raw_ref = entry.image.url_or_ref.strip()
        if not raw_ref:
            return None

        cache_key = self._cache_key(entry, raw_ref)
        mem = self._mem_get(cache_key)
        if mem:
            return mem
        if self._store is not None:
            cached = _cached_file_id_for_entry(
                self._store, entry, cache_key, raw_ref
            )
            if cached:
                self._mem_put(cache_key, cached)
                return cached

        if not raw_ref.startswith(("http://", "https://")):
            return raw_ref if ":" not in raw_ref else None

        if channel_id and allow_channel_upload:
            uploaded_id = await self._pipeline.upload_character_media(
                bot,
                entry,
                channel_id=channel_id,
                bot_username=bot_username,
                resolve_dns=resolve_dns,
            )
            if uploaded_id:
                self._mem_put(cache_key, uploaded_id)
                return uploaded_id

        try:
            jpg_bytes, _ = await self._pipeline.download_and_prepare(
                raw_ref,
                rarity=entry.rarity,
                resolve_dns=resolve_dns,
                expected_sha256=entry.image.checksum or None,
            )
            return BufferedInputFile(jpg_bytes, filename=f"{entry.character_id}.jpg")
        except (UnsafeMediaURLError, MediaDownloadError) as exc:
            logger.warning("On-the-fly image prep failed for %s: %s", entry.character_id, exc)
            if entry.image.checksum:
                # A URL fetch cannot be checked against the reviewed digest, so
                # never let the CDN decide which bytes a card displays.
                return None
            try:
                return validate_media_url(raw_ref, resolve_dns=False)
            except UnsafeMediaURLError:
                return None

    def record_telegram_file_id(
        self,
        entry: CharacterEntry | None,
        telegram_file_id: str | None,
        *,
        source_checksum: str | None = None,
    ) -> None:
        """Cache a Telegram file id for the entry's artwork.

        ``source_checksum`` describes the bytes behind the file id. It defaults
        to unknown: a file id taken from a match message or an admin upload was
        never hashed against the reviewed artwork, so it must not be accepted as
        verified artwork. Pass the reviewed checksum explicitly only when the
        exact bytes were verified.
        """
        if entry is None or not telegram_file_id:
            return
        raw_ref = entry.image.url_or_ref.strip()
        if not raw_ref:
            return
        reviewed_checksum = entry.image.checksum or ""
        stored_checksum = source_checksum or ""
        cache_key = self._cache_key(entry, raw_ref)
        if stored_checksum == reviewed_checksum:
            self._mem_put(cache_key, telegram_file_id)
        if self._store is None:
            return
        if reviewed_checksum and not stored_checksum:
            # An unknown-origin file id (match card, admin upload) must not
            # replace the row that already records the reviewed bytes: doing so
            # would erase its checksum and make every later render re-upload.
            existing = self._store.get_media_asset_by_character(entry.character_id)
            if (
                existing
                and str(existing.get("source_checksum") or "").strip()
                == reviewed_checksum
            ):
                return
        self._store.upsert_media_asset(
            media_key=cache_key,
            character_id=entry.character_id,
            universe_id=entry.universe_id,
            source_url=raw_ref,
            telegram_file_id=telegram_file_id,
            source_checksum=stored_checksum,
            verification_status=entry.image.status.value,
            upload_status="uploaded",
            attribution=entry.image.source_ref,
            last_error="",
        )

    @staticmethod
    def _cache_key(entry: CharacterEntry, raw_ref: str) -> str:
        checksum = entry.image.checksum.strip()
        return f"{entry.character_id}:{checksum or raw_ref}"

    @staticmethod
    def _asset_matches_reviewed_checksum(entry: CharacterEntry, asset: Mapping[str, Any]) -> bool:
        """Whether a stored asset was created for the entry's reviewed bytes.

        Legacy rows written before source checksums were recorded carry an empty
        ``source_checksum`` and must not serve checksummed artwork.
        """
        expected = entry.image.checksum.strip()
        if not expected:
            return True
        return str(asset.get("source_checksum") or "").strip() == expected


@dataclass(frozen=True, slots=True)
class ArtworkReplacementResult:
    ok: bool
    message: str
    updated_entry: CharacterEntry | None = None
    uploaded_file_id: str | None = None


def _owner_artwork_fields(existing_artwork: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **dict(existing_artwork),
        "technical_validation_status": "verified",
        "owner_approved": True,
        "owner_replaced": True,
        "usage_rights_cleared": False,
    }


def _persist_owner_artwork_override(
    store: Any,
    character_id: str,
    url_or_ref: str,
    *,
    telegram_file_id: str = "",
    checksum: str = "",
    source_provenance: str = "",
    revision_ref: str = "",
) -> None:
    if store is None or not hasattr(store, "set_setting"):
        return
    import json as _json

    payload = {
        "character_id": character_id,
        "url_or_ref": url_or_ref,
        "telegram_file_id": telegram_file_id,
        "checksum": checksum,
        "source_provenance": source_provenance,
        "revision_ref": revision_ref,
    }
    store.set_setting(f"owner_art:{character_id}", _json.dumps(payload, sort_keys=True))
    if hasattr(store, "get_setting"):
        raw_idx = store.get_setting("owner_art_index", "[]")
        try:
            idx = list(_json.loads(raw_idx))
        except Exception:
            idx = []
        if character_id not in idx:
            idx.append(character_id)
            store.set_setting("owner_art_index", _json.dumps(idx))


def reconcile_owner_artwork_replacements(
    db: Any, store: Any, media_resolver: CharacterMediaResolver | None = None
) -> int:
    """Ensure intentional owner artwork replacements in store are not overwritten by dataset bootstrap."""
    if store is None or not hasattr(store, "get_setting"):
        return 0
    import json as _json
    from app.database import ImageMetadata, ImageValidationStatus

    raw_idx = store.get_setting("owner_art_index", "[]")
    try:
        idx = list(_json.loads(raw_idx))
    except Exception:
        return 0
    reconciled = 0
    for cid in idx:
        raw = store.get_setting(f"owner_art:{cid}", "")
        if not raw:
            continue
        try:
            data = _json.loads(raw)
        except Exception:
            continue
        ref = str(data.get("url_or_ref") or "").strip()
        tg_id = str(data.get("telegram_file_id") or "").strip()
        if not ref:
            continue
        try:
            entry = db.get_character_entry(cid)
        except Exception:
            continue
        if entry.image.url_or_ref != ref or entry.image.status is not ImageValidationStatus.VERIFIED:
            new_img = ImageMetadata(
                url_or_ref=ref,
                status=ImageValidationStatus.VERIFIED,
                source_ref=entry.image.source_ref,
                checksum="",
            )
            updated = db.update_image_metadata(
                cid, new_img, artwork=_owner_artwork_fields(entry.artwork)
            )
            if media_resolver is not None and tg_id:
                media_resolver.record_telegram_file_id(updated, tg_id, source_checksum="")
            reconciled += 1
    return reconciled


async def _cleanup_superseded_posts_for_character(
    bot: Any, store: Any, character_id: str, *, keep_message_id: int | None = None
) -> None:
    if store is None or not hasattr(store, "mark_channel_post_superseded"):
        return
    superseded = store.mark_channel_post_superseded(
        character_id=character_id, keep_message_id=keep_message_id, reason="replaced"
    )
    for post in superseded:
        ch_id = str(post.get("channel_id") or "")
        msg_id = post.get("message_id")
        if not ch_id or msg_id is None or not hasattr(bot, "delete_message"):
            continue
        try:
            await bot.delete_message(chat_id=ch_id, message_id=int(msg_id))
            store.mark_channel_post_deleted(ch_id, int(msg_id))
        except Exception as exc:
            store.record_channel_post_delete_failure(ch_id, int(msg_id), f"{type(exc).__name__}: {exc}")


async def replace_character_artwork(
    coordinator: Any,
    entry: CharacterEntry,
    *,
    actor_id: str,
    url_or_file_id: str = "",
    telegram_file_id: str = "",
    telegram_file_unique_id: str = "",
) -> ArtworkReplacementResult:
    """Shared artwork replacement flow for Admin UI and `/setart`."""
    lock = _SHARED_UPLOAD_LOCKS.setdefault(f"replace:{entry.character_id}", asyncio.Lock())
    async with lock:
        return await _replace_character_artwork_locked(
            coordinator,
            entry,
            actor_id=actor_id,
            url_or_file_id=url_or_file_id,
            telegram_file_id=telegram_file_id,
            telegram_file_unique_id=telegram_file_unique_id,
        )


async def _replace_character_artwork_locked(
    coordinator: Any,
    entry: CharacterEntry,
    *,
    actor_id: str,
    url_or_file_id: str = "",
    telegram_file_id: str = "",
    telegram_file_unique_id: str = "",
) -> ArtworkReplacementResult:
    """Serialized inner replacement implementation."""
    from dataclasses import replace as _replace
    from html import escape as _esc_html
    from app.database import ImageMetadata, ImageValidationStatus

    ref = (telegram_file_id or url_or_file_id).strip()
    if not ref:
        return ArtworkReplacementResult(ok=False, message="❌ Missing artwork URL or Telegram file_id.")

    is_url = ref.startswith(("http://", "https://"))
    if not telegram_file_id and not is_url:
        if ":" in ref or any(ch.isspace() for ch in ref):
            return ArtworkReplacementResult(
                ok=False,
                message="⚠️ Rejected invalid image URL or Telegram file_id.",
            )
        telegram_file_id = ref

    if telegram_file_id:
        new_img = ImageMetadata(
            url_or_ref=telegram_file_id,
            status=ImageValidationStatus.VERIFIED,
            source_ref=entry.image.source_ref,
            checksum="",
        )
        posted_file_id = telegram_file_id
        if coordinator.config.media_channel_id:
            candidate_entry = _replace(
                entry,
                image=new_img,
                artwork=_owner_artwork_fields(entry.artwork),
            )
            uploaded_id, upload_err = await coordinator.media_resolver._pipeline.upload_character_media_detailed(
                coordinator.bot,
                candidate_entry,
                channel_id=coordinator.config.media_channel_id,
                bot_username=coordinator.config.bot_username,
                force=True,
                entry_loader=None,
            )
            if not uploaded_id:
                return ArtworkReplacementResult(
                    ok=False,
                    message=(
                        f"❌ Artwork replacement failed for <b>{_esc_html(entry.name)}</b> "
                        f"(previous artwork preserved): {_esc_html(upload_err or 'channel upload failed')}"
                    ),
                )
            posted_file_id = uploaded_id

        if coordinator.store:
            coordinator.store.record_character_revision(
                entry.character_id,
                revision_kind="artwork",
                payload=entry.image.to_dict(),
                actor_id=actor_id,
            )
        coordinator.media_resolver.invalidate_character_cache(entry)
        coordinator.invalidate_character_cache(entry.character_id)
        updated_entry = coordinator.db.update_image_metadata(
            entry.character_id,
            new_img,
            artwork=_owner_artwork_fields(entry.artwork),
        )
        if not coordinator.config.media_channel_id:
            coordinator.media_resolver.record_telegram_file_id(
                updated_entry, posted_file_id, source_checksum=""
            )
            if coordinator.store:
                cache_key = coordinator.media_resolver._cache_key(updated_entry, telegram_file_id)
                coordinator.store.upsert_media_asset(
                    media_key=cache_key,
                    character_id=entry.character_id,
                    universe_id=entry.universe_id,
                    source_url=telegram_file_id,
                    telegram_file_id=telegram_file_id,
                    telegram_file_unique_id=telegram_file_unique_id,
                    channel_id="",
                    bot_username=coordinator.config.bot_username,
                    source_checksum="",
                    verification_status=updated_entry.image.status.value,
                    upload_status="uploaded",
                    attribution=updated_entry.image.source_ref,
                    last_error="",
                )
        else:
            cache_key = coordinator.media_resolver._cache_key(updated_entry, telegram_file_id)
            coordinator.media_resolver._mem_put(cache_key, posted_file_id)
            if coordinator.store:
                coordinator.store.save_media_cache(cache_key, posted_file_id)
        if coordinator.store:
            _persist_owner_artwork_override(
                coordinator.store, entry.character_id, telegram_file_id, telegram_file_id=posted_file_id
            )
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="replace_character_image_photo",
                target_type="character",
                target_id=entry.character_id,
                details={"file_id_prefix": posted_file_id[:16], "posted_to_channel": bool(coordinator.config.media_channel_id)},
            )
        return ArtworkReplacementResult(
            ok=True,
            message=f"✅ Replaced & cached artwork for <b>{_esc_html(entry.name)}</b> (Ready for immediate use).",
            updated_entry=updated_entry,
            uploaded_file_id=posted_file_id,
        )

    try:
        safe_url = validate_media_url(ref, resolve_dns=False)
    except UnsafeMediaURLError as exc:
        return ArtworkReplacementResult(
            ok=False,
            message=f"⚠️ Rejected unsafe URL: {_esc_html(str(exc))}",
        )

    new_img = ImageMetadata(
        url_or_ref=safe_url,
        source_ref=entry.image.source_ref,
        status=ImageValidationStatus.VERIFIED,
        checksum="",
    )
    uploaded_id: str | None = None
    upload_err: str | None = None
    if coordinator.config.media_channel_id:
        candidate_entry = _replace(
            entry,
            image=new_img,
            artwork=_owner_artwork_fields(entry.artwork),
        )
        uploaded_id, upload_err = await coordinator.media_resolver._pipeline.upload_character_media_detailed(
            coordinator.bot,
            candidate_entry,
            channel_id=coordinator.config.media_channel_id,
            bot_username=coordinator.config.bot_username,
            force=True,
            entry_loader=None,
        )
        if not uploaded_id:
            return ArtworkReplacementResult(
                ok=False,
                message=(
                    f"❌ Artwork replacement failed for <b>{_esc_html(entry.name)}</b> "
                    f"(previous artwork preserved): {_esc_html(upload_err or 'upload failed')}"
                ),
            )

    if coordinator.store:
        coordinator.store.record_character_revision(
            entry.character_id,
            revision_kind="artwork",
            payload=entry.image.to_dict(),
            actor_id=actor_id,
        )
    coordinator.media_resolver.invalidate_character_cache(entry)
    coordinator.invalidate_character_cache(entry.character_id)
    updated_entry = coordinator.db.update_image_metadata(
        entry.character_id,
        new_img,
        artwork=_owner_artwork_fields(entry.artwork),
    )
    if uploaded_id:
        coordinator.media_resolver.record_telegram_file_id(
            updated_entry, uploaded_id, source_checksum=""
        )
    if coordinator.store:
        _persist_owner_artwork_override(
            coordinator.store, entry.character_id, safe_url, telegram_file_id=uploaded_id or ""
        )
        coordinator.store.record_admin_action(
            actor_id=actor_id,
            action="replace_character_image_url",
            target_type="character",
            target_id=entry.character_id,
            details={"uploaded_to_channel": bool(uploaded_id)},
        )
    status_note = (
        "Uploaded, cached, and ready for immediate use."
        if uploaded_id
        else "URL validated, saved, and ready (media channel not configured)."
    )
    return ArtworkReplacementResult(
        ok=True,
        message=f"✅ Replaced artwork for <b>{_esc_html(entry.name)}</b>.\n{status_note}",
        updated_entry=updated_entry,
        uploaded_file_id=uploaded_id,
    )
