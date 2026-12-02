"""Dynamic Universe Management UI & handlers (Stage 3)."""

from __future__ import annotations

import re
from typing import Any

from aiogram.types import CallbackQuery, Message

from app.database import (
    EvaluationStatus,
    ImageValidationStatus,
    RARITY_TIERS,
)
from app.engine import MIN_POOL_SIZE
from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.media import UnsafeMediaURLError, validate_media_url
from app.telegram.permissions import EffectiveAccess
from app.telegram.rich_messages import (
    RichButton,
    RichCollapsibleSection,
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


def _universe_readiness(coordinator: ArenaTelegramCoordinator, universe_id: str) -> tuple[bool, list[str], dict[str, int]]:
    u = coordinator.db.get_universe(universe_id)
    chars = coordinator.db.list_characters(universe_id)
    approved = [c for c in chars if c.status is EvaluationStatus.APPROVED]
    verified_app = [c for c in approved if c.image.status is ImageValidationStatus.VERIFIED]
    latest_prod = coordinator.db.get_latest_published_version(
        universe_id, kind=coordinator.config.dataset_kind
    )
    issues: list[str] = []
    if len(approved) < u.min_pool_size:
        issues.append(f"Approved {len(approved)}/{u.min_pool_size} minimum pool")
    if len(verified_app) < len(approved):
        issues.append(f"{len(approved) - len(verified_app)} approved character(s) missing verified artwork")
    if not latest_prod:
        issues.append("No published dataset yet")
    rarity_counts = {r: sum(1 for c in chars if c.rarity == r) for r in RARITY_TIERS}
    return len(issues) == 0, issues, rarity_counts


def render_universes_home(
    coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> RichDocument:
    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
    ]
    rows: list[tuple[str, str]] = []
    buttons: list[tuple[RichButton, ...]] = []
    if access.has("universes.create"):
        buttons.append(
            (RichButton("+ Create Universe", callback_data="adm:u2:create", style=STYLE_SUCCESS),)
        )
    for u in universes:
        meta = coordinator.store.get_universe_metadata(u.universe_id) if coordinator.store else {"emoji": "🌌", "is_archived": False}
        chars = coordinator.db.list_characters(u.universe_id)
        ready, _issues, _rc = _universe_readiness(coordinator, u.universe_id)
        st = "Archived" if meta.get("is_archived") else ("Active" if u.active else "Inactive")
        rows.append((f"{meta.get('emoji', '🌌')} {u.name}", f"{st} · {len(chars)} chars · {'Ready' if ready else 'Needs setup'}"))
        buttons.append(
            (RichButton(f"{meta.get('emoji', '🌌')} {u.name}", callback_data=f"adm:u2:view:{u.universe_id}"),)
        )
    return RichDocument(
        title="🌐 Universe Management",
        subtitle="Create, configure, archive, and inspect universe readiness.",
        blocks=(
            RichTable(headers=("Universe", "Status"), rows=tuple(rows))
            if rows
            else RichParagraph("No universes accessible."),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_universe_detail(
    coordinator: ArenaTelegramCoordinator, universe_id: str, access: EffectiveAccess
) -> RichDocument:
    u = coordinator.db.get_universe(universe_id)
    meta = coordinator.store.get_universe_metadata(universe_id) if coordinator.store else {
        "aliases": [], "emoji": "🌌", "artwork_url": "", "canon_guidelines": "",
        "ranked_enabled": True, "friendly_enabled": True, "is_archived": False,
    }
    ready, issues, rarity_counts = _universe_readiness(coordinator, universe_id)
    is_arch = bool(meta.get("is_archived", False))
    rarity_txt = " · ".join(f"{r}: {rarity_counts[r]}" for r in RARITY_TIERS)
    weights_txt = " · ".join(f"{r}: {u.rarity_weights[r]:g}" for r in RARITY_TIERS)

    top_buttons: list[tuple[RichButton, ...]] = []
    if access.has("universes.edit", universe_id=universe_id):
        top_buttons.append(
            (
                RichButton(
                    "⏸ Deactivate" if u.active else "✅ Activate",
                    callback_data=f"adm:utog:{universe_id}",
                    style=STYLE_DANGER if u.active else STYLE_SUCCESS,
                ),
                RichButton("✏️ Rename", callback_data=f"adm:u2:rename:{universe_id}"),
                RichButton("😀 Emoji", callback_data=f"adm:u2:emoji:{universe_id}"),
            )
        )
        top_buttons.append(
            (
                RichButton("🏷️ Aliases", callback_data=f"adm:u2:aliases:{universe_id}"),
                RichButton("📜 Guidelines", callback_data=f"adm:u2:guide:{universe_id}"),
                RichButton("🖼️ Artwork", callback_data=f"adm:u2:art:{universe_id}"),
            )
        )
        top_buttons.append(
            (
                RichButton(
                    f"🏆 Ranked: {'ON' if meta.get('ranked_enabled', True) else 'OFF'}",
                    callback_data=f"adm:u2:ranked:{universe_id}",
                    style=STYLE_SUCCESS if meta.get("ranked_enabled", True) else None,
                ),
                RichButton(
                    f"🤝 Friendly: {'ON' if meta.get('friendly_enabled', True) else 'OFF'}",
                    callback_data=f"adm:u2:friendly:{universe_id}",
                    style=STYLE_SUCCESS if meta.get("friendly_enabled", True) else None,
                ),
            )
        )
        top_buttons.append(
            (
                RichButton("⚖️ Rarity Weights", callback_data=f"adm:u2:weights:{universe_id}"),
                RichButton(f"🎯 Min Pool ({u.min_pool_size})", callback_data=f"adm:u2:pool:{universe_id}"),
            )
        )
    if access.has("characters.create", universe_id=universe_id):
        top_buttons.append(
            (
                RichButton("+ Add Character", callback_data=f"adm:chwiz:start:{universe_id}", style=STYLE_SUCCESS),
                RichButton("📥 Bulk & Export", callback_data="adm:blk:home"),
            )
        )
    if access.has("universes.archive", universe_id=universe_id):
        top_buttons.append(
            (
                RichButton(
                    "♻️ Restore Universe" if is_arch else "🗄️ Archive Universe",
                    callback_data=f"adm:u2:{'unarch' if is_arch else 'arch'}:{universe_id}",
                    style=STYLE_SUCCESS if is_arch else STYLE_DANGER,
                ),
            )
        )

    blocks: list[Any] = [
        RichTable(
            headers=("Property", "Value"),
            rows=(
                ("Aliases", ", ".join(meta.get("aliases", [])) or "—"),
                ("Readiness", "Ready" if ready else "; ".join(issues)),
                ("Roster", rarity_txt),
                ("Weights", weights_txt),
            ),
        ),
        RichExpandableQuote(
            meta.get("canon_guidelines") or "No canon guidelines set.",
            label="Canon & Incarnation Guidelines",
        ),
    ]
    cfg_rows = [row for row in top_buttons if not any("Archive" in b.text or "Restore" in b.text for b in row)]
    danger_rows = [row for row in top_buttons if any("Archive" in b.text or "Restore" in b.text for b in row)]
    if cfg_rows:
        blocks.append(
            RichCollapsibleSection(
                summary="Configuration & Roster",
                expanded=True,
                embedded_buttons=tuple(cfg_rows),
            )
        )
    if danger_rows:
        blocks.append(
            RichCollapsibleSection(
                summary="Archive & Availability",
                expanded=False,
                embedded_buttons=tuple(danger_rows),
            )
        )
    return RichDocument(
        title=f"{meta.get('emoji', '🌌')} {u.name}",
        subtitle=f"ID: {u.universe_id} · {'Archived' if is_arch else ('Active' if u.active else 'Inactive')}",
        blocks=tuple(blocks),
        footer_buttons=(
            (
                RichButton("« All Universes", callback_data="adm:univ", style=STYLE_PRIMARY),
                RichButton("« Admin", callback_data="adm:dash", style=STYLE_PRIMARY),
            ),
        ),
    )


async def handle_universes_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    if not mode.startswith("u2_"):
        return False
    uid = str(message.from_user.id)
    text = (message.text or "").strip()
    if not text:
        return True

    sub = mode[3:]
    if sub == "create":
        if not access.has("universes.create"):
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
            return True
        name = text[:60]
        univ_id = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:32]
        if not univ_id:
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⚠️ Enter a valid alphanumeric universe name.")
            return True
        try:
            u = coordinator.db.create_universe(univ_id, name, active=False)
        except Exception as exc:
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=f"⚠️ {esc(str(exc))}")
            return True
        if coordinator.store:
            coordinator.store.save_universe_metadata(u.universe_id)
        coordinator.clear_admin_input_state(uid)
        coordinator.record_admin_audit(uid, "universe_created", target_type="universe", target_id=u.universe_id)
        doc = render_universe_detail(coordinator, u.universe_id, access)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    univ_id = target_id
    if not access.has("universes.edit", universe_id=univ_id):
        coordinator.clear_admin_input_state(uid)
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
        return True

    if sub == "rename":
        coordinator.db.rename_universe(univ_id, text[:60])
    elif sub == "emoji" and coordinator.store:
        coordinator.store.save_universe_metadata(univ_id, emoji=text[:8])
    elif sub == "aliases" and coordinator.store:
        aliases = [a.strip() for a in text.split(",") if a.strip()]
        coordinator.store.save_universe_metadata(univ_id, aliases=aliases)
    elif sub == "guide" and coordinator.store:
        coordinator.store.save_universe_metadata(univ_id, canon_guidelines=text[:1500])
    elif sub == "art" and coordinator.store:
        try:
            safe_url = validate_media_url(text, resolve_dns=False)
        except UnsafeMediaURLError as exc:
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=f"⚠️ Unsafe URL: {esc(str(exc))}")
            return True
        coordinator.store.save_universe_metadata(univ_id, artwork_url=safe_url)
    elif sub == "pool":
        try:
            pool_sz = int(text)
            coordinator.db.update_universe_pool_size(univ_id, pool_sz)
        except Exception as exc:
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=f"⚠️ {esc(str(exc))}")
            return True
    elif sub == "weights":
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]
        if len(nums) != len(RARITY_TIERS):
            await send_message_safe(
                coordinator.bot,
                chat_id=message.chat.id,
                text=f"⚠️ Send {len(RARITY_TIERS)} positive numbers for {', '.join(RARITY_TIERS)}.",
            )
            return True
        try:
            coordinator.db.update_universe_weights(
                univ_id, {r: nums[i] for i, r in enumerate(RARITY_TIERS)}
            )
        except Exception as exc:
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=f"⚠️ {esc(str(exc))}")
            return True

    coordinator.clear_admin_input_state(uid)
    coordinator.record_admin_audit(uid, f"universe_{sub}_updated", target_type="universe", target_id=univ_id)
    doc = render_universe_detail(coordinator, univ_id, access)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
    return True


