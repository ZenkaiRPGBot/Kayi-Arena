"""Resilient Telegram Bot API wrappers for Kayi Arena.

Handles rate limits (`TelegramRetryAfter`), "message is not modified",
deleted messages, invalid media, missing permissions, expired callback queries,
bot removal (`TelegramForbiddenError`), and transient network errors.
"""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar, Token
from typing import Any, Callable

from aiogram import Bot
from aiogram.enums import ParseMode
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramNetworkError,
    TelegramRetryAfter,
)
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, InputMediaPhoto, Message, ReplyParameters

logger = logging.getLogger(__name__)


def _is_not_modified_error(exc: TelegramBadRequest) -> bool:
    return "message is not modified" in str(exc).lower()


def _is_missing_message_error(exc: TelegramBadRequest) -> bool:
    msg = str(exc).lower()
    return (
        "message to edit not found" in msg
        or "message can't be edited" in msg
        or "message_id_invalid" in msg
    )


async def _call_with_retry(coro_factory: Any, *, max_attempts: int = 3) -> Any:
    for attempt in range(max_attempts):
        try:
            return await coro_factory()
        except TelegramRetryAfter as exc:
            wait = float(getattr(exc, "retry_after", 1.0) or 1.0)
            if wait > 15.0:
                logger.warning("Telegram rate limit exceeds bounded retry window; aborting")
                raise
            logger.warning("Telegram rate limit hit; retrying in %.2fs", wait)
            if attempt + 1 >= max_attempts:
                raise
            await asyncio.sleep(wait)
        except TelegramNetworkError as exc:
            logger.warning("Transient Telegram network error: %s", type(exc).__name__)
            if attempt + 1 >= max_attempts:
                raise
            await asyncio.sleep(0.5 * (attempt + 1))


async def answer_callback_safe(
    query: CallbackQuery,
    text: str | None = None,
    *,
    show_alert: bool = False,
) -> bool:
    try:
        await query.answer(text=text, show_alert=show_alert)
        return True
    except TelegramBadRequest as exc:
        logger.debug("Callback answer failed (likely expired): %s", exc)
        return False
    except Exception as exc:
        logger.warning("Unexpected error answering callback: %s", type(exc).__name__)
        return False


async def send_message_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    reply_to_message_id: int | None = None,
    disable_web_page_preview: bool = True,
) -> Message | None:
    try:
        return await _call_with_retry(
            lambda: bot.send_message(
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
                reply_to_message_id=reply_to_message_id,
                disable_web_page_preview=disable_web_page_preview,
            )
        )
    except TelegramForbiddenError:
        logger.info("Cannot send message to chat %s (bot removed or blocked)", chat_id)
        return None
    except TelegramBadRequest as exc:
        logger.warning("BadRequest sending message to %s: %s", chat_id, exc)
        return None
    except Exception as exc:
        logger.warning("Failed sending message to %s: %s", chat_id, type(exc).__name__)
        return None


async def edit_message_text_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    message_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    disable_web_page_preview: bool = True,
) -> bool:
    """Edit text message safely. Returns True if edited or already identical."""
    try:
        await _call_with_retry(
            lambda: bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
                disable_web_page_preview=disable_web_page_preview,
            )
        )
        return True
    except TelegramBadRequest as exc:
        if _is_not_modified_error(exc):
            return True
        if _is_missing_message_error(exc):
            logger.info("Target message %s in chat %s missing/uneditable", message_id, chat_id)
            return False
        logger.warning("BadRequest editing message %s in %s: %s", message_id, chat_id, exc)
        return False
    except TelegramForbiddenError:
        logger.info("Cannot edit message in chat %s (bot removed or blocked)", chat_id)
        return False
    except Exception as exc:
        logger.warning("Failed editing message %s in %s: %s", message_id, chat_id, type(exc).__name__)
        return False


async def send_photo_or_text_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    photo: str | None,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    fallback_photo: str | None = None,
    reply_to_message_id: int | None = None,
) -> tuple[Message | None, bool]:
    """Send a photo card, falling back cleanly to fallback_photo or plain text.

    Returns (Message | None, is_photo_message).
    """
    candidates = [ref for ref in (photo, fallback_photo) if ref]
    for ref in candidates:
        try:
            msg = await _call_with_retry(
                lambda r=ref: bot.send_photo(
                    chat_id=chat_id,
                    photo=r,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    reply_to_message_id=reply_to_message_id,
                )
            )
            return msg, True
        except TelegramForbiddenError:
            logger.info("Cannot send photo to chat %s (bot removed or blocked)", chat_id)
            return None, False
        except TelegramBadRequest as exc:
            logger.warning("Invalid media ref %r for chat %s: %s", ref, chat_id, exc)
            continue
        except Exception as exc:
            logger.warning("Failed sending photo to %s: %s", chat_id, type(exc).__name__)
            try:
                from app.telegram.error_center import capture_error

                await capture_error(
                    exc,
                    severity="warning",
                    module="app.telegram.safe_api",
                    handler="send_photo_with_fallback_safe",
                    context={"chat_id": chat_id},
                    notify_owner=False,
                )
            except Exception:
                pass
            continue

    msg = await send_message_safe(
        bot,
        chat_id=chat_id,
        text=caption,
        reply_markup=reply_markup,
        reply_to_message_id=reply_to_message_id,
    )
    return msg, False


