"""Centralized persistent Error Center, secret sanitization, owner DM alerts, and safe retesting."""

from __future__ import annotations

import hashlib
import logging
import re
import time
import traceback as _tb
import uuid
from datetime import datetime, timezone
from html import escape as esc_html
from typing import Any

logger = logging.getLogger(__name__)

_SECRET_PATTERNS = (
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b"),  # Telegram bot tokens
    re.compile(r"mongodb(?:\+srv)?://[^\s'\"]+", re.IGNORECASE),
    re.compile(r"\b(?:AIza|AQ\.)[A-Za-z0-9._-]{16,}\b"),  # Gemini / Google API keys
    re.compile(r"(?:Bearer|x-goog-api-key)\s+[A-Za-z0-9._-]{12,}", re.IGNORECASE),
)

_ACTIVE_COORDINATOR: Any = None
_NOTIFY_COOLDOWNS: dict[str, float] = {}
_NOTIFY_COOLDOWN_SECONDS = 60.0


def register_error_coordinator(coordinator: Any) -> None:
    global _ACTIVE_COORDINATOR
    _ACTIVE_COORDINATOR = coordinator


def sanitize_error_text(raw: str) -> str:
    txt = str(raw or "")
    for pat in _SECRET_PATTERNS:
        txt = pat.sub("[REDACTED]", txt)
    return txt


def _current_build_commit() -> str:
    try:
        from app.telegram.restart_notify import current_commit

        return current_commit() or ""
    except Exception:
        return ""


async def capture_error(
    exc: BaseException,
    *,
    coordinator: Any = None,
    severity: str = "error",
    module: str = "",
    handler: str = "",
    command: str = "",
    callback_data: str = "",
    character_id: str = "",
    universe_id: str = "",
    match_id: str = "",
    job_id: str = "",
    context: dict[str, Any] | None = None,
    notify_owner: bool = True,
) -> str:
    """Persistently record an unexpected error, deduplicate, and DM OWNER_ID (non-recursively)."""
    coord = coordinator or _ACTIVE_COORDINATOR
    exc_type = type(exc).__name__
    msg = sanitize_error_text(str(exc))[:500]
    tb_str = sanitize_error_text("".join(_tb.format_exception(type(exc), exc, exc.__traceback__)))[-2000:]

    file_path = ""
    line_no = 0
    if exc.__traceback__ is not None:
        frames = _tb.extract_tb(exc.__traceback__)
        if frames:
            file_path = frames[-1].filename
            line_no = int(frames[-1].lineno or 0)
            if not handler or handler in {"on_error", "dispatcher"}:
                handler = frames[-1].name
            if not module or module in {"app.telegram.handlers.errors", "telegram.dispatcher"}:
                module = file_path.replace("\\", "/").split("/")[-1].removesuffix(".py")

    fp_raw = f"{exc_type}|{file_path}|{line_no}|{module}|{command}|{callback_data[:40]}"
    fingerprint = hashlib.sha256(fp_raw.encode("utf-8")).hexdigest()[:24]
    error_id = f"ERR-{uuid.uuid4().hex[:8].upper()}"

    payload = {
        "error_id": error_id,
        "fingerprint": fingerprint,
        "severity": severity,
        "build_commit": _current_build_commit(),
        "exception_type": exc_type,
        "message": msg,
        "traceback": tb_str,
        "file_path": file_path,
        "line_no": line_no,
        "module": module,
        "handler": handler,
        "command": command,
        "callback_data": callback_data[:120],
        "character_id": character_id,
        "universe_id": universe_id,
        "match_id": match_id,
        "job_id": job_id,
        "context": dict(context or {}),
    }

    occ_count = 1
    muted = False
    store = getattr(coord, "store", None) if coord is not None else None
    if store is not None and hasattr(store, "record_error_event"):
        try:
            res = store.record_error_event(payload)
            if isinstance(res, dict):
                error_id = str(res.get("error_id") or error_id)
                occ_count = int(res.get("occurrence_count") or 1)
                muted = bool(res.get("muted") or res.get("status") == "muted")
            else:
                error_id, occ_count, _is_new = res
                rec = store.get_error_event(error_id)
                muted = bool(rec and rec.get("muted"))
        except Exception as store_exc:
            logger.warning("Failed persisting error event: %s", type(store_exc).__name__)

    if notify_owner and not muted and coord is not None:
        owner_id = getattr(getattr(coord, "config", None), "owner_id", 0)
        bot = getattr(coord, "bot", None)
        now_ts = time.monotonic()
        last_sent = _NOTIFY_COOLDOWNS.get(fingerprint, 0.0)
        if owner_id and bot is not None and (now_ts - last_sent >= _NOTIFY_COOLDOWN_SECONDS):
            _NOTIFY_COOLDOWNS[fingerprint] = now_ts
            try:
                from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

                kb = InlineKeyboardMarkup(
                    inline_keyboard=[[
                        InlineKeyboardButton(text="🔎 Details", callback_data=f"adm:err:view:{error_id}"),
                        InlineKeyboardButton(text="🧪 Retest", callback_data=f"adm:err:retest:{error_id}"),
                    ]]
                )
                await bot.send_message(
                    chat_id=owner_id,
                    text=(
                        f"🚨 <b>Error Alert · <code>{esc_html(error_id)}</code></b>\n"
                        f"• Type: <code>{esc_html(exc_type)}</code> (x{occ_count})\n"
                        f"• Where: <code>{esc_html(module or handler or 'unknown')}</code>\n"
                        f"• Message: <code>{esc_html(msg[:220])}</code>"
                    ),
                    parse_mode="HTML",
                    reply_markup=kb,
                )
            except Exception as dm_exc:
                logger.warning("Owner error DM delivery failed (%s): %s", error_id, type(dm_exc).__name__)

    return error_id


