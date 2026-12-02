"""Universal target resolution, duration parsing, and actor-bound confirmations for quick admin commands."""

from __future__ import annotations

import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.identity import (
    esc_html,
    format_telegram_user_full_name,
    format_user_identity,
    resolve_user_display_name,
)
from app.telegram.rich_messages import make_inline_button

_DURATION_RE = re.compile(r"^(\d+)([mhd])$", re.IGNORECASE)
_PERMANENT_TOKENS = {"perm", "permanent", "forever", "indefinite"}
CONFIRM_TTL_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class ResolvedTarget:
    """Safely resolved Telegram user target."""

    user_id: str
    display_name: str
    username: str | None = None
    telegram_user: Any | None = None
    from_reply: bool = False

    def html_identity(self, coordinator: Any | None = None, *, show_id: bool = True) -> str:
        return format_user_identity(
            self.user_id,
            coordinator=coordinator,
            telegram_user=self.telegram_user,
            historical_name=self.display_name,
            show_id=show_id,
        )


@dataclass(slots=True)
class PendingQuickConfirmation:
    """Short-lived, single-use, actor-bound confirmation for high-risk quick commands."""

    token: str
    actor_id: str
    action: str
    summary_html: str
    execute: Callable[[], Awaitable[str]]
    created_at: float = field(default_factory=time.monotonic)
    expires_at: float = field(default_factory=lambda: time.monotonic() + CONFIRM_TTL_SECONDS)
    consumed: bool = False


def parse_duration_token(token: str | None) -> tuple[bool, int | None, str] | None:
    """Parse `30m`, `12h`, `7d`, or `permanent`. Returns `(is_perm, seconds, label)` or `None` if not a duration."""
    if not token:
        return None
    raw = token.strip().lower()
    if raw in _PERMANENT_TOKENS:
        return True, None, "permanent"
    m = _DURATION_RE.match(raw)
    if not m:
        return None
    amount = int(m.group(1))
    unit = m.group(2).lower()
    if amount <= 0:
        return None
    mult = {"m": 60, "h": 3600, "d": 86400}[unit]
    if unit == "m":
        label = f"{amount} minute{'s' if amount != 1 else ''}"
    elif unit == "h":
        label = f"{amount} hour{'s' if amount != 1 else ''}"
    else:
        label = f"{amount} day{'s' if amount != 1 else ''}"
    return False, amount * mult, label


def split_command_args(text: str | None) -> list[str]:
    """Split command arguments preserving non-empty tokens after `/cmd`."""
    raw = (text or "").strip()
    if not raw:
        return []
    parts = raw.split()
    if parts and parts[0].startswith("/"):
        return parts[1:]
    return parts


def _lookup_known_username(coordinator: Any, username: str) -> tuple[ResolvedTarget | None, str | None]:
    """Look up a known `@username` safely without guessing ambiguous or unknown names."""
    uname = username.lstrip("@").strip().lower()
    if not uname:
        return None, "Invalid username."
    matches: dict[str, tuple[str, str | None]] = {}

    player_usernames = getattr(coordinator, "_player_usernames", None)
    if isinstance(player_usernames, dict):
        for uid, u in player_usernames.items():
            if str(u or "").lstrip("@").lower() == uname:
                name = resolve_user_display_name(uid, coordinator=coordinator)
                matches[str(uid)] = (name, str(u).lstrip("@"))

    store = getattr(coordinator, "store", None)
    if store is not None:
        if hasattr(store, "list_known_users"):
            try:
                for row in store.list_known_users(limit=200, search=uname):
                    ru = str(row.get("username") or "").lstrip("@").lower()
                    if ru == uname:
                        uid = str(row["user_id"])
                        matches.setdefault(uid, (str(row.get("display_name") or uid), str(row.get("username") or "").lstrip("@")))
            except Exception:
                pass
        if hasattr(store, "list_admin_staff"):
            try:
                for st in store.list_admin_staff():
                    su = str(getattr(st, "username", "") or "").lstrip("@").lower()
                    if su == uname:
                        uid = str(st.user_id)
                        matches.setdefault(uid, (st.display_name, str(st.username or "").lstrip("@")))
            except Exception:
                pass

    if not matches:
        return None, f"Unknown username <code>@{esc_html(uname)}</code>. Use a numeric user ID or reply to their message."
    if len(matches) > 1:
        return None, f"Ambiguous username <code>@{esc_html(uname)}</code> matches multiple known accounts. Use a numeric user ID or reply to their message."
    uid, (dname, clean_u) = next(iter(matches.items()))
    return ResolvedTarget(user_id=uid, display_name=dname, username=clean_u, from_reply=False), None


def _resolve_reply_target(message: Message, coordinator: Any) -> tuple[ResolvedTarget | None, str | None]:
    """Extract a safe user target from `message.reply_to_message`."""
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return None, None
    if getattr(reply, "sender_chat", None) is not None:
        return None, "Cannot target an anonymous admin or channel post."
    ruser = getattr(reply, "from_user", None)
    if ruser is None:
        return None, "Replied message has no identifiable user sender."
    if getattr(ruser, "is_bot", False):
        return None, "Cannot target a bot account via reply."
    if hasattr(coordinator, "register_user"):
        try:
            coordinator.register_user(ruser)
        except Exception:
            pass
    uid = str(ruser.id)
    dname = format_telegram_user_full_name(ruser) or resolve_user_display_name(uid, coordinator=coordinator)
    return (
        ResolvedTarget(
            user_id=uid,
            display_name=dname,
            username=getattr(ruser, "username", None),
            telegram_user=ruser,
            from_reply=True,
        ),
        None,
    )


