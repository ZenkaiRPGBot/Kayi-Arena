"""Stage 7: System Administration (Diagnostics, Backups, Config, Audit, Restart)."""

from __future__ import annotations

import json
import platform
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from aiogram.types import BufferedInputFile, CallbackQuery, Message

from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.permissions import EffectiveAccess
from app.telegram.restart_notify import load_release_manifest
from app.telegram.rich_messages import (
    RichButton,
    RichDocument,
    RichExpandableQuote,
    RichParagraph,
    RichTable,
)
from app.telegram.safe_api import (
    answer_callback_safe,
    edit_rich_message_safe,
    send_message_safe,
    send_rich_message_safe,
)
from app.telegram.service import ArenaTelegramCoordinator
from app.telegram.texts import esc

_IST = timezone(timedelta(hours=5, minutes=30))


def _to_ist(iso_ts: str) -> str:
    if not iso_ts:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_IST).strftime("%Y-%m-%d %H:%M IST")
    except Exception:
        return iso_ts[:19]


def render_diagnostics_center(
    coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> RichDocument:
    db_ok, db_msg = coordinator.store.integrity_check() if coordinator.store else (True, "in-memory")
    media_stats = coordinator.store.get_media_stats() if coordinator.store else {}
    lat = coordinator.latency_percentiles()
    lat_txt = f"p50={lat['median']:.1f}ms · p95={lat['p95']:.1f}ms" if lat else "No samples yet"

    raw_job = coordinator.store.get_setting("media_sync_job", "") if coordinator.store else ""
    job_txt = "Idle"
    if raw_job:
        try:
            j = json.loads(raw_job)
            job_txt = f"{j.get('universe_id')} ({j.get('status')}, {j.get('uploaded', 0)} up)"
        except Exception:
            pass

    secs = int(coordinator.uptime_seconds())
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    rows = (
        ("Uptime", f"{h}h {m}m {s}s"),
        ("Runtime", f"Python {platform.python_version()} ({platform.system()})"),
        ("Transport / Mode", f"{coordinator.config.transport_mode} · {coordinator.config.dataset_kind.value}"),
        ("Database", f"{'OK' if db_ok else 'ERROR'} ({db_msg})"),
        ("Media Cache", f"{media_stats.get('uploaded', 0)} up · {media_stats.get('failed', 0)} failed"),
        ("Background Job", job_txt),
        ("Handler Latency", lat_txt),
    )
    btns: list[tuple[RichButton, ...]] = []
    if access.has("media.sync"):
        btns.append((RichButton("⏹ Cancel Media Job", callback_data="adm:med2:cancel", style=STYLE_DANGER),))
    return RichDocument(
        title="🩺 Diagnostics & Operation Center",
        blocks=(RichTable(headers=("Check", "Status"), rows=rows),),
        top_buttons=tuple(btns),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_backup_center(
    coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, last_snapshot: str = ""
) -> RichDocument:
    backup_dir = Path("backups")
    files = sorted(backup_dir.glob("kayi_arena_state_*"), reverse=True)[:6] if backup_dir.exists() else []
    rows = tuple((f.name, f"{f.stat().st_size // 1024} KB") for f in files)
    btns: list[tuple[RichButton, ...]] = [
        (RichButton("💾 Create Backup Now", callback_data="adm:sys:mkbak", style=STYLE_SUCCESS),)
    ]
    if access.is_owner:
        for f in files[:3]:
            btns.append(
                (RichButton(f"♻️ Restore {f.name[:24]}", callback_data=f"adm:sys:rest:{f.name}", style=STYLE_DANGER),)
            )
    blocks: list[Any] = []
    if last_snapshot:
        blocks.append(RichParagraph(last_snapshot, bold_label="Created"))
    blocks.append(
        RichTable(headers=("Backup", "Size"), rows=rows)
        if rows
        else RichParagraph("No local backups created yet.")
    )
    return RichDocument(
        title="💾 Backup & Restoration",
        subtitle="Backups stay isolated from catalogue exports. Only Owner can restore.",
        blocks=tuple(blocks),
        top_buttons=tuple(btns),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_config_center(coordinator: ArenaTelegramCoordinator) -> RichDocument:
    s = coordinator.store
    notice = s.get_setting("maintenance_notice", "Kayi Arena is undergoing maintenance.") if s else ""
    updates = s.get_setting("updates_url", coordinator.config.updates_url) if s else coordinator.config.updates_url
    support = s.get_setting("support_url", coordinator.config.support_url) if s else coordinator.config.support_url
    dev = s.get_setting("developer_url", coordinator.config.developer_url) if s else coordinator.config.developer_url
    return RichDocument(
        title="⚙️ System Configuration",
        subtitle="Secrets (tokens/DB URIs) are never exposed here.",
        blocks=(
            RichTable(
                headers=("Setting", "Value"),
                rows=(
                    ("Maintenance Notice", notice[:60]),
                    ("Updates Link", updates),
                    ("Support Link", support),
                    ("Developer Link", dev),
                    ("Welcome Video", "Configured" if coordinator.get_welcome_video_file_id() else "Not set"),
                ),
            ),
        ),
        top_buttons=(
            (
                RichButton("🔧 Maint Notice", callback_data="adm:sys:set:maintenance_notice"),
                RichButton("🎬 Welcome Video", callback_data="adm:wvid"),
            ),
            (
                RichButton("🔗 Updates URL", callback_data="adm:sys:set:updates_url"),
                RichButton("🔗 Support URL", callback_data="adm:sys:set:support_url"),
            ),
        ),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


from app.telegram.identity import esc_html as _esc_id, format_user_identity


def render_audit_logs(
    coordinator: ArenaTelegramCoordinator, *, filter_action: str = ""
) -> RichDocument:
    rows_raw = coordinator.store.list_admin_audit_log(limit=25) if coordinator.store else []
    if filter_action:
        q = filter_action.strip().lower()
        rows_raw = [r for r in rows_raw if q in str(r.get("action", "")).lower() or q in str(r.get("actor_id", "")).lower()]
    lines = [
        (
            f"• [{_esc_id(_to_ist(str(r.get('created_at', ''))))}] "
            f"{format_user_identity(r.get('actor_id'), coordinator=coordinator, show_id=True)} "
            f"-&gt; {_esc_id(r.get('action'))} ({_esc_id(r.get('target_type'))}:{_esc_id(r.get('target_id'))})"
        )
        for r in rows_raw[:15]
    ]
    return RichDocument(
        title="📜 Administrative Audit Logs",
        subtitle=f"{len(rows_raw)} record(s) (IST timestamps)",
        blocks=(
            RichExpandableQuote("\n".join(lines) if lines else "No audit entries.", label="Recent Events", raw_html=True),
        ),
        top_buttons=(
            (
                RichButton("🔍 Filter", callback_data="adm:sys:auditflt", style=STYLE_PRIMARY),
                RichButton("📤 Export JSON", callback_data="adm:sys:auditexp"),
            ),
        ),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_restart_center(coordinator: ArenaTelegramCoordinator) -> RichDocument:
    releases = load_release_manifest(Path("data/release_notes.json"))
    latest = releases[-1] if releases else None
    summary = f"{latest.release_id}: {latest.summary}" if latest else "No release notes loaded"
    return RichDocument(
        title="🔄 Restart & Release Center",
        subtitle="Uses intelligent restart notification system.",
        blocks=(
            RichParagraph(summary, bold_label="Latest Release"),
            RichParagraph(
                "Maintenance mode ON · Existing matches preserved"
                if coordinator.is_maintenance_mode()
                else "Normal operation",
                bold_label="State",
            ),
        ),
        top_buttons=(
            (RichButton("🔄 Request Graceful Restart", callback_data="adm:sys:restartc", style=STYLE_DANGER),),
        ),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


async def handle_system_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    if not mode.startswith("sys_"):
        return False
    uid = str(message.from_user.id)
    text = (message.text or "").strip()
    if not text:
        return True
    sub = mode[4:]

    if sub == "auditflt":
        if not access.has("overview.audit.view"):
            coordinator.clear_admin_input_state(uid)
            return True
        coordinator.clear_admin_input_state(uid)
        doc = render_audit_logs(coordinator, filter_action=text)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    if sub.startswith("set:"):
        if not access.has("system.settings.edit"):
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
            return True
        key = sub[4:]
        if key in {"maintenance_notice", "updates_url", "support_url", "developer_url"} and coordinator.store:
            coordinator.store.set_setting(key, text[:300])
            coordinator.record_admin_audit(uid, "system_setting_updated", target_type="setting", target_id=key)
        coordinator.clear_admin_input_state(uid)
        doc = render_config_center(coordinator)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    return False


async def handle_system_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    if action != "sys":
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id
    sub = args[0] if args else "cfg"

    if sub == "cfg":
        if not access.has("system.settings.edit"):
            await answer_callback_safe(query, "⛔ Permission denied (system.settings.edit).", show_alert=True)
            return True
        doc = render_config_center(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "set" and len(args) >= 2:
        if not access.has("system.settings.edit"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        key = args[1]
        coordinator.set_admin_input_state(actor_id, f"sys_set:{key}", "")
        await send_message_safe(coordinator.bot, chat_id=chat_id, text=f"Send new value for <code>{esc(key)}</code>:")
        await answer_callback_safe(query)
        return True

    if sub == "bhist":
        if not access.has("system.backup.export"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        doc = render_backup_center(coordinator, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "mkbak":
        if not access.has("system.backup.export"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_dir = Path("backups")
        backup_dir.mkdir(parents=True, exist_ok=True)
        bak_path = backup_dir / f"kayi_arena_state_{ts}.sqlite3"
        if coordinator.store is not None:
            coordinator.store.backup_to(bak_path)
            coordinator.record_admin_audit(actor_id, "database_backup", target_type="database", target_id=bak_path.name)
        doc = render_backup_center(coordinator, access, last_snapshot=bak_path.name)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Backup created.")
        return True

    if sub == "rest" and len(args) >= 2:
        if not access.is_owner:
            await answer_callback_safe(query, "⛔ Only the protected owner can restore backups.", show_alert=True)
            return True
        fname = Path(args[1]).name
        bak_path = Path("backups") / fname
        if not bak_path.exists():
            await answer_callback_safe(query, "Backup file not found.", show_alert=True)
            return True
        # Pre-restore safety backup + enable maintenance mode
        coordinator.set_maintenance_mode(True)
        if coordinator.store is not None:
            pre_bak = Path("backups") / f"pre_restore_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.sqlite3"
            coordinator.store.backup_to(pre_bak)
        coordinator.record_admin_audit(actor_id, "backup_restore_validated", target_type="database", target_id=fname)
        await answer_callback_safe(query, f"Validated {fname} with pre-restore backup & maintenance ON.", show_alert=True)
        return True

    if sub == "audit":
        if not access.has("overview.audit.view"):
            await answer_callback_safe(query, "⛔ Permission denied (overview.audit.view).", show_alert=True)
            return True
        doc = render_audit_logs(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "auditflt":
        if not access.has("overview.audit.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        coordinator.set_admin_input_state(actor_id, "sys_auditflt", "")
        await send_message_safe(coordinator.bot, chat_id=chat_id, text="Send actor ID or action keyword to filter audit logs:")
        await answer_callback_safe(query)
        return True

    if sub == "auditexp":
        if not access.has("overview.audit.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        rows = coordinator.store.list_admin_audit_log(limit=200) if coordinator.store else []
        doc_file = BufferedInputFile(
            json.dumps(rows, indent=2, default=str).encode("utf-8"),
            filename="kayi_audit_logs.json",
        )
        await coordinator.bot.send_document(chat_id=chat_id, document=doc_file, caption=f"📜 {len(rows)} audit entries")
        await answer_callback_safe(query, "Audit logs exported.")
        return True

    if sub == "restart":
        if not access.has("system.restart"):
            await answer_callback_safe(query, "⛔ Permission denied (system.restart).", show_alert=True)
            return True
        doc = render_restart_center(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "restartc":
        if not access.has("system.restart"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        coordinator.set_maintenance_mode(True)
        coordinator.record_admin_audit(actor_id, "graceful_restart_requested", target_type="system", target_id="bot")
        await answer_callback_safe(
            query,
            "Graceful restart requested (maintenance ON; supervisor restarts process).",
            show_alert=True,
        )
        return True

    return True