async def send_video_or_text_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    video: Any,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    supports_streaming: bool = True,
    reply_to_message_id: int | None = None,
) -> tuple[Message | None, bool]:
    """Send a video (preserving audio) with automatic fallback to plain text on failure."""
    if video:
        try:
            msg = await _call_with_retry(
                lambda: bot.send_video(
                    chat_id=chat_id,
                    video=video,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                    supports_streaming=supports_streaming,
                )
            )
            return msg, True
        except TelegramForbiddenError:
            logger.info("Cannot send video to chat %s (bot removed or blocked)", chat_id)
            return None, False
        except TelegramBadRequest as exc:
            logger.warning("Invalid video ref for chat %s: %s", chat_id, exc)
        except Exception as exc:
            logger.warning("Failed sending video to %s: %s", chat_id, type(exc).__name__)

    msg = await send_message_safe(
        bot,
        chat_id=chat_id,
        text=caption,
        reply_markup=reply_markup,
        reply_to_message_id=reply_to_message_id,
    )
    return msg, False


async def replace_text_with_photo_card_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    old_message_id: int,
    photo: Any,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    fallback_photo: Any | None = None,
) -> tuple[Message | None, bool]:
    """Upgrade a text card into a photo card by sending the photo and deleting the old text."""
    sent, is_photo = await send_photo_or_text_safe(
        bot,
        chat_id=chat_id,
        photo=photo,
        caption=caption,
        reply_markup=reply_markup,
        fallback_photo=fallback_photo,
    )
    if sent is not None and is_photo:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=old_message_id)
        except Exception:
            pass
    return sent, is_photo


async def edit_card_message_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    message_id: int,
    is_photo: bool,
    photo: Any | None,
    caption: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    fallback_photo: Any | None = None,
) -> tuple[bool, bool]:
    """Update an existing card message (photo or text) without losing controls.

    Returns (succeeded, still_is_photo).
    """
    if is_photo:
        media_ref = photo or fallback_photo
        if media_ref:
            try:
                await _call_with_retry(
                    lambda: bot.edit_message_media(
                        chat_id=chat_id,
                        message_id=message_id,
                        media=InputMediaPhoto(
                            media=media_ref,
                            caption=caption,
                            parse_mode=ParseMode.HTML,
                        ),
                        reply_markup=reply_markup,
                    )
                )
                return True, True
            except TelegramBadRequest as exc:
                if _is_not_modified_error(exc):
                    return True, True
                if _is_missing_message_error(exc):
                    return False, True
                logger.warning("edit_message_media failed (%s); falling back to caption edit", exc)
            except TelegramRetryAfter:
                logger.warning(
                    "edit_message_media rate-limited beyond retry window; "
                    "falling back to caption edit"
                )

        # Fallback: edit caption only on existing photo message
        try:
            await _call_with_retry(
                lambda: bot.edit_message_caption(
                    chat_id=chat_id,
                    message_id=message_id,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=reply_markup,
                )
            )
            return True, True
        except TelegramBadRequest as exc:
            if _is_not_modified_error(exc):
                return True, True
            if _is_missing_message_error(exc):
                return False, True
            logger.warning("edit_message_caption failed: %s", exc)
            return False, True
        except TelegramForbiddenError:
            return False, True
        except Exception as exc:
            logger.warning("Unexpected error editing photo card: %s", type(exc).__name__)
            return False, True

    ok = await edit_message_text_safe(
        bot,
        chat_id=chat_id,
        message_id=message_id,
        text=caption,
        reply_markup=reply_markup,
    )
    return ok, False


_rich_send_observer: ContextVar[Callable[[int | str, int], None] | None] = ContextVar(
    "_rich_send_observer", default=None
)


def set_rich_send_observer(cb: Callable[[int | str, int], None] | None) -> Token[Any]:
    return _rich_send_observer.set(cb)


def reset_rich_send_observer(token: Token[Any]) -> None:
    _rich_send_observer.reset(token)


