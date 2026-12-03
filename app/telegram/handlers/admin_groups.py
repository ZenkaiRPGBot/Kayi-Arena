"""Owner-controlled admin group allowlist commands and Admin UI 2.0 screens."""

from __future__ import annotations

import re

from aiogram.types import CallbackQuery, Message

from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.handlers.admin_quick_core import split_command_args
from app.telegram.identity import esc_html
from app.telegram.permissions import EffectiveAccess
from app.telegram.rich_messages import (
    RichButton,
    RichDocument,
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

_GROUP_CHAT_ID_RE = re.compile(r"^-\d+$")


def parse_group_chat_id(token: str) -> str | None:
    """Validate a Telegram group/supergroup chat ID (negative integer)."""
    raw = token.strip()
    if not _GROUP_CHAT_ID_RE.match(raw):
        return None
    return raw


def _resolve_group_title(coordinator: ArenaTelegramCoordinator, chat_id: str) -> str:
    title = coordinator._chat_titles.get(chat_id, "")
    if title:
        return title
    if coordinator.store is not None and hasattr(coordinator.store, "list_known_groups"):
        try:
            for g in coordinator.store.list_known_groups(limit=100):
                if str(g.get("chat_id")) == chat_id and g.get("title"):
                    return str(g["title"])
        except Exception:
            pass
    return ""


def render_admin_groups_screen(coordinator: ArenaTelegramCoordinator) -> RichDocument:
    """Render the Admin UI 2.0 Owner-Only Admin Group Access screen."""
    groups = coordinator.list_admin_allowed_groups()
    rows = tuple(
        (g.get("title") or "Unnamed Group", f"<code>{esc_html(g['chat_id'])}</code>")
        for g in groups[:15]
    )
    buttons: list[tuple[RichButton, ...]] = [
        (RichButton("➕ Allow Group by ID", callback_data="adm:agrp:add", style=STYLE_SUCCESS),)
    ]
    rem_row: list[RichButton] = []
    for g in groups[:8]:
        cid = g["chat_id"]
        label = (g.get("title") or cid)[:18]
        rem_row.append(RichButton(f"🗑 {label}", callback_data=f"adm:agrp:rem:{cid}", style=STYLE_DANGER))
        if len(rem_row) == 2:
            buttons.append(tuple(rem_row))
            rem_row = []
    if rem_row:
        buttons.append(tuple(rem_row))

    return RichDocument(
        title="🌐 Admin Group Access",
        subtitle=f"{len(groups)} authorized group(s) · Private chats remain enabled",
        blocks=(
            RichTable(headers=("Group", "Chat ID"), rows=rows, raw_html=True)
            if rows
            else RichParagraph("No groups explicitly authorized yet. /admin is restricted to private chats."),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_admin_group_remove_confirm(
    coordinator: ArenaTelegramCoordinator, chat_id: str
) -> RichDocument:
    title = _resolve_group_title(coordinator, chat_id) or "Unnamed Group"
    return RichDocument(
        title="🚫 Revoke Admin Group Access?",
        subtitle=f"{title} ({chat_id})",
        blocks=(
            RichParagraph(
                f"Revoking {title} ({chat_id}) will block /admin in that group and immediately invalidate all active admin dashboard sessions there."
            ),
        ),
        top_buttons=(
            (
                RichButton("Confirm Revoke", callback_data=f"adm:agrp:remc:{chat_id}", style=STYLE_DANGER),
                RichButton("Cancel", callback_data="adm:agrp", style=STYLE_PRIMARY),
            ),
        ),
    )


async def handle_admin_groups_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    if action != "agrp":
        return False
    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id

    if not coordinator.config.is_owner(query.from_user.id):
        await answer_callback_safe(query, "⛔ Owner-only feature.", show_alert=True)
        return True

    sub = args[0] if args else ""
    if sub == "":
        pending = coordinator.get_admin_input_state(actor_id)
        if pending is not None and pending[0] == "agrp_add":
            coordinator.clear_admin_input_state(actor_id)
        doc = render_admin_groups_screen(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "add":
        coordinator.set_admin_input_state(actor_id, "agrp_add", "", chat_id=chat_id)
        await send_message_safe(
            coordinator.bot,
            chat_id=chat_id,
            text="Send the Telegram group chat ID to authorize (e.g. <code>-1001234567890</code>):",
        )
        await answer_callback_safe(query)
        return True

    if sub == "rem" and len(args) >= 2:
        coordinator.clear_admin_input_state(actor_id)
        doc = render_admin_group_remove_confirm(coordinator, args[1])
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "remc" and len(args) >= 2:
        coordinator.clear_admin_input_state(actor_id)
        target_cid = args[1]
        coordinator.deny_admin_group(target_cid, actor_id=actor_id)
        doc = render_admin_groups_screen(coordinator)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Group access revoked.")
        return True

    return True


async def handle_admin_groups_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    if mode != "agrp_add":
        return False
    _ = (access, target_id)
    uid = str(message.from_user.id)
    if not coordinator.config.is_owner(message.from_user.id):
        coordinator.clear_admin_input_state(uid)
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Owner-only feature.")
        return True

    text = (message.text or "").strip()
    cid = parse_group_chat_id(text)
    if cid is None:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text="⚠️ Invalid group chat ID. Send a negative integer such as <code>-1001234567890</code>.",
        )
        return True

    title = _resolve_group_title(coordinator, cid)
    coordinator.allow_admin_group(cid, title=title, actor_id=uid)
    coordinator.clear_admin_input_state(uid)
    doc = render_admin_groups_screen(coordinator)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
    return True


async def cmd_allowadmin(
    message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess
) -> None:
    if message.from_user is None or not coordinator.config.is_owner(message.from_user.id):
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Owner-only command.")
        return

    args = split_command_args(message.text)
    in_group = getattr(message.chat, "type", "private") in {"group", "supergroup"}
    if not args:
        if not in_group:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="⚠️ <b>Usage:</b> <code>/allowadmin &lt;chat_id&gt;</code>\nOr run <code>/allowadmin</code> directly inside the target group.",
            )
            return
        target_cid = str(message.chat.id)
        title = str(getattr(message.chat, "title", "") or "")
    elif len(args) == 1:
        target_cid = parse_group_chat_id(args[0])
        if target_cid is None:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="⚠️ Invalid group chat ID. Use a negative integer such as <code>-1001234567890</code>.",
            )
            return
        title = _resolve_group_title(coordinator, target_cid)
    else:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text="⚠️ <b>Usage:</b> <code>/allowadmin [chat_id]</code>",
        )
        return

    added = coordinator.allow_admin_group(target_cid, title=title, actor_id=message.from_user.id)
    label = f"<b>{esc_html(title)}</b> (<code>{esc_html(target_cid)}</code>)" if title else f"<code>{esc_html(target_cid)}</code>"
    if added:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"✅ <b>Admin Access Allowed</b>\n\n<code>/admin</code> is now enabled in {label} for authorized Kayi Arena staff.",
        )
    else:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"ℹ️ <b>Group Already Allowed</b>\n\n{label} is already on the admin allowlist.",
        )


