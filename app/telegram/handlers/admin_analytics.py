"""Stage 6: Overview, Analytics & Universal Search handlers."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from aiogram.types import BufferedInputFile, CallbackQuery, Message

from app.database import EvaluationStatus, ImageValidationStatus
from app.matches import MatchLifecycleStatus, MatchOutcomeReason
from app.telegram.constants import STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.permissions import EffectiveAccess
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

ANALYTICS_WINDOWS = (
    ("today", "Today"),
    ("7d", "7 Days"),
    ("30d", "30 Days"),
    ("all", "All Time"),
)


IST = timezone(timedelta(hours=5, minutes=30))


def _window_cutoff_ts(window: str) -> float | None:
    now = time.time()
    if window == "today":
        dt = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
        return dt.timestamp()
    if window == "7d":
        return now - 7 * 86400
    if window == "30d":
        return now - 30 * 86400
    return None


def _iter_all_match_history(store: Any) -> list[Any]:
    if store is None:
        return []
    return list(store.list_match_history(limit=None, offset=0))


def compute_analytics_snapshot(
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    *,
    window: str = "all",
) -> dict[str, Any]:
    """Compute permission-filtered analytics strictly from actual recorded data."""
    cutoff = _window_cutoff_ts(window)
    stats = coordinator.store.get_stats_snapshot() if coordinator.store else {}
    hist = _iter_all_match_history(coordinator.store)
    filtered_hist = [
        h
        for h in hist
        if access.can_access_universe(h.universe_id)
        and (cutoff is None or h.completed_at >= cutoff)
    ]

    completed = sum(
        1
        for h in filtered_hist
        if h.outcome_reason in {MatchOutcomeReason.NORMAL_MATCHUP_COUNT, MatchOutcomeReason.NORMAL_COMBINED_SCORE}
    )
    draws = sum(1 for h in filtered_hist if h.outcome_reason is MatchOutcomeReason.NORMAL_DRAW)
    forfeited = sum(1 for h in filtered_hist if h.outcome_reason is MatchOutcomeReason.VOLUNTARY_FORFEITURE)
    inactivity = sum(1 for h in filtered_hist if h.outcome_reason is MatchOutcomeReason.INACTIVITY_VICTORY)
    abandoned = sum(1 for h in filtered_hist if h.outcome_reason is MatchOutcomeReason.MUTUAL_INACTIVITY_ABANDONMENT)
    terminated = sum(
        1
        for h in filtered_hist
        if h.outcome_reason in {MatchOutcomeReason.ADMINISTRATIVE_TERMINATION, MatchOutcomeReason.TECHNICAL_TERMINATION}
    )
    ranked = sum(1 for h in filtered_hist if h.game_mode == "ranked")
    friendly = sum(1 for h in filtered_hist if h.game_mode == "friendly")
    unique_players = len({p for h in filtered_hist for p in (h.player_1_id, h.player_2_id)})

    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
    ]
    total_chars = 0
    approved_chars = 0
    verified_art = 0
    for u in universes:
        chars = coordinator.db.list_characters(u.universe_id)
        total_chars += len(chars)
        approved_chars += sum(1 for c in chars if c.status is EvaluationStatus.APPROVED)
        verified_art += sum(1 for c in chars if c.image.status is ImageValidationStatus.VERIFIED)

    active_matches = sum(
        1
        for m in coordinator.manager._matches.values()
        if m.status is MatchLifecycleStatus.DRAFTING and access.can_access_universe(m.universe_id)
    )

    return {
        "window": window,
        "registered_players": int(stats.get("total_users", len(coordinator._player_names))),
        "known_groups": int(stats.get("group_chats", 0)),
        "active_matches": active_matches,
        "matches_in_window": len(filtered_hist),
        "completed": completed,
        "draws": draws,
        "forfeited": forfeited,
        "inactivity": inactivity,
        "abandoned": abandoned,
        "terminated": terminated,
        "ranked": ranked,
        "friendly": friendly,
        "unique_match_players": unique_players,
        "universes": len(universes),
        "total_characters": total_chars,
        "approved_characters": approved_chars,
        "verified_artwork": verified_art,
    }


def render_analytics_screen(
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    *,
    window: str = "all",
    include_audit: bool = True,
) -> RichDocument:
    snap = compute_analytics_snapshot(coordinator, access, window=window)
    window_label = dict(ANALYTICS_WINDOWS).get(window, "All Time")

    recent_audit: list[str] = []
    if include_audit and coordinator.store and access.has("overview.audit.view"):
        for row in coordinator.store.list_admin_audit_log(limit=5):
            recent_audit.append(f"• {row.get('action')} ({row.get('target_type')}:{row.get('target_id')})")

    blocks: list[Any] = [
        RichTable(
            headers=("Metric", "Value"),
            rows=(
                ("Registered Players", str(snap["registered_players"])),
                ("Known Groups", str(snap["known_groups"])),
                ("Active Matches", str(snap["active_matches"])),
                (f"Matches ({window_label})", f"{snap['matches_in_window']} (Ranked {snap['ranked']} / Friendly {snap['friendly']})"),
                (
                    "Outcomes",
                    f"Completed {snap['completed']} · Draws {snap['draws']} · Forfeited {snap['forfeited']} · "
                    f"Inactivity {snap['inactivity']} · Abandoned {snap['abandoned']} · Terminated {snap['terminated']}",
                ),
                ("Unique Players (Window)", str(snap["unique_match_players"])),
                ("Content Readiness", f"{snap['approved_characters']}/{snap['total_characters']} approved · {snap['verified_artwork']} verified art"),
            ),
        ),
    ]
    if recent_audit:
        blocks.append(RichExpandableQuote("\n".join(recent_audit), label="Recent Admin Actions"))

    win_row = tuple(
        RichButton(
            lbl,
            callback_data=f"adm:ov:win:{key}",
            style=STYLE_SUCCESS if key == window else None,
        )
        for key, lbl in ANALYTICS_WINDOWS
    )
    top_buttons: list[tuple[RichButton, ...]] = [
        win_row,
        (
            RichButton("🔍 Universal Search", callback_data="adm:ov:search", style=STYLE_PRIMARY),
            RichButton("📤 Export JSON", callback_data=f"adm:ov:export:{window}"),
        ),
    ]
    return RichDocument(
        title=f"📊 Analytics · {window_label}",
        subtitle="Computed strictly from recorded database state.",
        blocks=tuple(blocks),
        top_buttons=tuple(top_buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def run_universal_search(
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    query_txt: str,
) -> RichDocument:
    q = query_txt.strip().lower()
    hits: list[tuple[str, str]] = []
    if access.has("universes.view"):
        for u in coordinator.db.list_universes(active_only=False):
            if access.can_access_universe(u.universe_id) and (q in u.name.lower() or q in u.universe_id.lower()):
                hits.append(("Universe", f"{u.name} ({u.universe_id})"))
    if access.has("characters.view"):
        for u in coordinator.db.list_universes(active_only=False):
            if not access.can_access_universe(u.universe_id):
                continue
            for c in coordinator.db.list_characters(u.universe_id):
                if q in c.name.lower() or q in c.character_id.lower() or any(q in a.lower() for a in c.aliases):
                    hits.append(("Character", f"{c.name} ({c.character_id})"))
                    if len(hits) >= 15:
                        break
    if access.has("community.users.view") and coordinator.store:
        for usr in coordinator.store.list_known_users(limit=5, search=q):
            hits.append(("User", f"{usr['display_name']} ({usr['user_id']})"))
    if access.has("community.groups.view") and coordinator.store:
        for grp in coordinator.store.list_known_groups(limit=5, search=q):
            hits.append(("Group", f"{grp['title']} ({grp['chat_id']})"))

    return RichDocument(
        title=f"🔍 Universal Search · {query_txt[:24]}",
        subtitle=f"{len(hits)} match(es)",
        blocks=(
            RichTable(headers=("Type", "Result"), rows=tuple(hits[:15]))
            if hits
            else RichParagraph("No matching records found within your permissions."),
        ),
        footer_buttons=((RichButton("« Back to Analytics", callback_data="adm:stats", style=STYLE_PRIMARY),),),
    )


async def handle_analytics_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    if mode != "ov_search":
        return False
    uid = str(message.from_user.id)
    q = (message.text or "").strip()
    coordinator.clear_admin_input_state(uid)
    if not q:
        return True
    doc = run_universal_search(coordinator, access, q)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
    return True


async def handle_analytics_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    if action != "ov":
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id
    sub = args[0] if args else "win"

    if not access.has("overview.stats.view"):
        await answer_callback_safe(query, "⛔ Permission denied (overview.stats.view).", show_alert=True)
        return True

    if sub == "win":
        win = args[1] if len(args) > 1 and args[1] in dict(ANALYTICS_WINDOWS) else "all"
        doc = render_analytics_screen(
            coordinator,
            access,
            window=win,
            include_audit=(query.message.chat.type == "private"),
        )
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub == "search":
        coordinator.set_admin_input_state(actor_id, "ov_search", "")
        await send_message_safe(coordinator.bot, chat_id=chat_id, text="Send search text (character, universe, user, or group):")
        await answer_callback_safe(query)
        return True

    if sub == "export":
        win = args[1] if len(args) > 1 and args[1] in dict(ANALYTICS_WINDOWS) else "all"
        snap = compute_analytics_snapshot(coordinator, access, window=win)
        doc_file = BufferedInputFile(
            json.dumps(snap, indent=2).encode("utf-8"),
            filename=f"kayi_analytics_{win}.json",
        )
        await coordinator.bot.send_document(chat_id=chat_id, document=doc_file, caption=f"📊 Analytics export ({win})")
        coordinator.record_admin_audit(actor_id, "analytics_exported", target_type="analytics", target_id=win)
        await answer_callback_safe(query, "Exported.")
        return True

    return True
