"""Native Telegram inline keyboard builders for Kayi Arena.

Uses official Bot API `style` values ("primary", "success", "danger") and
standard default buttons without arbitrary hex colors.
"""

from __future__ import annotations

from typing import Mapping, Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.database import Universe
from app.matches import ChallengeRecord, ChallengeStatus, ChallengeType, ManagedMatch
from app.telegram.callbacks import encode_cb, rarity_to_code, role_to_index
from app.telegram.config import BotConfig
from app.telegram.constants import (
    RARITY_ICONS,
    ROLE_ORDER,
    STYLE_DANGER,
    STYLE_PRIMARY,
    STYLE_SUCCESS,
    UNIVERSES_PER_PAGE,
    rarity_icon,
    role_button_label,
    role_label,
    to_bold_sans,
    universe_icon,
)


def _btn(
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    kwargs: dict[str, object] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if style is not None:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


def build_home_keyboard(config: BotConfig) -> InlineKeyboardMarkup:
    add_group_url = f"https://t.me/{config.bot_username}?startgroup=true"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("➕ Add to Group", url=add_group_url, style=STYLE_SUCCESS)],
            [
                _btn("📢 Updates", url=config.updates_url, style=STYLE_PRIMARY),
                _btn("💬 Support", callback_data=encode_cb("sup", "menu"), style=STYLE_PRIMARY),
            ],
            [_btn("👨💻 Developer", url=config.developer_url, style=STYLE_DANGER)],
        ]
    )


def build_support_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("🐞 Report a Bug", callback_data=encode_cb("sup", "bug"), style=STYLE_DANGER),
                _btn("💡 Suggest an Idea", callback_data=encode_cb("sup", "idea"), style=STYLE_SUCCESS),
            ],
            [_btn("« Back", callback_data=encode_cb("home"))],
        ]
    )


def build_arena_private_keyboard(config: BotConfig) -> InlineKeyboardMarkup:
    add_group_url = f"https://t.me/{config.bot_username}?startgroup=true"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("➕ Add to Group", url=add_group_url, style=STYLE_SUCCESS)]
        ]
    )


def build_arena_config_keyboard(
    *,
    selected_universe_id: str | None,
    game_mode: str,
    explicit_universe_mode: bool = False,
) -> InlineKeyboardMarkup:
    is_ranked = game_mode == "ranked"
    ranked_btn = _btn(
        "✓ Ranked" if is_ranked else "Ranked",
        callback_data=encode_cb("ac", "md", "r"),
        style=STYLE_PRIMARY if is_ranked else None,
    )
    friendly_btn = _btn(
        "✓ Friendly" if not is_ranked else "Friendly",
        callback_data=encode_cb("ac", "md", "f"),
        style=STYLE_PRIMARY if not is_ranked else None,
    )
    cancel_btn = _btn("✕ Cancel", callback_data=encode_cb("ac", "cx"), style=STYLE_DANGER)

    if explicit_universe_mode:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [ranked_btn, friendly_btn],
                [
                    _btn("⚔️ Challenge", callback_data=encode_cb("ac", "go"), style=STYLE_SUCCESS),
                    cancel_btn,
                ],
            ]
        )

    is_manual = selected_universe_id is not None and selected_universe_id != "random"
    is_random = selected_universe_id == "random"
    row1 = [
        _btn(
            "🌐 Select Universe",
            callback_data=encode_cb("ac", "br"),
            style=STYLE_PRIMARY if is_manual else None,
        ),
        _btn(
            "🎲 Random Universe",
            callback_data=encode_cb("ac", "rn"),
            style=STYLE_PRIMARY if is_random else None,
        ),
    ]
    row2 = [ranked_btn, friendly_btn]
    if selected_universe_id is None:
        row3 = [cancel_btn]
    else:
        row3 = [
            _btn("⚔️ Challenge", callback_data=encode_cb("ac", "go"), style=STYLE_SUCCESS),
            cancel_btn,
        ]
    return InlineKeyboardMarkup(inline_keyboard=[row1, row2, row3])


