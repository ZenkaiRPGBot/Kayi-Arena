"""Shared hyperlinked Telegram user identity formatter."""

from __future__ import annotations

import html
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from aiogram.types import User


def esc_html(value: object) -> str:
    """Escape text safely for Telegram HTML parse mode."""
    return html.escape(str(value or ""), quote=True)


def format_telegram_user_full_name(user: User | Any | None) -> str:
    """Return a Telegram user's complete display name (first + last) or username/ID fallback."""
    if user is None:
        return ""
    full = str(getattr(user, "full_name", "") or "").strip()
    if full:
        return full
    first = str(getattr(user, "first_name", "") or "").strip()
    last = str(getattr(user, "last_name", "") or "").strip()
    joined = " ".join(part for part in (first, last) if part).strip()
    if joined:
        return joined
    username = str(getattr(user, "username", "") or "").strip()
    if username:
        return f"@{username.lstrip('@')}"
    uid = getattr(user, "id", None)
    return str(uid) if uid is not None else ""


def resolve_user_display_name(
    user_id: str | int | None,
    *,
    coordinator: Any | None = None,
    store: Any | None = None,
    telegram_user: User | Any | None = None,
    historical_name: str | None = None,
    fallback_label: str = "Unknown User",
) -> str:
    """Resolve the best available complete display name for a Telegram user ID."""
    uid = str(user_id).strip() if user_id is not None else ""

    live = format_telegram_user_full_name(telegram_user)
    if live and live != uid:
        return live

    if coordinator is not None and uid:
        names = getattr(coordinator, "_player_names", None)
        if isinstance(names, dict):
            cached = str(names.get(uid) or "").strip()
            if cached and cached != uid:
                return cached
        if store is None:
            store = getattr(coordinator, "store", None)

    if store is not None and uid:
        if hasattr(store, "get_player_profile"):
            try:
                prof = store.get_player_profile(uid)
                if prof is not None:
                    pname = str(getattr(prof, "display_name", "") or "").strip()
                    if pname and pname != uid:
                        return pname
                    uname = str(getattr(prof, "username", "") or "").strip()
                    if uname:
                        return f"@{uname.lstrip('@')}"
            except Exception:
                pass
        if uid.isdigit() and hasattr(store, "get_admin_staff"):
            try:
                staff = store.get_admin_staff(int(uid))
                if staff is not None:
                    sname = str(getattr(staff, "display_name", "") or "").strip()
                    if sname and sname != uid:
                        return sname
                    suname = str(getattr(staff, "username", "") or "").strip()
                    if suname:
                        return f"@{suname.lstrip('@')}"
            except Exception:
                pass

    hist = str(historical_name or "").strip()
    if hist and hist != uid:
        return hist

    return fallback_label


def format_user_link(
    user_id: str | int | None,
    display_name: str | None = None,
    *,
    fallback_label: str = "Unknown User",
    show_id: bool = False,
) -> str:
    """Format an escaped ID-based Telegram mention (`tg://user?id=...`) with optional monospace ID."""
    uid = str(user_id).strip() if user_id is not None else ""
    label = str(display_name or "").strip()
    if not label or label == uid:
        label = fallback_label
    safe_label = esc_html(label)
    if uid.isdigit():
        mention = f'<a href="tg://user?id={uid}">{safe_label}</a>'
    else:
        mention = safe_label
    if show_id and uid:
        return f"{mention} (<code>{esc_html(uid)}</code>)"
    return mention


def format_user_identity(
    user_id: str | int | None,
    *,
    coordinator: Any | None = None,
    store: Any | None = None,
    telegram_user: User | Any | None = None,
    historical_name: str | None = None,
    fallback_label: str = "Unknown User",
    show_id: bool = False,
) -> str:
    """Resolve display name and render a hyperlinked Telegram identity."""
    name = resolve_user_display_name(
        user_id,
        coordinator=coordinator,
        store=store,
        telegram_user=telegram_user,
        historical_name=historical_name,
        fallback_label=fallback_label,
    )
    return format_user_link(
        user_id,
        name,
        fallback_label=fallback_label,
        show_id=show_id,
    )
