"""Fetch and validate Attack on Titan artwork through the Fandom API.

Resumable: existing verified entries are preserved, and already-downloaded local
files are reused for checksums if the manifest was lost.

For every evaluated candidate this resolves the source character-page image,
downloads the original file, records provenance (source page, attribution,
rights status), computes a SHA-256 checksum and validates the image technically.

Artwork is reference-only research material: it is never uploaded to the
Telegram media channel and is not redistributed by this script.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
IMAGES = HERE / "images"
API = "https://attackontitan.fandom.com/api.php"
UA = {"User-Agent": "Mozilla/5.0"}

MIN_DIM = 120
MAX_BYTES = 12 * 1024 * 1024


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _get(url: str, max_bytes: int | None = None, retries: int = 5) -> bytes:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=60) as resp:
                if max_bytes is None:
                    return resp.read()
                # Read one byte past the limit so callers can reject oversize
                # payloads without buffering an arbitrarily large body.
                return resp.read(max_bytes + 1)
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(2.0 * (attempt + 1))
    raise last  # type: ignore[misc]


def _api(params: dict, retries: int = 5) -> dict:
    params = {**params, "format": "json", "formatversion": "2"}
    url = API + "?" + urllib.parse.urlencode(params)
    last: Exception | None = None
    for attempt in range(retries):
        try:
            return json.loads(_get(url, retries=1))
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(2.0 * (attempt + 1))
    raise last  # type: ignore[misc]


def _census_image_map() -> dict[str, str]:
    raw = json.loads((HERE / "sources" / "aot_wiki_census_raw.json").read_text(encoding="utf-8"))
    mapping: dict[str, str] = {}
    for rec in raw:
        img = (rec.get("image") or "").strip()
        if img and not img.startswith("|") and "=" not in img:
            mapping[_norm(rec["name"])] = img
    return mapping


def _filename_for(char: dict, image_map: dict[str, str]) -> str:
    for key in [_norm(char["name"])] + [_norm(a) for a in char.get("aliases", [])]:
        if key in image_map:
            return image_map[key]
    return f"{char['name']} character image.png"


def _file_info(filename: str) -> dict:
    data = _api({"action": "query", "prop": "imageinfo", "iiprop": "url|size|mime|sha1",
                 "titles": f"File:{filename}"})
    page = data["query"]["pages"][0]
    return (page.get("imageinfo") or [{}])[0]


def _local_file(slug: str) -> Path | None:
    for ext in (".png", ".webp", ".jpg", ".jpeg", ".gif", ".img"):
        candidate = IMAGES / f"{slug}{ext}"
        if candidate.is_file():
            return candidate
    return None


def _write_manifest(path: Path, manifest: dict) -> None:
    """Write the manifest atomically so an interrupted run keeps a valid copy."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def main() -> None:
    IMAGES.mkdir(parents=True, exist_ok=True)
    catalogue = json.loads((HERE / "attack_on_titan_catalogue.json").read_text(encoding="utf-8"))
    image_map = _census_image_map()

    manifest_path = HERE / "artwork_manifest.json"
    manifest: dict[str, dict] = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}

    failures: list[str] = []
    fetched = 0
    reused = 0

    def mark_missing(reason: str) -> None:
        # Record the gap explicitly so every evaluated character has an artwork
        # disposition, while gameplay remains independent of artwork.
        manifest[cid] = {
            "character_id": cid,
            "name": char["name"],
            "status": "missing",
            "reason": reason,
            "rights_status": "copyrighted-reference-only-not-for-redistribution",
        }
        failures.append(f"{char['name']}: {reason}")

    for char in catalogue["characters"]:
        cid = char["character_id"]
        slug = cid.removeprefix("attack_on_titan_")
        filename = _filename_for(char, image_map)
        if cid in manifest and manifest[cid].get("status") == "missing":
            # Retry previously missing entries on each run.
            manifest.pop(cid, None)
        if cid in manifest and manifest[cid].get("status") == "verified":
            recorded = manifest[cid].get("local_path")
            expected = manifest[cid].get("sha256")
            same_source = manifest[cid].get("source_file") == filename
            cached_path = (ROOT / recorded).resolve() if recorded else None
            contained = cached_path is not None and cached_path.is_relative_to(IMAGES.resolve())
            if same_source and contained and cached_path.is_file():
                try:
                    cached = cached_path.read_bytes()
                except OSError:
                    cached = b""
                if cached and expected and hashlib.sha256(cached).hexdigest() == expected:
                    continue
                # Corrupted, replaced or unreadable cache: invalidate and re-download.
                try:
                    cached_path.unlink(missing_ok=True)
                except OSError:
                    pass
            # Stale entry or changed source: re-fetch it.
            manifest.pop(cid, None)
        try:
            info = _file_info(filename)
        except Exception as exc:  # noqa: BLE001
            mark_missing(f"imageinfo {exc}")
            continue
        if not info.get("url"):
            mark_missing(f"no imageinfo ({filename})")
            continue

        local = _local_file(slug)
        if local is not None:
            data = local.read_bytes()
            if info.get("sha1") and hashlib.sha1(data).hexdigest() != info["sha1"]:
                # The cached file is not the queried image; discard it and re-download.
                local.unlink(missing_ok=True)
                local = None
                data = b""
            else:
                reused += 1
        if local is None:
            try:
                data = _get(info["url"], max_bytes=MAX_BYTES)
            except Exception as exc:  # noqa: BLE001
                mark_missing(f"download {exc}")
                continue
            fetched += 1
            if info.get("sha1") and hashlib.sha1(data).hexdigest() != info["sha1"]:
                # Source changed between metadata query and download.
                mark_missing("source checksum mismatch")
                continue

        if len(data) > MAX_BYTES:
            mark_missing(f"too large {len(data)}")
            continue
        try:
            with Image.open(io.BytesIO(data)) as img:
                width, height = img.size
                fmt = img.format
                img.verify()
            # verify() only checks headers; decode pixels too so truncated
            # rasters are rejected before they are recorded as verified.
            with Image.open(io.BytesIO(data)) as img:
                img.load()
        except Exception as exc:  # noqa: BLE001
            mark_missing(f"not a decodable image {exc}")
            continue
        if width < MIN_DIM or height < MIN_DIM:
            mark_missing(f"too small {width}x{height}")
            continue

        if local is None:
            ext = {"PNG": ".png", "WEBP": ".webp", "JPEG": ".jpg", "GIF": ".gif"}.get(fmt or "", ".img")
            local = IMAGES / f"{slug}{ext}"
            local.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        actual_mime = {
            "PNG": "image/png",
            "WEBP": "image/webp",
            "JPEG": "image/jpeg",
            "GIF": "image/gif",
        }.get(fmt or "", info.get("mime", ""))

        manifest[cid] = {
            "character_id": cid,
            "name": char["name"],
            "source_page": "https://attackontitan.fandom.com/wiki/File:" + urllib.parse.quote(filename.replace(" ", "_")),
            "source_file": filename,
            "image_url": info["url"],
            "attribution": "Attack on Titan Wiki (Fandom) / Hajime Isayama, Kodansha",
            "rights_status": "copyrighted-reference-only-not-for-redistribution",
            "license_note": "Used only as internal visual identity reference for scoring/QA. Do not publish or upload.",
            "mime_type": actual_mime,
            "source_mime_type": info.get("mime", ""),
            "width": width,
            "height": height,
            "bytes": len(data),
            "sha256": digest,
            "api_sha1": info.get("sha1", ""),
            "local_path": f"data/research/attack_on_titan/images/{local.name}",
            "identity_validation": "source is the character-page lead image returned by the Fandom API",
            "technical_validation": "PIL open+verify, dimensions >= %d, under %d bytes" % (MIN_DIM, MAX_BYTES),
            "status": "verified",
        }
        _write_manifest(manifest_path, manifest)

    _write_manifest(manifest_path, manifest)
    # Drop entries for characters no longer in the catalogue.
    valid_ids = {c["character_id"] for c in catalogue["characters"]}
    manifest = {k: v for k, v in manifest.items() if k in valid_ids}
    _write_manifest(manifest_path, manifest)
    print(f"manifest entries: {len(manifest)} (fetched {fetched}, reused {reused})")
    print(f"failures: {len(failures)}")
    for f in failures:
        print("  ", f)


if __name__ == "__main__":
    main()