def build_universe_browser_keyboard(
    *,
    universes: Sequence[Universe],
    page: int,
    selected_universe_id: str | None = None,
) -> InlineKeyboardMarkup:
    if not universes:
        return InlineKeyboardMarkup(
            inline_keyboard=[[_btn("« Back", callback_data=encode_cb("ac", "bk"))]]
        )

    total_pages = max(1, (len(universes) + UNIVERSES_PER_PAGE - 1) // UNIVERSES_PER_PAGE)
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * UNIVERSES_PER_PAGE
    chunk = universes[start : start + UNIVERSES_PER_PAGE]

    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(chunk), 2):
        row = []
        for u in chunk[i : i + 2]:
            icon = universe_icon(u.universe_id)
            row.append(
                _btn(
                    f"{icon} {u.name}",
                    callback_data=encode_cb("ac", "us", u.universe_id),
                    style=STYLE_PRIMARY if u.universe_id == selected_universe_id else None,
                )
            )
        rows.append(row)

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if safe_page > 0:
            nav.append(_btn("«", callback_data=encode_cb("ac", "bp", safe_page - 1)))
        nav.append(_btn(f"{safe_page + 1} / {total_pages}", callback_data=encode_cb("noop")))
        if safe_page + 1 < total_pages:
            nav.append(_btn("»", callback_data=encode_cb("ac", "bp", safe_page + 1)))
        rows.append(nav)

    rows.append([_btn("« Back", callback_data=encode_cb("ac", "bk"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_invalid_universe_keyboard(*, has_eligible_universes: bool) -> InlineKeyboardMarkup:
    row: list[InlineKeyboardButton] = []
    if has_eligible_universes:
        row.append(
            _btn("🌐 Select Universe", callback_data=encode_cb("ac", "br"), style=STYLE_PRIMARY)
        )
    row.append(_btn("✕ Cancel", callback_data=encode_cb("ac", "cx"), style=STYLE_DANGER))
    return InlineKeyboardMarkup(inline_keyboard=[row])


def build_universe_selection_keyboard(
    *,
    universes: Sequence[Universe],
    page: int,
    game_mode: str,
) -> InlineKeyboardMarkup:
    if not universes:
        return InlineKeyboardMarkup(
            inline_keyboard=[[_btn("« Back", callback_data=encode_cb("home"))]]
        )

    total_pages = max(1, (len(universes) + UNIVERSES_PER_PAGE - 1) // UNIVERSES_PER_PAGE)
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * UNIVERSES_PER_PAGE
    chunk = universes[start : start + UNIVERSES_PER_PAGE]
    mode_code = "r" if game_mode == "ranked" else "f"

    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(chunk), 2):
        row = []
        for u in chunk[i : i + 2]:
            icon = universe_icon(u.universe_id)
            row.append(
                _btn(
                    f"{icon} {u.name}",
                    callback_data=encode_cb("u", safe_page, mode_code, u.universe_id),
                )
            )
        rows.append(row)

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if safe_page > 0:
            nav.append(_btn("‹", callback_data=encode_cb("um", safe_page - 1, mode_code)))
        nav.append(_btn(f"{safe_page + 1}/{total_pages}", callback_data=encode_cb("noop")))
        if safe_page + 1 < total_pages:
            nav.append(_btn("›", callback_data=encode_cb("um", safe_page + 1, mode_code)))
        rows.append(nav)

    rows.append(
        [
            _btn(
                "🎲 Random Universe",
                callback_data=encode_cb("u", safe_page, mode_code, "rand"),
                style=STYLE_PRIMARY,
            )
        ]
    )

    ranked_label = "✓ Ranked" if game_mode == "ranked" else "Ranked"
    friendly_label = "✓ Friendly" if game_mode == "friendly" else "Friendly"
    rows.append(
        [
            _btn(
                ranked_label,
                callback_data=encode_cb("um", safe_page, "r"),
                style=STYLE_PRIMARY if game_mode == "ranked" else None,
            ),
            _btn(
                friendly_label,
                callback_data=encode_cb("um", safe_page, "f"),
                style=STYLE_PRIMARY if game_mode == "friendly" else None,
            ),
        ]
    )
    rows.append([_btn("« Back", callback_data=encode_cb("home"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_challenge_keyboard(challenge: ChallengeRecord) -> InlineKeyboardMarkup | None:
    if challenge.status is not ChallengeStatus.OPEN:
        return None
    accept_btn = _btn(
        "⚔️ Accept",
        callback_data=encode_cb("ca", challenge.challenge_id, challenge.generation),
        style=STYLE_SUCCESS,
    )
    cancel_btn = _btn(
        "✕ Cancel",
        callback_data=encode_cb("cx", challenge.challenge_id, challenge.generation),
        style=STYLE_DANGER,
    )
    if challenge.challenge_type is ChallengeType.DIRECT:
        decline_btn = _btn(
            "Decline",
            callback_data=encode_cb("cd", challenge.challenge_id, challenge.generation),
        )
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [accept_btn, decline_btn],
                [cancel_btn],
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=[[accept_btn, cancel_btn]])


def build_draft_board_keyboard(match: ManagedMatch) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(
                    f"⚑ {to_bold_sans('Forfeit')}",
                    callback_data=encode_cb("gf", match.match_id, match.generation),
                    style=STYLE_DANGER,
                )
            ]
        ]
    )


def build_awaiting_shuffle_keyboard(match: ManagedMatch) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(
                    f"🎲 {to_bold_sans('Shuffle')}",
                    callback_data=encode_cb("sh", match.match_id, match.generation),
                    style=STYLE_PRIMARY,
                )
            ]
        ]
    )


def build_character_revealed_keyboard(match: ManagedMatch) -> InlineKeyboardMarkup:
    active_id = match.draft_snapshot.active_player_id or ""
    roster = match.public_view.teams.get(active_id, {})
    open_roles = [role for role in ROLE_ORDER if roster.get(role) is None]

    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(open_roles), 2):
        pair = open_roles[i : i + 2]
        rows.append(
            [
                _btn(
                    role_button_label(role),
                    callback_data=encode_cb(
                        "as", match.match_id, match.generation, role_to_index(role)
                    ),
                )
                for role in pair
            ]
        )

    skips_left = match.public_view.skips_remaining.get(active_id, 0)
    skip_eligible = getattr(match.draft_snapshot, "skip_eligible", True)
    if skips_left > 0 and skip_eligible:
        rows.append(
            [
                _btn(
                    f"⏭ {to_bold_sans('SKIP')}",
                    callback_data=encode_cb("sk", match.match_id, match.generation),
                    style=STYLE_DANGER,
                )
            ]
        )

    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_inactivity_keyboard(match: ManagedMatch) -> InlineKeyboardMarkup:
    inactive_id = match.draft_snapshot.active_player_id or ""
    row: list[InlineKeyboardButton] = [
        _btn(
            f"🏆 {to_bold_sans('Claim Victory')}",
            callback_data=encode_cb("cv", match.match_id, match.generation),
            style=STYLE_SUCCESS,
        )
    ]
    if match.extensions_remaining.get(inactive_id, 0) > 0:
        row.append(
            _btn(
                f"⏳ {to_bold_sans('Wait 1m')}",
                callback_data=encode_cb("ex", match.match_id, match.generation),
                style=STYLE_PRIMARY,
            )
        )
    return InlineKeyboardMarkup(inline_keyboard=[row])


