"""Character Management 2.0 UI & handlers (Browser, Collapsible Profile, Wizard)."""

from __future__ import annotations

import html
import re
from typing import Any

from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.database import (
    EvaluationStatus,
    ImageMetadata,
    ImageValidationStatus,
    RARITY_TIERS,
    SpeciesKind,
    get_naruto_batch_map,
)
from app.scoring import SCORING_ROLES
from app.scoring.rarity_v02 import classify_rarity_v02
from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.media import MediaPipeline, UnsafeMediaURLError, validate_media_url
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
    edit_rich_message_safe,
    send_message_safe,
    send_rich_message_safe,
)
from app.telegram.service import ArenaTelegramCoordinator
from app.telegram.texts import esc

CHARS_PER_PAGE = 48
RANGE_SIZE = 12


def _slugify_id(universe_id: str, name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    prefix = re.sub(r"[^a-z0-9]+", "_", universe_id.lower()).strip("_")
    return f"{prefix}_{slug}"[:48]


def _get_browser_filters(
    coordinator: ArenaTelegramCoordinator, admin_id: str, universe_id: str
) -> dict[str, str]:
    flt = coordinator.get_char_browser_filter(admin_id, universe_id)
    flt.setdefault("avail", "active")
    flt.setdefault("desc", "all")
    flt.setdefault("range", "0")
    return flt


def _filter_characters(
    coordinator: ArenaTelegramCoordinator,
    admin_id: str,
    universe_id: str,
) -> tuple[list[Any], dict[str, str], dict[str, int]]:
    flt = _get_browser_filters(coordinator, admin_id, universe_id)
    all_chars = coordinator.db.list_characters(universe_id=universe_id)
    archived_ids = (
        coordinator.store.list_archived_character_ids() if coordinator.store else set()
    )

    counts = {
        "total": len(all_chars),
        "draft": sum(1 for c in all_chars if c.status is EvaluationStatus.DRAFT),
        "review": sum(1 for c in all_chars if c.status is EvaluationStatus.REVIEW),
        "approved": sum(1 for c in all_chars if c.status is EvaluationStatus.APPROVED),
        "archived": sum(1 for c in all_chars if c.character_id in archived_ids),
    }

    st_flt = flt.get("status", "all")
    rar_flt = flt.get("rarity", "all")
    img_flt = flt.get("image", "all")
    desc_flt = flt.get("desc", "all")
    avail_flt = flt.get("avail", "active")
    batch_flt = flt.get("batch", "all")
    query_txt = flt.get("query", "").strip().lower()
    batch_map = get_naruto_batch_map() if (universe_id == "naruto" and batch_flt != "all") else {}

    filtered: list[Any] = []
    for ch in all_chars:
        is_arch = ch.character_id in archived_ids
        if avail_flt == "active" and is_arch:
            continue
        if avail_flt == "archived" and not is_arch:
            continue
        if st_flt != "all" and ch.status.value != st_flt:
            continue
        if rar_flt != "all" and ch.rarity != rar_flt:
            continue
        if img_flt == "verified" and ch.image.status is not ImageValidationStatus.VERIFIED:
            continue
        if img_flt == "pending" and ch.image.status is not ImageValidationStatus.PENDING:
            continue
        if img_flt == "missing" and ch.image.url_or_ref.strip():
            continue
        info = coordinator.public_info_map.get(ch.character_id)
        has_pub_desc = bool(info and info.approved and info.draft_description.strip())
        if desc_flt == "published" and not has_pub_desc:
            continue
        if desc_flt == "missing" and has_pub_desc:
            continue
        if batch_flt != "all" and batch_map.get(ch.character_id, "other") != batch_flt:
            continue
        if query_txt:
            hay = " ".join([ch.character_id, ch.name, *ch.aliases]).lower()
            if query_txt not in hay:
                continue
        filtered.append(ch)
    return filtered, flt, counts


def render_chars_home(
    coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> RichDocument:
    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
    ]
    archived_ids = (
        coordinator.store.list_archived_character_ids() if coordinator.store else set()
    )
    rows: list[tuple[str, str]] = []
    buttons: list[tuple[RichButton, ...]] = []
    missing_art_total = 0
    missing_desc_total = 0
    review_total = 0

    for u in universes:
        chars = coordinator.db.list_characters(u.universe_id)
        rev_cnt = sum(1 for c in chars if c.status is EvaluationStatus.REVIEW)
        app_cnt = sum(1 for c in chars if c.status is EvaluationStatus.APPROVED)
        arch_cnt = sum(1 for c in chars if c.character_id in archived_ids)
        miss_art = sum(1 for c in chars if not c.image.url_or_ref.strip())
        miss_desc = sum(
            1
            for c in chars
            if not (
                (info := coordinator.public_info_map.get(c.character_id))
                and info.approved
                and info.draft_description.strip()
            )
        )
        missing_art_total += miss_art
        missing_desc_total += miss_desc
        review_total += rev_cnt
        rows.append(
            (
                u.name,
                f"{len(chars)} total · {app_cnt} appr · {rev_cnt} rev · {arch_cnt} arch",
            )
        )
        row_btns = [
            RichButton(f"📚 {u.name} ({len(chars)})", callback_data=f"adm:chars:{u.universe_id}:all:0")
        ]
        if access.has("characters.create", universe_id=u.universe_id):
            row_btns.append(
                RichButton("+ Add", callback_data=f"adm:chwiz:start:{u.universe_id}", style=STYLE_SUCCESS)
            )
        buttons.append(tuple(row_btns))

    attention: list[str] = []
    if review_total:
        attention.append(f"• {review_total} awaiting evaluation review")
    if missing_art_total:
        attention.append(f"• {missing_art_total} missing artwork")
    if missing_desc_total:
        attention.append(f"• {missing_desc_total} without published description")
    if not attention:
        attention.append("• All characters have descriptions and artwork")

    blocks: list[Any] = [
        RichTable(headers=("Universe", "Roster"), rows=tuple(rows))
        if rows
        else RichParagraph("No accessible universes."),
        RichExpandableQuote("\n".join(attention), label="Attention"),
    ]
    return RichDocument(
        title="📚 Character Management 2.0",
        subtitle="Select a universe to browse, filter, edit, or add characters.",
        blocks=tuple(blocks),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_char_browser_v2(
    coordinator: ArenaTelegramCoordinator,
    admin_id: str,
    universe_id: str,
    *,
    page: int = 0,
    access: EffectiveAccess | None = None,
) -> RichDocument:
    filtered, flt, counts = _filter_characters(coordinator, admin_id, universe_id)
    total_pages = max(1, (len(filtered) + CHARS_PER_PAGE - 1) // CHARS_PER_PAGE)
    safe_page = max(0, min(page, total_pages - 1))
    page_items = filtered[safe_page * CHARS_PER_PAGE : (safe_page + 1) * CHARS_PER_PAGE]
    start_num = safe_page * CHARS_PER_PAGE + 1

    # Compact two-column numbered character list (48/page, continuous numbering)
    two_col_lines: list[str] = []
    for idx in range(0, len(page_items), 2):
        c1 = page_items[idx]
        n1 = start_num + idx
        col1 = f"<b>{n1}.</b> {esc(c1.name[:16])}"
        if idx + 1 < len(page_items):
            c2 = page_items[idx + 1]
            n2 = start_num + idx + 1
            col2 = f"<b>{n2}.</b> {esc(c2.name[:16])}"
            two_col_lines.append(f"{col1}  ·  {col2}")
        else:
            two_col_lines.append(col1)

    summary = RichParagraph(
        f"Total {counts['total']} · Approved {counts['approved']} · Review {counts['review']} · Matching {len(filtered)}",
        bold_label="Roster",
    )
    list_block = RichParagraph(
        "\n".join(two_col_lines) if two_col_lines else "<i>No characters match the current filters.</i>",
        raw_html=True,
    )

    blocks: list[Any] = [summary, list_block]

    # Four range buttons covering 12 characters each (no 48 individual buttons!)
    range_btns: list[RichButton] = []
    for r_i in range(4):
        r_start = r_i * RANGE_SIZE
        if r_start >= len(page_items):
            break
        r_end = min(len(page_items), (r_i + 1) * RANGE_SIZE)
        range_btns.append(
            RichButton(
                f"{start_num + r_start}–{start_num + r_end - 1}",
                callback_data=f"adm:chrange:{universe_id}:{r_i}:{safe_page}",
            )
        )

    top_buttons: list[tuple[RichButton, ...]] = []
    if range_btns:
        top_buttons.append(tuple(range_btns))

    ctrl_row: list[RichButton] = [
        RichButton("🎛️ Filters", callback_data=f"adm:chfltscreen:{universe_id}"),
        RichButton("🔍 Search", callback_data=f"adm:chsearch:{universe_id}", style=STYLE_PRIMARY),
    ]
    if access is None or access.has("characters.create", universe_id=universe_id):
        ctrl_row.append(
            RichButton("+ Add", callback_data=f"adm:chwiz:start:{universe_id}", style=STYLE_SUCCESS)
        )
    top_buttons.append(tuple(ctrl_row))

    if access is None or access.has("characters.approve", universe_id=universe_id):
        batch_rows: list[tuple[RichButton, ...]] = [
            (
                RichButton("Submit Drafts", callback_data=f"adm:chsuball:{universe_id}", style=STYLE_PRIMARY),
                RichButton("Approve Non-Held", callback_data=f"adm:chappall:{universe_id}", style=STYLE_SUCCESS),
            )
        ]
        if access is None or access.is_owner:
            batch_rows.append(
                (
                    RichButton("🚀 Approve & Publish All Eligible", callback_data=f"adm:chapppub:{universe_id}", style=STYLE_SUCCESS),
                    RichButton("📝 Publish All Descriptions", callback_data=f"adm:chdescpuball:{universe_id}"),
                )
            )
        blocks.append(
            RichCollapsibleSection(
                summary="Batch Actions",
                expanded=False,
                blocks=(RichParagraph("Submit drafts, approve Review characters, or approve & publish all eligible."),),
                embedded_buttons=tuple(batch_rows),
            )
        )

    # Default-colored navigation arrows + green current page indicator
    page_nav: list[RichButton] = []
    if safe_page > 0:
        page_nav.append(RichButton("«", callback_data=f"adm:chars:{universe_id}:{flt['status']}:{safe_page - 1}"))
    page_nav.append(
        RichButton(
            f"Page {safe_page + 1}/{total_pages}",
            callback_data=f"adm:chars:{universe_id}:{flt['status']}:{safe_page}",
            style=STYLE_SUCCESS,
        )
    )
    if safe_page + 1 < total_pages:
        page_nav.append(RichButton("»", callback_data=f"adm:chars:{universe_id}:{flt['status']}:{safe_page + 1}"))

    return RichDocument(
        title=f"📚 {universe_id} Characters",
        subtitle=f"Avail: {flt.get('avail', 'active')} · Status: {flt['status']}"
        + (f" · Search: {flt['query']}" if flt.get("query") else ""),
        blocks=tuple(blocks),
        top_buttons=tuple(top_buttons),
        footer_buttons=(
            tuple(page_nav),
            (
                RichButton("« Universes", callback_data="adm:chars:menu", style=STYLE_PRIMARY),
                RichButton("« Admin", callback_data="adm:dash", style=STYLE_PRIMARY),
            ),
        ),
    )


def render_char_range_picker(
    coordinator: ArenaTelegramCoordinator,
    admin_id: str,
    universe_id: str,
    *,
    range_idx: int = 0,
    page: int = 0,
) -> RichDocument:
    """Dedicated numbered selection screen for one 12-character range."""
    filtered, flt, _counts = _filter_characters(coordinator, admin_id, universe_id)
    total_pages = max(1, (len(filtered) + CHARS_PER_PAGE - 1) // CHARS_PER_PAGE)
    safe_page = max(0, min(page, total_pages - 1))
    page_items = filtered[safe_page * CHARS_PER_PAGE : (safe_page + 1) * CHARS_PER_PAGE]
    start_num = safe_page * CHARS_PER_PAGE + 1
    safe_range = max(0, min(range_idx, 3))
    slice_items = page_items[safe_range * RANGE_SIZE : (safe_range + 1) * RANGE_SIZE]
    range_start = start_num + safe_range * RANGE_SIZE
    range_end = range_start + max(0, len(slice_items) - 1)

    lines = [
        f"<b>{range_start + i}.</b> {esc(ch.name)} ({esc(ch.rarity)})"
        for i, ch in enumerate(slice_items)
    ]
    num_rows: list[tuple[RichButton, ...]] = []
    row: list[RichButton] = []
    for i, ch in enumerate(slice_items):
        num = range_start + i
        row.append(RichButton(str(num), callback_data=f"adm:chview:{ch.character_id}"))
        if len(row) == 4:
            num_rows.append(tuple(row))
            row = []
    if row:
        num_rows.append(tuple(row))

    return RichDocument(
        title=f"🔢 Select Character ({range_start}–{range_end})",
        subtitle=f"{universe_id} · Page {safe_page + 1}/{total_pages}",
        blocks=(
            RichParagraph("\n".join(lines) if lines else "Empty range.", raw_html=True),
        ),
        top_buttons=tuple(num_rows),
        footer_buttons=(
            (
                RichButton(
                    "« Back to List",
                    callback_data=f"adm:chars:{universe_id}:{flt['status']}:{safe_page}",
                    style=STYLE_PRIMARY,
                ),
            ),
        ),
    )


def render_char_filter_screen(
    coordinator: ArenaTelegramCoordinator, admin_id: str, universe_id: str
) -> RichDocument:
    """Separate combined filter screen for Character Browser."""
    flt = _get_browser_filters(coordinator, admin_id, universe_id)
    return RichDocument(
        title=f"🎛️ Filters · {universe_id}",
        subtitle="Combined character browser filters",
        blocks=(
            RichTable(
                headers=("Filter", "Active"),
                rows=(
                    ("Availability", flt.get("avail", "active")),
                    ("Status", flt.get("status", "all")),
                    ("Rarity", flt.get("rarity", "all")),
                    ("Artwork", flt.get("image", "all")),
                    ("Description", flt.get("desc", "all")),
                    ("Search", flt.get("query") or "—"),
                ),
            ),
        ),
        top_buttons=(
            (
                RichButton(f"Avail: {flt.get('avail', 'active')}", callback_data=f"adm:chflt:{universe_id}:avail:cycle"),
                RichButton(f"Status: {flt['status']}", callback_data=f"adm:chflt:{universe_id}:status:cycle"),
            ),
            (
                RichButton(f"Rarity: {flt['rarity']}", callback_data=f"adm:chflt:{universe_id}:rarity:cycle"),
                RichButton(f"Artwork: {flt['image']}", callback_data=f"adm:chflt:{universe_id}:image:cycle"),
            ),
            (
                RichButton(f"Desc: {flt.get('desc', 'all')}", callback_data=f"adm:chflt:{universe_id}:desc:cycle"),
                RichButton("Reset All", callback_data=f"adm:chreset:{universe_id}", style=STYLE_DANGER),
            ),
        ),
        footer_buttons=(
            (
                RichButton(
                    "« Apply & Back",
                    callback_data=f"adm:chars:{universe_id}:{flt['status']}:0",
                    style=STYLE_PRIMARY,
                ),
            ),
        ),
    )


def render_char_profile_v2(
    coordinator: ArenaTelegramCoordinator,
    admin_id: str,
    character_id: str,
    access: EffectiveAccess,
) -> RichDocument:
    ch = coordinator.db.get_character_entry(character_id)
    expanded = coordinator.get_expanded_char_sections(admin_id)
    arch_state = (
        coordinator.store.get_character_archive_state(character_id)
        if coordinator.store
        else None
    )
    is_arch = bool(arch_state and arch_state.get("is_archived"))
    gameplay_on = True if arch_state is None else bool(arch_state.get("gameplay_enabled", True))

    desc_state = (
        coordinator.store.get_character_description_state(character_id)
        if coordinator.store
        else None
    )
    pub_info = coordinator.public_info_map.get(character_id)
    pub_desc = (
        desc_state["published_text"]
        if desc_state and desc_state.get("approved")
        else (pub_info.draft_description if pub_info and pub_info.approved else "")
    )
    draft_desc = desc_state["draft_text"] if desc_state else pub_desc

    # Pending gameplay change check vs latest published dataset
    latest_ver = coordinator.db.get_latest_published_version(
        ch.universe_id, kind=coordinator.config.dataset_kind
    )
    pending_gp = "Not published yet"
    if latest_ver:
        try:
            rec = coordinator.db.get_character(latest_ver, ch.character_id)
            if rec.power != ch.power or dict(rec.fit) != (dict(ch.fit) if ch.fit else {}):
                pending_gp = "Modified since last dataset publication"
            else:
                pending_gp = f"Synced ({latest_ver[:18]})"
        except Exception:
            pending_gp = "New (not in latest published dataset)"

    overview_table = RichTable(
        headers=("Field", "Value"),
        rows=(
            ("ID", ch.character_id),
            ("Universe", ch.universe_id),
            ("Incarnation", ch.canonical_version),
            ("Aliases", ", ".join(ch.aliases) if ch.aliases else "—"),
            ("Status", f"{ch.status.value}{' · Archived' if is_arch else ''}"),
            ("Rarity / Power", f"{ch.rarity} · Power {ch.power if ch.power is not None else '—'}"),
            ("Gameplay", f"{'Enabled' if gameplay_on and not is_arch else 'Disabled'} · {pending_gp}"),
        ),
    )

    sections: list[Any] = []
    asset = coordinator.store.get_media_asset_by_character(ch.character_id) if coordinator.store is not None else None
    photo_ref = (
        str(asset.get("telegram_file_id") or "").strip()
        if asset and asset.get("upload_status") == "uploaded"
        else ""
    ) or ch.image.url_or_ref.strip()
    if photo_ref:
        sections.append(RichMediaBlock(kind="photo", ref=photo_ref, caption=f"{ch.name} ({ch.character_id})"))
    sections.append(overview_table)

    # 1. Identity section
    id_btns: list[tuple[RichButton, ...]] = []
    if access.has("characters.edit", universe_id=ch.universe_id):
        id_btns.append(
            (
                RichButton("✏️ Name", callback_data=f"adm:ch2:name:{ch.character_id}"),
                RichButton("🏷️ Aliases", callback_data=f"adm:ch2:aliases:{ch.character_id}"),
                RichButton("🧬 Incarnation", callback_data=f"adm:ch2:ver:{ch.character_id}"),
            )
        )
    sections.append(
        RichCollapsibleSection(
            summary="Identity & Aliases",
            count_label=f"{len(ch.aliases)} alias(es)",
            expanded="identity" in expanded,
            toggle_callback=f"adm:ch2sec:{ch.character_id}:identity",
            blocks=(RichParagraph(f"Permanent ID: {ch.character_id} · Species: {ch.species.value}"),),
            embedded_buttons=tuple(id_btns),
        )
    )

    # 2. Description section
    desc_revs = (
        coordinator.store.list_character_revisions(character_id, revision_kind="description", limit=3)
        if coordinator.store
        else []
    )
    desc_btns: list[tuple[RichButton, ...]] = []
    if access.has("descriptions.edit", universe_id=ch.universe_id) or access.has("characters.edit", universe_id=ch.universe_id):
        desc_btns.append(
            (
                RichButton("✏️ Edit Draft", callback_data=f"adm:ch2:descedit:{ch.character_id}"),
                RichButton("👁️ Preview", callback_data=f"adm:ch2:descprev:{ch.character_id}"),
            )
        )
    if access.has("descriptions.publish", universe_id=ch.universe_id) or access.has("characters.approve", universe_id=ch.universe_id):
        desc_btns.append(
            (RichButton("🚀 Publish Description", callback_data=f"adm:ch2:descpub:{ch.character_id}", style=STYLE_SUCCESS),)
        )
    if desc_revs and (access.has("descriptions.edit", universe_id=ch.universe_id) or access.has("characters.edit", universe_id=ch.universe_id)):
        desc_btns.append(
            (RichButton("↩️ Restore Previous", callback_data=f"adm:ch2:rev:{desc_revs[0]['revision_id']}"),)
        )
    sections.append(
        RichCollapsibleSection(
            summary="Description",
            count_label="Published" if pub_desc else ("Draft" if draft_desc else "Missing"),
            expanded="desc" in expanded,
            toggle_callback=f"adm:ch2sec:{ch.character_id}:desc",
            blocks=(
                RichExpandableQuote(
                    draft_desc or "No description drafted yet.",
                    label="Current Draft / Published",
                ),
            ),
            embedded_buttons=tuple(desc_btns),
        )
    )

    # 3. Artwork section
    art_revs = (
        coordinator.store.list_character_revisions(character_id, revision_kind="artwork", limit=3)
        if coordinator.store
        else []
    )
    art_btns: list[tuple[RichButton, ...]] = []
    if access.has("media.edit", universe_id=ch.universe_id):
        art_btns.append(
            (
                RichButton("🖼️ Upload / Replace", callback_data=f"adm:mrep:{ch.character_id}", style=STYLE_PRIMARY),
                RichButton("👁️ Preview", callback_data=f"adm:mprev:{ch.character_id}"),
            )
        )
        if art_revs:
            art_btns.append(
                (RichButton("↩️ Restore Artwork", callback_data=f"adm:ch2:rev:{art_revs[0]['revision_id']}"),)
            )
    sections.append(
        RichCollapsibleSection(
            summary="Artwork & Cache",
            count_label=ch.image.status.value,
            expanded="art" in expanded,
            toggle_callback=f"adm:ch2sec:{ch.character_id}:art",
            blocks=(
                RichParagraph(ch.image.url_or_ref or "None", bold_label="Source"),
            ),
            embedded_buttons=tuple(art_btns),
        )
    )

    # 4. Evaluation section
    fit_summary = (
        " · ".join(f"{r[:3].title()}={ch.fit[r]}" for r in SCORING_ROLES)
        if ch.fit is not None
        else "Incomplete"
    )
    ev_btns: list[tuple[RichButton, ...]] = []
    if access.has("characters.edit", universe_id=ch.universe_id):
        if ch.status is EvaluationStatus.APPROVED:
            ev_btns.append((RichButton("↩️ Reopen to Draft", callback_data=f"adm:chreopen:{ch.character_id}"),))
        else:
            ev_btns.append(
                (
                    RichButton("⚡ Set Power (1-5)", callback_data=f"adm:ch2:power:{ch.character_id}"),
                    RichButton("🎯 Edit Role Fits", callback_data=f"adm:ch2:fits:{ch.character_id}"),
                )
            )
    if access.has("characters.approve", universe_id=ch.universe_id):
        if ch.status is EvaluationStatus.DRAFT:
            ev_btns.append((RichButton("📤 Submit Review", callback_data=f"adm:chsub:{ch.character_id}", style=STYLE_PRIMARY),))
        elif ch.status is EvaluationStatus.REVIEW:
            ev_btns.append((RichButton("✅ Approve", callback_data=f"adm:chappr:{ch.character_id}", style=STYLE_SUCCESS),))
    sections.append(
        RichCollapsibleSection(
            summary="Evaluation & Rarity",
            count_label=f"{ch.rarity} · P{ch.power if ch.power is not None else '?'}",
            expanded="eval" in expanded,
            toggle_callback=f"adm:ch2sec:{ch.character_id}:eval",
            blocks=(
                RichParagraph(fit_summary, bold_label="Role Fits"),
                RichParagraph(f"{len(ch.evidence)} evidence item(s)", bold_label="Evidence"),
            ),
            embedded_buttons=tuple(ev_btns),
        )
    )

    # 5. Availability & Archival
    av_btns: list[tuple[RichButton, ...]] = []
    if access.has("characters.archive", universe_id=ch.universe_id) or access.has("characters.restore", universe_id=ch.universe_id):
        av_btns.append(
            (
                RichButton(
                    "♻️ Restore Character" if is_arch else "🗄️ Archive Character",
                    callback_data=f"adm:ch2:{'unarch' if is_arch else 'arch'}:{ch.character_id}",
                    style=STYLE_SUCCESS if is_arch else STYLE_DANGER,
                ),
            )
        )
    sections.append(
        RichCollapsibleSection(
            summary="Availability & Archive",
            count_label="Archived" if is_arch else "Active",
            expanded="avail" in expanded,
            toggle_callback=f"adm:ch2sec:{ch.character_id}:avail",
            blocks=(RichParagraph("Archived characters are hidden from active roster controls."),),
            embedded_buttons=tuple(av_btns),
        )
    )

    return RichDocument(
        title=f"🧬 {ch.name}",
        subtitle=f"{ch.universe_id} · {ch.character_id}",
        blocks=tuple(sections),
        footer_buttons=(
            (
                RichButton("« Back to List", callback_data=f"adm:chars:{ch.universe_id}:all:0", style=STYLE_PRIMARY),
                RichButton("« Admin", callback_data="adm:dash", style=STYLE_PRIMARY),
            ),
        ),
    )


def render_wizard_doc(
    coordinator: ArenaTelegramCoordinator, admin_id: str, universe_id: str
) -> RichDocument:
    draft_row = (
        coordinator.store.get_character_wizard_draft(admin_id)
        if coordinator.store
        else None
    )
    payload = (
        dict(draft_row["payload"])
        if draft_row and draft_row["universe_id"] == universe_id
        else {"name": "", "aliases": [], "canonical_version": "Standard", "image_url": "", "description": "", "power": 3, "fit": {r: 3 for r in SCORING_ROLES}}
    )
    name = payload.get("name", "")
    power = int(payload.get("power", 3))
    fit = payload.get("fit") or {r: 3 for r in SCORING_ROLES}
    rarity = classify_rarity_v02(power=power, role_fits=fit).final_rarity

    dup_note = ""
    if name:
        cid = _slugify_id(universe_id, name)
        try:
            coordinator.db.get_character_entry(cid)
            dup_note = f"⚠️ Duplicate ID detected: {cid}"
        except Exception:
            dup_note = f"Ready ID: {cid}"

    return RichDocument(
        title=f"➕ Add Character · {universe_id}",
        subtitle="Draft saves automatically. Complete Details to create.",
        blocks=(
            RichTable(
                headers=("Section", "Current"),
                rows=(
                    ("Details", f"{name or '(required)'} · {payload.get('canonical_version', 'Standard')}"),
                    ("Artwork", payload.get("image_url") or "Optional"),
                    ("Description", f"{len(payload.get('description', ''))} chars"),
                    ("Evaluation", f"Power {power} · Auto-Rarity {rarity}"),
                ),
            ),
            RichParagraph(dup_note or "Set a character name to check duplicates.", bold_label="Readiness"),
        ),
        top_buttons=(
            (
                RichButton("✏️ Name", callback_data=f"adm:chwiz:name:{universe_id}"),
                RichButton("🧬 Incarnation", callback_data=f"adm:chwiz:ver:{universe_id}"),
            ),
            (
                RichButton("🖼️ Artwork URL", callback_data=f"adm:chwiz:art:{universe_id}"),
                RichButton("📝 Description", callback_data=f"adm:chwiz:desc:{universe_id}"),
            ),
            (
                RichButton("⚡ Power +1", callback_data=f"adm:chwiz:pwr:{universe_id}"),
                RichButton("✅ Create Character", callback_data=f"adm:chwiz:save:{universe_id}", style=STYLE_SUCCESS),
            ),
        ),
        footer_buttons=(
            (RichButton("« Cancel", callback_data=f"adm:chars:{universe_id}:all:0", style=STYLE_DANGER),),
        ),
    )


async def handle_chars_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    """Handle pending text/photo/document inputs for Character Management 2.0."""
    uid = str(message.from_user.id)
    text = (message.text or "").strip()

    if mode.startswith("ch2_"):
        cid = target_id
        ch = coordinator.db.get_character_entry(cid)
        field = mode[4:]
        if field in {"name", "aliases", "ver"}:
            if not access.has("characters.edit", universe_id=ch.universe_id):
                coordinator.clear_admin_input_state(uid)
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
                return True
            if not text:
                return True
            if field == "name":
                coordinator.db.update_character_identity(cid, name=text[:80])
            elif field == "aliases":
                aliases = [a.strip() for a in text.split(",") if a.strip()]
                coordinator.db.update_character_identity(cid, aliases=aliases)
            else:
                coordinator.db.update_character_identity(cid, canonical_version=text[:80])
            coordinator.invalidate_character_cache(cid)
            coordinator.clear_admin_input_state(uid)
            coordinator.record_admin_audit(uid, f"character_{field}_updated", target_type="character", target_id=cid)
            doc = render_char_profile_v2(coordinator, uid, cid, access)
            await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
            return True

        if field == "desc":
            if not (access.has("descriptions.edit", universe_id=ch.universe_id) or access.has("characters.edit", universe_id=ch.universe_id)):
                coordinator.clear_admin_input_state(uid)
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
                return True
            if not text:
                return True
            if coordinator.store:
                prev = coordinator.store.get_character_description_state(cid)
                if prev:
                    coordinator.store.record_character_revision(
                        cid, revision_kind="description", payload=prev, actor_id=uid
                    )
                publish_now = access.is_owner
                coordinator.store.save_character_description_state(
                    cid,
                    draft_text=text,
                    published_text=text if publish_now else (prev["published_text"] if prev else ""),
                    approved=True if publish_now else (bool(prev["approved"]) if prev else False),
                    updated_by=uid,
                    published_at=ch.updated_at if publish_now else None,
                )
            if access.is_owner:
                coordinator.apply_published_description(cid, text, approved=True)
            coordinator.clear_admin_input_state(uid)
            coordinator.record_admin_audit(uid, "character_description_draft_saved", target_type="character", target_id=cid)
            doc = render_char_profile_v2(coordinator, uid, cid, access)
            await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
            return True

        if field == "power":
            if not access.has("characters.edit", universe_id=ch.universe_id):
                coordinator.clear_admin_input_state(uid)
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
                return True
            try:
                pwr = int(text)
            except ValueError:
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⚠️ Enter an integer from 1 to 5.")
                return True
            if pwr < 1 or pwr > 5:
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⚠️ Power must be between 1 and 5.")
                return True
            fits = dict(ch.fit) if ch.fit is not None else {r: 3 for r in SCORING_ROLES}
            new_rarity = classify_rarity_v02(power=pwr, role_fits=fits).final_rarity
            if coordinator.store:
                coordinator.store.record_character_revision(
                    cid,
                    revision_kind="evaluation",
                    payload={"power": ch.power, "fit": dict(ch.fit or {}), "rarity": ch.rarity},
                    actor_id=uid,
                )
            coordinator.db.update_character_evaluation(cid, power=pwr, fit=fits, rarity=new_rarity)
            coordinator.invalidate_character_cache(cid)
            coordinator.clear_admin_input_state(uid)
            coordinator.record_admin_audit(uid, "character_power_updated", target_type="character", target_id=cid, details={"power": pwr, "rarity": new_rarity})
            doc = render_char_profile_v2(coordinator, uid, cid, access)
            await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
            return True

        if field == "fits":
            if not access.has("characters.edit", universe_id=ch.universe_id):
                coordinator.clear_admin_input_state(uid)
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
                return True
            nums = [int(x) for x in re.findall(r"-?\d+", text)]
            if len(nums) != len(SCORING_ROLES) or any(n < 0 or n > 5 for n in nums):
                await send_message_safe(
                    coordinator.bot,
                    chat_id=message.chat.id,
                    text=f"⚠️ Send {len(SCORING_ROLES)} integers (0-5) for {', '.join(SCORING_ROLES)}.",
                )
                return True
            fits = {r: nums[i] for i, r in enumerate(SCORING_ROLES)}
            pwr = ch.power if ch.power is not None else 3
            new_rarity = classify_rarity_v02(power=pwr, role_fits=fits).final_rarity
            if coordinator.store:
                coordinator.store.record_character_revision(
                    cid,
                    revision_kind="evaluation",
                    payload={"power": ch.power, "fit": dict(ch.fit or {}), "rarity": ch.rarity},
                    actor_id=uid,
                )
            coordinator.db.update_character_evaluation(cid, power=pwr, fit=fits, rarity=new_rarity)
            coordinator.invalidate_character_cache(cid)
            coordinator.clear_admin_input_state(uid)
            coordinator.record_admin_audit(uid, "character_fits_updated", target_type="character", target_id=cid, details={"rarity": new_rarity})
            doc = render_char_profile_v2(coordinator, uid, cid, access)
            await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
            return True

    if mode.startswith("chwiz_"):
        univ_id = target_id
        if not access.has("characters.create", universe_id=univ_id):
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
            return True
        if not text:
            return True
        draft_row = coordinator.store.get_character_wizard_draft(uid) if coordinator.store else None
        payload = (
            dict(draft_row["payload"])
            if draft_row and draft_row["universe_id"] == univ_id
            else {"name": "", "aliases": [], "canonical_version": "Standard", "image_url": "", "description": "", "power": 3, "fit": {r: 3 for r in SCORING_ROLES}}
        )
        fld = mode[6:]
        if fld == "name":
            payload["name"] = text[:80]
        elif fld == "ver":
            payload["canonical_version"] = text[:80]
        elif fld == "art":
            try:
                payload["image_url"] = validate_media_url(text, resolve_dns=False)
            except UnsafeMediaURLError as exc:
                await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=f"⚠️ Unsafe URL: {esc(str(exc))}")
                return True
        elif fld == "desc":
            payload["description"] = text
        if coordinator.store:
            coordinator.store.save_character_wizard_draft(uid, univ_id, payload)
        coordinator.clear_admin_input_state(uid)
        doc = render_wizard_doc(coordinator, uid, univ_id)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True

    return False


async def handle_chars_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    """Handle Character Management 2.0 callbacks. Returns True if handled."""
    if action not in {"ch2sec", "ch2", "chwiz", "chrange", "chfltscreen"}:
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id

    if action == "chrange" and len(args) >= 3:
        univ_id = args[0]
        r_idx = int(args[1]) if args[1].isdigit() else 0
        pg = int(args[2]) if args[2].isdigit() else 0
        if not access.has("characters.view", universe_id=univ_id):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        doc = render_char_range_picker(coordinator, actor_id, univ_id, range_idx=r_idx, page=pg)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "chfltscreen" and args:
        univ_id = args[0]
        if not access.has("characters.view", universe_id=univ_id):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        doc = render_char_filter_screen(coordinator, actor_id, univ_id)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "ch2sec" and len(args) >= 2:
        sec = args[-1]
        cid = ":".join(args[:-1])
        ch = coordinator.db.get_character_entry(cid)
        if not access.has("characters.view", universe_id=ch.universe_id):
            await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
            return True
        coordinator.toggle_expanded_char_section(actor_id, sec)
        doc = render_char_profile_v2(coordinator, actor_id, cid, access)
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
        await answer_callback_safe(query)
        return True

    if action == "ch2" and len(args) >= 2:
        sub = args[0]
        if sub == "rev":
            rev_id = args[1]
            rev = coordinator.store.get_character_revision(rev_id) if coordinator.store else None
            if rev is None:
                await answer_callback_safe(query, "Revision not found.", show_alert=True)
                return True
            cid = str(rev["character_id"])
            sub = "restore"
            args = [sub, cid, rev_id]
        elif sub == "restore" and len(args) >= 3:
            rev_id = args[-1]
            cid = ":".join(args[1:-1])
            args = [sub, cid, rev_id]
        else:
            cid = ":".join(args[1:])
        ch = coordinator.db.get_character_entry(cid)
        if sub in {"name", "aliases", "ver", "power", "fits"}:
            if not access.has("characters.edit", universe_id=ch.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied (characters.edit).", show_alert=True)
                return True
            prompts = {
                "name": "Send the new character name:",
                "aliases": "Send comma-separated aliases:",
                "ver": "Send the new canonical incarnation label:",
                "power": "Send the new Power rating (1 to 5):",
                "fits": f"Send {len(SCORING_ROLES)} space-separated role fits (0-5) for {', '.join(SCORING_ROLES)}:",
            }
            coordinator.set_admin_input_state(actor_id, f"ch2_{sub}", cid)
            await send_message_safe(coordinator.bot, chat_id=chat_id, text=prompts[sub])
            await answer_callback_safe(query)
            return True

        if sub == "descedit":
            if not (access.has("descriptions.edit", universe_id=ch.universe_id) or access.has("characters.edit", universe_id=ch.universe_id)):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            coordinator.set_admin_input_state(actor_id, "ch2_desc", cid)
            await send_message_safe(coordinator.bot, chat_id=chat_id, text=f"Send new description draft for <b>{esc(ch.name)}</b>:")
            await answer_callback_safe(query)
            return True

        if sub == "descprev":
            if not access.has("characters.view", universe_id=ch.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            st = coordinator.store.get_character_description_state(cid) if coordinator.store else None
            txt = (st["draft_text"] if st else "") or (coordinator.public_info_map.get(cid).draft_description if cid in coordinator.public_info_map else "")
            await send_message_safe(
                coordinator.bot,
                chat_id=chat_id,
                text=f"👁️ <b>Description Preview · {esc(ch.name)}</b>\n\n{esc(txt or 'No description.')}",
            )
            await answer_callback_safe(query)
            return True

        if sub == "descpub":
            if not (access.has("descriptions.publish", universe_id=ch.universe_id) or access.has("characters.approve", universe_id=ch.universe_id)):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            st = coordinator.store.get_character_description_state(cid) if coordinator.store else None
            txt = (st["draft_text"] if st else "").strip()
            if not txt:
                await answer_callback_safe(query, "Draft description is empty.", show_alert=True)
                return True
            if coordinator.store:
                coordinator.store.save_character_description_state(
                    cid,
                    draft_text=txt,
                    published_text=txt,
                    approved=True,
                    updated_by=actor_id,
                    published_at=ch.updated_at,
                )
            coordinator.apply_published_description(cid, txt, approved=True)
            coordinator.record_admin_audit(actor_id, "character_description_published", target_type="character", target_id=cid)
            doc = render_char_profile_v2(coordinator, actor_id, cid, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Description published live.")
            return True

        if sub == "restore" and len(args) >= 3:
            rev = coordinator.store.get_character_revision(args[2]) if coordinator.store else None
            if rev is None or rev["character_id"] != cid:
                await answer_callback_safe(query, "Revision not found.", show_alert=True)
                return True
            kind = rev["revision_kind"]
            payload = rev["payload"]
            if kind == "description":
                if not (access.has("descriptions.edit", universe_id=ch.universe_id) or access.has("characters.edit", universe_id=ch.universe_id)):
                    await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                    return True
                coordinator.store.save_character_description_state(
                    cid,
                    draft_text=str(payload.get("draft_text", "")),
                    published_text=str(payload.get("published_text", "")),
                    approved=bool(payload.get("approved", False)),
                    updated_by=actor_id,
                )
                if payload.get("approved") and payload.get("published_text"):
                    coordinator.apply_published_description(cid, str(payload["published_text"]), approved=True)
            elif kind == "artwork":
                from app.telegram.media import _persist_owner_artwork_override

                if not access.has("media.edit", universe_id=ch.universe_id):
                    await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                    return True
                coordinator.media_resolver.invalidate_character_cache(ch)
                restored_img = ImageMetadata.from_dict(payload)
                coordinator.db.update_image_metadata(cid, restored_img)
                coordinator.invalidate_character_cache(cid)
                _persist_owner_artwork_override(
                    coordinator.store, cid, restored_img.url_or_ref
                )
            coordinator.record_admin_audit(actor_id, f"character_{kind}_restored", target_type="character", target_id=cid)
            doc = render_char_profile_v2(coordinator, actor_id, cid, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Revision restored.")
            return True

        if sub in {"arch", "unarch"}:
            req = "characters.archive" if sub == "arch" else "characters.restore"
            if not access.has(req, universe_id=ch.universe_id):
                await answer_callback_safe(query, f"⛔ Permission denied ({req}).", show_alert=True)
                return True
            if coordinator.store:
                coordinator.store.set_character_archive_state(
                    cid,
                    is_archived=(sub == "arch"),
                    gameplay_enabled=(sub != "arch"),
                    updated_by=actor_id,
                )
            coordinator.record_admin_audit(
                actor_id,
                "character_archived" if sub == "arch" else "character_restored",
                target_type="character",
                target_id=cid,
            )
            doc = render_char_profile_v2(coordinator, actor_id, cid, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Archived." if sub == "arch" else "Restored.")
            return True

    if action == "chwiz" and len(args) >= 2:
        sub, univ_id = args[0], args[1]
        if not access.has("characters.create", universe_id=univ_id):
            await answer_callback_safe(query, "⛔ Permission denied (characters.create).", show_alert=True)
            return True
        if sub == "start":
            doc = render_wizard_doc(coordinator, actor_id, univ_id)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True
        if sub in {"name", "ver", "art", "desc"}:
            prompts = {
                "name": "Send the new character name:",
                "ver": "Send the canonical incarnation label:",
                "art": "Send an HTTPS artwork URL:",
                "desc": "Send the initial character description:",
            }
            coordinator.set_admin_input_state(actor_id, f"chwiz_{sub}", univ_id)
            await send_message_safe(coordinator.bot, chat_id=chat_id, text=prompts[sub])
            await answer_callback_safe(query)
            return True
        if sub == "pwr":
            draft_row = coordinator.store.get_character_wizard_draft(actor_id) if coordinator.store else None
            payload = (
                dict(draft_row["payload"])
                if draft_row and draft_row["universe_id"] == univ_id
                else {"name": "", "aliases": [], "canonical_version": "Standard", "image_url": "", "description": "", "power": 3, "fit": {r: 3 for r in SCORING_ROLES}}
            )
            payload["power"] = (int(payload.get("power", 3)) % 5) + 1
            if coordinator.store:
                coordinator.store.save_character_wizard_draft(actor_id, univ_id, payload)
            doc = render_wizard_doc(coordinator, actor_id, univ_id)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True
        if sub == "save":
            draft_row = coordinator.store.get_character_wizard_draft(actor_id) if coordinator.store else None
            if not draft_row or draft_row["universe_id"] != univ_id:
                await answer_callback_safe(query, "Complete character details first.", show_alert=True)
                return True
            payload = draft_row["payload"]
            name = str(payload.get("name", "")).strip()
            if not name:
                await answer_callback_safe(query, "Character name is required.", show_alert=True)
                return True
            cid = _slugify_id(univ_id, name)
            pwr = int(payload.get("power", 3))
            fit = {r: int(payload.get("fit", {}).get(r, 3)) for r in SCORING_ROLES}
            rarity = classify_rarity_v02(power=pwr, role_fits=fit).final_rarity
            img_url = str(payload.get("image_url", "")).strip()
            img = ImageMetadata(url_or_ref=img_url, status=ImageValidationStatus.PENDING)
            entry = coordinator.db.add_character(
                character_id=cid,
                universe_id=univ_id,
                name=name,
                canonical_version=str(payload.get("canonical_version") or "Standard"),
                rarity=rarity,
                power=pwr,
                fit=fit,
                image=img,
                status=EvaluationStatus.DRAFT,
            )
            desc_txt = str(payload.get("description", "")).strip()
            if desc_txt and coordinator.store:
                coordinator.store.save_character_description_state(
                    entry.character_id,
                    draft_text=desc_txt,
                    published_text="",
                    approved=False,
                    updated_by=actor_id,
                )
            if coordinator.store:
                coordinator.store.clear_character_wizard_draft(actor_id)
            coordinator.record_admin_audit(actor_id, "character_created", target_type="character", target_id=entry.character_id)
            doc = render_char_profile_v2(coordinator, actor_id, entry.character_id, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, f"Created {entry.name}")
            return True

    return False


def inspect_universe_approval_eligibility(
    coordinator: ArenaTelegramCoordinator,
    *,
    universe_id: str,
    release_holds: bool = False,
) -> dict[str, Any]:
    """Inspect Draft/Review characters in a universe and report eligible IDs and exact blockers."""
    from app.database.naruto_loader import ALL_HELD_NARUTO_NAMES

    valid_rarities = {"Common", "Uncommon", "Rare", "Epic", "Legendary"}

    chars = coordinator.db.list_characters(universe_id)
    eligible_ids: list[str] = []
    already_approved: list[str] = []
    held_names: list[str] = []
    blocked_reasons: list[tuple[str, str]] = []

    for c in chars:
        arch = (
            coordinator.store.get_character_archive_state(c.character_id)
            if coordinator.store
            else None
        )
        if arch and (arch.get("is_archived") or not arch.get("gameplay_enabled", True)):
            blocked_reasons.append((c.name, "Archived or disabled for gameplay"))
            continue
        if universe_id == "naruto" and c.name in ALL_HELD_NARUTO_NAMES:
            held_names.append(c.name)
            if not release_holds:
                blocked_reasons.append((c.name, "Historical hold (release_holds=False)"))
                continue
        if c.status is EvaluationStatus.APPROVED:
            already_approved.append(c.character_id)
            continue
        if c.power is None or c.fit is None:
            blocked_reasons.append((c.name, "Missing power or role fits"))
            continue
        if c.rarity not in valid_rarities:
            blocked_reasons.append((c.name, f"Invalid rarity: {c.rarity}"))
            continue
        if c.status in {EvaluationStatus.DRAFT, EvaluationStatus.REVIEW}:
            eligible_ids.append(c.character_id)
        else:
            blocked_reasons.append((c.name, f"Unsupported status: {c.status.value}"))

    return {
        "eligible_ids": eligible_ids,
        "already_approved": already_approved,
        "held_names": held_names,
        "blocked_reasons": blocked_reasons,
    }


def approve_and_publish_all_eligible(
    coordinator: ArenaTelegramCoordinator,
    *,
    universe_id: str,
    actor_id: str,
    release_holds: bool = False,
) -> dict[str, Any]:
    """Approve all eligible Draft/Review characters (ignoring artwork) and publish a production dataset."""
    import json as _json
    from datetime import datetime, timezone
    from app.scoring import DatasetKind

    info = inspect_universe_approval_eligibility(
        coordinator, universe_id=universe_id, release_holds=release_holds
    )
    approved_now: list[str] = []
    blocked: list[tuple[str, str]] = list(info["blocked_reasons"])

    for cid in info["eligible_ids"]:
        try:
            entry = coordinator.db.get_character_entry(cid)
            if entry.status is EvaluationStatus.DRAFT:
                coordinator.db.submit_for_review(cid)
            coordinator.db.approve_character(cid)
            approved_now.append(cid)
        except Exception as exc:
            blocked.append((cid, f"{type(exc).__name__}: {exc}"))

    if coordinator.store is not None and approved_now:
        raw_prev = coordinator.store.get_setting(f"owner_approved_chars:{universe_id}", "[]")
        try:
            merged = list(dict.fromkeys([*_json.loads(raw_prev), *approved_now]))
        except Exception:
            merged = list(approved_now)
        coordinator.store.set_setting(
            f"owner_approved_chars:{universe_id}", _json.dumps(merged)
        )
        raw_univs = coordinator.store.get_setting("owner_approved_universes", "[]")
        try:
            u_list = list(_json.loads(raw_univs))
        except Exception:
            u_list = []
        if universe_id not in u_list:
            u_list.append(universe_id)
            coordinator.store.set_setting("owner_approved_universes", _json.dumps(u_list))

    univ = coordinator.db.get_universe(universe_id)
    if not univ.active:
        coordinator.db.set_universe_active(universe_id, True)

    publish_ids = []
    for c in coordinator.db.list_characters(universe_id, status=EvaluationStatus.APPROVED):
        arch = (
            coordinator.store.get_character_archive_state(c.character_id)
            if coordinator.store
            else None
        )
        if arch and (arch.get("is_archived") or not arch.get("gameplay_enabled", True)):
            continue
        publish_ids.append(c.character_id)

    ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    dver = f"{universe_id}-prod-{ts}"
    pub_error = ""
    published_version: str | None = None
    try:
        manifest, _report = coordinator.db.publish_dataset(
            universe_id,
            dver,
            kind=DatasetKind.PRODUCTION,
            character_ids=publish_ids,
        )
        published_version = manifest.dataset_version
    except Exception as exc:
        pub_error = f"{type(exc).__name__}: {exc}"

    coordinator.record_admin_audit(
        actor_id,
        "bulk_approve_and_publish",
        target_type="universe",
        target_id=universe_id,
        details={
            "approved_now": len(approved_now),
            "release_holds": release_holds,
            "published_version": published_version or "",
            "pub_error": pub_error,
        },
    )
    return {
        "approved_now": len(approved_now),
        "already_approved": len(info["already_approved"]),
        "held_count": len(info["held_names"]),
        "release_holds": release_holds,
        "published_version": published_version,
        "pub_error": pub_error,
        "blocked_reasons": blocked,
    }


def reconcile_owner_approved_characters(db: Any, store: Any) -> int:
    """Restore owner-approved character statuses persisted across restarts."""
    if store is None or not hasattr(store, "get_setting"):
        return 0
    import json as _json

    raw_univs = store.get_setting("owner_approved_universes", "[]")
    try:
        univs = list(_json.loads(raw_univs))
    except Exception:
        return 0
    reconciled = 0
    for uid in univs:
        raw_ids = store.get_setting(f"owner_approved_chars:{uid}", "[]")
        try:
            cids = list(_json.loads(raw_ids))
        except Exception:
            continue
        for cid in cids:
            try:
                entry = db.get_character_entry(cid)
                if entry.status is EvaluationStatus.DRAFT:
                    db.submit_for_review(cid)
                    db.approve_character(cid)
                    reconciled += 1
                elif entry.status is EvaluationStatus.REVIEW:
                    db.approve_character(cid)
                    reconciled += 1
            except Exception:
                continue
    return reconciled


def approve_and_publish_all_descriptions(
    coordinator: ArenaTelegramCoordinator,
    *,
    universe_id: str,
    actor_id: str,
) -> dict[str, int]:
    """Approve and publish all non-empty staged/candidate descriptions for a universe, preserving newer published edits."""
    published = 0
    preserved = 0
    missing = 0
    for ch in coordinator.db.list_characters(universe_id):
        existing_state = (
            coordinator.store.get_character_description_state(ch.character_id)
            if coordinator.store
            else None
        )
        if existing_state and existing_state.get("approved") and str(existing_state.get("published_text") or "").strip():
            preserved += 1
            continue
        draft_txt = str((existing_state or {}).get("draft_text") or "").strip()
        if not draft_txt:
            info = coordinator.public_info_map.get(ch.character_id)
            if info is not None:
                draft_txt = (info.draft_description or info.overview or "").strip()
        if not draft_txt:
            missing += 1
            continue
        if coordinator.store:
            coordinator.store.save_character_description_state(
                ch.character_id,
                draft_text=draft_txt,
                published_text=draft_txt,
                approved=True,
                updated_by=actor_id,
                published_at=ch.updated_at,
            )
        coordinator.apply_published_description(ch.character_id, draft_txt, approved=True)
        published += 1
    coordinator.record_admin_audit(
        actor_id,
        "bulk_descriptions_published",
        target_type="universe",
        target_id=universe_id,
        details={"published": published, "preserved": preserved, "missing": missing},
    )
    return {"published": published, "preserved": preserved, "missing": missing}


async def import_studio_bundle(
    coordinator: ArenaTelegramCoordinator,
    bundle: dict[str, Any],
    *,
    actor_id: str,
) -> dict[str, Any]:
    """Validate and import an approved-only Kayi Character Studio bundle."""
    from datetime import datetime, timezone
    from app.database.io import import_catalogue_batch
    from app.scoring import DatasetKind
    from app.telegram.media import MediaPipeline

    if bundle.get("batch_type") != "studio_bundle":
        raise ValueError("Invalid Studio bundle: expected batch_type='studio_bundle'.")
    uid = str(bundle.get("universe_id") or "").strip().lower()
    if not uid:
        raise ValueError("Invalid Studio bundle: missing universe_id.")
    rows = list(bundle.get("characters") or [])
    if not rows:
        raise ValueError("Studio bundle contains no approved characters.")

    existing_chars = {c.character_id: c for c in coordinator.db.list_characters(uid)}
    bundle_ids = {str(r.get("character_id") or "") for r in rows}
    interrupted_ids: set[str] = set()
    if coordinator.store is not None:
        try:
            import json as _json
            raw_state = coordinator.store.get_setting(f"studio_import_state:{uid}", "")
            if raw_state:
                st = _json.loads(raw_state)
                interrupted_ids = set(st.get("pending_ids") or []) & bundle_ids
        except Exception:
            interrupted_ids = set()
    new_rows = [r for r in rows if str(r.get("character_id") or "") not in existing_chars]
    resume_rows = [
        r
        for r in rows
        if str(r.get("character_id") or "") in interrupted_ids
        and str(r.get("character_id") or "") in existing_chars
        and existing_chars[str(r.get("character_id") or "")].status in {EvaluationStatus.DRAFT, EvaluationStatus.REVIEW}
    ]
    skipped_dups = len(rows) - len(new_rows) - len(resume_rows)

    if coordinator.store is not None and (new_rows or resume_rows):
        try:
            import json as _json
            coordinator.store.set_setting(
                f"studio_import_state:{uid}",
                _json.dumps({"pending_ids": sorted(bundle_ids)}),
            )
        except Exception:
            pass

    imported = 0
    media_uploaded = 0
    media_failed = 0
    if new_rows or resume_rows:
        if new_rows:
            import_catalogue_batch(
                coordinator.db,
                {"format_version": "KA-IMPORT-1.0", "batch_type": "catalogue", "universe_id": uid, "characters": new_rows},
            )
        pipeline = MediaPipeline(coordinator.store) if (coordinator.store and coordinator.config.media_channel_id) else None
        for r in new_rows + resume_rows:
            cid = str(r["character_id"])
            entry = coordinator.db.get_character_entry(cid)
            if entry.status is EvaluationStatus.DRAFT:
                coordinator.db.submit_for_review(cid)
                coordinator.db.approve_character(cid)
            elif entry.status is EvaluationStatus.REVIEW:
                coordinator.db.approve_character(cid)
            desc = str(r.get("description") or "").strip()
            if desc and coordinator.store:
                coordinator.store.save_character_description_state(
                    cid, draft_text=desc, published_text=desc, approved=True, updated_by=actor_id
                )
                coordinator.apply_published_description(cid, desc, approved=True)
            if pipeline and entry.image.url_or_ref.strip():
                fid, _err = await pipeline.upload_character_media_detailed(
                    coordinator.bot,
                    entry,
                    channel_id=coordinator.config.media_channel_id,
                    bot_username=coordinator.config.bot_username,
                    entry_loader=coordinator.db.get_character_entry,
                )
                if fid:
                    media_uploaded += 1
                else:
                    media_failed += 1
            imported += 1

    pub_ver = None
    if imported > 0 or (
        interrupted_ids
        and any(
            existing_chars.get(cid) is not None and existing_chars[cid].status is EvaluationStatus.APPROVED
            for cid in interrupted_ids
        )
    ):
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        approved_ids = [c.character_id for c in coordinator.db.list_characters(uid, status=EvaluationStatus.APPROVED)]
        manifest, _ = coordinator.db.publish_dataset(uid, f"{uid}-studio-{ts}", kind=DatasetKind.PRODUCTION, character_ids=approved_ids)
        pub_ver = manifest.dataset_version
        if coordinator.store is not None:
            try:
                coordinator.store.set_setting(f"studio_import_state:{uid}", "")
            except Exception:
                pass

    coordinator.record_admin_audit(
        actor_id,
        "studio_bundle_imported",
        target_type="universe",
        target_id=uid,
        details={"imported": imported, "skipped_dups": skipped_dups, "media_uploaded": media_uploaded, "media_failed": media_failed, "published_version": pub_ver or ""},
    )
    return {
        "universe_id": uid,
        "imported": imported,
        "skipped_dups": skipped_dups,
        "media_uploaded": media_uploaded,
        "media_failed": media_failed,
        "published_version": pub_ver,
    }


def compute_universe_readiness(coordinator: ArenaTelegramCoordinator, universe_id: str) -> dict[str, Any]:
    """Compute gameplay vs cosmetic release readiness for a universe."""
    uid = universe_id.strip().lower()
    univ = coordinator.db.get_universe(uid)
    chars = coordinator.db.list_characters(uid)
    counts = {"draft": 0, "review": 0, "approved": 0, "disabled": 0, "archived": 0}
    rarity_dist: dict[str, int] = {}
    with_desc = 0
    verified_art = 0
    incomplete_evals = 0
    archived_ids = (
        set(coordinator.store.list_archived_character_ids())
        if getattr(coordinator, "store", None) is not None and hasattr(coordinator.store, "list_archived_character_ids")
        else set()
    )
    for c in chars:
        if c.character_id in archived_ids:
            counts["archived"] += 1
            continue
        st = c.status.value if hasattr(c.status, "value") else str(c.status)
        if st in counts:
            counts[st] += 1
        if getattr(coordinator, "store", None) is not None and hasattr(coordinator.store, "is_character_gameplay_enabled"):
            if not coordinator.store.is_character_gameplay_enabled(c.character_id):
                counts["disabled"] += 1
        if c.power is None or c.fit is None:
            incomplete_evals += 1
        rarity_dist[c.rarity] = rarity_dist.get(c.rarity, 0) + 1
        info = coordinator.public_info_map.get(c.character_id) if hasattr(coordinator, "public_info_map") else None
        if info is not None and str(getattr(info, "description", "") or "").strip():
            with_desc += 1
        if str(getattr(c.image, "status", "")).lower().endswith("verified") or getattr(c.image, "status", None) == ImageValidationStatus.VERIFIED:
            verified_art += 1

    gameplay_blockers: list[str] = []
    if counts["approved"] < univ.min_pool_size:
        gameplay_blockers.append(f"Approved pool {counts['approved']}/{univ.min_pool_size} below minimum.")
    if incomplete_evals > 0:
        gameplay_blockers.append(f"Incomplete evaluations: {incomplete_evals}")
    cosmetic_deficiencies: list[str] = []
    if with_desc < len(chars):
        cosmetic_deficiencies.append(f"Missing descriptions: {len(chars) - with_desc}/{len(chars)}")
    if verified_art < len(chars):
        cosmetic_deficiencies.append(f"Unverified artwork: {len(chars) - verified_art}/{len(chars)}")

    return {
        "universe_id": uid,
        "universe_name": univ.name,
        "active": univ.active,
        "total": len(chars),
        "counts": counts,
        "rarity_distribution": rarity_dist,
        "min_pool_size": univ.min_pool_size,
        "gameplay_ready": not gameplay_blockers,
        "gameplay_blockers": gameplay_blockers,
        "cosmetic_deficiencies": cosmetic_deficiencies,
        "description_coverage": f"{with_desc}/{len(chars)}",
        "artwork_readiness": f"{verified_art}/{len(chars)}",
    }


def render_universe_readiness(coordinator: ArenaTelegramCoordinator, universe_id: str) -> RichDocument:
    r = compute_universe_readiness(coordinator, universe_id)
    c = r["counts"]
    rows = (
        ("Active", "Yes" if r["active"] else "No"),
        ("Total Characters", str(r["total"])),
        ("Draft / Review / Approved", f"{c['draft']} / {c['review']} / {c['approved']}"),
        ("Disabled / Archived", f"{c['disabled']} / {c['archived']}"),
        ("Gameplay Pool", f"{c['approved']}/{r['min_pool_size']} ({'READY' if r['gameplay_ready'] else 'BLOCKED'})"),
        ("Descriptions", r["description_coverage"]),
        ("Verified Artwork", r["artwork_readiness"]),
    )
    blocks: list[Any] = [RichTable(headers=("Metric", "Value"), rows=rows)]
    if r["gameplay_blockers"]:
        blocks.append(RichParagraph("\n".join(r["gameplay_blockers"]), bold_label="Gameplay Blockers"))
    if r["cosmetic_deficiencies"]:
        blocks.append(RichParagraph("\n".join(r["cosmetic_deficiencies"]), bold_label="Cosmetic Deficiencies (Non-blocking)"))
    return RichDocument(
        title=f"📋 Universe Readiness · {r['universe_name']}",
        blocks=tuple(blocks),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )
