"""Owner-only /admin dashboard and operations handlers for Kayi Arena (Module 9)."""

from __future__ import annotations

import asyncio
import html
import logging
import platform
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    Chat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    User,
)

from app.database import (
    ALL_HELD_NARUTO_NAMES,
    DatabaseError,
    DatabaseErrorCode,
    EvaluationStatus,
    HELD_NARUTO_NAMES,
    ImageMetadata,
    ImageValidationStatus,
    RARITY_TIERS,
    generate_dataset_version,
    get_naruto_batch_map,
)
from app.engine import TerminationReason
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.constants import (
    SECTION_SEPARATOR,
    STYLE_DANGER,
    STYLE_PRIMARY,
    STYLE_SUCCESS,
    to_bold_serif,
    to_small_caps_digits,
)
from app.telegram.media import MediaPipeline, UnsafeMediaURLError, validate_media_url
from app.telegram.permissions import EffectiveAccess, build_role_preview_access
from app.telegram.rich_messages import (
    RichButton,
    RichCollapsibleSection,
    RichDocument,
    RichParagraph,
    RichTable,
)
from app.telegram.safe_api import (
    answer_callback_safe,
    edit_message_text_safe,
    edit_rich_message_safe,
    reset_rich_send_observer,
    send_message_safe,
    send_photo_or_text_safe,
    send_rich_message_safe,
    set_rich_send_observer,
)
from app.telegram.service import ArenaTelegramCoordinator
from app.telegram.texts import clamp_text, esc
from app.telegram.handlers.admin_access import handle_access_callback, handle_access_input
from app.telegram.handlers.admin_groups import (
    handle_admin_groups_callback,
    handle_admin_groups_input,
)
from app.telegram.handlers.admin_bulk import (
    handle_bulk_callback,
    handle_bulk_input,
    render_publication_center,
)
from app.telegram.handlers.admin_chars import (
    handle_chars_callback,
    handle_chars_input,
    render_char_browser_v2,
    render_char_filter_screen,
    render_char_profile_v2,
    render_chars_home,
)
from app.telegram.handlers.admin_universes import (
    handle_universes_callback,
    handle_universes_input,
    render_universes_home,
)
from app.telegram.handlers.admin_media_matches import (
    handle_media_match_callback,
    handle_media_match_input,
    render_match_browser_v2,
    render_media_manager_v2,
)
from app.telegram.handlers.admin_community import (
    handle_community_callback,
    handle_community_input,
)
from app.telegram.handlers.admin_analytics import (
    handle_analytics_callback,
    handle_analytics_input,
    render_analytics_screen,
)
from app.telegram.handlers.admin_system import (
    handle_system_callback,
    handle_error_center_callback,
    handle_system_input,
    render_diagnostics_center,
)

logger = logging.getLogger(__name__)

ADMIN_TABS: tuple[tuple[str, str], ...] = (
    ("overview", "Overview"),
    ("game", "Game"),
    ("community", "Community"),
    ("system", "System"),
)


def _btn(
    text: str,
    cb: str,
    *,
    style: str | None = None,
) -> InlineKeyboardButton:
    kwargs: dict[str, Any] = {"text": text, "callback_data": cb}
    if style is not None:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


def _is_authorized_admin_chat(
    user: User | None, chat: Chat | None, coordinator: ArenaTelegramCoordinator
) -> tuple[bool, str, EffectiveAccess]:
    access = coordinator.get_effective_access(user.id if user is not None else None)
    if not access.is_active:
        return False, access.denial_reason or "⛔ Unauthorized. This action is restricted to bot staff.", access
    if chat is None:
        return False, "🔒 Admin operations are restricted to authorized chats.", access
    if chat.type == "private":
        return True, "", access
    if chat.type in {"group", "supergroup"} and coordinator.is_admin_group_allowed(chat.id):
        return True, "", access
    return False, "🔒 Admin operations are restricted to private chats and owner-authorized groups.", access


def _is_authorized_private(
    user: User | None, chat: Chat | None, coordinator: ArenaTelegramCoordinator
) -> tuple[bool, str, EffectiveAccess]:
    return _is_authorized_admin_chat(user, chat, coordinator)


def _format_uptime(seconds: float) -> str:
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m {secs}s"
    return f"{mins}m {secs}s"


def _render_dashboard_doc(
    coordinator: ArenaTelegramCoordinator,
    *,
    tab: str = "overview",
    user_id: int | None = None,
) -> RichDocument:
    active_tab = tab if tab in {"overview", "game", "community", "system"} else "overview"
    tab_label = dict(ADMIN_TABS)[active_tab]

    access = coordinator.get_effective_access(user_id) if user_id is not None else None
    preview_role = None
    if access is not None and access.is_owner and user_id is not None and coordinator.store is not None:
        prev_id = coordinator.get_admin_preview_role(str(user_id))
        if prev_id:
            preview_role = coordinator.store.get_admin_role(prev_id)
            if preview_role is not None:
                access = build_role_preview_access(user_id, preview_role)

    def _can(perm: str) -> bool:
        return True if access is None else access.has(perm)

    uptime = _format_uptime(coordinator.uptime_seconds())
    db_ok, db_msg = coordinator.store.integrity_check() if coordinator.store else (True, "in-memory")
    stats = coordinator.store.get_stats_snapshot() if coordinator.store else {}
    media_stats = coordinator.store.get_media_stats() if coordinator.store else {}

    total_users = stats.get("total_users", len(coordinator._player_names))
    group_chats = stats.get("group_chats", 0)
    private_chats = stats.get("private_chats", 0)
    active_matches = stats.get("active_matches", len(coordinator.manager._matches))
    open_challenges = stats.get("open_challenges", 0)

    all_universes = coordinator.db.list_universes(active_only=False)
    eligible_universes = coordinator.eligible_universes()
    maint_on = coordinator.is_maintenance_mode()
    maint = "ON 🔧" if maint_on else "OFF"

    blocks: list[Any] = []
    if preview_role is not None:
        blocks.append(
            RichParagraph(f"{preview_role.emoji} {preview_role.name}", bold_label="Previewing Role")
        )

    if active_tab == "overview":
        review_chars = sum(
            len(coordinator.db.list_characters(u.universe_id, status=EvaluationStatus.REVIEW))
            for u in all_universes
        )
        media_failed = int(media_stats.get("failed", 0) or 0)
        attention: list[str] = []
        if maint_on:
            attention.append("• 🔧 Maintenance mode is ON")
        if not db_ok:
            attention.append("• ⚠️ Database integrity check failed")
        if media_failed > 0:
            attention.append(f"• 🖼️ {media_failed} media upload(s) failed")
        if review_chars > 0:
            attention.append(f"• 📚 {review_chars} character(s) awaiting review")
        if open_challenges > 0:
            attention.append(f"• ⚔️ {open_challenges} open challenge(s)")
        if not attention:
            attention.append("• ✅ All systems nominal")

        blocks.append(
            RichParagraph(
                f"Online · Uptime {uptime} · Players {total_users} · Groups {group_chats}",
                bold_label="Status",
            )
        )
        blocks.append(
            RichParagraph(
                f"Active Matches {active_matches} · Playable Universes {len(eligible_universes)}",
                bold_label="Arena",
            )
        )
        ov_btns: list[RichButton] = []
        if _can("overview.stats.view"):
            ov_btns.append(RichButton("📊 Statistics", callback_data="adm:stats"))
        if _can("matches.view"):
            ov_btns.append(RichButton("🎮 Active Matches", callback_data="adm:matches"))
        if _can("overview.audit.view"):
            ov_btns.append(RichButton("📜 Audit Logs", callback_data="adm:sys:audit"))
        blocks.append(
            RichCollapsibleSection(
                summary="Attention & Quick Actions",
                count_label=f"{len(attention)} item(s)",
                expanded=True,
                blocks=tuple(RichParagraph(line, raw_html=False) for line in attention),
                embedded_buttons=(tuple(ov_btns),) if ov_btns else (),
            )
        )
    elif active_tab == "game":
        public_universes = coordinator.browser_service.list_public_universes()
        playable_chars = sum(u.draft_eligible_characters for u in public_universes)
        total_chars = sum(len(coordinator.db.list_characters(u.universe_id)) for u in all_universes)
        staged_chars = max(0, total_chars - playable_chars)
        published_descs = sum(1 for info in coordinator.public_info_map.values() if info.approved)

        blocks.append(
            RichTable(
                headers=("Metric", "Value"),
                rows=(
                    ("Universes", f"{len(all_universes)} ({len(eligible_universes)} playable)"),
                    ("Playable / Staged", f"{playable_chars} / {staged_chars}"),
                    ("Descriptions", str(published_descs)),
                ),
            )
        )
        g_rows: list[tuple[RichButton, ...]] = []
        r1: list[RichButton] = []
        if _can("universes.view"):
            r1.append(RichButton("🌐 Universes", callback_data="adm:univ"))
        if _can("characters.view"):
            r1.append(RichButton("📚 Characters", callback_data="adm:chars:menu"))
        if r1:
            g_rows.append(tuple(r1))
        r2: list[RichButton] = []
        if _can("media.view"):
            r2.append(RichButton("🖼️ Artwork", callback_data="adm:media"))
        if _can("datasets.view"):
            r2.append(RichButton("📦 Datasets", callback_data="adm:dsets"))
        if r2:
            g_rows.append(tuple(r2))
        r3: list[RichButton] = []
        if _can("matches.view"):
            r3.append(RichButton("🎮 Matches", callback_data="adm:matches"))
        if _can("characters.export") or _can("characters.import"):
            r3.append(RichButton("📥 Bulk & Kit", callback_data="adm:blk:home"))
        if r3:
            g_rows.append(tuple(r3))
        if g_rows:
            blocks.append(
                RichCollapsibleSection(
                    summary="Game Operations",
                    expanded=True,
                    embedded_buttons=tuple(g_rows),
                )
            )
    elif active_tab == "community":
        blocks.append(
            RichTable(
                headers=("Metric", "Count"),
                rows=(
                    ("Registered Players", str(total_users)),
                    ("Known Groups", str(group_chats)),
                    ("Private Chats", str(private_chats)),
                ),
            )
        )
        c_rows: list[tuple[RichButton, ...]] = []
        cr1: list[RichButton] = []
        if _can("community.users.view"):
            cr1.append(RichButton("👤 Users", callback_data="adm:comm:users"))
        if _can("community.groups.view"):
            cr1.append(RichButton("👥 Groups", callback_data="adm:comm:groups"))
        if cr1:
            c_rows.append(tuple(cr1))
        cr2: list[RichButton] = []
        if _can("community.broadcast"):
            cr2.append(RichButton("📢 Broadcast", callback_data="adm:bcast"))
        if _can("community.support.view"):
            cr2.append(RichButton("🎫 Support", callback_data="adm:comm:support:open"))
        if cr2:
            c_rows.append(tuple(cr2))
        if c_rows:
            blocks.append(
                RichCollapsibleSection(
                    summary="Community & Support",
                    expanded=True,
                    embedded_buttons=tuple(c_rows),
                )
            )
    else:  # system
        blocks.append(
            RichTable(
                headers=("System", "Status"),
                rows=(
                    ("Database", f"{'OK' if db_ok else 'ERROR'} ({db_msg})"),
                    ("Maintenance", maint),
                    ("Uptime", uptime),
                ),
            )
        )
        s_rows: list[tuple[RichButton, ...]] = []
        sr1: list[RichButton] = []
        if _can("overview.diagnostics.view"):
            sr1.append(RichButton("🩺 Diagnostics", callback_data="adm:diag"))
        if _can("system.backup.export"):
            sr1.append(RichButton("💾 Backups", callback_data="adm:backup"))
        if sr1:
            s_rows.append(tuple(sr1))
        sr2: list[RichButton] = []
        if _can("system.maintenance"):
            sr2.append(RichButton("🔧 Maintenance", callback_data="adm:maint"))
        if _can("media.welcome_video"):
            sr2.append(RichButton("🎬 Welcome Video", callback_data="adm:wvid"))
        if sr2:
            s_rows.append(tuple(sr2))
        sr3: list[RichButton] = []
        if _can("system.settings.edit"):
            sr3.append(RichButton("⚙️ Settings", callback_data="adm:sys:cfg"))
        if _can("system.restart"):
            sr3.append(RichButton("🔄 Restart", callback_data="adm:sys:restart"))
        if sr3:
            s_rows.append(tuple(sr3))
        if s_rows:
            blocks.append(
                RichCollapsibleSection(
                    summary="System Controls",
                    expanded=True,
                    embedded_buttons=tuple(s_rows),
                )
            )
        if access is None or access.is_owner:
            blocks.append(
                RichCollapsibleSection(
                    summary="Access Control",
                    expanded=False,
                    blocks=(RichParagraph("Owner-only custom roles, staff assignments, and group access."),),
                    embedded_buttons=(
                        (
                            RichButton("🛡️ Roles & Permissions", callback_data="adm:roles"),
                            RichButton("👥 Staff", callback_data="adm:staff"),
                        ),
                        (
                            RichButton("🌐 Admin Group Access", callback_data="adm:agrp"),
                        ),
                    ),
                )
            )

    tab_btns = [
        RichButton(
            label,
            callback_data=f"adm:tab:{key}",
            style=STYLE_SUCCESS if key == active_tab else None,
        )
        for key, label in ADMIN_TABS
    ]
    top_rows = (tuple(tab_btns[:2]), tuple(tab_btns[2:4]))
    footer_rows: list[tuple[RichButton, ...]] = []
    if preview_role is not None:
        footer_rows.append(
            (RichButton("✖ Exit Role Preview", callback_data="adm:rprev:exit", style=STYLE_DANGER),)
        )
    footer_rows.append(
        (
            RichButton("🔄 Refresh", callback_data=f"adm:tab:{active_tab}", style=STYLE_PRIMARY),
            RichButton("✖ Close", callback_data="adm:close", style=STYLE_DANGER),
        )
    )
    return RichDocument(
        title="⚙️ Kayi Arena Admin",
        subtitle=f"{tab_label} · Admin Control",
        blocks=tuple(blocks),
        top_buttons=top_rows,
        footer_buttons=tuple(footer_rows),
        use_separator=True,
        serif_title=True,
    )