def build_match_results_keyboard(
    match: ManagedMatch,
    *,
    player_names: Mapping[str, str] | None = None,
) -> InlineKeyboardMarkup | None:
    """Arena Results no longer exposes Battle Breakdown."""
    return None


def build_detailed_results_keyboard(match_id: str, role_index: int = 0) -> InlineKeyboardMarkup:
    page = max(0, min(role_index, 2))
    total_pages = 3
    prev_p = (page - 1) % total_pages
    next_p = (page + 1) % total_pages
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("‹", callback_data=encode_cb("dr", match_id, prev_p)),
                _btn(to_bold_sans(f"{page + 1} / {total_pages}"), callback_data=encode_cb("noop"), style=STYLE_SUCCESS),
                _btn("›", callback_data=encode_cb("dr", match_id, next_p)),
            ],
            [_btn(f"« {to_bold_sans('Back')}", callback_data=encode_cb("mr", match_id))],
        ]
    )


def build_active_game_keyboard(
    match: ManagedMatch,
    *,
    game_link: str | None = None,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if game_link:
        rows.append([_btn(f"↗ {to_bold_sans('Go to Match')}", url=game_link, style=STYLE_PRIMARY)])
    rows.append(
        [
            _btn(f"🔄 {to_bold_sans('Recover')}", callback_data=encode_cb("gr", match.match_id)),
            _btn(
                f"⚑ {to_bold_sans('Forfeit')}",
                callback_data=encode_cb("gf", match.match_id, match.generation),
                style=STYLE_DANGER,
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_recover_confirm_keyboard(match: ManagedMatch) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(
                    to_bold_sans("Recover"),
                    callback_data=encode_cb("grc", match.match_id, match.generation),
                    style=STYLE_PRIMARY,
                ),
                _btn(
                    f"« {to_bold_sans('Back')}",
                    callback_data=encode_cb("grb", match.match_id),
                ),
            ]
        ]
    )


def build_recover_success_keyboard(*, game_link: str | None = None) -> InlineKeyboardMarkup | None:
    if not game_link:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn(f"↗ {to_bold_sans('Go to Match')}", url=game_link, style=STYLE_PRIMARY)]
        ]
    )


