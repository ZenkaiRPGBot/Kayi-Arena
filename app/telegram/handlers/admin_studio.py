"""Telegram Character Studio integration (`adm:studio:...` and `/studio`)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any

from aiogram.types import CallbackQuery

from app.telegram.permissions import EffectiveAccess
from app.telegram.rich_messages import (
    RichButton,
    RichDocument,
    RichParagraph,
    RichTable,
    STYLE_DANGER,
    STYLE_PRIMARY,
    STYLE_SUCCESS,
)
from app.telegram.safe_api import answer_callback_safe, edit_rich_message_safe
from app.telegram.service import ArenaTelegramCoordinator

_STUDIO_SEMAPHORE = asyncio.Semaphore(2)
_ACTIVE_STUDIO_TASKS: dict[str, asyncio.Task[Any]] = {}

_MODES: tuple[tuple[str, str], ...] = (
    ("discover_missing", "Discover Missing"),
    ("reevaluate_held", "Reevaluate Held"),
    ("research_character", "Research Character"),
    ("generate_descriptions", "Generate Descriptions"),
    ("find_artwork", "Find Artwork"),
)


def _get_gemini_key(coordinator: ArenaTelegramCoordinator) -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def _get_gemini_model(coordinator: ArenaTelegramCoordinator) -> str:
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    if env_model:
        return env_model
    if coordinator.store is not None:
        val = coordinator.store.get_setting("studio_gemini_model", "").strip()
        if val and val != "gemini-2.5-flash":
            return val
    return "gemini-3.5-flash-lite"


def render_studio_home(coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> RichDocument:
    from tools.character_studio.engine import list_jobs

    jobs = [j for j in list_jobs() if access.can_access_universe(j.universe_id)][:6]
    key_ok = bool(_get_gemini_key(coordinator))
    model = _get_gemini_model(coordinator)
    rows = tuple(
        (
            j.job_id,
            j.universe_id,
            j.mode,
            f"{j.status} ({len(j.candidates)})",
        )
        for j in jobs
    )
    btns: list[tuple[RichButton, ...]] = [
        (
            RichButton("🔎 Discover Missing", callback_data="adm:studio:new:discover_missing", style=STYLE_PRIMARY),
            RichButton("♻️ Reevaluate Held", callback_data="adm:studio:new:reevaluate_held"),
        ),
        (
            RichButton("📝 Descriptions", callback_data="adm:studio:new:generate_descriptions"),
            RichButton("🖼 Find Artwork", callback_data="adm:studio:new:find_artwork"),
        ),
    ]
    for j in jobs[:4]:
        btns.append(
            (RichButton(f"📂 {j.job_id} · {j.universe_id} ({j.status})", callback_data=f"adm:studio:job:{j.job_id}"),)
        )
    return RichDocument(
        title="🎨 Kayi Character Studio",
        blocks=(
            RichTable(
                headers=("Setting", "Value"),
                rows=(
                    ("Provider", f"Gemini ({model})"),
                    ("API Key", "Configured" if key_ok else "Missing (set GEMINI_API_KEY)"),
                    ("Active Tasks", str(sum(1 for t in _ACTIVE_STUDIO_TASKS.values() if not t.done()))),
                ),
            ),
            RichTable(headers=("Job", "Universe", "Mode", "Status"), rows=rows)
            if rows
            else RichParagraph("No Character Studio jobs yet."),
        ),
        top_buttons=tuple(btns),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_studio_universe_picker(
    coordinator: ArenaTelegramCoordinator,
    mode: str,
    access: EffectiveAccess | None = None,
) -> RichDocument:
    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access is None or access.can_access_universe(u.universe_id)
    ]
    btns: list[tuple[RichButton, ...]] = []
    for u in universes[:10]:
        btns.append(
            (RichButton(f"{u.name} ({u.universe_id})", callback_data=f"adm:studio:run:{mode}:{u.universe_id}"),)
        )
    return RichDocument(
        title=f"🎨 Studio · Select Universe ({mode})",
        blocks=(RichParagraph("Choose a universe to launch a background Character Studio job."),),
        top_buttons=tuple(btns),
        footer_buttons=((RichButton("« Studio Home", callback_data="adm:studio:home", style=STYLE_PRIMARY),),),
    )


def render_studio_job(
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    job_id: str,
    *,
    page: int = 0,
    notice: str = "",
) -> RichDocument:
    from tools.character_studio.engine import load_job

    job = load_job(job_id)
    if job is None:
        return RichDocument(
            title=f"🎨 Job {job_id}",
            blocks=(RichParagraph("Studio job not found."),),
            footer_buttons=((RichButton("« Studio Home", callback_data="adm:studio:home", style=STYLE_PRIMARY),),),
        )
    blocks: list[Any] = []
    if notice:
        blocks.append(RichParagraph(notice, bold_label="Notice"))
    blocks.append(
        RichTable(
            headers=("Field", "Value"),
            rows=(
                ("Universe", job.universe_id),
                ("Mode", job.mode),
                ("Status", job.status),
                ("Candidates", str(len(job.candidates))),
                ("Requests / Tokens", f"{job.api_usage.get('requests', 0)}/{job.max_requests} · {job.api_usage.get('total_tokens', 0)}/{job.token_budget}"),
                ("Last Error", job.last_error or "-"),
            ),
        )
    )
    btns: list[tuple[RichButton, ...]] = [
        (RichButton("🔄 Refresh", callback_data=f"adm:studio:job:{job_id}"),)
    ]
    if job.status == "running" and job_id in _ACTIVE_STUDIO_TASKS and not _ACTIVE_STUDIO_TASKS[job_id].done():
        btns.append((RichButton("⏹ Cancel Job", callback_data=f"adm:studio:cancel:{job_id}", style=STYLE_DANGER),))
    elif job.status in {"paused", "failed", "cancelled"}:
        btns.append((RichButton("▶️ Resume Job", callback_data=f"adm:studio:resume:{job_id}", style=STYLE_PRIMARY),))

    per_page = 5
    total_pages = max(1, (len(job.candidates) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = job.candidates[page * per_page : (page + 1) * per_page]
    for offset, c in enumerate(chunk):
        idx = page * per_page + offset
        btns.append(
            (RichButton(f"👤 {c.name} ({c.rarity} · {c.review_status})", callback_data=f"adm:studio:cand:{job_id}:{idx}"),)
        )
    nav: list[RichButton] = []
    if page > 0:
        nav.append(RichButton("◀ Prev", callback_data=f"adm:studio:job:{job_id}:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(RichButton("Next ▶", callback_data=f"adm:studio:job:{job_id}:{page + 1}"))
    if nav:
        btns.append(tuple(nav))
    if access.has("studio.approve") and any(c.review_status == "approved" for c in job.candidates):
        btns.append((RichButton("🚀 Publish Approved", callback_data=f"adm:studio:pub:{job_id}", style=STYLE_SUCCESS),))

    return RichDocument(
        title=f"🎨 Studio Job {job_id}",
        blocks=tuple(blocks),
        top_buttons=tuple(btns),
        footer_buttons=((RichButton("« Studio Home", callback_data="adm:studio:home", style=STYLE_PRIMARY),),),
    )


async def _launch_studio_job(
    coordinator: ArenaTelegramCoordinator,
    *,
    universe_id: str,
    mode: str,
    resume_job_id: str | None = None,
) -> str:
    from tools.character_studio.engine import load_job, run_research_job, save_job
    from tools.character_studio.models import StudioJob
    from tools.character_studio.providers import GeminiProvider

    api_key = _get_gemini_key(coordinator)
    model = _get_gemini_model(coordinator)
    provider = GeminiProvider(api_key=api_key, model=model)
    jid = resume_job_id or f"studio_{uuid.uuid4().hex[:10]}"
    existing_task = _ACTIVE_STUDIO_TASKS.get(jid)
    if existing_task is not None and not existing_task.done():
        return jid
    if resume_job_id is None:
        save_job(StudioJob(job_id=jid, universe_id=universe_id, mode=mode, batch_size=5, status="running"))

    async def _runner() -> None:
        async with _STUDIO_SEMAPHORE:
            try:
                await run_research_job(
                    provider,
                    universe_id=universe_id,
                    mode=mode,
                    batch_size=5,
                    resume_job_id=jid,
                )
            except asyncio.CancelledError:
                j = load_job(jid)
                if j is not None:
                    j.status = "cancelled"
                    save_job(j)
                raise
            except Exception as exc:
                from app.telegram.error_center import capture_error, sanitize_error_text

                j = load_job(jid)
                if j is not None:
                    j.status = "failed"
                    j.last_error = sanitize_error_text(str(exc))[:300]
                    save_job(j)
                await capture_error(
                    exc,
                    coordinator=coordinator,
                    severity="error",
                    module="app.telegram.handlers.admin_studio",
                    handler="_launch_studio_job",
                    universe_id=universe_id,
                    job_id=jid,
                )
            finally:
                _ACTIVE_STUDIO_TASKS.pop(jid, None)

    task = asyncio.create_task(_runner())
    _ACTIVE_STUDIO_TASKS[jid] = task
    return jid


async def handle_studio_callback(
    *,
    coordinator: ArenaTelegramCoordinator,
    query: CallbackQuery,
    access: EffectiveAccess,
    actor_id: int,
    chat_id: int,
    msg_id: int,
    args: list[str],
) -> bool:
    if not access.has("studio.manage"):
        await answer_callback_safe(query, "⛔ Permission denied (studio.manage).", show_alert=True)
        return True
    sub = args[0] if args else "home"
    if sub == "home":
        doc = render_studio_home(coordinator, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True
    if sub == "new" and len(args) > 1:
        doc = render_studio_universe_picker(coordinator, args[1], access=access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True
    if sub == "run" and len(args) > 2:
        mode, uid = args[1], args[2]
        if not access.can_access_universe(uid):
            await answer_callback_safe(query, "⛔ Universe access denied.", show_alert=True)
            return True
        if not _get_gemini_key(coordinator):
            await answer_callback_safe(query, "⚠️ GEMINI_API_KEY is not configured.", show_alert=True)
            return True
        jid = await _launch_studio_job(coordinator, universe_id=uid, mode=mode)
        doc = render_studio_job(coordinator, access, jid, notice=f"Started background job {jid} for {uid}.")
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, f"Started {jid}.")
        return True
    if sub == "job" and len(args) > 1:
        from tools.character_studio.engine import load_job

        j = load_job(args[1])
        if j is not None and not access.can_access_universe(j.universe_id):
            await answer_callback_safe(query, "⛔ Universe access denied.", show_alert=True)
            return True
        page = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
        doc = render_studio_job(coordinator, access, args[1], page=page)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True
    if sub == "cancel" and len(args) > 1:
        from tools.character_studio.engine import load_job, save_job

        jid = args[1]
        j = load_job(jid)
        if j is not None and not access.can_access_universe(j.universe_id):
            await answer_callback_safe(query, "⛔ Universe access denied.", show_alert=True)
            return True
        t = _ACTIVE_STUDIO_TASKS.get(jid)
        if t is not None and not t.done():
            t.cancel()
        if j is not None:
            j.status = "cancelled"
            save_job(j)
        doc = render_studio_job(coordinator, access, jid, notice="Cancellation requested.")
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Cancelled.")
        return True
    if sub == "resume" and len(args) > 1:
        from tools.character_studio.engine import load_job

        jid = args[1]
        job = load_job(jid)
        if job is None:
            await answer_callback_safe(query, "Job not found.", show_alert=True)
            return True
        if not access.can_access_universe(job.universe_id):
            await answer_callback_safe(query, "⛔ Universe access denied.", show_alert=True)
            return True
        await _launch_studio_job(coordinator, universe_id=job.universe_id, mode=job.mode, resume_job_id=jid)
        doc = render_studio_job(coordinator, access, jid, notice="Resumed background job.")
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Resumed.")
        return True
    if sub == "cand" and len(args) > 2:
        from tools.character_studio.engine import load_job, save_job

        jid = args[1]
        idx = int(args[2]) if args[2].isdigit() else -1
        job = load_job(jid)
        if job is None or idx < 0 or idx >= len(job.candidates):
            await answer_callback_safe(query, "Candidate not found.", show_alert=True)
            return True
        cand = job.candidates[idx]
        if len(args) > 3 and args[3] in {"approve", "reject"}:
            if not access.has("studio.approve"):
                await answer_callback_safe(query, "⛔ Permission denied (studio.approve).", show_alert=True)
                return True
            if args[3] == "approve":
                from tools.character_studio.engine import recompute_candidate_scoring

                recompute_candidate_scoring(cand)
                if cand.validation_issues:
                    await answer_callback_safe(
                        query,
                        f"⛔ Cannot approve: {cand.validation_issues[0]}"[:180],
                        show_alert=True,
                    )
                    return True
            cand.review_status = "approved" if args[3] == "approve" else "rejected"
            save_job(job)
        doc = RichDocument(
            title=f"👤 {cand.name} ({cand.rarity})",
            blocks=(
                RichParagraph(cand.description or "(No description)", bold_label="Description"),
                RichParagraph(f"Power: {cand.power} · Status: {cand.review_status}", bold_label="Details"),
            ),
            top_buttons=(
                (
                    RichButton("✅ Approve", callback_data=f"adm:studio:cand:{jid}:{idx}:approve", style=STYLE_SUCCESS),
                    RichButton("❌ Reject", callback_data=f"adm:studio:cand:{jid}:{idx}:reject", style=STYLE_DANGER),
                ),
            ),
            footer_buttons=((RichButton("« Back to Job", callback_data=f"adm:studio:job:{jid}", style=STYLE_PRIMARY),),),
        )
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True
    if sub == "pub" and len(args) > 1:
        if not access.has("studio.approve"):
            await answer_callback_safe(query, "⛔ Permission denied (studio.approve).", show_alert=True)
            return True
        from tools.character_studio.engine import export_approved_bundle, load_job
        from app.telegram.handlers.admin_chars import import_studio_bundle

        jid = args[1]
        job = load_job(jid)
        if job is None:
            await answer_callback_safe(query, "Job not found.", show_alert=True)
            return True
        if not access.can_access_universe(job.universe_id):
            await answer_callback_safe(query, "⛔ Universe access denied.", show_alert=True)
            return True
        bundle = export_approved_bundle(job)
        res = await import_studio_bundle(coordinator, bundle, actor_id=str(actor_id))
        doc = render_studio_job(
            coordinator,
            access,
            jid,
            notice=f"Published {res.get('imported', 0)} new characters (skipped {res.get('skipped_dups', 0)} duplicates).",
        )
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Published.")
        return True
    return True
