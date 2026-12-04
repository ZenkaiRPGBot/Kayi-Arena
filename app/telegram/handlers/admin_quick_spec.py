"""Registry of quick admin commands, /adminhelp Rich Message renderer, and staff command scope sync."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from aiogram import Bot
from aiogram.types import BotCommand, BotCommandScopeChat

from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY
from app.telegram.permissions import EffectiveAccess, resolve_effective_access
from app.telegram.rich_messages import (
    RichButton,
    RichCollapsibleSection,
    RichDocument,
    RichParagraph,
    RichTable,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class QuickCommandSpec:
    """Metadata and RBAC gate for a standalone administrative quick command."""

    command: str
    category: str
    syntax: str
    description: str
    reply_example: str | None = None
    permission: str | None = None
    owner_only: bool = False
    allow_in_group: bool = False


CATEGORY_TITLES: dict[str, str] = {
    "moderation": "🛡️ Moderation",
    "staff": "👥 Staff & Roles",
    "content": "📚 Content & Universes",
    "bulk_media": "🖼️ Bulk & Media",
    "matches_groups": "🎮 Matches & Groups",
    "communication": "📢 Communication & Support",
    "system": "⚙️ System & Diagnostics",
}


QUICK_COMMAND_SPECS: tuple[QuickCommandSpec, ...] = (
    # Moderation
    QuickCommandSpec("restrict", "moderation", "/restrict <target> [duration] [reason]", "Restrict user gameplay/bot access (default 24h; permanent requires confirm).", "/restrict 7d Spamming", permission="community.users.edit", allow_in_group=True),
    QuickCommandSpec("unrestrict", "moderation", "/unrestrict <target>", "Clear active user restrictions.", "/unrestrict", permission="community.users.edit", allow_in_group=True),
    QuickCommandSpec("warn", "moderation", "/warn <target> <reason>", "Issue and log a moderation warning.", "/warn Unsporting conduct", permission="community.users.edit", allow_in_group=True),
    QuickCommandSpec("unwarn", "moderation", "/unwarn <target> [index|all]", "Remove the latest, indexed, or all warnings.", "/unwarn 1", permission="community.users.edit", allow_in_group=True),
    QuickCommandSpec("warnings", "moderation", "/warnings <target>", "View recorded moderation warnings for a user.", "/warnings", permission="community.users.view", allow_in_group=True),
    QuickCommandSpec("restrictions", "moderation", "/restrictions <target>", "View active/historical restrictions for a user.", "/restrictions", permission="community.users.view", allow_in_group=True),
    QuickCommandSpec("userinfo", "moderation", "/userinfo <target>", "Inspect player identity, stats, warnings, and restriction state.", "/userinfo", permission="community.users.view", allow_in_group=True),
    QuickCommandSpec("id", "moderation", "/id [target]", "Show hyperlinked identity and copyable Telegram ID (and chat ID in groups).", "/id", permission="community.users.view", allow_in_group=True),
    QuickCommandSpec("note", "moderation", "/note <target> <text>", "Save a private staff moderation note on a user.", "/note Watch for alt accounts", permission="community.users.edit"),
    QuickCommandSpec("notes", "moderation", "/notes <target>", "View private staff moderation notes for a user.", "/notes", permission="community.users.view"),
    QuickCommandSpec("notify", "moderation", "/notify <target> <message>", "Send an administrative notice to a user via DM.", "/notify Please check your match", permission="community.users.edit"),
    # Delegatable Player Statistics (community.stats.edit)
    QuickCommandSpec("setwins", "moderation", "/setwins <user> <amount>", "Set displayed victories to a non-negative integer.", "/setwins 25", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("setlosses", "moderation", "/setlosses <user> <amount>", "Set displayed defeats to a non-negative integer.", "/setlosses 10", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("setdraws", "moderation", "/setdraws <user> <amount>", "Set displayed draws to a non-negative integer.", "/setdraws 3", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("addwins", "moderation", "/addwins <user> <amount>", "Add or subtract victories (signed integer).", "/addwins -2", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("addlosses", "moderation", "/addlosses <user> <amount>", "Add or subtract defeats (signed integer).", "/addlosses 5", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("adddraws", "moderation", "/adddraws <user> <amount>", "Add or subtract draws (signed integer).", "/adddraws -1", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("setstats", "moderation", "/setstats <user> <wins> <losses> <draws>", "Set victories, defeats, and draws together.", "/setstats 20 5 2", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("resetstats", "moderation", "/resetstats <user>", "Reset displayed statistics to 0W/0L/0D.", "/resetstats", permission="community.stats.edit", allow_in_group=True),
    QuickCommandSpec("restorestats", "moderation", "/restorestats <user>", "Remove adjustments and restore genuine lifetime stats.", "/restorestats", permission="community.stats.edit", allow_in_group=True),
    # Staff & Roles
    QuickCommandSpec("promote", "staff", "/promote <target> <role>", "Assign a staff role to a user (owner DM confirm if replied in group).", "/promote Moderator", owner_only=True, allow_in_group=True),
    QuickCommandSpec("demote", "staff", "/demote <target>", "Remove a staff member's administrative access.", "/demote", owner_only=True, allow_in_group=True),
    QuickCommandSpec("setrole", "staff", "/setrole <target> <role>", "Change an existing staff member's assigned role.", "/setrole Analyst", owner_only=True, allow_in_group=True),
    QuickCommandSpec("suspendstaff", "staff", "/suspendstaff <target>", "Suspend a staff member without deleting their record.", "/suspendstaff", owner_only=True, allow_in_group=True),
    QuickCommandSpec("restorestaff", "staff", "/restorestaff <target>", "Restore a suspended staff member to active status.", "/restorestaff", owner_only=True, allow_in_group=True),
    QuickCommandSpec("staff", "staff", "/staff", "List all configured staff members and role states.", None, owner_only=True),
    QuickCommandSpec("roles", "staff", "/roles", "List custom and migrated admin roles.", None, owner_only=True),
    QuickCommandSpec("permissions", "staff", "/permissions [category]", "List available RBAC permission keys.", None, owner_only=True),
    QuickCommandSpec("roleinfo", "staff", "/roleinfo <role>", "Inspect a role's permissions, scope, and members.", None, owner_only=True),
    QuickCommandSpec("createrole", "staff", "/createrole <name> [preset]", "Create a new custom role (defaults to denied or preset).", None, owner_only=True),
    QuickCommandSpec("renamerole", "staff", "/renamerole <role> <new_name>", "Rename an existing custom role.", None, owner_only=True),
    QuickCommandSpec("grant", "staff", "/grant <role> <permission>", "Grant a permission to a role (requires confirmation).", None, owner_only=True),
    QuickCommandSpec("revoke", "staff", "/revoke <role> <permission>", "Revoke a permission from a role (requires confirmation).", None, owner_only=True),
    # Content & Universes
    QuickCommandSpec("charinfo", "content", "/charinfo <id|name>", "Inspect character identity, stats, artwork, and description status.", None, permission="characters.view"),
    QuickCommandSpec("addchar", "content", "/addchar <universe> <id> | <name> | <rarity> | <power>", "Create a staged draft character.", None, permission="characters.create"),
    QuickCommandSpec("enablechar", "content", "/enablechar <id>", "Enable/approve a character for gameplay.", None, permission="characters.approve"),
    QuickCommandSpec("disablechar", "content", "/disablechar <id>", "Disable/archive a character from active gameplay.", None, permission="characters.archive"),
    QuickCommandSpec("setdesc", "content", "/setdesc <id> | <description>", "Save a validated staged character description.", None, permission="descriptions.edit"),
    QuickCommandSpec("publishdesc", "content", "/publishdesc <id>", "Publish a character's staged description.", None, permission="descriptions.publish"),
    QuickCommandSpec("setart", "content", "/setart <id> <url|file_id>", "Set or replace character artwork reference.", None, permission="media.edit"),
    QuickCommandSpec("setpower", "content", "/setpower <id> <1-5>", "Stage a power tier change (preserves published snapshots).", None, permission="characters.edit"),
    QuickCommandSpec("setfit", "content", "/setfit <id> <role=val ...>", "Stage role fit score updates (1-5).", None, permission="characters.edit"),
    QuickCommandSpec("universes", "content", "/universes", "List all configured universes and readiness.", None, permission="universes.view"),
    QuickCommandSpec("universeinfo", "content", "/universeinfo <id>", "Inspect universe settings, counts, and published version.", None, permission="universes.view"),
    QuickCommandSpec("adduniverse", "content", "/adduniverse <name>", "Create a new inactive dynamic universe.", None, permission="universes.create"),
    QuickCommandSpec("activateuniverse", "content", "/activateuniverse <id>", "Activate an eligible universe.", None, permission="universes.edit"),
    QuickCommandSpec("deactivateuniverse", "content", "/deactivateuniverse <id>", "Deactivate a universe.", None, permission="universes.edit"),
    QuickCommandSpec("pending", "content", "/pending [universe]", "View pending staged changes awaiting publication.", None, permission="datasets.view"),
    QuickCommandSpec("publish", "content", "/publish <universe> [prod|test]", "Publish dataset snapshot (production requires confirmation).", None, permission="datasets.publish"),
    # Bulk & Media
    QuickCommandSpec("exportchars", "bulk_media", "/exportchars <universe>", "Export a universe's characters as CSV.", None, permission="characters.export"),
    QuickCommandSpec("importchars", "bulk_media", "/importchars", "Start CSV character import prompt.", None, permission="characters.import"),
    QuickCommandSpec("chartemplate", "bulk_media", "/chartemplate", "Download blank character CSV template.", None, permission="characters.export"),
    QuickCommandSpec("starterkit", "bulk_media", "/starterkit", "Download universe starter kit JSON/CSV guide.", None, permission="characters.export"),
    QuickCommandSpec("syncmedia", "bulk_media", "/syncmedia [universe]", "Sync uncached artwork to Telegram media cache.", None, permission="media.sync"),
    QuickCommandSpec("retrymedia", "bulk_media", "/retrymedia [universe]", "Retry failed/missing artwork uploads.", None, permission="media.sync"),
    QuickCommandSpec("mediastatus", "bulk_media", "/mediastatus [universe]", "Inspect artwork cache and sync job status.", None, permission="media.view"),
    QuickCommandSpec("mediafailed", "bulk_media", "/mediafailed [universe]", "Inspect failed media uploads with grouped reasons and per-character retry.", None, permission="media.view"),
    QuickCommandSpec("refreshart", "bulk_media", "/refreshart <char_id>", "Force re-upload a character's artwork.", None, permission="media.edit"),
    # Matches & Groups
    QuickCommandSpec("activegames", "matches_groups", "/activegames [page]", "List active matches.", None, permission="matches.view"),
    QuickCommandSpec("matchinfo", "matches_groups", "/matchinfo <match_id>", "Inspect match state, players, and pinned dataset.", None, permission="matches.view"),
    QuickCommandSpec("recovermatch", "matches_groups", "/recovermatch <match_id>", "Re-send/recover the active match board UI.", None, permission="matches.view"),
    QuickCommandSpec("endmatch", "matches_groups", "/endmatch <match_id>", "Force-terminate an active match (requires confirmation).", None, permission="matches.terminate"),
    QuickCommandSpec("groupinfo", "matches_groups", "/groupinfo <chat_id>", "Inspect group settings and restriction status.", None, permission="community.groups.view"),
    QuickCommandSpec("restrictgroup", "matches_groups", "/restrictgroup <chat_id>", "Restrict bot usage in a group.", None, permission="community.groups.edit"),
    QuickCommandSpec("unrestrictgroup", "matches_groups", "/unrestrictgroup <chat_id>", "Lift group restrictions.", None, permission="community.groups.edit"),
    QuickCommandSpec("leavegroup", "matches_groups", "/leavegroup <chat_id>", "Make the bot leave a group (requires confirmation).", None, permission="community.groups.edit"),
    QuickCommandSpec("allowadmin", "matches_groups", "/allowadmin [chat_id]", "Owner-only: allow /admin in the current group or specified chat ID.", None, owner_only=True, allow_in_group=True),
    QuickCommandSpec("denyadmin", "matches_groups", "/denyadmin [chat_id]", "Owner-only: revoke /admin access in the current group or specified chat ID.", None, owner_only=True, allow_in_group=True),
    QuickCommandSpec("admingroups", "matches_groups", "/admingroups", "Owner-only: list all groups explicitly authorized for /admin.", None, owner_only=True, allow_in_group=True),
    # Communication & Support
    QuickCommandSpec("broadcast", "communication", "/broadcast <audience> | <message>", "Send broadcast to players/groups/all (requires confirmation).", None, permission="community.broadcast"),
    QuickCommandSpec("broadcaststatus", "communication", "/broadcaststatus", "View latest broadcast delivery status.", None, permission="community.broadcast"),
    QuickCommandSpec("cancelbroadcast", "communication", "/cancelbroadcast", "Cancel an active broadcast job.", None, permission="community.broadcast"),
    QuickCommandSpec("tickets", "communication", "/tickets [open|resolved|all]", "List support tickets.", None, permission="community.support.view"),
    QuickCommandSpec("ticket", "communication", "/ticket <ticket_id>", "Inspect a support ticket conversation and notes.", None, permission="community.support.view"),
    QuickCommandSpec("replyticket", "communication", "/replyticket <ticket_id> <message>", "Send a support reply to the ticket requester.", None, permission="community.support.view"),
    QuickCommandSpec("assignticket", "communication", "/assignticket <ticket_id> [staff_id]", "Assign a support ticket to a staff member.", None, permission="community.support.view"),
    QuickCommandSpec("resolveticket", "communication", "/resolveticket <ticket_id>", "Mark a support ticket as resolved.", None, permission="community.support.view"),
    QuickCommandSpec("reopenticket", "communication", "/reopenticket <ticket_id>", "Reopen a resolved support ticket.", None, permission="community.support.view"),
    # System & Diagnostics
    QuickCommandSpec("adminhelp", "system", "/adminhelp [command]", "Show authorized admin quick commands or detailed usage.", None, permission=None),
    QuickCommandSpec("richtest", "system", "/richtest", "Run live native Rich Message diagnostic (owner only, no fallback).", None, owner_only=True),
    QuickCommandSpec("ping", "system", "/ping", "Check bot, DB, and Telegram API latency.", None, permission=None, allow_in_group=True),
    QuickCommandSpec("uptime", "system", "/uptime", "Show bot uptime and runtime environment.", None, permission="overview.diagnostics.view"),
    QuickCommandSpec("health", "system", "/health", "Check database, media cache, and service health.", None, permission="overview.diagnostics.view"),
    QuickCommandSpec("version", "system", "/version", "Show current bot version and latest release note.", None, permission="overview.diagnostics.view"),
    QuickCommandSpec("botstats", "system", "/botstats", "Show player, group, match, and content counts.", None, permission="overview.stats.view"),
    QuickCommandSpec("maintenance", "system", "/maintenance [on|off]", "View or toggle maintenance mode.", None, permission="system.maintenance"),
    QuickCommandSpec("restart", "system", "/restart", "Request graceful bot restart (requires confirmation).", None, permission="system.restart"),
    QuickCommandSpec("backup", "system", "/backup", "Create and send a SQLite state backup.", None, permission="system.backup.export"),
    QuickCommandSpec("backupstatus", "system", "/backupstatus", "List recent database backups.", None, permission="system.backup.export"),
    QuickCommandSpec("jobs", "system", "/jobs", "List active/recent background admin jobs.", None, permission="overview.diagnostics.view"),
    QuickCommandSpec("jobstatus", "system", "/jobstatus [job_id]", "Inspect a background job's progress.", None, permission="overview.diagnostics.view"),
    QuickCommandSpec("canceljob", "system", "/canceljob [job_id]", "Cancel a running background job (requires confirmation).", None, permission="overview.diagnostics.view"),
    QuickCommandSpec("audit", "system", "/audit [filter]", "View recent administrative audit log events.", None, permission="overview.audit.view"),
)

QUICK_SPEC_BY_CMD: dict[str, QuickCommandSpec] = {s.command: s for s in QUICK_COMMAND_SPECS}


def is_command_authorized(access: EffectiveAccess, spec: QuickCommandSpec) -> bool:
    """Return True if the staff member is authorized to see and invoke `spec`."""
    if not access.is_active:
        return False
    if spec.owner_only:
        return access.is_owner
    if spec.permission is None:
        return True
    return access.has(spec.permission)


def build_staff_bot_commands(access: EffectiveAccess, base_public: tuple[BotCommand, ...] = ()) -> list[BotCommand]:
    """Build up to 100 authorized BotCommands for a staff member's private chat scope."""
    seen: set[str] = set()
    cmds: list[BotCommand] = []
    if access.is_active:
        cmds.append(BotCommand(command="admin", description="Open administration panel"))
        seen.add("admin")
    for spec in QUICK_COMMAND_SPECS:
        if spec.command in seen or not is_command_authorized(access, spec):
            continue
        desc = spec.description[:250]
        cmds.append(BotCommand(command=spec.command, description=desc))
        seen.add(spec.command)
        if len(cmds) >= 92:
            break
    for pub in base_public:
        if pub.command not in seen and len(cmds) < 100:
            cmds.append(pub)
            seen.add(pub.command)
    return cmds[:100]