async def handle_universes_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    if action != "u2":
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id
    sub = args[0] if args else "home"

    if sub == "create":
        if not access.has("universes.create"):
            await answer_callback_safe(query, "⛔ Permission denied (universes.create).", show_alert=True)
            return True
        coordinator.set_admin_input_state(actor_id, "u2_create", "")
        await send_message_safe(coordinator.bot, chat_id=chat_id, text="Send the new universe name (e.g., Bleach):")
        await answer_callback_safe(query)
        return True

    if len(args) < 2:
        return True
    univ_id = args[1]

    if sub == "view":
        if not access.has("universes.view", universe_id=univ_id):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        doc = render_universe_detail(coordinator, univ_id, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub in {"rename", "emoji", "aliases", "guide", "art", "pool", "weights"}:
        if not access.has("universes.edit", universe_id=univ_id):
            await answer_callback_safe(query, "⛔ Permission denied (universes.edit).", show_alert=True)
            return True
        prompts = {
            "rename": "Send the new universe display name:",
            "emoji": "Send the new universe emoji:",
            "aliases": "Send comma-separated universe aliases:",
            "guide": "Send canon & incarnation guidelines:",
            "art": "Send an HTTPS universe artwork URL:",
            "pool": f"Send minimum pool size (integer >= {MIN_POOL_SIZE}):",
            "weights": f"Send {len(RARITY_TIERS)} space-separated weights for {', '.join(RARITY_TIERS)}:",
        }
        coordinator.set_admin_input_state(actor_id, f"u2_{sub}", univ_id)
        await send_message_safe(coordinator.bot, chat_id=chat_id, text=prompts[sub])
        await answer_callback_safe(query)
        return True

    if sub in {"ranked", "friendly"}:
        if not access.has("universes.edit", universe_id=univ_id):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        if coordinator.store:
            cur = coordinator.store.get_universe_metadata(univ_id)
            key = "ranked_enabled" if sub == "ranked" else "friendly_enabled"
            coordinator.store.save_universe_metadata(univ_id, **{key: not bool(cur.get(key, True))})
        coordinator.record_admin_audit(actor_id, f"universe_{sub}_toggled", target_type="universe", target_id=univ_id)
        doc = render_universe_detail(coordinator, univ_id, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if sub in {"arch", "unarch"}:
        if not access.has("universes.archive", universe_id=univ_id):
            await answer_callback_safe(query, "⛔ Permission denied (universes.archive).", show_alert=True)
            return True
        arch = sub == "arch"
        if coordinator.store:
            coordinator.store.save_universe_metadata(univ_id, is_archived=arch)
        if arch:
            coordinator.db.set_universe_active(univ_id, False)
        coordinator.record_admin_audit(
            actor_id, "universe_archived" if arch else "universe_restored", target_type="universe", target_id=univ_id
        )
        doc = render_universe_detail(coordinator, univ_id, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query, "Archived." if arch else "Restored.")
        return True

    return True
