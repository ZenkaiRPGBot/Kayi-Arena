"""Router wiring, /adminhelp handlers, and confirmation callbacks for quick admin commands."""

from __future__ import annotations

from functools import partial
from typing import Awaitable, Callable

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.handlers import admin_quick_mod_staff as mod_staff
from app.telegram.handlers import admin_quick_ops as ops
from app.telegram.handlers import admin_groups
from app.telegram.handlers import owner_stats
from app.telegram.handlers.admin_quick_core import (
    get_quick_confirmation,
    pop_quick_confirmation,
    split_command_args,
)
from app.telegram.handlers.admin_quick_spec import (
    QUICK_SPEC_BY_CMD,
    is_command_authorized,
    render_admin_help_detail_doc,
    render_admin_help_doc,
)
from app.telegram.permissions import EffectiveAccess
from app.telegram.rich_messages import (
    RichButton,
    RichCollapsibleSection,
    RichDocument,
    RichExpandableQuote,
    RichMediaBlock,
    RichParagraph,
    RichTable,
)
from app.telegram.safe_api import (
    answer_callback_safe,
    edit_message_text_safe,
    edit_rich_message_safe,
    reset_rich_send_observer,
    send_message_safe,
    send_rich_message_safe,
    set_rich_send_observer,
)
from app.telegram.service import ArenaTelegramCoordinator

QuickHandler = Callable[[Message, ArenaTelegramCoordinator, EffectiveAccess], Awaitable[None]]


def _wrap_quick(cmd_name: str, fn: QuickHandler):
    async def _handler(message: Message, coordinator: ArenaTelegramCoordinator) -> None:
        if message.from_user is None or getattr(message, "sender_chat", None) is not None:
            return
        access = coordinator.get_effective_access(message.from_user.id)
        if not access.is_active:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="⛔ You are not authorized to use administrative commands.",
            )
            return
        spec = QUICK_SPEC_BY_CMD.get(cmd_name)
        in_group = getattr(message.chat, "type", "private") in {"group", "supergroup"}
        group_allowed = bool(in_group and coordinator.is_admin_group_allowed(message.chat.id))
        if in_group and not group_allowed and spec is not None and not spec.allow_in_group:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text=f"🔒 Use <code>/{cmd_name}</code> in private chat or an owner-authorized admin group.",
            )
            return
        if in_group:
            uid = str(message.from_user.id)
            obs_tok = set_rich_send_observer(
                lambda cid, mid: coordinator.register_admin_dashboard_owner(cid, mid, uid)
            )
            try:
                await fn(message, coordinator, access)
            finally:
                reset_rich_send_observer(obs_tok)
            return
        await fn(message, coordinator, access)

    return _handler


def _find_cached_artwork_ref(coordinator: ArenaTelegramCoordinator) -> str | None:
    if coordinator.store is not None:
        for u in coordinator.db.list_universes(active_only=False):
            for ch in coordinator.db.list_characters(u.universe_id):
                asset = coordinator.store.get_media_asset_by_character(ch.character_id)
                if asset and asset.get("upload_status") == "uploaded" and asset.get("telegram_file_id"):
                    return str(asset["telegram_file_id"]).strip()
    return None


def _build_richtest_doc(
    coordinator: ArenaTelegramCoordinator,
    *,
    stage: str = "sent",
    artwork_ref: str | None = None,
) -> RichDocument:
    blocks: list[object] = [
        RichTable(
            headers=("Check", "Value"),
            rows=(
                ("Stage", stage),
                ("Native API", "sendRichMessage + editMessageText"),
                ("Cached Artwork", "Included" if artwork_ref else "None cached"),
            ),
        ),
        RichCollapsibleSection(
            summary="Interactive Diagnostic Controls",
            count_label="4 buttons",
            expanded=True,
            blocks=(RichParagraph("Test embedded colored callbacks and native edit below."),),
            embedded_buttons=(
                (
                    RichButton("Blue", callback_data="admrichtest:blue", style=STYLE_PRIMARY),
                    RichButton("Green", callback_data="admrichtest:green", style=STYLE_SUCCESS),
                    RichButton("Red", callback_data="admrichtest:red", style=STYLE_DANGER),
                ),
                (RichButton("Test Native Edit", callback_data="admrichtest:edit", style=STYLE_PRIMARY),),
            ),
        ),
        RichExpandableQuote(
            "Expandable quotation block for native Rich HTML verification.",
            label="Diagnostic Quote",
        ),
    ]
    if artwork_ref:
        blocks.append(RichMediaBlock(kind="photo", ref=artwork_ref, caption="Cached artwork check"))
    return RichDocument(
        title="🧪 Native Rich Message Diagnostic",
        subtitle="Owner-only live verification · No conventional fallback",
        blocks=tuple(blocks),
        footer_buttons=((RichButton("✖ Close", callback_data="adm:close", style=STYLE_DANGER),),),
    )


