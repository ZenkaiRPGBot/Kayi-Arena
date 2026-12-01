"""Build the self-contained Kayi Arena Character Description Review Studio HTML.

Reads all 414 authored & staged Naruto (236) and One Piece (178) descriptions,
sanitizes them (strictly excluding ratings, role-fit values, and numerical
evaluation data), runs automated quality-check heuristics, attaches available
artwork URLs, and writes docs/CHARACTER_DESCRIPTION_REVIEW_STUDIO.html.

Never modifies production data or auto-approves any description.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SUBMISSIONS_DIR = REPO_ROOT / "data" / "authoring" / "submissions"
BATCHES_DIR = REPO_ROOT / "data" / "authoring" / "batches"
CANDIDATES_PATH = REPO_ROOT / "data" / "audit" / "public_character_info_candidates.json"
NARUTO_MANIFEST_PATH = REPO_ROOT / "docs" / "NARUTO_DESCRIPTION_PRODUCTION_MANIFEST.json"
OP_MANIFEST_PATH = REPO_ROOT / "docs" / "ONE_PIECE_DESCRIPTION_PRODUCTION_MANIFEST.json"
OUTPUT_HTML = REPO_ROOT / "docs" / "CHARACTER_DESCRIPTION_REVIEW_STUDIO.html"

# Quality-check patterns
_FATAL_RE = re.compile(
    r"\b(baryon mode|reaper death seal|night guy|c0|self-destruct|kamikaze|fatal)\b",
    re.I,
)
_TRANSFORM_RE = re.compile(
    r"\b(gear\s*5|nika|sulong|sage mode|curse mark|tailed beast|eight gates)\b",
    re.I,
)
_POWER_SCALING_RE = re.compile(
    r"\b(unstoppable|godlike|omnipotent|almighty|invincible|unmatched|boundless|infinite|world-shaking|world-destroying|strongest in the world|strongest creature)\b",
    re.I,
)
_ANIME_GAME_RE = re.compile(
    r"\b(filler|anime-only|game-exclusive|pirate warriors|burning blood|naruto mobile|episode a)\b",
    re.I,
)
_ERA_VERSION_RE = re.compile(
    r"\b(ch\.?\s*\d+|chapter\s+\d+|war-era|post-timeskip|pre-timeskip|boruto|shippuden)\b",
    re.I,
)


def _collect_artwork_urls() -> tuple[dict[str, str], dict[str, str]]:
    """Collect public http artwork URLs from data/*.json without reading ratings."""
    by_id: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for path in sorted((REPO_ROOT / "data").glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue

        def walk(obj: Any) -> None:
            if isinstance(obj, dict):
                cid = obj.get("character_id") or obj.get("id")
                name = obj.get("name") or obj.get("display_name") or obj.get("character_name")
                img = obj.get("image")
                url = (
                    (img.get("url_or_ref") or img.get("url") or img.get("image_url"))
                    if isinstance(img, dict)
                    else None
                )
                url = url or obj.get("image_url") or obj.get("url_or_ref") or obj.get("selected_image_url")
                if url and isinstance(url, str) and url.startswith("http"):
                    if cid:
                        by_id.setdefault(str(cid), url)
                    if name:
                        by_name.setdefault(str(name).strip().lower(), url)
                for val in obj.values():
                    walk(val)
            elif isinstance(obj, list):
                for val in obj:
                    walk(val)

        walk(payload)
    return by_id, by_name


def _compute_quality_flags(
    desc: str,
    notes: str,
    missing_info: list[str],
    unresolved: list[str],
) -> list[dict[str, str]]:
    flags: list[dict[str, str]] = []
    words = len(desc.split())
    if words < 15 or words > 30:
        flags.append({"code": "word_count", "label": f"Word count ({words}) outside 15–30", "severity": "warn"})
    if _FATAL_RE.search(desc):
        m = ", ".join(sorted({x.lower() for x in _FATAL_RE.findall(desc)}))
        flags.append({"code": "fatal_tech", "label": f"Fatal/high-risk term: {m}", "severity": "review"})
    if _TRANSFORM_RE.search(desc):
        m = ", ".join(sorted({x.lower() for x in _TRANSFORM_RE.findall(desc)}))
        flags.append({"code": "transformation", "label": f"Transformation check: {m}", "severity": "info"})
    if _POWER_SCALING_RE.search(desc):
        m = ", ".join(sorted({x.lower() for x in _POWER_SCALING_RE.findall(desc)}))
        flags.append({"code": "power_scaling", "label": f"Power-scaling term: {m}", "severity": "warn"})
    if _ANIME_GAME_RE.search(desc):
        m = ", ".join(sorted({x.lower() for x in _ANIME_GAME_RE.findall(desc)}))
        flags.append({"code": "anime_game", "label": f"Anime/game term in text: {m}", "severity": "warn"})
    if _ERA_VERSION_RE.search(desc):
        m = ", ".join(sorted({x.lower() for x in _ERA_VERSION_RE.findall(desc)}))
        flags.append({"code": "era_leak", "label": f"Era/version term: {m}", "severity": "warn"})
    if "  " in desc or not desc.endswith("."):
        flags.append({"code": "wording", "label": "Punctuation/spacing check", "severity": "info"})
    if "excluded" in notes.lower() or "non-canon" in notes.lower():
        flags.append({"code": "exclusion_applied", "label": "Canon exclusion applied in notes", "severity": "info"})
    if missing_info or unresolved or "sparse" in notes.lower():
        flags.append({"code": "incarnation_sparse", "label": "Sparse evidence / incarnation caveat", "severity": "info"})
    return flags


def build_studio_data() -> list[dict[str, Any]]:
    by_id_img, by_name_img = _collect_artwork_urls()
    candidates_doc = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8"))
    staged_map: dict[str, dict[str, Any]] = {}
    for key in ("naruto_candidates", "one_piece_candidates"):
        for row in candidates_doc.get(key, []):
            staged_map[row["character_id"]] = row

    naruto_manifest = json.loads(NARUTO_MANIFEST_PATH.read_text(encoding="utf-8"))
    op_manifest = json.loads(OP_MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest_batches: dict[str, dict[str, Any]] = {}
    for b in naruto_manifest.get("batches", []) + op_manifest.get("batches", []):
        manifest_batches[b["batch_id"]] = b

    records: list[dict[str, Any]] = []
    for sub_path in sorted(SUBMISSIONS_DIR.glob("*-verified.json")):
        sub = json.loads(sub_path.read_text(encoding="utf-8"))
        batch_id = sub["batch_id"]
        universe = sub["universe"]
        batch_path = BATCHES_DIR / f"{batch_id}.json"
        batch_data = json.loads(batch_path.read_text(encoding="utf-8"))
        batch_chars = {c["character_id"]: c for c in batch_data.get("characters", [])}
        m_batch = manifest_batches.get(batch_id, {})

        # Determine author vs independent verification cleanly
        if universe == "naruto" and batch_id in ("naruto-desc-batch-001", "naruto-desc-batch-002"):
            author_verif = "claude_authored"
            indep_verif = "independently_verified"
        elif universe == "naruto":
            author_verif = "directly_authored_and_verified"
            indep_verif = "pending_owner_or_external_audit"
        else:
            author_verif = m_batch.get("author_verification", "directly_authored_and_verified")
            indep_verif = m_batch.get("independent_verification", "pending_owner_or_external_audit")

        for item in sub.get("submissions", []):
            cid = item["character_id"]
            cname = item["character_name"]
            desc = item["proposed_description"]
            notes = item.get("verification_notes", "")
            refs = item.get("supporting_references", [])
            unresolved = item.get("unresolved_claims", [])
            b_char = batch_chars.get(cid, {})
            staged = staged_map.get(cid, {})
            missing_info = b_char.get("missing_information", [])
            artwork_url = by_id_img.get(cid) or by_name_img.get(cname.strip().lower()) or ""

            records.append(
                {
                    "character_id": cid,
                    "character_name": cname,
                    "universe": universe,
                    "universe_label": "Naruto" if universe == "naruto" else "One Piece",
                    "batch_id": batch_id,
                    "profile_type": b_char.get("character_profile_type", "combatant"),
                    "publication_status": b_char.get("publication_status", "unpublished_audited" if universe == "one_piece" else "staged"),
                    "approved": bool(staged.get("approved", False)),
                    "staged_status": staged.get("verification_status", "verified_pending_approval"),
                    "author_verification": author_verif,
                    "independent_verification": indep_verif,
                    "canonical_incarnation": b_char.get("selected_canonical_incarnation", ""),
                    "proposed_description": desc,
                    "word_count": len(desc.split()),
                    "supporting_references": refs,
                    "verification_notes": notes,
                    "unresolved_claims": unresolved,
                    "artwork_url": artwork_url,
                    "quality_flags": _compute_quality_flags(desc, notes, missing_info, unresolved),
                }
            )
    return records


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Kayi Arena — Character Description Review Studio</title>
  <style>
    :root {
      --bg: #0b0e14;
      --surface: #121722;
      --surface-2: #181f2e;
      --surface-3: #1e2738;
      --border: #283247;
      --text: #e6ecf5;
      --muted: #93a1b8;
      --gold: #eab308;
      --gold-soft: rgba(234, 179, 8, 0.14);
      --green: #22c55e;
      --green-soft: rgba(34, 197, 94, 0.14);
      --amber: #f59e0b;
      --amber-soft: rgba(245, 158, 11, 0.14);
      --red: #ef4444;
      --red-soft: rgba(239, 68, 68, 0.14);
      --blue: #3b82f6;
      --blue-soft: rgba(59, 130, 246, 0.14);
      --tg-bg: #17212b;
      --tg-card: #182533;
      --tg-border: #243447;
      --tg-btn: #2b5278;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    header {
      position: sticky;
      top: 0;
      z-index: 30;
      background: rgba(11, 14, 20, 0.94);
      backdrop-filter: blur(10px);
      border-bottom: 1px solid var(--border);
      padding: 14px 20px;
    }
    .header-top {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      max-width: 1480px;
      margin: 0 auto;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 10px;
    }
    .brand-mark {
      width: 34px;
      height: 34px;
      border-radius: 9px;
      background: linear-gradient(135deg, #eab308, #b45309);
      color: #0b0e14;
      font-weight: 800;
      display: grid;
      place-items: center;
      font-size: 16px;
    }
    .brand h1 {
      margin: 0;
      font-size: 17px;
      letter-spacing: 0.02em;
    }
    .brand p {
      margin: 0;
      font-size: 12px;
      color: var(--muted);
    }
    .header-actions {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }
    .btn {
      border: 1px solid var(--border);
      background: var(--surface-2);
      color: var(--text);
      padding: 7px 12px;
      border-radius: 8px;
      font-size: 13px;
      font-weight: 600;
      cursor: pointer;
      transition: 0.15s ease;
    }
    .btn:hover { background: var(--surface-3); border-color: #3a4866; }
    .btn-primary { background: var(--blue-soft); border-color: rgba(59,130,246,0.45); color: #93c5fd; }
    .btn-primary:hover { background: rgba(59,130,246,0.25); }
    .btn-approve { background: var(--green-soft); border-color: rgba(34,197,94,0.45); color: #86efac; }
    .btn-revision { background: var(--amber-soft); border-color: rgba(245,158,11,0.45); color: #fcd34d; }
    .btn-flag { background: var(--red-soft); border-color: rgba(239,68,68,0.45); color: #fca5a5; }
    .btn.active-decision { box-shadow: 0 0 0 2px currentColor; }

    .container {
      max-width: 1480px;
      margin: 0 auto;
      padding: 16px 20px 40px;
    }
    .stats-bar {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(145px, 1fr));
      gap: 10px;
      margin-bottom: 14px;
    }
    .stat-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
    }
    .stat-label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: var(--muted); }
    .stat-val { font-size: 20px; font-weight: 700; margin-top: 2px; }
    .tabs {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-bottom: 12px;
    }
    .tab-btn {
      padding: 8px 14px;
      border-radius: 9px;
      border: 1px solid var(--border);
      background: var(--surface);
      color: var(--muted);
      font-weight: 600;
      font-size: 13px;
      cursor: pointer;
    }
    .tab-btn.active {
      background: var(--gold-soft);
      border-color: rgba(234,179,8,0.5);
      color: #fde047;
    }
    .controls {
      display: grid;
      grid-template-columns: 2fr 1fr 1fr 1fr 1fr;
      gap: 10px;
      margin-bottom: 16px;
    }
    @media (max-width: 1050px) {
      .controls { grid-template-columns: 1fr 1fr; }
    }
    input[type="text"], select, textarea {
      width: 100%;
      background: var(--surface);
      border: 1px solid var(--border);
      color: var(--text);
      padding: 8px 10px;
      border-radius: 8px;
      font-size: 13px;
      font-family: inherit;
    }
    input[type="text"]:focus, select:focus, textarea:focus {
      outline: none;
      border-color: var(--blue);
    }

    .workspace {
      display: grid;
      grid-template-columns: 1.15fr 0.85fr;
      gap: 16px;
      align-items: start;
    }
    @media (max-width: 1100px) {
      .workspace { grid-template-columns: 1fr; }
    }
    .card-list {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
      gap: 10px;
    }
    .char-card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 11px;
      padding: 12px;
      cursor: pointer;
      transition: 0.14s ease;
      display: flex;
      gap: 11px;
      align-items: flex-start;
    }
    .char-card:hover { border-color: #425375; background: var(--surface-2); }
    .char-card.selected { border-color: var(--gold); box-shadow: 0 0 0 1px var(--gold); }
    .avatar {
      width: 52px;
      height: 52px;
      border-radius: 9px;
      background: var(--surface-3);
      border: 1px solid var(--border);
      flex-shrink: 0;
      overflow: hidden;
      display: grid;
      place-items: center;
      font-weight: 700;
      color: var(--gold);
      font-size: 16px;
    }
    .avatar img { width: 100%; height: 100%; object-fit: cover; display: block; }
    .card-body { min-width: 0; flex: 1; }
    .card-title-row {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 6px;
    }
    .card-name { font-weight: 700; font-size: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .card-meta { font-size: 11px; color: var(--muted); margin-top: 2px; }
    .card-desc {
      font-size: 12.5px;
      color: #cbd5e1;
      margin-top: 6px;
      display: -webkit-box;
      -webkit-line-clamp: 3;
      -webkit-box-orient: vertical;
      overflow: hidden;
    }
    .badges { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 7px; }
    .badge {
      font-size: 10.5px;
      padding: 2px 7px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--surface-2);
      color: var(--muted);
      font-weight: 600;
    }
    .badge-green { background: var(--green-soft); color: #86efac; border-color: rgba(34,197,94,0.35); }
    .badge-amber { background: var(--amber-soft); color: #fcd34d; border-color: rgba(245,158,11,0.35); }
    .badge-red { background: var(--red-soft); color: #fca5a5; border-color: rgba(239,68,68,0.35); }
    .badge-blue { background: var(--blue-soft); color: #93c5fd; border-color: rgba(59,130,246,0.35); }

    .inspector {
      position: sticky;
      top: 84px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      max-height: calc(100vh - 104px);
      overflow-y: auto;
    }
    .inspector-head {
      display: flex;
      gap: 14px;
      align-items: center;
      padding-bottom: 12px;
      border-bottom: 1px solid var(--border);
    }
    .inspector-avatar {
      width: 72px;
      height: 72px;
      border-radius: 12px;
      background: var(--surface-3);
      border: 1px solid var(--border);
      overflow: hidden;
      display: grid;
      place-items: center;
      font-size: 22px;
      font-weight: 800;
      color: var(--gold);
      flex-shrink: 0;
    }
    .inspector-avatar img { width: 100%; height: 100%; object-fit: cover; }
    .section-title {
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--muted);
      margin: 14px 0 6px;
      font-weight: 700;
    }
    .desc-box {
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 9px;
      padding: 11px 12px;
      font-size: 14px;
    }
    .tg-grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 10px;
    }
    @media (max-width: 680px) {
      .tg-grid { grid-template-columns: 1fr; }
    }
    .tg-card {
      background: var(--tg-bg);
      border: 1px solid var(--tg-border);
      border-radius: 11px;
      overflow: hidden;
      font-size: 12.5px;
    }
    .tg-card-header {
      background: #101923;
      padding: 6px 10px;
      font-size: 11px;
      color: #7da3c9;
      font-weight: 700;
      border-bottom: 1px solid var(--tg-border);
    }
    .tg-card-body { padding: 10px; white-space: pre-wrap; }
    .tg-sep { color: #5f7994; letter-spacing: -1px; }
    .tg-btn-row {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 4px;
      padding: 0 8px 8px;
    }
    .tg-inline-btn {
      background: var(--tg-btn);
      color: #e6f0fa;
      text-align: center;
      padding: 5px;
      border-radius: 6px;
      font-size: 11px;
      font-weight: 600;
    }
    .decision-bar {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
      margin-top: 8px;
    }
    .collapsible {
      background: var(--surface-2);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      margin-top: 10px;
    }
    .collapsible summary {
      cursor: pointer;
      font-size: 12px;
      font-weight: 600;
      color: #cbd5e1;
    }
    .ref-list { margin: 6px 0 0 16px; padding: 0; font-size: 12px; color: var(--muted); }
    .notice-banner {
      background: rgba(234, 179, 8, 0.08);
      border: 1px solid rgba(234, 179, 8, 0.3);
      color: #fde68a;
      border-radius: 9px;
      padding: 8px 12px;
      font-size: 12px;
      margin-bottom: 12px;
    }
  </style>
</head>
<body>
  <header>
    <div class="header-top">
      <div class="brand">
        <div class="brand-mark">K</div>
        <div>
          <h1>Kayi Arena — Character Description Review Studio</h1>
          <p>414 Staged Descriptions (236 Naruto · 178 One Piece) · Ratings &amp; Role-Fit Excluded · Non-Publishing Review Mode</p>
        </div>
      </div>
      <div class="header-actions">
        <button class="btn btn-primary" id="exportBtn">Export Decisions JSON</button>
        <button class="btn" id="resetBtn">Reset Local Progress</button>
      </div>
    </div>
  </header>

  <div class="container">
    <div class="notice-banner">
      <strong>Safety Gate Active:</strong> Owner decisions are saved locally in your browser (<code>localStorage</code>) and exported as a read-only JSON file. Exporting never modifies production files or auto-publishes descriptions.
    </div>

    <div class="stats-bar" id="statsBar"></div>

    <div class="tabs" id="universeTabs">
      <button class="tab-btn active" data-universe="naruto">Naruto (236)</button>
      <button class="tab-btn" data-universe="one_piece">One Piece (178)</button>
      <button class="tab-btn" data-universe="all">All (414)</button>
    </div>

    <div class="controls">
      <input type="text" id="searchInput" placeholder="Search character name or ID..." />
      <select id="sortSelect">
        <option value="az">Sort: Name A–Z</option>
        <option value="za">Sort: Name Z–A</option>
        <option value="batch">Sort: Batch Order</option>
        <option value="wc_desc">Sort: Word Count High–Low</option>
      </select>
      <select id="batchSelect">
        <option value="all">All Batches</option>
      </select>
      <select id="statusSelect">
        <option value="all">All Verification / Review States</option>
        <option value="owner_pending">Owner: Pending Review</option>
        <option value="owner_approved">Owner: Approved</option>
        <option value="owner_revision_requested">Owner: Revision Requested</option>
        <option value="owner_flagged_for_research">Owner: Flagged for Research</option>
        <option value="indep_verified">Independent Audit: Verified</option>
        <option value="indep_pending">Independent Audit: Pending</option>
      </select>
      <select id="qualitySelect">
        <option value="all">Quality Checks: All</option>
        <option value="any_flag">Any Quality Flag</option>
        <option value="fatal_tech">Excluded Fatal / High-Risk</option>
        <option value="transformation">Transformation Check</option>
        <option value="power_scaling">Power-Scaling / Wording</option>
        <option value="anime_game">Anime / Game Exclusion Note</option>
        <option value="incarnation_sparse">Incarnation / Sparse Evidence</option>
      </select>
    </div>

    <div class="workspace">
      <div>
        <div style="font-size:12px; color:var(--muted); margin-bottom:8px;" id="resultCount"></div>
        <div class="card-list" id="cardList"></div>
      </div>

      <aside class="inspector" id="inspector">
        <div style="color:var(--muted); font-size:13px;">Select a character card to inspect.</div>
      </aside>
    </div>
  </div>

  <script>
    const CATALOGUE = __CATALOGUE_JSON__;
    const STORAGE_KEY = "kayi_arena_desc_review_studio_v1";

    let state = {
      universe: "naruto",
      search: "",
      sort: "az",
      batch: "all",
      status: "all",
      quality: "all",
      selectedId: CATALOGUE[0]?.character_id || null,
      decisions: loadDecisions(),
    };

    function loadDecisions() {
      try {
        const raw = localStorage.getItem(STORAGE_KEY);
        return raw ? JSON.parse(raw) : {};
      } catch {
        return {};
      }
    }

    function saveDecisions() {
      try {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(state.decisions));
      } catch {}
    }

    function escapeHtml(str) {
      return String(str || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
    }

    function initials(name) {
      return (name || "?").split(/\s+/).slice(0, 2).map(w => w[0] || "").join("").toUpperCase();
    }

    function getDecision(cid) {
      return state.decisions[cid] || { decision: "pending", note: "", suggested_description: "", updated_at: null };
    }

    function setDecision(cid, decision, note = null, suggested = null) {
      const prev = getDecision(cid);
      state.decisions[cid] = {
        decision,
        note: note !== null ? note : prev.note,
        suggested_description: suggested !== null ? suggested : prev.suggested_description,
        updated_at: new Date().toISOString(),
      };
      saveDecisions();
      render();
    }

    function populateBatches() {
      const select = document.getElementById("batchSelect");
      const batches = Array.from(new Set(
        CATALOGUE.filter(c => state.universe === "all" || c.universe === state.universe).map(c => c.batch_id)
      )).sort();
      const prev = state.batch;
      select.innerHTML = `<option value="all">All Batches (${batches.length})</option>` +
        batches.map(b => `<option value="${b}">${b}</option>`).join("");
      state.batch = batches.includes(prev) ? prev : "all";
      select.value = state.batch;
    }

    function filterRecords() {
      const q = state.search.trim().toLowerCase();
      let list = CATALOGUE.filter(c => {
        if (state.universe !== "all" && c.universe !== state.universe) return false;
        if (state.batch !== "all" && c.batch_id !== state.batch) return false;
        if (q && !c.character_name.toLowerCase().includes(q) && !c.character_id.toLowerCase().includes(q)) return false;
        const d = getDecision(c.character_id).decision;
        if (state.status === "owner_pending" && d !== "pending") return false;
        if (state.status === "owner_approved" && d !== "approved") return false;
        if (state.status === "owner_revision_requested" && d !== "revision_requested") return false;
        if (state.status === "owner_flagged_for_research" && d !== "flagged_for_research") return false;
        if (state.status === "indep_verified" && c.independent_verification !== "independently_verified") return false;
        if (state.status === "indep_pending" && c.independent_verification === "independently_verified") return false;
        if (state.quality === "any_flag" && c.quality_flags.length === 0) return false;
        if (state.quality === "fatal_tech" && !c.quality_flags.some(f => f.code === "fatal_tech")) return false;
        if (state.quality === "transformation" && !c.quality_flags.some(f => f.code === "transformation")) return false;
        if (state.quality === "power_scaling" && !c.quality_flags.some(f => ["power_scaling", "wording", "word_count", "era_leak"].includes(f.code))) return false;
        if (state.quality === "anime_game" && !c.quality_flags.some(f => ["anime_game", "exclusion_applied"].includes(f.code))) return false;
        if (state.quality === "incarnation_sparse" && !c.quality_flags.some(f => f.code === "incarnation_sparse")) return false;
        return true;
      });
      if (state.sort === "az") list.sort((a, b) => a.character_name.localeCompare(b.character_name));
      else if (state.sort === "za") list.sort((a, b) => b.character_name.localeCompare(a.character_name));
      else if (state.sort === "batch") list.sort((a, b) => a.batch_id.localeCompare(b.batch_id) || a.character_name.localeCompare(b.character_name));
      else if (state.sort === "wc_desc") list.sort((a, b) => b.word_count - a.word_count || a.character_name.localeCompare(b.character_name));
      return list;
    }

    function renderStats() {
      const scope = CATALOGUE.filter(c => state.universe === "all" || c.universe === state.universe);
      let approved = 0, rev = 0, flagged = 0, pending = 0, qFlagged = 0;
      for (const c of scope) {
        const d = getDecision(c.character_id).decision;
        if (d === "approved") approved++;
        else if (d === "revision_requested") rev++;
        else if (d === "flagged_for_research") flagged++;
        else pending++;
        if (c.quality_flags.length > 0) qFlagged++;
      }
      document.getElementById("statsBar").innerHTML = `
        <div class="stat-card"><div class="stat-label">In Scope</div><div class="stat-val">${scope.length}</div></div>
        <div class="stat-card"><div class="stat-label">Approved</div><div class="stat-val" style="color:var(--green)">${approved}</div></div>
        <div class="stat-card"><div class="stat-label">Revision Req</div><div class="stat-val" style="color:var(--amber)">${rev}</div></div>
        <div class="stat-card"><div class="stat-label">Flagged</div><div class="stat-val" style="color:var(--red)">${flagged}</div></div>
        <div class="stat-card"><div class="stat-label">Pending Owner</div><div class="stat-val">${pending}</div></div>
        <div class="stat-card"><div class="stat-label">Quality Notices</div><div class="stat-val" style="color:var(--blue)">${qFlagged}</div></div>
      `;
    }

    function decisionBadge(decision) {
      if (decision === "approved") return `<span class="badge badge-green">Approved</span>`;
      if (decision === "revision_requested") return `<span class="badge badge-amber">Revision</span>`;
      if (decision === "flagged_for_research") return `<span class="badge badge-red">Flagged</span>`;
      return `<span class="badge">Pending</span>`;
    }

    function avatarHtml(c, cls) {
      const fallback = escapeHtml(initials(c.character_name));
      if (!c.artwork_url) return `<div class="${cls}">${fallback}</div>`;
      return `<div class="${cls}"><img src="${escapeHtml(c.artwork_url)}" alt="${escapeHtml(c.character_name)}" onerror="this.parentElement.textContent='${fallback}'" /></div>`;
    }

    function renderCards(list) {
      document.getElementById("resultCount").textContent = `Showing ${list.length} character(s)`;
      if (!list.length) {
        document.getElementById("cardList").innerHTML = `<div style="color:var(--muted); padding:20px;">No characters match the active filters.</div>`;
        return;
      }
      if (!list.some(c => c.character_id === state.selectedId)) {
        state.selectedId = list[0].character_id;
      }
      document.getElementById("cardList").innerHTML = list.map(c => {
        const d = getDecision(c.character_id);
        const sel = c.character_id === state.selectedId ? "selected" : "";
        const indepBadge = c.independent_verification === "independently_verified"
          ? `<span class="badge badge-blue">Indep. Verified</span>`
          : `<span class="badge">Author Verified</span>`;
        const qBadge = c.quality_flags.length
          ? `<span class="badge badge-amber">${c.quality_flags.length} check(s)</span>`
          : "";
        return `
          <div class="char-card ${sel}" data-cid="${escapeHtml(c.character_id)}">
            ${avatarHtml(c, "avatar")}
            <div class="card-body">
              <div class="card-title-row">
                <div class="card-name">${escapeHtml(c.character_name)}</div>
                <span class="badge">${c.word_count}w</span>
              </div>
              <div class="card-meta">${escapeHtml(c.universe_label)} · ${escapeHtml(c.batch_id)}</div>
              <div class="card-desc">${escapeHtml(c.proposed_description)}</div>
              <div class="badges">
                ${decisionBadge(d.decision)}
                ${indepBadge}
                ${qBadge}
              </div>
            </div>
          </div>
        `;
      }).join("");

      document.querySelectorAll(".char-card").forEach(el => {
        el.addEventListener("click", () => {
          state.selectedId = el.getAttribute("data-cid");
          render();
        });
      });
    }

    function renderInspector() {
      const c = CATALOGUE.find(x => x.character_id === state.selectedId);
      const panel = document.getElementById("inspector");
      if (!c) {
        panel.innerHTML = `<div style="color:var(--muted);">Select a character to inspect.</div>`;
        return;
      }
      const d = getDecision(c.character_id);
      const activeDesc = (d.suggested_description && d.suggested_description.trim()) ? d.suggested_description.trim() : c.proposed_description;
      const flagsHtml = c.quality_flags.length
        ? c.quality_flags.map(f => `<span class="badge ${f.severity === "warn" ? "badge-amber" : f.severity === "review" ? "badge-red" : "badge-blue"}">${escapeHtml(f.label)}</span>`).join(" ")
        : `<span class="badge badge-green">No automated quality flags</span>`;

      panel.innerHTML = `
        <div class="inspector-head">
          ${avatarHtml(c, "inspector-avatar")}
          <div style="min-width:0; flex:1;">
            <div style="font-size:18px; font-weight:800;">${escapeHtml(c.character_name)}</div>
            <div style="font-size:12px; color:var(--muted); margin-top:2px;">
              <code>${escapeHtml(c.character_id)}</code> · ${escapeHtml(c.universe_label)} · ${escapeHtml(c.batch_id)}
            </div>
            <div class="badges" style="margin-top:6px;">
              <span class="badge">${c.word_count} words</span>
              <span class="badge">${escapeHtml(c.publication_status)}</span>
              <span class="badge">${c.approved ? "approved: true" : "approved: false"}</span>
            </div>
          </div>
        </div>

        <div class="section-title">Proposed Public Description</div>
        <div class="desc-box">${escapeHtml(c.proposed_description)}</div>

        <div class="section-title">Verification Separation</div>
        <div class="badges">
          <span class="badge badge-blue">Author Verification: ${escapeHtml(c.author_verification)}</span>
          <span class="badge ${c.independent_verification === "independently_verified" ? "badge-green" : "badge-amber"}">Independent Audit: ${escapeHtml(c.independent_verification)}</span>
          ${decisionBadge(d.decision)}
        </div>

        <div class="section-title">Automated Quality Checks</div>
        <div class="badges">${flagsHtml}</div>

        <div class="section-title">Telegram Surface Previews (Ratings &amp; Role-Fit Hidden)</div>
        <div class="tg-grid">
          <div class="tg-card">
            <div class="tg-card-header">/info ${escapeHtml(c.character_name)}</div>
            <div class="tg-card-body"><strong>${escapeHtml(c.character_name)}</strong>
<span style="color:#94a3b8;font-size:11px;text-transform:uppercase;letter-spacing:0.06em;">${escapeHtml(c.universe_label)} · Profile Preview</span>

<span class="tg-sep">──────────</span>

${escapeHtml(activeDesc)}</div>
          </div>
          <div class="tg-card">
            <div class="tg-card-header">Arena Draft Card</div>
            <div class="tg-card-body">✦ <strong>${escapeHtml(c.character_name.toUpperCase())}</strong>

${escapeHtml(activeDesc)}

<span class="tg-sep">──────────</span>

Choose a role.

▸ <strong>Skips left:</strong> 2
▸ <strong>Time left:</strong> 95s</div>
            <div class="tg-btn-row">
              <div class="tg-inline-btn">Assign Role</div>
              <div class="tg-inline-btn">Skip</div>
            </div>
          </div>
        </div>

        <div class="section-title">Owner Review Decision</div>
        <div class="decision-bar">
          <button class="btn btn-approve ${d.decision === "approved" ? "active-decision" : ""}" id="btnApprove">Approve</button>
          <button class="btn btn-revision ${d.decision === "revision_requested" ? "active-decision" : ""}" id="btnRevision">Request Revision</button>
          <button class="btn btn-flag ${d.decision === "flagged_for_research" ? "active-decision" : ""}" id="btnFlag">Flag for Research</button>
          <button class="btn" id="btnPending">Clear</button>
        </div>

        <div style="margin-top:10px;">
          <label style="font-size:11px; color:var(--muted); display:block; margin-bottom:4px;">Owner Note (optional)</label>
          <textarea id="ownerNote" rows="2" placeholder="Add revision guidance or research question...">${escapeHtml(d.note)}</textarea>
        </div>
        <div style="margin-top:8px;">
          <label style="font-size:11px; color:var(--muted); display:block; margin-bottom:4px;">Suggested Replacement Text (optional, previews live above)</label>
          <textarea id="suggestedDesc" rows="2" placeholder="Leave blank to keep current proposed description...">${escapeHtml(d.suggested_description)}</textarea>
        </div>

        <details class="collapsible" style="margin-top:12px;">
          <summary>Canonical Incarnation &amp; Verification Notes</summary>
          <div style="font-size:12px; color:#cbd5e1; margin-top:6px;">
            <div><strong>Incarnation:</strong> ${escapeHtml(c.canonical_incarnation)}</div>
            <div style="margin-top:4px;"><strong>Verification Notes:</strong> ${escapeHtml(c.verification_notes)}</div>
          </div>
        </details>

        <details class="collapsible">
          <summary>Supporting References (${c.supporting_references.length})</summary>
          <ul class="ref-list">
            ${c.supporting_references.map(r => `<li>${escapeHtml(r)}</li>`).join("")}
          </ul>
        </details>
      `;

      document.getElementById("btnApprove").onclick = () => setDecision(c.character_id, "approved");
      document.getElementById("btnRevision").onclick = () => setDecision(c.character_id, "revision_requested");
      document.getElementById("btnFlag").onclick = () => setDecision(c.character_id, "flagged_for_research");
      document.getElementById("btnPending").onclick = () => setDecision(c.character_id, "pending");

      document.getElementById("ownerNote").oninput = (e) => {
        const cur = getDecision(c.character_id);
        state.decisions[c.character_id] = { ...cur, note: e.target.value, updated_at: new Date().toISOString() };
        saveDecisions();
      };
      document.getElementById("suggestedDesc").oninput = (e) => {
        const cur = getDecision(c.character_id);
        state.decisions[c.character_id] = { ...cur, suggested_description: e.target.value, updated_at: new Date().toISOString() };
        saveDecisions();
      };
    }

    function render() {
      renderStats();
      const filtered = filterRecords();
      renderCards(filtered);
      renderInspector();
    }

    document.querySelectorAll("#universeTabs .tab-btn").forEach(btn => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("#universeTabs .tab-btn").forEach(b => b.classList.remove("active"));
        btn.classList.add("active");
        state.universe = btn.getAttribute("data-universe");
        populateBatches();
        render();
      });
    });

    document.getElementById("searchInput").addEventListener("input", e => { state.search = e.target.value; render(); });
    document.getElementById("sortSelect").addEventListener("change", e => { state.sort = e.target.value; render(); });
    document.getElementById("batchSelect").addEventListener("change", e => { state.batch = e.target.value; render(); });
    document.getElementById("statusSelect").addEventListener("change", e => { state.status = e.target.value; render(); });
    document.getElementById("qualitySelect").addEventListener("change", e => { state.quality = e.target.value; render(); });

    document.getElementById("exportBtn").addEventListener("click", () => {
      const decisionsList = CATALOGUE
        .map(c => {
          const d = getDecision(c.character_id);
          return {
            character_id: c.character_id,
            character_name: c.character_name,
            universe: c.universe,
            batch_id: c.batch_id,
            decision: d.decision,
            owner_note: d.note || "",
            suggested_description: d.suggested_description || "",
            reviewed_at: d.updated_at,
          };
        })
        .filter(x => x.decision !== "pending" || x.owner_note || x.suggested_description);

      const payload = {
        schema_version: "1.0.0",
        exported_at: new Date().toISOString(),
        auto_publish: false,
        catalogue_total: CATALOGUE.length,
        summary: {
          approved: decisionsList.filter(x => x.decision === "approved").length,
          revision_requested: decisionsList.filter(x => x.decision === "revision_requested").length,
          flagged_for_research: decisionsList.filter(x => x.decision === "flagged_for_research").length,
          total_exported: decisionsList.length,
        },
        decisions: decisionsList,
      };
      const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `kayi_arena_description_review_decisions_${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
    });

    document.getElementById("resetBtn").addEventListener("click", () => {
      if (confirm("Clear all local review decisions stored in this browser?")) {
        state.decisions = {};
        saveDecisions();
        render();
      }
    });

    populateBatches();
    render();
  </script>
</body>
</html>
"""


def build_review_studio(output_path: Path = OUTPUT_HTML) -> dict[str, int]:
    records = build_studio_data()
    # Escape </script> defensively if ever present
    json_blob = json.dumps(records, ensure_ascii=False).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__CATALOGUE_JSON__", json_blob)
    output_path.write_text(html, encoding="utf-8")
    return {
        "total": len(records),
        "naruto": sum(1 for r in records if r["universe"] == "naruto"),
        "one_piece": sum(1 for r in records if r["universe"] == "one_piece"),
        "with_artwork": sum(1 for r in records if r["artwork_url"]),
    }


if __name__ == "__main__":
    summary = build_review_studio()
    print(json.dumps(summary, indent=2))