async def refresh_staff_command_scopes(
    bot: Bot,
    config: Any,
    store: Any,
    *,
    user_id: int | None = None,
    base_public: tuple[BotCommand, ...] = (),
) -> None:
    """Update BotCommandScopeChat for authorized staff (and clear revoked/suspended users)."""
    if config is None or not hasattr(bot, "set_my_commands"):
        return
    target_ids: set[int] = set()
    if user_id is not None:
        target_ids.add(int(user_id))
    else:
        if getattr(config, "owner_id", 0):
            target_ids.add(int(config.owner_id))
        for aid in getattr(config, "admin_ids", ()):
            target_ids.add(int(aid))
        if store is not None and hasattr(store, "list_admin_staff"):
            for st in store.list_admin_staff():
                target_ids.add(int(st.user_id))

    for uid in sorted(target_ids):
        access = resolve_effective_access(store, config, uid)
        scope = BotCommandScopeChat(chat_id=uid)
        try:
            if access.is_active:
                cmds = build_staff_bot_commands(access, base_public=base_public)
                await bot.set_my_commands(cmds, scope=scope)
            elif hasattr(bot, "delete_my_commands"):
                await bot.delete_my_commands(scope=scope)
        except Exception as exc:
            logger.debug("Scope update skipped for %s: %s", uid, type(exc).__name__)