def build_no_active_game_keyboard() -> InlineKeyboardMarkup | None:
    return None


def build_forfeit_confirm_keyboard(
    match: ManagedMatch,
    *,
    requester_id: str = "",
) -> InlineKeyboardMarkup:
    cb_confirm = (
        encode_cb("gfc", match.match_id, match.generation, requester_id)
        if requester_id
        else encode_cb("gfc", match.match_id, match.generation)
    )
    cb_cancel = (
        encode_cb("gfk", match.match_id, match.generation, requester_id)
        if requester_id
        else encode_cb("gfk", match.match_id, match.generation)
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(
                    to_bold_sans("FORFEIT"),
                    callback_data=cb_confirm,
                    style=STYLE_DANGER,
                ),
                _btn(
                    f"✕ {to_bold_sans('Cancel')}",
                    callback_data=cb_cancel,
                ),
            ]
        ]
    )


def build_catalogue_universes_keyboard(universes: Sequence[Universe]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(universes), 2):
        rows.append(
            [
                _btn(
                    f"{universe_icon(u.universe_id)} {u.name}",
                    callback_data=encode_cb("ls", u.universe_id, "a", 0),
                )
                for u in universes[i : i + 2]
            ]
        )
    rows.append([_btn("« Back to Home", callback_data=encode_cb("home"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_catalogue_page_keyboard(
    *,
    universe_id: str,
    rarity_filter: str,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    def _filter_btn(label: str, key: str) -> InlineKeyboardButton:
        selected = rarity_filter == key
        text = f"✓ {label}" if selected else label
        return _btn(
            text,
            callback_data=encode_cb("ls", universe_id, rarity_to_code(key), 0),
            style=STYLE_PRIMARY if selected else None,
        )

    rows: list[list[InlineKeyboardButton]] = [
        [_filter_btn("All", "all"), _filter_btn(f"{rarity_icon('Legendary')} Legendary", "Legendary")],
        [
            _filter_btn(f"{rarity_icon('Epic')} Epic", "Epic"),
            _filter_btn(f"{rarity_icon('Rare')} Rare", "Rare"),
        ],
        [
            _filter_btn(f"{rarity_icon('Uncommon')} Uncommon", "Uncommon"),
            _filter_btn(f"{rarity_icon('Common')} Common", "Common"),
        ],
    ]
    r_code = rarity_to_code(rarity_filter)
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(_btn("‹", callback_data=encode_cb("ls", universe_id, r_code, page - 1)))
    nav.append(_btn(f"{page + 1}/{total_pages}", callback_data=encode_cb("noop")))
    if page + 1 < total_pages:
        nav.append(_btn("›", callback_data=encode_cb("ls", universe_id, r_code, page + 1)))
    rows.append(nav)
    rows.append([_btn("« Universes", callback_data=encode_cb("ls", "menu", "a", 0))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_archive_home_keyboard(
    *,
    session_id: str,
    revision: int,
    summaries: Sequence[object],
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(summaries), 2):
        row: list[InlineKeyboardButton] = []
        for offset, s in enumerate(summaries[i : i + 2]):
            idx = i + offset
            raw_cb = f"ar:{session_id}:{revision}:un:{s.universe_id}"
            un_token: str | int = s.universe_id if len(raw_cb.encode("utf-8")) <= 64 else idx
            row.append(
                _btn(
                    f"{universe_icon(s.universe_id)} {s.name}",
                    callback_data=encode_cb("ar", session_id, revision, "un", un_token),
                    style=STYLE_PRIMARY,
                )
            )
        rows.append(row)
    rows.append(
        [_btn(f"✕ {to_bold_sans('Close')}", callback_data=encode_cb("ar", session_id, revision, "cl"), style=STYLE_DANGER)]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_archive_universe_keyboard(
    *,
    session_id: str,
    revision: int,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn(to_bold_sans("All Characters"), callback_data=encode_cb("ar", session_id, revision, "co", "a"), style=STYLE_PRIMARY)],
            [
                _btn("⚪ Common", callback_data=encode_cb("ar", session_id, revision, "co", "c")),
                _btn("🟢 Uncommon", callback_data=encode_cb("ar", session_id, revision, "co", "u")),
            ],
            [
                _btn("🔵 Rare", callback_data=encode_cb("ar", session_id, revision, "co", "r")),
                _btn("🟣 Epic", callback_data=encode_cb("ar", session_id, revision, "co", "e")),
            ],
            [_btn("🟡 Legendary", callback_data=encode_cb("ar", session_id, revision, "co", "l"))],
            [
                _btn(f"« {to_bold_sans('Back')}", callback_data=encode_cb("ar", session_id, revision, "bk"), style=STYLE_PRIMARY),
                _btn(f"✕ {to_bold_sans('Close')}", callback_data=encode_cb("ar", session_id, revision, "cl"), style=STYLE_DANGER),
            ],
        ]
    )


def build_archive_collection_keyboard(
    *,
    session_id: str,
    revision: int,
    count_on_page: int,
    page: int,
    total_pages: int,
    sort_mode: str,
    offset_start: int = 0,
    is_search: bool = False,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if is_search and count_on_page > 0:
        btns = [
            _btn(f"{offset_start + i + 1:02d}", callback_data=encode_cb("ar", session_id, revision, "ch", i))
            for i in range(count_on_page)
        ]
        rows.append(btns[:5])
        if len(btns) > 5:
            rows.append(btns[5:])
    if is_search:
        if total_pages > 1:
            nav: list[InlineKeyboardButton] = []
            if page > 0:
                nav.append(_btn("‹", callback_data=encode_cb("ar", session_id, revision, "pg", page - 1)))
            nav.append(_btn(to_bold_sans(f"{page + 1} / {total_pages}"), callback_data=encode_cb("noop"), style=STYLE_SUCCESS))
            if page + 1 < total_pages:
                nav.append(_btn("›", callback_data=encode_cb("ar", session_id, revision, "pg", page + 1)))
            rows.append(nav)
        rows.append([_btn(f"✕ {to_bold_sans('Close')}", callback_data=encode_cb("ar", session_id, revision, "cl"), style=STYLE_DANGER)])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    nav_row: list[InlineKeyboardButton] = []
    if page > 0:
        nav_row.append(_btn("‹ Previous", callback_data=encode_cb("ar", session_id, revision, "pg", page - 1)))
    nav_row.append(_btn(to_bold_sans(f"{page + 1} / {max(1, total_pages)}"), callback_data=encode_cb("noop"), style=STYLE_SUCCESS))
    if page + 1 < total_pages:
        nav_row.append(_btn("Next ›", callback_data=encode_cb("ar", session_id, revision, "pg", page + 1)))
    rows.append(nav_row)
    rows.append(
        [
            _btn(f"↕ {to_bold_sans('Sort')}", callback_data=encode_cb("ar", session_id, revision, "sm"), style=STYLE_PRIMARY),
            _btn(f"🎯 {to_bold_sans('Filter')}", callback_data=encode_cb("ar", session_id, revision, "fm"), style=STYLE_PRIMARY),
        ]
    )
    rows.append(
        [
            _btn(f"« {to_bold_sans('Back')}", callback_data=encode_cb("ar", session_id, revision, "bk"), style=STYLE_PRIMARY),
            _btn(f"✕ {to_bold_sans('Close')}", callback_data=encode_cb("ar", session_id, revision, "cl"), style=STYLE_DANGER),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_archive_sort_keyboard(
    *,
    session_id: str,
    revision: int,
    sort_mode: str,
) -> InlineKeyboardMarkup:
    def _opt(label: str, code: str) -> InlineKeyboardButton:
        return _btn(
            label,
            callback_data=encode_cb("ar", session_id, revision, "ss", code),
            style=STYLE_SUCCESS if sort_mode == code else None,
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_opt("Name: A–Z", "az"), _opt("Name: Z–A", "za")],
            [_opt("Rarity: Low to High", "rl"), _opt("Rarity: High to Low", "rh")],
            [
                _btn(f"« {to_bold_sans('Back')}", callback_data=encode_cb("ar", session_id, revision, "bk"), style=STYLE_PRIMARY),
                _btn(f"✕ {to_bold_sans('Close')}", callback_data=encode_cb("ar", session_id, revision, "cl"), style=STYLE_DANGER),
            ],
        ]
    )


def build_archive_filter_keyboard(
    *,
    session_id: str,
    revision: int,
    rarity_filter: str,
) -> InlineKeyboardMarkup:
    def _opt(label: str, code: str, value: str) -> InlineKeyboardButton:
        return _btn(
            label,
            callback_data=encode_cb("ar", session_id, revision, "sf", code),
            style=STYLE_SUCCESS if rarity_filter == value else None,
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_opt("All Characters", "a", "all")],
            [_opt("Common", "c", "Common"), _opt("Uncommon", "u", "Uncommon")],
            [_opt("Rare", "r", "Rare"), _opt("Epic", "e", "Epic"), _opt("Legendary", "l", "Legendary")],
            [
                _btn(f"« {to_bold_sans('Back')}", callback_data=encode_cb("ar", session_id, revision, "bk"), style=STYLE_PRIMARY),
                _btn(f"✕ {to_bold_sans('Close')}", callback_data=encode_cb("ar", session_id, revision, "cl"), style=STYLE_DANGER),
            ],
        ]
    )


def build_archive_character_keyboard(
    *,
    session_id: str,
    revision: int,
    index: int = 0,
    total_count: int = 1,
    show_back: bool = False,
    manage_character_id: str | None = None,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if manage_character_id:
        rows.append([_btn("🛠️ Manage Character", callback_data=f"adm:chview:{manage_character_id}", style=STYLE_PRIMARY)])
    row: list[InlineKeyboardButton] = []
    if show_back:
        row.append(_btn(f"« {to_bold_sans('Back')}", callback_data=encode_cb("ar", session_id, revision, "bk"), style=STYLE_PRIMARY))
    row.append(_btn(f"✕ {to_bold_sans('Close')}", callback_data=encode_cb("ar", session_id, revision, "cl"), style=STYLE_DANGER))
    rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_help_keyboard(topic: str = "menu") -> InlineKeyboardMarkup:
    if topic == "menu" or topic not in {"1", "2", "3", "4", "5", "6"}:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    _btn("1", callback_data=encode_cb("hlp", "1"), style=STYLE_PRIMARY),
                    _btn("2", callback_data=encode_cb("hlp", "2"), style=STYLE_PRIMARY),
                    _btn("3", callback_data=encode_cb("hlp", "3"), style=STYLE_PRIMARY),
                ],
                [
                    _btn("4", callback_data=encode_cb("hlp", "4"), style=STYLE_PRIMARY),
                    _btn("5", callback_data=encode_cb("hlp", "5"), style=STYLE_PRIMARY),
                    _btn("6", callback_data=encode_cb("hlp", "6"), style=STYLE_PRIMARY),
                ],
            ]
        )

    chapter_num = int(topic)
    row: list[InlineKeyboardButton] = []
    if chapter_num > 1:
        row.append(_btn("← Previous", callback_data=encode_cb("hlp", str(chapter_num - 1))))
    row.append(_btn("☰", callback_data=encode_cb("hlp", "menu"), style=STYLE_SUCCESS))
    if chapter_num < 6:
        row.append(_btn("Next →", callback_data=encode_cb("hlp", str(chapter_num + 1)), style=STYLE_PRIMARY))
    return InlineKeyboardMarkup(inline_keyboard=[row])


def build_leaderboard_keyboard(
    *,
    scope: str,
    page: int,
    total_pages: int,
    available: bool,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            _btn(
                "🌍 Global" if scope != "g" else "✓ Global",
                callback_data=encode_cb("lb", "g", 0),
                style=STYLE_PRIMARY if scope == "g" else None,
            ),
            _btn(
                "👥 This Group" if scope != "c" else "✓ This Group",
                callback_data=encode_cb("lb", "c", 0),
                style=STYLE_PRIMARY if scope == "c" else None,
            ),
        ]
    ]
    if available:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(_btn("‹", callback_data=encode_cb("lb", scope, page - 1)))
        nav.append(_btn(f"{page + 1}/{total_pages}", callback_data=encode_cb("noop")))
        if page + 1 < total_pages:
            nav.append(_btn("›", callback_data=encode_cb("lb", scope, page + 1)))
        rows.append(nav)
        rows.append([_btn("🔄 Refresh", callback_data=encode_cb("lb", scope, page))])
    rows.append([_btn("« Back to Home", callback_data=encode_cb("home"))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_profile_keyboard(target_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [_btn("📜 Match History", callback_data=encode_cb("hs", target_id, 0))]
        ]
    )


def build_history_keyboard(
    *,
    target_id: str,
    page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(_btn("‹", callback_data=encode_cb("hs", target_id, page - 1)))
        nav.append(_btn(f"{page + 1}/{total_pages}", callback_data=encode_cb("noop")))
        if page + 1 < total_pages:
            nav.append(_btn("›", callback_data=encode_cb("hs", target_id, page + 1)))
        rows.append(nav)
    rows.append([_btn("« Back to Profile", callback_data=encode_cb("pr", target_id))])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------------------------------------------------------------------------
# Player Profile 2.0 Keyboards
# ---------------------------------------------------------------------------


def build_profile_card_keyboard(*, session_id: str, revision: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(
                    f"📜 {to_bold_sans('History')}",
                    callback_data=encode_cb("pf", session_id, revision, "hs"),
                    style=STYLE_PRIMARY,
                ),
                _btn(
                    f"📊 {to_bold_sans('Statistics')}",
                    callback_data=encode_cb("pf", session_id, revision, "st"),
                    style=STYLE_PRIMARY,
                ),
            ],
            [
                _btn(
                    f"✕ {to_bold_sans('Close')}",
                    callback_data=encode_cb("pf", session_id, revision, "cl"),
                    style=STYLE_DANGER,
                )
            ],
        ]
    )


def build_profile_stats_keyboard(
    *,
    session_id: str,
    revision: int,
    game_mode: str,
    universe_id: str,
    universe_label: str,
) -> InlineKeyboardMarkup:
    is_ranked = game_mode == "ranked"
    u_icon = "🌐" if universe_id == "all" else universe_icon(universe_id)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(
                    f"🏆 {to_bold_sans('Ranked')}",
                    callback_data=encode_cb("pf", session_id, revision, "md", "r"),
                    style=STYLE_PRIMARY if is_ranked else None,
                ),
                _btn(
                    f"🤝 {to_bold_sans('Friendly')}",
                    callback_data=encode_cb("pf", session_id, revision, "md", "f"),
                    style=STYLE_PRIMARY if not is_ranked else None,
                ),
            ],
            [
                _btn(
                    f"{u_icon} {to_bold_sans(universe_label)}",
                    callback_data=encode_cb("pf", session_id, revision, "uv"),
                )
            ],
            [
                _btn(
                    f"« {to_bold_sans('Back')}",
                    callback_data=encode_cb("pf", session_id, revision, "bk"),
                ),
                _btn(
                    f"✕ {to_bold_sans('Close')}",
                    callback_data=encode_cb("pf", session_id, revision, "cl"),
                    style=STYLE_DANGER,
                ),
            ],
        ]
    )


