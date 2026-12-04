"""Local browser-based review interface for Kayi Character Studio V1."""

from __future__ import annotations

import json
import os
import webbrowser
from pathlib import Path
from typing import Any

from aiohttp import web

from tools.character_studio.engine import (
    DATA_DIR,
    RESEARCH_MODES,
    export_approved_bundle,
    list_jobs,
    load_job,
    load_studio_config,
    recompute_candidate_scoring,
    run_research_job,
    save_job,
    save_studio_config,
    validate_artwork_url,
)
from tools.character_studio.providers import GeminiProvider, MockResearchProvider

_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>Kayi Character Studio — V1</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; }
  header { background: #1e293b; padding: 14px 20px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #334155; }
  .wrap { display: grid; grid-template-columns: 320px 1fr; gap: 16px; padding: 16px; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 14px; margin-bottom: 12px; }
  input, select, textarea, button { background: #0f172a; color: #e2e8f0; border: 1px solid #475569; border-radius: 6px; padding: 6px 8px; font-size: 13px; }
  button { cursor: pointer; background: #2563eb; border-color: #2563eb; font-weight: 600; }
  button.sec { background: #334155; border-color: #475569; }
  button.ok { background: #16a34a; border-color: #16a34a; }
  button.bad { background: #dc2626; border-color: #dc2626; }
  .row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 8px; }
  .cand { padding: 8px; border: 1px solid #334155; border-radius: 6px; margin-bottom: 6px; cursor: pointer; }
  .cand.active { border-color: #38bdf8; background: #0f172a; }
  .badge { font-size: 11px; padding: 2px 6px; border-radius: 4px; background: #334155; }
  img.prev { max-width: 240px; max-height: 160px; border-radius: 6px; border: 1px solid #475569; }
</style>
</head>
<body>
<header>
  <strong>⚔️ Kayi Character Studio — V1</strong>
  <span id="usage" class="badge">Requests: 0 | Tokens: 0</span>
</header>
<div class="wrap">
  <div>
    <div class="card">
      <h3>⚙️ Provider & Key</h3>
      <div class="row">
        <select id="provider"><option value="gemini">Gemini API</option><option value="mock">Mock (Offline)</option></select>
        <input id="model" value="gemini-2.5-flash" placeholder="Model" style="width:140px"/>
      </div>
      <div class="row">
        <input id="apiKey" type="password" placeholder="Gemini API Key (saved locally)" style="width:100%"/>
      </div>
      <button onclick="saveCfg()">Save Local Config</button>
    </div>
    <div class="card">
      <h3>🔬 Research Job</h3>
      <div class="row">
        <input id="univ" value="one_piece" placeholder="Universe (e.g. one_piece)" style="width:130px"/>
        <input id="batch" type="number" value="5" min="1" max="20" style="width:60px"/>
      </div>
      <div class="row">
        <select id="mode" style="width:100%">
          <option value="discover_missing">Discover Missing Characters</option>
          <option value="reevaluate_held">Reevaluate Held Characters</option>
          <option value="research_character">Research Individual Character</option>
          <option value="research_universe">Research New Universe</option>
          <option value="generate_descriptions">Generate Missing Descriptions</option>
          <option value="find_artwork">Find / Replace Artwork</option>
        </select>
      </div>
      <div class="row"><input id="target" placeholder="Optional target name / query" style="width:100%"/></div>
      <div class="row">
        <button onclick="startJob()">Run Research</button>
        <button class="sec" onclick="bulkApprove()">Bulk Approve Valid</button>
        <button class="ok" onclick="exportBundle()">Export Bundle</button>
      </div>
    </div>
    <div class="card">
      <h3>📋 Candidates</h3>
      <input id="search" placeholder="Search candidates..." oninput="renderList()" style="width:100%;margin-bottom:8px"/>
      <div id="list"></div>
    </div>
  </div>
  <div>
    <div id="detail" class="card">Select or run a research job to review candidates.</div>
  </div>
</div>
<script>
let job = null, selIdx = -1;
async function api(path, body) {
  const r = await fetch(path, body ? {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)} : {});
  return r.json();
}
async function loadInit() {
  const cfg = await api('/api/config');
  document.getElementById('provider').value = cfg.provider || 'gemini';
  document.getElementById('model').value = cfg.model || 'gemini-2.5-flash';
  const jobs = await api('/api/jobs');
  if (jobs.length) { job = jobs[0]; selIdx = job.candidates.length ? 0 : -1; renderAll(); }
}
async function saveCfg() {
  await api('/api/config', {provider: provider.value, model: model.value, api_key: apiKey.value});
  alert('Saved locally.');
}
async function startJob() {
  job = await api('/api/run', {universe_id: univ.value, mode: mode.value, batch_size: +batch.value, target_query: target.value});
  selIdx = job.candidates.length ? 0 : -1;
  renderAll();
}
function renderAll() {
  if (!job) return;
  document.getElementById('usage').textContent = `Requests: ${job.api_usage.requests} | Tokens: ${job.api_usage.total_tokens}`;
  renderList();
  renderDetail();
}
function renderList() {
  const q = document.getElementById('search').value.toLowerCase();
  const el = document.getElementById('list'); el.innerHTML = '';
  if (!job) return;
  job.candidates.forEach((c, i) => {
    if (q && !c.name.toLowerCase().includes(q) && !c.character_id.toLowerCase().includes(q)) return;
    const d = document.createElement('div');
    d.className = 'cand' + (i === selIdx ? ' active' : '');
    d.innerHTML = `<strong>${c.name}</strong> <span class="badge">${c.review_status}</span><br><small>${c.rarity} · P${c.power}</small>`;
    d.onclick = () => { selIdx = i; renderList(); renderDetail(); };
    el.appendChild(d);
  });
}
function renderDetail() {
  const el = document.getElementById('detail');
  if (!job || selIdx < 0 || !job.candidates[selIdx]) { el.innerHTML = 'No candidate selected.'; return; }
  const c = job.candidates[selIdx];
  el.innerHTML = `
    <h2>${c.name} <span class="badge">${c.character_id}</span> <span class="badge">${c.rarity}</span></h2>
    <div class="row">
      <button class="ok" onclick="setStatus('approved')">Approve</button>
      <button class="bad" onclick="setStatus('rejected')">Reject</button>
      <button class="sec" onclick="setStatus('held')">Hold</button>
    </div>
    <p><strong>Incarnation:</strong> <input id="e_ver" value="${c.canonical_version}"/> <strong>Power:</strong> <input id="e_pwr" type="number" min="1" max="5" value="${c.power}" style="width:55px"/></p>
    <p><strong>Description:</strong><br><textarea id="e_desc" rows="3" style="width:100%">${c.description}</textarea></p>
    <p><strong>Artwork URL:</strong> <input id="e_art" value="${c.selected_artwork_url}" style="width:70%"/> <button class="sec" onclick="valArt()">Validate</button></p>
    ${c.selected_artwork_url ? `<img class="prev" src="${c.selected_artwork_url}"/>` : ''}
    <p><strong>Validation Issues:</strong> ${c.validation_issues.length ? c.validation_issues.join(', ') : 'None'}</p>
    <button onclick="saveCand()">Save Edits & Recalculate</button>
  `;
}
async function setStatus(st) {
  job = await api('/api/candidate/status', {job_id: job.job_id, index: selIdx, status: st});
  renderAll();
}
async function saveCand() {
  job = await api('/api/candidate/update', {job_id: job.job_id, index: selIdx, canonical_version: e_ver.value, power: +e_pwr.value, description: e_desc.value, selected_artwork_url: e_art.value});
  renderAll();
}
async function valArt() {
  const res = await api('/api/artwork/validate', {job_id: job.job_id, index: selIdx, url: e_art.value});
  job = res.job; renderAll();
  alert(res.validation.valid ? 'Artwork valid!' : 'Invalid: ' + res.validation.error);
}
async function bulkApprove() {
  if (!job) return;
  job = await api('/api/bulk_approve', {job_id: job.job_id});
  renderAll();
}
async function exportBundle() {
  if (!job) return;
  const res = await api('/api/export', {job_id: job.job_id});
  alert(`Exported ${res.count} approved character(s) to ${res.path}`);
}
loadInit();
</script>
</body>
</html>
"""


def create_studio_app() -> web.Application:
    app = web.Application()

    async def index(_req: web.Request) -> web.Response:
        return web.Response(text=_HTML, content_type="text/html")

    async def get_config(_req: web.Request) -> web.Response:
        cfg = dict(load_studio_config())
        cfg["api_key"] = "***" if cfg.get("api_key") else ""
        return web.json_response(cfg)

    async def post_config(req: web.Request) -> web.Response:
        body = await req.json()
        cur = load_studio_config()
        if body.get("api_key"):
            cur["api_key"] = str(body["api_key"]).strip()
        cur["provider"] = str(body.get("provider") or cur.get("provider") or "gemini")
        cur["model"] = str(body.get("model") or cur.get("model") or "gemini-2.5-flash")
        save_studio_config(cur)
        return web.json_response({"ok": True})

    async def get_jobs(_req: web.Request) -> web.Response:
        return web.json_response([j.to_dict() for j in list_jobs()])

    async def post_run(req: web.Request) -> web.Response:
        body = await req.json()
        cfg = load_studio_config()
        api_key = cfg.get("api_key") or os.environ.get("GEMINI_API_KEY", "")
        if cfg.get("provider") == "mock":
            provider = MockResearchProvider()
        else:
            provider = GeminiProvider(api_key=api_key, model=cfg.get("model", "gemini-2.5-flash"))
        job = await run_research_job(
            provider,
            universe_id=str(body.get("universe_id") or "one_piece"),
            mode=str(body.get("mode") or "discover_missing"),
            batch_size=int(body.get("batch_size") or 5),
            target_query=str(body.get("target_query") or ""),
        )
        return web.json_response(job.to_dict())

    async def post_status(req: web.Request) -> web.Response:
        body = await req.json()
        job = load_job(str(body["job_id"]))
        if job is None:
            raise web.HTTPNotFound()
        idx = int(body["index"])
        job.candidates[idx].review_status = str(body["status"])
        save_job(job)
        return web.json_response(job.to_dict())

    async def post_update(req: web.Request) -> web.Response:
        body = await req.json()
        job = load_job(str(body["job_id"]))
        if job is None:
            raise web.HTTPNotFound()
        c = job.candidates[int(body["index"])]
        c.canonical_version = str(body.get("canonical_version") or c.canonical_version)
        c.power = int(body.get("power") or c.power)
        c.description = str(body.get("description") or c.description)
        c.selected_artwork_url = str(body.get("selected_artwork_url") or c.selected_artwork_url)
        recompute_candidate_scoring(c)
        save_job(job)
        return web.json_response(job.to_dict())

    async def post_val_art(req: web.Request) -> web.Response:
        body = await req.json()
        job = load_job(str(body["job_id"]))
        if job is None:
            raise web.HTTPNotFound()
        c = job.candidates[int(body["index"])]
        val = await validate_artwork_url(str(body.get("url") or ""))
        c.selected_artwork_url = str(val.get("url") or c.selected_artwork_url)
        c.artwork_technical_valid = bool(val.get("valid"))
        c.artwork_checksum = str(val.get("sha256") or "")
        recompute_candidate_scoring(c)
        save_job(job)
        return web.json_response({"job": job.to_dict(), "validation": val})

    async def post_bulk_approve(req: web.Request) -> web.Response:
        body = await req.json()
        job = load_job(str(body["job_id"]))
        if job is None:
            raise web.HTTPNotFound()
        for c in job.candidates:
            recompute_candidate_scoring(c)
            if not c.validation_issues:
                c.review_status = "approved"
        save_job(job)
        return web.json_response(job.to_dict())

    async def post_export(req: web.Request) -> web.Response:
        body = await req.json()
        job = load_job(str(body["job_id"]))
        if job is None:
            raise web.HTTPNotFound()
        out_path = DATA_DIR / f"studio_bundle_{job.universe_id}_{job.job_id}.json"
        bundle = export_approved_bundle(job, out_path)
        return web.json_response({"count": len(bundle["characters"]), "path": str(out_path)})

    app.router.add_get("/", index)
    app.router.add_get("/api/config", get_config)
    app.router.add_post("/api/config", post_config)
    app.router.add_get("/api/jobs", get_jobs)
    app.router.add_post("/api/run", post_run)
    app.router.add_post("/api/candidate/status", post_status)
    app.router.add_post("/api/candidate/update", post_update)
    app.router.add_post("/api/artwork/validate", post_val_art)
    app.router.add_post("/api/bulk_approve", post_bulk_approve)
    app.router.add_post("/api/export", post_export)
    return app


def main() -> None:
    port = int(os.environ.get("KAYI_STUDIO_PORT", "8765"))
    url = f"http://127.0.0.1:{port}"
    print(f"Starting Kayi Character Studio V1 at {url}")
    webbrowser.open(url)
    web.run_app(create_studio_app(), host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