def render_admin_help_doc(
    coordinator: Any,
    access: EffectiveAccess,
    *,
    expanded_cats: set[str] | None = None,
) -> RichDocument:
    """Render native Rich Message `/adminhelp` showing only commands authorized for `access`."""
    expanded = expanded_cats if expanded_cats is not None else set()
    sections: list[Any] = [
        RichParagraph("Use `/adminhelp <command>` for syntax & reply examples. Reply-based targets work when omitting the target."),
    ]
    total_cmds = 0
    for cat_id, cat_title in CATEGORY_TITLES.items():
        specs = [s for s in QUICK_COMMAND_SPECS if s.category == cat_id and is_command_authorized(access, s)]
        if not specs:
            continue
        total_cmds += len(specs)
        rows = tuple((f"/{s.command}", s.description) for s in specs)
        sections.append(
            RichCollapsibleSection(
                summary=cat_title,
                count_label=f"{len(specs)}",
                expanded=(cat_id in expanded),
                toggle_callback=f"admhelp:cat:{cat_id}",
                blocks=(RichTable(headers=("Command", "Purpose"), rows=rows),),
            )
        )
    if total_cmds == 0:
        sections.append(RichParagraph("No administrative commands are enabled for your current role."))
    return RichDocument(
        title="📖 Admin Quick Commands",
        subtitle=f"{total_cmds} authorized command(s) · Private & Authorized Groups",
        blocks=tuple(sections),
        footer_buttons=((RichButton("✖ Close", callback_data="adm:close", style=STYLE_DANGER),),),
    )


