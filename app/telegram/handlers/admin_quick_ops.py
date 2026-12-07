"""Content, Bulk/Media, Matches/Groups, Communication, and System quick admin commands."""

from __future__ import annotations

import json
import platform
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aiogram.types import BufferedInputFile, Message

from app.database import EvaluationStatus, ImageMetadata, ImageValidationStatus, generate_dataset_version
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.handlers.admin_bulk import (
    _send_doc_bytes,
    build_chatgpt_starter_kit_zip,
    build_export_payload,
    build_import_template,
    compute_publication_diff,
    export_csv_bytes,
)
from app.telegram.handlers.admin_media_matches import (
    _load_media_job,
    _run_universe_media_sync,
    _save_media_job,
)
from app.telegram.handlers.admin_quick_core import create_quick_confirmation, split_command_args
from app.telegram.handlers.admin_system import _to_ist
from app.telegram.identity import esc_html, format_user_identity
from app.telegram.permissions import EffectiveAccess, resolve_effective_access
from app.telegram.safe_api import send_message_safe, send_rich_message_safe
from app.telegram.service import ArenaTelegramCoordinator


def _is_group(message: Message) -> bool:
    return getattr(message.chat, "type", "private") in {"group", "supergroup"}


async def _private_gate(message: Message, coordinator: ArenaTelegramCoordinator, cmd: str) -> bool:
    if _is_group(message) and not coordinator.is_admin_group_allowed(message.chat.id):
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"🔒 Use <code>/{esc_html(cmd)}</code> in private chat or an owner-authorized admin group.",
        )
        return False
    return True


async def _reply(coordinator: ArenaTelegramCoordinator, chat_id: int | str, text: str, **kwargs: Any) -> None:
    await send_message_safe(coordinator.bot, chat_id=chat_id, text=text, **kwargs)


def resolve_character_query(
    coordinator: ArenaTelegramCoordinator,
    query_str: str,
    *,
    allowed_universes: set[str] | frozenset[str] | None = None,
) -> tuple[list[Any], list[str]]:
    """Resolve character query using 6-tier priority, filtered by allowed_universes.

    Returns (matches, fuzzy_suggestions).
    """
    import difflib

    q = query_str.strip()
    if not q:
        return [], []

    all_chars = [
        ch
        for u in coordinator.db.list_universes(active_only=False)
        if allowed_universes is None or u.universe_id in allowed_universes
        for ch in coordinator.db.list_characters(u.universe_id)
    ]
    if not all_chars:
        return [], []

    ql = q.lower()
    # 1. Exact stable ID
    exact_id = [ch for ch in all_chars if ch.character_id.lower() == ql]
    if exact_id:
        return exact_id, []
    # 2. Exact normalized full name
    exact_name = [ch for ch in all_chars if ch.name.strip().lower() == ql]
    if exact_name:
        return exact_name, []
    # 3. Exact normalized alias
    exact_alias = [ch for ch in all_chars if any(a.strip().lower() == ql for a in ch.aliases)]
    if exact_alias:
        return exact_alias, []
    # 4. Unique complete name-token or name-prefix match
    token_or_prefix = [
        ch
        for ch in all_chars
        if ql in ch.name.lower().split() or ch.name.lower().startswith(ql + " ")
    ]
    if len(token_or_prefix) == 1:
        return token_or_prefix, []
    if len(token_or_prefix) > 1:
        return token_or_prefix, []
    # 5. Partial substring matches
    partial = [
        ch
        for ch in all_chars
        if ql in ch.character_id.lower()
        or ql in ch.name.lower()
        or any(ql in a.lower() for a in ch.aliases)
    ]
    if partial:
        return partial, []
    # 6. Fuzzy suggestions
    name_map = {ch.name.lower(): ch.name for ch in all_chars}
    close = difflib.get_close_matches(ql, list(name_map.keys()), n=5, cutoff=0.55)
    return [], [name_map[k] for k in close]


def _find_character_matches(coordinator: ArenaTelegramCoordinator, query_str: str) -> list[Any]:
    matches, _ = resolve_character_query(coordinator, query_str)
    return matches


def _find_character(coordinator: ArenaTelegramCoordinator, query_str: str):
    matches = _find_character_matches(coordinator, query_str)
    return matches[0] if len(matches) == 1 else None


# ---------------------------------------------------------------------------
# Content Commands
# ---------------------------------------------------------------------------


async def cmd_quick_charinfo(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "charinfo"):
        return
    if not access.has("characters.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>characters.view</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/charinfo &lt;id|name&gt;</code>")
        return
    ch = _find_character(coordinator, " ".join(args))
    if ch is None:
        await _reply(coordinator, message.chat.id, "❌ Character not found.")
        return
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    archived = coordinator.store.get_character_archive_state(ch.character_id) if coordinator.store else False
    pub_info = coordinator.public_info_map.get(ch.character_id)
    desc_status = "Published" if (pub_info and pub_info.approved) else ("Staged" if pub_info and pub_info.draft_description else "Missing")
    fit_map = ch.fit or {}
    fits = " · ".join(f"{r[:3]}={fit_map.get(r, 0)}" for r in SCORING_ROLES) if fit_map else "Unset"
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"🧬 <b>{esc_html(ch.name)}</b> (<code>{esc_html(ch.character_id)}</code>)\n"
            f"• Universe: <code>{esc_html(ch.universe_id)}</code> · {esc_html(ch.canonical_version)}\n"
            f"• Status: <code>{esc_html(ch.status.value)}</code>{' (Archived)' if archived else ''}\n"
            f"• Rarity / Power: {esc_html(ch.rarity)} · Power <b>{ch.power if ch.power is not None else '—'}</b>\n"
            f"• Fits: {esc_html(fits)}\n"
            f"• Artwork: <code>{esc_html(ch.image.status.value)}</code> | Desc: <b>{esc_html(desc_status)}</b>"
        ),
    )


