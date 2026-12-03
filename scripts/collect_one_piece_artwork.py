"""One Piece 178-character artwork acquisition & technical validation workflow.

Queries One Piece Wiki (Fandom MediaWiki API) for character-specific pageimages,
validates technical accessibility, dimensions, and MIME compatibility, and tracks
source attribution and usage permissions SEPARATELY from technical validation.

Never treats publicly accessible images as automatically cleared for reuse.
Generates:
- docs/ONE_PIECE_ARTWORK_MANIFEST.json
- docs/ONE_PIECE_ARTWORK_CONTACT_SHEET.html
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import io
import json
import os
import re
import stat
import string
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json"
BATCHES_DIR = REPO_ROOT / "data" / "authoring" / "batches"
MANIFEST_OUT = REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json"
CONTACT_SHEET_OUT = REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_CONTACT_SHEET.html"

SUPPORTED_MIMES = {"image/png", "image/jpeg", "image/webp"}
# Candidate artwork must stay on the Fandom image CDN, including redirects.
ALLOWED_IMAGE_HOST = "static.wikia.nocookie.net"
# Match the media pipeline's default download limit so a candidate accepted
# here cannot fail the default Telegram upload path for its size.
MAX_DIGEST_BYTES = 10 * 1024 * 1024
MAX_DIGEST_SECONDS = 20.0
# The accessibility pass only supplies diagnostics; the decoded probe is the
# authoritative check. Cap the whole pass so a slow CDN cannot delay it.
MAX_ACCESSIBILITY_SECONDS = 60.0
# Decoded-pixel budget per probe; eight run concurrently, so keep the worst
# case well under a gigabyte even for RGBA.
MAX_IMAGE_PIXELS = 30_000_000
DEFAULT_INCARNATION = (
    "Manga canon through Chapter 1100; sustainable demonstrated version "
    "documented in the inspected profile."
)
UNRESOLVED_USAGE = "unresolved_wiki_fair_use_pending_owner_clearance"
DENIED_USAGE_STATUSES = {
    "denied",
    "prohibited",
    "rejected",
    "not_permitted",
    "no_permission",
    "forbidden",
}
API_BASE = "https://onepiece.fandom.com/api.php"
USER_AGENT = "KayiArenaArtworkAudit/1.0 (+https://github.com/ZenkaiRPGBot/Kayi-Arena)"

# Manually reviewed replacements. The wiki pageimage for these characters is a
# black-and-white manga panel; the anime renders below were reviewed and
# selected for consistency with the rest of the One Piece artwork set.
MANUAL_IMAGE_OVERRIDES: dict[str, dict[str, Any]] = {
    "one_piece_wyper": {
        "candidate_image_url": "https://static.wikia.nocookie.net/onepiece/images/a/a6/Wyper_Anime_Pre_Timeskip_Infobox.png/revision/latest?cb=20221123062252",
        "width": 1175,
        "height": 2001,
        "mime_type": "image/webp",
    },
    "one_piece_hannyabal": {
        "candidate_image_url": "https://static.wikia.nocookie.net/onepiece/images/c/c2/Hannyabal_Anime_Pre_Timeskip_Infobox.png/revision/latest?cb=20230919150326",
        "width": 478,
        "height": 1010,
        "mime_type": "image/webp",
    },
}

# Review results that must survive a re-run of this acquisition script.
PRESERVED_REVIEW_FIELDS = (
    "checksum",
    "checksum_review_required",
    "technical_validation",
    "checksum_changed_since_review",
    "identity_verification_status",
    "identity_verification_method",
    "identity_verified_on",
    "incarnation_verification_status",
    "appropriate_visual_representation",
    "unrelated_characters_absent",
    "incorrect_transformations_absent",
    "naruto_presentation_consistent",
    "verification_notes",
    "replacement_reason",
    "replacement_verified_on",
    "reviewed_image_path",
    "replaced_candidate_image_url",
    "usage_rights_status",
    "usage_permission_cleared",
    "usage_rights_cleared",
    "publication_cleared",
    "publication_blocked_reason",
    "telegram_caching_status",
    "telegram_file_id",
)


def _previous_review_entries(
    raw_manifest: bytes | None = None,
) -> dict[str, dict[str, Any]]:
    """Load prior manually reviewed entries so re-running does not reset them.

    When ``raw_manifest`` is supplied, parse exactly that snapshot so the
    decisions written by this run come from the same bytes the commit check
    validates.
    """
    if raw_manifest is None:
        if not MANIFEST_OUT.exists():
            return {}
        try:
            raw_manifest = MANIFEST_OUT.read_bytes()
        except OSError as exc:
            raise RuntimeError(
                f"Cannot read existing artwork manifest {MANIFEST_OUT}: {exc}. "
                "Refusing to overwrite reviewed artwork metadata."
            ) from exc
    if raw_manifest is None or not raw_manifest.strip():
        return {}
    try:
        doc = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise RuntimeError(
            f"Cannot read existing artwork manifest {MANIFEST_OUT}: {exc}. "
            "Refusing to overwrite reviewed artwork metadata."
        ) from exc
    if not isinstance(doc, dict):
        raise RuntimeError(
            f"Existing artwork manifest {MANIFEST_OUT} is not a JSON object. "
            "Refusing to overwrite reviewed artwork metadata."
        )
    raw_entries = doc.get("entries")
    if not isinstance(raw_entries, list):
        raise RuntimeError(
            f"Existing artwork manifest {MANIFEST_OUT} has no list 'entries'. "
            "Refusing to overwrite reviewed artwork metadata."
        )
    lookup: dict[str, dict[str, Any]] = {}
    for item in raw_entries:
        if not isinstance(item, dict) or not isinstance(item.get("character_id"), str):
            raise RuntimeError(
                f"Existing artwork manifest {MANIFEST_OUT} contains an entry without a "
                "string character_id. Refusing to overwrite reviewed artwork metadata."
            )
        cid = item["character_id"]
        if cid in lookup:
            raise RuntimeError(
                f"Existing artwork manifest {MANIFEST_OUT} contains duplicate "
                f"character_id {cid!r}. Refusing to overwrite reviewed artwork metadata."
            )
        lookup[cid] = item
    return lookup


def _fetch_json(params: dict[str, str], timeout: float = 15.0) -> dict[str, Any]:
    url = f"{API_BASE}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _batch_metadata_map() -> tuple[dict[str, str], dict[str, str]]:
    """Map character_id -> (wiki page title, selected_canonical_incarnation) from authoring batches."""
    titles: dict[str, str] = {}
    incarnations: dict[str, str] = {}
    for p in sorted(BATCHES_DIR.glob("one_piece-desc-batch-*.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        for c in data.get("characters", []):
            cid = c["character_id"]
            if c.get("selected_canonical_incarnation"):
                incarnations[cid] = str(c["selected_canonical_incarnation"])
            for ref in c.get("source_references", []):
                if isinstance(ref, str) and "onepiece.fandom.com/wiki/" in ref:
                    slug = ref.split("/wiki/", 1)[1].split("#", 1)[0]
                    titles[cid] = urllib.parse.unquote(slug).replace("_", " ")
                    break
    return titles, incarnations


def _verify_image_accessible(url: str, timeout: float = 10.0) -> tuple[bool, int | None, str]:
    """Verify live HTTP accessibility and MIME type of candidate artwork URL."""
    if not url or not _is_allowed_image_url(url):
        return False, None, ""
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://onepiece.fandom.com/",
    }
    deadline = time.monotonic() + timeout
    opener = urllib.request.build_opener(_AllowlistedRedirectHandler(deadline))
    for method in ("HEAD", "GET"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, None, ""
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            # Bound both connection/header time and redirect hops by the
            # remaining share of one overall deadline.
            with opener.open(req, timeout=max(0.1, min(timeout, remaining))) as resp:
                if time.monotonic() > deadline:
                    return False, None, ""
                status = getattr(resp, "status", 200)
                ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                return status in (200, 206), status, ctype
        except urllib.error.HTTPError as exc:
            if method == "HEAD" and exc.code in (403, 405):
                continue
            return False, exc.code, ""
        except Exception:
            if method == "HEAD":
                continue
            return False, None, ""
    return False, None, ""


def _verify_image_accessible_bounded(
    url: str, timeout: float = 10.0
) -> tuple[bool, int | None, str]:
    """Run the accessibility check in a daemon thread with a hard wait.

    ``urllib`` timeouts bound individual socket operations, not a slow-trickle
    response. A daemon worker that outlives this wait must not keep the CLI
    alive after the collector has written its artifacts.
    """
    outcome: list[tuple[bool, int | None, str]] = []

    def _run() -> None:
        try:
            outcome.append(_verify_image_accessible(url, timeout=timeout))
        except Exception:
            outcome.append((False, None, ""))

    worker = threading.Thread(
        target=_run, name="op-artwork-access", daemon=True
    )
    worker.start()
    worker.join(timeout)
    return outcome[0] if outcome else (False, None, "")


def _is_allowed_image_url(url: str) -> bool:
    """Only the Fandom image CDN over HTTPS is an acceptable artwork source."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and parsed.hostname == ALLOWED_IMAGE_HOST