def render_admin_help_detail_doc(access: EffectiveAccess, command_name: str) -> RichDocument:
    """Render detailed usage for `/adminhelp <command>` if authorized."""
    cmd = command_name.lstrip("/").strip().lower()
    spec = QUICK_SPEC_BY_CMD.get(cmd)
    if spec is None or not is_command_authorized(access, spec):
        return RichDocument(
            title="📖 Admin Help",
            blocks=(RichParagraph(f"Command /{cmd} was not found or is not available for your role."),),
            footer_buttons=((RichButton("« All Commands", callback_data="admhelp:home", style=STYLE_PRIMARY),),),
        )
    rows: list[tuple[str, str]] = [
        ("Syntax", spec.syntax),
        ("Category", CATEGORY_TITLES.get(spec.category, spec.category)),
        ("Group Access", "Allowed in all authorized chats" if spec.allow_in_group else "Private chat & authorized admin groups"),
        ("Permission", "Owner only" if spec.owner_only else (spec.permission or "Any authorized staff")),
    ]
    if spec.reply_example:
        rows.append(("Reply Example", spec.reply_example))
    return RichDocument(
        title=f"📖 /{spec.command}",
        subtitle=spec.description,
        blocks=(RichTable(headers=("Field", "Details"), rows=tuple(rows)),),
        footer_buttons=(
            (
                RichButton("« All Commands", callback_data="admhelp:home", style=STYLE_PRIMARY),
                RichButton("✖ Close", callback_data="adm:close", style=STYLE_DANGER),
            ),
        ),
    )