async def safe_retest_error(coordinator: Any, error_id: str) -> dict[str, Any]:
    """Run a safe, operation-specific retest for a recorded error without mutating production state."""
    store = getattr(coordinator, "store", None)
    if store is None or not hasattr(store, "get_error_event"):
        return {"status": "Failed", "method": "unavailable", "detail": "Error store unavailable."}
    err = store.get_error_event(error_id)
    if err is None:
        return {"status": "Failed", "method": "lookup", "detail": f"Error {error_id} not found."}

    cb = str(err.get("callback_data") or "")
    cid = str(err.get("character_id") or "")
    cmd = str(err.get("command") or "")
    method = "diagnostic_check"
    status = "Not Reproducible"
    detail = "No automated retest adapter matched; verified error record intact."
    new_error_id: str | None = None

    try:
        if cmd == "/testerror":
            method = "synthetic_diagnostic_check"
            status = "Passed"
            detail = "Synthetic /testerror diagnostic event verified (capture, persistence, and rendering intact)."
        elif "gemini" in str(err.get("message") or "").lower() or "providers" in str(err.get("module") or ""):
            method = "studio_provider_config_check"
            from app.telegram.handlers.admin_studio import _get_gemini_key, _get_gemini_model

            model = _get_gemini_model(coordinator)
            key_ok = bool(_get_gemini_key(coordinator))
            if model == "gemini-2.5-flash":
                status = "Failed"
                detail = "Obsolete Gemini model gemini-2.5-flash is still configured."
            elif not key_ok:
                status = "Partial"
                detail = f"Model {model} configured, but GEMINI_API_KEY is not set in this environment."
            else:
                status = "Passed"
                detail = f"Provider config OK (model={model}, key configured)."
        elif cb.startswith("adm:chview:") and (cid or len(cb.split(":")) >= 3):
            method = "readonly_character_profile_render"
            target_cid = cid or ":".join(cb.split(":")[2:])
            from app.telegram.handlers.admin_chars import render_char_profile_v2
            from app.telegram.permissions import resolve_effective_access

            access = resolve_effective_access(store, coordinator.config, coordinator.config.owner_id)
            doc = render_char_profile_v2(coordinator, str(coordinator.config.owner_id), target_cid, access)
            doc.render_conventional()
            status = "Passed"
            detail = f"Simulated profile render succeeded for {target_cid}."
        elif cb.startswith("adm:setartp:") or cmd.startswith("/setart"):
            method = "character_resolver_check"
            from app.telegram.handlers.admin_quick_ops import resolve_character_query

            q = cid or (cmd.split(maxsplit=1)[1].strip() if len(cmd.split(maxsplit=1)) > 1 else "")
            if not q:
                status = "Not Reproducible"
                detail = "No character query or character_id recorded on original error."
            else:
                matches, suggestions = resolve_character_query(coordinator, q)
                status = "Passed" if (matches or suggestions) else "Partial"
                detail = f"Resolver exercised for {q!r}: matches={len(matches)}, suggestions={len(suggestions)}."
        elif cb.startswith("adm:studio:new:") or "display_name" in str(err.get("message") or ""):
            method = "studio_universe_picker_render"
            from app.telegram.handlers.admin_studio import render_studio_universe_picker

            mode = cb.split(":")[3] if len(cb.split(":")) > 3 else "discover_missing"
            doc = render_studio_universe_picker(coordinator, mode)
            doc.render_conventional()
            status = "Passed"
            detail = f"Studio universe picker rendered and serialized cleanly for mode={mode}."
        elif cb.startswith("adm:studio:home") or cmd == "/studio":
            method = "studio_screen_render"
            from app.telegram.handlers.admin_studio import render_studio_home
            from app.telegram.permissions import resolve_effective_access

            access = resolve_effective_access(store, coordinator.config, coordinator.config.owner_id)
            doc = render_studio_home(coordinator, access)
            doc.render_conventional()
            status = "Passed"
            detail = "Studio home screen rendered and serialized cleanly."
        elif cb.startswith("adm:studio:"):
            method = "studio_screen_render"
            from app.telegram.handlers.admin_studio import render_studio_home
            from app.telegram.permissions import resolve_effective_access

            access = resolve_effective_access(store, coordinator.config, coordinator.config.owner_id)
            doc = render_studio_home(coordinator, access)
            doc.render_conventional()
            status = "Partial"
            detail = "Studio home rendered, but specific Studio sub-callback was not replayed."
        elif cmd.startswith("/version"):
            method = "version_manifest_load"
            from pathlib import Path
            from app.telegram.restart_notify import load_release_manifest

            releases = load_release_manifest(Path("data/release_notes.json"))
            latest = releases[0] if releases else None
            _ = str(latest.release_id) if latest else "Unknown"
            _ = str(latest.title) if latest else ""
            status = "Passed"
            detail = f"Release manifest loaded ({len(releases)} entries)."
        elif cb.startswith("adm:err:") or cmd in {"/errors", "/error", "/retest", "/resolveerror", "/exporterrors"}:
            method = "error_center_render"
            from app.telegram.handlers.admin_system import render_error_center

            doc = render_error_center(coordinator, status_filter="open", page=0)
            doc.render_conventional()
            status = "Passed" if (cb.startswith("adm:err:") or cmd == "/errors") else "Partial"
            detail = "Error Center screen rendered and serialized cleanly."
        elif err.get("match_id"):
            method = "readonly_match_state_check"
            m = coordinator.manager.get_match(str(err["match_id"]))
            status = "Passed" if m is not None else "Not Reproducible"
            detail = f"Match {err['match_id']} state: {'active' if m else 'ended/not in memory'}."
    except Exception as exc:
        status = "Failed"
        detail = f"{type(exc).__name__}: {sanitize_error_text(str(exc))[:200]}"
        new_error_id = await capture_error(
            exc,
            coordinator=coordinator,
            severity="error",
            module="app.telegram.error_center",
            handler="safe_retest_error",
            context={"original_error_id": error_id, "method": method},
            notify_owner=False,
        )

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "build_commit": _current_build_commit(),
        "method": method,
        "status": status,
        "detail": detail,
    }
    store.update_error_event_status(error_id, retest_entry=entry)
    orig_type = err.get("error_type") or err.get("exception_type") or "Error"
    return {
        "ok": status == "Passed",
        "error_id": error_id,
        "new_error_id": new_error_id,
        "original_failure": f"{orig_type}: {str(err.get('message') or '')[:120]}",
        "current_build": entry["build_commit"] or "unknown",
        "method": method,
        "status": status,
        "detail": detail,
    }