def _extract_text_mention_target(
    message: Message, coordinator: Any
) -> tuple[ResolvedTarget, int] | None:
    """Match a `text_mention` entity only at the first argument position, returning `(target, end_offset)`."""
    entities = getattr(message, "entities", None) or []
    raw_text = getattr(message, "text", None) or ""
    if not entities or not raw_text:
        return None
    parts = raw_text.split(None, 1)
    if len(parts) < 2 or not parts[0].startswith("/"):
        return None
    arg_start = len(raw_text) - len(parts[1])
    for ent in entities:
        if getattr(ent, "type", None) != "text_mention" or getattr(ent, "user", None) is None:
            continue
        if int(getattr(ent, "offset", -1)) != arg_start:
            continue
        euser = ent.user
        if getattr(euser, "is_bot", False):
            continue
        if hasattr(coordinator, "register_user"):
            try:
                coordinator.register_user(euser)
            except Exception:
                pass
        uid = str(euser.id)
        dname = format_telegram_user_full_name(euser) or resolve_user_display_name(uid, coordinator=coordinator)
        end_offset = int(ent.offset) + int(ent.length)
        return (
            ResolvedTarget(
                user_id=uid,
                display_name=dname,
                username=getattr(euser, "username", None),
                telegram_user=euser,
                from_reply=False,
            ),
            end_offset,
        )
    return None


def resolve_target_user(
    message: Message,
    coordinator: Any,
    args: list[str],
    *,
    require_target: bool = True,
) -> tuple[ResolvedTarget | None, list[str], str | None]:
    """Resolve target user from numeric ID, `@username`, `text_mention`, or replied message.

    Rejects conflicting explicit and replied targets, anonymous senders, and unknown/ambiguous usernames.
    Returns `(target, remaining_args, error_html)`.
    """
    reply_target, reply_err = _resolve_reply_target(message, coordinator)
    explicit_target: ResolvedTarget | None = None
    explicit_err: str | None = None
    consumed_tokens = 0

    if args:
        tok = args[0].strip()
        if tok.isdigit():
            uid = tok
            dname = resolve_user_display_name(uid, coordinator=coordinator)
            explicit_target = ResolvedTarget(user_id=uid, display_name=dname, from_reply=False)
            consumed_tokens = 1
        elif tok.startswith("@") and len(tok) > 1:
            explicit_target, explicit_err = _lookup_known_username(coordinator, tok)
            consumed_tokens = 1
        else:
            tm = _extract_text_mention_target(message, coordinator)
            if tm is not None:
                explicit_target, end_offset = tm
                raw_text = getattr(message, "text", None) or ""
                tail = raw_text[end_offset:].split()
                consumed_tokens = max(1, len(args) - len(tail))

    if explicit_err:
        return None, args, explicit_err

    remaining = args[consumed_tokens:] if consumed_tokens else args
    if explicit_target is not None and reply_target is not None:
        if explicit_target.user_id != reply_target.user_id:
            return (
                None,
                args,
                "⚠️ Conflicting targets: explicit argument and replied message refer to different users.",
            )
        return explicit_target, remaining, None

    if explicit_target is not None:
        return explicit_target, remaining, None

    if reply_err and not explicit_target:
        return None, args, reply_err

    if reply_target is not None:
        return reply_target, args, None

    if require_target:
        return (
            None,
            args,
            "❌ No target user specified. Provide a numeric user ID, known <code>@username</code>, or reply to a user's message.",
        )
    return None, args, None


def _confirm_store(coordinator: Any) -> dict[str, PendingQuickConfirmation]:
    store = getattr(coordinator, "_quick_confirmations", None)
    if store is None:
        store = {}
        setattr(coordinator, "_quick_confirmations", store)
    return store


def create_quick_confirmation(
    coordinator: Any,
    *,
    actor_id: str,
    action: str,
    summary_html: str,
    execute: Callable[[], Awaitable[str]],
    confirm_label: str = "✅ Confirm",
    danger: bool = True,
) -> tuple[PendingQuickConfirmation, InlineKeyboardMarkup]:
    """Register an actor-bound, short-lived, single-use confirmation and return its markup."""
    now = time.monotonic()
    store = _confirm_store(coordinator)
    # Prune expired entries
    for k in [k for k, v in store.items() if v.expires_at <= now or v.consumed]:
        store.pop(k, None)

    token = uuid.uuid4().hex[:12]
    pending = PendingQuickConfirmation(
        token=token,
        actor_id=str(actor_id),
        action=action,
        summary_html=summary_html,
        execute=execute,
        created_at=now,
        expires_at=now + CONFIRM_TTL_SECONDS,
    )
    store[token] = pending
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                make_inline_button(
                    confirm_label,
                    callback_data=f"admqc:ok:{token}",
                    style=STYLE_DANGER if danger else STYLE_SUCCESS,
                ),
                make_inline_button("✖ Cancel", callback_data=f"admqc:no:{token}"),
            ]
        ]
    )
    return pending, markup


def get_quick_confirmation(coordinator: Any, token: str) -> PendingQuickConfirmation | None:
    store = _confirm_store(coordinator)
    item = store.get(token)
    if item is None:
        return None
    if item.consumed or time.monotonic() > item.expires_at:
        store.pop(token, None)
        return None
    return item


def pop_quick_confirmation(coordinator: Any, token: str) -> PendingQuickConfirmation | None:
    store = _confirm_store(coordinator)
    return store.pop(token, None)