async def send_rich_message_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    document: Any,
    prefer_native: bool = True,
    allow_fallback: bool = True,
    screen: str = "",
    reply_to_message_id: int | None = None,
    disable_web_page_preview: bool = True,
) -> Message | None:
    """Send a RichDocument using native `sendRichMessage` by default, with logged fallback."""
    from app.telegram.rich_messages import supports_native_rich_messages

    screen_name = screen or str(getattr(document, "title", "") or "unknown")[:60]
    if prefer_native and (supports_native_rich_messages() or hasattr(bot, "send_rich_message")):
        try:
            outer_markup = document.render_outer_reply_markup()
            rich_payload = document.to_aiogram_input_rich_message()
            send_fn = getattr(bot, "send_rich_message", None)
            if callable(send_fn):
                reply_params = (
                    ReplyParameters(message_id=reply_to_message_id)
                    if reply_to_message_id is not None
                    else None
                )
                sent = await _call_with_retry(
                    lambda: send_fn(
                        chat_id=chat_id,
                        rich_message=rich_payload,
                        reply_markup=outer_markup,
                        reply_parameters=reply_params,
                    )
                )
                obs = _rich_send_observer.get()
                if obs is not None and sent is not None and hasattr(sent, "message_id"):
                    obs(chat_id, int(sent.message_id))
                return sent
            logger.warning("Native sendRichMessage fallback [screen=%s op=send]: bot has no send_rich_message", screen_name)
        except TelegramForbiddenError:
            logger.info("Cannot send rich message to chat %s (bot removed or blocked)", chat_id)
            return None
        except TelegramBadRequest as exc:
            logger.warning("Native sendRichMessage fallback [screen=%s op=send] (TelegramBadRequest): %s", screen_name, str(exc)[:160])
            if not allow_fallback:
                raise
        except Exception as exc:
            logger.warning(
                "Native sendRichMessage fallback [screen=%s op=send] (%s): %s",
                screen_name,
                type(exc).__name__,
                str(exc)[:160],
            )
            if not allow_fallback:
                raise
    elif prefer_native:
        logger.debug("Native sendRichMessage unavailable [screen=%s op=send]; using HTML fallback", screen_name)

    if not allow_fallback:
        raise RuntimeError(f"Native sendRichMessage unavailable for screen={screen_name}")

    text, markup, media_blocks = document.render_conventional()
    photo_blocks = [m for m in media_blocks if m.kind == "photo" and m.ref]
    sent: Message | None
    if photo_blocks:
        sent, _ = await send_photo_or_text_safe(
            bot,
            chat_id=chat_id,
            photo=photo_blocks[0].ref,
            caption=text,
            reply_markup=markup,
            reply_to_message_id=reply_to_message_id,
        )
    else:
        sent = await send_message_safe(
            bot,
            chat_id=chat_id,
            text=text,
            reply_markup=markup,
            reply_to_message_id=reply_to_message_id,
            disable_web_page_preview=disable_web_page_preview,
        )
    obs = _rich_send_observer.get()
    if obs is not None and sent is not None and hasattr(sent, "message_id"):
        obs(chat_id, int(sent.message_id))
    return sent


async def edit_rich_message_safe(
    bot: Bot,
    *,
    chat_id: int | str,
    message_id: int,
    document: Any,
    prefer_native: bool = True,
    allow_fallback: bool = True,
    screen: str = "",
    disable_web_page_preview: bool = True,
) -> bool:
    """Edit a message with a RichDocument via `editMessageText(rich_message=...)`, with logged fallback."""
    from app.telegram.rich_messages import supports_native_rich_messages

    screen_name = screen or str(getattr(document, "title", "") or "unknown")[:60]
    if prefer_native and (
        supports_native_rich_messages() or hasattr(bot, "send_rich_message")
    ):
        try:
            outer_markup = document.render_outer_reply_markup()
            rich_payload = document.to_aiogram_input_rich_message()
            await _call_with_retry(
                lambda: bot.edit_message_text(
                    chat_id=chat_id,
                    message_id=message_id,
                    rich_message=rich_payload,
                    reply_markup=outer_markup,
                )
            )
            return True
        except TelegramBadRequest as exc:
            if _is_not_modified_error(exc):
                return True
            if _is_missing_message_error(exc):
                return False
            logger.warning(
                "Native editMessageText(rich_message) fallback [screen=%s op=edit] (TelegramBadRequest): %s",
                screen_name,
                str(exc)[:160],
            )
            if not allow_fallback:
                raise
        except TelegramForbiddenError:
            logger.info("Cannot edit rich message in chat %s (bot removed or blocked)", chat_id)
            return False
        except Exception as exc:
            logger.warning(
                "Native editMessageText(rich_message) fallback [screen=%s op=edit] (%s): %s",
                screen_name,
                type(exc).__name__,
                str(exc)[:160],
            )
            if not allow_fallback:
                raise
    elif prefer_native:
        logger.debug("Native editMessageText(rich_message) unavailable [screen=%s op=edit]; using HTML fallback", screen_name)

    if not allow_fallback:
        raise RuntimeError(f"Native editMessageText(rich_message) unavailable for screen={screen_name}")

    text, markup, _media = document.render_conventional()
    edited = await edit_message_text_safe(
        bot,
        chat_id=chat_id,
        message_id=message_id,
        text=text,
        reply_markup=markup,
        disable_web_page_preview=disable_web_page_preview,
    )
    if edited:
        return True
    sent = await send_message_safe(
        bot,
        chat_id=chat_id,
        text=text,
        reply_markup=markup,
        disable_web_page_preview=disable_web_page_preview,
    )
    obs = _rich_send_observer.get()
    if obs is not None and sent is not None and hasattr(sent, "message_id"):
        obs(chat_id, int(sent.message_id))
    return sent is not None