def _render_dashboard(
    coordinator: ArenaTelegramCoordinator,
    *,
    tab: str = "overview",
    user_id: int | None = None,
) -> tuple[str, InlineKeyboardMarkup]:
    text, markup, _media = _render_dashboard_doc(
        coordinator, tab=tab, user_id=user_id
    ).render_conventional()
    assert markup is not None
    return text, markup


def _back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[_btn("« Back to Admin", "adm:dash", style=STYLE_PRIMARY)]]
    )


def _render_char_browser(
    coordinator: ArenaTelegramCoordinator,
    actor_id: str,
    uid: str,
    *,
    page: int = 0,
) -> tuple[str, InlineKeyboardMarkup]:
    all_chars = coordinator.db.list_characters(universe_id=uid)
    counts = {"draft": 0, "review": 0, "approved": 0}
    for c in all_chars:
        counts[c.status.value] = counts.get(c.status.value, 0) + 1

    flt = coordinator.get_char_browser_filter(actor_id, uid)
    st_flt = flt["status"]
    rar_flt = flt["rarity"]
    img_flt = flt["image"]
    batch_flt = flt.get("batch", "all")
    q_flt = flt["query"].strip().lower()
    batch_map = get_naruto_batch_map() if uid == "naruto" else {}

    filtered = []
    for ch in all_chars:
        if st_flt != "all" and ch.status.value != st_flt:
            continue
        if rar_flt != "all" and ch.rarity != rar_flt:
            continue
        if batch_flt != "all" and batch_map.get(ch.character_id, "other") != batch_flt:
            continue
        has_cached = bool(coordinator.media_resolver.resolve_media_ref(ch))
        if img_flt == "cached" and not has_cached:
            continue
        if img_flt == "missing" and has_cached:
            continue
        if q_flt and q_flt not in ch.name.lower() and q_flt not in ch.character_id.lower():
            continue
        filtered.append(ch)

    per_page = 6
    total_pages = max(1, (len(filtered) + per_page - 1) // per_page)
    safe_page = max(0, min(page, total_pages - 1))
    chunk = filtered[safe_page * per_page : (safe_page + 1) * per_page]

    lines = [
        f"📚 <b>Manage Characters — {esc(uid)}</b>",
        f"Total: <b>{len(all_chars)}</b> | Draft: <b>{counts['draft']}</b> | Review: <b>{counts['review']}</b> | Approved: <b>{counts['approved']}</b>",
        f"Filters: Status=<code>{esc(st_flt)}</code> | Rarity=<code>{esc(rar_flt)}</code> | Img=<code>{esc(img_flt)}</code> | Batch=<code>{esc(batch_flt)}</code>"
        + (f" | Search=<code>{esc(q_flt)}</code>" if q_flt else ""),
        f"Matching: <b>{len(filtered)}</b>",
        "",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for ch in chunk:
        img_icon = "✅" if coordinator.media_resolver.resolve_media_ref(ch) else "⚠️"
        lines.append(
            f"{img_icon} <b>{esc(ch.name)}</b> [{esc(ch.rarity)}] — <code>{esc(ch.status.value)}</code>"
        )
        rows.append([_btn(f"👤 {ch.name[:24]} ({ch.rarity[:3]})", f"adm:chview:{ch.character_id}")])

    if not chunk:
        lines.append("<i>No characters match the current filters.</i>")

    rows.append(
        [
            _btn("All", f"adm:chflt:{uid}:status:all"),
            _btn("Draft", f"adm:chflt:{uid}:status:draft"),
            _btn("Review", f"adm:chflt:{uid}:status:review"),
            _btn("Approved", f"adm:chflt:{uid}:status:approved"),
        ]
    )
    rows.append(
        [
            _btn(f"🎲 Rarity: {rar_flt.title()}", f"adm:chflt:{uid}:rarity:cycle"),
            _btn(f"🖼️ Img: {img_flt.title()}", f"adm:chflt:{uid}:image:cycle"),
        ]
    )
    if uid == "naruto":
        rows.append([_btn(f"📦 Batch: {batch_flt}", f"adm:chflt:{uid}:batch:cycle")])
    rows.append(
        [
            _btn("🔍 Search Name", f"adm:chsearch:{uid}"),
            _btn("♻️ Reset Filters", f"adm:chreset:{uid}"),
        ]
    )
    rows.append(
        [
            _btn("📤 Submit Non-Held Drafts", f"adm:chsuball:{uid}"),
            _btn("✅ Batch Approve Review", f"adm:chappall:{uid}", style=STYLE_SUCCESS),
        ]
    )
    nav: list[InlineKeyboardButton] = []
    if safe_page > 0:
        nav.append(_btn("‹", f"adm:chars:{uid}:{st_flt}:{safe_page - 1}"))
    nav.append(_btn(f"{safe_page + 1}/{total_pages}", f"adm:chars:menu"))
    if safe_page + 1 < total_pages:
        nav.append(_btn("›", f"adm:chars:{uid}:{st_flt}:{safe_page + 1}"))
    rows.append(nav)
    rows.append([_btn("« Back to Admin", "adm:dash", style=STYLE_PRIMARY)])
    return clamp_text("\n".join(lines)), InlineKeyboardMarkup(inline_keyboard=rows)


_ACTION_PERMISSION_MAP: dict[str, str] = {
    "stats": "overview.stats.view",
    "diag": "overview.diagnostics.view",
    "univ": "universes.view",
    "uconf": "universes.edit",
    "utog": "universes.edit",
    "chars": "characters.view",
    "chflt": "characters.view",
    "chfltscreen": "characters.view",
    "chrange": "characters.view",
    "chreset": "characters.view",
    "chsearch": "characters.view",
    "chview": "characters.view",
    "chconf": "characters.approve",
    "chsub": "characters.approve",
    "chappr": "characters.approve",
    "chsuball": "characters.approve",
    "chappall": "characters.approve",
    "chappallc": "characters.approve",
    "chapppub": "characters.approve",
    "chapppubc": "characters.approve",
    "chdescpuball": "descriptions.publish",
    "chreopen": "characters.edit",
    "dsets": "datasets.view",
    "dpub": "datasets.publish",
    "dpubt": "datasets.publish",
    "dpubc": "datasets.publish",
    "matches": "matches.view",
    "mterm": "matches.terminate",
    "mtermc": "matches.terminate",
    "bcast": "community.broadcast",
    "bsend": "community.broadcast",
    "bcanc": "community.broadcast",
    "backup": "system.backup.export",
    "media": "media.view",
    "mstat": "media.view",
    "mrev": "media.view",
    "mprev": "media.view",
    "msync": "media.sync",
    "mup": "media.edit",
    "mupc": "media.edit",
    "mretry": "media.edit",
    "mrep": "media.edit",
    "mrepc": "media.edit",
    "setartp": "media.edit",
    "setartc": "media.edit",
    "wvid": "media.welcome_video",
    "wvidset": "media.welcome_video",
    "wvidc": "media.welcome_video",
    "wvidclr": "media.welcome_video",
    "maint": "system.maintenance",
    "mconf": "system.maintenance",
}


def _resolve_action_universe(
    coordinator: ArenaTelegramCoordinator, action: str, args: list[str]
) -> str | None:
    if not args:
        return None
    if action in {"uconf", "utog", "chflt", "chfltscreen", "chrange", "chreset", "chsearch", "chsuball", "chappall", "chappallc", "chapppub", "chapppubc", "chdescpuball", "dpub", "dpubt", "dpubc"}:
        return args[0]
    if action == "chars" and args[0] != "menu":
        return args[0]
    if action == "setartp" and args:
        return None
    if action in {"chview", "chconf", "chsub", "chappr", "chreopen", "mprev", "mrep"}:
        try:
            return coordinator.db.get_character_entry(":".join(args)).universe_id
        except Exception:
            return None
    if action == "ch2sec" and len(args) >= 2:
        try:
            return coordinator.db.get_character_entry(":".join(args[:-1])).universe_id
        except Exception:
            return None
    if action == "ch2" and len(args) >= 2:
        sub = args[0]
        if sub == "rev" and coordinator.store is not None:
            rev = coordinator.store.get_character_revision(args[1])
            if rev is not None:
                try:
                    return coordinator.db.get_character_entry(rev["character_id"]).universe_id
                except Exception:
                    return None
        elif sub == "restore" and len(args) >= 3:
            try:
                return coordinator.db.get_character_entry(":".join(args[1:-1])).universe_id
            except Exception:
                return None
        else:
            try:
                return coordinator.db.get_character_entry(":".join(args[1:])).universe_id
            except Exception:
                return None
    if action in {"mterm", "mtermc"}:
        match = coordinator.manager.get_match(args[0])
        return match.universe_id if match is not None else None
    if action == "mupc":
        # args is ``<mode>[:<universe_id>]``; the scope must be covered by the
        # permission check, not only by the batch selection below.
        scope = ":".join(args[1:])
        return scope or None
    return None


async def cmd_admin(message: Message, coordinator: ArenaTelegramCoordinator) -> None:
    ok, err, access = _is_authorized_admin_chat(message.from_user, message.chat, coordinator)
    if not ok:
        if message.from_user is not None and not access.is_active:
            coordinator.record_admin_audit(
                message.from_user.id,
                "permission_denied",
                target_type="command",
                target_id="admin",
                details={"reason": err},
            )
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=err)
        return
    assert message.from_user is not None
    tab = coordinator.get_admin_tab(str(message.from_user.id))
    doc = _render_dashboard_doc(coordinator, tab=tab, user_id=message.from_user.id)
    sent = await send_rich_message_safe(
        coordinator.bot, chat_id=message.chat.id, document=doc
    )
    if sent is not None:
        coordinator.register_admin_dashboard_owner(
            message.chat.id, sent.message_id, message.from_user.id
        )


async def handle_admin_input(
    message: Message, coordinator: ArenaTelegramCoordinator
) -> None:
    if message.from_user is None:
        return
    uid = str(message.from_user.id)
    obs_tok = set_rich_send_observer(
        lambda cid, mid: coordinator.register_admin_dashboard_owner(cid, mid, uid)
    )
    try:
        await _handle_admin_input_inner(message, coordinator)
    finally:
        reset_rich_send_observer(obs_tok)


async def _handle_admin_input_inner(
    message: Message, coordinator: ArenaTelegramCoordinator
) -> None:
    assert message.from_user is not None
    uid = str(message.from_user.id)
    ok, _err, access = _is_authorized_admin_chat(message.from_user, message.chat, coordinator)
    if not ok:
        coordinator.clear_admin_input_state(uid)
        coordinator.clear_broadcast_state(uid)
        return

    pending = coordinator.get_admin_input_state(uid)
    origin_chat = coordinator.get_admin_input_chat(uid)
    if pending is not None and (
        (origin_chat is not None and origin_chat != str(message.chat.id))
        or (origin_chat is None and message.chat.type != "private")
    ):
        pending = None
    if message.chat.type != "private" and pending is None and not coordinator.is_awaiting_broadcast(uid):
        return
    if pending is not None:
        mode, target_id = pending
        if message.text and message.text.strip().startswith("/"):
            return

        if mode in {"role_name", "role_emoji", "role_desc", "staff_add_id"}:
            handled = await handle_access_input(message, coordinator, mode, target_id)
            if handled:
                return

        if mode == "agrp_add":
            handled = await handle_admin_groups_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode.startswith("ch2_") or mode.startswith("chwiz_"):
            handled = await handle_chars_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode == "bulk_import":
            handled = await handle_bulk_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode.startswith("u2_"):
            handled = await handle_universes_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode == "m2_search":
            handled = await handle_media_match_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode.startswith("comm_"):
            handled = await handle_community_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode == "ov_search":
            handled = await handle_analytics_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode.startswith("sys_"):
            handled = await handle_system_input(message, coordinator, access, mode, target_id)
            if handled:
                return

        if mode == "char_search" and target_id:
            if not access.has("characters.view", universe_id=target_id):
                coordinator.clear_admin_input_state(uid)
                coordinator.record_admin_audit(uid, "permission_denied", target_type="input", target_id=mode)
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
                return
            q = (message.text or "").strip()
            coordinator.set_char_browser_filter(uid, target_id, query=q)
            coordinator.clear_admin_input_state(uid)
            doc = render_char_browser_v2(coordinator, uid, target_id, page=0, access=access)
            await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
            return

        if mode == "welcome_video":
            if not access.has("media.welcome_video"):
                coordinator.clear_admin_input_state(uid)
                coordinator.record_admin_audit(uid, "permission_denied", target_type="input", target_id=mode)
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
                return
            file_id = ""
            if message.video is not None:
                file_id = str(message.video.file_id)
            elif message.text:
                candidate = message.text.strip()
                if candidate and " " not in candidate:
                    file_id = candidate
            if not file_id:
                await send_message_safe(
                    coordinator.bot,
                    chat_id=message.chat.id,
                    text="⚠️ Please send a valid video file (audio preserved) or a Telegram video <code>file_id</code>.",
                )
                return
            coordinator.set_welcome_video_file_id(file_id)
            coordinator.clear_admin_input_state(uid)
            if coordinator.store:
                coordinator.store.record_admin_action(
                    actor_id=uid,
                    action="set_welcome_video",
                    target_type="setting",
                    target_id="welcome_video_file_id",
                    details={"file_id_prefix": file_id[:16]},
                )
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="✅ Welcome video updated and cached. New private /start messages will include it.",
                reply_markup=_back_kb(),
            )
            return

        if mode == "replace_image" and target_id:
            from app.telegram.media import replace_character_artwork

            entry = coordinator.db.get_character_entry(target_id)
            if not access.has("media.edit", universe_id=entry.universe_id):
                coordinator.clear_admin_input_state(uid)
                coordinator.record_admin_audit(uid, "permission_denied", target_type="input", target_id=mode)
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
                return
            if message.photo or (
                message.document is not None
                and str(getattr(message.document, "mime_type", "") or "").startswith("image/")
            ):
                if message.photo:
                    new_file_id = str(message.photo[-1].file_id)
                    new_unique_id = str(getattr(message.photo[-1], "file_unique_id", "") or "")
                else:
                    assert message.document is not None
                    new_file_id = str(message.document.file_id)
                    new_unique_id = str(getattr(message.document, "file_unique_id", "") or "")
                res = await replace_character_artwork(
                    coordinator,
                    entry,
                    actor_id=uid,
                    telegram_file_id=new_file_id,
                    telegram_file_unique_id=new_unique_id,
                )
                coordinator.clear_admin_input_state(uid)
                await send_message_safe(
                    coordinator.bot,
                    chat_id=message.chat.id,
                    text=res.message,
                    reply_markup=_back_kb(),
                )
                return

            if message.text:
                res = await replace_character_artwork(
                    coordinator,
                    entry,
                    actor_id=uid,
                    url_or_file_id=message.text.strip(),
                )
                if not res.ok:
                    await send_message_safe(
                        coordinator.bot,
                        chat_id=message.chat.id,
                        text=res.message,
                    )
                    return
                coordinator.clear_admin_input_state(uid)
                await send_message_safe(
                    coordinator.bot,
                    chat_id=message.chat.id,
                    text=res.message,
                    reply_markup=_back_kb(),
                )
                return

    if not coordinator.is_awaiting_broadcast(uid):
        return
    if not access.has("community.broadcast"):
        coordinator.clear_broadcast_state(uid)
        coordinator.record_admin_audit(uid, "permission_denied", target_type="input", target_id="broadcast")
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
        return
    raw_text = (message.text or "").strip()
    if not raw_text or raw_text.startswith("/"):
        return
    coordinator.set_broadcast_draft(uid, raw_text)
    targets = coordinator.store.list_known_chats() if coordinator.store else []
    preview = clamp_text(
        "\n".join(
            [
                "📢 <b>Broadcast Preview</b>",
                "",
                esc(raw_text),
                "",
                f"Target chats: <b>{len(targets)}</b>",
                "Confirm sending this broadcast?",
            ]
        )
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("✅ Yes, Send Broadcast", "adm:bsend", style=STYLE_SUCCESS),
                _btn("✖ Cancel", "adm:bcanc", style=STYLE_DANGER),
            ]
        ]
    )
    await send_message_safe(
        coordinator.bot, chat_id=message.chat.id, text=preview, reply_markup=kb
    )