class _AllowlistedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow only allowlisted redirects, without draining their bodies.

    CPython's default handler reads the whole redirect response before opening
    the next URL, which can exceed the download byte/time budget before the
    caller ever sees the final response. This handler closes each redirect
    response immediately and applies the remaining deadline to the next hop.
    """

    def __init__(self, deadline: float | None = None) -> None:
        super().__init__()
        self._deadline = deadline

    def http_error_302(self, req, fp, code, msg, headers):  # type: ignore[override]
        location = headers.get("location") or headers.get("uri")
        if not location:
            return None
        newurl = urllib.parse.urljoin(req.full_url, location.strip())
        newurl = urllib.parse.quote(
            newurl, encoding="iso-8859-1", safe=string.punctuation
        )
        if not _is_allowed_image_url(newurl):
            return None
        remaining = None
        if self._deadline is not None:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                return None

        new = urllib.request.Request(
            newurl, headers=dict(req.headers), method=req.get_method()
        )
        if hasattr(req, "redirect_dict"):
            visited = new.redirect_dict = req.redirect_dict
            if (
                visited.get(newurl, 0) >= self.max_repeats
                or len(visited) >= self.max_redirections
            ):
                raise urllib.error.HTTPError(
                    req.full_url, code, self.inf_msg + msg, headers, fp
                )
        else:
            visited = new.redirect_dict = req.redirect_dict = {}
        visited[newurl] = visited.get(newurl, 0) + 1

        fp.close()
        timeout = getattr(req, "timeout", None)
        if remaining is not None:
            timeout = (
                min(timeout, remaining)
                if isinstance(timeout, (int, float))
                else remaining
            )
        return self.parent.open(new, timeout=timeout)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _probe_image_bytes_sync(
    url: str, timeout: float = 30.0
) -> tuple[str, int, int, str, int] | None:
    """Download an image and return (sha256, width, height, mime, http_status).

    Returns None for any failure, including a redirect outside the allowlist,
    an exceeded byte/deadline budget, a body that does not decode as an image,
    or a truncated response; callers then keep the previously reviewed state.
    """
    if not url or not _is_allowed_image_url(url):
        return None
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://onepiece.fandom.com/",
    }
    deadline = time.monotonic() + MAX_DIGEST_SECONDS
    opener = urllib.request.build_opener(_AllowlistedRedirectHandler(deadline))
    payload = bytearray()
    try:
        req = urllib.request.Request(url, headers=headers)
        # The socket timeout passed here also bounds connection setup and the
        # header read inside opener.open(), so a slow server cannot spend the
        # whole budget before the first deadline check.
        request_timeout = max(0.1, min(timeout, deadline - time.monotonic()))
        with opener.open(req, timeout=request_timeout) as resp:
            if time.monotonic() >= deadline:
                return None
            status = int(getattr(resp, "status", 0) or resp.getcode() or 0)
            if status != 200:
                # A partial (206) or otherwise non-complete body must not be
                # hashed as the full representation.
                return None
            ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype not in SUPPORTED_MIMES:
                # A 200 HTML error page must not be hashed as artwork.
                return None
            expected_raw = resp.headers.get("Content-Length")
            try:
                expected = int(expected_raw) if expected_raw is not None else None
            except ValueError:
                expected = None
            # read1 returns as soon as some data is available, so the deadline
            # is rechecked between reads instead of after a full buffer fills.
            reader = getattr(resp, "read1", None) or resp.read
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                # Bound each blocking read by the remaining budget as well.
                try:
                    sock = resp.fp.raw._sock  # type: ignore[attr-defined]
                    sock.settimeout(min(timeout, remaining))
                except Exception:
                    pass
                chunk = reader(65536)
                if not chunk:
                    break
                payload.extend(chunk)
                if len(payload) > MAX_DIGEST_BYTES:
                    return None
            if expected is not None and len(payload) != expected:
                # A truncated body must not be mistaken for new artwork.
                return None
        raw = bytes(payload)
        with Image.open(io.BytesIO(raw)) as im:
            im.verify()
        with Image.open(io.BytesIO(raw)) as im:
            if im.width * im.height > MAX_IMAGE_PIXELS:
                # The byte cap does not bound decoded memory; reject oversized
                # images before loading their pixels.
                return None
            im.load()
            width, height = im.size
            fmt = (im.format or "").lower()
        if not width or not height:
            return None
        # Report the format of the bytes that were actually hashed, not HEAD.
        mime = {
            "png": "image/png",
            "jpeg": "image/jpeg",
            "webp": "image/webp",
        }.get(fmt)
        if mime not in SUPPORTED_MIMES:
            return None
        return hashlib.sha256(raw).hexdigest(), int(width), int(height), mime, status
    except Exception:
        return None


_MAX_ACTIVE_PROBES = 8
# One slot per live probe thread, including threads abandoned at the deadline.
# Spawning is blocked until a slot frees, so repeated timeouts cannot grow the
# number of active probes beyond the executor's advertised limit.
_PROBE_SLOTS = threading.BoundedSemaphore(_MAX_ACTIVE_PROBES)


def _probe_image_bytes(
    url: str, timeout: float = 30.0
) -> tuple[str, int, int, str, int] | None:
    """Run the probe with a hard wall-clock budget for the calling worker.

    ``urllib`` timeouts bound individual blocking calls, not the whole request
    (connection setup plus slow headers, or name resolution, can still overrun).
    A daemon worker is joined at the absolute deadline so an unresponsive server
    cannot occupy a collection worker past the advertised limit; the abandoned
    socket keeps its own per-operation timeouts and exits on its own. Probe
    threads hold a slot until they actually finish, so a stuck resolver cannot
    let an unbounded number of probes accumulate.
    """
    outcome: list[tuple[str, int, int, str, int] | None] = []
    # Acquiring a slot and waiting for the probe share one deadline, so a busy
    # executor cannot spend the whole budget queueing and then start a probe.
    deadline = time.monotonic() + MAX_DIGEST_SECONDS + 2.0
    if not _PROBE_SLOTS.acquire(timeout=max(0.0, deadline - time.monotonic())):
        return None

    def _run() -> None:
        try:
            outcome.append(_probe_image_bytes_sync(url, timeout=timeout))
        finally:
            _PROBE_SLOTS.release()

    worker = threading.Thread(target=_run, name="op-artwork-probe", daemon=True)
    try:
        worker.start()
    except BaseException:
        _PROBE_SLOTS.release()
        raise
    worker.join(max(0.0, deadline - time.monotonic()))
    if worker.is_alive() or not outcome:
        return None
    return outcome[0]


def _download_sha256(url: str, timeout: float = 30.0) -> str | None:
    """Digest the exact bytes currently served (back-compat wrapper)."""
    probe = _probe_image_bytes(url, timeout=timeout)
    return probe[0] if probe else None


def _copy_file_mode(target: Path, staged: str) -> None:
    """Give the staged replacement the permissions of the file it replaces."""
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
    except OSError:
        return
    try:
        os.chmod(staged, mode)
    except OSError:
        # A filesystem without POSIX modes already produced a native file.
        pass


def collect_one_piece_artwork(*, offline: bool = False) -> dict[str, Any]:
    # Bind the run to the review state it started from; a concurrent edit (an
    # operator adding a hold or verifying an image) must not be overwritten by
    # this run's older copy.
    manifest_before = MANIFEST_OUT.read_bytes() if MANIFEST_OUT.exists() else None
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    rows = dataset.get("evaluations", [])
    if not isinstance(rows, list) or not rows:
        # A valid-JSON but empty audit would otherwise replace the reviewed
        # manifest and contact sheet with empty artifacts.
        raise RuntimeError(
            "Audited dataset has no evaluations; refusing to replace the "
            "reviewed artwork artifacts."
        )
    title_by_cid, incarnation_by_cid = _batch_metadata_map()
    previous_entries = _previous_review_entries(manifest_before)
    audited_ids = [str(r.get("character_id") or "") for r in rows]
    duplicates = sorted(
        cid for cid, count in Counter(audited_ids).items() if cid and count > 1
    )
    if duplicates:
        # Duplicate rows would be written twice and rejected by the next run's
        # manifest check, so refuse before touching the reviewed artifacts.
        raise RuntimeError(
            "Audited dataset repeats character ids "
            f"({', '.join(duplicates[:5])}{'...' if len(duplicates) > 5 else ''}); "
            "refusing to replace the reviewed artwork artifacts."
        )
    if previous_entries:
        audited_id_set = {cid for cid in audited_ids if cid}
        missing = sorted(set(previous_entries) - audited_id_set)
        if missing:
            # A partial/truncated audit must not silently drop reviewed
            # characters from the manifest and contact sheet.
            raise RuntimeError(
                "Audited dataset is missing previously reviewed characters "
                f"({', '.join(missing[:5])}{'...' if len(missing) > 5 else ''}); "
                "refusing to replace the reviewed artwork artifacts."
            )

    page_results: dict[str, dict[str, Any]] = {}
    if not offline:
        all_titles = [title_by_cid.get(r["character_id"], r["name"]) for r in rows]
        for idx in range(0, len(all_titles), 25):
            chunk = all_titles[idx : idx + 25]
            try:
                resp = _fetch_json(
                    {
                        "action": "query",
                        "format": "json",
                        "redirects": "1",
                        "prop": "pageimages|info",
                        "piprop": "original|name",
                        "titles": "|".join(chunk),
                    }
                )
            except Exception as exc:
                print(f"Warning: chunk {idx} API error: {exc}")
                continue

            q = resp.get("query", {})
            norm_map = {n["from"]: n["to"] for n in q.get("normalized", [])}
            redir_map = {r["from"]: r["to"] for r in q.get("redirects", [])}
            pages = q.get("pages", {})
            by_title = {p.get("title"): p for p in pages.values() if isinstance(p, dict) and p.get("title")}

            for orig_title in chunk:
                t = norm_map.get(orig_title, orig_title)
                t = redir_map.get(t, t)
                if t in by_title:
                    page_results[orig_title] = by_title[t]

        # Batch fetch imageinfo (dimensions & MIME) for discovered pageimage files
        file_titles = sorted(
            {
                f"File:{p['pageimage']}"
                for p in page_results.values()
                if p.get("pageimage")
            }
        )
        file_info_map: dict[str, dict[str, Any]] = {}
        for idx in range(0, len(file_titles), 25):
            chunk = file_titles[idx : idx + 25]
            try:
                resp = _fetch_json(
                    {
                        "action": "query",
                        "format": "json",
                        "prop": "imageinfo",
                        "iiprop": "url|size|mime",
                        "titles": "|".join(chunk),
                    }
                )
            except Exception as exc:
                print(f"Warning: imageinfo chunk {idx} error: {exc}")
                continue
            for p in resp.get("query", {}).get("pages", {}).values():
                if isinstance(p, dict) and p.get("title") and p.get("imageinfo"):
                    file_info_map[p["title"]] = p["imageinfo"][0]
    else:
        file_info_map = {}

    current_urls: dict[str, str] = {}
    for r in rows:
        cid = r["character_id"]
        override = MANUAL_IMAGE_OVERRIDES.get(cid)
        if override:
            current_urls[cid] = override["candidate_image_url"]
            continue
        page = page_results.get(title_by_cid.get(cid, r["name"]), {})
        current_urls[cid] = (page.get("original") or {}).get("source") or ""

    url_checks: dict[str, tuple[bool, int | None, str]] = {}
    if not offline:
        urls_to_check = [current_urls.get(r["character_id"], "") for r in rows]
        if urls_to_check:
            results: list[tuple[bool, int | None, str]] = [
                (False, None, "") for _ in urls_to_check
            ]
            pool = ThreadPoolExecutor(max_workers=8)
            futures = {
                pool.submit(_verify_image_accessible_bounded, url): idx
                for idx, url in enumerate(urls_to_check)
                if url
            }
            deadline = time.monotonic() + MAX_ACCESSIBILITY_SECONDS
            try:
                for future in as_completed(
                    futures, timeout=max(0.0, deadline - time.monotonic())
                ):
                    idx = futures[future]
                    try:
                        results[idx] = future.result()
                    except Exception:
                        results[idx] = (False, None, "")
            except TimeoutError:
                print(
                    "Warning: accessibility checks exceeded "
                    f"{MAX_ACCESSIBILITY_SECONDS:.0f}s; continuing with probes."
                )
            finally:
                # Do not wait for slow sockets: the bounded probe pass is the
                # authoritative check and must start on schedule.
                pool.shutdown(wait=False, cancel_futures=True)
            url_checks = {
                u: res for u, res in zip(urls_to_check, results) if u
            }

    # Download and decode every observed candidate so the review is bound to the
    # actual image bytes/dimensions, not just response headers.
    probes: dict[str, tuple[str, int, int, str, int] | None] = {}
    digest_checks: dict[str, str | None] = {}
    if not offline:
        probe_urls = {
            cid: url for cid, url in current_urls.items() if url
        }
        if probe_urls:
            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(_probe_image_bytes, probe_urls.values()))
            probes = dict(zip(probe_urls, results))
            digest_checks = {
                cid: (probe[0] if probe else None) for cid, probe in probes.items()
            }

    entries: list[dict[str, Any]] = []
    tech_valid = 0
    for row in rows:
        cid = row["character_id"]
        name = row["name"]
        wiki_title = title_by_cid.get(cid, name)
        page = page_results.get(wiki_title, {})
        previous = previous_entries.get(cid)
        if previous and not previous.get("checksum") and previous.get("sha256"):
            # Normalize the supported legacy digest field so a later recheck
            # compares against the reviewed bytes and offline reruns keep it.
            previous = {**previous, "checksum": previous["sha256"]}
        override = MANUAL_IMAGE_OVERRIDES.get(cid)
        incarnation = incarnation_by_cid.get(cid) or DEFAULT_INCARNATION
        orig = page.get("original") or {}
        observed_url = orig.get("source") or ""
        rejected_url = ""
        if observed_url and not _is_allowed_image_url(observed_url):
            # Never emit an off-CDN URL as renderable artwork; keep it only as
            # a diagnostic so the reviewer can inspect the rejected source.
            rejected_url, observed_url = observed_url, ""

        # An absent page, a missing image observation, or an offline run must not
        # erase a previously reviewed entry. A different observed image still
        # resets the review below.
        if previous and not override and (offline or not observed_url):
            kept = dict(previous)
            kept["canonical_incarnation"] = incarnation
            retained_url = str(kept.get("candidate_image_url") or "")
            if retained_url and not _is_allowed_image_url(retained_url):
                # Keep the prior record as a diagnostic, but never render an
                # off-CDN URL retained from an older manifest.
                # Record the withdrawn URL independently of the reconciliation
                # marker so a previously rejected candidate is never forgotten
                # by the loader.
                kept["withdrawn_candidate_image_url"] = retained_url
                if not kept.get("rejected_candidate_image_url"):
                    kept["rejected_candidate_image_url"] = retained_url
                kept["candidate_image_url"] = ""
                # The contact sheet now renders "No Image"; the record must not
                # keep claiming a technically valid candidate.
                kept["technical_validation_status"] = "disallowed_image_host"
                kept["http_accessible"] = False
            if rejected_url:
                if retained_url and _is_allowed_image_url(retained_url):
                    # The retained candidate stays renderable; this run's
                    # rejected observation is only a diagnostic.
                    kept["rejected_observation_url"] = rejected_url
                elif kept.get("rejected_candidate_image_url"):
                    kept["rejected_observation_url"] = rejected_url
                else:
                    kept["rejected_candidate_image_url"] = rejected_url
            kept_replacements = [
                str(item)
                for item in (kept.get("replaced_candidate_image_urls") or [])
                if item and item != retained_url
            ]
            if kept_replacements:
                kept["replaced_candidate_image_urls"] = kept_replacements
            else:
                kept.pop("replaced_candidate_image_urls", None)
            if str(kept.get("replaced_candidate_image_url") or "") == retained_url:
                kept.pop("replaced_candidate_image_url", None)
            if not offline and not kept.get("publication_blocked_reason"):
                # The current check could not observe the artwork. Keep any
                # existing manual hold instead of replacing it.
                kept["publication_blocked_reason"] = "observation_unavailable"
            if previous.get("canonical_incarnation") not in (None, "", incarnation):
                kept["incarnation_verification_status"] = "unreviewed"
                kept["appropriate_visual_representation"] = None
                if not kept.get("publication_blocked_reason"):
                    kept["publication_blocked_reason"] = "incarnation_changed"
            if kept.get("publication_cleared") and kept.get(
                "incarnation_verification_status"
            ) not in {"verified", "correctly_matched"}:
                if not kept.get("publication_blocked_reason"):
                    kept["publication_blocked_reason"] = "incarnation_unverified"
            entries.append(kept)
            if kept.get("technical_validation_status") == "technically_valid_candidate":
                tech_valid += 1
            continue

        img_url = observed_url
        pimg_name = page.get("pageimage") or ""
        iinfo = file_info_map.get(f"File:{pimg_name}", {}) if pimg_name else {}

        width = iinfo.get("width") or orig.get("width")
        height = iinfo.get("height") or orig.get("height")
        mime = iinfo.get("mime") or ""
        if not mime and img_url:
            low = img_url.lower().split("?")[0]
            if low.endswith(".png"):
                mime = "image/png"
            elif low.endswith((".jpg", ".jpeg")):
                mime = "image/jpeg"
            elif low.endswith(".webp"):
                mime = "image/webp"

        is_accessible = False
        http_status: int | None = None
        live_mime = ""
        if not offline and img_url:
            is_accessible, http_status, live_mime = url_checks.get(img_url, (False, None, ""))
            if live_mime and live_mime not in SUPPORTED_MIMES:
                # HTTP 200 HTML/error page: not usable artwork.
                is_accessible = False
            elif live_mime in SUPPORTED_MIMES:
                mime = live_mime

        if override:
            img_url = override["candidate_image_url"]
            width = override["width"]
            height = override["height"]
            mime = override["mime_type"]
            if offline:
                # Reuse the recorded access result only for the same override URL.
                same_url = bool(previous) and previous.get("candidate_image_url") == img_url
                is_accessible = bool(previous.get("http_accessible")) if same_url else False
                http_status = previous.get("http_status") if same_url else None
                if same_url:
                    # The override constants describe the declared artwork; the
                    # reviewed record describes the bytes behind the checksum.
                    # Keep them together so an offline run stays byte-consistent.
                    if previous.get("width"):
                        width = previous["width"]
                    if previous.get("height"):
                        height = previous["height"]
                    if previous.get("mime_type"):
                        mime = previous["mime_type"]
            else:
                is_accessible, http_status, live_mime = url_checks.get(
                    img_url, (False, None, "")
                )
                if live_mime and live_mime not in SUPPORTED_MIMES:
                    is_accessible = False
                elif live_mime in SUPPORTED_MIMES:
                    mime = live_mime

        live_mime_ok = (not live_mime) or (live_mime in SUPPORTED_MIMES)
        probe = probes.get(cid)
        probe_ok = probe is not None
        if probe:
            # Trust the decoded image over reported wiki/HTTP metadata.
            width, height, mime = probe[1], probe[2], probe[3]
            if probe[4]:
                # The successful image GET is the authoritative access result;
                # a transient HEAD failure must not contradict it.
                is_accessible = True
                http_status = probe[4]
        if offline:
            is_tech_valid = bool(
                img_url
                and width
                and height
                and mime in SUPPORTED_MIMES
                and is_accessible
                and live_mime_ok
            )
        else:
            # A decoded GET is the online technical verdict. HEAD can fail
            # transiently while the image itself is served correctly.
            is_tech_valid = bool(
                img_url
                and probe_ok
                and width
                and height
                and mime in SUPPORTED_MIMES
            )
        if is_tech_valid:
            tech_valid += 1
            tech_status = "technically_valid_candidate"
        elif img_url and not live_mime_ok:
            tech_status = "unsupported_live_mime"
        elif not offline and img_url and not probe_ok:
            tech_status = "inaccessible_url"
        elif img_url and not is_accessible:
            tech_status = "access_unverified"
        elif img_url:
            tech_status = "incompatible_format_or_dimensions"
        elif rejected_url:
            tech_status = "disallowed_image_host"
        else:
            tech_status = "missing_candidate"

        if (
            previous
            and img_url
            and str(previous.get("candidate_image_url") or "") != img_url
            and not is_tech_valid
        ):
            # A newly selected replacement must be validated before it may
            # displace reviewed artwork. Keep the reviewed candidate and
            # record the failed observation as a diagnostic only; the loader
            # treats rejected_candidate_image_url as an invalidation.
            kept = dict(previous)
            kept["canonical_incarnation"] = incarnation
            kept["rejected_observation_url"] = img_url
            retained_url = str(kept.get("candidate_image_url") or "")
            if retained_url and not _is_allowed_image_url(retained_url):
                # Never render an off-CDN URL retained from an older manifest.
                # Keep the withdrawn URL separately so an earlier rejection
                # marker cannot hide it from the loader.
                kept["withdrawn_candidate_image_url"] = retained_url
                if not kept.get("rejected_candidate_image_url"):
                    kept["rejected_candidate_image_url"] = retained_url
                kept["candidate_image_url"] = ""
                kept["technical_validation_status"] = "disallowed_image_host"
                kept["http_accessible"] = False
            if not offline and not kept.get("publication_blocked_reason"):
                kept["publication_blocked_reason"] = "replacement_unavailable"
            if previous.get("canonical_incarnation") not in (None, "", incarnation):
                # The selected incarnation changed, so the old approval does not
                # describe the new one even when the failed replacement kept the
                # old URL as a diagnostic.
                kept["incarnation_verification_status"] = "unreviewed"
                kept["appropriate_visual_representation"] = None
                if not kept.get("publication_blocked_reason"):
                    kept["publication_blocked_reason"] = "incarnation_changed"
            if kept.get("publication_cleared") and kept.get(
                "incarnation_verification_status"
            ) not in {"verified", "correctly_matched"}:
                if not kept.get("publication_blocked_reason"):
                    kept["publication_blocked_reason"] = "incarnation_unverified"
            entries.append(kept)
            if kept.get("technical_validation_status") == "technically_valid_candidate":
                tech_valid += 1
            continue

        entry = {
            "character_id": cid,
            "name": name,
            "canonical_incarnation": incarnation,
            "wiki_page_title": page.get("title") or wiki_title,
            "source_attribution": f"https://onepiece.fandom.com/wiki/{urllib.parse.quote(wiki_title.replace(' ', '_'))}",
            "candidate_image_url": img_url,
            "http_accessible": is_accessible,
            "http_status": http_status,
            "width": width,
            "height": height,
            "mime_type": mime,
            "technical_validation_status": tech_status,
            "identity_verification_status": "unreviewed",
            "incarnation_verification_status": "unreviewed",
            "appropriate_visual_representation": None,
            "unrelated_characters_absent": None,
            "incorrect_transformations_absent": None,
            "naruto_presentation_consistent": None,
            "usage_rights_status": UNRESOLVED_USAGE,
            "usage_permission_cleared": False,
            "publication_cleared": False,
            "telegram_caching_status": "not_cached",
            "telegram_file_id": None,
            # Digest of the bytes observed in this run, so even a replaced image
            # and a bytes-changed image carry a checksum for the next recheck.
            "checksum": digest_checks.get(cid) or "",
        }
        if rejected_url:
            if previous and previous.get("rejected_candidate_image_url"):
                # Do not displace the reconciliation marker with a new rejected
                # observation; keep it as a diagnostic.
                entry["rejected_observation_url"] = rejected_url
            else:
                entry["rejected_candidate_image_url"] = rejected_url
        if previous:
            prior_replacements = [
                str(item)
                for item in (previous.get("replaced_candidate_image_urls") or [])
                if item
            ]
            prior_single = str(previous.get("replaced_candidate_image_url") or "")
            if prior_single and prior_single not in prior_replacements:
                prior_replacements.append(prior_single)
            prior_url = str(previous.get("candidate_image_url") or "")
            if prior_url and prior_url != img_url:
                # Whatever selected the new URL (manual override or the wiki
                # itself), record the collector-owned URL it replaces so the
                # loader does not mistake it for an operator selection.
                entry["replaced_candidate_image_url"] = prior_url
                if prior_url not in prior_replacements:
                    prior_replacements.append(prior_url)
            elif prior_single:
                entry["replaced_candidate_image_url"] = prior_single
            current_url = str(entry.get("candidate_image_url") or "")
            prior_replacements = [u for u in prior_replacements if u and u != current_url]
            if prior_replacements:
                entry["replaced_candidate_image_urls"] = prior_replacements
            if str(entry.get("replaced_candidate_image_url") or "") == current_url:
                entry.pop("replaced_candidate_image_url", None)
            prior_rejected = str(previous.get("rejected_candidate_image_url") or "")
            if prior_rejected:
                # Keep the reconciliation marker across later runs, even when
                # this run observed another rejected URL (stored separately as
                # rejected_observation_url).
                entry["rejected_candidate_image_url"] = prior_rejected
            prior_withdrawn = str(previous.get("withdrawn_candidate_image_url") or "")
            if prior_withdrawn and not entry.get("withdrawn_candidate_image_url"):
                # A withdrawn off-CDN URL must remain visible to the loader even
                # if a later collector run rebuilds this entry around a
                # replacement candidate.
                entry["withdrawn_candidate_image_url"] = prior_withdrawn
        if previous and previous.get("candidate_image_url") == img_url:
            prior_digest = str(previous.get("checksum") or "")
            observed_digest = digest_checks.get(cid)
            if offline:
                # No network in offline mode: keep the reviewed record as-is.
                recheck = ""
            elif observed_digest is None:
                # A failed HTTP request must not erase a completed review.
                recheck = "unavailable_kept_prior_checksum"
            elif observed_digest == prior_digest:
                recheck = "confirmed"
            elif not prior_digest:
                # First recorded digest: a baseline, not evidence of a change.
                recheck = "baseline_recorded"
            else:
                # The served bytes changed: the review no longer applies.
                recheck = "bytes_changed"
            if recheck != "bytes_changed":
                if previous.get("checksum_recheck_status") == "bytes_changed":
                    # A prior run recorded a byte change via status only; keep
                    # the durable flag so an offline/confirmed run cannot drop
                    # the evidence the loader relies on.
                    entry["checksum_changed_since_review"] = True
                for field in PRESERVED_REVIEW_FIELDS:
                    if field not in previous:
                        continue
                    if field == "checksum" and not previous[field]:
                        # A first baseline digest must not be erased by the
                        # absent prior checksum.
                        continue
                    entry[field] = previous[field]
                if previous.get("checksum_review_required"):
                    # The flag is preserved from the previous manifest. A
                    # completed digest review is recorded by clearing it there;
                    # matching fetches alone cannot prove a human reviewed the
                    # bytes, so this run must not clear it on its own.
                    entry["checksum_review_required"] = True
                if previous.get("canonical_incarnation") not in (None, "", incarnation):
                    # The character's selected incarnation changed, so the
                    # previous incarnation approval no longer describes it.
                    entry["incarnation_verification_status"] = "unreviewed"
                    entry["appropriate_visual_representation"] = None
                    if not entry.get("publication_blocked_reason"):
                        entry["publication_blocked_reason"] = "incarnation_changed"
                elif recheck == "confirmed" and not entry.get(
                    "checksum_review_required"
                ):
                    # A successful observation and byte check lifts the blocks
                    # they caused, without touching manual holds or unrelated
                    # approvals.
                    if entry.get("publication_blocked_reason") in {
                        "checksum_unavailable",
                        "observation_unavailable",
                        "replacement_unavailable",
                    }:
                        entry.pop("publication_blocked_reason", None)
                if recheck == "baseline_recorded":
                    # The first digest was never compared with reviewed bytes,
                    # so it cannot satisfy the byte check clearance depends on.
                    entry["checksum_review_required"] = True
                    if (
                        entry.get("publication_cleared")
                        and not entry.get("publication_blocked_reason")
                    ):
                        entry["publication_blocked_reason"] = "checksum_unavailable"
                if recheck == "unavailable_kept_prior_checksum" or (offline and previous):
                    # No live verdict this run: keep the prior technical result
                    # instead of recording a transient failure.
                    if previous.get("technical_validation_status"):
                        entry["technical_validation_status"] = previous[
                            "technical_validation_status"
                        ]
                if recheck == "unavailable_kept_prior_checksum":
                    # The prior verdict describes the retained checksum's bytes,
                    # so keep the dimensions and MIME that went with it rather
                    # than mixing in metadata observed for an unknown payload.
                    for field in ("width", "height", "mime_type"):
                        if previous.get(field) not in (None, ""):
                            entry[field] = previous[field]
                    # The owner's approval is retained, but publication cannot
                    # rely on bytes that were not re-verified in this run. Do
                    # not overwrite an existing manual publication hold.
                    if not entry.get("publication_blocked_reason"):
                        entry["publication_blocked_reason"] = "checksum_unavailable"
                if (
                    entry.get("publication_cleared")
                    and entry.get("incarnation_verification_status")
                    not in {"verified", "correctly_matched"}
                ):
                    # Clearance was granted for a different (or unverified)
                    # incarnation; keep it blocked until that review is redone.
                    # Do not replace an independent manual hold.
                    if not entry.get("publication_blocked_reason"):
                        entry["publication_blocked_reason"] = "incarnation_unverified"
            else:
                # New bytes: record durable evidence for the loader, which may
                # only visit the database after several collector runs.
                entry["checksum_changed_since_review"] = True
            if recheck:
                entry["checksum_recheck_status"] = recheck
        entries.append(entry)

    # Count what is actually recorded, not intermediate loop state, so an
    # unavailable recheck that retained a prior failure cannot inflate this.
    tech_valid = sum(
        1
        for e in entries
        if e.get("technical_validation_status") == "technically_valid_candidate"
    )
    identity_verified = sum(
        1
        for e in entries
        if e.get("identity_verification_status") in {"verified", "correctly_matched"}
    )
    artwork_replaced = sum(
        1
        for e in entries
        if e.get("replacement_reason") or e.get("replaced_candidate_image_url")
    )
    usage_cleared = sum(
        1
        for e in entries
        if e.get("usage_permission_cleared") or e.get("usage_rights_cleared")
    )
    # Same criteria the loader uses before it marks an image "verified".
    publication_ready = sum(
        1
        for e in entries
        if e.get("publication_cleared")
        and not e.get("publication_blocked_reason")
        and not e.get("checksum_changed_since_review")
        and not e.get("checksum_review_required")
        and e.get("checksum_recheck_status") != "bytes_changed"
        and (e.get("usage_permission_cleared") or e.get("usage_rights_cleared"))
        and e.get("technical_validation_status") == "technically_valid_candidate"
        and e.get("identity_verification_status") in {"verified", "correctly_matched"}
        and e.get("incarnation_verification_status")
        in {"verified", "correctly_matched"}
        and e.get("unrelated_characters_absent") is not False
        and e.get("candidate_image_url")
        # Readiness requires the digest that identifies the reviewed bytes; a
        # legacy entry without one cannot be shown as publication-ready.
        and re.fullmatch(
            r"[0-9a-f]{64}", str(e.get("checksum") or e.get("sha256") or "")
        )
        and str(e.get("usage_rights_status") or "").strip().lower()
        not in {UNRESOLVED_USAGE, "unresolved", "unknown", ""}
        and str(e.get("usage_rights_status") or "").strip().lower()
        not in DENIED_USAGE_STATUSES
    )
    review_dates = [str(e["identity_verified_on"]) for e in entries if e.get("identity_verified_on")]
    review_methods = [
        str(e["identity_verification_method"])
        for e in entries
        if e.get("identity_verification_method")
    ]
    recheck_unavailable = sum(
        1
        for e in entries
        if e.get("checksum_recheck_status") == "unavailable_kept_prior_checksum"
    )
    if recheck_unavailable:
        print(
            f"Warning: {recheck_unavailable} candidate checksum(s) could not be "
            "re-fetched; the previous reviewed checksum was retained."
        )
    manifest = {
        "universe_id": "one_piece",
        "total_characters": len(entries),
        "technically_valid_candidates": tech_valid,
        "missing_or_incompatible": len(entries) - tech_valid,
        "identity_verified": identity_verified,
        "artwork_replaced": artwork_replaced,
        "usage_rights_cleared": usage_cleared,
        "publication_ready": publication_ready,
        # The manual review inspected locally downloaded copies of the exact
        # candidate bytes hashed below, not an unrelated browser-side request.
        # A later digest change resets the approvals preserved above.
        "reviewed_artifact": "locally_downloaded_checksummed_candidate_bytes",
        "entries": entries,
    }
    if identity_verified:
        if review_dates:
            manifest["verification_date"] = max(review_dates)
        if review_methods:
            manifest["verification_method"] = sorted(set(review_methods))[0]
    with _manifest_lock(MANIFEST_OUT):
        # Refuse to publish over a manifest edited while the network work ran.
        # The check and the replacement happen under one lock, so cooperating
        # writers cannot slip in between them. A direct manual save is still
        # detectable only if it lands before this check; do not edit the
        # manifest while the collector is running.
        current_bytes = MANIFEST_OUT.read_bytes() if MANIFEST_OUT.exists() else None
        if current_bytes != manifest_before:
            raise RuntimeError(
                f"Artwork manifest {MANIFEST_OUT} changed during collection; rerun "
                "against the updated review state."
            )
        # A malformed retained entry must fail before either artifact is rewritten.
        _validate_renderable_entries(entries)
        # Render first: a renderer error must not leave one output updated.
        sheet_html = _contact_sheet_html(manifest)
        staged: list[str] = []

        def _stage(target: Path, text: str) -> str:
            # Unique temporary file per run: overlapping collectors must not
            # write through the same path or truncate the reviewed output.
            fd, name = tempfile.mkstemp(
                prefix=target.name + ".",
                suffix=".tmp",
                dir=str(target.parent),
            )
            staged.append(name)
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            _copy_file_mode(target, name)
            return name

        manifest_replaced = False
        restore_name: str | None = None
        try:
            tmp_manifest = _stage(
                MANIFEST_OUT, json.dumps(manifest, indent=2, ensure_ascii=False)
            )
            tmp_sheet = _stage(CONTACT_SHEET_OUT, sheet_html)
            # Both outputs are fully staged before either is published.
            os.replace(tmp_manifest, MANIFEST_OUT)
            manifest_replaced = True
            os.replace(tmp_sheet, CONTACT_SHEET_OUT)
        except BaseException:
            if manifest_replaced:
                # Keep both artifacts on one generation: a failed sheet
                # replacement must not leave the loader on newer state than the
                # sheet the reviewer sees.
                try:
                    if manifest_before is None:
                        os.unlink(MANIFEST_OUT)
                    else:
                        fd, restore_name = tempfile.mkstemp(
                            prefix=MANIFEST_OUT.name + ".",
                            suffix=".restore",
                            dir=str(MANIFEST_OUT.parent),
                        )
                        with os.fdopen(fd, "wb") as restore:
                            restore.write(manifest_before)
                            restore.flush()
                            os.fsync(restore.fileno())
                        _copy_file_mode(MANIFEST_OUT, restore_name)
                        os.replace(restore_name, MANIFEST_OUT)
                        restore_name = None
                except OSError as restore_exc:
                    raise RuntimeError(
                        "Contact sheet update failed and the previous manifest "
                        f"generation could not be restored: {restore_exc}"
                    ) from restore_exc
            raise
        finally:
            leftovers = list(staged)
            if restore_name is not None:
                leftovers.append(restore_name)
            for name in leftovers:
                try:
                    os.unlink(name)
                except OSError:
                    pass
    return {
        "total_characters": manifest["total_characters"],
        "technically_valid_candidates": manifest["technically_valid_candidates"],
        "missing_or_incompatible": manifest["missing_or_incompatible"],
        "identity_verified": manifest["identity_verified"],
        "artwork_replaced": manifest["artwork_replaced"],
        "usage_rights_cleared": manifest["usage_rights_cleared"],
    }


@contextlib.contextmanager
def _manifest_lock(path: Path):
    """Serialize the manifest read-check-stage-replace commit across runs.

    The lock lives in the system temporary directory so the repository stays
    clean. All cooperating writers of ``path`` must use this helper.
    """
    lock_path = Path(tempfile.gettempdir()) / (
        "kayi-artwork-"
        + hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()[:16]
        + ".lock"
    )
    handle = open(lock_path, "a+b")
    try:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _validate_renderable_entries(entries: list[dict[str, Any]]) -> None:
    """Ensure the contact-sheet renderer cannot fail after the manifest write."""
    required = (
        "character_id",
        "name",
        "candidate_image_url",
        "width",
        "height",
        "mime_type",
        "technical_validation_status",
    )
    for entry in entries:
        missing = [field for field in required if field not in entry]
        if missing:
            raise RuntimeError(
                f"Artwork entry {entry.get('character_id')!r} is missing "
                f"{missing}; refusing to rewrite the reviewed manifest."
            )


def _contact_sheet_html(manifest: dict[str, Any]) -> str:
    cards = []
    for e in manifest["entries"]:
        reviewed_copy = str(e.get("reviewed_image_path") or "")
        if reviewed_copy:
            img_src = reviewed_copy
            preview_label = "Reviewed copy (checksummed bytes)"
        elif e["candidate_image_url"]:
            img_src = e["candidate_image_url"]
            # The sheet fetches the CDN URL again; those bytes are not the ones
            # the checksum review attested, so label the preview honestly.
            preview_label = "Live preview (not the reviewed bytes)"
        else:
            img_src = ""
            preview_label = ""
        img_html = (
            f'<img src="{html.escape(img_src, quote=True)}" alt="{html.escape(str(e["name"]), quote=True)}" loading="lazy" onerror="this.style.display=\'none\'" />'
            if img_src
            else '<div class="missing">No Image</div>'
        )
        if preview_label:
            img_html += (
                f'<div class="preview">{html.escape(preview_label)}</div>'
            )
        dims = (
            f'{html.escape(str(e["width"]))}×{html.escape(str(e["height"]))} · '
            f'{html.escape(str(e["mime_type"] or "?"))}'
            if e["width"]
            else "No dimensions"
        )
        tech_cls = "ok" if e["technical_validation_status"] == "technically_valid_candidate" else "warn"
        incarnation_html = html.escape(str(e.get("canonical_incarnation") or "Incarnation unreviewed"))
        source_html = html.escape(str(e.get("source_attribution") or ""), quote=True)
        identity = html.escape(str(e.get("identity_verification_status") or "unreviewed"))
        usage = html.escape(
            str(e.get("usage_rights_status") or "unresolved_wiki_fair_use_pending_owner_clearance")
        )
        telegram = html.escape(str(e.get("telegram_caching_status") or "not_cached"))
        unrelated_badge = (
            '<span class="badge warn">Other characters visible</span>'
            if e.get("unrelated_characters_absent") is False
            else ""
        )
        blocked_reason = html.escape(str(e.get("publication_blocked_reason") or ""))
        blocked_badge = (
            f'<span class="badge warn">Publication hold: {blocked_reason}</span>'
            if blocked_reason
            else ""
        )
        problem = (
            e["technical_validation_status"] != "technically_valid_candidate"
            or identity not in ("verified", "correctly_matched")
            or usage in ("unresolved_wiki_fair_use_pending_owner_clearance", "unresolved", "unknown")
            or telegram not in ("cached", "uploaded", "cached_file_id", "uploaded_file_id")
            or not e["candidate_image_url"]
            or e.get("unrelated_characters_absent") is False
            or bool(blocked_reason)
        )
        cards.append(
            f"""
            <div class="card" data-problem="{str(problem).lower()}">
              <div class="thumb">{img_html}</div>
              <div class="meta">
                <div class="name">{html.escape(str(e["name"]))}</div>
                <div class="cid">{html.escape(str(e["character_id"]))}</div>
                <div class="dims">Selected incarnation: {incarnation_html}</div>
                <div class="dims">Source: <a href="{source_html}">{source_html}</a></div>
                <div class="dims">{dims}</div>
                <div class="badges">
                  <span class="badge {tech_cls}">Technical: {html.escape(str(e["technical_validation_status"]))}</span>
                  <span class="badge rights">Identity: {identity}</span>
                  <span class="badge rights">Usage: {usage}</span>
                  <span class="badge rights">Telegram: {telegram}</span>
                  {unrelated_badge}
                  {blocked_badge}
                </div>
              </div>
            </div>"""
        )

    page_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Kayi Arena — One Piece Artwork Contact Sheet (178 Characters)</title>
  <style>
    body {{ margin:0; font-family: system-ui, sans-serif; background:#0b0e14; color:#e6ecf5; padding:20px; }}
    h1 {{ margin:0 0 6px; font-size:20px; }}
    p {{ margin:0 0 16px; color:#93a1b8; font-size:13px; }}
    .grid {{ display:grid; grid-template-columns:repeat(auto-fill, minmax(220px, 1fr)); gap:12px; }}
    .card {{ background:#121722; border:1px solid #283247; border-radius:10px; overflow:hidden; }}
    .thumb {{ height:180px; background:#181f2e; display:grid; grid-template-rows:minmax(0,1fr) auto; place-items:center; overflow:hidden; }}
    .thumb img {{ width:100%; height:100%; min-height:0; object-fit:cover; }}
    .missing {{ color:#93a1b8; font-size:12px; }}
    .preview {{ font-size:9px; color:#93a1b8; padding:2px 6px; background:#0b0e14; text-align:center; }}
    .meta {{ padding:10px; }}
    .name {{ font-weight:700; font-size:14px; }}
    .cid {{ font-size:11px; color:#93a1b8; font-family:monospace; }}
    .dims {{ font-size:11px; color:#cbd5e1; margin-top:4px; }}
    .badges {{ display:flex; flex-wrap:wrap; gap:4px; margin-top:6px; }}
    .badge {{ font-size:10px; padding:2px 6px; border-radius:999px; font-weight:600; }}
    .ok {{ background:rgba(34,197,94,0.15); color:#86efac; }}
    .warn {{ background:rgba(239,68,68,0.15); color:#fca5a5; }}
    .rights {{ background:rgba(245,158,11,0.15); color:#fcd34d; }}
  </style>
</head>
<body>
  <h1>One Piece Artwork Contact Sheet ({manifest["total_characters"]} Characters)</h1>
  <p>Technically Valid Candidates: {manifest["technically_valid_candidates"]} · Identity Verified: {manifest.get("identity_verified", 0)} · Candidates Replaced: {manifest.get("artwork_replaced", 0)} · Missing/Incompatible: {manifest["missing_or_incompatible"]} · Usage Rights Cleared: {manifest.get("usage_rights_cleared", 0)} · Publication Ready: {manifest.get("publication_ready", 0)} (Public accessibility does not imply reuse clearance)</p>
  <div class="grid">{''.join(cards)}</div>
</body>
</html>"""
    clean_html = "\n".join(line.rstrip() for line in page_html.splitlines()) + "\n"
    return clean_html


if __name__ == "__main__":
    summary = collect_one_piece_artwork()
    print(json.dumps(summary, indent=2))