async def cmd_richtest(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Owner-only command.")
        return
    if getattr(message.chat, "type", "private") in {"group", "supergroup"}:
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="🔒 Use <code>/richtest</code> in private chat.")
        return
    art_ref = _find_cached_artwork_ref(coordinator)
    doc = _build_richtest_doc(coordinator, stage="initial_send", artwork_ref=art_ref)
    try:
        sent = await send_rich_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            document=doc,
            prefer_native=True,
            allow_fallback=False,
            screen="richtest",
        )
        has_rich = getattr(sent, "rich_message", None) is not None if sent is not None else False
        if sent is None or not has_rich:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="❌ Native Rich diagnostic failed: Telegram response did not include `rich_message`.",
            )
            return
        edited_doc = _build_richtest_doc(coordinator, stage="native_edit_verified", artwork_ref=art_ref)
        edited_ok = await edit_rich_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            message_id=sent.message_id,
            document=edited_doc,
            prefer_native=True,
            allow_fallback=False,
            screen="richtest",
        )
        if not edited_ok:
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text="❌ Native Rich diagnostic failed: `editMessageText(rich_message=...)` returned False.",
            )
    except Exception as exc:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"❌ Native Rich diagnostic failed ({type(exc).__name__}): {str(exc)[:200]}",
        )


async def handle_richtest_callback(
    query: CallbackQuery, coordinator: ArenaTelegramCoordinator
) -> None:
    if query.from_user is None or query.message is None:
        return
    access = coordinator.get_effective_access(query.from_user.id)
    if not access.is_owner:
        await answer_callback_safe(query, "⛔ Owner-only diagnostic.", show_alert=True)
        return
    tag = (query.data or "").split(":", 1)[1] if ":" in (query.data or "") else "ok"
    art_ref = _find_cached_artwork_ref(coordinator)
    doc = _build_richtest_doc(coordinator, stage=f"callback:{tag}", artwork_ref=art_ref)
    try:
        ok = await edit_rich_message_safe(
            coordinator.bot,
            chat_id=query.message.chat.id,
            message_id=query.message.message_id,
            document=doc,
            prefer_native=True,
            allow_fallback=False,
            screen="richtest",
        )
        if not ok:
            await answer_callback_safe(query, "❌ Native edit returned False", show_alert=True)
            return
        await answer_callback_safe(query, f"Native callback OK: {tag}")
    except Exception as exc:
        await answer_callback_safe(query, f"Native edit failed: {type(exc).__name__}", show_alert=True)


async def cmd_adminhelp(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if getattr(message.chat, "type", "private") in {"group", "supergroup"} and not coordinator.is_admin_group_allowed(message.chat.id):
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="🔒 Use <code>/adminhelp</code> in private chat or an owner-authorized admin group.")
        return
    args = split_command_args(message.text)
    if args:
        doc = render_admin_help_detail_doc(access, args[0])
    else:
        uid = str(message.from_user.id)
        expanded = getattr(coordinator, "_help_expanded_cats", {}).get(uid, set())
        doc = render_admin_help_doc(coordinator, access, expanded_cats=expanded)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)


async def handle_adminhelp_callback(
    query: CallbackQuery, coordinator: ArenaTelegramCoordinator
) -> None:
    if query.from_user is None or query.message is None:
        return
    access = coordinator.get_effective_access(query.from_user.id)
    if not access.is_active:
        await answer_callback_safe(query, "⛔ Unauthorized.", show_alert=True)
        return
    data = query.data or ""
    uid = str(query.from_user.id)
    store_map = getattr(coordinator, "_help_expanded_cats", None)
    if store_map is None:
        store_map = {}
        setattr(coordinator, "_help_expanded_cats", store_map)
    expanded: set[str] = store_map.setdefault(uid, set())

    if data == "admhelp:home":
        doc = render_admin_help_doc(coordinator, access, expanded_cats=expanded)
    elif data.startswith("admhelp:cat:"):
        cat_id = data.split(":", 2)[2]
        if cat_id in expanded:
            expanded.remove(cat_id)
        else:
            expanded.add(cat_id)
        doc = render_admin_help_doc(coordinator, access, expanded_cats=expanded)
    else:
        await answer_callback_safe(query)
        return
    await edit_rich_message_safe(
        coordinator.bot, chat_id=query.message.chat.id, message_id=query.message.message_id, document=doc
    )
    await answer_callback_safe(query)


