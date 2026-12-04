"""Core research, deterministic scoring, artwork validation, caching, and bundle export."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.database import (
    ALL_HELD_NARUTO_NAMES,
    CharacterDatabase,
    bootstrap_naruto_database,
    bootstrap_one_piece_database,
)
from app.scoring import SCORE_1_0_CONFIG, SCORING_ROLES, classify_rarity_v02, score_record
from app.telegram.media import MediaPipeline, UnsafeMediaURLError, inspect_artwork_bytes, validate_media_url
from tools.character_studio.models import StudioCandidate, StudioJob
from tools.character_studio.providers import ResearchProvider

STUDIO_ROOT = Path(__file__).resolve().parent
DATA_DIR = STUDIO_ROOT / "data"
JOBS_DIR = DATA_DIR / "jobs"
CACHE_FILE = DATA_DIR / "research_cache.json"
CONFIG_FILE = STUDIO_ROOT / "studio_config.json"

RESEARCH_MODES = (
    "discover_missing",
    "reevaluate_held",
    "research_character",
    "research_universe",
    "generate_descriptions",
    "find_artwork",
)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slugify_id(universe_id: str, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return f"{universe_id}_{slug}"[:48]


def load_studio_config() -> dict[str, str]:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"provider": "gemini", "model": "gemini-2.5-flash", "api_key": ""}


def save_studio_config(cfg: dict[str, str]) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def load_existing_catalogue_index() -> tuple[dict[str, set[str]], list[dict[str, Any]]]:
    """Load existing Naruto & One Piece catalogues for duplicate exclusion and calibration."""
    db = CharacterDatabase(":memory:")
    bootstrap_naruto_database(db, include_expansion=True)
    bootstrap_one_piece_database(db)

    names_by_univ: dict[str, set[str]] = {}
    calibration: list[dict[str, Any]] = []
    for u in db.list_universes(active_only=False):
        s: set[str] = set()
        for ch in db.list_characters(u.universe_id):
            s.add(ch.character_id.lower())
            s.add(ch.name.lower())
            for a in ch.aliases:
                s.add(a.lower())
            if len(calibration) < 6 and ch.power is not None and ch.fit is not None:
                calibration.append(
                    {
                        "name": ch.name,
                        "universe": u.universe_id,
                        "power": ch.power,
                        "fit": dict(ch.fit),
                        "rarity": ch.rarity,
                    }
                )
        names_by_univ[u.universe_id] = s
    db.close()
    return names_by_univ, calibration


def recompute_candidate_scoring(cand: StudioCandidate) -> StudioCandidate:
    """Recompute deterministic SCORE-1.0 role scores, rarity, and validation issues."""
    pwr = max(1, min(5, int(cand.power)))
    missing_roles = [r for r in SCORING_ROLES if r not in cand.fit]
    fit = {r: max(0, min(5, int(cand.fit.get(r, 0)))) for r in SCORING_ROLES}
    cand.power = pwr
    cand.fit = fit
    scored = score_record(
        {"character_id": cand.character_id, "power": pwr, "fit": fit},
        config=SCORE_1_0_CONFIG,
    )
    cand.role_scores = dict(scored.scores)
    cand.rarity = classify_rarity_v02(power=pwr, role_fits=fit).final_rarity

    issues: list[str] = []
    if missing_roles:
        issues.append(f"Incomplete role fit ratings (missing: {', '.join(missing_roles)})")
    if not cand.name.strip():
        issues.append("Missing character name")
    if not cand.canonical_version.strip():
        issues.append("Missing canonical incarnation")
    if not cand.description.strip():
        issues.append("Missing public description")
    if not cand.evidence and not cand.source_references:
        issues.append("Missing supporting evidence or source references")
    if cand.selected_artwork_url and not cand.artwork_technical_valid:
        issues.append("Selected artwork has not passed technical validation")
    cand.validation_issues = issues
    return cand


async def validate_artwork_url(url: str) -> dict[str, Any]:
    """Download and technically validate an artwork URL (never fabricates usage clearance)."""
    raw = url.strip()
    if not raw:
        return {"valid": False, "error": "empty_url"}
    try:
        safe_url = validate_media_url(raw, resolve_dns=True)
    except UnsafeMediaURLError as exc:
        return {"valid": False, "url": raw, "error": f"unsafe_url: {exc}"}

    pipeline = MediaPipeline(None)
    pipeline._last_raw_sha256 = ""
    try:
        jpg_bytes, digest = await pipeline.download_and_prepare(
            safe_url, rarity="Common", resolve_dns=True, expected_sha256=None
        )
        info = inspect_artwork_bytes(jpg_bytes)
        raw_sha = getattr(pipeline, "_last_raw_sha256", "") or digest or hashlib.sha256(jpg_bytes).hexdigest()
        return {
            "valid": bool(info.get("valid")),
            "url": safe_url,
            "sha256": raw_sha,
            "width": info.get("width"),
            "height": info.get("height"),
            "format": info.get("format"),
            "error": info.get("error", ""),
        }
    except Exception as exc:
        return {"valid": False, "url": safe_url, "error": f"{type(exc).__name__}: {exc}"}


def save_job(job: StudioJob) -> Path:
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job.updated_at = _utc_iso()
    path = JOBS_DIR / f"{job.job_id}.json"
    tmp = JOBS_DIR / f"{job.job_id}.json.tmp"
    tmp.write_text(json.dumps(job.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return path


def load_job(job_id: str) -> StudioJob | None:
    path = JOBS_DIR / f"{job_id}.json"
    if not path.exists():
        return None
    return StudioJob.from_dict(json.loads(path.read_text(encoding="utf-8")))


def list_jobs() -> list[StudioJob]:
    if not JOBS_DIR.exists():
        return []
    jobs = [StudioJob.from_dict(json.loads(p.read_text(encoding="utf-8"))) for p in JOBS_DIR.glob("*.json")]
    jobs.sort(key=lambda j: j.updated_at, reverse=True)
    return jobs


def _load_cache() -> dict[str, Any]:
    if CACHE_FILE.exists():
        try:
            return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_cache(cache: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


async def run_research_job(
    provider: ResearchProvider,
    *,
    universe_id: str,
    mode: str,
    batch_size: int = 5,
    target_query: str = "",
    max_requests: int = 25,
    token_budget: int = 100000,
    resume_job_id: str | None = None,
) -> StudioJob:
    """Execute or resume a bounded research job, saving progress after each candidate."""
    if mode not in RESEARCH_MODES:
        raise ValueError(f"Unsupported mode: {mode}")
    job = load_job(resume_job_id) if resume_job_id else None
    if job is None:
        job = StudioJob(
            job_id=f"job_{uuid.uuid4().hex[:10]}",
            universe_id=universe_id.strip().lower(),
            mode=mode,
            batch_size=max(1, min(20, int(batch_size))),
            target_query=target_query.strip(),
            max_requests=max_requests,
            token_budget=token_budget,
            created_at=_utc_iso(),
        )
        save_job(job)

    existing_by_univ, calibration = load_existing_catalogue_index()
    excluded = {n.lower() for n in job.processed_names}
    if job.mode == "discover_missing":
        excluded |= existing_by_univ.get(job.universe_id, set())
    cache = _load_cache()

    if job.api_usage["requests"] >= job.max_requests or job.api_usage["total_tokens"] >= job.token_budget:
        job.status = "paused"
        job.last_error = "Budget limit reached"
        save_job(job)
        return job

    cache_key = f"{job.universe_id}:{job.mode}:{job.target_query}:{job.batch_size}"
    if cache_key in cache and not job.candidates:
        raw_items = cache[cache_key]
    else:
        held_hint = sorted(ALL_HELD_NARUTO_NAMES) if job.mode == "reevaluate_held" else []
        prompt = (
            f"Mode: {job.mode}. Universe: {job.universe_id}. Batch size: {job.batch_size}. "
            f"Target: {job.target_query or 'auto'}. "
            f"Exclude existing names/aliases: {sorted(excluded)[:80]}. "
            f"Held names (if reevaluating): {held_hint}. "
            f"Calibration examples: {json.dumps(calibration[:4])}. "
            "Return JSON with key 'candidates': list of objects with name, aliases, canonical_version, "
            "description, abilities, affiliation, power (1-5), fit (dict of "
            f"{', '.join(SCORING_ROLES)} 0-5), evidence (list of {{target, grade, source_ref, summary}}), "
            "source_references, confidence, unresolved_concerns, artwork_urls."
        )
        data, usage = await provider.generate_json(
            prompt,
            system_prompt="You are Kayi Arena character research assistant. Never fabricate sources or URLs.",
        )
        for k in ("requests", "prompt_tokens", "completion_tokens", "total_tokens"):
            job.api_usage[k] = job.api_usage.get(k, 0) + int(usage.get(k, 0))
        raw_items = list(data.get("candidates") or [])
        cache[cache_key] = raw_items
        _save_cache(cache)

    for item in raw_items[: job.batch_size]:
        name = str(item.get("name") or "").strip()
        if not name or name.lower() in excluded:
            continue
        cid = str(item.get("character_id") or _slugify_id(job.universe_id, name))
        cand = StudioCandidate(
            character_id=cid,
            universe_id=job.universe_id,
            name=name,
            aliases=[str(a) for a in (item.get("aliases") or []) if str(a).strip()],
            canonical_version=str(item.get("canonical_version") or "Canon"),
            description=str(item.get("description") or ""),
            abilities=[str(a) for a in (item.get("abilities") or []) if str(a).strip()],
            affiliation=str(item.get("affiliation") or ""),
            power=int(item.get("power") or 3),
            fit={r: int((item.get("fit") or {}).get(r, 3)) for r in SCORING_ROLES},
            evidence=list(item.get("evidence") or []),
            source_references=[str(s) for s in (item.get("source_references") or []) if str(s).strip()],
            confidence=str(item.get("confidence") or "medium"),
            unresolved_concerns=[str(c) for c in (item.get("unresolved_concerns") or []) if str(c).strip()],
            artwork_candidates=[{"url": str(u), "valid": False} for u in (item.get("artwork_urls") or []) if str(u).strip()],
        )
        recompute_candidate_scoring(cand)
        job.candidates.append(cand)
        job.processed_names.append(name)
        excluded.add(name.lower())
        save_job(job)

    job.status = "completed"
    save_job(job)
    return job


def export_approved_bundle(job: StudioJob, output_path: Path | None = None) -> dict[str, Any]:
    """Export an approved-only Kayi Arena import bundle."""
    approved = [c for c in job.candidates if c.review_status == "approved"]
    bundle = {
        "format_version": "1.0",
        "batch_type": "studio_bundle",
        "universe_id": job.universe_id,
        "job_id": job.job_id,
        "exported_at": _utc_iso(),
        "characters": [
            {
                "character_id": c.character_id,
                "universe_id": c.universe_id,
                "name": c.name,
                "aliases": c.aliases,
                "canonical_version": c.canonical_version,
                "rarity": c.rarity,
                "power": c.power,
                "fit": c.fit,
                "evidence": c.evidence,
                "source_references": c.source_references,
                "description": c.description,
                "image": {
                    "url_or_ref": c.selected_artwork_url,
                    "checksum": c.artwork_checksum,
                    "status": "verified" if c.artwork_technical_valid else "pending",
                },
                "artwork": {
                    "usage_rights_cleared": bool(c.usage_rights_cleared),
                    "usage_notes": c.usage_notes,
                    "owner_approved": True,
                },
            }
            for c in approved
        ],
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(bundle, indent=2, ensure_ascii=False), encoding="utf-8")
    return bundle
