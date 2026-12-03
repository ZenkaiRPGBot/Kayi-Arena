"""Moderation and Staff/Role quick admin commands."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram.types import Message

from app.telegram.handlers.admin_community import get_active_user_restriction
from app.telegram.handlers.admin_quick_core import (
    ResolvedTarget,
    create_quick_confirmation,
    parse_duration_token,
    resolve_target_user,
    split_command_args,
)
from app.telegram.handlers.admin_quick_spec import refresh_staff_command_scopes
from app.telegram.identity import esc_html, format_user_identity
from app.telegram.permissions import (
    PERMISSION_CATEGORIES,
    PERMISSION_PRESETS,
    PERMISSION_REGISTRY,
    EffectiveAccess,
    RoleRecord,
    StaffRecord,
    resolve_effective_access,
    sanitize_role_permissions,
    utc_now_iso,
)
from app.telegram.safe_api import send_message_safe
from app.telegram.service import ArenaTelegramCoordinator


def _is_protected_owner(user_id: str | int, config: Any) -> bool:
    owner_id = getattr(config, "owner_id", 0) if config is not None else 0
    return bool(owner_id) and str(user_id) == str(owner_id)


def _is_group(message: Message) -> bool:
    return getattr(message.chat, "type", "private") in {"group", "supergroup"}


async def _private_or_allowed_group_gate(
    message: Message, coordinator: ArenaTelegramCoordinator, cmd: str
) -> bool:
    if _is_group(message) and not coordinator.is_admin_group_allowed(message.chat.id):
        await _reply_compact(
            coordinator,
            message.chat.id,
            f"🔒 Use <code>/{esc_html(cmd)}</code> in private chat or an owner-authorized admin group.",
        )
        return False
    return True


def _find_role_by_token(store: Any, token: str) -> RoleRecord | None:
    if store is None or not hasattr(store, "list_admin_roles"):
        return None
    q = token.strip().lower()
    roles = store.list_admin_roles(include_archived=False)
    for r in roles:
        if r.role_id.lower() == q or r.name.strip().lower() == q:
            return r
    return None


async def _reply_compact(coordinator: ArenaTelegramCoordinator, chat_id: int | str, text: str, **kwargs: Any) -> None:
    await send_message_safe(coordinator.bot, chat_id=chat_id, text=text, **kwargs)


# ---------------------------------------------------------------------------
# Moderation Commands
# ---------------------------------------------------------------------------


async def cmd_quick_restrict(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.edit"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.edit</code>).")
        return
    args = split_command_args(message.text)
    target, rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return

    if _is_protected_owner(target.user_id, coordinator.config):
        await _reply_compact(coordinator, message.chat.id, "🛡️ Cannot restrict the protected bot owner.")
        return

    # Optional duration token (defaults to 24h gameplay restriction)
    is_perm = False
    seconds: int | None = 86400
    dur_label = "24 hours"
    if rest:
        parsed = parse_duration_token(rest[0])
        if parsed is not None:
            is_perm, seconds, dur_label = parsed
            rest = rest[1:]
    reason = " ".join(rest).strip()[:240] or "Administrative restriction"
    actor_id = str(message.from_user.id)
    rtype = "bot_access" if is_perm else "ranked_only"

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.has("community.users.edit"):
            return "⛔ Permission revoked before execution."
        until = (
            (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
            if (not is_perm and seconds is not None)
            else None
        )
        if coordinator.store:
            coordinator.store.save_user_moderation(
                target.user_id,
                restriction_type=rtype,
                restricted_until=until,
                reason=reason,
                updated_by=actor_id,
            )
            coordinator.record_admin_audit(
                actor_id,
                "user_restricted",
                target_type="user",
                target_id=target.user_id,
                details={"type": rtype, "duration": dur_label, "reason": reason},
            )
        return (
            f"🚫 <b>User Restricted</b>\n"
            f"• Target: {target.html_identity(coordinator)}\n"
            f"• Type: <code>{esc_html(rtype)}</code> ({esc_html(dur_label)})\n"
            f"• Reason: {esc_html(reason)}"
        )

    if is_perm:
        _, markup = create_quick_confirmation(
            coordinator,
            actor_id=actor_id,
            action="restrict_permanent",
            summary_html=(
                f"⚠️ <b>Confirm Permanent Restriction</b>\n\n"
                f"• Target: {target.html_identity(coordinator)}\n"
                f"• Reason: {esc_html(reason)}"
            ),
            execute=_apply,
            confirm_label="⛔ Confirm Permanent Ban",
            danger=True,
        )
        await _reply_compact(
            coordinator,
            message.chat.id,
            (
                f"⚠️ <b>Confirm Permanent Restriction</b>\n\n"
                f"• Target: {target.html_identity(coordinator)}\n"
                f"• Reason: {esc_html(reason)}"
            ),
            reply_markup=markup,
        )
        return

    res_html = await _apply()
    await _reply_compact(coordinator, message.chat.id, res_html)


async def cmd_quick_unrestrict(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.edit"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.edit</code>).")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    actor_id = str(message.from_user.id)
    if coordinator.store:
        coordinator.store.save_user_moderation(
            target.user_id,
            restriction_type="none",
            restricted_until=None,
            reason="",
            updated_by=actor_id,
        )
        coordinator.record_admin_audit(actor_id, "user_unrestricted", target_type="user", target_id=target.user_id)
    await _reply_compact(
        coordinator,
        message.chat.id,
        f"✅ <b>Restriction Cleared</b>\n• Target: {target.html_identity(coordinator)}",
    )


async def cmd_quick_warn(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.edit"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.edit</code>).")
        return
    args = split_command_args(message.text)
    target, rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    reason = " ".join(rest).strip()[:240]
    if not reason:
        await _reply_compact(coordinator, message.chat.id, "❌ Usage: <code>/warn &lt;target&gt; &lt;reason&gt;</code>")
        return
    actor_id = str(message.from_user.id)
    total = 1
    if coordinator.store:
        cur = coordinator.store.get_user_moderation(target.user_id)
        warns = list(cur.get("warnings", []))
        warns.append({"reason": reason, "by": actor_id, "at": utc_now_iso()})
        total = len(warns)
        coordinator.store.save_user_moderation(target.user_id, warnings=warns, updated_by=actor_id)
        coordinator.record_admin_audit(
            actor_id, "user_warned", target_type="user", target_id=target.user_id, details={"reason": reason}
        )
    await send_message_safe(
        coordinator.bot,
        chat_id=target.user_id,
        text=f"⚠️ <b>Moderation Warning</b>\n\n{esc_html(reason)}",
    )
    await _reply_compact(
        coordinator,
        message.chat.id,
        f"⚠️ <b>Warning Issued</b> (#{total})\n• Target: {target.html_identity(coordinator)}\n• Reason: {esc_html(reason)}",
    )


async def cmd_quick_unwarn(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.edit"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.edit</code>).")
        return
    args = split_command_args(message.text)
    target, rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    if not coordinator.store:
        return
    cur = coordinator.store.get_user_moderation(target.user_id)
    warns = list(cur.get("warnings", []))
    if not warns:
        await _reply_compact(coordinator, message.chat.id, f"ℹ️ {target.html_identity(coordinator)} has no warnings.")
        return
    selector = rest[0].strip().lower() if rest else ""
    if selector == "all":
        removed_count = len(warns)
        warns = []
    elif selector.isdigit():
        idx = int(selector) - 1
        if idx < 0 or idx >= len(warns):
            await _reply_compact(coordinator, message.chat.id, f"❌ Invalid warning index (1–{len(warns)}).")
            return
        warns.pop(idx)
        removed_count = 1
    else:
        warns.pop()
        removed_count = 1
    actor_id = str(message.from_user.id)
    coordinator.store.save_user_moderation(target.user_id, warnings=warns, updated_by=actor_id)
    coordinator.record_admin_audit(
        actor_id, "user_unwarned", target_type="user", target_id=target.user_id, details={"removed": removed_count}
    )
    await _reply_compact(
        coordinator,
        message.chat.id,
        f"✅ Removed {removed_count} warning(s) for {target.html_identity(coordinator)}. Remaining: <b>{len(warns)}</b>.",
    )


async def cmd_quick_warnings(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.view"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.view</code>).")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    mod = coordinator.store.get_user_moderation(target.user_id) if coordinator.store else {}
    warns = mod.get("warnings", [])
    if not warns:
        await _reply_compact(coordinator, message.chat.id, f"ℹ️ {target.html_identity(coordinator)} has <b>0</b> warnings.")
        return
    lines = [f"⚠️ <b>Warnings</b> — {target.html_identity(coordinator)} ({len(warns)})", ""]
    for idx, w in enumerate(warns[-10:], start=max(1, len(warns) - 9)):
        by_ident = format_user_identity(w.get("by", ""), coordinator=coordinator, show_id=False)
        lines.append(f"{idx}. {esc_html(w.get('reason', ''))} <i>(by {by_ident})</i>")
    await _reply_compact(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_restrictions(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.view"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.view</code>).")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    rtype, reason = get_active_user_restriction(coordinator, target.user_id)
    mod = coordinator.store.get_user_moderation(target.user_id) if coordinator.store else {}
    until = mod.get("restricted_until") or ("Permanent" if rtype != "none" else "—")
    await _reply_compact(
        coordinator,
        message.chat.id,
        (
            f"🛡️ <b>Restrictions</b> — {target.html_identity(coordinator)}\n"
            f"• Active: <code>{esc_html(rtype)}</code>\n"
            f"• Until: <code>{esc_html(until)}</code>\n"
            f"• Reason: {esc_html(reason or '—')}"
        ),
    )


async def cmd_quick_userinfo(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.view"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.view</code>).")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    from app.telegram.handlers.owner_stats import format_stats_summary_line, get_displayed_and_genuine_stats

    mod = coordinator.store.get_user_moderation(target.user_id) if coordinator.store else {}
    rtype, reason = get_active_user_restriction(coordinator, target.user_id)
    warns = len(mod.get("warnings", []))
    stats, _genuine = get_displayed_and_genuine_stats(coordinator, target.user_id)
    lines = [
        f"👤 <b>User Info</b> — {target.html_identity(coordinator)}",
        f"• Username: {esc_html('@' + target.username) if target.username else '—'}",
        f"• Warnings: <b>{warns}</b>",
        f"• Restriction: <code>{esc_html(rtype)}</code>" + (f" ({esc_html(reason)})" if reason else ""),
        f"• Record: <b>{esc_html(format_stats_summary_line(stats))}</b>",
    ]
    await _reply_compact(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_id(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("community.users.view"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.view</code>).")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=False)
    if err:
        await _reply_compact(coordinator, message.chat.id, err)
        return
    if target is None:
        self_ident = format_user_identity(
            message.from_user.id, coordinator=coordinator, telegram_user=message.from_user, show_id=True
        )
        lines = [f"🆔 <b>Identity</b>", f"• You: {self_ident}"]
        if _is_group(message):
            lines.append(f"• Chat ID: <code>{message.chat.id}</code>")
        await _reply_compact(coordinator, message.chat.id, "\n".join(lines))
        return
    lines = [f"🆔 <b>Identity</b>", f"• User: {target.html_identity(coordinator)}"]
    if _is_group(message):
        lines.append(f"• Chat ID: <code>{message.chat.id}</code>")
    await _reply_compact(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_note(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "note"):
        return
    if not access.has("community.users.edit"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.edit</code>).")
        return
    args = split_command_args(message.text)
    target, rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    note_text = " ".join(rest).strip()[:500]
    if not note_text:
        await _reply_compact(coordinator, message.chat.id, "❌ Usage: <code>/note &lt;target&gt; &lt;text&gt;</code>")
        return
    actor_id = str(message.from_user.id)
    if coordinator.store:
        coordinator.store.save_user_moderation(target.user_id, staff_note=note_text, updated_by=actor_id)
        coordinator.record_admin_audit(actor_id, "user_staff_note", target_type="user", target_id=target.user_id)
    await _reply_compact(
        coordinator,
        message.chat.id,
        f"📝 <b>Staff Note Saved</b> for {target.html_identity(coordinator)}.",
    )


async def cmd_quick_notes(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "notes"):
        return
    if not access.has("community.users.view"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.view</code>).")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    mod = coordinator.store.get_user_moderation(target.user_id) if coordinator.store else {}
    note = (mod.get("staff_note") or "").strip() or "No private staff notes."
    payload = f"📝 <b>Staff Note</b> — {target.html_identity(coordinator)}\n\n{esc_html(note)}"
    if _is_group(message):
        sent = await send_message_safe(coordinator.bot, chat_id=message.from_user.id, text=payload)
        if sent is not None:
            await _reply_compact(coordinator, message.chat.id, "📝 Private staff note sent to your private chat.")
        else:
            await _reply_compact(coordinator, message.chat.id, "⚠️ Could not deliver private staff note to your private chat.")
    else:
        await _reply_compact(coordinator, message.chat.id, payload)


async def cmd_quick_notify(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "notify"):
        return
    if not access.has("community.users.edit"):
        await _reply_compact(coordinator, message.chat.id, "⛔ Permission denied (<code>community.users.edit</code>).")
        return
    args = split_command_args(message.text)
    target, rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    body = " ".join(rest).strip()[:1000]
    if not body:
        await _reply_compact(coordinator, message.chat.id, "❌ Usage: <code>/notify &lt;target&gt; &lt;message&gt;</code>")
        return
    sent = await send_message_safe(
        coordinator.bot,
        chat_id=target.user_id,
        text=f"📩 <b>Administrative Notice</b>\n\n{esc_html(body)}",
    )
    if sent is None:
        await _reply_compact(coordinator, message.chat.id, f"⚠️ Could not deliver DM to {target.html_identity(coordinator)}.")
        return
    coordinator.record_admin_audit(str(message.from_user.id), "user_notified", target_type="user", target_id=target.user_id)
    await _reply_compact(coordinator, message.chat.id, f"✅ Notice delivered to {target.html_identity(coordinator)}.")


# ---------------------------------------------------------------------------
# Staff & Role Commands (Owner-only)
# ---------------------------------------------------------------------------


async def _send_owner_staff_action(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    *,
    action_name: str,
    summary_html: str,
    execute,
    confirm_label: str = "✅ Confirm",
    danger: bool = True,
    always_confirm: bool = False,
) -> None:
    actor_id = str(message.from_user.id)
    in_group = _is_group(message)
    if in_group or always_confirm:
        _, markup = create_quick_confirmation(
            coordinator,
            actor_id=actor_id,
            action=action_name,
            summary_html=summary_html,
            execute=execute,
            confirm_label=confirm_label,
            danger=danger,
        )
        dest_chat = message.from_user.id if in_group else message.chat.id
        await send_message_safe(coordinator.bot, chat_id=dest_chat, text=summary_html, reply_markup=markup)
        if in_group:
            await _reply_compact(coordinator, message.chat.id, "🔒 Confirmation sent to your private chat.")
        return
    res = await execute()
    await _reply_compact(coordinator, message.chat.id, res)


async def cmd_quick_promote_or_setrole(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, cmd_name: str
) -> None:
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Only the protected bot owner can manage staff.")
        return
    args = split_command_args(message.text)
    target, rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    if _is_protected_owner(target.user_id, coordinator.config):
        await _reply_compact(coordinator, message.chat.id, "🛡️ The protected bot owner cannot be modified.")
        return
    role_tok = " ".join(rest).strip()
    if not role_tok:
        await _reply_compact(coordinator, message.chat.id, f"❌ Usage: <code>/{cmd_name} &lt;target&gt; &lt;role&gt;</code>")
        return
    role = _find_role_by_token(coordinator.store, role_tok)
    if role is None:
        await _reply_compact(coordinator, message.chat.id, f"❌ Role <code>{esc_html(role_tok)}</code> not found.")
        return
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.is_owner:
            return "⛔ Owner authorization required."
        coordinator.store.save_admin_staff(
            StaffRecord(
                user_id=int(target.user_id),
                display_name=target.display_name,
                username=target.username,
                role_id=role.role_id,
                status="active",
            )
        )
        coordinator.record_admin_audit(
            actor_id, f"staff_{cmd_name}", target_type="staff", target_id=target.user_id, details={"role": role.role_id}
        )
        await refresh_staff_command_scopes(coordinator.bot, coordinator.config, coordinator.store, user_id=int(target.user_id))
        return f"✅ {target.html_identity(coordinator)} assigned role <b>{esc_html(role.emoji)} {esc_html(role.name)}</b>."

    await _send_owner_staff_action(
        message,
        coordinator,
        action_name=f"staff_{cmd_name}",
        summary_html=(
            f"🛡️ <b>Confirm Staff Assignment</b>\n\n"
            f"• Target: {target.html_identity(coordinator)}\n"
            f"• Role: <b>{esc_html(role.emoji)} {esc_html(role.name)}</b>"
        ),
        execute=_apply,
        danger=False,
    )


async def cmd_quick_demote(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Only the protected bot owner can manage staff.")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    if _is_protected_owner(target.user_id, coordinator.config):
        await _reply_compact(coordinator, message.chat.id, "🛡️ The protected bot owner cannot be demoted.")
        return
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.is_owner:
            return "⛔ Owner authorization required."
        if coordinator.store:
            coordinator.store.delete_admin_staff(int(target.user_id))
            coordinator.record_admin_audit(actor_id, "staff_demoted", target_type="staff", target_id=target.user_id)
        await refresh_staff_command_scopes(coordinator.bot, coordinator.config, coordinator.store, user_id=int(target.user_id))
        return f"🗑️ Removed administrative access from {target.html_identity(coordinator)}."

    await _send_owner_staff_action(
        message,
        coordinator,
        action_name="staff_demote",
        summary_html=f"⚠️ <b>Confirm Staff Removal</b>\n\n• Target: {target.html_identity(coordinator)}",
        execute=_apply,
        confirm_label="🗑️ Confirm Demote",
        danger=True,
        always_confirm=True,
    )


async def cmd_quick_suspend_or_restore_staff(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, suspend: bool
) -> None:
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Only the protected bot owner can manage staff.")
        return
    args = split_command_args(message.text)
    target, _rest, err = resolve_target_user(message, coordinator, args, require_target=True)
    if err or target is None:
        await _reply_compact(coordinator, message.chat.id, err or "❌ Invalid target.")
        return
    if _is_protected_owner(target.user_id, coordinator.config):
        await _reply_compact(coordinator, message.chat.id, "🛡️ The protected bot owner cannot be suspended.")
        return
    existing = coordinator.store.get_admin_staff(int(target.user_id)) if coordinator.store else None
    if existing is None:
        await _reply_compact(coordinator, message.chat.id, f"❌ {target.html_identity(coordinator)} is not a staff member.")
        return
    actor_id = str(message.from_user.id)
    new_status = "suspended" if suspend else "active"

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.is_owner:
            return "⛔ Owner authorization required."
        cur = coordinator.store.get_admin_staff(int(target.user_id)) if coordinator.store else None
        if cur is None or cur.role_id != existing.role_id:
            return "⚠️ Staff assignment changed or was removed before confirmation; action aborted."
        coordinator.store.save_admin_staff(
            StaffRecord(
                user_id=cur.user_id,
                display_name=target.display_name or cur.display_name,
                username=target.username or cur.username,
                role_id=cur.role_id,
                status=new_status,
                expires_at=cur.expires_at,
            )
        )
        coordinator.record_admin_audit(actor_id, f"staff_{new_status}", target_type="staff", target_id=target.user_id)
        await refresh_staff_command_scopes(coordinator.bot, coordinator.config, coordinator.store, user_id=existing.user_id)
        verb = "Suspended" if suspend else "Restored"
        return f"✅ {verb} staff access for {target.html_identity(coordinator)}."

    await _send_owner_staff_action(
        message,
        coordinator,
        action_name=f"staff_{new_status}",
        summary_html=(
            f"🛡️ <b>Confirm Staff {'Suspension' if suspend else 'Restoration'}</b>\n\n"
            f"• Target: {target.html_identity(coordinator)}"
        ),
        execute=_apply,
        danger=suspend,
    )


async def cmd_quick_staff_list(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "staff"):
        return
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Only the protected bot owner can inspect staff.")
        return
    staff_list = coordinator.store.list_admin_staff() if coordinator.store else []
    roles_by_id = {r.role_id: r for r in coordinator.store.list_admin_roles(include_archived=True)} if coordinator.store else {}
    lines = ["👥 <b>Staff Directory</b>", ""]
    if not staff_list:
        lines.append("No assigned staff members.")
    for st in staff_list:
        role = roles_by_id.get(st.role_id)
        rname = f"{role.emoji} {role.name}" if role else st.role_id
        ident = format_user_identity(st.user_id, coordinator=coordinator, historical_name=st.display_name, show_id=True)
        lines.append(f"• {ident} — <b>{esc_html(rname)}</b> ({esc_html(st.status)})")
    await _reply_compact(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_roles_list(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "roles"):
        return
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    roles = coordinator.store.list_admin_roles(include_archived=False) if coordinator.store else []
    lines = ["🛡️ <b>Admin Roles</b>", ""]
    for r in roles:
        lines.append(f"• {esc_html(r.emoji)} <b>{esc_html(r.name)}</b> (<code>{esc_html(r.role_id)}</code>) — {len(r.permissions)} perms")
    await _reply_compact(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_permissions_list(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "permissions"):
        return
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    cat_filter = args[0].strip().lower() if args else ""
    lines = ["🔑 <b>RBAC Permissions</b>", ""]
    for cat in PERMISSION_CATEGORIES:
        if cat_filter and cat.category_id != cat_filter:
            continue
        keys = ", ".join(f"<code>{esc_html(p.key)}</code>" for p in cat.permissions if not p.owner_only)
        if keys:
            lines.append(f"{esc_html(cat.emoji)} <b>{esc_html(cat.label)}</b>: {keys}")
    await _reply_compact(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_roleinfo(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "roleinfo"):
        return
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply_compact(coordinator, message.chat.id, "❌ Usage: <code>/roleinfo &lt;role&gt;</code>")
        return
    role = _find_role_by_token(coordinator.store, " ".join(args))
    if role is None:
        await _reply_compact(coordinator, message.chat.id, "❌ Role not found.")
        return
    perms = ", ".join(f"<code>{esc_html(p)}</code>" for p in role.permissions) or "None"
    await _reply_compact(
        coordinator,
        message.chat.id,
        (
            f"{esc_html(role.emoji)} <b>{esc_html(role.name)}</b> (<code>{esc_html(role.role_id)}</code>)\n"
            f"• Scope: <code>{esc_html(role.universe_scope)}</code>\n"
            f"• Permissions ({len(role.permissions)}): {perms}"
        ),
    )


async def cmd_quick_createrole(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "createrole"):
        return
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply_compact(coordinator, message.chat.id, "❌ Usage: <code>/createrole &lt;name&gt; [preset]</code>")
        return
    preset = PERMISSION_PRESETS.get(args[-1].lower()) if len(args) >= 2 else None
    name = " ".join(args[:-1] if preset else args).strip()[:40]
    if not name:
        await _reply_compact(coordinator, message.chat.id, "❌ Role name cannot be empty.")
        return
    rid = f"role_{uuid.uuid4().hex[:8]}"
    perms = sanitize_role_permissions(preset.permissions) if preset else ()
    role = RoleRecord(
        role_id=rid,
        name=name,
        emoji=preset.emoji if preset else "🛡️",
        description=preset.description if preset else "Custom role",
        permissions=perms,
        universe_scope="all",
    )
    coordinator.store.save_admin_role(role)
    coordinator.record_admin_audit(str(message.from_user.id), "role_created", target_type="role", target_id=rid)
    await _reply_compact(
        coordinator,
        message.chat.id,
        f"✅ Created role {esc_html(role.emoji)} <b>{esc_html(role.name)}</b> (<code>{esc_html(rid)}</code>) with {len(role.permissions)} permissions.",
    )


async def cmd_quick_renamerole(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "renamerole"):
        return
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    if len(args) < 2:
        await _reply_compact(coordinator, message.chat.id, "❌ Usage: <code>/renamerole &lt;role&gt; &lt;new_name&gt;</code>")
        return
    role = _find_role_by_token(coordinator.store, args[0])
    if role is None:
        await _reply_compact(coordinator, message.chat.id, "❌ Role not found.")
        return
    new_name = " ".join(args[1:]).strip()[:40]
    updated = replace(role, name=new_name)
    coordinator.store.save_admin_role(updated)
    coordinator.record_admin_audit(str(message.from_user.id), "role_renamed", target_type="role", target_id=role.role_id)
    await _reply_compact(coordinator, message.chat.id, f"✅ Renamed role <code>{esc_html(role.role_id)}</code> to <b>{esc_html(new_name)}</b>.")


async def cmd_quick_grant_or_revoke(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, grant: bool
) -> None:
    if not await _private_or_allowed_group_gate(message, coordinator, "grant" if grant else "revoke"):
        return
    if not access.is_owner:
        await _reply_compact(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    if len(args) < 2:
        cmd = "grant" if grant else "revoke"
        await _reply_compact(coordinator, message.chat.id, f"❌ Usage: <code>/{cmd} &lt;role&gt; &lt;permission&gt;</code>")
        return
    role = _find_role_by_token(coordinator.store, args[0])
    if role is None:
        await _reply_compact(coordinator, message.chat.id, "❌ Role not found.")
        return
    perm_key = args[1].strip().lower()
    pdef = PERMISSION_REGISTRY.get(perm_key)
    if pdef is None or pdef.owner_only:
        await _reply_compact(coordinator, message.chat.id, f"❌ Invalid or owner-only permission <code>{esc_html(perm_key)}</code>.")
        return
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.is_owner:
            return "⛔ Owner authorization required."
        cur_role = coordinator.store.get_admin_role(role.role_id) or role
        pset = set(cur_role.permissions)
        if grant:
            pset.add(perm_key)
        else:
            pset.discard(perm_key)
        updated = replace(cur_role, permissions=sanitize_role_permissions(pset))
        coordinator.store.save_admin_role(updated)
        coordinator.record_admin_audit(
            actor_id, "role_permission_granted" if grant else "role_permission_revoked",
            target_type="role", target_id=role.role_id, details={"permission": perm_key},
        )
        await refresh_staff_command_scopes(coordinator.bot, coordinator.config, coordinator.store)
        return f"✅ {'Granted' if grant else 'Revoked'} <code>{esc_html(perm_key)}</code> on <b>{esc_html(updated.name)}</b>."

    verb = "Grant" if grant else "Revoke"
    _, markup = create_quick_confirmation(
        coordinator,
        actor_id=actor_id,
        action=f"role_{'grant' if grant else 'revoke'}",
        summary_html=(
            f"🛡️ <b>Confirm Permission {verb}</b>\n\n"
            f"• Role: <b>{esc_html(role.name)}</b> (<code>{esc_html(role.role_id)}</code>)\n"
            f"• Permission: <code>{esc_html(perm_key)}</code>"
        ),
        execute=_apply,
        confirm_label=f"✅ Confirm {verb}",
        danger=grant,
    )
    await _reply_compact(
        coordinator,
        message.chat.id,
        (
            f"🛡️ <b>Confirm Permission {verb}</b>\n\n"
            f"• Role: <b>{esc_html(role.name)}</b> (<code>{esc_html(role.role_id)}</code>)\n"
            f"• Permission: <code>{esc_html(perm_key)}</code>"
        ),
        reply_markup=markup,
    )
