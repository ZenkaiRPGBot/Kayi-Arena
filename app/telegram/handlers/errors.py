"""Secret-free global error handler for Kayi Arena."""

from __future__ import annotations

import logging

from aiogram import Router
from aiogram.types import ErrorEvent

from app.telegram.safe_api import answer_callback_safe, send_message_safe

logger = logging.getLogger(__name__)


async def on_error(event: ErrorEvent) -> bool:
    exc = event.exception
    update = event.update
    cb_data = update.callback_query.data if update.callback_query else None
    msg = update.message or (update.callback_query.message if update.callback_query else None)
    chat_type = msg.chat.type if msg and msg.chat else "unknown"
    logger.error(
        "Unhandled update error: %s (update_id=%s, chat_type=%s, cb=%r)",
        type(exc).__name__,
        update.update_id,
        chat_type,
        cb_data,
        exc_info=exc,
    )
    from app.telegram.error_center import capture_error

    err_id = await capture_error(
        exc,
        module="telegram.dispatcher",
        handler="on_error",
        command=(msg.text.split()[0] if msg and getattr(msg, "text", None) and msg.text.startswith("/") else ""),
        callback_data=str(cb_data or ""),
        context={"update_id": update.update_id, "chat_type": chat_type},
    )
    if update.callback_query is not None:
        await answer_callback_safe(
            update.callback_query,
            f"⚠️ Unexpected error (Ref: {err_id}). The owner has been notified.",
            show_alert=True,
        )
    elif update.message is not None:
        await send_message_safe(
            update.message.bot,
            chat_id=update.message.chat.id,
            text=f"⚠️ Unexpected error while processing that request (Ref: <code>{err_id}</code>).",
        )
    return True


def build_errors_router() -> Router:
    r = Router(name="kayi_arena_errors")
    r.error.register(on_error)
    return r
