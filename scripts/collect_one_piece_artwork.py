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

import json
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DATASET_PATH = REPO_ROOT / "data" / "audit" / "one_piece_audited_candidate_dataset.json"
BATCHES_DIR = REPO_ROOT / "data" / "authoring" / "batches"
MANIFEST_OUT = REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_MANIFEST.json"
CONTACT_SHEET_OUT = REPO_ROOT / "docs" / "ONE_PIECE_ARTWORK_CONTACT_SHEET.html"

SUPPORTED_MIMES = {"image/png", "image/jpeg", "image/webp"}
API_BASE = "https://onepiece.fandom.com/api.php"
USER_AGENT = "KayiArenaArtworkAudit/1.0 (+https://github.com/ZenkaiRPGBot/Kayi-Arena)"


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
    if not url:
        return False, None, ""
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://onepiece.fandom.com/",
    }
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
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


def collect_one_piece_artwork(*, offline: bool = False) -> dict[str, Any]:
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    rows = dataset.get("evaluations", [])
    title_by_cid, incarnation_by_cid = _batch_metadata_map()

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

    url_checks: dict[str, tuple[bool, int | None, str]] = {}
    if not offline:
        urls_to_check = [
            (page_results.get(title_by_cid.get(r["character_id"], r["name"]), {}).get("original") or {}).get("source") or ""
            for r in rows
        ]
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(_verify_image_accessible, urls_to_check))
        url_checks = {u: res for u, res in zip(urls_to_check, results) if u}

    entries: list[dict[str, Any]] = []
    tech_valid = 0
    for row in rows:
        cid = row["character_id"]
        name = row["name"]
        wiki_title = title_by_cid.get(cid, name)
        page = page_results.get(wiki_title, {})
        orig = page.get("original") or {}
        img_url = orig.get("source") or ""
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
            if live_mime in SUPPORTED_MIMES:
                mime = live_mime

        is_tech_valid = bool(
            img_url
            and width
            and height
            and mime in SUPPORTED_MIMES
            and (offline or is_accessible)
        )
        if is_tech_valid:
            tech_valid += 1
            tech_status = "technically_valid_candidate"
        elif img_url and not offline and not is_accessible:
            tech_status = "inaccessible_url"
        elif img_url:
            tech_status = "incompatible_format_or_dimensions"
        else:
            tech_status = "missing_candidate"

        incarnation = incarnation_by_cid.get(cid) or "Manga canon through Chapter 1100; sustainable demonstrated version documented in the inspected profile."
        entries.append(
            {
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
                "appropriate_visual_representation": None,
                "unrelated_characters_absent": None,
                "incorrect_transformations_absent": None,
                "naruto_presentation_consistent": None,
                "usage_rights_status": "unresolved_wiki_fair_use_pending_owner_clearance",
                "usage_permission_cleared": False,
                "publication_cleared": False,
                "telegram_caching_status": "not_cached",
                "telegram_file_id": None,
            }
        )

    manifest = {
        "universe_id": "one_piece",
        "total_characters": len(entries),
        "technically_valid_candidates": tech_valid,
        "missing_or_incompatible": len(entries) - tech_valid,
        "usage_rights_cleared": 0,
        "publication_ready": 0,
        "entries": entries,
    }
    MANIFEST_OUT.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    _write_contact_sheet(manifest)
    return {
        "total_characters": manifest["total_characters"],
        "technically_valid_candidates": manifest["technically_valid_candidates"],
        "missing_or_incompatible": manifest["missing_or_incompatible"],
        "usage_rights_cleared": 0,
    }


def _write_contact_sheet(manifest: dict[str, Any]) -> None:
    cards = []
    for e in manifest["entries"]:
        img_html = (
            f'<img src="{e["candidate_image_url"]}" alt="{e["name"]}" loading="lazy" onerror="this.style.display=\'none\'" />'
            if e["candidate_image_url"]
            else '<div class="missing">No Image</div>'
        )
        dims = f'{e["width"]}×{e["height"]} · {e["mime_type"] or "?"}' if e["width"] else "No dimensions"
        tech_cls = "ok" if e["technical_validation_status"] == "technically_valid_candidate" else "warn"
        incarnation_html = str(e.get("canonical_incarnation") or "Incarnation unreviewed")
        source_html = str(e.get("source_attribution") or "")
        identity = str(e.get("identity_verification_status") or "unreviewed")
        usage = str(e.get("usage_rights_status") or "unresolved_wiki_fair_use_pending_owner_clearance")
        telegram = str(e.get("telegram_caching_status") or "not_cached")
        problem = (
            e["technical_validation_status"] != "technically_valid_candidate"
            or identity not in ("verified", "correctly_matched")
            or usage in ("unresolved_wiki_fair_use_pending_owner_clearance", "unresolved", "unknown")
            or telegram not in ("cached", "uploaded", "cached_file_id", "uploaded_file_id")
            or not e["candidate_image_url"]
        )
        cards.append(
            f"""
            <div class="card" data-problem="{str(problem).lower()}">
              <div class="thumb">{img_html}</div>
              <div class="meta">
                <div class="name">{e["name"]}</div>
                <div class="cid">{e["character_id"]}</div>
                <div class="dims">Selected incarnation: {incarnation_html}</div>
                <div class="dims">Source: <a href="{source_html}">{source_html}</a></div>
                <div class="dims">{dims}</div>
                <div class="badges">
                  <span class="badge {tech_cls}">{e["technical_validation_status"]}</span>
                  <span class="badge rights">Identity: {identity}</span>
                  <span class="badge ok">Technical: {e["technical_validation_status"]}</span>
                  <span class="badge rights">Usage: {usage}</span>
                  <span class="badge rights">Telegram: {telegram}</span>
                </div>
              </div>
            </div>"""
        )

    html = f"""<!DOCTYPE html>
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
    .thumb {{ height:180px; background:#181f2e; display:grid; place-items:center; overflow:hidden; }}
    .thumb img {{ width:100%; height:100%; object-fit:cover; }}
    .missing {{ color:#93a1b8; font-size:12px; }}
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
  <p>Technically Valid Candidates: {manifest["technically_valid_candidates"]} · Missing/Incompatible: {manifest["missing_or_incompatible"]} · Usage Rights Cleared: 0 (Public accessibility does not imply reuse clearance)</p>
  <div class="grid">{''.join(cards)}</div>
</body>
</html>"""
    CONTACT_SHEET_OUT.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    summary = collect_one_piece_artwork()
    print(json.dumps(summary, indent=2))