async def handle_quick_confirm_callback(
    query: CallbackQuery, coordinator: ArenaTelegramCoordinator
) -> None:
    if query.from_user is None or query.message is None:
        return
    data = query.data or ""
    parts = data.split(":", 2)
    if len(parts) != 3:
        await answer_callback_safe(query)
        return
    _, decision, token = parts
    actor_id = str(query.from_user.id)
    pending = get_quick_confirmation(coordinator, token)
    if pending is None:
        await answer_callback_safe(query, "⌛ Confirmation expired or already used.", show_alert=True)
        return
    if pending.actor_id != actor_id:
        await answer_callback_safe(query, "⛔ Only the initiating admin can confirm this action.", show_alert=True)
        return

    popped = pop_quick_confirmation(coordinator, token)
    if popped is None or popped.consumed:
        await answer_callback_safe(query, "⌛ Confirmation already processed.", show_alert=True)
        return
    popped.consumed = True

    if decision == "no":
        await edit_message_text_safe(
            coordinator.bot,
            chat_id=query.message.chat.id,
            message_id=query.message.message_id,
            text="✖ Cancelled.",
        )
        await answer_callback_safe(query, "Cancelled.")
        return

    result_html = await popped.execute()
    await edit_message_text_safe(
        coordinator.bot,
        chat_id=query.message.chat.id,
        message_id=query.message.message_id,
        text=result_html,
    )
    await answer_callback_safe(query, "Done.")