def build_profile_universe_keyboard(
    *,
    session_id: str,
    revision: int,
    universes: Sequence[Universe],
    selected_universe_id: str,
    page: int = 0,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            _btn(
                f"🌐 {to_bold_sans('All Universes')}",
                callback_data=encode_cb("pf", session_id, revision, "us", "all"),
                style=STYLE_PRIMARY if selected_universe_id == "all" else None,
            )
        ]
    ]
    total_pages = max(1, (len(universes) + UNIVERSES_PER_PAGE - 1) // UNIVERSES_PER_PAGE)
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * UNIVERSES_PER_PAGE
    chunk = universes[start : start + UNIVERSES_PER_PAGE]
    for i in range(0, len(chunk), 2):
        row: list[InlineKeyboardButton] = []
        for offset, u in enumerate(chunk[i : i + 2]):
            icon = universe_icon(u.universe_id)
            try:
                cb_data = encode_cb("pf", session_id, revision, "us", u.universe_id)
            except ValueError:
                cb_data = encode_cb("pf", session_id, revision, "us", f"#{start + i + offset}")
            row.append(
                _btn(
                    f"{icon} {to_bold_sans(u.name)}",
                    callback_data=cb_data,
                    style=STYLE_PRIMARY if u.universe_id == selected_universe_id else None,
                )
            )
        rows.append(row)

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if safe_page > 0:
            nav.append(
                _btn(
                    f"« {to_bold_sans('Prev')}",
                    callback_data=encode_cb("pf", session_id, revision, "up", safe_page - 1),
                    style=STYLE_PRIMARY,
                )
            )
        nav.append(
            _btn(
                to_bold_sans(f"{safe_page + 1}/{total_pages}"),
                callback_data=encode_cb("noop"),
            )
        )
        if safe_page + 1 < total_pages:
            nav.append(
                _btn(
                    f"{to_bold_sans('Next')} »",
                    callback_data=encode_cb("pf", session_id, revision, "up", safe_page + 1),
                    style=STYLE_PRIMARY,
                )
            )
        rows.append(nav)

    rows.append(
        [
            _btn(
                f"« {to_bold_sans('Back')}",
                callback_data=encode_cb("pf", session_id, revision, "bk"),
            ),
            _btn(
                f"✕ {to_bold_sans('Close')}",
                callback_data=encode_cb("pf", session_id, revision, "cl"),
                style=STYLE_DANGER,
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_profile_history_keyboard(
    *,
    session_id: str,
    revision: int,
    owner_id: str,
    records: Sequence[object],
    page: int,
    total_pages: int,
    game_mode: str,
    universe_id: str,
    universe_label: str,
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if records:
        num_row: list[InlineKeyboardButton] = []
        for idx, _rec in enumerate(records):
            num_row.append(
                _btn(
                    f"{idx + 1:02d}",
                    callback_data=encode_cb("pf", session_id, revision, "hm", idx),
                )
            )
        rows.append(num_row)

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(
                _btn(
                    "‹",
                    callback_data=encode_cb("pf", session_id, revision, "hp", page - 1),
                )
            )
        nav.append(
            _btn(
                to_bold_sans(f"{page + 1} / {total_pages}"),
                callback_data=encode_cb("noop"),
                style=STYLE_SUCCESS,
            )
        )
        if page + 1 < total_pages:
            nav.append(
                _btn(
                    "›",
                    callback_data=encode_cb("pf", session_id, revision, "hp", page + 1),
                )
            )
        rows.append(nav)

    is_ranked = game_mode == "ranked"
    u_icon = "🌐" if universe_id == "all" else universe_icon(universe_id)
    rows.append(
        [
            _btn(
                to_bold_sans("Ranked"),
                callback_data=encode_cb("pf", session_id, revision, "md", "r"),
                style=STYLE_PRIMARY if is_ranked else None,
            ),
            _btn(
                to_bold_sans("Friendly"),
                callback_data=encode_cb("pf", session_id, revision, "md", "f"),
                style=STYLE_PRIMARY if not is_ranked else None,
            ),
        ]
    )
    rows.append(
        [
            _btn(
                f"{u_icon} {to_bold_sans(universe_label)}",
                callback_data=encode_cb("pf", session_id, revision, "uv"),
                style=STYLE_PRIMARY,
            )
        ]
    )
    rows.append(
        [
            _btn(
                f"« {to_bold_sans('Back')}",
                callback_data=encode_cb("pf", session_id, revision, "bk"),
            ),
            _btn(
                f"✕ {to_bold_sans('Close')}",
                callback_data=encode_cb("pf", session_id, revision, "cl"),
                style=STYLE_DANGER,
            ),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_historical_match_keyboard(
    *,
    session_id: str,
    revision: int,
    has_breakdown: bool = False,
) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn(
                    f"« {to_bold_sans('Back')}",
                    callback_data=encode_cb("pf", session_id, revision, "bk"),
                ),
                _btn(
                    f"✕ {to_bold_sans('Close')}",
                    callback_data=encode_cb("pf", session_id, revision, "cl"),
                    style=STYLE_DANGER,
                ),
            ]
        ]
    )


def build_historical_breakdown_keyboard(
    *,
    session_id: str,
    revision: int,
    page: int = 0,
    total_pages: int = 3,
) -> InlineKeyboardMarkup:
    pg = max(0, min(page, total_pages - 1))
    prev_p = (pg - 1) % total_pages
    next_p = (pg + 1) % total_pages
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("‹", callback_data=encode_cb("pf", session_id, revision, "bp", prev_p)),
                _btn(to_bold_sans(f"{pg + 1} / {total_pages}"), callback_data=encode_cb("noop"), style=STYLE_SUCCESS),
                _btn("›", callback_data=encode_cb("pf", session_id, revision, "bp", next_p)),
            ],
            [
                _btn(
                    f"« {to_bold_sans('Back')}",
                    callback_data=encode_cb("pf", session_id, revision, "bk"),
                ),
                _btn(
                    f"✕ {to_bold_sans('Close')}",
                    callback_data=encode_cb("pf", session_id, revision, "cl"),
                    style=STYLE_DANGER,
                ),
            ],
        ]
    )