async def cmd_denyadmin(
    message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess
) -> None:
    if message.from_user is None or not coordinator.config.is_owner(message.from_user.id):
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Owner-only command.")
        return

    args = split_command_args(message.text)
    in_group = getattr(message.chat, "type", "private") in {"group", "supergroup"}
    if not args:
        if not in_group:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="⚠️ <b>Usage:</b> <code>/denyadmin &lt;chat_id&gt;</code>\nOr run <code>/denyadmin</code> directly inside the target group.",
            )
            return
        target_cid = str(message.chat.id)
    elif len(args) == 1:
        target_cid = parse_group_chat_id(args[0])
        if target_cid is None:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="⚠️ Invalid group chat ID. Use a negative integer such as <code>-1001234567890</code>.",
            )
            return
    else:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text="⚠️ <b>Usage:</b> <code>/denyadmin [chat_id]</code>",
        )
        return

    removed = coordinator.deny_admin_group(target_cid, actor_id=message.from_user.id)
    if removed:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"🚫 <b>Admin Access Revoked</b>\n\n<code>/admin</code> is now disabled in <code>{esc_html(target_cid)}</code> and active group admin sessions have been invalidated.",
        )
    else:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"ℹ️ <b>Group Not Authorized</b>\n\n<code>{esc_html(target_cid)}</code> is not currently on the admin allowlist.",
        )


async def cmd_admingroups(
    message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess
) -> None:
    if message.from_user is None or not coordinator.config.is_owner(message.from_user.id):
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Owner-only command.")
        return

    groups = coordinator.list_admin_allowed_groups()
    if not groups:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text="🌐 <b>Authorized Admin Groups</b>\n\nNo groups are currently authorized. Use <code>/allowadmin</code> in a group or <code>/allowadmin &lt;chat_id&gt;</code>.",
        )
        return

    lines = [f"🌐 <b>Authorized Admin Groups ({len(groups)})</b>", ""]
    for idx, g in enumerate(groups, start=1):
        name = esc_html(g.get("title") or "Unnamed Group")
        lines.append(f"{idx}. <b>{name}</b> — <code>{esc_html(g['chat_id'])}</code>")
    await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="\n".join(lines))