QUICK_COMMAND_HANDLERS: dict[str, QuickHandler] = {
    # Moderation
    "restrict": mod_staff.cmd_quick_restrict,
    "unrestrict": mod_staff.cmd_quick_unrestrict,
    "warn": mod_staff.cmd_quick_warn,
    "unwarn": mod_staff.cmd_quick_unwarn,
    "warnings": mod_staff.cmd_quick_warnings,
    "restrictions": mod_staff.cmd_quick_restrictions,
    "userinfo": mod_staff.cmd_quick_userinfo,
    "id": mod_staff.cmd_quick_id,
    "note": mod_staff.cmd_quick_note,
    "notes": mod_staff.cmd_quick_notes,
    "notify": mod_staff.cmd_quick_notify,
    # Owner-Only Player Statistics
    "setwins": owner_stats.cmd_owner_setwins,
    "setlosses": owner_stats.cmd_owner_setlosses,
    "setdraws": owner_stats.cmd_owner_setdraws,
    "addwins": owner_stats.cmd_owner_addwins,
    "addlosses": owner_stats.cmd_owner_addlosses,
    "adddraws": owner_stats.cmd_owner_adddraws,
    "setstats": owner_stats.cmd_owner_setstats,
    "resetstats": owner_stats.cmd_owner_resetstats,
    "restorestats": owner_stats.cmd_owner_restorestats,
    # Staff & Roles
    "promote": partial(mod_staff.cmd_quick_promote_or_setrole, cmd_name="promote"),
    "demote": mod_staff.cmd_quick_demote,
    "setrole": partial(mod_staff.cmd_quick_promote_or_setrole, cmd_name="setrole"),
    "suspendstaff": partial(mod_staff.cmd_quick_suspend_or_restore_staff, suspend=True),
    "restorestaff": partial(mod_staff.cmd_quick_suspend_or_restore_staff, suspend=False),
    "staff": mod_staff.cmd_quick_staff_list,
    "roles": mod_staff.cmd_quick_roles_list,
    "permissions": mod_staff.cmd_quick_permissions_list,
    "roleinfo": mod_staff.cmd_quick_roleinfo,
    "createrole": mod_staff.cmd_quick_createrole,
    "renamerole": mod_staff.cmd_quick_renamerole,
    "grant": partial(mod_staff.cmd_quick_grant_or_revoke, grant=True),
    "revoke": partial(mod_staff.cmd_quick_grant_or_revoke, grant=False),
    # Content
    "charinfo": ops.cmd_quick_charinfo,
    "addchar": ops.cmd_quick_addchar,
    "enablechar": partial(ops.cmd_quick_toggle_char, enable=True),
    "disablechar": partial(ops.cmd_quick_toggle_char, enable=False),
    "setdesc": ops.cmd_quick_setdesc,
    "publishdesc": ops.cmd_quick_publishdesc,
    "setart": ops.cmd_quick_setart,
    "setpower": ops.cmd_quick_setpower,
    "setfit": ops.cmd_quick_setfit,
    "universes": ops.cmd_quick_universes,
    "universeinfo": ops.cmd_quick_universeinfo,
    "adduniverse": ops.cmd_quick_adduniverse,
    "activateuniverse": partial(ops.cmd_quick_toggle_universe, active=True),
    "deactivateuniverse": partial(ops.cmd_quick_toggle_universe, active=False),
    "pending": ops.cmd_quick_pending,
    "publish": ops.cmd_quick_publish,
    # Bulk & Media
    "exportchars": ops.cmd_quick_exportchars,
    "importchars": ops.cmd_quick_importchars,
    "importstudio": ops.cmd_quick_importstudio,
    "chartemplate": ops.cmd_quick_chartemplate,
    "starterkit": ops.cmd_quick_starterkit,
    "syncmedia": partial(ops.cmd_quick_media_sync, retry=False),
    "retrymedia": partial(ops.cmd_quick_media_sync, retry=True),
    "mediastatus": ops.cmd_quick_mediastatus,
    "approveall": ops.cmd_quick_approveall,
    "approvedescs": ops.cmd_quick_approvedescs,
    "mediafailed": ops.cmd_quick_mediafailed,
    "mediaaudit": ops.cmd_quick_mediaaudit,
    "mediaclean": ops.cmd_quick_mediaclean,
    "mediarebuild": ops.cmd_quick_mediarebuild,
    "fixchecksums": ops.cmd_quick_fixchecksums,
    "refreshart": ops.cmd_quick_refreshart,
    # Matches & Groups
    "activegames": ops.cmd_quick_activegames,
    "matchinfo": ops.cmd_quick_matchinfo,
    "recovermatch": ops.cmd_quick_recovermatch,
    "endmatch": ops.cmd_quick_endmatch,
    "groupinfo": ops.cmd_quick_groupinfo,
    "restrictgroup": partial(ops.cmd_quick_toggle_group, restrict=True),
    "unrestrictgroup": partial(ops.cmd_quick_toggle_group, restrict=False),
    "leavegroup": ops.cmd_quick_leavegroup,
    "allowadmin": admin_groups.cmd_allowadmin,
    "denyadmin": admin_groups.cmd_denyadmin,
    "admingroups": admin_groups.cmd_admingroups,
    # Communication
    "broadcast": ops.cmd_quick_broadcast,
    "broadcaststatus": ops.cmd_quick_broadcaststatus,
    "cancelbroadcast": ops.cmd_quick_cancelbroadcast,
    "tickets": ops.cmd_quick_tickets,
    "ticket": ops.cmd_quick_ticket,
    "replyticket": ops.cmd_quick_replyticket,
    "assignticket": ops.cmd_quick_assignticket,
    "resolveticket": partial(ops.cmd_quick_ticket_status, status="resolved"),
    "reopenticket": partial(ops.cmd_quick_ticket_status, status="open"),
    # System (/ping is intentionally handled by commands.py to avoid collision)
    "adminhelp": cmd_adminhelp,
    "richtest": cmd_richtest,
    "uptime": ops.cmd_quick_uptime,
    "health": ops.cmd_quick_health,
    "version": ops.cmd_quick_version,
    "botstats": ops.cmd_quick_botstats,
    "maintenance": ops.cmd_quick_maintenance,
    "restart": ops.cmd_quick_restart,
    "backup": ops.cmd_quick_backup,
    "backupstatus": ops.cmd_quick_backupstatus,
    "jobs": ops.cmd_quick_jobs,
    "jobstatus": ops.cmd_quick_jobstatus,
    "canceljob": ops.cmd_quick_canceljob,
    "audit": ops.cmd_quick_audit,
    "errors": ops.cmd_quick_errors,
    "error": ops.cmd_quick_error,
    "retest": ops.cmd_quick_retest,
    "resolveerror": ops.cmd_quick_resolveerror,
    "exporterrors": ops.cmd_quick_exporterrors,
    "testerror": ops.cmd_quick_testerror,
    "healthcheck": ops.cmd_quick_healthcheck,
    "healthreport": ops.cmd_quick_healthreport,
    "retestall": ops.cmd_quick_retestall,
    "healthfix": ops.cmd_quick_healthfix,
    "readiness": ops.cmd_quick_readiness,
    "releaseuniverse": ops.cmd_quick_releaseuniverse,
    "replaceartmanifest": ops.cmd_quick_replaceartmanifest,
    "reconcilemedia": ops.cmd_quick_reconcilemedia,
    "artjob": ops.cmd_quick_artjob,
    "reconcileroster": ops.cmd_quick_reconcileroster,
}


def register_quick_commands(router: Router) -> None:
    """Register all quick admin commands, /adminhelp, and confirmation callbacks."""
    for cmd_name, handler in QUICK_COMMAND_HANDLERS.items():
        router.message.register(_wrap_quick(cmd_name, handler), Command(cmd_name))
    router.callback_query.register(handle_quick_confirm_callback, F.data.startswith("admqc:"))
    router.callback_query.register(handle_adminhelp_callback, F.data.startswith("admhelp:"))
    router.callback_query.register(handle_richtest_callback, F.data.startswith("admrichtest:"))