async def handle_admin_callback(
    query: CallbackQuery, coordinator: ArenaTelegramCoordinator
) -> None:
    msg = query.message
    ok, err, access = _is_authorized_admin_chat(
        query.from_user, msg.chat if msg else None, coordinator
    )
    if not ok:
        if query.from_user is not None:
            uid_s = str(query.from_user.id)
            coordinator.clear_admin_input_state(uid_s)
            coordinator.clear_broadcast_state(uid_s)
            coordinator.record_admin_audit(
                uid_s,
                "permission_denied",
                target_type="callback",
                target_id=str(query.data or ""),
                details={"reason": err},
            )
        await answer_callback_safe(query, err, show_alert=True)
        return
    assert msg is not None and query.from_user is not None

    actor_id = str(query.from_user.id)
    chat_id = str(msg.chat.id)
    msg_id = msg.message_id
    if msg.chat.type != "private":
        dash_owner = coordinator.get_admin_dashboard_owner(chat_id, msg_id)
        if dash_owner is None:
            await answer_callback_safe(
                query,
                "🔒 This admin dashboard session is no longer active. Run /admin again.",
                show_alert=True,
            )
            return
        if dash_owner != actor_id:
            await answer_callback_safe(
                query,
                "⛔ Only the staff member who opened this dashboard can interact with it.",
                show_alert=True,
            )
            return

    parts = (query.data or "").split(":")
    action = parts[1] if len(parts) > 1 else "dash"
    args = parts[2:]

    if msg.chat.type != "private" and (
        action == "backup"
        or (
            action == "sys"
            and args
            and args[0] in {"audit", "auditflt", "auditexp", "mkbak", "rest", "cfg", "set"}
        )
    ):
        await answer_callback_safe(
            query,
            "🔒 Private audit records, backups, and system settings are restricted to private chat.",
            show_alert=True,
        )
        return

    coordinator.set_admin_last_chat(actor_id, chat_id)
    obs_tok = set_rich_send_observer(
        lambda cid, mid: coordinator.register_admin_dashboard_owner(cid, mid, actor_id)
    )
    try:
        await _handle_admin_callback_inner(query, coordinator, access, actor_id, chat_id, msg_id, msg, action, args)
    finally:
        reset_rich_send_observer(obs_tok)


