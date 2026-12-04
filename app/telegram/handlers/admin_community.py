"""Stage 5: Community Management & Support Center UI handlers."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram.types import CallbackQuery, Message

from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.permissions import EffectiveAccess, parse_iso_datetime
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


def get_active_user_restriction(
    coordinator: ArenaTelegramCoordinator, user_id: str | int
) -> tuple[str, str]:
    """Return (restriction_type, reason) if active and unexpired, else ('none', '')."""
    if coordinator.store is None:
        return "none", ""
    mod = coordinator.store.get_user_moderation(user_id)
    rtype = str(mod.get("restriction_type") or "none")
    if rtype == "none":
        return "none", ""
    until = parse_iso_datetime(mod.get("restricted_until"))
    if until is not None and datetime.now(timezone.utc) >= until:
        coordinator.store.save_user_moderation(user_id, restriction_type="none", restricted_until=None)
        return "none", ""
    return rtype, str(mod.get("reason") or "")


def create_support_ticket(
    coordinator: ArenaTelegramCoordinator,
    *,
    user_id: str | int,
    category: str,
    subject: str,
    body: str,
    priority: str = "normal",
) -> dict[str, Any]:
    """Create a player support ticket with basic per-user open-ticket rate limiting."""
    if coordinator.store is None:
        raise RuntimeError("Persistent store unavailable")
    open_tickets = coordinator.store.list_support_tickets(user_id=str(user_id), status="open", limit=10)
    if len(open_tickets) >= 5:
        raise ValueError("Too many open support tickets (max 5). Please wait for a reply.")
    now = datetime.now(timezone.utc).isoformat()
    tid = f"TKT-{uuid.uuid4().hex[:6].upper()}"
    ticket = {
        "ticket_id": tid,
        "user_id": str(user_id),
        "category": category,
        "priority": priority,
        "status": "open",
        "subject": subject[:120],
        "messages": [{"sender": "user", "text": body[:1000], "at": now}],
        "staff_notes": [],
        "assigned_to": None,
        "created_at": now,
        "updated_at": now,
    }
    coordinator.store.save_support_ticket(ticket)
    return ticket


from app.telegram.identity import esc_html as _esc_id, format_user_identity, resolve_user_display_name


def render_users_directory(
    coordinator: ArenaTelegramCoordinator, *, search: str = ""
) -> RichDocument:
    users = coordinator.store.list_known_users(limit=20, search=search) if coordinator.store else []
    rows = tuple(
        (
            format_user_identity(
                u["user_id"],
                coordinator=coordinator,
                historical_name=u.get("display_name"),
                show_id=True,
            ),
            f"@{_esc_id(u['username'])}" if u.get("username") else "—",
        )
        for u in users[:10]
    )
    buttons: list[tuple[RichButton, ...]] = [
        (RichButton("🔍 Search Users", callback_data="adm:comm:usearch", style=STYLE_PRIMARY),)
    ]
    for u in users[:8]:
        buttons.append(
            (RichButton(f"👤 {u['display_name']} ({u['user_id']})", callback_data=f"adm:comm:uview:{u['user_id']}"),)
        )
    return RichDocument(
        title="👤 User Management",
        subtitle=f"{len(users)} player(s) shown" + (f" · Search: {search}" if search else ""),
        blocks=(RichTable(headers=("Player", "Username"), rows=rows, raw_html=True) if rows else RichParagraph("No players found."),),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def _render_user_detail(
    coordinator: ArenaTelegramCoordinator, user_id: str, access: EffectiveAccess
) -> RichDocument:
    from app.telegram.handlers.owner_stats import (
        format_stats_summary_line,
        get_displayed_and_genuine_stats,
        is_strict_owner,
    )

    mod = coordinator.store.get_user_moderation(user_id) if coordinator.store else {}
    rtype, reason = get_active_user_restriction(coordinator, user_id)
    stats, _genuine = get_displayed_and_genuine_stats(coordinator, user_id)
    hist = coordinator.store.list_match_history(player_id=user_id, limit=5) if coordinator.store else []
    warnings = mod.get("warnings", [])
    uname = resolve_user_display_name(user_id, coordinator=coordinator)

    rows = [
        ("Player", format_user_identity(user_id, coordinator=coordinator, show_id=True)),
        ("Matches", _esc_id(str(len(hist)) + ("+" if len(hist) == 5 else ""))),
        ("Warnings", _esc_id(str(len(warnings)))),
        ("Restriction", _esc_id(f"{rtype}" + (f" ({reason})" if reason else ""))),
        ("Record", _esc_id(format_stats_summary_line(stats))),
    ]

    buttons: list[tuple[RichButton, ...]] = []
    if access.has("community.users.edit"):
        buttons.append(
            (
                RichButton("⚠️ Warn", callback_data=f"adm:comm:uwarn:{user_id}"),
                RichButton("📝 Staff Note", callback_data=f"adm:comm:unote:{user_id}"),
            )
        )
        buttons.append(
            (
                RichButton("🚫 Ranked Ban 7d", callback_data=f"adm:comm:urest:{user_id}:ranked_only:7"),
                RichButton("⛔ Bot Ban", callback_data=f"adm:comm:urest:{user_id}:bot_access:0", style=STYLE_DANGER),
                RichButton("✅ Clear", callback_data=f"adm:comm:urest:{user_id}:none:0", style=STYLE_SUCCESS),
            )
        )
    if access.has("community.stats.edit"):
        buttons.append(
            (RichButton("📊 Edit Statistics", callback_data=f"adm:comm:ustats:{user_id}", style=STYLE_PRIMARY),)
        )
    return RichDocument(
        title=f"👤 {uname}",
        blocks=(
            RichTable(headers=("Field", "Value"), rows=tuple(rows), raw_html=True),
            RichExpandableQuote(mod.get("staff_note") or "No private staff notes.", label="Private Staff Note"),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Users", callback_data="adm:comm:users", style=STYLE_PRIMARY),),),
    )


def render_groups_directory(
    coordinator: ArenaTelegramCoordinator, *, search: str = ""
) -> RichDocument:
    groups = coordinator.store.list_known_groups(limit=20, search=search) if coordinator.store else []
    rows = tuple((g["title"], f"{g['chat_type']} · {g['chat_id']}") for g in groups[:10])
    buttons: list[tuple[RichButton, ...]] = [
        (RichButton("🔍 Search Groups", callback_data="adm:comm:gsearch", style=STYLE_PRIMARY),)
    ]
    for g in groups[:8]:
        buttons.append(
            (RichButton(f"👥 {g['title'][:22]}", callback_data=f"adm:comm:gview:{g['chat_id']}"),)
        )
    return RichDocument(
        title="👥 Group Management",
        subtitle=f"{len(groups)} group(s) shown",
        blocks=(RichTable(headers=("Group", "Info"), rows=rows) if rows else RichParagraph("No known groups."),),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def _render_group_detail(
    coordinator: ArenaTelegramCoordinator, chat_id_target: str, access: EffectiveAccess
) -> RichDocument:
    gs = coordinator.store.get_group_settings(chat_id_target) if coordinator.store else {}
    buttons: list[tuple[RichButton, ...]] = []
    if access.has("community.groups.edit"):
        buttons.append(
            (
                RichButton(
                    f"🏆 Ranked: {'ON' if gs.get('ranked_enabled', True) else 'OFF'}",
                    callback_data=f"adm:comm:gtog:{chat_id_target}:ranked_enabled",
                    style=STYLE_SUCCESS if gs.get("ranked_enabled", True) else None,
                ),
                RichButton(
                    f"🤝 Friendly: {'ON' if gs.get('friendly_enabled', True) else 'OFF'}",
                    callback_data=f"adm:comm:gtog:{chat_id_target}:friendly_enabled",
                    style=STYLE_SUCCESS if gs.get("friendly_enabled", True) else None,
                ),
            )
        )
        buttons.append(
            (
                RichButton(
                    "🔓 Unrestrict" if gs.get("is_restricted") else "🚫 Restrict Group",
                    callback_data=f"adm:comm:gtog:{chat_id_target}:is_restricted",
                    style=STYLE_SUCCESS if gs.get("is_restricted") else STYLE_DANGER,
                ),
                RichButton("🚪 Leave Group", callback_data=f"adm:comm:gleave:{chat_id_target}", style=STYLE_DANGER),
            )
        )
    return RichDocument(
        title=f"👥 Group · {chat_id_target}",
        blocks=(
            RichTable(
                headers=("Setting", "Value"),
                rows=(
                    ("Ranked", "ON" if gs.get("ranked_enabled", True) else "OFF"),
                    ("Friendly", "ON" if gs.get("friendly_enabled", True) else "OFF"),
                    ("Restricted", "Yes" if gs.get("is_restricted") else "No"),
                ),
            ),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Groups", callback_data="adm:comm:groups", style=STYLE_PRIMARY),),),
    )


def render_support_center(
    coordinator: ArenaTelegramCoordinator, *, status: str = "open"
) -> RichDocument:
    tickets = coordinator.store.list_support_tickets(status=status, limit=12) if coordinator.store else []
    rows = tuple((t["ticket_id"], f"[{t['category']}] {t['subject'][:28]} ({t['status']})") for t in tickets)
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("Open", callback_data="adm:comm:support:open", style=STYLE_SUCCESS if status == "open" else None),
            RichButton("Resolved", callback_data="adm:comm:support:resolved", style=STYLE_SUCCESS if status == "resolved" else None),
            RichButton("All", callback_data="adm:comm:support:all", style=STYLE_SUCCESS if status == "all" else None),
        )
    ]
    for t in tickets[:8]:
        buttons.append(
            (RichButton(f"🎫 {t['ticket_id']} · {t['subject'][:18]}", callback_data=f"adm:comm:tview:{t['ticket_id']}"),)
        )
    return RichDocument(
        title="🎫 Support Center",
        subtitle=f"Showing {status} tickets ({len(tickets)})",
        blocks=(RichTable(headers=("Ticket", "Summary"), rows=rows) if rows else RichParagraph("No tickets."),),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def _render_ticket_detail(
    coordinator: ArenaTelegramCoordinator, ticket_id: str, access: EffectiveAccess
) -> RichDocument | None:
    t = coordinator.store.get_support_ticket(ticket_id) if coordinator.store else None
    if t is None:
        return None
    msgs_txt = "\n".join(f"[{m['sender']}] {m['text']}" for m in t.get("messages", []))
    notes_txt = "\n".join(f"• {n['text']}" for n in t.get("staff_notes", []))
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("💬 Reply (Support)", callback_data=f"adm:comm:treply:{ticket_id}", style=STYLE_PRIMARY),
            RichButton("📝 Private Note", callback_data=f"adm:comm:tnote:{ticket_id}"),
        ),
        (
            RichButton(
                "♻️ Reopen" if t["status"] == "resolved" else "✅ Resolve",
                callback_data=f"adm:comm:tstat:{ticket_id}:{'open' if t['status'] == 'resolved' else 'resolved'}",
                style=STYLE_SUCCESS if t["status"] != "resolved" else None,
            ),
        ),
    ]
    return RichDocument(
        title=f"🎫 {t['ticket_id']} · {t['subject']}",
        subtitle=f"User {t['user_id']} · {t['category']} · {t['status']}",
        blocks=(
            RichParagraph(
                f"Requester: {format_user_identity(t['user_id'], coordinator=coordinator, show_id=True)}",
                raw_html=True,
            ),
            RichExpandableQuote(msgs_txt or "No messages.", label="Conversation"),
            RichExpandableQuote(notes_txt or "No private notes.", label="Staff Notes"),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Support", callback_data="adm:comm:support:open", style=STYLE_PRIMARY),),),
    )


async def handle_community_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    if not mode.startswith("comm_"):
        return False
    uid = str(message.from_user.id)
    text = (message.text or "").strip()
    if not text:
        return True
    sub = mode[5:]

    if sub == "usearch":
        if not access.has("community.users.view"):
            coordinator.clear_admin_input_state(uid)
            return True
        coordinator.clear_admin_input_state(uid)
        doc = render_users_directory(coordinator, search=text)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    if sub == "gsearch":
        if not access.has("community.groups.view"):
            coordinator.clear_admin_input_state(uid)
            return True
        coordinator.clear_admin_input_state(uid)
        doc = render_groups_directory(coordinator, search=text)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    if sub in {"uwarn", "unote"} and target_id:
        if not access.has("community.users.edit"):
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
            return True
        if coordinator.store:
            cur = coordinator.store.get_user_moderation(target_id)
            if sub == "uwarn":
                warns = list(cur.get("warnings", []))
                warns.append({"reason": text[:240], "by": uid, "at": datetime.now(timezone.utc).isoformat()})
                coordinator.store.save_user_moderation(target_id, warnings=warns, updated_by=uid)
                await send_message_safe(
                    coordinator.bot,
                    chat_id=target_id,
                    text=f"⚠️ <b>Moderation Warning</b>\n\n{esc(text[:240])}",
                )
                coordinator.record_admin_audit(uid, "user_warned", target_type="user", target_id=target_id)
            else:
                coordinator.store.save_user_moderation(target_id, staff_note=text[:500], updated_by=uid)
                coordinator.record_admin_audit(uid, "user_staff_note", target_type="user", target_id=target_id)
        coordinator.clear_admin_input_state(uid)
        doc = _render_user_detail(coordinator, target_id, access)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    if sub in {"treply", "tnote"} and target_id:
        if not access.has("community.support.view"):
            coordinator.clear_admin_input_state(uid)
            return True
        t = coordinator.store.get_support_ticket(target_id) if coordinator.store else None
        if t is not None and coordinator.store:
            now = datetime.now(timezone.utc).isoformat()
            if sub == "treply":
                msgs = list(t.get("messages", []))
                msgs.append({"sender": "support", "text": text[:1000], "at": now})
                t["messages"] = msgs
                t["assigned_to"] = uid
                coordinator.store.save_support_ticket(t)
                await send_message_safe(
                    coordinator.bot,
                    chat_id=t["user_id"],
                    text=f"💬 <b>Kayi Arena Support ({esc(t['ticket_id'])})</b>\n\n{esc(text[:1000])}",
                )
                coordinator.record_admin_audit(uid, "support_ticket_replied", target_type="ticket", target_id=target_id)
            else:
                notes = list(t.get("staff_notes", []))
                notes.append({"by": uid, "text": text[:500], "at": now})
                t["staff_notes"] = notes
                coordinator.store.save_support_ticket(t)
        coordinator.clear_admin_input_state(uid)
        doc = _render_ticket_detail(coordinator, target_id, access)
        if doc:
            await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    if sub.startswith("ustats_") and target_id:
        from app.telegram.handlers.owner_stats import (
            apply_owner_stats_mutation,
            is_strict_owner,
            parse_non_negative_int,
            parse_signed_int,
            render_user_stats_screen,
        )

        if not access.has("community.stats.edit"):
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied (<code>community.stats.edit</code>).")
            return True

        field = sub[len("ustats_") :]
        if field in {"wins", "losses", "draws"}:
            is_signed = text.startswith("+") or text.startswith("-")
            val = parse_signed_int(text) if is_signed else parse_non_negative_int(text)
            if val is None:
                await send_message_safe(
                    coordinator.bot,
                    chat_id=message.chat.id,
                    text="⚠️ Please send a valid non-negative integer (e.g. <code>25</code>) or signed adjustment (e.g. <code>+5</code> or <code>-3</code>).",
                )
                return True
            try:
                apply_owner_stats_mutation(
                    coordinator,
                    actor_id=uid,
                    target_id=target_id,
                    mode="add" if is_signed else "set",
                    reason=f"ui_edit_{field}",
                    **{field: val},
                )
            except ValueError as exc:
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=f"⚠️ {esc(str(exc))}")
                return True
        elif field == "all":
            parts = text.split()
            if len(parts) != 3:
                await send_message_safe(
                    coordinator.bot,
                    chat_id=message.chat.id,
                    text="⚠️ Send exactly three non-negative integers: <code>&lt;wins&gt; &lt;losses&gt; &lt;draws&gt;</code> (e.g. <code>20 5 2</code>).",
                )
                return True
            vals = [parse_non_negative_int(p) for p in parts]
            if any(v is None for v in vals):
                await send_message_safe(
                    coordinator.bot,
                    chat_id=message.chat.id,
                    text="⚠️ Wins, losses, and draws must all be non-negative integers.",
                )
                return True
            apply_owner_stats_mutation(
                coordinator,
                actor_id=uid,
                target_id=target_id,
                mode="set",
                wins=vals[0],
                losses=vals[1],
                draws=vals[2],
                reason="ui_edit_all",
            )
        else:
            coordinator.clear_admin_input_state(uid)
            return False

        coordinator.clear_admin_input_state(uid)
        doc = render_user_stats_screen(coordinator, target_id)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    return False


async def handle_community_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    if action != "comm":
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id
    sub = args[0] if args else "users"

    if sub == "users":
        if not access.has("community.users.view"):
            await answer_callback_safe(query, "⛔ Permission denied (community.users.view).", show_alert=True)
            return True
        doc = render_users_directory(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "usearch":
        if not access.has("community.users.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        coordinator.set_admin_input_state(actor_id, "comm_usearch", "")
        await send_message_safe(coordinator.bot, chat_id=chat_id, text="Send player name, username, or ID to search:")
        await answer_callback_safe(query)
        return True

    if sub == "uview" and len(args) >= 2:
        if not access.has("community.users.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        doc = _render_user_detail(coordinator, args[1], access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub in {"ustats", "ustats_edit", "ustats_reset", "ustats_resetc", "ustats_rest", "ustats_restc"} and len(args) >= 2:
        from app.telegram.handlers.owner_stats import (
            apply_owner_stats_mutation,
            is_strict_owner,
            render_user_stats_confirm,
            render_user_stats_screen,
        )

        if not access.has("community.stats.edit"):
            await answer_callback_safe(query, "⛔ Permission denied (community.stats.edit).", show_alert=True)
            return True
        target_uid = args[1]

        if sub == "ustats":
            pending = coordinator.get_admin_input_state(actor_id)
            if pending is not None and pending[0].startswith("comm_ustats_"):
                coordinator.clear_admin_input_state(actor_id)
            doc = render_user_stats_screen(coordinator, target_uid)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "ustats_edit" and len(args) >= 3:
            field = args[2]
            if field not in {"wins", "losses", "draws", "all"}:
                await answer_callback_safe(query, "Invalid field.", show_alert=True)
                return True
            coordinator.set_admin_input_state(actor_id, f"comm_ustats_{field}", target_uid)
            prompts = {
                "wins": "Send the new non-negative integer for <b>Victories</b> (or <code>+N</code> / <code>-N</code> to adjust):",
                "losses": "Send the new non-negative integer for <b>Defeats</b> (or <code>+N</code> / <code>-N</code> to adjust):",
                "draws": "Send the new non-negative integer for <b>Draws</b> (or <code>+N</code> / <code>-N</code> to adjust):",
                "all": "Send three non-negative integers: <code>&lt;wins&gt; &lt;losses&gt; &lt;draws&gt;</code> (e.g. <code>20 5 2</code>):",
            }
            await send_message_safe(coordinator.bot, chat_id=chat_id, text=prompts[field])
            await answer_callback_safe(query)
            return True

        if sub == "ustats_reset":
            coordinator.clear_admin_input_state(actor_id)
            doc = render_user_stats_confirm(coordinator, target_uid, confirm_mode="reset")
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "ustats_resetc":
            coordinator.clear_admin_input_state(actor_id)
            apply_owner_stats_mutation(coordinator, actor_id=actor_id, target_id=target_uid, mode="reset", reason="ui_reset")
            doc = render_user_stats_screen(coordinator, target_uid)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Statistics reset to 0.")
            return True

        if sub == "ustats_rest":
            coordinator.clear_admin_input_state(actor_id)
            doc = render_user_stats_confirm(coordinator, target_uid, confirm_mode="restore")
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "ustats_restc":
            coordinator.clear_admin_input_state(actor_id)
            apply_owner_stats_mutation(coordinator, actor_id=actor_id, target_id=target_uid, mode="restore", reason="ui_restore")
            doc = render_user_stats_screen(coordinator, target_uid)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Original statistics restored.")
            return True

    if sub in {"uwarn", "unote"} and len(args) >= 2:
        if not access.has("community.users.edit"):
            await answer_callback_safe(query, "⛔ Permission denied (community.users.edit).", show_alert=True)
            return True
        coordinator.set_admin_input_state(actor_id, f"comm_{sub}", args[1])
        await send_message_safe(
            coordinator.bot,
            chat_id=chat_id,
            text="Send warning reason:" if sub == "uwarn" else "Send private staff note:",
        )
        await answer_callback_safe(query)
        return True

    if sub == "urest" and len(args) >= 4:
        if not access.has("community.users.edit"):
            await answer_callback_safe(query, "⛔ Permission denied (community.users.edit).", show_alert=True)
            return True
        target_uid, rtype, days_raw = args[1], args[2], args[3]
        days = int(days_raw) if days_raw.isdigit() else 0
        until = (
            (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
            if days > 0 and rtype != "none"
            else None
        )
        if coordinator.store:
            coordinator.store.save_user_moderation(
                target_uid,
                restriction_type=rtype,
                restricted_until=until,
                reason="" if rtype == "none" else f"Restricted ({rtype})",
                updated_by=actor_id,
            )
        coordinator.record_admin_audit(
            actor_id, "user_restriction_updated", target_type="user", target_id=target_uid, details={"type": rtype, "days": days}
        )
        doc = _render_user_detail(coordinator, target_uid, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, f"Restriction: {rtype}")
        return True

    if sub == "groups":
        if not access.has("community.groups.view"):
            await answer_callback_safe(query, "⛔ Permission denied (community.groups.view).", show_alert=True)
            return True
        doc = render_groups_directory(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "gsearch":
        if not access.has("community.groups.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        coordinator.set_admin_input_state(actor_id, "comm_gsearch", "")
        await send_message_safe(coordinator.bot, chat_id=chat_id, text="Send group title or chat ID to search:")
        await answer_callback_safe(query)
        return True

    if sub == "gview" and len(args) >= 2:
        if not access.has("community.groups.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        doc = _render_group_detail(coordinator, args[1], access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "gtog" and len(args) >= 3:
        if not access.has("community.groups.edit"):
            await answer_callback_safe(query, "⛔ Permission denied (community.groups.edit).", show_alert=True)
            return True
        gid, fld = args[1], args[2]
        if coordinator.store and fld in {"ranked_enabled", "friendly_enabled", "is_restricted"}:
            cur = coordinator.store.get_group_settings(gid)
            coordinator.store.save_group_settings(gid, **{fld: not bool(cur.get(fld))}, updated_by=actor_id)
        coordinator.record_admin_audit(actor_id, "group_setting_toggled", target_type="group", target_id=gid, details={"field": fld})
        doc = _render_group_detail(coordinator, gid, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "gleave" and len(args) >= 2:
        if not access.has("community.groups.edit"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        gid = args[1]
        doc = RichDocument(
            title=f"🚪 Leave Group {gid}?",
            blocks=(RichParagraph("Confirm having the bot leave this group."),),
            top_buttons=(
                (
                    RichButton("Confirm Leave", callback_data=f"adm:comm:gleavec:{gid}", style=STYLE_DANGER),
                    RichButton("Cancel", callback_data=f"adm:comm:gview:{gid}", style=STYLE_PRIMARY),
                ),
            ),
        )
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "gleavec" and len(args) >= 2:
        if not access.has("community.groups.edit"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        gid = args[1]
        try:
            await coordinator.bot.leave_chat(chat_id=int(gid))
        except Exception:
            pass
        coordinator.record_admin_audit(actor_id, "group_left", target_type="group", target_id=gid)
        doc = render_groups_directory(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Left group.")
        return True

    if sub == "support":
        if not access.has("community.support.view"):
            await answer_callback_safe(query, "⛔ Permission denied (community.support.view).", show_alert=True)
            return True
        status_flt = args[1] if len(args) > 1 else "open"
        doc = render_support_center(coordinator, status=status_flt)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "tview" and len(args) >= 2:
        if not access.has("community.support.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        doc = _render_ticket_detail(coordinator, args[1], access)
        if doc is None:
            await answer_callback_safe(query, "Ticket not found.", show_alert=True)
            return True
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub in {"treply", "tnote"} and len(args) >= 2:
        if not access.has("community.support.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        coordinator.set_admin_input_state(actor_id, f"comm_{sub}", args[1])
        await send_message_safe(
            coordinator.bot,
            chat_id=chat_id,
            text="Send reply (sent anonymously as Kayi Arena Support):" if sub == "treply" else "Send private staff note:",
        )
        await answer_callback_safe(query)
        return True

    if sub == "tstat" and len(args) >= 3:
        if not access.has("community.support.view"):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        tid, new_st = args[1], args[2]
        t = coordinator.store.get_support_ticket(tid) if coordinator.store else None
        if t and coordinator.store:
            t["status"] = new_st
            coordinator.store.save_support_ticket(t)
        coordinator.record_admin_audit(actor_id, "support_ticket_status", target_type="ticket", target_id=tid, details={"status": new_st})
        doc = _render_ticket_detail(coordinator, tid, access)
        if doc:
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, f"Ticket {new_st}.")
        return True

    return True
