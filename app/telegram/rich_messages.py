"""Reusable Telegram Bot API 10.1+ Rich Messages with conventional fallback.

Supports native `InputRichMessage` (both typed aiogram 3.34+ `InputRichBlock*`
and Bot API `html` with `<details>`, `<tg-button-row>`, `<table>`, `<img>`,
`<tg-document>`, and `<blockquote expandable>`) for `sendRichMessage` and
`editMessageText(rich_message=...)`, with explicit-logged conventional HTML
fallback when native Rich Messages are unavailable.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from typing import Any, Literal, Sequence

import aiogram
import aiogram.methods as _aiogram_methods
import aiogram.types as _aiogram_types
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.telegram.constants import (
    MAX_CAPTION_LENGTH,
    MAX_MESSAGE_LENGTH,
    SECTION_SEPARATOR,
    STYLE_DANGER,
    STYLE_PRIMARY,
    STYLE_SUCCESS,
    to_bold_serif,
    to_small_caps_digits,
)

CONVENTIONAL_TEXT_LIMIT = MAX_MESSAGE_LENGTH  # 4096
CONVENTIONAL_CAPTION_LIMIT = MAX_CAPTION_LENGTH  # 1024
NATIVE_RICH_TEXT_LIMIT = 32768
MAX_CALLBACK_DATA_BYTES = 64

VALID_BUTTON_STYLES = frozenset({STYLE_SUCCESS, STYLE_PRIMARY, STYLE_DANGER})


def _build_expandable_quote_block(blk: RichExpandableQuote) -> Any:
    """Construct InputRichBlockExpandableBlockQuotation compatible with both aiogram 3.31 and 3.34+."""
    quote_cls = _aiogram_types.InputRichBlockExpandableBlockQuotation
    fields = getattr(quote_cls, "model_fields", {})
    kwargs: dict[str, Any] = {}
    if "blocks" in fields:
        kwargs["blocks"] = [_aiogram_types.InputRichBlockParagraph(text=blk.text)]
    else:
        kwargs["text"] = blk.text
    if blk.label and "credit" in fields:
        kwargs["credit"] = blk.label
    return quote_cls(**kwargs)


def supports_native_rich_messages() -> bool:
    """Return True if the installed aiogram package exposes native Rich Message types."""
    return hasattr(_aiogram_types, "InputRichMessage") and hasattr(
        _aiogram_methods, "SendRichMessage"
    )


def installed_aiogram_version() -> str:
    return getattr(aiogram, "__version__", "unknown")


def esc_html(value: object) -> str:
    return html.escape(str(value or ""), quote=True)


def clamp_rich_text(text: str, limit: int = CONVENTIONAL_TEXT_LIMIT) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1] + "…"


def validate_callback_data(callback_data: str) -> str:
    raw = callback_data.encode("utf-8")
    if len(raw) > MAX_CALLBACK_DATA_BYTES:
        raise ValueError(
            f"Telegram callback_data exceeds {MAX_CALLBACK_DATA_BYTES} bytes: {len(raw)}"
        )
    return callback_data


def make_inline_button(
    text: str,
    *,
    callback_data: str | None = None,
    url: str | None = None,
    style: str | None = None,
) -> InlineKeyboardButton:
    """Build an InlineKeyboardButton with optional Bot API color style."""
    if style is not None and style not in VALID_BUTTON_STYLES:
        raise ValueError(f"Unsupported button style: {style!r}")
    kwargs: dict[str, Any] = {"text": text}
    if callback_data is not None:
        kwargs["callback_data"] = validate_callback_data(callback_data)
    if url is not None:
        kwargs["url"] = url
    if style is not None:
        kwargs["style"] = style
    return InlineKeyboardButton(**kwargs)


@dataclass(frozen=True, slots=True)
class RichButton:
    """Interactive button usable inside RichMessage `<tg-button-row>` or InlineKeyboardMarkup."""

    text: str
    callback_data: str | None = None
    url: str | None = None
    style: str | None = None

    def to_inline_button(self) -> InlineKeyboardButton:
        return make_inline_button(
            self.text,
            callback_data=self.callback_data,
            url=self.url,
            style=self.style,
        )

    def to_native_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"text": self.text}
        if self.callback_data is not None:
            payload["callback_data"] = validate_callback_data(self.callback_data)
        if self.url is not None:
            payload["url"] = self.url
        if self.style is not None:
            payload["style"] = self.style
        return payload

    def to_aiogram_rich_button(self) -> Any:
        """Build a typed `aiogram.types.RichMessageButton` when installed, else native dict."""
        cls = getattr(_aiogram_types, "RichMessageButton", None)
        if cls is not None:
            kwargs: dict[str, Any] = {"text": self.text}
            if self.callback_data is not None:
                kwargs["callback_data"] = validate_callback_data(self.callback_data)
            elif self.url is not None:
                kwargs["url"] = self.url
            if self.style is not None:
                kwargs["style"] = self.style
            return cls(**kwargs)
        return self.to_native_dict()

    def to_native_html(self) -> str:
        attrs: list[str] = []
        if self.callback_data is not None:
            attrs.append('type="callback_data"')
            attrs.append(f'data="{esc_html(validate_callback_data(self.callback_data))}"')
        elif self.url is not None:
            attrs.append('type="url"')
            attrs.append(f'url="{esc_html(self.url)}"')
        if self.style is not None:
            attrs.append(f'style="{esc_html(self.style)}"')
        attr_str = (" " + " ".join(attrs)) if attrs else ""
        return f"<tg-button{attr_str}>{esc_html(self.text)}</tg-button>"


def _native_lines(text: str, *, raw_html: bool = False) -> str:
    """Escape text if needed and convert newlines to `<br/>` for Telegram Rich HTML."""
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    body = normalized if raw_html else esc_html(normalized)
    return body.replace("\n", "<br/>")


@dataclass(frozen=True, slots=True)
class RichParagraph:
    """Compact text paragraph with optional ordinary bold label."""

    text: str
    bold_label: str | None = None
    raw_html: bool = False

    def render_conventional(self) -> str:
        body = self.text if self.raw_html else esc_html(self.text)
        if self.bold_label:
            return f"<b>{esc_html(self.bold_label)}:</b> {body}"
        return body

    def render_native_html(self) -> str:
        normalized = str(self.text or "").replace("\r\n", "\n").replace("\r", "\n")
        chunks = [c for c in normalized.split("\n\n") if c.strip()]
        if not chunks:
            chunks = [""]
        rendered: list[str] = []
        for idx, chunk in enumerate(chunks):
            body = _native_lines(chunk, raw_html=self.raw_html)
            if idx == 0 and self.bold_label:
                rendered.append(f"<p><b>{esc_html(self.bold_label)}:</b> {body}</p>")
            else:
                rendered.append(f"<p>{body}</p>")
        return "".join(rendered)


@dataclass(frozen=True, slots=True)
class RichExpandableQuote:
    """Native Telegram `<blockquote expandable>` block with optional bold label."""

    text: str
    label: str | None = None
    raw_html: bool = False

    def render_conventional(self) -> str:
        header = f"<b>{esc_html(self.label)}</b>\n" if self.label else ""
        body = self.text if self.raw_html else esc_html(self.text)
        return f"{header}<blockquote expandable>{body}</blockquote>"

    def render_native_html(self) -> str:
        header = f"<p><b>{esc_html(self.label)}</b></p>" if self.label else ""
        body = _native_lines(self.text, raw_html=self.raw_html)
        return f"{header}<blockquote expandable>{body}</blockquote>"


@dataclass(frozen=True, slots=True)
class RichTable:
    """Compact table rendered as `<table>` in Rich Messages or compact rows in fallback."""

    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]
    title: str | None = None
    raw_html: bool = False

    def render_conventional(self) -> str:
        lines: list[str] = []
        if self.title:
            lines.append(f"<b>{esc_html(self.title)}</b>")
        for row in self.rows:
            if len(self.headers) == 2 and len(row) == 2:
                key = row[0] if self.raw_html else esc_html(row[0])
                val = row[1] if self.raw_html else esc_html(row[1])
                lines.append(f"• <b>{key}:</b> {val}")
            else:
                parts = [
                    f"<b>{esc_html(h)}:</b> {v if self.raw_html else esc_html(v)}" if h else (v if self.raw_html else esc_html(v))
                    for h, v in zip(self.headers, row)
                ]
                lines.append("• " + " · ".join(parts))
        return "\n".join(lines)

    def render_native_html(self) -> str:
        parts: list[str] = []
        if self.title:
            parts.append(f"<p><b>{esc_html(self.title)}</b></p>")
        head = "".join(f"<th>{esc_html(h)}</th>" for h in self.headers)
        body_rows = "".join(
            "<tr>" + "".join(f"<td>{_native_lines(cell, raw_html=self.raw_html)}</td>" for cell in row) + "</tr>"
            for row in self.rows
        )
        parts.append(f"<table><tr>{head}</tr>{body_rows}</table>")
        return "".join(parts)


@dataclass(frozen=True, slots=True)
class RichMediaBlock:
    """Genuine native photo or document block for Rich Messages and fallback delivery."""

    kind: Literal["photo", "document"]
    ref: str
    caption: str = ""
    filename: str | None = None

    def render_conventional(self) -> str:
        if self.caption:
            return esc_html(self.caption)
        return ""

    def render_native_html(self) -> str:
        cap = f"<figcaption>{esc_html(self.caption)}</figcaption>" if self.caption else ""
        is_url = self.ref.startswith(("http://", "https://", "attach://"))
        if not is_url:
            # Telegram Rich HTML <img src> / <tg-document src> require HTTP(S)/attach URLs;
            # cached file_id references are delivered via typed InputRichBlockPhoto/Document.
            return ""
        if self.kind == "photo":
            return f'<img src="{esc_html(self.ref)}" alt="{esc_html(self.caption)}">{cap}'
        fname = esc_html(self.filename or "attachment")
        return f'<tg-document src="{esc_html(self.ref)}" name="{fname}">{cap}</tg-document>'

    def to_native_block_dict(self) -> dict[str, Any]:
        if self.kind == "photo":
            blk: dict[str, Any] = {
                "type": "photo",
                "photo": {"type": "photo", "media": self.ref},
            }
        else:
            blk = {
                "type": "document",
                "document": {"type": "document", "media": self.ref},
            }
        if self.caption:
            blk["caption"] = {"text": self.caption}
        return blk


@dataclass(frozen=True, slots=True)
class RichCollapsibleSection:
    """Native `<details>` collapsible section with embedded `<tg-button-row>` actions."""

    summary: str
    blocks: tuple[Any, ...] = ()
    expanded: bool = False
    toggle_callback: str | None = None
    embedded_buttons: tuple[tuple[RichButton, ...], ...] = ()
    count_label: str | None = None

    def _summary_line(self) -> str:
        marker = "▾" if self.expanded else "▸"
        suffix = f" ({esc_html(self.count_label)})" if self.count_label else ""
        return f"{marker} <b>{esc_html(self.summary)}</b>{suffix}"

    def _summary_label_plain(self) -> str:
        marker = "▾" if self.expanded else "▸"
        suffix = f" ({self.count_label})" if self.count_label else ""
        return f"{marker} {self.summary}{suffix}"

    def render_conventional_parts(self) -> tuple[str, list[list[InlineKeyboardButton]]]:
        lines: list[str] = [self._summary_line()]
        rows: list[list[InlineKeyboardButton]] = []
        if self.toggle_callback is not None:
            rows.append(
                [
                    make_inline_button(
                        self._summary_label_plain(),
                        callback_data=self.toggle_callback,
                        style=STYLE_SUCCESS if self.expanded else None,
                    )
                ]
            )
        if self.expanded or self.toggle_callback is None:
            for blk in self.blocks:
                if isinstance(blk, RichCollapsibleSection):
                    sub_txt, sub_rows = blk.render_conventional_parts()
                    if sub_txt:
                        lines.append(sub_txt)
                    rows.extend(sub_rows)
                else:
                    rendered = blk.render_conventional()
                    if rendered:
                        lines.append(rendered)
            for btn_row in self.embedded_buttons:
                if btn_row:
                    rows.append([b.to_inline_button() for b in btn_row])
        return "\n".join(lines), rows

    def render_native_html(self) -> str:
        open_attr = " open" if self.expanded else ""
        suffix = f" ({esc_html(self.count_label)})" if self.count_label else ""
        inner: list[str] = []
        for blk in self.blocks:
            inner.append(blk.render_native_html())
        for btn_row in self.embedded_buttons:
            if btn_row:
                inner.append(
                    "<tg-button-row>"
                    + "".join(b.to_native_html() for b in btn_row)
                    + "</tg-button-row>"
                )
        return (
            f"<details{open_attr}>"
            f"<summary><b>{esc_html(self.summary)}</b>{suffix}</summary>"
            + "".join(inner)
            + "</details>"
        )


RichBlock = (
    RichParagraph
    | RichExpandableQuote
    | RichTable
    | RichMediaBlock
    | RichCollapsibleSection
)


@dataclass(frozen=True, slots=True)
class RichDocument:
    """Complete Rich Message document with native Bot API 10.1+ & conventional fallback."""

    title: str
    subtitle: str = ""
    blocks: tuple[RichBlock, ...] = ()
    footer_buttons: tuple[tuple[RichButton, ...], ...] = ()
    top_buttons: tuple[tuple[RichButton, ...], ...] = ()
    use_separator: bool = False
    serif_title: bool = True

    def _formatted_title_html(self) -> str:
        if self.serif_title:
            return f"<b>{esc_html(to_bold_serif(self.title))}</b>"
        return f"<b>{esc_html(self.title)}</b>"

    def _formatted_subtitle_html(self) -> str:
        if not self.subtitle:
            return ""
        return esc_html(to_small_caps_digits(self.subtitle))

    def render_outer_reply_markup(self) -> InlineKeyboardMarkup | None:
        """Build outer InlineKeyboardMarkup with ONLY essential top/footer navigation."""
        kb_rows: list[list[InlineKeyboardButton]] = []
        for row in self.top_buttons:
            if row:
                kb_rows.append([b.to_inline_button() for b in row])
        for row in self.footer_buttons:
            if row:
                kb_rows.append([b.to_inline_button() for b in row])
        return InlineKeyboardMarkup(inline_keyboard=kb_rows) if kb_rows else None

    def render_conventional(
        self,
        *,
        limit: int = CONVENTIONAL_TEXT_LIMIT,
    ) -> tuple[str, InlineKeyboardMarkup | None, list[RichMediaBlock]]:
        lines: list[str] = [self._formatted_title_html()]
        sub = self._formatted_subtitle_html()
        if sub:
            lines.append(sub)
        if self.use_separator:
            lines.append(SECTION_SEPARATOR)

        kb_rows: list[list[InlineKeyboardButton]] = []
        for row in self.top_buttons:
            if row:
                kb_rows.append([b.to_inline_button() for b in row])

        media_blocks: list[RichMediaBlock] = []
        for blk in self.blocks:
            if isinstance(blk, RichMediaBlock):
                media_blocks.append(blk)
            if isinstance(blk, RichCollapsibleSection):
                txt, sec_rows = blk.render_conventional_parts()
                if txt:
                    lines.append(txt)
                kb_rows.extend(sec_rows)
            else:
                txt = blk.render_conventional()
                if txt:
                    lines.append(txt)

        for row in self.footer_buttons:
            if row:
                kb_rows.append([b.to_inline_button() for b in row])

        text = clamp_rich_text("\n".join(lines), limit=limit)
        markup = InlineKeyboardMarkup(inline_keyboard=kb_rows) if kb_rows else None
        return text, markup, media_blocks

    def render_native_html(self, *, limit: int = NATIVE_RICH_TEXT_LIMIT) -> str:
        parts: list[str] = [f"<p>{self._formatted_title_html()}</p>"]
        sub = self._formatted_subtitle_html()
        if sub:
            parts.append(f"<p>{sub}</p>")
        if self.use_separator:
            parts.append(f"<p>{SECTION_SEPARATOR}</p>")
        for blk in self.blocks:
            parts.append(blk.render_native_html())
        return clamp_rich_text("".join(parts), limit=limit)

    def to_native_rich_payload(self) -> dict[str, Any]:
        """Build a Telegram Bot API `InputRichMessage` JSON payload."""
        return {"html": self.render_native_html()}

    def _has_file_id_media(self) -> bool:
        for blk in self.blocks:
            if isinstance(blk, RichMediaBlock) and blk.ref and not blk.ref.startswith(("http://", "https://", "attach://")):
                return True
        return False

    def to_aiogram_typed_blocks(self) -> list[Any] | None:
        """Build typed `InputRichBlock*` list when needed (e.g., cached Telegram file_id media)."""
        if not hasattr(_aiogram_types, "InputRichBlockParagraph"):
            return None
        blocks_out: list[Any] = [
            _aiogram_types.InputRichBlockParagraph(text=self.title if not self.serif_title else to_bold_serif(self.title))
        ]
        if self.subtitle:
            blocks_out.append(_aiogram_types.InputRichBlockParagraph(text=to_small_caps_digits(self.subtitle)))
        for blk in self.blocks:
            if isinstance(blk, RichMediaBlock) and blk.ref:
                cap_obj = _aiogram_types.RichBlockCaption(text=blk.caption) if blk.caption else None
                if blk.kind == "photo":
                    blocks_out.append(
                        _aiogram_types.InputRichBlockPhoto(
                            photo=_aiogram_types.InputMediaPhoto(media=blk.ref),
                            caption=cap_obj,
                        )
                    )
                else:
                    blocks_out.append(
                        _aiogram_types.InputRichBlockDocument(
                            document=_aiogram_types.InputMediaDocument(media=blk.ref),
                            caption=cap_obj,
                        )
                    )
            elif isinstance(blk, RichParagraph):
                txt = f"{blk.bold_label}: {blk.text}" if blk.bold_label else blk.text
                blocks_out.append(_aiogram_types.InputRichBlockParagraph(text=txt))
            elif isinstance(blk, RichTable):
                cell_cls = _aiogram_types.RichBlockTableCell
                rows = [[cell_cls(text=h, align="left", valign="top", is_header=True) for h in blk.headers]]
                rows.extend([[cell_cls(text=str(c), align="left", valign="top") for c in r] for r in blk.rows])
                blocks_out.append(_aiogram_types.InputRichBlockTable(cells=rows, is_compact=True))
            elif isinstance(blk, RichExpandableQuote):
                blocks_out.append(_build_expandable_quote_block(blk))
            elif isinstance(blk, RichCollapsibleSection):
                inner: list[Any] = []
                for sub in blk.blocks:
                    if isinstance(sub, RichParagraph):
                        inner.append(_aiogram_types.InputRichBlockParagraph(text=sub.text))
                    elif isinstance(sub, RichExpandableQuote):
                        inner.append(_build_expandable_quote_block(sub))
                    elif isinstance(sub, RichTable):
                        cell_cls = _aiogram_types.RichBlockTableCell
                        rows = [[cell_cls(text=h, align="left", valign="top", is_header=True) for h in sub.headers]]
                        rows.extend([[cell_cls(text=str(c), align="left", valign="top") for c in r] for r in sub.rows])
                        inner.append(_aiogram_types.InputRichBlockTable(cells=rows, is_compact=True))
                for brow in blk.embedded_buttons:
                    if brow:
                        inner.append(
                            _aiogram_types.InputRichBlockButtons(
                                buttons=[b.to_aiogram_rich_button() for b in brow]
                            )
                        )
                blocks_out.append(
                    _aiogram_types.InputRichBlockDetails(
                        summary=blk.summary,
                        blocks=inner or [_aiogram_types.InputRichBlockParagraph(text="—")],
                        is_open=blk.expanded,
                    )
                )
        return blocks_out

    def to_aiogram_input_rich_message(self) -> Any:
        """Return typed `aiogram.types.InputRichMessage` when installed, else payload dict."""
        cls = getattr(_aiogram_types, "InputRichMessage", None)
        if cls is not None:
            if self._has_file_id_media():
                typed_blocks = self.to_aiogram_typed_blocks()
                if typed_blocks:
                    return cls(blocks=typed_blocks)
            return cls(html=self.render_native_html())
        return self.to_native_rich_payload()