async def _handle_admin_callback_inner(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    actor_id: str,
    chat_id: str,
    msg_id: int,
    msg: Message,
    action: str,
    args: list[str],
) -> None:
    if await handle_access_callback(query, coordinator, action, args):
        return

    if await handle_admin_groups_callback(query, coordinator, access, action, args):
        return

    if await handle_chars_callback(query, coordinator, access, action, args):
        return

    if await handle_bulk_callback(query, coordinator, access, action, args):
        return

    if await handle_universes_callback(query, coordinator, access, action, args):
        return

    if await handle_media_match_callback(query, coordinator, access, action, args):
        return

    if await handle_community_callback(query, coordinator, access, action, args):
        return

    if await handle_analytics_callback(query, coordinator, access, action, args):
        return

    if action == "err":
        await handle_error_center_callback(
            coordinator=coordinator,
            query=query,
            access=access,
            actor_id=actor_id,
            chat_id=chat_id,
            msg_id=msg_id,
            args=args,
        )
        return
    if action == "artjob" and args:
        if not access.is_owner:
            await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
            return
        import json as _json
        from app.telegram.media_maintenance import render_bulk_art_progress

        raw = coordinator.store.get_setting("bulk_art_job", "{}") if coordinator.store else "{}"
        job = _json.loads(raw or "{}")
        if args[0] == "cancel" and job.get("status") == "running" and coordinator.store is not None:
            job["status"] = "cancelled"
            coordinator.store.set_setting("bulk_art_job", _json.dumps(job))
        elif args[0] == "failures":
            from app.telegram.rich_messages import RichButton, RichDocument, RichParagraph, RichTable, STYLE_PRIMARY

            failed_items = dict(job.get("failed_items") or {})
            if not failed_items:
                from pathlib import Path

                mpath = Path("data/research/attack_on_titan/color_replacement_manifest.json")
                if mpath.exists():
                    mdata = _json.loads(mpath.read_text(encoding="utf-8"))
                    records = mdata.get("records") if isinstance(mdata.get("records"), dict) else mdata
                    for cid, info in records.items():
                        if not isinstance(info, dict):
                            continue
                        rep_url = str(info.get("replacement_url") or "").strip()
                        if not rep_url:
                            continue
                        try:
                            ent = coordinator.db.get_character_entry(cid)
                            if str(ent.image.url_or_ref or "").strip() != rep_url:
                                failed_items[cid] = "Replacement not yet applied"
                        except Exception:
                            pass
            rows = tuple((cid, str(err)[:60]) for cid, err in list(failed_items.items())[:15])
            doc = RichDocument(
                title=f"🔎 Bulk Art Failures ({len(failed_items)})",
                blocks=(
                    (RichTable(headers=("Character ID", "Reason"), rows=rows),)
                    if rows
                    else (RichParagraph("No failed items recorded."),)
                ),
                footer_buttons=((RichButton("« Back", callback_data="adm:artjob:refresh", style=STYLE_PRIMARY),),),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return
        elif args[0] == "fixchecksums":
            import asyncio
            from pathlib import Path
            from app.telegram.media import MediaPipeline
            from app.telegram.media_maintenance import run_bulk_artwork_manifest_job

            failed_ids = set((job.get("failed_items") or {}).keys())
            mpath = Path("data/research/attack_on_titan/color_replacement_manifest.json")
            sub_manifest: dict[str, Any] = {}
            pipeline = MediaPipeline(coordinator.store) if coordinator.store else None
            if mpath.exists() and pipeline is not None:
                mdata = _json.loads(mpath.read_text(encoding="utf-8"))
                records = mdata.get("records") if isinstance(mdata.get("records"), dict) else mdata
                for cid, info in records.items():
                    if not isinstance(info, dict) or cid == "attack_on_titan_kiyomi":
                        continue
                    rep_url = str(info.get("replacement_url") or "").strip()
                    if not rep_url:
                        continue
                    if failed_ids and cid not in failed_ids:
                        continue
                    try:
                        ent = coordinator.db.get_character_entry(cid)
                        if isinstance(ent.artwork, dict) and ent.artwork.get("owner_replaced"):
                            continue
                        if not failed_ids and str(ent.image.url_or_ref or "").strip() == rep_url:
                            continue
                        await pipeline.download_and_prepare(rep_url)
                        new_sha = str(getattr(pipeline, "_last_raw_sha256", "") or "")
                        if new_sha:
                            sub_manifest[cid] = {**info, "sha256": new_sha}
                    except Exception:
                        continue
            if not sub_manifest:
                await answer_callback_safe(query, "No recoverable checksum failures found.", show_alert=True)
                return
            asyncio.create_task(
                run_bulk_artwork_manifest_job(
                    coordinator,
                    sub_manifest,
                    actor_id=str(actor_id),
                    chat_id=chat_id,
                    message_id=msg_id,
                )
            )
            await answer_callback_safe(query, f"Fixed checksums & retrying {len(sub_manifest)} item(s)...")
            return
        elif args[0] == "retry":
            import asyncio
            from pathlib import Path
            from app.telegram.media_maintenance import run_bulk_artwork_manifest_job

            failed_ids = set((job.get("failed_items") or {}).keys())
            mpath = Path("data/research/attack_on_titan/color_replacement_manifest.json")
            sub_manifest: dict[str, Any] = {}
            if mpath.exists():
                mdata = _json.loads(mpath.read_text(encoding="utf-8"))
                records = mdata.get("records") if isinstance(mdata.get("records"), dict) else mdata
                for cid, info in records.items():
                    if not isinstance(info, dict):
                        continue
                    rep_url = str(info.get("replacement_url") or "").strip()
                    if not rep_url:
                        continue
                    if failed_ids:
                        if cid in failed_ids:
                            sub_manifest[cid] = info
                    else:
                        try:
                            ent = coordinator.db.get_character_entry(cid)
                            if str(ent.image.url_or_ref or "").strip() != rep_url:
                                sub_manifest[cid] = info
                        except Exception:
                            pass
            if not sub_manifest:
                await answer_callback_safe(query, "No failed/unapplied items to retry.", show_alert=True)
                return
            asyncio.create_task(
                run_bulk_artwork_manifest_job(
                    coordinator,
                    sub_manifest,
                    actor_id=str(actor_id),
                    chat_id=chat_id,
                    message_id=msg_id,
                )
            )
            await answer_callback_safe(query, f"Retrying {len(sub_manifest)} item(s)...")
            return
        doc = render_bulk_art_progress(job)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Cancelled." if args[0] == "cancel" else "Refreshed.")
        return
    if action == "readiness" and args:
        from app.telegram.handlers.admin_chars import render_universe_readiness

        uid = args[0].strip().lower()
        if not access.can_access_universe(uid):
            await answer_callback_safe(query, "⛔ Universe access denied.", show_alert=True)
            return
        doc = render_universe_readiness(coordinator, uid)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return
    if action == "studio":
        await answer_callback_safe(
            query,
            "Character Studio has been retired. Use /importchars for dataset imports.",
            show_alert=True,
        )
        return
    if await handle_system_callback(query, coordinator, access, action, args):
        return

    if action == "close":
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="⚙️ Admin panel closed.",
            reply_markup=None,
        )
        await answer_callback_safe(query)
        return

    if action == "tab" and args:
        selected = coordinator.set_admin_tab(actor_id, args[0])
        doc = _render_dashboard_doc(coordinator, tab=selected, user_id=query.from_user.id)
        await edit_rich_message_safe(
            coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc
        )
        await answer_callback_safe(query)
        return

    if action == "dash":
        selected = coordinator.get_admin_tab(actor_id)
        doc = _render_dashboard_doc(coordinator, tab=selected, user_id=query.from_user.id)
        await edit_rich_message_safe(
            coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc
        )
        await answer_callback_safe(query)
        return

    req_perm = (
        ("media.sync" if (args and args[0] == "1") else "media.edit")
        if action == "mupc"
        else _ACTION_PERMISSION_MAP.get(action)
    )
    if req_perm is not None:
        target_univ = _resolve_action_universe(coordinator, action, args)
        if not access.has(req_perm, universe_id=target_univ):
            coordinator.clear_admin_input_state(actor_id)
            coordinator.clear_broadcast_state(actor_id)
            coordinator.record_admin_audit(
                actor_id,
                "permission_denied",
                target_type="callback",
                target_id=action,
                details={"required": req_perm, "universe_id": target_univ},
            )
            await answer_callback_safe(
                query,
                f"⛔ Permission denied ({req_perm}).",
                show_alert=True,
            )
            return

    if action == "stats":
        doc = render_analytics_screen(
            coordinator,
            access,
            window="all",
            include_audit=(msg.chat.type == "private"),
        )
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action == "diag":
        doc = render_diagnostics_center(coordinator, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    # ------------------------------------------------------------------
    # Universe Management
    # ------------------------------------------------------------------
    if action == "univ":
        doc = render_universes_home(coordinator, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action == "utog" and args:
        uid = args[0]
        u = coordinator.db.get_universe(uid)
        verb = "Deactivate" if u.active else "Activate"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn(f"Confirm {verb}", f"adm:uconf:{uid}", style=STYLE_DANGER if u.active else STYLE_SUCCESS),
                    _btn("Cancel", "adm:univ"),
                ]
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"⚠️ {verb} universe <b>{esc(u.name)}</b>?",
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "uconf" and args:
        uid = args[0]
        u = coordinator.db.get_universe(uid)
        updated = coordinator.db.set_universe_active(uid, not u.active)
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="toggle_universe_active",
                target_type="universe",
                target_id=uid,
                details={"active": updated.active},
            )
        await answer_callback_safe(
            query, f"{updated.name} is now {'active' if updated.active else 'inactive'}."
        )
        # Refresh universe list
        query_copy = query
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"✅ Universe <b>{esc(updated.name)}</b> updated ({'Active' if updated.active else 'Inactive'}).",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Manage Universes", "adm:univ")]]
            ),
        )
        return

    # ------------------------------------------------------------------
    # Character Evaluation Review & Approval
    # ------------------------------------------------------------------
    if action == "chars":
        sub = args[0] if args else "menu"
        if sub == "menu":
            doc = render_chars_home(coordinator, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return

        uid = sub
        if len(args) > 1 and args[1] in {"all", "draft", "review", "approved"}:
            coordinator.set_char_browser_filter(actor_id, uid, status=args[1])
        page = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
        doc = render_char_browser_v2(coordinator, actor_id, uid, page=page, access=access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action == "chflt" and len(args) >= 3:
        uid, key, val = args[0], args[1], args[2]
        flt = coordinator.get_char_browser_filter(actor_id, uid)
        page_num = 0
        if key == "status":
            order_st = ("all", "draft", "review", "approved")
            if val == "cycle":
                cur = flt.get("status", "all")
                nxt = order_st[(order_st.index(cur) + 1) % len(order_st)] if cur in order_st else "all"
                coordinator.set_char_browser_filter(actor_id, uid, status=nxt)
            else:
                coordinator.set_char_browser_filter(actor_id, uid, status=val)
        elif key == "rarity":
            order = ("all",) + tuple(RARITY_TIERS)
            cur = flt.get("rarity", "all")
            nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "all"
            coordinator.set_char_browser_filter(actor_id, uid, rarity=nxt)
        elif key == "image":
            order_img = ("all", "verified", "pending", "missing")
            cur = flt.get("image", "all")
            nxt = order_img[(order_img.index(cur) + 1) % len(order_img)] if cur in order_img else "all"
            coordinator.set_char_browser_filter(actor_id, uid, image=nxt)
        elif key == "desc":
            order_d = ("all", "published", "missing")
            cur = flt.get("desc", "all")
            nxt = order_d[(order_d.index(cur) + 1) % len(order_d)] if cur in order_d else "all"
            coordinator.set_char_browser_filter(actor_id, uid, desc=nxt)
        elif key == "avail":
            order_a = ("active", "archived", "all")
            cur = flt.get("avail", "active")
            nxt = order_a[(order_a.index(cur) + 1) % len(order_a)] if cur in order_a else "active"
            coordinator.set_char_browser_filter(actor_id, uid, avail=nxt)
        elif key == "range":
            coordinator.set_char_browser_filter(actor_id, uid, range=val)
            page_num = int(args[3]) if len(args) > 3 and args[3].isdigit() else 0
        elif key == "batch":
            order_b = ("all", "initial_60", "003", "004-A", "004-B")
            cur = flt.get("batch", "all")
            nxt = order_b[(order_b.index(cur) + 1) % len(order_b)] if cur in order_b else "all"
            coordinator.set_char_browser_filter(actor_id, uid, batch=nxt)
        if val == "cycle":
            doc = render_char_filter_screen(coordinator, actor_id, uid)
        else:
            doc = render_char_browser_v2(coordinator, actor_id, uid, page=page_num, access=access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action == "chreset" and args:
        uid = args[0]
        coordinator.set_char_browser_filter(
            actor_id, uid, status="all", rarity="all", image="all", desc="all", avail="active", batch="all", range="0", query=""
        )
        doc = render_char_filter_screen(coordinator, actor_id, uid)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Filters reset.")
        return

    if action == "chsearch" and args:
        uid = args[0]
        coordinator.set_admin_input_state(actor_id, "char_search", uid)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"🔍 <b>Search Characters in {esc(uid)}</b>\n\nSend the character name, alias, or ID to filter by.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("✖ Cancel", f"adm:chars:{uid}:all:0", style=STYLE_DANGER)]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "chview" and args:
        cid = ":".join(args)
        doc = render_char_profile_v2(coordinator, actor_id, cid, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action == "chsub" and args:
        cid = ":".join(args)
        entry = coordinator.db.submit_for_review(cid)
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="submit_character_review",
                target_type="character",
                target_id=cid,
                details={},
            )
        await answer_callback_safe(query, f"{entry.name} submitted for review.")
        return

    if action == "chappr" and args:
        cid = ":".join(args)
        entry = coordinator.db.get_character_entry(cid)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn("Confirm Approval", f"adm:chconf:{cid}", style=STYLE_SUCCESS),
                    _btn("Cancel", f"adm:chars:{entry.universe_id}:review:0"),
                ]
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"⚠️ Approve <b>{esc(entry.name)}</b> (<code>{esc(cid)}</code>) for publication?",
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "chconf" and args:
        cid = ":".join(args)
        entry = coordinator.db.approve_character(cid)
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="approve_character",
                target_type="character",
                target_id=cid,
                details={"universe_id": entry.universe_id},
            )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"✅ Approved <b>{esc(entry.name)}</b>.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Characters", f"adm:chars:{entry.universe_id}:review:0")]]
            ),
        )
        await answer_callback_safe(query, "Character approved.")
        return

    if action == "chreopen" and args:
        cid = ":".join(args)
        entry = coordinator.db.reopen_to_draft(cid)
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="reopen_character_draft",
                target_type="character",
                target_id=cid,
                details={"universe_id": entry.universe_id},
            )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"↩️ Reopened <b>{esc(entry.name)}</b> to Draft.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Characters", f"adm:chars:{entry.universe_id}:approved:0")]]
            ),
        )
        await answer_callback_safe(query, "Reopened to Draft.")
        return

    if action == "chsuball" and args:
        uid = args[0]
        flt = coordinator.get_char_browser_filter(actor_id, uid)
        batch_flt = flt.get("batch", "all")
        batch_map = get_naruto_batch_map() if (uid == "naruto" and batch_flt != "all") else {}
        drafts = coordinator.db.list_characters(universe_id=uid, status=EvaluationStatus.DRAFT)
        submitted = 0
        held_skipped = 0
        for ch in drafts:
            if batch_flt != "all" and batch_map.get(ch.character_id, "other") != batch_flt:
                continue
            if ch.name in ALL_HELD_NARUTO_NAMES:
                held_skipped += 1
                continue
            coordinator.db.submit_for_review(ch.character_id)
            submitted += 1
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="batch_submit_review",
                target_type="universe",
                target_id=uid,
                details={"submitted": submitted, "held_skipped": held_skipped, "batch": batch_flt},
            )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"📤 Submitted <b>{submitted}</b> non-held Draft characters to Review (Batch: <code>{esc(batch_flt)}</code>).\n⏸ Held preserved: <b>{held_skipped}</b>.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [_btn("✅ Batch Approve Review", f"adm:chappall:{uid}", style=STYLE_SUCCESS)],
                    [_btn("« View Review Queue", f"adm:chars:{uid}:review:0")],
                ]
            ),
        )
        await answer_callback_safe(query, f"Submitted {submitted} to Review.")
        return

    if action == "chappall" and args:
        uid = args[0]
        flt = coordinator.get_char_browser_filter(actor_id, uid)
        batch_flt = flt.get("batch", "all")
        batch_map = get_naruto_batch_map() if (uid == "naruto" and batch_flt != "all") else {}
        in_review = [
            c
            for c in coordinator.db.list_characters(universe_id=uid, status=EvaluationStatus.REVIEW)
            if c.name not in ALL_HELD_NARUTO_NAMES
            and (batch_flt == "all" or batch_map.get(c.character_id, "other") == batch_flt)
        ]
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn(f"Confirm Approve ({len(in_review)})", f"adm:chappallc:{uid}:{batch_flt}", style=STYLE_SUCCESS),
                    _btn("Cancel", f"adm:chars:{uid}:review:0"),
                ]
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"⚠️ Approve <b>{len(in_review)}</b> non-held Review characters in <code>{esc(uid)}</code> (Batch: <code>{esc(batch_flt)}</code>) for publication?\n\nHeld characters remain excluded.",
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "chappallc" and args:
        uid = args[0]
        batch_flt = args[1] if len(args) > 1 and args[1] in {"all", "initial_60", "003", "004-A", "004-B"} else "all"
        batch_map = get_naruto_batch_map() if (uid == "naruto" and batch_flt != "all") else {}
        in_review = coordinator.db.list_characters(universe_id=uid, status=EvaluationStatus.REVIEW)
        approved = 0
        for ch in in_review:
            if ch.name in ALL_HELD_NARUTO_NAMES:
                continue
            if batch_flt != "all" and batch_map.get(ch.character_id, "other") != batch_flt:
                continue
            coordinator.db.approve_character(ch.character_id)
            approved += 1
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="batch_approve_characters",
                target_type="universe",
                target_id=uid,
                details={"approved": approved, "batch": batch_flt},
            )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"✅ Batch-approved <b>{approved}</b> non-held characters in <code>{esc(uid)}</code>.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [_btn("🚀 Publish Production Dataset", f"adm:dpub:{uid}", style=STYLE_SUCCESS)],
                    [_btn("📦 Go to Datasets", "adm:dsets", style=STYLE_PRIMARY)],
                    [_btn("« Back to Characters", f"adm:chars:{uid}:approved:0")],
                ]
            ),
        )
        await answer_callback_safe(query, f"Approved {approved} characters.")
        return

    if action == "chapppub" and args:
        from app.telegram.handlers.admin_chars import inspect_universe_approval_eligibility

        if not access.is_owner:
            await answer_callback_safe(query, "⛔ Owner-only action.", show_alert=True)
            return
        uid = args[0]
        info = inspect_universe_approval_eligibility(coordinator, universe_id=uid, release_holds=False)
        lines = [
            f"🚀 <b>Approve &amp; Publish All Eligible · {esc(uid)}</b>",
            "",
            f"• Already Approved: <b>{len(info['already_approved'])}</b>",
            f"• Eligible Draft/Review: <b>{len(info['eligible_ids'])}</b>",
            f"• Historical Holds: <b>{len(info['held_names'])}</b>",
            f"• Skipped / Blocked: <b>{len(info['blocked_reasons'])}</b>",
        ]
        if info["blocked_reasons"]:
            lines.append("")
            lines.append("<b>Blockers (first 10):</b>")
            for cname, reason in info["blocked_reasons"][:10]:
                lines.append(f"• {esc(cname)}: {esc(reason)}")
        kb_rows = [
            [_btn(f"✅ Confirm ({len(info['eligible_ids'])} eligible)", f"adm:chapppubc:{uid}:0", style=STYLE_SUCCESS)]
        ]
        if info["held_names"]:
            kb_rows.append(
                [_btn(f"🔓 Confirm + Release Holds ({len(info['held_names'])})", f"adm:chapppubc:{uid}:1", style=STYLE_DANGER)]
            )
        kb_rows.append([_btn("✖ Cancel", f"adm:chars:{uid}:all:0")])
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=clamp_text("\n".join(lines)),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
        )
        await answer_callback_safe(query)
        return

    if action == "chapppubc" and args:
        from app.telegram.handlers.admin_chars import approve_and_publish_all_eligible

        if not access.is_owner:
            await answer_callback_safe(query, "⛔ Owner-only action.", show_alert=True)
            return
        uid = args[0]
        release_holds = len(args) > 1 and args[1] == "1"
        res = approve_and_publish_all_eligible(
            coordinator, universe_id=uid, actor_id=actor_id, release_holds=release_holds
        )
        lines = [
            f"🚀 <b>Approve &amp; Publish Complete · {esc(uid)}</b>",
            "",
            f"• Newly Approved: <b>{res['approved_now']}</b>",
            f"• Total Approved: <b>{res['approved_now'] + res['already_approved']}</b>",
            f"• Published Version: <code>{esc(res['published_version'] or 'None')}</code>",
        ]
        if res["pub_error"]:
            lines.append(f"• ⚠️ Publish Error: {esc(res['pub_error'])}")
        if res["blocked_reasons"]:
            lines.append("")
            lines.append("<b>Remaining Non-Approvable (first 10):</b>")
            for cname, reason in res["blocked_reasons"][:10]:
                lines.append(f"• {esc(cname)}: {esc(reason)}")
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=clamp_text("\n".join(lines)),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Characters", f"adm:chars:{uid}:approved:0")]]
            ),
        )
        await answer_callback_safe(query, f"Approved {res['approved_now']} characters.")
        return

    if action == "chdescpuball" and args:
        from app.telegram.handlers.admin_chars import approve_and_publish_all_descriptions

        if not access.is_owner:
            await answer_callback_safe(query, "⛔ Owner-only action.", show_alert=True)
            return
        uid = args[0]
        res = approve_and_publish_all_descriptions(coordinator, universe_id=uid, actor_id=actor_id)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=(
                f"📝 <b>Descriptions Published · {esc(uid)}</b>\n\n"
                f"• Newly Published: <b>{res['published']}</b>\n"
                f"• Newer Preserved: <b>{res['preserved']}</b>\n"
                f"• Missing Source Text: <b>{res['missing']}</b>"
            ),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Characters", f"adm:chars:{uid}:all:0")]]
            ),
        )
        await answer_callback_safe(query, f"Published {res['published']} descriptions.")
        return

    # ------------------------------------------------------------------
    # Dataset Management & Publication
    # ------------------------------------------------------------------
    if action == "dsets":
        doc = render_publication_center(coordinator, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action == "dpubt" and args:
        uid = args[0]
        eligible_ids = [
            c.character_id
            for c in coordinator.db.list_characters(universe_id=uid)
            if c.name not in ALL_HELD_NARUTO_NAMES and c.power is not None and c.fit is not None
        ]
        ver = generate_dataset_version(uid, DatasetKind.TEST)
        try:
            manifest, _health = coordinator.db.publish_dataset(
                universe_id=uid,
                dataset_version=ver,
                kind=DatasetKind.TEST,
                character_ids=eligible_ids,
            )
            if coordinator.store:
                coordinator.store.record_admin_action(
                    actor_id=actor_id,
                    action="publish_test_dataset",
                    target_type="dataset",
                    target_id=manifest.dataset_version,
                    details={"universe_id": uid, "count": len(manifest.records)},
                )
            text = (
                f"🧪 Published preliminary testing dataset <code>{esc(manifest.dataset_version)}</code> "
                f"({len(manifest.records)} non-held characters; review statuses preserved)."
            )
        except Exception as exc:
            text = f"⚠️ Testing publication blocked: {esc(exc)}"
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Datasets", "adm:dsets")]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "dpub" and args:
        uid = args[0]
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn("Confirm Publish", f"adm:dpubc:{uid}", style=STYLE_SUCCESS),
                    _btn("Cancel", "adm:dsets"),
                ]
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"⚠️ Validate and publish a new immutable dataset for <code>{esc(uid)}</code>?\n\nExisting active and completed matches remain pinned to their original dataset versions.",
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "dpubc" and args:
        uid = args[0]
        ver = generate_dataset_version(uid, DatasetKind.PRODUCTION)
        try:
            manifest, _health = coordinator.db.publish_dataset(
                universe_id=uid,
                dataset_version=ver,
                kind=DatasetKind.PRODUCTION,
            )
            published_ver = manifest.dataset_version
            if coordinator.store:
                coordinator.store.record_admin_action(
                    actor_id=actor_id,
                    action="publish_dataset",
                    target_type="dataset",
                    target_id=published_ver,
                    details={"universe_id": uid, "kind": "production", "count": len(manifest.records)},
                )
            text = f"✅ Published immutable <b>production</b> dataset <code>{esc(published_ver)}</code> ({len(manifest.records)} characters)."
        except Exception as exc:
            text = f"⚠️ Publication blocked: {esc(exc)}"
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Datasets", "adm:dsets")]]
            ),
        )
        await answer_callback_safe(query)
        return

    # ------------------------------------------------------------------
    # Active Matches & Administrative Termination
    # ------------------------------------------------------------------
    if action == "matches":
        doc = render_match_browser_v2(coordinator, actor_id, access, tab="active", page=0)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action == "mterm" and args:
        mid = args[0]
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn("Confirm Termination", f"adm:mtermc:{mid}", style=STYLE_DANGER),
                    _btn("Cancel", "adm:matches"),
                ]
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"⚠️ Administratively terminate match <code>#{esc(mid)}</code>?\n\nNo victory will be fabricated.",
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "mtermc" and args:
        mid = args[0]
        res = await coordinator.manager.terminate_match_externally(
            match_id=mid,
            reason=TerminationReason.ADMINISTRATIVE,
            source_label="admin_panel",
            caller_reference=f"admin:{actor_id}",
        )
        if res.accepted and res.match is not None:
            if coordinator.store:
                coordinator.store.record_admin_action(
                    actor_id=actor_id,
                    action="terminate_match",
                    target_type="match",
                    target_id=mid,
                    details={"reason": "administrative"},
                )
            await coordinator.sync_match_ui(
                res.match,
                last_action_line="Match terminated by administrator.",
                update_board=True,
                update_card=True,
            )
            msg_text = f"✅ Match <code>#{esc(mid)}</code> terminated."
        else:
            msg_text = f"⚠️ Could not terminate match: {esc(res.message)}"
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=msg_text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Active Matches", "adm:matches")]]
            ),
        )
        await answer_callback_safe(query)
        return

    # ------------------------------------------------------------------
    # Broadcast
    # ------------------------------------------------------------------
    if action == "bcast":
        coordinator.begin_broadcast_compose(actor_id)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="📢 <b>Broadcast</b>\n\nSend the broadcast message text in this private chat now, or click Cancel.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("✖ Cancel", "adm:bcanc", style=STYLE_DANGER)]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "bcanc":
        coordinator.clear_broadcast_state(actor_id)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="📢 Broadcast cancelled.",
            reply_markup=_back_kb(),
        )
        await answer_callback_safe(query, "Cancelled.")
        return

    if action == "bsend":
        draft = coordinator.pop_broadcast_draft(actor_id)
        if not draft:
            await answer_callback_safe(query, "No broadcast draft found.", show_alert=True)
            return
        targets = coordinator.store.list_known_chats() if coordinator.store else []
        sent_ok = 0
        failed = 0
        for target_chat_id in targets:
            res_msg = await send_message_safe(
                coordinator.bot,
                chat_id=target_chat_id,
                text=f"📢 <b>Kayi Arena Announcement</b>\n\n{esc(draft)}",
            )
            if res_msg is not None:
                sent_ok += 1
            else:
                failed += 1
            await asyncio.sleep(0.05)

        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="send_broadcast",
                target_type="broadcast",
                target_id=f"chats:{len(targets)}",
                details={"sent": sent_ok, "failed": failed},
            )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"📢 <b>Broadcast Complete</b>\n\nDelivered: <b>{sent_ok}</b>\nFailed/Blocked: <b>{failed}</b>",
            reply_markup=_back_kb(),
        )
        await answer_callback_safe(query, "Broadcast finished.")
        return

    # ------------------------------------------------------------------
    # Database Backup
    # ------------------------------------------------------------------
    if action == "backup":
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_dir = Path("backups")
        backup_dir.mkdir(parents=True, exist_ok=True)
        state_ok, state_msg = (
            coordinator.store.integrity_check() if coordinator.store else (True, "in-memory")
        )
        state_bak = backup_dir / f"kayi_arena_state_{ts}.sqlite3"
        if coordinator.store is not None:
            coordinator.store.backup_to(state_bak)
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="database_backup",
                target_type="database",
                target_id=state_bak.name,
                details={"integrity": state_msg},
            )
        text = clamp_text(
            "\n".join(
                [
                    "💾 <b>Database Backup Complete</b>",
                    "",
                    f"Integrity check: <b>{'OK' if state_ok else 'ERROR'}</b> ({esc(state_msg)})",
                    f"Snapshot: <code>{esc(state_bak.name)}</code>",
                ]
            )
        )
        await edit_message_text_safe(
            coordinator.bot, chat_id=chat_id, message_id=msg_id, text=text, reply_markup=_back_kb()
        )
        await answer_callback_safe(query, "Backup created.")
        return

    # ------------------------------------------------------------------
    # Media Manager & Welcome Video
    # ------------------------------------------------------------------
    if action == "media":
        doc = render_media_manager_v2(coordinator, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return

    if action in {"msync", "mup", "mretry"}:
        if not coordinator.config.media_channel_id:
            await edit_message_text_safe(
                coordinator.bot,
                chat_id=chat_id,
                message_id=msg_id,
                text="⚠️ <b>MEDIA_CHANNEL_ID</b> is not configured. Set it in environment variables first.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[_btn("« Back to Media", "adm:media")]]
                ),
            )
            await answer_callback_safe(query)
            return
        scope_id = ":".join(args)
        scope_name = "all universes"
        if scope_id:
            scope_universe = next(
                (
                    u
                    for u in coordinator.db.list_universes(active_only=False)
                    if u.universe_id == scope_id
                ),
                None,
            )
            if scope_universe is None:
                await answer_callback_safe(query, "Unknown universe.", show_alert=True)
                return
            scope_name = scope_universe.name
        mode_code = "1" if action == "msync" else ("2" if action == "mretry" else "0")
        verb = (
            "Force-sync all"
            if action == "msync"
            else ("Retry failed" if action == "mretry" else "Upload missing")
        )
        confirm_data = f"adm:mupc:{mode_code}" + (f":{scope_id}" if scope_id else "")
        if len(confirm_data.encode("utf-8")) > 64:
            # Telegram rejects callback_data over 64 bytes, which would make the
            # confirmation keyboard unusable for this universe.
            await answer_callback_safe(
                query,
                "This universe ID is too long for a scoped conversion. Use the global action.",
                show_alert=True,
            )
            return
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn(f"✅ Confirm {verb}", confirm_data, style=STYLE_SUCCESS),
                    _btn("Cancel", "adm:media"),
                ]
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=(
                f"🖼️ <b>{verb} character images</b> for <b>{esc(scope_name)}</b> "
                f"to channel <code>{coordinator.config.media_channel_id}</code>?"
            ),
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "mupc":
        if not coordinator.config.media_channel_id:
            await answer_callback_safe(query, "MEDIA_CHANNEL_ID not configured.", show_alert=True)
            return
        mode_code = args[0] if args else "0"
        scope_id = ":".join(args[1:])
        force = mode_code == "1"
        only_failed = mode_code == "2"
        if coordinator.store is None:
            # Without a store nothing is cached and failures are not remembered,
            # so every retry would re-upload characters that already succeeded.
            await answer_callback_safe(
                query,
                "Media sync needs the state store to track cached uploads and failures.",
                show_alert=True,
            )
            return
        universes = coordinator.db.list_universes(active_only=False)
        if scope_id:
            universes = [u for u in universes if u.universe_id == scope_id]
            if not universes:
                await answer_callback_safe(query, "Unknown universe.", show_alert=True)
                return
        else:
            # The global callback must not widen a selected-scope account to
            # every universe; keep only the universes it may sync.
            universes = [
                u
                for u in universes
                if access.has(req_perm, universe_id=u.universe_id)
            ]
            if not universes:
                coordinator.record_admin_audit(
                    actor_id,
                    "permission_denied",
                    target_type="callback",
                    target_id="mupc",
                    details={"required": req_perm, "universe_id": None},
                )
                await answer_callback_safe(
                    query,
                    f"⛔ Permission denied ({req_perm}).",
                    show_alert=True,
                )
                return
        await answer_callback_safe(query, "Starting batch image upload...")
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="⏳ <b>Syncing character images to media channel...</b>\nPlease wait.",
        )
        # Read the characters after the progress message so any artwork update
        # saved in the meantime is included in this batch.
        entries = [
            c
            for u in universes
            for c in coordinator.db.list_characters(universe_id=u.universe_id)
        ]
        def _load_entry(cid: str) -> Any | None:
            try:
                return coordinator.db.get_character_entry(cid)
            except DatabaseError as exc:
                if exc.code is DatabaseErrorCode.CHARACTER_NOT_FOUND:
                    # The character disappeared after the batch list was read;
                    # a missing character is a superseded upload, not a retry.
                    return None
                raise

        pipeline = MediaPipeline(coordinator.store)
        res = await pipeline.sync_universe_media(
            coordinator.bot,
            entries,
            channel_id=coordinator.config.media_channel_id,
            bot_username=coordinator.config.bot_username,
            force=force,
            only_failed=only_failed,
            delay_seconds=0.05,
            entry_loader=_load_entry,
        )
        preflight_failed = bool(getattr(res, "preflight_failed", False))
        # "missing source URL" is fixed by adding artwork, not by retrying an
        # upload, so it is excluded from the retryable count. A preflight
        # failure attempted no character at all.
        retryable_failed = (
            0 if preflight_failed else max(0, res.failed - res.error_counts.get("missing source URL", 0))
        )
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="media_sync",
                target_type="media",
                target_id=scope_id or "all",
                details={
                    "universe_id": scope_id or "all",
                    "scope": "universe" if scope_id else "global",
                    "selected": res.total,
                    "scanned": 0 if preflight_failed else res.total,
                    "uploaded": res.uploaded,
                    "skipped": res.skipped,
                    "failed": res.failed,
                    "retryable_failed": retryable_failed,
                    "preflight_failed": preflight_failed,
                    "error_counts": res.error_counts,
                },
            )
        lines = [
            "⚠️ <b>Media Sync Failed</b>" if preflight_failed else "✅ <b>Media Sync Complete</b>",
            "",
            (
                f"Selected: <b>{res.total}</b>"
                if preflight_failed
                else f"Total scanned: <b>{res.total}</b>"
            ),
            f"Uploaded: <b>{res.uploaded}</b>",
            f"Skipped (cached): <b>{res.skipped}</b>",
            f"Failed: <b>{res.failed}</b>",
        ]
        if res.artwork_changed:
            lines.append(
                f"Artwork changed during sync: <b>{res.artwork_changed}</b> "
                "(run Upload Missing again)"
            )
        if res.unrecorded:
            lines.append(
                f"Unrecorded failures: <b>{res.unrecorded}</b> "
                "(run Upload Missing again; Retry Failed cannot see them)"
            )
        if preflight_failed:
            lines.append(
                "The media channel could not be accessed, so no character was uploaded."
            )
        if res.deleted_duplicates:
            lines.append(f"Duplicates removed: <b>{res.deleted_duplicates}</b>")
        if res.error_counts:
            lines.append("")
            lines.append("<b>Failure Reasons:</b>")
            for err_msg, cnt in sorted(res.error_counts.items(), key=lambda x: -x[1])[:5]:
                lines.append(f"• <code>{esc(err_msg)}</code> ({cnt})")
        kb_rows = []
        missing_action = res.artwork_changed + res.unrecorded
        if missing_action:
            kb_rows.append(
                [
                    _btn(
                        f"⬆️ Upload Missing ({missing_action})",
                        "adm:mup" + (f":{scope_id}" if scope_id else ""),
                        style=STYLE_PRIMARY,
                    )
                ]
            )
        if retryable_failed > 0 or preflight_failed:
            repeat_action, repeat_label = {
                "0": ("adm:mup", "⬆️ Upload Missing"),
                "1": ("adm:msync", "🔄 Sync Images"),
                "2": ("adm:mretry", "🔁 Retry Failed"),
            }.get(mode_code, ("adm:mup", "⬆️ Upload Missing"))
            if preflight_failed:
                # No per-character failure was recorded, so only_failed retry
                # would skip everything. Repeat the same confirmed operation and
                # scope rather than widening it to all missing images.
                retry_data = repeat_action + (f":{scope_id}" if scope_id else "")
                retry_label = f"{repeat_label}"
            else:
                retry_data = "adm:mretry" + (f":{scope_id}" if scope_id else "")
                retry_label = f"🔁 Retry Failed ({retryable_failed})"
            kb_rows.append([_btn(retry_label, retry_data, style=STYLE_PRIMARY)])
        kb_rows.append([_btn("« Back to Media", "adm:media")])
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=clamp_text("\n".join(lines)),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
        )
        return

    if action == "mstat":
        universes = coordinator.db.list_universes(active_only=False)
        lines = ["📊 <b>Media Status Report</b>", ""]
        for u in universes:
            chars = coordinator.db.list_characters(universe_id=u.universe_id)
            u_stats = (
                coordinator.store.get_media_stats(u.universe_id)
                if coordinator.store
                else {}
            )
            verified = sum(1 for c in chars if c.image.status is ImageValidationStatus.VERIFIED)
            lines.append(
                f"• <b>{esc(u.name)}</b>: {len(chars)} chars | "
                f"Cached: <b>{u_stats.get('uploaded', 0)}</b> | "
                f"Failed: <b>{u_stats.get('failed', 0)}</b> | "
                f"Verified: <b>{verified}</b>"
            )
        if not universes:
            lines.append("No universes found.")
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=clamp_text("\n".join(lines)),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Media", "adm:media")]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "mrev":
        page = int(args[0]) if args and args[0].isdigit() else 0
        chars = [
            c
            for u in coordinator.db.list_universes(active_only=False)
            for c in coordinator.db.list_characters(universe_id=u.universe_id)
        ]
        per_page = 6
        total_pages = max(1, (len(chars) + per_page - 1) // per_page)
        safe_page = max(0, min(page, total_pages - 1))
        chunk = chars[safe_page * per_page : (safe_page + 1) * per_page]
        lines = [f"👀 <b>Review Character Images</b> ({len(chars)})", ""]
        rows: list[list[InlineKeyboardButton]] = []
        for ch in chunk:
            cached = bool(coordinator.media_resolver.resolve_media_ref(ch))
            badge = "✅" if cached else "⚠️"
            lines.append(f"{badge} <b>{esc(ch.name)}</b> — {esc(ch.image.status.value)}")
            rows.append(
                [
                    _btn(f"👁 Preview {ch.name[:14]}", f"adm:mprev:{ch.character_id}"),
                    _btn("🔁 Replace", f"adm:mrep:{ch.character_id}"),
                ]
            )
        nav: list[InlineKeyboardButton] = []
        if safe_page > 0:
            nav.append(_btn("‹", f"adm:mrev:{safe_page - 1}"))
        nav.append(_btn(f"{safe_page + 1}/{total_pages}", "adm:media"))
        if safe_page + 1 < total_pages:
            nav.append(_btn("›", f"adm:mrev:{safe_page + 1}"))
        rows.append(nav)
        rows.append([_btn("« Back to Media", "adm:media")])
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=clamp_text("\n".join(lines)),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await answer_callback_safe(query)
        return

    if action == "mprev" and args:
        cid = ":".join(args)
        entry = coordinator.db.get_character_entry(cid)
        photo = await coordinator.media_resolver.resolve_card_photo_async(
            coordinator.bot,
            entry,
            channel_id=coordinator.config.media_channel_id,
            bot_username=coordinator.config.bot_username,
        )
        caption = clamp_text(
            "\n".join(
                [
                    f"🖼️ <b>{esc(entry.name)}</b> (<code>{esc(entry.character_id)}</code>)",
                    f"Rarity: <b>{esc(entry.rarity)}</b> | Status: <code>{esc(entry.image.status.value)}</code>",
                ]
            )
        )
        await send_photo_or_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            photo=photo,
            caption=caption,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [_btn("🔁 Replace Image", f"adm:mrep:{cid}")],
                    [_btn("« Back to Review", "adm:mrev:0")],
                ]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "mrep" and args:
        cid = ":".join(args)
        entry = coordinator.db.get_character_entry(cid)
        coordinator.set_admin_input_state(actor_id, "replace_image", cid)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=(
                f"🔁 <b>Replace Image for {esc(entry.name)}</b>\n\n"
                "Send a new Telegram photo or paste a public <code>https://</code> image URL."
            ),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("✖ Cancel", "adm:mrepc", style=STYLE_DANGER)]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "mrepc":
        coordinator.clear_admin_input_state(actor_id)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="✖ Media input cancelled.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Media", "adm:media")]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "setartc":
        pending = getattr(coordinator, "_pending_setart", {})
        cur = pending.get(actor_id)
        if args and cur and cur.get("pick_id") != args[0]:
            await answer_callback_safe(query, "This picker has been superseded.", show_alert=True)
            return
        pending.pop(actor_id, None)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="✖ Artwork replacement selection cancelled.",
        )
        await answer_callback_safe(query)
        return

    if action == "setartp" and args:
        from app.telegram.media import replace_character_artwork

        pending = getattr(coordinator, "_pending_setart", {})
        cur = pending.get(actor_id)
        if not cur:
            await answer_callback_safe(query, "Selection expired. Please run /setart again.", show_alert=True)
            return
        if cur.get("chat_id") and str(cur["chat_id"]) != chat_id:
            await answer_callback_safe(query, "Please use the picker in the chat where /setart was run.", show_alert=True)
            return
        if cur.get("pick_id") and len(args) >= 2:
            if args[0] != cur["pick_id"]:
                await answer_callback_safe(query, "This picker has been superseded. Use the latest picker.", show_alert=True)
                return
            cands = cur.get("candidates") or []
            if args[1].isdigit() and cands:
                idx = int(args[1])
                if idx < 0 or idx >= len(cands):
                    await answer_callback_safe(query, "Invalid selection.", show_alert=True)
                    return
                cid = str(cands[idx])
            else:
                cid = ":".join(args[1:])
        else:
            cid = ":".join(args)

        entry = coordinator.db.get_character_entry(cid)
        if not access.can_access_universe(entry.universe_id):
            await answer_callback_safe(query, "⛔ Universe scope denied.", show_alert=True)
            return
        res = await replace_character_artwork(
            coordinator,
            entry,
            actor_id=actor_id,
            url_or_file_id=str(cur.get("url_or_file_id") or ""),
            telegram_file_id=str(cur.get("telegram_file_id") or ""),
            telegram_file_unique_id=str(cur.get("telegram_file_unique_id") or ""),
        )
        if res.ok:
            pending.pop(actor_id, None)
            coordinator.record_admin_audit(actor_id, "char_art_set", target_type="character", target_id=cid)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=res.message,
        )
        await answer_callback_safe(query)
        return

    if action == "wvid":
        current = coordinator.get_welcome_video_file_id()
        masked = f"<code>{esc(current[:18])}...</code>" if len(current) > 18 else (f"<code>{esc(current)}</code>" if current else "<i>Not set</i>")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [_btn("📹 Set / Update Video", "adm:wvidset", style=STYLE_PRIMARY)],
                [_btn("🗑️ Clear Video", "adm:wvidclr", style=STYLE_DANGER)],
                [_btn("« Back to Admin", "adm:dash", style=STYLE_PRIMARY)],
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"🎬 <b>Welcome Video Settings</b>\n\nCurrent <code>file_id</code>: {masked}\n\nSent via <code>send_video</code> (audio preserved).",
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "wvidset":
        coordinator.set_admin_input_state(actor_id, "welcome_video", "")
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="🎬 Send the welcome video file now (audio preserved) or paste a Telegram video <code>file_id</code>.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("✖ Cancel", "adm:wvidc", style=STYLE_DANGER)]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "wvidc":
        coordinator.clear_admin_input_state(actor_id)
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="✖ Welcome video input cancelled.",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[_btn("« Back to Welcome Video", "adm:wvid", style=STYLE_PRIMARY)]]
            ),
        )
        await answer_callback_safe(query)
        return

    if action == "wvidclr":
        coordinator.set_welcome_video_file_id("")
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="clear_welcome_video",
                target_type="setting",
                target_id="welcome_video_file_id",
                details={},
            )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text="🗑️ Welcome video cleared.",
            reply_markup=_back_kb(),
        )
        await answer_callback_safe(query, "Welcome video cleared.")
        return

    # ------------------------------------------------------------------
    # Maintenance Mode
    # ------------------------------------------------------------------
    if action == "maint":
        currently_on = coordinator.is_maintenance_mode()
        verb = "Disable" if currently_on else "Enable"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn(f"Confirm {verb}", "adm:mconf", style=STYLE_DANGER if not currently_on else STYLE_SUCCESS),
                    _btn("Cancel", "adm:dash"),
                ]
            ]
        )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"🔧 <b>Maintenance Mode</b>\n\nCurrent state: <b>{'ON' if currently_on else 'OFF'}</b>\n\n{verb} maintenance mode?",
            reply_markup=kb,
        )
        await answer_callback_safe(query)
        return

    if action == "mconf":
        new_state = not coordinator.is_maintenance_mode()
        coordinator.set_maintenance_mode(new_state)
        if coordinator.store:
            coordinator.store.record_admin_action(
                actor_id=actor_id,
                action="set_maintenance_mode",
                target_type="setting",
                target_id="maintenance_mode",
                details={"enabled": new_state},
            )
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=chat_id,
            message_id=msg_id,
            text=f"🔧 Maintenance mode is now <b>{'ON' if new_state else 'OFF'}</b>.",
            reply_markup=_back_kb(),
        )
        await answer_callback_safe(query, f"Maintenance {'enabled' if new_state else 'disabled'}.")
        return

    await answer_callback_safe(query)


def build_admin_router() -> Router:
    from app.telegram.handlers.admin_quick import register_quick_commands

    r = Router(name="kayi_arena_admin")
    r.message.register(cmd_admin, Command("admin"))
    register_quick_commands(r)
    r.message.register(
        handle_admin_input,
        (F.text & ~F.text.startswith("/")) | F.photo | F.video,
    )
    r.callback_query.register(handle_admin_callback, F.data.startswith("adm:"))
    return r
