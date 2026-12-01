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
from collections.abc import Sequence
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
    failed: int = 0
    deleted_duplicates: int = 0
    errors: list[str] = field(default_factory=list)
    error_counts: dict[str, int] = field(default_factory=dict)


class MediaPipeline:
    """SSRF-safe image downloader, 960x540 standardizer, and Telegram media channel uploader."""

    def __init__(self, store: SqliteMatchStore | Any | None = None) -> None:
        self._store = store

    async def download_and_prepare(
        self,
        url: str,
        *,
        rarity: str = "Common",
        max_bytes: int = _MAX_MEDIA_BYTES,
        client: httpx.AsyncClient | None = None,
        resolve_dns: bool = True,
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
                status, content_type, payload, location = await _stream_once(
                    current_url, _DEFAULT_HEADERS
                )
                if status == 403:
                    retry_headers = dict(_FALLBACK_HEADERS)
                    host = (urlparse(current_url).hostname or "").lower()
                    if "wikia.nocookie.net" in host or "fandom.com" in host:
                        if "/onepiece/" in current_url.lower() or "onepiece.fandom" in host:
                            retry_headers["Referer"] = "https://onepiece.fandom.com/"
                        else:
                            retry_headers["Referer"] = "https://naruto.fandom.com/"
                    status, content_type, payload, location = await _stream_once(
                        current_url, retry_headers
                    )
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
    ) -> tuple[str | None, str | None]:
        raw_ref = entry.image.url_or_ref.strip()
        if not raw_ref:
            return None, "missing source URL"
        cache_key = CharacterMediaResolver._cache_key(entry, raw_ref)
        existing_asset = (
            self._store.get_media_asset_by_character(entry.character_id)
            if self._store is not None
            else None
        )
        if not force and self._store is not None:
            existing = self._store.get_media_cache(cache_key)
            if existing:
                return existing, None
            if (
                existing_asset
                and existing_asset.get("upload_status") == "uploaded"
                and existing_asset.get("telegram_file_id")
                and str(existing_asset.get("source_url") or "").strip() == raw_ref
                and str(existing_asset.get("media_key") or "") == cache_key
            ):
                return str(existing_asset["telegram_file_id"]), None

        if not raw_ref.startswith(("http://", "https://")) and ":" not in raw_ref:
            if self._store is not None:
                self._store.upsert_media_asset(
                    media_key=cache_key,
                    character_id=entry.character_id,
                    universe_id=entry.universe_id,
                    source_url=raw_ref,
                    telegram_file_id=raw_ref,
                    channel_id=str(channel_id),
                    bot_username=bot_username,
                    verification_status=entry.image.status.value,
                    upload_status="uploaded",
                    attribution=entry.image.source_ref,
                    last_error="",
                )
            return raw_ref, None

        caption = (
            f"Kayi Arena Media | {entry.name} ({entry.character_id})\n"
            f"Universe: {entry.universe_id} | Rarity: {entry.rarity}"
        )
        file_obj: Any = None
        digest = entry.image.checksum or ""
        try:
            jpg_bytes, digest = await self.download_and_prepare(
                raw_ref,
                rarity=entry.rarity,
                client=client,
                resolve_dns=resolve_dns,
            )
            file_obj = BufferedInputFile(jpg_bytes, filename=f"{entry.character_id}.jpg")
        except UnsafeMediaURLError as exc:
            err_msg = str(exc)
            logger.warning("Media URL rejected for %s: %s", entry.character_id, err_msg)
            if self._store is not None:
                self._store.upsert_media_asset(
                    media_key=cache_key,
                    character_id=entry.character_id,
                    universe_id=entry.universe_id,
                    source_url=raw_ref,
                    telegram_file_id="",
                    channel_id=str(channel_id),
                    bot_username=bot_username,
                    verification_status=entry.image.status.value,
                    upload_status="failed",
                    attribution=entry.image.source_ref,
                    last_error=err_msg,
                )
            return None, err_msg
        except MediaDownloadError as exc:
            err_msg = str(exc)
            if "HTTP 403" in err_msg:
                # Datacenter IP blocked by CDN: let Telegram fetch the SSRF-validated URL directly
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
                logger.warning("Media download failed for %s: %s", entry.character_id, err_msg)
                if self._store is not None:
                    self._store.upsert_media_asset(
                        media_key=cache_key,
                        character_id=entry.character_id,
                        universe_id=entry.universe_id,
                        source_url=raw_ref,
                        telegram_file_id="",
                        channel_id=str(channel_id),
                        bot_username=bot_username,
                        verification_status=entry.image.status.value,
                        upload_status="failed",
                        attribution=entry.image.source_ref,
                        last_error=err_msg,
                    )
                return None, err_msg

        msg = None
        last_err = "Telegram upload failed"
        for attempt in range(2):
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

        if msg is None or not getattr(msg, "photo", None):
            if self._store is not None:
                self._store.upsert_media_asset(
                    media_key=cache_key,
                    character_id=entry.character_id,
                    universe_id=entry.universe_id,
                    source_url=raw_ref,
                    telegram_file_id="",
                    channel_id=str(channel_id),
                    bot_username=bot_username,
                    image_hash=digest,
                    verification_status=entry.image.status.value,
                    upload_status="failed",
                    attribution=entry.image.source_ref,
                    last_error=last_err,
                )
            return None, last_err

        best_photo = msg.photo[-1]
        file_id = str(best_photo.file_id)
        file_unique_id = str(getattr(best_photo, "file_unique_id", "") or "")
        new_msg_id = int(msg.message_id)
        old_msg_id = (
            existing_asset.get("channel_message_id")
            if existing_asset and existing_asset.get("upload_status") == "uploaded"
            else None
        )
        old_ch_id = existing_asset.get("channel_id") if existing_asset else None
        if self._store is not None:
            self._store.upsert_media_asset(
                media_key=cache_key,
                character_id=entry.character_id,
                universe_id=entry.universe_id,
                source_url=raw_ref,
                telegram_file_id=file_id,
                telegram_file_unique_id=file_unique_id,
                channel_id=str(channel_id),
                channel_message_id=new_msg_id,
                bot_username=bot_username,
                image_hash=digest,
                verification_status=entry.image.status.value,
                upload_status="uploaded",
                attribution=entry.image.source_ref,
                last_error="",
            )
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
                logger.debug(
                    "Could not delete duplicate media message %s: %s",
                    old_msg_id,
                    type(exc).__name__,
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
    ) -> MediaSyncResult:
        result = MediaSyncResult(total=len(entries))

        # Preflight check on media channel accessibility
        if hasattr(bot, "get_chat"):
            try:
                await bot.get_chat(channel_id)
            except Exception as exc:
                reason = f"Media channel inaccessible ({type(exc).__name__}): {exc}"
                result.failed = len(entries)
                result.errors.append(reason)
                result.error_counts[reason[:80]] = len(entries)
                return result

        async with _build_media_http_client() as client:
            for entry in entries:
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
                    if self._store.get_media_cache(cache_key):
                        result.skipped += 1
                        continue
                    if (
                        existing_asset
                        and existing_asset.get("upload_status") == "uploaded"
                        and existing_asset.get("telegram_file_id")
                        and str(existing_asset.get("source_url") or "").strip() == raw_ref
                        and str(existing_asset.get("media_key") or "") == cache_key
                    ):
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
                )
                if getattr(self, "_last_deleted_duplicate", False):
                    result.deleted_duplicates += 1
                if file_id:
                    result.uploaded += 1
                else:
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
            cached = self._store.get_media_cache(cache_key)
            if cached:
                self._mem_put(cache_key, cached)
                return cached
            asset = self._store.get_media_asset_by_character(entry.character_id)
            if asset and asset.get("upload_status") == "uploaded" and asset.get("telegram_file_id"):
                fid = str(asset["telegram_file_id"])
                self._mem_put(cache_key, fid)
                return fid
        if raw_ref.startswith(("http://", "https://")):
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
            cached = self._store.get_media_cache(cache_key)
            if cached:
                self._mem_put(cache_key, cached)
                return ArtworkResolutionResult(status="cached_file_id", media_ref=cached, is_cached=True)

        async def _guarded_resolve() -> str | BufferedInputFile | None:
            async with self._browser_semaphore:
                return await self.resolve_card_photo_async(
                    bot,
                    entry,
                    channel_id=channel_id,
                    bot_username=bot_username,
                    resolve_dns=resolve_dns,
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
            cached = self._store.get_media_cache(cache_key)
            if cached:
                self._mem_put(cache_key, cached)
                return cached
            asset = self._store.get_media_asset_by_character(entry.character_id)
            if asset and asset.get("upload_status") == "uploaded" and asset.get("telegram_file_id"):
                fid = str(asset["telegram_file_id"])
                self._mem_put(cache_key, fid)
                return fid

        if not raw_ref.startswith(("http://", "https://")):
            return raw_ref if ":" not in raw_ref else None

        if channel_id:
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
            )
            return BufferedInputFile(jpg_bytes, filename=f"{entry.character_id}.jpg")
        except (UnsafeMediaURLError, MediaDownloadError) as exc:
            logger.warning("On-the-fly image prep failed for %s: %s", entry.character_id, exc)
            try:
                return validate_media_url(raw_ref, resolve_dns=False)
            except UnsafeMediaURLError:
                return None

    def record_telegram_file_id(
        self, entry: CharacterEntry | None, telegram_file_id: str | None
    ) -> None:
        if entry is None or not telegram_file_id:
            return
        raw_ref = entry.image.url_or_ref.strip()
        if not raw_ref:
            return
        cache_key = self._cache_key(entry, raw_ref)
        self._mem_put(cache_key, telegram_file_id)
        if self._store is None:
            return
        self._store.upsert_media_asset(
            media_key=cache_key,
            character_id=entry.character_id,
            universe_id=entry.universe_id,
            source_url=raw_ref,
            telegram_file_id=telegram_file_id,
            verification_status=entry.image.status.value,
            upload_status="uploaded",
            attribution=entry.image.source_ref,
            last_error="",
        )

    @staticmethod
    def _cache_key(entry: CharacterEntry, raw_ref: str) -> str:
        checksum = entry.image.checksum.strip()
        return f"{entry.character_id}:{checksum or raw_ref}"
