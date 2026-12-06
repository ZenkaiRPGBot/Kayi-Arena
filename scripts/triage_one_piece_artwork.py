"""Download and triage the One Piece artwork candidates.

The committed manifest records URLs, checksums and dimensions. This script
re-fetches the candidate bytes into a gitignored cache, verifies the recorded
SHA-256, and measures colour, resolution and aspect-ratio suitability. It does
not publish or redistribute any image.

Usage:
    python scripts/triage_one_piece_artwork.py
    python scripts/triage_one_piece_artwork.py --limit 20
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json"
CACHE = ROOT / "data" / "research" / "one_piece" / "artwork_cache"
OUT = ROOT / "docs" / "ONE_PIECE_ARTWORK_TRIAGE.json"
USER_AGENT = "KayiArenaResearch/1.0 (artwork suitability audit)"

COLOUR_FRACTION_THRESHOLD = 0.15
COLOUR_SATURATION_THRESHOLD = 0.12
MONOCHROME_FRACTION_THRESHOLD = 0.05
MONOCHROME_SATURATION_THRESHOLD = 0.05
MIN_DIMENSION = 400


def colour_metrics(image: Image.Image) -> dict[str, float]:
    """Return saturation/colour-fraction metrics for a downscaled RGB image."""
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        rgb = Image.alpha_composite(background, rgba).convert("RGB")
    else:
        rgb = image.convert("RGB")
    rgb.thumbnail((256, 256))
    hsv = rgb.convert("HSV")
    get_pixels = getattr(hsv, "get_flattened_data", None) or hsv.getdata
    pixels = list(get_pixels())
    if not pixels:
        return {"mean_saturation": 0.0, "colour_fraction": 0.0}
    saturations = [p[1] / 255.0 for p in pixels]
    colour_pixels = sum(
        1 for p in pixels if p[1] / 255.0 >= COLOUR_SATURATION_THRESHOLD and p[2] > 25
    )
    return {
        "mean_saturation": round(sum(saturations) / len(saturations), 4),
        "colour_fraction": round(colour_pixels / len(pixels), 4),
    }


def classify(metrics: dict[str, float]) -> str:
    if (
        metrics["colour_fraction"] >= COLOUR_FRACTION_THRESHOLD
        and metrics["mean_saturation"] >= COLOUR_SATURATION_THRESHOLD
    ):
        return "colour"
    if (
        metrics["colour_fraction"] < MONOCHROME_FRACTION_THRESHOLD
        or metrics["mean_saturation"] < MONOCHROME_SATURATION_THRESHOLD
    ):
        return "monochrome"
    return "low_colour"


RETRIES = 5


def fetch(url: str, session: requests.Session) -> bytes:
    """Fetch with backoff; the wiki CDN intermittently returns 503."""
    last_error: Exception | None = None
    for attempt in range(RETRIES):
        try:
            response = session.get(url, timeout=45, headers={"User-Agent": USER_AGENT})
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_error = exc
            time.sleep(2 * (attempt + 1))
            continue
        if response.status_code < 500:
            response.raise_for_status()
            return response.content
        last_error = requests.HTTPError(
            f"{response.status_code} Server Error for url: {url}", response=response)
        time.sleep(2 * (attempt + 1))
    assert last_error is not None
    raise last_error


def triage_entry(entry: dict, session: requests.Session) -> dict:
    cid = entry["character_id"]
    identity = hashlib.sha256(
        f"{entry['candidate_image_url']}\n{entry.get('checksum')}".encode("utf-8")
    ).hexdigest()[:16]
    cache_path = CACHE / f"{cid}-{identity}.webp"
    data = cache_path.read_bytes() if cache_path.exists() else None
    expected_sha = entry.get("checksum")

    def decode(payload: bytes) -> tuple[int, int, str, dict[str, float]]:
        with Image.open(io.BytesIO(payload)) as image:
            return image.size[0], image.size[1], image.mode, colour_metrics(image)

    def digest(payload: bytes) -> str:
        return hashlib.sha256(payload).hexdigest()

    if data is not None and digest(data) != expected_sha:
        cache_path.unlink(missing_ok=True)
        data = None

    try:
        if data is None:
            raise ValueError("no cached bytes")
        width, height, mode, metrics = decode(data)
    except Exception:
        # Never trust a cached file (or a fresh response) until it decodes and
        # matches the manifest digest; mismatched bytes must not become a cache hit.
        cache_path.unlink(missing_ok=True)
        data = fetch(entry["candidate_image_url"], session)
        fresh_sha = digest(data)
        width, height, mode, metrics = decode(data)
        if fresh_sha == expected_sha:
            CACHE.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(data)

    actual_sha = digest(data)

    flags = []
    if actual_sha != entry.get("checksum"):
        flags.append("checksum_mismatch")
    if width < MIN_DIMENSION or height < MIN_DIMENSION:
        flags.append("low_resolution")
    if width / height > 3 or height / width > 3:
        flags.append("unusual_aspect_ratio")
    if entry.get("naruto_presentation_consistent") is not None:
        flags.append("manifest_field_uses_naruto_key")
    if entry.get("publication_cleared") is not True:
        flags.append("rights_unresolved")

    colour_status = classify(metrics)
    if colour_status != "colour":
        flags.append(colour_status)

    return {
        "character_id": cid,
        "name": entry["name"],
        "candidate_image_url": entry["candidate_image_url"],
        "source_attribution": entry.get("source_attribution"),
        "checksum_verified": actual_sha == entry.get("checksum"),
        "sha256": actual_sha,
        "width": width,
        "height": height,
        "mode": mode,
        **metrics,
        "colour_status": colour_status,
        "flags": flags,
        "suitability": "suitable" if not flags else "needs_review",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--retry-failed", action="store_true",
        help="retain prior results and re-triage only fetch_failed entries")
    parser.add_argument(
        "--out", type=Path, default=None,
        help="output path; limited runs default to a .partial.json file")
    args = parser.parse_args()
    if args.retry_failed and args.limit:
        parser.error("--retry-failed and --limit cannot be combined")
    if args.out is not None:
        if args.out.resolve() == MANIFEST.resolve():
            parser.error("--out must not overwrite the source manifest")
        output = args.out
    elif args.limit:
        output = OUT.with_name(f"{OUT.stem}.partial{OUT.suffix}")
    else:
        output = OUT

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    entries = manifest["entries"]
    if args.limit:
        entries = entries[: args.limit]
    output.parent.mkdir(parents=True, exist_ok=True)

    previous: dict[str, dict] = {}
    if args.retry_failed and output.exists():
        prior = json.loads(output.read_text(encoding="utf-8"))
        previous = {r["character_id"]: r for r in prior["entries"]}

    session = requests.Session()
    results = []
    for index, entry in enumerate(entries, 1):
        cid = entry.get("character_id")
        retained = previous.get(cid)
        unchanged = (
            retained is not None
            and retained.get("checksum_verified") is True
            and retained.get("candidate_image_url") == entry.get("candidate_image_url")
            and retained.get("sha256") == entry.get("checksum")
        )
        if unchanged:
            expected_review_flags = set()
            if entry.get("naruto_presentation_consistent") is not None:
                expected_review_flags.add("manifest_field_uses_naruto_key")
            if entry.get("publication_cleared") is not True:
                expected_review_flags.add("rights_unresolved")
            stored_review_flags = {
                flag for flag in retained.get("flags", [])
                if flag in {"manifest_field_uses_naruto_key", "rights_unresolved"}
            }
            unchanged = stored_review_flags == expected_review_flags
        if args.retry_failed and unchanged and retained.get(
                "suitability") != "fetch_failed":
            refreshed = dict(retained)
            refreshed["name"] = entry.get("name")
            refreshed["source_attribution"] = entry.get("source_attribution")
            results.append(refreshed)
            continue
        try:
            results.append(triage_entry(entry, session))
        except Exception as exc:  # noqa: BLE001 - recorded per entry, audit continues
            results.append({
                "character_id": cid,
                "name": entry.get("name"),
                "candidate_image_url": entry.get("candidate_image_url"),
                "error": f"{type(exc).__name__}: {exc}",
                "suitability": "fetch_failed",
            })
        if index % 20 == 0:
            print(f"triaged {index}/{len(entries)}", file=sys.stderr)

    counts: dict[str, int] = {}
    for result in results:
        key = result.get("colour_status", result.get("suitability"))
        counts[key] = counts.get(key, 0) + 1
    flag_counts: dict[str, int] = {}
    for result in results:
        for flag in result.get("flags", []):
            flag_counts[flag] = flag_counts.get(flag, 0) + 1

    payload = {
        "universe_id": "one_piece",
        "source_manifest": "docs/ONE_PIECE_ARTWORK_MANIFEST.json",
        "reviewed_on": "2026-12-05",
        "generated_at": datetime.now(timezone.utc).replace(
            microsecond=0).isoformat(),
        "method": (
            "Decoded cached or freshly fetched candidate bytes and measured colour "
            "fraction and mean saturation on a 256px downscale. SHA-256 is verified "
            "when bytes are fetched; cached hits are not re-fetched and retained "
            "--retry-failed rows keep their prior measurements."
        ),
        "rights_status": "copyrighted-reference-only-not-for-redistribution",
        "summary": {
            "total": len(results),
            "colour_status": counts,
            "flags": flag_counts,
            "suitable": sum(1 for r in results if r.get("suitability") == "suitable"),
            "needs_review": sum(1 for r in results if r.get("suitability") == "needs_review"),
            "fetch_failed": sum(1 for r in results if r.get("suitability") == "fetch_failed"),
        },
        "entries": results,
    }
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=output.parent,
        prefix=output.name + ".", suffix=".tmp", delete=False,
    ) as handle:
        handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        temp = Path(handle.name)
    temp.replace(output)
    print(f"Wrote {output}")
    print(json.dumps(payload["summary"], indent=2))


if __name__ == "__main__":
    main()
