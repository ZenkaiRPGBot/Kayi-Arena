"""Bulk Management & Publication Center Telegram UI handlers."""

from __future__ import annotations

import json
from typing import Any

from aiogram.types import BufferedInputFile, CallbackQuery, Message

from app.database import EvaluationStatus, generate_dataset_version
from app.scoring import DatasetKind
from app.telegram.bulk_io import (
    BulkImportPreview,
    apply_bulk_import,
    build_chatgpt_starter_kit_zip,
    build_export_payload,
    build_import_template,
    compute_publication_diff,
    export_csv_bytes,
    parse_bulk_upload,
    preview_bulk_import,
    undo_bulk_import,
)
from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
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


async def _send_doc_bytes(
    coordinator: ArenaTelegramCoordinator,
    chat_id: int | str,
    filename: str,
    data: bytes,
    caption: str,
) -> None:
    doc_file = BufferedInputFile(data, filename=filename)
    await coordinator.bot.send_document(chat_id=chat_id, document=doc_file, caption=caption)


def render_bulk_home(
    coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> RichDocument:
    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
    ]
    buttons: list[tuple[RichButton, ...]] = []
    if access.has("characters.export"):
        buttons.append(
            (
                RichButton("📤 Export All (Std JSON)", callback_data="adm:blk:exp:all:standard:json", style=STYLE_PRIMARY),
                RichButton("📤 Export All (CSV)", callback_data="adm:blk:exp:all:standard:csv"),
            )
        )
    for u in universes:
        row: list[RichButton] = []
        if access.has("characters.export", universe_id=u.universe_id):
            row.append(RichButton(f"📤 {u.name}", callback_data=f"adm:blk:expmenu:{u.universe_id}"))
        if access.has("characters.import", universe_id=u.universe_id):
            row.append(RichButton(f"📥 Import ({u.name})", callback_data=f"adm:blk:imp:{u.universe_id}", style=STYLE_SUCCESS))
        if access.has("characters.export", universe_id=u.universe_id):
            row.append(RichButton("🤖 Kit", callback_data=f"adm:blk:kit:{u.universe_id}"))
        if row:
            buttons.append(tuple(row))

    if access.has("characters.import"):
        buttons.append((RichButton("📜 Import History & Undo", callback_data="adm:blk:hist"),))

    guide = (
        "1. Download the ChatGPT Starter Kit.\n"
        "2. Upload the files to ChatGPT.\n"
        "3. Copy the prompt and specify characters or changes.\n"
        "4. Download the generated JSON.\n"
        "5. Tap Import and upload the JSON.\n"
        "6. Review the diff preview and confirm."
    )
    return RichDocument(
        title="📦 Bulk Management & Starter Kit",
        subtitle="Versioned JSON/CSV import, export, templates, and ChatGPT Starter Kit.",
        blocks=(RichExpandableQuote(guide, label="ChatGPT Starter Kit Guide"),),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_publication_center(
    coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> RichDocument:
    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
    ]
    rows: list[tuple[str, str]] = []
    buttons: list[tuple[RichButton, ...]] = []
    for u in universes:
        diff = compute_publication_diff(coordinator, u.universe_id)
        latest = diff["latest_version"] or "none"
        summary = f"Prod: {latest[:16]} · +{len(diff['added'])} / -{len(diff['removed'])} / ~{len(diff['modified'])}"
        rows.append((u.name, summary))
        if access.has("datasets.publish", universe_id=u.universe_id):
            buttons.append(
                (
                    RichButton(f"🚀 Publish ({u.name})", callback_data=f"adm:dpub:{u.universe_id}", style=STYLE_SUCCESS),
                    RichButton(f"📜 History ({u.name})", callback_data=f"adm:pub:hist:{u.universe_id}", style=STYLE_PRIMARY),
                )
            )
        else:
            buttons.append(
                (RichButton(f"📜 History ({u.name})", callback_data=f"adm:pub:hist:{u.universe_id}", style=STYLE_PRIMARY),)
            )

    return RichDocument(
        title="🚀 Publication Center",
        subtitle=f"Active mode: {coordinator.config.dataset_kind.value}",
        blocks=(
            RichTable(headers=("Universe", "Pending Changes"), rows=tuple(rows))
            if rows
            else RichParagraph("No accessible universes."),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


async def handle_bulk_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    if mode != "bulk_import" or not target_id:
        return False
    uid = str(message.from_user.id)
    if not access.has("characters.import", universe_id=target_id):
        coordinator.clear_admin_input_state(uid)
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
        return True

    raw_bytes: bytes | None = None
    filename = ""
    if message.document is not None:
        filename = str(getattr(message.document, "file_name", "") or "import.json")
        buf = await coordinator.bot.download(message.document)
        raw_bytes = buf.read() if hasattr(buf, "read") else bytes(buf)
    elif message.text:
        raw_bytes = message.text.encode("utf-8")
        filename = "import.json"

    if not raw_bytes:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text="⚠️ Please upload a valid JSON or CSV file.",
        )
        return True

    try:
        records = parse_bulk_upload(raw_bytes, filename=filename)
        preview = preview_bulk_import(coordinator, access, target_id, records)
    except Exception as exc:
        await send_message_safe(
            coordinator.bot,
            chat_id=message.chat.id,
            text=f"⚠️ Failed parsing import file: {esc(str(exc))}",
        )
        return True

    coordinator.clear_admin_input_state(uid)
    coordinator.set_pending_bulk_import(uid, preview)

    if preview.invalid_records or preview.conflicting_records:
        corr_bytes = json.dumps(preview.correction_payload(), indent=2).encode("utf-8")
        await _send_doc_bytes(
            coordinator,
            message.chat.id,
            f"{target_id}_corrections.json",
            corr_bytes,
            "⚠️ Correction file for invalid/conflicting rows.",
        )

    valid_cnt = len(preview.new_records) + len(preview.updated_records)
    top_btns: list[tuple[RichButton, ...]] = []
    if valid_cnt > 0:
        top_btns.append(
            (
                RichButton(f"✅ Confirm Import ({valid_cnt})", callback_data=f"adm:blk:confirm:{preview.import_id}", style=STYLE_SUCCESS),
                RichButton("✖ Cancel", callback_data="adm:blk:home", style=STYLE_DANGER),
            )
        )
    doc = RichDocument(
        title=f"📥 Import Preview · {target_id}",
        blocks=(
            RichTable(
                headers=("Category", "Count"),
                rows=(
                    ("New", str(len(preview.new_records))),
                    ("Updated", str(len(preview.updated_records))),
                    ("Unchanged", str(len(preview.unchanged_ids))),
                    ("Invalid", str(len(preview.invalid_records))),
                    ("Conflicts", str(len(preview.conflicting_records))),
                ),
            ),
        ),
        top_buttons=tuple(top_btns),
        footer_buttons=((RichButton("« Back to Bulk", callback_data="adm:blk:home", style=STYLE_PRIMARY),),),
    )
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
    return True


async def handle_bulk_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    if action not in {"blk", "pub"}:
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id

    if action == "blk":
        sub = args[0] if args else "home"
        if sub == "home":
            if not (access.has("characters.export") or access.has("characters.import")):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            doc = render_bulk_home(coordinator, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "expmenu" and len(args) >= 2:
            univ_id = args[1]
            if not access.has("characters.export", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            btns = [
                (
                    RichButton("Basic JSON", callback_data=f"adm:blk:exp:{univ_id}:basic:json"),
                    RichButton("Standard JSON", callback_data=f"adm:blk:exp:{univ_id}:standard:json", style=STYLE_PRIMARY),
                ),
                (
                    RichButton("CSV Export", callback_data=f"adm:blk:exp:{univ_id}:standard:csv"),
                    RichButton("JSON Template", callback_data=f"adm:blk:tpl:{univ_id}"),
                ),
            ]
            if access.has("characters.view", universe_id=univ_id):
                btns.append(
                    (RichButton("Complete JSON (incl. Ratings)", callback_data=f"adm:blk:exp:{univ_id}:complete:json", style=STYLE_SUCCESS),)
                )
            doc = RichDocument(
                title=f"📤 Export · {univ_id}",
                top_buttons=tuple(btns),
                footer_buttons=((RichButton("« Back", callback_data="adm:blk:home", style=STYLE_PRIMARY),),),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "exp" and len(args) >= 4:
            univ_arg, level, fmt = args[1], args[2], args[3]
            univ_filter = None if univ_arg == "all" else univ_arg
            if not access.has("characters.export", universe_id=univ_filter):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            payload = build_export_payload(coordinator, access, universe_id=univ_filter, level=level)
            if fmt == "csv":
                data = export_csv_bytes(payload)
                fname = f"{univ_arg}_{level}_export.csv"
            else:
                data = json.dumps(payload, indent=2).encode("utf-8")
                fname = f"{univ_arg}_{level}_export.json"
            await _send_doc_bytes(coordinator, chat_id, fname, data, f"📤 {fname} ({payload['count']} characters)")
            coordinator.record_admin_audit(actor_id, "bulk_exported", target_type="universe", target_id=univ_arg, details={"level": level, "fmt": fmt})
            await answer_callback_safe(query, "Export sent.")
            return True

        if sub == "tpl" and len(args) >= 2:
            univ_id = args[1]
            if not (access.has("characters.export", universe_id=univ_id) or access.has("characters.import", universe_id=univ_id)):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            tpl = build_import_template(univ_id)
            await _send_doc_bytes(
                coordinator,
                chat_id,
                f"{univ_id}_import_template.json",
                json.dumps(tpl, indent=2).encode("utf-8"),
                f"📄 Import template for {univ_id}",
            )
            await answer_callback_safe(query, "Template sent.")
            return True

        if sub == "kit" and len(args) >= 2:
            univ_id = args[1]
            if not access.has("characters.export", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            zbytes = build_chatgpt_starter_kit_zip(coordinator, access, univ_id)
            await _send_doc_bytes(
                coordinator,
                chat_id,
                f"{univ_id}_chatgpt_starter_kit.zip",
                zbytes,
                f"🤖 ChatGPT Starter Kit for {univ_id}. Upload all files to ChatGPT with CHATGPT_PROMPT.txt.",
            )
            coordinator.record_admin_audit(actor_id, "starter_kit_exported", target_type="universe", target_id=univ_id)
            await answer_callback_safe(query, "Starter Kit sent.")
            return True

        if sub == "imp" and len(args) >= 2:
            univ_id = args[1]
            if not access.has("characters.import", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            coordinator.set_admin_input_state(actor_id, "bulk_import", univ_id)
            await send_message_safe(
                coordinator.bot,
                chat_id=chat_id,
                text=f"📥 <b>Bulk Import · {esc(univ_id)}</b>\n\nSend a JSON or CSV file to preview changes before saving.",
            )
            await answer_callback_safe(query)
            return True

        if sub == "confirm" and len(args) >= 2:
            imp_id = args[1]
            preview = coordinator.pop_pending_bulk_import(actor_id)
            if preview is None or preview.import_id != imp_id:
                await answer_callback_safe(query, "Import preview expired.", show_alert=True)
                return True
            if not access.has("characters.import", universe_id=preview.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            res = apply_bulk_import(coordinator, access, preview, actor_id)
            doc = RichDocument(
                title="✅ Bulk Import Applied",
                blocks=(
                    RichParagraph(
                        f"Created {res['created']} · Updated {res['updated']}",
                        bold_label="Result",
                    ),
                ),
                footer_buttons=((RichButton("« Back to Bulk", callback_data="adm:blk:home", style=STYLE_PRIMARY),),),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Import saved.")
            return True

        if sub == "hist":
            if not access.has("characters.import"):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            items = coordinator.store.list_bulk_imports(limit=8) if coordinator.store else []
            rows = tuple(
                (i["import_id"], f"{i['universe_id']} · +{i['summary'].get('created', 0)}/~{i['summary'].get('updated', 0)}{' [Undone]' if i['undone'] else ''}")
                for i in items
            )
            btns = tuple(
                (RichButton(f"↩️ Undo {i['import_id']}", callback_data=f"adm:blk:undo:{i['import_id']}", style=STYLE_DANGER),)
                for i in items
                if not i["undone"]
            )
            doc = RichDocument(
                title="📜 Bulk Import History",
                blocks=(
                    RichTable(headers=("Import", "Summary"), rows=rows)
                    if rows
                    else RichParagraph("No bulk imports recorded yet."),
                ),
                top_buttons=btns,
                footer_buttons=((RichButton("« Back to Bulk", callback_data="adm:blk:home", style=STYLE_PRIMARY),),),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "undo" and len(args) >= 2:
            imp_id = args[1]
            try:
                res = undo_bulk_import(coordinator, access, imp_id, actor_id)
            except Exception as exc:
                await answer_callback_safe(query, f"⚠️ {exc}", show_alert=True)
                return True
            await answer_callback_safe(
                query,
                f"Undone: {res['reverted']} reverted, {res['archived']} archived.",
                show_alert=True,
            )
            doc = render_bulk_home(coordinator, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            return True

    if action == "pub":
        sub = args[0] if args else "home"
        if sub == "hist" and len(args) >= 2:
            univ_id = args[1]
            if not access.has("datasets.view", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            vers = coordinator.db.list_published_versions(univ_id)
            rows_list: list[tuple[str, str]] = []
            btns: list[tuple[RichButton, ...]] = []
            for v in vers[:10]:
                ver = v if isinstance(v, str) else str(v.get("dataset_version") or "")
                details = "published" if isinstance(v, str) else f"{v.get('kind', 'prod')} · {v.get('record_count', '-')} chars"
                rows_list.append((ver, details))
                if access.has("datasets.publish", universe_id=univ_id) and len(btns) < 5:
                    btns.append(
                        (RichButton(f"♻️ Restore as New ({ver[:20]})", callback_data=f"adm:pub:rest:{univ_id}:{ver}"),)
                    )
            rows = tuple(rows_list)
            doc = RichDocument(
                title=f"📜 Publication History · {univ_id}",
                blocks=(
                    RichTable(headers=("Version", "Details"), rows=rows)
                    if rows
                    else RichParagraph("No published versions yet."),
                ),
                top_buttons=tuple(btns),
                footer_buttons=((RichButton("« Back to Publication Center", callback_data="adm:dsets", style=STYLE_PRIMARY),),),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "rest" and len(args) >= 3:
            univ_id, old_ver = args[1], args[2]
            if not access.has("datasets.publish", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            old_manifest = coordinator.db.load_manifest(old_ver)
            # Re-approve matching characters and publish a new validated dataset version
            old_ids = {r.character_id for r in old_manifest.records}
            for ch in coordinator.db.list_characters(univ_id):
                if ch.character_id in old_ids and ch.status is not EvaluationStatus.APPROVED:
                    if ch.power is not None and ch.fit is not None:
                        if ch.status is EvaluationStatus.DRAFT:
                            coordinator.db.submit_for_review(ch.character_id)
                        coordinator.db.approve_character(ch.character_id)
            new_ver = generate_dataset_version(univ_id, coordinator.config.dataset_kind)
            try:
                manifest, _report = coordinator.db.publish_dataset(
                    univ_id,
                    dataset_version=new_ver,
                    kind=coordinator.config.dataset_kind,
                    predecessor_version=coordinator.db.get_latest_published_version(
                        univ_id, kind=coordinator.config.dataset_kind
                    ),
                )
            except Exception as exc:
                await answer_callback_safe(query, f"⚠️ {exc}", show_alert=True)
                return True
            coordinator.record_admin_audit(
                actor_id,
                "dataset_restored_as_new",
                target_type="dataset",
                target_id=manifest.dataset_version,
                details={"restored_from": old_ver},
            )
            await answer_callback_safe(query, f"Published {manifest.dataset_version}", show_alert=True)
            doc = render_publication_center(coordinator, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            return True

    return False
