"""Owner-only player statistics management service, Admin UI 2.0 screens, and direct commands."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from aiogram.types import Message

from app.persistence.models import PlayerStatAdjustment, PlayerStatsSummary
from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.handlers.admin_quick_core import (
    ResolvedTarget,
    _extract_text_mention_target,
    _lookup_known_username,
    _resolve_reply_target,
    resolve_target_user,
    split_command_args,
)
from app.telegram.identity import esc_html, format_user_identity, resolve_user_display_name
from app.telegram.permissions import EffectiveAccess
from app.telegram.rich_messages import (
    RichButton,
    RichDocument,
    RichParagraph,
    RichTable,
)
from app.telegram.safe_api import send_message_safe
from app.telegram.service import ArenaTelegramCoordinator

_USERNAME_TOKEN_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_NON_NEG_INT_RE = re.compile(r"^\d+$")
_SIGNED_INT_RE = re.compile(r"^[+-]?\d+$")


def is_strict_owner(coordinator: ArenaTelegramCoordinator, user_id: int | str | None) -> bool:
    """Return True strictly for the configured bot owner (never regular admins or moderators)."""
    if user_id is None:
        return False
    return bool(coordinator.config.is_owner(user_id))


def can_edit_player_stats(coordinator: ArenaTelegramCoordinator, user_id: int | str | None) -> bool:
    """Return True for the owner or active staff explicitly granted `community.stats.edit`."""
    if user_id is None:
        return False
    uid_str = str(user_id).strip()
    if not uid_str.lstrip("-").isdigit():
        return False
    from app.telegram.permissions import resolve_effective_access

    access = resolve_effective_access(coordinator.store, coordinator.config, int(uid_str))
    return access.has("community.stats.edit")


def parse_non_negative_int(token: str) -> int | None:
    raw = token.strip()
    if not _NON_NEG_INT_RE.match(raw):
        return None
    return int(raw)


def parse_signed_int(token: str) -> int | None:
    raw = token.strip()
    if not _SIGNED_INT_RE.match(raw):
        return None
    return int(raw)


def _stats_dict(stats: PlayerStatsSummary) -> dict[str, Any]:
    return {
        "victories": stats.victories,
        "defeats": stats.defeats,
        "draws": stats.draws,
        "battles_played": stats.battles_played,
        "win_rate_pct": round(stats.win_rate_pct, 2) if stats.win_rate_pct is not None else None,
        "is_customized": stats.is_customized,
    }


def get_displayed_and_genuine_stats(
    coordinator: ArenaTelegramCoordinator, player_id: str
) -> tuple[PlayerStatsSummary, PlayerStatsSummary]:
    """Return `(displayed_stats, genuine_stats)` for a player."""
    store = coordinator.store
    if store is None or not hasattr(store, "compute_player_statistics"):
        return PlayerStatsSummary(), PlayerStatsSummary()
    displayed = store.compute_player_statistics(player_id, game_mode="ranked", universe_id=None)
    if hasattr(store, "compute_genuine_player_statistics"):
        genuine = store.compute_genuine_player_statistics(player_id, game_mode="ranked", universe_id=None)
    else:
        genuine = store.compute_player_statistics(
            player_id, game_mode="ranked", universe_id=None, include_admin_adjustments=False
        )
    return displayed, genuine


def apply_owner_stats_mutation(
    coordinator: ArenaTelegramCoordinator,
    *,
    actor_id: str,
    target_id: str,
    mode: str,
    wins: int | None = None,
    losses: int | None = None,
    draws: int | None = None,
    reason: str = "",
) -> tuple[PlayerStatsSummary, PlayerStatsSummary, PlayerStatAdjustment | None]:
    """Apply a statistics adjustment (owner or `community.stats.edit`) and record an audit entry."""
    if not can_edit_player_stats(coordinator, actor_id):
        raise PermissionError("Permission denied (community.stats.edit).")
    store = coordinator.store
    if store is None or not hasattr(store, "apply_player_stats_mutation"):
        raise RuntimeError("Persistent store unavailable for player statistics adjustments.")

    prev_stats, new_stats, adj = store.apply_player_stats_mutation(
        target_id,
        mode=mode,
        wins=wins,
        losses=losses,
        draws=draws,
        updated_by=str(actor_id),
        reason=reason,
    )
    _, genuine = get_displayed_and_genuine_stats(coordinator, target_id)
    action_map = {
        "set": "player_stats_set",
        "add": "player_stats_add",
        "reset": "player_stats_reset",
        "restore": "player_stats_restored",
    }
    coordinator.record_admin_audit(
        str(actor_id),
        action_map.get(mode, f"player_stats_{mode}"),
        target_type="user",
        target_id=str(target_id),
        details={
            "previous": _stats_dict(prev_stats),
            "new": _stats_dict(new_stats),
            "genuine": _stats_dict(genuine),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
        },
    )
    return prev_stats, new_stats, adj


def format_stats_summary_line(stats: PlayerStatsSummary) -> str:
    rate = f"{stats.win_rate_pct:.1f}%" if stats.win_rate_pct is not None else "—"
    tag = " (Customized)" if stats.is_customized else ""
    return f"{stats.victories}W / {stats.defeats}L / {stats.draws}D · {stats.battles_played} battles · {rate}{tag}"


def render_user_stats_screen(coordinator: ArenaTelegramCoordinator, user_id: str) -> RichDocument:
    """Render the Admin UI 2.0 Owner Player Statistics Management screen."""
    displayed, genuine = get_displayed_and_genuine_stats(coordinator, user_id)
    uname = resolve_user_display_name(user_id, coordinator=coordinator)
    rate = f"{displayed.win_rate_pct:.1f}%" if displayed.win_rate_pct is not None else "—"
    status_label = "⚙️ Customized (Admin Adjustment)" if displayed.is_customized else "✅ Genuine Lifetime Record"

    rows = [
        ("Player", format_user_identity(user_id, coordinator=coordinator, show_id=True)),
        ("Telegram ID", f"<code>{esc_html(user_id)}</code>"),
        ("Status", esc_html(status_label)),
        ("Victories", f"<b>{displayed.victories}</b>"),
        ("Defeats", f"<b>{displayed.defeats}</b>"),
        ("Draws", f"<b>{displayed.draws}</b>"),
        ("Total Battles", f"<b>{displayed.battles_played}</b>"),
        ("Win Rate", f"<b>{rate}</b>"),
    ]
    blocks: list[Any] = [RichTable(headers=("Metric", "Value"), rows=tuple(rows), raw_html=True)]
    if displayed.is_customized:
        gen_rate = f"{genuine.win_rate_pct:.1f}%" if genuine.win_rate_pct is not None else "—"
        blocks.append(
            RichParagraph(
                f"Genuine Match Record: {genuine.victories}W / {genuine.defeats}L / {genuine.draws}D "
                f"({genuine.battles_played} battles · {gen_rate})",
            )
        )

    buttons: tuple[tuple[RichButton, ...], ...] = (
        (
            RichButton("✏️ Edit Victories", callback_data=f"adm:comm:ustats_edit:{user_id}:wins", style=STYLE_PRIMARY),
            RichButton("✏️ Edit Defeats", callback_data=f"adm:comm:ustats_edit:{user_id}:losses", style=STYLE_PRIMARY),
        ),
        (
            RichButton("✏️ Edit Draws", callback_data=f"adm:comm:ustats_edit:{user_id}:draws", style=STYLE_PRIMARY),
            RichButton("🛠 Edit All", callback_data=f"adm:comm:ustats_edit:{user_id}:all", style=STYLE_PRIMARY),
        ),
        (
            RichButton("🗑 Reset Statistics", callback_data=f"adm:comm:ustats_reset:{user_id}", style=STYLE_DANGER),
            RichButton("♻️ Restore Original", callback_data=f"adm:comm:ustats_rest:{user_id}", style=STYLE_SUCCESS),
        ),
    )
    return RichDocument(
        title="📊 Player Statistics",
        subtitle=f"Owner Controls · {uname}",
        blocks=tuple(blocks),
        top_buttons=buttons,
        footer_buttons=((RichButton("« Back", callback_data=f"adm:comm:uview:{user_id}", style=STYLE_PRIMARY),),),
    )


def render_user_stats_confirm(
    coordinator: ArenaTelegramCoordinator, user_id: str, *, confirm_mode: str
) -> RichDocument:
    """Render confirmation prompt for Reset or Restore statistics."""
    displayed, genuine = get_displayed_and_genuine_stats(coordinator, user_id)
    uname = resolve_user_display_name(user_id, coordinator=coordinator)
    if confirm_mode == "reset":
        return RichDocument(
            title="🗑 Reset Player Statistics?",
            subtitle=f"{uname} ({user_id})",
            blocks=(
                RichParagraph(
                    f"Current displayed record: {displayed.victories}W / {displayed.defeats}L / {displayed.draws}D.\n"
                    "This sets displayed Victories, Defeats, and Draws to 0 while preserving genuine match history.",
                ),
            ),
            top_buttons=(
                (
                    RichButton("Confirm Reset", callback_data=f"adm:comm:ustats_resetc:{user_id}", style=STYLE_DANGER),
                    RichButton("Cancel", callback_data=f"adm:comm:ustats:{user_id}", style=STYLE_PRIMARY),
                ),
            ),
        )
    return RichDocument(
        title="♻️ Restore Original Statistics?",
        subtitle=f"{uname} ({user_id})",
        blocks=(
            RichParagraph(
                f"Current displayed record: {displayed.victories}W / {displayed.defeats}L / {displayed.draws}D.\n"
                f"Genuine lifetime record: {genuine.victories}W / {genuine.defeats}L / {genuine.draws}D.\n"
                "This removes administrative adjustments and restores genuine lifetime results.",
            ),
        ),
        top_buttons=(
            (
                RichButton("Confirm Restore", callback_data=f"adm:comm:ustats_restc:{user_id}", style=STYLE_SUCCESS),
                RichButton("Cancel", callback_data=f"adm:comm:ustats:{user_id}", style=STYLE_PRIMARY),
            ),
        ),
    )


def resolve_stats_target(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    args: list[str],
    *,
    expected_num_args: int,
) -> tuple[ResolvedTarget | None, list[str], str | None]:
    """Resolve player target for owner stats commands, supporting omitted target on reply."""
    reply_target, reply_err = _resolve_reply_target(message, coordinator)
    if reply_target is not None and len(args) == expected_num_args:
        return reply_target, args, None

    if args and not args[0].isdigit() and not args[0].startswith("@"):
        tm = _extract_text_mention_target(message, coordinator)
        if tm is not None:
            return resolve_target_user(message, coordinator, args, require_target=True)
        tok = args[0].strip()
        if _USERNAME_TOKEN_RE.match(tok):
            t, err = _lookup_known_username(coordinator, tok)
            if err:
                return None, args, err
            if t is not None:
                if reply_target is not None and t.user_id != reply_target.user_id:
                    return (
                        None,
                        args,
                        "⚠️ Conflicting targets: explicit argument and replied message refer to different users.",
                    )
                return t, args[1:], None

    if reply_err and not args:
        return None, args, reply_err

    return resolve_target_user(message, coordinator, args, require_target=True)


async def _reply_usage(coordinator: ArenaTelegramCoordinator, chat_id: int | str, syntax: str, note: str = "") -> None:
    msg = f"⚠️ <b>Usage:</b> <code>{esc_html(syntax)}</code>\nReply to a player's message to omit <code>&lt;user&gt;</code>, or pass a Telegram ID / known username."
    if note:
        msg += f"\n{note}"
    await send_message_safe(coordinator.bot, chat_id=chat_id, text=msg)


async def _run_single_field_cmd(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    *,
    field: str,
    mode: str,
    syntax: str,
) -> None:
    if message.from_user is None or not can_edit_player_stats(coordinator, message.from_user.id):
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied (<code>community.stats.edit</code>).")
        return

    args = split_command_args(message.text)
    target, rest, err = resolve_stats_target(message, coordinator, args, expected_num_args=1)
    if err or target is None or len(rest) != 1:
        await _reply_usage(coordinator, message.chat.id, syntax, err or "")
        return

    val = parse_non_negative_int(rest[0]) if mode == "set" else parse_signed_int(rest[0])
    if val is None:
        detail = "Amount must be a non-negative integer." if mode == "set" else "Amount must be a signed integer (e.g. 5 or -3)."
        await _reply_usage(coordinator, message.chat.id, syntax, detail)
        return

    kwargs = {field: val}
    try:
        prev_s, new_s, _ = apply_owner_stats_mutation(
            coordinator,
            actor_id=str(message.from_user.id),
            target_id=target.user_id,
            mode=mode,
            reason=f"/{mode}{field}",
            **kwargs,
        )
    except ValueError as exc:
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=f"⚠️ {esc_html(str(exc))}")
        return

    await send_message_safe(
        coordinator.bot,
        chat_id=message.chat.id,
        text=(
            f"📊 <b>Statistics Updated</b> — {target.html_identity(coordinator)}\n"
            f"• Previous: <code>{esc_html(format_stats_summary_line(prev_s))}</code>\n"
            f"• New: <b>{esc_html(format_stats_summary_line(new_s))}</b>"
        ),
    )


async def cmd_owner_setwins(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_single_field_cmd(message, coordinator, field="wins", mode="set", syntax="/setwins <user> <amount>")


async def cmd_owner_setlosses(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_single_field_cmd(message, coordinator, field="losses", mode="set", syntax="/setlosses <user> <amount>")


async def cmd_owner_setdraws(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_single_field_cmd(message, coordinator, field="draws", mode="set", syntax="/setdraws <user> <amount>")


async def cmd_owner_addwins(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_single_field_cmd(message, coordinator, field="wins", mode="add", syntax="/addwins <user> <amount>")


async def cmd_owner_addlosses(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_single_field_cmd(message, coordinator, field="losses", mode="add", syntax="/addlosses <user> <amount>")


async def cmd_owner_adddraws(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_single_field_cmd(message, coordinator, field="draws", mode="add", syntax="/adddraws <user> <amount>")


async def cmd_owner_setstats(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    syntax = "/setstats <user> <wins> <losses> <draws>"
    if message.from_user is None or not can_edit_player_stats(coordinator, message.from_user.id):
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied (<code>community.stats.edit</code>).")
        return

    args = split_command_args(message.text)
    target, rest, err = resolve_stats_target(message, coordinator, args, expected_num_args=3)
    if err or target is None or len(rest) != 3:
        await _reply_usage(coordinator, message.chat.id, syntax, err or "")
        return

    w = parse_non_negative_int(rest[0])
    l = parse_non_negative_int(rest[1])
    d = parse_non_negative_int(rest[2])
    if w is None or l is None or d is None:
        await _reply_usage(coordinator, message.chat.id, syntax, "Wins, losses, and draws must all be non-negative integers.")
        return

    prev_s, new_s, _ = apply_owner_stats_mutation(
        coordinator,
        actor_id=str(message.from_user.id),
        target_id=target.user_id,
        mode="set",
        wins=w,
        losses=l,
        draws=d,
        reason="/setstats",
    )
    await send_message_safe(
        coordinator.bot,
        chat_id=message.chat.id,
        text=(
            f"📊 <b>Statistics Set</b> — {target.html_identity(coordinator)}\n"
            f"• Previous: <code>{esc_html(format_stats_summary_line(prev_s))}</code>\n"
            f"• New: <b>{esc_html(format_stats_summary_line(new_s))}</b>"
        ),
    )


async def _run_reset_or_restore_cmd(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    *,
    mode: str,
    syntax: str,
) -> None:
    if message.from_user is None or not can_edit_player_stats(coordinator, message.from_user.id):
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied (<code>community.stats.edit</code>).")
        return

    args = split_command_args(message.text)
    target, rest, err = resolve_stats_target(message, coordinator, args, expected_num_args=0)
    if err or target is None or rest:
        await _reply_usage(coordinator, message.chat.id, syntax, err or "")
        return

    prev_s, new_s, _ = apply_owner_stats_mutation(
        coordinator,
        actor_id=str(message.from_user.id),
        target_id=target.user_id,
        mode=mode,
        reason=f"/{'resetstats' if mode == 'reset' else 'restorestats'}",
    )
    title = "🗑 <b>Statistics Reset</b>" if mode == "reset" else "♻️ <b>Genuine Statistics Restored</b>"
    await send_message_safe(
        coordinator.bot,
        chat_id=message.chat.id,
        text=(
            f"{title} — {target.html_identity(coordinator)}\n"
            f"• Previous: <code>{esc_html(format_stats_summary_line(prev_s))}</code>\n"
            f"• New: <b>{esc_html(format_stats_summary_line(new_s))}</b>"
        ),
    )


async def cmd_owner_resetstats(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_reset_or_restore_cmd(message, coordinator, mode="reset", syntax="/resetstats <user>")


async def cmd_owner_restorestats(message: Message, coordinator: ArenaTelegramCoordinator, _access: EffectiveAccess) -> None:
    await _run_reset_or_restore_cmd(message, coordinator, mode="restore", syntax="/restorestats <user>")