async def cmd_quick_addchar(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "addchar"):
        return
    if not access.has("characters.create"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>characters.create</code>).")
        return
    raw = " ".join(split_command_args(message.text))
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 2 or not parts[0]:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/addchar &lt;universe&gt; &lt;id&gt; | &lt;name&gt; | [rarity] | [power]</code>")
        return
    head = parts[0].split()
    if len(head) < 2:
        await _reply(coordinator, message.chat.id, "❌ Provide both <code>&lt;universe&gt;</code> and <code>&lt;id&gt;</code> before <code>|</code>.")
        return
    univ_id, cid = head[0].lower(), head[1].lower()
    if not access.can_access_universe(univ_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    name = parts[1]
    rarity = parts[2] if len(parts) >= 3 and parts[2] else "Rare"
    power = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 3
    if not (1 <= power <= 5):
        await _reply(coordinator, message.chat.id, "❌ Power must be between 1 and 5.")
        return
    try:
        ch = coordinator.db.add_character(
            character_id=cid,
            universe_id=univ_id,
            name=name,
            canonical_version="Canon",
            rarity=rarity,
            power=power,
            fit={r: 3 for r in SCORING_ROLES},
            status=EvaluationStatus.DRAFT,
        )
    except Exception as exc:
        await _reply(coordinator, message.chat.id, f"❌ Could not create character: {esc_html(exc)}")
        return
    coordinator.record_admin_audit(str(message.from_user.id), "char_created", target_type="character", target_id=ch.character_id)
    await _reply(coordinator, message.chat.id, f"✅ Staged draft character <b>{esc_html(ch.name)}</b> (<code>{esc_html(ch.character_id)}</code>) in <code>{esc_html(univ_id)}</code>.")


async def cmd_quick_toggle_char(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, enable: bool
) -> None:
    cmd = "enablechar" if enable else "disablechar"
    perm = "characters.approve" if enable else "characters.archive"
    if not await _private_gate(message, coordinator, cmd):
        return
    if not access.has(perm):
        await _reply(coordinator, message.chat.id, f"⛔ Permission denied (<code>{perm}</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, f"❌ Usage: <code>/{cmd} &lt;char_id&gt;</code>")
        return
    ch = _find_character(coordinator, " ".join(args))
    if ch is None:
        await _reply(coordinator, message.chat.id, "❌ Character not found.")
        return
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    actor_id = str(message.from_user.id)
    if enable:
        if coordinator.store:
            coordinator.store.save_character_archive_state(ch.character_id, False, updated_by=actor_id)
        if ch.status != EvaluationStatus.APPROVED:
            if ch.status == EvaluationStatus.DRAFT:
                coordinator.db.submit_for_review(ch.character_id, submitted_by=actor_id)
            coordinator.db.approve_character(ch.character_id, approved_by=actor_id)
        coordinator.record_admin_audit(actor_id, "char_enabled", target_type="character", target_id=ch.character_id)
        await _reply(coordinator, message.chat.id, f"✅ Enabled <b>{esc_html(ch.name)}</b> (<code>{esc_html(ch.character_id)}</code>).")
    else:
        if coordinator.store:
            coordinator.store.save_character_archive_state(ch.character_id, True, updated_by=actor_id)
        coordinator.record_admin_audit(actor_id, "char_disabled", target_type="character", target_id=ch.character_id)
        await _reply(coordinator, message.chat.id, f"🗄️ Disabled/archived <b>{esc_html(ch.name)}</b> (<code>{esc_html(ch.character_id)}</code>).")


async def cmd_quick_setdesc(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "setdesc"):
        return
    if not access.has("descriptions.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>descriptions.edit</code>).")
        return
    raw = " ".join(split_command_args(message.text))
    if "|" not in raw:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/setdesc &lt;char_id&gt; | &lt;description&gt;</code>")
        return
    cid_raw, desc = [p.strip() for p in raw.split("|", 1)]
    ch = _find_character(coordinator, cid_raw)
    if ch is None:
        await _reply(coordinator, message.chat.id, "❌ Character not found.")
        return
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    if not desc or len(desc) > 900:
        await _reply(coordinator, message.chat.id, "❌ Description must be 1–900 characters.")
        return
    actor_id = str(message.from_user.id)
    if coordinator.store:
        st = coordinator.store.get_character_description_state(ch.character_id)
        coordinator.store.save_character_description_state(
            ch.character_id,
            draft_text=desc,
            published_text=str(st.get("published_text", "")) if st else "",
            approved=bool(st.get("approved", False)) if st else False,
            updated_by=actor_id,
        )
    coordinator.record_admin_audit(actor_id, "char_desc_draft", target_type="character", target_id=ch.character_id)
    await _reply(coordinator, message.chat.id, f"✏️ Staged description draft for <b>{esc_html(ch.name)}</b> (<code>{esc_html(ch.character_id)}</code>).")


async def cmd_quick_publishdesc(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "publishdesc"):
        return
    if not access.has("descriptions.publish"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>descriptions.publish</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/publishdesc &lt;char_id&gt;</code>")
        return
    ch = _find_character(coordinator, " ".join(args))
    if ch is None:
        await _reply(coordinator, message.chat.id, "❌ Character not found.")
        return
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    st = coordinator.store.get_character_description_state(ch.character_id) if coordinator.store else None
    info = coordinator.public_info_map.get(ch.character_id)
    txt = ((st.get("draft_text") if st else "") or (info.draft_description if info else "")).strip()
    if not txt:
        await _reply(coordinator, message.chat.id, "❌ No staged description draft found for this character.")
        return
    actor_id = str(message.from_user.id)
    if coordinator.store:
        coordinator.store.save_character_description_state(
            ch.character_id,
            draft_text=txt,
            published_text=txt,
            approved=True,
            updated_by=actor_id,
            published_at=ch.updated_at,
        )
    coordinator.apply_published_description(ch.character_id, txt, approved=True)
    coordinator.record_admin_audit(actor_id, "char_desc_published", target_type="character", target_id=ch.character_id)
    await _reply(coordinator, message.chat.id, f"🚀 Published description for <b>{esc_html(ch.name)}</b>.")


async def cmd_quick_setart(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
    from app.telegram.media import replace_character_artwork

    if not await _private_gate(message, coordinator, "setart"):
        return
    if not access.has("media.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>media.edit</code>).")
        return
    raw_text = message.text or getattr(message, "caption", None) or ""
    args = split_command_args(raw_text)
    reply_msg = getattr(message, "reply_to_message", None)
    media_source = reply_msg or message
    photo_list = getattr(media_source, "photo", None)
    doc_obj = getattr(media_source, "document", None)
    has_media = bool(
        photo_list
        or (
            doc_obj is not None
            and str(getattr(doc_obj, "mime_type", "") or "").startswith("image/")
        )
    )

    tg_file_id = ""
    tg_unique_id = ""
    url_or_file_id = ""
    char_query = ""
    if has_media:
        char_query = " ".join(args).strip()
        if photo_list:
            tg_file_id = str(photo_list[-1].file_id)
            tg_unique_id = str(getattr(photo_list[-1], "file_unique_id", "") or "")
        elif doc_obj is not None:
            tg_file_id = str(doc_obj.file_id)
            tg_unique_id = str(getattr(doc_obj, "file_unique_id", "") or "")
    elif len(args) >= 2:
        last = args[-1].strip()
        if last.startswith(("http://", "https://")) or (len(last) >= 12 and ":" not in last):
            url_or_file_id = last
            char_query = " ".join(args[:-1]).strip()

    if not char_query or (not has_media and not url_or_file_id):
        await _reply(
            coordinator,
            message.chat.id,
            "❌ Usage:\n"
            "• Reply to a photo/image document with <code>/setart &lt;name or id&gt;</code>\n"
            "• <code>/setart &lt;name or id&gt; &lt;url|file_id&gt;</code>",
        )
        return

    allowed_univs = (
        None
        if access.is_owner or access.universe_scope != "selected"
        else set(access.allowed_universes)
    )
    matches, suggestions = resolve_character_query(
        coordinator, char_query, allowed_universes=allowed_univs
    )
    if not matches:
        hint = (
            f"\nDid you mean: {', '.join(f'<code>{esc_html(s)}</code>' for s in suggestions)}?"
            if suggestions
            else ""
        )
        await _reply(coordinator, message.chat.id, f"❌ No character matched <code>{esc_html(char_query)}</code>.{hint}")
        return

    actor_id = str(message.from_user.id)
    if len(matches) > 1:
        import uuid as _uuid

        pick_id = _uuid.uuid4().hex[:6]
        pending = getattr(coordinator, "_pending_setart", None)
        if pending is None:
            pending = {}
            coordinator._pending_setart = pending
        picked_list = matches[:10]
        pending[actor_id] = {
            "pick_id": pick_id,
            "chat_id": str(message.chat.id),
            "candidates": [ch.character_id for ch in picked_list],
            "url_or_file_id": url_or_file_id,
            "telegram_file_id": tg_file_id,
            "telegram_file_unique_id": tg_unique_id,
        }
        rows = [
            [
                InlineKeyboardButton(
                    text=f"{ch.name} ({ch.universe_id})",
                    callback_data=f"adm:setartp:{pick_id}:{idx}",
                )
            ]
            for idx, ch in enumerate(picked_list)
        ]
        rows.append([InlineKeyboardButton(text="✖ Cancel", callback_data=f"adm:setartc:{pick_id}")])
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"🔎 Multiple characters matched <b>{esc_html(char_query)}</b>. Choose the target:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        return

    ch = matches[0]
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    res = await replace_character_artwork(
        coordinator,
        ch,
        actor_id=actor_id,
        url_or_file_id=url_or_file_id,
        telegram_file_id=tg_file_id,
        telegram_file_unique_id=tg_unique_id,
    )
    if res.ok:
        coordinator.record_admin_audit(actor_id, "char_art_set", target_type="character", target_id=ch.character_id)
    await _reply(coordinator, message.chat.id, res.message)


async def cmd_quick_setpower(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "setpower"):
        return
    if not access.has("characters.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>characters.edit</code>).")
        return
    args = split_command_args(message.text)
    if len(args) < 2 or not args[1].isdigit():
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/setpower &lt;char_id&gt; &lt;1-5&gt;</code>")
        return
    power = int(args[1])
    if not (1 <= power <= 5):
        await _reply(coordinator, message.chat.id, "❌ Power must be between 1 and 5.")
        return
    ch = _find_character(coordinator, args[0])
    if ch is None:
        await _reply(coordinator, message.chat.id, "❌ Character not found.")
        return
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    if ch.status is not EvaluationStatus.DRAFT:
        coordinator.db.reopen_to_draft(ch.character_id)
    base_fit = dict(ch.fit) if ch.fit else {r: 3 for r in SCORING_ROLES}
    coordinator.db.update_character_evaluation(ch.character_id, power=power, fit=base_fit)
    coordinator.invalidate_character_cache(ch.character_id)
    coordinator.record_admin_audit(str(message.from_user.id), "char_power_staged", target_type="character", target_id=ch.character_id, details={"power": power})
    await _reply(coordinator, message.chat.id, f"⚡ Staged power <b>{power}</b> for <b>{esc_html(ch.name)}</b> (active published snapshots preserved).")


async def cmd_quick_setfit(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "setfit"):
        return
    if not access.has("characters.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>characters.edit</code>).")
        return
    args = split_command_args(message.text)
    if len(args) < 2:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/setfit &lt;char_id&gt; &lt;role=val ...&gt;</code>")
        return
    ch = _find_character(coordinator, args[0])
    if ch is None:
        await _reply(coordinator, message.chat.id, "❌ Character not found.")
        return
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    new_fit = dict(ch.fit) if ch.fit else {r: 3 for r in SCORING_ROLES}
    role_lookup = {r.lower(): r for r in SCORING_ROLES}
    role_lookup.update({r[:3].lower(): r for r in SCORING_ROLES})
    updated_pairs: list[str] = []
    for tok in args[1:]:
        if "=" not in tok:
            await _reply(coordinator, message.chat.id, f"❌ Invalid token <code>{esc_html(tok)}</code>. Use <code>role=1..5</code>.")
            return
        rk, rv = tok.split("=", 1)
        canonical_role = role_lookup.get(rk.strip().lower())
        if canonical_role is None or not rv.strip().isdigit() or not (1 <= int(rv.strip()) <= 5):
            await _reply(coordinator, message.chat.id, f"❌ Invalid role/value <code>{esc_html(tok)}</code>.")
            return
        new_fit[canonical_role] = int(rv.strip())
        updated_pairs.append(f"{canonical_role[:3]}={rv.strip()}")
    if ch.status is not EvaluationStatus.DRAFT:
        coordinator.db.reopen_to_draft(ch.character_id)
    coordinator.db.update_character_evaluation(ch.character_id, power=ch.power, fit=new_fit)
    coordinator.invalidate_character_cache(ch.character_id)
    coordinator.record_admin_audit(str(message.from_user.id), "char_fit_staged", target_type="character", target_id=ch.character_id, details={"fit": updated_pairs})
    await _reply(coordinator, message.chat.id, f"🎯 Staged fit updates ({esc_html(', '.join(updated_pairs))}) for <b>{esc_html(ch.name)}</b> (active published snapshots preserved).")


async def cmd_quick_universes(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "universes"):
        return
    if not access.has("universes.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>universes.view</code>).")
        return
    lines = ["🌐 <b>Universes</b>", ""]
    for u in coordinator.db.list_universes(active_only=False):
        if not access.can_access_universe(u.universe_id):
            continue
        chars = coordinator.db.list_characters(universe_id=u.universe_id)
        lines.append(f"• <b>{esc_html(u.name)}</b> (<code>{esc_html(u.universe_id)}</code>) — {'Active' if u.active else 'Inactive'} · {len(chars)} chars")
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_universeinfo(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "universeinfo"):
        return
    if not access.has("universes.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>universes.view</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/universeinfo &lt;id&gt;</code>")
        return
    uid = args[0].strip().lower()
    if not access.can_access_universe(uid):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    try:
        coordinator.db.get_universe(uid)
    except Exception:
        await _reply(coordinator, message.chat.id, f"⚠️ Unknown universe: <code>{esc_html(uid)}</code>")
        return
    try:
        u = coordinator.db.get_universe(uid)
    except Exception:
        await _reply(coordinator, message.chat.id, "❌ Universe not found.")
        return
    chars = coordinator.db.list_characters(universe_id=uid)
    appr = sum(1 for c in chars if c.status is EvaluationStatus.APPROVED)
    latest = coordinator.db.get_latest_published_version(uid, kind=DatasetKind.PRODUCTION)
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"🌐 <b>{esc_html(u.name)}</b> (<code>{esc_html(u.universe_id)}</code>)\n"
            f"• Status: <b>{'Active' if u.active else 'Inactive'}</b>\n"
            f"• Characters: {len(chars)} total · <b>{appr}</b> approved\n"
            f"• Production Dataset: <code>{esc_html(latest or 'None')}</code>"
        ),
    )


async def cmd_quick_adduniverse(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "adduniverse"):
        return
    if not access.has("universes.create"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>universes.create</code>).")
        return
    name = " ".join(split_command_args(message.text)).strip()[:40]
    if not name:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/adduniverse &lt;name&gt;</code>")
        return
    uid = "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_")
    try:
        u = coordinator.db.create_universe(universe_id=uid, name=name, active=False)
    except Exception as exc:
        await _reply(coordinator, message.chat.id, f"❌ Could not create universe: {esc_html(exc)}")
        return
    coordinator.record_admin_audit(str(message.from_user.id), "universe_created", target_type="universe", target_id=u.universe_id)
    await _reply(coordinator, message.chat.id, f"✅ Created inactive universe <b>{esc_html(u.name)}</b> (<code>{esc_html(u.universe_id)}</code>).")


async def cmd_quick_toggle_universe(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, active: bool
) -> None:
    cmd = "activateuniverse" if active else "deactivateuniverse"
    if not await _private_gate(message, coordinator, cmd):
        return
    if not access.has("universes.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>universes.edit</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, f"❌ Usage: <code>/{cmd} &lt;universe_id&gt;</code>")
        return
    uid = args[0].strip().lower()
    if not access.can_access_universe(uid):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    try:
        coordinator.db.get_universe(uid)
    except Exception:
        await _reply(coordinator, message.chat.id, f"⚠️ Unknown universe: <code>{esc_html(uid)}</code>")
        return
    try:
        u = coordinator.db.set_universe_active(uid, active)
    except Exception as exc:
        await _reply(coordinator, message.chat.id, f"❌ Failed: {esc_html(exc)}")
        return
    coordinator.record_admin_audit(str(message.from_user.id), f"universe_{'activated' if active else 'deactivated'}", target_type="universe", target_id=uid)
    await _reply(coordinator, message.chat.id, f"✅ Universe <b>{esc_html(u.name)}</b> is now <b>{'Active' if active else 'Inactive'}</b>.")


async def cmd_quick_pending(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "pending"):
        return
    if not access.has("datasets.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>datasets.view</code>).")
        return
    args = split_command_args(message.text)
    target_u = args[0].strip().lower() if args else ""
    lines = ["📦 <b>Pending Staged Changes</b>", ""]
    for u in coordinator.db.list_universes(active_only=False):
        if target_u and u.universe_id != target_u:
            continue
        if not access.can_access_universe(u.universe_id):
            continue
        diff = compute_publication_diff(coordinator, u.universe_id)
        lines.append(
            f"• <b>{esc_html(u.name)}</b>: +{len(diff['added'])} / -{len(diff['removed'])} / ~{len(diff['modified'])} "
            f"(Prod: <code>{esc_html(diff['latest_version'] or 'none')}</code>)"
        )
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_publish(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "publish"):
        return
    if not access.has("datasets.publish"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>datasets.publish</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/publish &lt;universe&gt; [prod|test]</code>")
        return
    uid = args[0].strip().lower()
    if not access.can_access_universe(uid):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    try:
        coordinator.db.get_universe(uid)
    except Exception:
        await _reply(coordinator, message.chat.id, f"⚠️ Unknown universe: <code>{esc_html(uid)}</code>")
        return
    kind_tok = args[1].strip().lower() if len(args) >= 2 else "prod"
    kind = DatasetKind.TEST if kind_tok == "test" else DatasetKind.PRODUCTION
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.has("datasets.publish", universe_id=uid):
            return "⛔ Permission revoked."
        ver = generate_dataset_version(uid, kind=kind)
        coordinator.db.publish_dataset(uid, ver, kind=kind)
        coordinator.record_admin_audit(actor_id, "dataset_published", target_type="dataset", target_id=ver, details={"universe": uid, "kind": kind.value})
        return f"🚀 Published <b>{esc_html(kind.value)}</b> dataset <code>{esc_html(ver)}</code> for <code>{esc_html(uid)}</code>."

    if kind is DatasetKind.PRODUCTION:
        diff = compute_publication_diff(coordinator, uid)
        _, markup = create_quick_confirmation(
            coordinator,
            actor_id=actor_id,
            action="publish_prod",
            summary_html=(
                f"🚀 <b>Confirm Production Publication</b>\n\n"
                f"• Universe: <code>{esc_html(uid)}</code>\n"
                f"• Diff: +{len(diff['added'])} / -{len(diff['removed'])} / ~{len(diff['modified'])}"
            ),
            execute=_apply,
            confirm_label="🚀 Confirm Publish",
            danger=True,
        )
        await _reply(
            coordinator,
            message.chat.id,
            (
                f"🚀 <b>Confirm Production Publication</b>\n\n"
                f"• Universe: <code>{esc_html(uid)}</code>\n"
                f"• Diff: +{len(diff['added'])} / -{len(diff['removed'])} / ~{len(diff['modified'])}"
            ),
            reply_markup=markup,
        )
        return
    await _reply(coordinator, message.chat.id, await _apply())


# ---------------------------------------------------------------------------
# Bulk & Media Commands
# ---------------------------------------------------------------------------


async def cmd_quick_exportchars(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "exportchars"):
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/exportchars &lt;universe&gt;</code>")
        return
    uid = args[0].strip().lower()
    if not access.has("characters.export", universe_id=uid):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>characters.export</code>).")
        return
    payload = build_export_payload(coordinator, access, universe_id=uid, level="standard")
    data = export_csv_bytes(payload)
    await _send_doc_bytes(coordinator, message.chat.id, f"{uid}_characters.csv", data, f"📤 Exported {len(payload['characters'])} characters from {uid}.")


async def cmd_quick_importchars(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "importchars"):
        return
    if not access.has("characters.import"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>characters.import</code>).")
        return
    coordinator.set_admin_input_state(str(message.from_user.id), "bulk_import", "", chat_id=message.chat.id)
    await _reply(coordinator, message.chat.id, "📥 Send a JSON or CSV character file now to preview and import.")


async def cmd_quick_chartemplate(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "chartemplate"):
        return
    if not access.has("characters.export"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    args = split_command_args(message.text)
    accessible = [u.universe_id for u in coordinator.db.list_universes(active_only=False) if access.can_access_universe(u.universe_id)]
    uid = args[0].strip().lower() if args else (accessible[0] if accessible else "naruto")
    if not access.can_access_universe(uid):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    data = export_csv_bytes(build_import_template(uid))
    await _send_doc_bytes(coordinator, message.chat.id, "kayi_character_template.csv", data, "📄 Blank character import CSV template.")


async def cmd_quick_starterkit(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "starterkit"):
        return
    if not access.has("characters.export"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    args = split_command_args(message.text)
    accessible = [u.universe_id for u in coordinator.db.list_universes(active_only=False) if access.can_access_universe(u.universe_id)]
    uid = args[0].strip().lower() if args else (accessible[0] if accessible else "naruto")
    if not access.can_access_universe(uid):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    data = build_chatgpt_starter_kit_zip(coordinator, access, uid)
    await _send_doc_bytes(coordinator, message.chat.id, "kayi_chatgpt_starter_kit.zip", data, "🧰 ChatGPT Universe Starter Kit.")


async def cmd_quick_media_sync(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, retry: bool
) -> None:
    cmd = "retrymedia" if retry else "syncmedia"
    if not await _private_gate(message, coordinator, cmd):
        return
    if not access.has("media.sync"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>media.sync</code>).")
        return
    args = split_command_args(message.text)
    if args:
        uid = args[0].strip().lower()
        if not access.can_access_universe(uid):
            await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
            return
        targets = [uid]
    else:
        targets = [u.universe_id for u in coordinator.db.list_universes(active_only=False) if access.can_access_universe(u.universe_id)]
    uploaded = skipped = failed = 0
    error_counts: dict[str, int] = {}
    for uid in targets:
        job = await _run_universe_media_sync(
            coordinator, universe_id=uid, mode=("retry" if retry else "sync"), actor_id=str(message.from_user.id)
        )
        uploaded += int(job.get("uploaded", 0))
        skipped += int(job.get("skipped", 0))
        failed += int(job.get("failed", 0))
        for cat, cnt in dict(job.get("error_counts") or {}).items():
            error_counts[cat] = error_counts.get(cat, 0) + int(cnt)
    scope_label = targets[0] if len(targets) == 1 else f"{len(targets)} universes"
    lines = [
        f"🖼️ <b>Media {'Retry' if retry else 'Sync'}</b> (<code>{esc_html(scope_label)}</code>)",
        "• Status: <b>completed</b>",
        f"• Uploaded: <b>{uploaded}</b> · Skipped: <b>{skipped}</b> · Failed: <b>{failed}</b>",
    ]
    if error_counts:
        summary = ", ".join(f"{cat}: {cnt}" for cat, cnt in sorted(error_counts.items(), key=lambda kv: (-kv[1], kv[0])))
        lines.append(f"• Failure Reasons: {esc_html(summary)}")
        lines.append(f"• Inspect details: <code>/mediafailed {esc_html(targets[0] if len(targets) == 1 else '')}</code>".strip())
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_approveall(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    from app.telegram.handlers.admin_chars import approve_and_publish_all_eligible

    if not await _private_gate(message, coordinator, "approveall"):
        return
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(
            coordinator,
            message.chat.id,
            "❌ Usage: <code>/approveall &lt;universe&gt; [release_holds]</code>",
        )
        return
    uid = args[0].strip().lower()
    release_holds = any(a.strip().lower() in {"release_holds", "release", "all"} for a in args[1:])
    try:
        coordinator.db.get_universe(uid)
    except Exception:
        await _reply(coordinator, message.chat.id, f"❌ Unknown universe <code>{esc_html(uid)}</code>.")
        return
    res = approve_and_publish_all_eligible(
        coordinator,
        universe_id=uid,
        actor_id=str(message.from_user.id),
        release_holds=release_holds,
    )
    lines = [
        f"🚀 <b>Approve &amp; Publish · {esc_html(uid)}</b>",
        f"• Newly Approved: <b>{res['approved_now']}</b>",
        f"• Total Approved: <b>{res['approved_now'] + res['already_approved']}</b>",
        f"• Published Version: <code>{esc_html(res['published_version'] or 'None')}</code>",
    ]
    if res["pub_error"]:
        lines.append(f"• ⚠️ Publish Error: {esc_html(res['pub_error'])}")
    if res["blocked_reasons"]:
        lines.append("• Skipped:")
        for cname, reason in res["blocked_reasons"][:10]:
            lines.append(f"  - {esc_html(cname)}: {esc_html(reason)}")
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_approvedescs(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    from app.telegram.handlers.admin_chars import approve_and_publish_all_descriptions

    if not await _private_gate(message, coordinator, "approvedescs"):
        return
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/approvedescs &lt;universe&gt;</code>")
        return
    uid = args[0].strip().lower()
    try:
        coordinator.db.get_universe(uid)
    except Exception:
        await _reply(coordinator, message.chat.id, f"❌ Unknown universe <code>{esc_html(uid)}</code>.")
        return
    res = approve_and_publish_all_descriptions(
        coordinator, universe_id=uid, actor_id=str(message.from_user.id)
    )
    await _reply(
        coordinator,
        message.chat.id,
        f"📝 <b>Descriptions Published · {esc_html(uid)}</b>\n"
        f"• Newly Published: <b>{res['published']}</b>\n"
        f"• Newer Preserved: <b>{res['preserved']}</b>\n"
        f"• Missing Source Text: <b>{res['missing']}</b>",
    )


async def cmd_quick_importstudio(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    import json as _json
    from io import BytesIO
    from app.telegram.handlers.admin_chars import import_studio_bundle

    if not await _private_gate(message, coordinator, "importstudio"):
        return
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    doc_obj = getattr(message, "document", None) or getattr(getattr(message, "reply_to_message", None), "document", None)
    if doc_obj is None:
        await _reply(coordinator, message.chat.id, "❌ Reply to or attach a Studio bundle <code>.json</code> file with <code>/importstudio</code>.")
        return
    buf = BytesIO()
    await coordinator.bot.download(doc_obj, destination=buf)
    try:
        bundle = _json.loads(buf.getvalue().decode("utf-8"))
        res = await import_studio_bundle(coordinator, bundle, actor_id=str(message.from_user.id))
    except Exception as exc:
        await _reply(coordinator, message.chat.id, f"❌ Studio import failed: {esc_html(str(exc))}")
        return
    await _reply(
        coordinator,
        message.chat.id,
        f"📥 <b>Studio Bundle Imported · {esc_html(res['universe_id'])}</b>\n"
        f"• Imported: <b>{res['imported']}</b>\n"
        f"• Skipped Duplicates: <b>{res['skipped_dups']}</b>\n"
        f"• Media Cached: <b>{res['media_uploaded']}</b> (Failed: {res['media_failed']})\n"
        f"• Published Version: <code>{esc_html(res['published_version'] or 'Unchanged')}</code>",
    )


async def cmd_quick_mediafailed(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "mediafailed"):
        return
    if not access.has("media.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>media.view</code>).")
        return
    args = split_command_args(message.text)
    uid_scope = args[0].strip().lower() if args else None
    if uid_scope and not access.can_access_universe(uid_scope):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    from app.telegram.handlers.admin_media_matches import render_media_failures_doc
    from app.telegram.safe_api import send_rich_message_safe

    doc = render_media_failures_doc(coordinator, access, universe_id=uid_scope, page=0)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)


async def cmd_quick_mediaaudit(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    from app.telegram.media_maintenance import audit_media_consistency

    if not await _private_gate(message, coordinator, "mediaaudit"):
        return
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    uid_scope = args[0].strip().lower() if args else None
    a = audit_media_consistency(coordinator, universe_id=uid_scope)
    await _reply(
        coordinator,
        message.chat.id,
        f"🔍 <b>Media Audit ({esc_html(a['universe_id'])})</b>\n"
        f"Total: {a['total_characters']} | Ready: {a['Ready']} | Missing: {a['Missing']} | "
        f"Failed: {a['Failed']} | Outdated: {a['Outdated']}\n"
        f"Active Posts: {a['tracked_active_posts']} | Duplicates: {a['duplicate_post_count']} | "
        f"Pending Deletions: {a['pending_deletions']} | Inconsistent Cache: {len(a['inconsistent_cache'])}",
    )


async def cmd_quick_mediaclean(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    from app.telegram.media_maintenance import execute_duplicate_cleanup, preview_duplicate_cleanup

    if not await _private_gate(message, coordinator, "mediaclean"):
        return
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    confirm = any(a.lower() == "confirm" for a in args)
    uid_scope = next((a.lower() for a in args if a.lower() != "confirm"), None)
    if not confirm:
        prev = preview_duplicate_cleanup(coordinator, universe_id=uid_scope)
        confirm_cmd = f"/mediaclean {uid_scope} confirm" if uid_scope else "/mediaclean confirm"
        await _reply(
            coordinator,
            message.chat.id,
            f"👀 <b>Duplicate Cleanup Preview ({esc_html(uid_scope or 'all')})</b>\n"
            f"Tracked duplicate active posts: <b>{prev['duplicate_active']}</b>\n"
            f"Tracked superseded/pending posts: <b>{prev['superseded']}</b>\n"
            f"Total deletable posts: <b>{len(prev['to_delete'])}</b>\n\n"
            f"Run <code>{esc_html(confirm_cmd)}</code> to execute.",
        )
        return
    res = await execute_duplicate_cleanup(coordinator, universe_id=uid_scope, actor_id=str(message.from_user.id))
    await _reply(
        coordinator,
        message.chat.id,
        f"🧹 Duplicate cleanup complete: <b>{res['deleted']}</b> deleted, <b>{res['failed']}</b> failed.",
    )


async def cmd_quick_mediarebuild(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    from app.telegram.media_maintenance import (
        cancel_channel_rebuild,
        resume_channel_rebuild,
        rollback_channel_rebuild,
        start_channel_rebuild,
    )

    if not await _private_gate(message, coordinator, "mediarebuild"):
        return
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(
            coordinator,
            message.chat.id,
            "❌ Usage: <code>/mediarebuild &lt;channel_id|resume|cancel|rollback&gt;</code>",
        )
        return
    sub = args[0].strip().lower()
    actor_id = str(message.from_user.id)
    if sub == "cancel":
        ok = cancel_channel_rebuild(coordinator)
        await _reply(coordinator, message.chat.id, "⏹ Rebuild cancelled." if ok else "No running rebuild to cancel.")
        return
    if sub == "resume":
        _ok, msg = await resume_channel_rebuild(coordinator, actor_id=actor_id)
        await _reply(coordinator, message.chat.id, msg)
        return
    if sub == "rollback":
        _ok, msg = rollback_channel_rebuild(coordinator, actor_id=actor_id)
        await _reply(coordinator, message.chat.id, msg)
        return
    _ok, msg = await start_channel_rebuild(coordinator, target_channel_id=args[0].strip(), actor_id=actor_id)
    await _reply(coordinator, message.chat.id, msg)


async def cmd_quick_fixchecksums(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    from app.telegram.media_maintenance import bulk_recover_checksum_mismatches, list_checksum_mismatch_failures

    if not await _private_gate(message, coordinator, "fixchecksums"):
        return
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text)
    confirm = any(a.lower() == "confirm" for a in args)
    uid_scope = next((a.lower() for a in args if a.lower() != "confirm"), None)
    if not confirm:
        rows = list_checksum_mismatch_failures(coordinator, universe_id=uid_scope)
        cmd = f"/fixchecksums {uid_scope} confirm" if uid_scope else "/fixchecksums confirm"
        await _reply(
            coordinator,
            message.chat.id,
            f"🔑 <b>Checksum Recovery Preview ({esc_html(uid_scope or 'all')})</b>\n"
            f"Found <b>{len(rows)}</b> checksum-mismatch failure(s).\n\n"
            f"Run <code>{esc_html(cmd)}</code> to download, validate, update checksums, and cache them.",
        )
        return
    res = await bulk_recover_checksum_mismatches(
        coordinator, universe_id=uid_scope, actor_id=str(message.from_user.id)
    )
    await _reply(
        coordinator,
        message.chat.id,
        f"🔑 Checksum recovery complete: <b>{res['recovered']}</b> recovered, <b>{res['failed']}</b> failed.",
    )


async def cmd_quick_mediastatus(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "mediastatus"):
        return
    if not access.has("media.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>media.view</code>).")
        return
    args = split_command_args(message.text)
    filter_u = args[0].strip().lower() if args else ""
    lines = ["🖼️ <b>Media Cache Status</b>", ""]
    for u in coordinator.db.list_universes(active_only=False):
        if filter_u and u.universe_id != filter_u:
            continue
        if not access.can_access_universe(u.universe_id):
            continue
        st = coordinator.store.get_media_stats(u.universe_id) if coordinator.store else {}
        lines.append(f"• <b>{esc_html(u.name)}</b>: {st.get('uploaded', 0)} cached · {st.get('failed', 0)} failed")
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_refreshart(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "refreshart"):
        return
    if not access.has("media.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>media.edit</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/refreshart &lt;char_id&gt;</code>")
        return
    ch = _find_character(coordinator, " ".join(args))
    if ch is None:
        await _reply(coordinator, message.chat.id, "❌ Character not found.")
        return
    if not access.can_access_universe(ch.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    from app.telegram.media import MediaPipeline

    pipeline = MediaPipeline(coordinator.store) if coordinator.store else None
    if pipeline and coordinator.config.media_channel_id:
        fid = await pipeline.upload_character_media(
            coordinator.bot, ch, channel_id=coordinator.config.media_channel_id, bot_username=coordinator.config.bot_username, force=True
        )
        if fid:
            await _reply(coordinator, message.chat.id, f"✅ Refreshed artwork cache for <b>{esc_html(ch.name)}</b>.")
            return
    await _reply(coordinator, message.chat.id, f"⚠️ Artwork refresh did not upload a new file_id for <b>{esc_html(ch.name)}</b>.")


# ---------------------------------------------------------------------------
# Matches & Groups Commands
# ---------------------------------------------------------------------------


async def cmd_quick_activegames(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "activegames"):
        return
    if not access.has("matches.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>matches.view</code>).")
        return
    from app.matches import MatchLifecycleStatus

    matches = [
        m
        for m in coordinator.manager._matches.values()
        if m.status is MatchLifecycleStatus.DRAFTING and access.can_access_universe(m.universe_id)
    ]
    if not matches:
        await _reply(coordinator, message.chat.id, "🎮 No active matches.")
        return
    lines = [f"🎮 <b>Active Matches</b> ({len(matches)})", ""]
    for m in matches[:15]:
        p_str = " vs ".join(format_user_identity(p, coordinator=coordinator, show_id=False) for p in m.players)
        phase_lbl = m.draft_snapshot.phase.value if getattr(m, "draft_snapshot", None) else m.status.value
        lines.append(f"• <code>{esc_html(m.match_id[:12])}</code> — {p_str} ({esc_html(m.universe_id)} · {esc_html(phase_lbl)})")
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_matchinfo(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "matchinfo"):
        return
    if not access.has("matches.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>matches.view</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/matchinfo &lt;match_id&gt;</code>")
        return
    m = coordinator.manager.get_match(args[0].strip())
    if m is None:
        await _reply(coordinator, message.chat.id, "❌ Match not found.")
        return
    if not access.can_access_universe(m.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    players = " vs ".join(format_user_identity(p, coordinator=coordinator, show_id=True) for p in m.players)
    phase_lbl = m.draft_snapshot.phase.value if getattr(m, "draft_snapshot", None) else m.status.value
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"🎮 <b>Match</b> <code>{esc_html(m.match_id)}</code>\n"
            f"• Players: {players}\n"
            f"• Universe: <code>{esc_html(m.universe_id)}</code> · {esc_html(m.game_mode)} · {esc_html(phase_lbl)}\n"
            f"• Dataset: <code>{esc_html(m.dataset_version)}</code>"
        ),
    )


async def cmd_quick_recovermatch(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "recovermatch"):
        return
    if not access.has("matches.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>matches.view</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/recovermatch &lt;match_id&gt;</code>")
        return
    m = coordinator.manager.get_match(args[0].strip())
    if m is None:
        await _reply(coordinator, message.chat.id, "❌ Match not found.")
        return
    if not access.can_access_universe(m.universe_id):
        await _reply(coordinator, message.chat.id, "⛔ Universe scope denied.")
        return
    await coordinator.sync_match_ui(m)
    coordinator.record_admin_audit(str(message.from_user.id), "match_ui_recovered", target_type="match", target_id=m.match_id)
    await _reply(coordinator, message.chat.id, f"🔄 Re-synced UI for match <code>{esc_html(m.match_id)}</code>.")


async def cmd_quick_endmatch(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "endmatch"):
        return
    if not access.has("matches.terminate"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>matches.terminate</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/endmatch &lt;match_id&gt;</code>")
        return
    mid = args[0].strip()
    m = coordinator.manager.get_match(mid)
    if m is None:
        await _reply(coordinator, message.chat.id, "❌ Active match not found.")
        return
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.has("matches.terminate", universe_id=m.universe_id):
            return "⛔ Permission revoked."
        res = await coordinator.manager.terminate_match(mid, actor_id=actor_id, reason="Administrative termination")
        if not res.ok:
            return f"❌ {esc_html(res.message)}"
        coordinator.record_admin_audit(actor_id, "match_terminated", target_type="match", target_id=mid)
        return f"🛑 Terminated match <code>{esc_html(mid)}</code>."

    _, markup = create_quick_confirmation(
        coordinator,
        actor_id=actor_id,
        action="end_match",
        summary_html=f"🛑 <b>Confirm Match Termination</b>\n\n• Match: <code>{esc_html(mid)}</code>",
        execute=_apply,
        confirm_label="🛑 Confirm Terminate",
        danger=True,
    )
    await _reply(coordinator, message.chat.id, f"🛑 <b>Confirm Match Termination</b>\n\n• Match: <code>{esc_html(mid)}</code>", reply_markup=markup)


async def cmd_quick_groupinfo(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "groupinfo"):
        return
    if not access.has("community.groups.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>community.groups.view</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/groupinfo &lt;chat_id&gt;</code>")
        return
    gid = args[0].strip()
    gs = coordinator.store.get_group_settings(gid) if coordinator.store else {}
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"👥 <b>Group</b> <code>{esc_html(gid)}</code>\n"
            f"• Ranked: <b>{'ON' if gs.get('ranked_enabled', True) else 'OFF'}</b>\n"
            f"• Friendly: <b>{'ON' if gs.get('friendly_enabled', True) else 'OFF'}</b>\n"
            f"• Restricted: <b>{'Yes' if gs.get('is_restricted') else 'No'}</b>"
        ),
    )


async def cmd_quick_toggle_group(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, restrict: bool
) -> None:
    cmd = "restrictgroup" if restrict else "unrestrictgroup"
    if not await _private_gate(message, coordinator, cmd):
        return
    if not access.has("community.groups.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>community.groups.edit</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, f"❌ Usage: <code>/{cmd} &lt;chat_id&gt;</code>")
        return
    gid = args[0].strip()
    actor_id = str(message.from_user.id)
    if coordinator.store:
        coordinator.store.save_group_settings(gid, is_restricted=restrict, updated_by=actor_id)
        coordinator.record_admin_audit(actor_id, f"group_{'restricted' if restrict else 'unrestricted'}", target_type="group", target_id=gid)
    await _reply(coordinator, message.chat.id, f"{'🚫 Restricted' if restrict else '🔓 Unrestricted'} group <code>{esc_html(gid)}</code>.")


async def cmd_quick_leavegroup(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "leavegroup"):
        return
    if not access.has("community.groups.edit"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>community.groups.edit</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/leavegroup &lt;chat_id&gt;</code>")
        return
    gid = args[0].strip()
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.has("community.groups.edit"):
            return "⛔ Permission revoked."
        try:
            await coordinator.bot.leave_chat(chat_id=gid)
        except Exception as exc:
            return f"⚠️ Could not leave group <code>{esc_html(gid)}</code>: {esc_html(type(exc).__name__)}"
        coordinator.record_admin_audit(actor_id, "group_left", target_type="group", target_id=gid)
        return f"🚪 Left group <code>{esc_html(gid)}</code>."

    _, markup = create_quick_confirmation(
        coordinator,
        actor_id=actor_id,
        action="leave_group",
        summary_html=f"🚪 <b>Confirm Leave Group</b>\n\n• Chat ID: <code>{esc_html(gid)}</code>",
        execute=_apply,
        confirm_label="🚪 Confirm Leave",
        danger=True,
    )
    await _reply(coordinator, message.chat.id, f"🚪 <b>Confirm Leave Group</b>\n\n• Chat ID: <code>{esc_html(gid)}</code>", reply_markup=markup)


# ---------------------------------------------------------------------------
# Communication & Support Commands
# ---------------------------------------------------------------------------


async def cmd_quick_broadcast(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "broadcast"):
        return
    if not access.has("community.broadcast"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>community.broadcast</code>).")
        return
    raw = " ".join(split_command_args(message.text))
    if "|" not in raw:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/broadcast &lt;all|players|groups&gt; | &lt;message&gt;</code>")
        return
    aud_raw, body = [p.strip() for p in raw.split("|", 1)]
    aud = aud_raw.lower()
    if aud not in {"all", "players", "groups"} or not body:
        await _reply(coordinator, message.chat.id, "❌ Audience must be <code>all</code>, <code>players</code>, or <code>groups</code>.")
        return
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.has("community.broadcast"):
            return "⛔ Permission revoked."
        chats = coordinator.store.list_known_chats() if coordinator.store else []
        targets = [
            c for c in chats
            if aud == "all"
            or (aud == "players" and c.chat_type == "private")
            or (aud == "groups" and c.chat_type in {"group", "supergroup"})
        ]
        sent_ok = 0
        for c in targets:
            res = await send_message_safe(coordinator.bot, chat_id=c.chat_id, text=f"📢 <b>Announcement</b>\n\n{esc_html(body)}")
            if res is not None:
                sent_ok += 1
        coordinator.record_admin_audit(actor_id, "broadcast_sent", target_type="broadcast", target_id=aud, details={"delivered": sent_ok, "total": len(targets)})
        return f"📢 Broadcast delivered to <b>{sent_ok}/{len(targets)}</b> chats."

    _, markup = create_quick_confirmation(
        coordinator,
        actor_id=actor_id,
        action="broadcast",
        summary_html=f"📢 <b>Confirm Broadcast</b>\n\n• Audience: <code>{esc_html(aud)}</code>\n• Preview: {esc_html(body[:180])}",
        execute=_apply,
        confirm_label="📢 Send Broadcast",
        danger=True,
    )
    await _reply(coordinator, message.chat.id, f"📢 <b>Confirm Broadcast</b>\n\n• Audience: <code>{esc_html(aud)}</code>\n• Preview: {esc_html(body[:180])}", reply_markup=markup)


async def cmd_quick_broadcaststatus(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "broadcaststatus"):
        return
    if not access.has("community.broadcast"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    logs = coordinator.store.list_admin_audit_log(limit=25) if coordinator.store else []
    latest = next((r for r in logs if r.get("action") == "broadcast_sent"), None)
    if latest is None:
        await _reply(coordinator, message.chat.id, "📢 No broadcasts recorded yet.")
        return
    await _reply(coordinator, message.chat.id, f"📢 Latest broadcast at <code>{esc_html(_to_ist(str(latest.get('created_at', ''))))}</code>: {esc_html(latest.get('details', ''))}")


async def cmd_quick_cancelbroadcast(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "cancelbroadcast"):
        return
    if not access.has("community.broadcast"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    actor_id = str(message.from_user.id)
    coordinator.clear_broadcast_state(actor_id)
    qstore = getattr(coordinator, "_quick_confirmations", None)
    cancelled_pending = 0
    if isinstance(qstore, dict):
        for tok in [k for k, v in qstore.items() if v.actor_id == actor_id and v.action == "broadcast"]:
            qstore.pop(tok, None)
            cancelled_pending += 1
    extra = f" and {cancelled_pending} pending confirmation(s)" if cancelled_pending else ""
    await _reply(coordinator, message.chat.id, f"✅ Cleared pending broadcast draft{extra}.")


async def cmd_quick_tickets(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "tickets"):
        return
    if not access.has("community.support.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>community.support.view</code>).")
        return
    args = split_command_args(message.text)
    status = args[0].strip().lower() if args else "open"
    tickets = coordinator.store.list_support_tickets(status=status, limit=15) if coordinator.store else []
    if not tickets:
        await _reply(coordinator, message.chat.id, f"🎫 No <b>{esc_html(status)}</b> tickets.")
        return
    lines = [f"🎫 <b>Support Tickets</b> ({esc_html(status)})", ""]
    for t in tickets:
        ident = format_user_identity(t["user_id"], coordinator=coordinator, show_id=False)
        lines.append(f"• <code>{esc_html(t['ticket_id'])}</code> — {ident}: {esc_html(t['subject'][:40])} ({esc_html(t['status'])})")
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_ticket(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "ticket"):
        return
    if not access.has("community.support.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/ticket &lt;ticket_id&gt;</code>")
        return
    t = coordinator.store.get_support_ticket(args[0].strip()) if coordinator.store else None
    if t is None:
        await _reply(coordinator, message.chat.id, "❌ Ticket not found.")
        return
    ident = format_user_identity(t["user_id"], coordinator=coordinator, show_id=True)
    summary = (
        f"🎫 <b>{esc_html(t['ticket_id'])}</b> — {esc_html(t['subject'])}\n"
        f"• Requester: {ident}\n"
        f"• Status: <b>{esc_html(t['status'])}</b> · Messages: {len(t.get('messages', []))}"
    )
    if _is_group(message):
        sent = await send_message_safe(coordinator.bot, chat_id=message.from_user.id, text=summary)
        if sent is not None:
            await _reply(coordinator, message.chat.id, "🎫 Ticket summary sent to your private chat.")
        else:
            await _reply(coordinator, message.chat.id, "⚠️ Could not deliver ticket summary to your private chat.")
    else:
        await _reply(coordinator, message.chat.id, summary)


async def cmd_quick_replyticket(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "replyticket"):
        return
    if not access.has("community.support.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    args = split_command_args(message.text)
    if len(args) < 2:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/replyticket &lt;ticket_id&gt; &lt;message&gt;</code>")
        return
    tid, body = args[0].strip(), " ".join(args[1:]).strip()[:1000]
    t = coordinator.store.get_support_ticket(tid) if coordinator.store else None
    if t is None:
        await _reply(coordinator, message.chat.id, "❌ Ticket not found.")
        return
    now = datetime.now(timezone.utc).isoformat()
    msgs = list(t.get("messages", []))
    msgs.append({"sender": "support", "text": body, "at": now})
    t["messages"] = msgs
    t["assigned_to"] = str(message.from_user.id)
    coordinator.store.save_support_ticket(t)
    await send_message_safe(coordinator.bot, chat_id=t["user_id"], text=f"💬 <b>Kayi Arena Support ({esc_html(tid)})</b>\n\n{esc_html(body)}")
    coordinator.record_admin_audit(str(message.from_user.id), "support_ticket_replied", target_type="ticket", target_id=tid)
    await _reply(coordinator, message.chat.id, f"✅ Replied to ticket <code>{esc_html(tid)}</code>.")


async def cmd_quick_assignticket(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "assignticket"):
        return
    if not access.has("community.support.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/assignticket &lt;ticket_id&gt; [staff_id]</code>")
        return
    tid = args[0].strip()
    assignee = args[1].strip() if len(args) >= 2 and args[1].strip().isdigit() else str(message.from_user.id)
    t = coordinator.store.get_support_ticket(tid) if coordinator.store else None
    if t is None:
        await _reply(coordinator, message.chat.id, "❌ Ticket not found.")
        return
    t["assigned_to"] = assignee
    coordinator.store.save_support_ticket(t)
    await _reply(coordinator, message.chat.id, f"✅ Assigned ticket <code>{esc_html(tid)}</code> to {format_user_identity(assignee, coordinator=coordinator, show_id=True)}.")


async def cmd_quick_ticket_status(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess, *, status: str
) -> None:
    cmd = "resolveticket" if status == "resolved" else "reopenticket"
    if not await _private_gate(message, coordinator, cmd):
        return
    if not access.has("community.support.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, f"❌ Usage: <code>/{cmd} &lt;ticket_id&gt;</code>")
        return
    tid = args[0].strip()
    t = coordinator.store.get_support_ticket(tid) if coordinator.store else None
    if t is None:
        await _reply(coordinator, message.chat.id, "❌ Ticket not found.")
        return
    t["status"] = status
    coordinator.store.save_support_ticket(t)
    coordinator.record_admin_audit(str(message.from_user.id), "support_ticket_status", target_type="ticket", target_id=tid, details={"status": status})
    await _reply(coordinator, message.chat.id, f"✅ Ticket <code>{esc_html(tid)}</code> marked <b>{esc_html(status)}</b>.")


# ---------------------------------------------------------------------------
# System Commands
# ---------------------------------------------------------------------------


async def cmd_quick_uptime(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "uptime"):
        return
    if not access.has("overview.diagnostics.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    up_s = max(0, int(coordinator.uptime_seconds()))
    h, rem = divmod(up_s, 3600)
    m, s = divmod(rem, 60)
    await _reply(coordinator, message.chat.id, f"⏱️ <b>Uptime:</b> <code>{h}h {m}m {s}s</code>\n• Runtime: Python {esc_html(platform.python_version())} ({esc_html(platform.system())})")


async def cmd_quick_health(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "health"):
        return
    if not access.has("overview.diagnostics.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    db_ok, db_msg = coordinator.store.integrity_check() if coordinator.store else (True, "in-memory")
    m_stats = coordinator.store.get_media_stats() if coordinator.store else {}
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"🩺 <b>Health</b>\n"
            f"• Database: <b>{'OK' if db_ok else 'ERR'}</b> ({esc_html(db_msg)})\n"
            f"• Media Cache: {m_stats.get('uploaded', 0)} up · {m_stats.get('failed', 0)} failed\n"
            f"• Maintenance: <b>{'ON' if coordinator.is_maintenance_mode() else 'OFF'}</b>"
        ),
    )


async def cmd_quick_version(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "version"):
        return
    if not access.has("overview.diagnostics.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    from app.telegram.restart_notify import load_release_manifest

    releases = load_release_manifest(Path("data/release_notes.json"))
    latest = releases[0] if releases else None
    ver = str(latest.release_id) if latest else "Unknown"
    title = str(latest.title) if latest else "No release notes loaded"
    await _reply(coordinator, message.chat.id, f"🏷️ <b>Version:</b> <code>{esc_html(ver)}</code>\n• {esc_html(title)}")


async def cmd_quick_botstats(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "botstats"):
        return
    if not access.has("overview.stats.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    stats = coordinator.store.get_stats_snapshot() if coordinator.store else {}
    from app.matches import MatchLifecycleStatus

    active_m = sum(
        1
        for m in coordinator.manager._matches.values()
        if m.status is MatchLifecycleStatus.DRAFTING and access.can_access_universe(m.universe_id)
    )
    scoped_chars = sum(
        len(coordinator.db.list_characters(u.universe_id))
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
    )
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"📊 <b>Bot Statistics</b>\n"
            f"• Players: <b>{stats.get('total_users', len(coordinator._player_names))}</b> · Groups: <b>{stats.get('group_chats', 0)}</b>\n"
            f"• Active Matches: <b>{active_m}</b>\n"
            f"• Characters: <b>{scoped_chars}</b>"
        ),
    )


async def cmd_quick_maintenance(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "maintenance"):
        return
    if not access.has("system.maintenance"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>system.maintenance</code>).")
        return
    args = split_command_args(message.text)
    if not args:
        await _reply(coordinator, message.chat.id, f"🔧 Maintenance mode is currently <b>{'ON' if coordinator.is_maintenance_mode() else 'OFF'}</b>.")
        return
    tok = args[0].strip().lower()
    if tok not in {"on", "off", "true", "false"}:
        await _reply(coordinator, message.chat.id, "❌ Usage: <code>/maintenance [on|off]</code>")
        return
    state = tok in {"on", "true"}
    coordinator.set_maintenance_mode(state)
    coordinator.record_admin_audit(str(message.from_user.id), "set_maintenance_mode", target_type="setting", target_id="maintenance_mode", details={"enabled": state})
    await _reply(coordinator, message.chat.id, f"🔧 Maintenance mode is now <b>{'ON' if state else 'OFF'}</b>.")


async def cmd_quick_restart(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "restart"):
        return
    if not access.has("system.restart"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>system.restart</code>).")
        return
    actor_id = str(message.from_user.id)

    async def _apply() -> str:
        fresh = coordinator.get_effective_access(int(actor_id))
        if not fresh.has("system.restart"):
            return "⛔ Permission revoked."
        coordinator.set_maintenance_mode(True)
        coordinator.record_admin_audit(actor_id, "graceful_restart_requested", target_type="system", target_id="bot")
        return "🔄 Graceful restart requested (maintenance mode enabled; active matches preserved)."

    _, markup = create_quick_confirmation(
        coordinator,
        actor_id=actor_id,
        action="restart",
        summary_html="🔄 <b>Confirm Graceful Restart</b>\n\nMaintenance mode will be enabled while active matches are preserved.",
        execute=_apply,
        confirm_label="🔄 Confirm Restart",
        danger=True,
    )
    await _reply(coordinator, message.chat.id, "🔄 <b>Confirm Graceful Restart</b>\n\nMaintenance mode will be enabled while active matches are preserved.", reply_markup=markup)


async def cmd_quick_backup(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "backup"):
        return
    if not access.has("system.backup.export"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    if coordinator.store is None:
        return
    bak_path = Path("backups") / f"kayi_arena_state_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}.sqlite3"
    coordinator.store.backup_to(bak_path)
    coordinator.record_admin_audit(str(message.from_user.id), "database_backup", target_type="database", target_id=bak_path.name)
    dest_chat_id = message.from_user.id if _is_group(message) else message.chat.id
    try:
        sent = await coordinator.bot.send_document(
            chat_id=dest_chat_id,
            document=BufferedInputFile(bak_path.read_bytes(), filename=bak_path.name),
            caption=f"💾 Backup created: {bak_path.name}",
        )
    except Exception:
        sent = None
    if _is_group(message):
        if sent is not None:
            await _reply(coordinator, message.chat.id, "💾 Database backup sent to your private chat.")
        else:
            await _reply(coordinator, message.chat.id, "⚠️ Could not deliver backup to your private chat.")


async def cmd_quick_backupstatus(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "backupstatus"):
        return
    if not access.has("system.backup.export"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    baks = coordinator.store.list_sqlite_backups("backups", limit=8) if coordinator.store else []
    if not baks:
        await _reply(coordinator, message.chat.id, "💾 No local backups found.")
        return
    lines = ["💾 <b>Recent Backups</b>", ""]
    for b in baks:
        lines.append(f"• <code>{esc_html(b['name'])}</code> ({int(b['size_bytes']) // 1024} KB)")
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_jobs(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "jobs"):
        return
    if not access.has("overview.diagnostics.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    job = _load_media_job(coordinator)
    if not job:
        await _reply(coordinator, message.chat.id, "⚙️ No active or recent background jobs.")
        return
    await _reply(coordinator, message.chat.id, f"⚙️ <b>Job</b> <code>{esc_html(job.get('job_id', 'media'))}</code>: <b>{esc_html(job.get('status', 'idle'))}</b> ({job.get('universe_id', 'all')})")


async def cmd_quick_jobstatus(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    await cmd_quick_jobs(message, coordinator, access)


async def cmd_quick_canceljob(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "canceljob"):
        return
    if not access.has("overview.diagnostics.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied.")
        return
    job = _load_media_job(coordinator)
    if not job:
        await _reply(coordinator, message.chat.id, "ℹ️ No active job to cancel.")
        return
    actor_id = str(message.from_user.id)
    captured_job_id = str(job.get("job_id") or job.get("universe_id") or "media")

    async def _apply() -> str:
        cur = _load_media_job(coordinator)
        if not cur:
            return "ℹ️ No active job."
        cur_id = str(cur.get("job_id") or cur.get("universe_id") or "media")
        if cur_id != captured_job_id:
            return "⚠️ Active job changed before confirmation; cancellation aborted."
        cur["status"] = "cancelled"
        _save_media_job(coordinator, cur)
        return f"🛑 Cancelled job <code>{esc_html(cur_id)}</code>."

    _, markup = create_quick_confirmation(
        coordinator,
        actor_id=actor_id,
        action="cancel_job",
        summary_html=f"🛑 <b>Confirm Cancel Job</b>\n\n• Job: <code>{esc_html(job.get('job_id', 'media'))}</code>",
        execute=_apply,
        confirm_label="🛑 Cancel Job",
        danger=True,
    )
    await _reply(coordinator, message.chat.id, f"🛑 <b>Confirm Cancel Job</b>\n\n• Job: <code>{esc_html(job.get('job_id', 'media'))}</code>", reply_markup=markup)


async def cmd_quick_audit(message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess) -> None:
    if not await _private_gate(message, coordinator, "audit"):
        return
    if not access.has("overview.audit.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (<code>overview.audit.view</code>).")
        return
    args = split_command_args(message.text)
    q = " ".join(args).strip().lower()
    rows = coordinator.store.list_admin_audit_log(limit=25) if coordinator.store else []
    if q:
        rows = [r for r in rows if q in str(r.get("action", "")).lower() or q in str(r.get("actor_id", "")).lower()]
    if not rows:
        await _reply(coordinator, message.chat.id, "📜 No matching audit entries.")
        return
    lines = ["📜 <b>Recent Audit Events</b>", ""]
    for r in rows[:12]:
        actor_ident = format_user_identity(r.get("actor_id"), coordinator=coordinator, show_id=True)
        lines.append(
            f"• <code>{esc_html(_to_ist(str(r.get('created_at', ''))))}</code> {actor_ident} → <code>{esc_html(r.get('action'))}</code>"
        )
    if _is_group(message):
        sent = await send_message_safe(coordinator.bot, chat_id=message.from_user.id, text="\n".join(lines))
        if sent is not None:
            await _reply(coordinator, message.chat.id, "📜 Audit log sent to your private chat.")
        else:
            await _reply(coordinator, message.chat.id, "⚠️ Could not deliver audit log to your private chat.")
    else:
        await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_errors(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Error Center command.")
        return
    from app.telegram.handlers.admin_system import render_error_center

    args = split_command_args(message.text or "")
    arg = args[0].strip().lower() if args else ""
    status_filter = arg if arg in {"open", "resolved", "all"} else "open"
    doc = render_error_center(coordinator, status_filter=status_filter, page=0)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)


async def cmd_quick_error(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Error Center command.")
        return
    from app.telegram.handlers.admin_system import render_error_detail

    args = split_command_args(message.text or "")
    error_id = args[0].strip() if args else ""
    if not error_id:
        await _reply(coordinator, message.chat.id, "Usage: <code>/error &lt;error_id&gt;</code>")
        return
    doc = render_error_detail(coordinator, error_id)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)


async def cmd_quick_retest(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Error Center command.")
        return
    from app.telegram.error_center import safe_retest_error

    args = split_command_args(message.text or "")
    error_id = args[0].strip() if args else ""
    if not error_id:
        await _reply(coordinator, message.chat.id, "Usage: <code>/retest &lt;error_id&gt;</code>")
        return
    res = await safe_retest_error(coordinator, error_id)
    badge = "✅ PASS" if res.get("ok") else "❌ FAIL"
    await _reply(
        coordinator,
        message.chat.id,
        f"{badge} · <code>{esc_html(error_id)}</code>\n{esc_html(str(res.get('detail') or ''))}",
    )


async def cmd_quick_resolveerror(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Error Center command.")
        return
    args = split_command_args(message.text or "")
    error_id = args[0].strip() if args else ""
    if not error_id:
        await _reply(coordinator, message.chat.id, "Usage: <code>/resolveerror &lt;error_id&gt;</code>")
        return
    if coordinator.store is None:
        await _reply(coordinator, message.chat.id, "⚠️ Persistence store unavailable.")
        return
    updated = coordinator.store.update_error_event_status(
        error_id,
        status="resolved",
        resolved_by=message.from_user.id if message.from_user else None,
    )
    if updated is None:
        await _reply(coordinator, message.chat.id, f"⚠️ Error <code>{esc_html(error_id)}</code> not found.")
        return
    await _reply(coordinator, message.chat.id, f"✅ Error <code>{esc_html(error_id)}</code> marked resolved.")


async def cmd_quick_exporterrors(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Error Center command.")
        return
    from aiogram.types import BufferedInputFile

    rows = coordinator.store.list_error_events(limit=500) if coordinator.store is not None else []
    doc_file = BufferedInputFile(
        json.dumps(rows, indent=2, default=str).encode("utf-8"),
        filename="kayi_error_events.json",
    )
    target_chat = coordinator.config.owner_id if _is_group(message) else message.chat.id
    await coordinator.bot.send_document(
        chat_id=target_chat,
        document=doc_file,
        caption=f"🚨 {len(rows)} error events",
    )
    if _is_group(message):
        await _reply(coordinator, message.chat.id, "📤 Error export sent privately to owner DM.")


async def cmd_quick_testerror(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Error Center command.")
        return
    from app.telegram.error_center import capture_error

    try:
        raise RuntimeError("Synthetic /testerror diagnostic event")
    except RuntimeError as exc:
        err_id = await capture_error(
            exc,
            coordinator=coordinator,
            severity="warning",
            module="app.telegram.handlers.admin_quick_ops",
            handler="cmd_quick_testerror",
            command="/testerror",
            notify_owner=True,
        )
    await _reply(
        coordinator,
        message.chat.id,
        f"🧪 Recorded synthetic error event: <code>{esc_html(err_id)}</code>",
    )


async def cmd_quick_healthcheck(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Health Center command.")
        return
    from app.telegram.health_center import run_health_checks

    report = run_health_checks(coordinator)
    lines = [
        f"🩺 <b>Health Check</b> · {report['passed']} passed · {report['warnings']} warn · {report['errors']} err"
    ]
    for c in report["checks"]:
        icon = "✅" if c["status"] == "ok" else ("⚠️" if c["status"] == "warn" else "❌")
        lines.append(f"{icon} <b>{esc_html(c['name'])}:</b> {esc_html(c['detail'])}")
    await _reply(coordinator, message.chat.id, "\n".join(lines))


async def cmd_quick_healthreport(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    await cmd_quick_healthcheck(message, coordinator, access)


async def cmd_quick_retestall(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Health Center command.")
        return
    from app.telegram.error_center import safe_retest_error

    rows = coordinator.store.list_error_events(status="open", limit=20) if coordinator.store else []
    passed = 0
    for r in rows:
        res = await safe_retest_error(coordinator, str(r.get("error_id") or ""))
        if res.get("ok"):
            passed += 1
    await _reply(
        coordinator,
        message.chat.id,
        f"🧪 Retested {len(rows)} open error(s): {passed} passed, {len(rows) - passed} non-passing.",
    )


async def cmd_quick_healthfix(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only Health Center command.")
        return
    from app.telegram.health_center import apply_safe_health_repairs

    res = apply_safe_health_repairs(coordinator)
    if res["repaired_count"] == 0:
        await _reply(coordinator, message.chat.id, "🛠️ Health fix: 0 repairs needed.")
        return
    details = "\n".join(f"• {esc_html(r)}" for r in res["repairs"])
    await _reply(coordinator, message.chat.id, f"🛠️ <b>Applied {res['repaired_count']} safe repair(s):</b>\n{details}")


async def cmd_quick_readiness(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.has("datasets.view"):
        await _reply(coordinator, message.chat.id, "⛔ Permission denied (datasets.view).")
        return
    args = split_command_args(message.text or "")
    uid = args[0].strip().lower() if args else ""
    if not uid:
        await _reply(coordinator, message.chat.id, "Usage: <code>/readiness &lt;universe_id&gt;</code>")
        return
    if not access.can_access_universe(uid):
        await _reply(coordinator, message.chat.id, "⛔ Universe access denied.")
        return
    from app.telegram.handlers.admin_chars import render_universe_readiness

    doc = render_universe_readiness(coordinator, uid)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)


async def cmd_quick_releaseuniverse(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text or "")
    uid = args[0].strip().lower() if args else ""
    actor = str(message.from_user.id) if message.from_user else "owner"
    if uid == "naruto":
        from app.database.naruto_loader import apply_naruto_resolved_overlay

        res = apply_naruto_resolved_overlay(coordinator.db, store=coordinator.store, actor_id=actor)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        archived_ids = (
            set(coordinator.store.list_archived_character_ids())
            if coordinator.store is not None and hasattr(coordinator.store, "list_archived_character_ids")
            else set()
        )
        approved_ids = [
            c.character_id
            for c in coordinator.db.list_characters("naruto", status=EvaluationStatus.APPROVED)
            if c.character_id not in archived_ids
            and (
                coordinator.store is None
                or not hasattr(coordinator.store, "is_character_gameplay_enabled")
                or coordinator.store.is_character_gameplay_enabled(c.character_id)
            )
        ]
        pub_ver = ""
        if approved_ids:
            manifest, _ = coordinator.db.publish_dataset(
                "naruto", f"naruto-overlay-{ts}", kind=DatasetKind.PRODUCTION, character_ids=approved_ids
            )
            pub_ver = manifest.dataset_version
        coordinator.record_admin_audit(actor, "release_universe", target_type="universe", target_id="naruto", details={**res, "published_version": pub_ver})
        await _reply(
            coordinator,
            message.chat.id,
            f"🚀 <b>Released naruto overlay</b>\n• Approved: {res['approved']}/{res['target_count']}\n• Descriptions: {res['descriptions_published']}\n• Dataset: <code>{esc_html(pub_ver)}</code>",
        )
        return
    if uid != "attack_on_titan":
        await _reply(coordinator, message.chat.id, "Usage: <code>/releaseuniverse &lt;attack_on_titan|naruto&gt;</code>")
        return
    from app.database.aot_loader import release_attack_on_titan_universe

    res = release_attack_on_titan_universe(
        coordinator.db,
        store=coordinator.store,
        activate=True,
        actor_id=actor,
    )
    coordinator.record_admin_audit(
        actor,
        "release_universe",
        target_type="universe",
        target_id=uid,
        details=res,
    )
    media_note = "Skipped (MEDIA_CHANNEL_ID not configured)"
    if getattr(coordinator.config, "media_channel_id", ""):
        import asyncio

        asyncio.create_task(
            _run_universe_media_sync(coordinator, universe_id=uid, mode="sync", actor_id=actor)
        )
        media_note = "Background media sync started"
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"🚀 <b>Released {esc_html(uid)}</b>\n"
            f"• Characters: {res['total_characters']}\n"
            f"• Descriptions: {res['descriptions_published']}\n"
            f"• Artwork records: {res.get('artwork_records', 0)}\n"
            f"• Media sync: {esc_html(media_note)}\n"
            f"• Dataset: <code>{esc_html(str(res['published_version']))}</code>\n"
            f"• Active: {'Yes' if res['active'] else 'No'}"
        ),
    )


async def cmd_quick_replaceartmanifest(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text or "")
    if not args:
        await _reply(coordinator, message.chat.id, "Usage: <code>/replaceartmanifest &lt;json_path&gt; [--apply]</code>")
        return
    allowed_root = Path("data/research").resolve()
    path = Path(args[0]).resolve()
    if allowed_root not in path.parents:
        await _reply(coordinator, message.chat.id, "⛔ Manifest path must be inside data/research/.")
        return
    if not path.exists():
        await _reply(coordinator, message.chat.id, f"⚠️ File not found: <code>{esc_html(str(path))}</code>")
        return
    dry_run = "--apply" not in args
    manifest = json.loads(path.read_text(encoding="utf-8"))
    from app.telegram.media_maintenance import (
        apply_bulk_artwork_manifest,
        render_bulk_art_progress,
        run_bulk_artwork_manifest_job,
    )

    actor = str(message.from_user.id) if message.from_user else "owner"
    if dry_run:
        res = await apply_bulk_artwork_manifest(coordinator, manifest, actor_id=actor, dry_run=True)
        if not res.get("ok"):
            await _reply(coordinator, message.chat.id, f"❌ {esc_html(str(res.get('error')))}")
            return
        await _reply(
            coordinator,
            message.chat.id,
            (
                f"🖼 <b>Bulk Artwork Manifest (Preview)</b>\n"
                f"• Total: {res['total']} · Eligible: {res['eligible']} · Unavailable: {res.get('unavailable', 0)}\n"
                f"• Skipped owner: {res['skipped_owner']} · Skipped archived: {res['skipped_archived']}"
            ),
        )
        return

    import asyncio

    init_doc = render_bulk_art_progress({"status": "running", "total": len(manifest), "eligible_total": len(manifest)})
    sent = await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=init_doc)
    msg_id = int(getattr(sent, "message_id", 0) or 0)
    asyncio.create_task(
        run_bulk_artwork_manifest_job(
            coordinator,
            manifest,
            actor_id=actor,
            chat_id=message.chat.id,
            message_id=msg_id,
        )
    )


async def cmd_quick_reconcilemedia(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text or "")
    dry_run = "--apply" not in args
    from app.telegram.media_maintenance import reconcile_media_state

    res = reconcile_media_state(coordinator, dry_run=dry_run)
    if not res.get("ok"):
        await _reply(coordinator, message.chat.id, f"❌ {esc_html(str(res.get('error')))}")
        return
    mode_lbl = "Preview" if dry_run else "Applied"
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"🩺 <b>Media State Reconciliation ({mode_lbl})</b>\n"
            f"• Active: {res['total_active']} · Archived skipped: {res['archived_skipped']}\n"
            f"• Verified source: {res['verified_source']} · Missing source: {res['missing_source']}\n"
            f"• Cached file_id: {res['cached_file_id']} · Canonical posts: {res['canonical_channel_post']}\n"
            f"• Pending sync: {res['pending_sync']} · Failed sync: {res['failed_sync']}"
        ),
    )


async def cmd_quick_artjob(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    from app.telegram.media_maintenance import render_bulk_art_progress

    raw = coordinator.store.get_setting("bulk_art_job", "{}") if coordinator.store else "{}"
    job = json.loads(raw or "{}")
    if not job:
        await _reply(coordinator, message.chat.id, "ℹ️ No bulk artwork replacement job recorded yet.")
        return
    doc = render_bulk_art_progress(job)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)


async def cmd_quick_reconcileroster(
    message: Message, coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> None:
    if not access.is_owner:
        await _reply(coordinator, message.chat.id, "⛔ Owner-only command.")
        return
    args = split_command_args(message.text or "")
    uid = args[0].strip().lower() if args else ""
    if uid not in {"naruto", "one_piece"}:
        await _reply(coordinator, message.chat.id, "Usage: <code>/reconcileroster &lt;naruto|one_piece&gt;</code>")
        return

    research_ids: set[str] = set()
    if uid == "naruto":
        p = Path("data/naruto_evaluated_60_dataset.resolved.json")
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            research_ids = {str(c["character_id"]) for c in (d.get("characters") or []) if isinstance(c, dict) and c.get("character_id")}
    else:
        p = Path("data/audit/public_character_info_candidates.json")
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            items = d.get("candidates") if isinstance(d, dict) else d
            if isinstance(items, list):
                research_ids = {
                    str(c["character_id"])
                    for c in items
                    if isinstance(c, dict) and str(c.get("character_id") or "").startswith("one_piece")
                }

    live_chars = coordinator.db.list_characters(uid)
    live_ids = {c.character_id for c in live_chars}
    archived_ids = (
        set(coordinator.store.list_archived_character_ids())
        if coordinator.store is not None and hasattr(coordinator.store, "list_archived_character_ids")
        else set()
    )
    disabled_count = sum(
        1
        for c in live_chars
        if coordinator.store is not None
        and hasattr(coordinator.store, "is_character_gameplay_enabled")
        and not coordinator.store.is_character_gameplay_enabled(c.character_id)
    )
    approved_count = sum(1 for c in live_chars if c.status is EvaluationStatus.APPROVED)
    missing = sorted(research_ids - live_ids)
    await _reply(
        coordinator,
        message.chat.id,
        (
            f"📊 <b>Roster Reconciliation · {esc_html(uid)}</b>\n"
            f"• Research IDs: {len(research_ids)} · Live DB: {len(live_ids)}\n"
            f"• Approved: {approved_count} · Archived: {len(archived_ids & live_ids)} · Disabled: {disabled_count}\n"
            f"• Missing in DB: {len(missing)}"
            + (f" (e.g. {', '.join(missing[:5])})" if missing else "")
        ),
    )
