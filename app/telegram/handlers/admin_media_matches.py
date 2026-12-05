"""Stage 4: Bulk Media Manager & Match Management UI handlers."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from aiogram.types import CallbackQuery, Message

from app.database import ImageValidationStatus
from app.telegram.constants import STYLE_DANGER, STYLE_PRIMARY, STYLE_SUCCESS
from app.telegram.media import MediaPipeline, categorize_media_error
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


def _load_media_job(coordinator: ArenaTelegramCoordinator) -> dict[str, Any] | None:
    if coordinator.store is None:
        return None
    raw = coordinator.store.get_setting("media_sync_job", "")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def _save_media_job(coordinator: ArenaTelegramCoordinator, job: dict[str, Any]) -> None:
    if coordinator.store is None:
        return
    coordinator.store.set_setting("media_sync_job", json.dumps(job, separators=(",", ":")))


def render_media_manager_v2(
    coordinator: ArenaTelegramCoordinator, access: EffectiveAccess
) -> RichDocument:
    stats = coordinator.store.get_media_stats() if coordinator.store else {}
    universes = [
        u
        for u in coordinator.db.list_universes(active_only=False)
        if access.can_access_universe(u.universe_id)
    ]
    job = _load_media_job(coordinator)
    job_txt = "No active sync job."
    if job:
        job_txt = (
            f"Universe: {job.get('universe_id')} · Mode: {job.get('mode')} · "
            f"Status: {job.get('status')} · Uploaded: {job.get('uploaded', 0)} · "
            f"Skipped: {job.get('skipped', 0)} · Failed: {job.get('failed', 0)}"
        )

    rows: list[tuple[str, str]] = []
    buttons: list[tuple[RichButton, ...]] = []
    for u in universes:
        chars = coordinator.db.list_characters(u.universe_id)
        verified = sum(1 for c in chars if c.image.status is ImageValidationStatus.VERIFIED)
        ustats = coordinator.store.get_media_stats(u.universe_id) if coordinator.store else {}
        failed_cnt = int(ustats.get("failed", 0))
        rows.append((u.name, f"{len(chars)} chars · {verified} verified · {failed_cnt} failed"))
        if access.has("media.sync", universe_id=u.universe_id) or access.has("media.edit", universe_id=u.universe_id):
            buttons.append(
                (
                    RichButton(f"🔄 Sync {u.name}", callback_data=f"adm:med2:sync:{u.universe_id}", style=STYLE_PRIMARY),
                    RichButton(
                        f"⚠️ View Failures ({failed_cnt})",
                        callback_data=f"adm:med2:fail:{u.universe_id}:0",
                        style=STYLE_DANGER if failed_cnt else None,
                    ),
                )
            )
            buttons.append(
                (
                    RichButton(f"🎨 Manage {u.name}", callback_data=f"adm:med2:mgr:{u.universe_id}:0"),
                    RichButton(f"🧹 Clean {u.name}", callback_data=f"adm:med2:cleanprev:{u.universe_id}"),
                )
            )

    if job and job.get("status") in {"running", "cancelled"} and access.has("media.sync"):
        ctrl: list[RichButton] = []
        if job.get("status") == "running":
            ctrl.append(RichButton("⏹ Cancel Sync", callback_data="adm:med2:cancel", style=STYLE_DANGER))
        else:
            ctrl.append(RichButton("▶️ Resume Sync", callback_data="adm:med2:resume", style=STYLE_SUCCESS))
        buttons.append(tuple(ctrl))

    bottom_row: list[RichButton] = [RichButton("📊 Media Stats", callback_data="adm:mstat")]
    if access.is_owner:
        bottom_row.append(RichButton("🛠️ Channel Maintenance", callback_data="adm:med2:maint"))
    buttons.append(tuple(bottom_row))

    return RichDocument(
        title="🖼️ Bulk Media Manager",
        subtitle="Universe sync skips cached artwork and preserves existing assets.",
        blocks=(
            RichParagraph(
                f"Uploaded {stats.get('uploaded', 0)} · Pending {stats.get('pending', 0)} · Failed {stats.get('failed', 0)}",
                bold_label="Cache",
            ),
            RichParagraph(job_txt, bold_label="Sync Job"),
            RichTable(headers=("Universe", "Artwork"), rows=tuple(rows)) if rows else RichParagraph("No universes."),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def render_media_failures_doc(
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    *,
    universe_id: str | None = None,
    page: int = 0,
    page_size: int = 5,
) -> RichDocument:
    """Render paginated media failure diagnostics grouped by category with per-character retry buttons."""
    uid_scope = universe_id if universe_id and universe_id != "all" else None
    raw_rows = (
        coordinator.store.list_failed_media_assets(universe_id=uid_scope, limit=1000)
        if coordinator.store and hasattr(coordinator.store, "list_failed_media_assets")
        else []
    )
    rows = [r for r in raw_rows if access.can_access_universe(str(r.get("universe_id", "")))]
    scope_label = uid_scope or "all"

    if not rows:
        return RichDocument(
            title="⚠️ Media Failure Diagnostics",
            subtitle=f"Scope: {scope_label} · 0 failed uploads",
            blocks=(RichParagraph("✅ No failed media uploads recorded for this scope."),),
            footer_buttons=((RichButton("« Back to Media", callback_data="adm:media", style=STYLE_PRIMARY),),),
        )

    cat_counts: dict[str, int] = {}
    enriched: list[dict[str, str]] = []
    for r in rows:
        cid = str(r.get("character_id", ""))
        err = str(r.get("last_error") or "Unknown error")
        cat, action = categorize_media_error(err)
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        name = cid
        try:
            entry = coordinator.db.get_character_entry(cid)
            if entry is not None:
                name = entry.name
        except Exception:
            pass
        enriched.append(
            {
                "character_id": cid,
                "name": name,
                "universe_id": str(r.get("universe_id", "")),
                "last_error": err,
                "category": cat,
                "action": action,
            }
        )

    total = len(enriched)
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = max(0, min(int(page), total_pages - 1))
    start = safe_page * page_size
    chunk = enriched[start : start + page_size]

    cat_rows = tuple(
        (cat, str(cnt))
        for cat, cnt in sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    )
    detail_lines: list[str] = []
    retry_buttons: list[tuple[RichButton, ...]] = []
    cur_row: list[RichButton] = []
    for item in chunk:
        detail_lines.append(
            f"• {item['name']} ({item['character_id']})\n"
            f"  Category: {item['category']}\n"
            f"  Error: {item['last_error']}\n"
            f"  Action: {item['action']}"
        )
        if access.has("media.edit", universe_id=item["universe_id"]) or access.has(
            "media.sync", universe_id=item["universe_id"]
        ):
            retry_buttons.append(
                (
                    RichButton(
                        f"♻️ Retry {item['name'][:12]}",
                        callback_data=f"adm:med2:retry1:{item['character_id']}:{scope_label}:{safe_page}",
                        style=STYLE_PRIMARY,
                    ),
                    RichButton(
                        f"🔧 Inspect {item['name'][:10]}",
                        callback_data=f"adm:med2:faildet:{item['character_id']}",
                    ),
                )
            )

    if access.has("media.edit") or access.has("media.sync"):
        retry_buttons.append(
            (
                RichButton("♻️ Retry Recoverable", callback_data=f"adm:med2:retryrec:{scope_label}", style=STYLE_SUCCESS),
                RichButton("🔑 Fix Checksums", callback_data=f"adm:med2:fixcsum:{scope_label}", style=STYLE_PRIMARY),
            )
        )

    nav_row: list[RichButton] = []
    if safe_page > 0:
        nav_row.append(
            RichButton("« Prev", callback_data=f"adm:med2:fail:{scope_label}:{safe_page - 1}", style=STYLE_PRIMARY)
        )
    if safe_page + 1 < total_pages:
        nav_row.append(
            RichButton("Next »", callback_data=f"adm:med2:fail:{scope_label}:{safe_page + 1}", style=STYLE_PRIMARY)
        )
    if nav_row:
        retry_buttons.append(tuple(nav_row))

    return RichDocument(
        title="⚠️ Media Failure Diagnostics",
        subtitle=f"Scope: {scope_label} · {total} failed · Page {safe_page + 1}/{total_pages}",
        blocks=(
            RichTable(headers=("Category", "Count"), rows=cat_rows),
            RichParagraph("\n\n".join(detail_lines), bold_label="Failed Characters"),
        ),
        top_buttons=tuple(retry_buttons),
        footer_buttons=((RichButton("« Back to Media", callback_data="adm:media", style=STYLE_PRIMARY),),),
    )


def render_match_browser_v2(
    coordinator: ArenaTelegramCoordinator,
    admin_id: str,
    access: EffectiveAccess,
    *,
    tab: str = "active",
    page: int = 0,
) -> RichDocument:
    flt = coordinator._char_browser_filters.get(f"m2:{admin_id}", {"univ": "all", "mode": "all", "q": ""})
    u_flt = flt.get("univ", "all")
    m_flt = flt.get("mode", "all")
    q_flt = flt.get("q", "").strip().lower()

    items: list[dict[str, Any]] = []
    if tab == "active":
        for m in coordinator.manager._matches.values():
            if not access.can_access_universe(m.universe_id):
                continue
            if u_flt != "all" and m.universe_id != u_flt:
                continue
            if m_flt != "all" and m.game_mode != m_flt:
                continue
            if q_flt and q_flt not in m.match_id.lower() and not any(q_flt in p.lower() for p in m.players):
                continue
            items.append(
                {
                    "match_id": m.match_id,
                    "universe_id": m.universe_id,
                    "game_mode": m.game_mode,
                    "status": m.status.value,
                    "players": m.players,
                    "gen": m.generation,
                }
            )
    else:
        hist = coordinator.store.list_match_history(limit=100, offset=0) if coordinator.store else []
        for h in hist:
            if not access.can_access_universe(h.universe_id):
                continue
            if u_flt != "all" and h.universe_id != u_flt:
                continue
            if m_flt != "all" and h.game_mode != m_flt:
                continue
            if q_flt and q_flt not in h.match_id.lower() and q_flt not in h.player_1_id.lower() and q_flt not in h.player_2_id.lower():
                continue
            items.append(
                {
                    "match_id": h.match_id,
                    "universe_id": h.universe_id,
                    "game_mode": h.game_mode,
                    "status": h.outcome_reason.value,
                    "players": (h.player_1_id, h.player_2_id),
                    "gen": 0,
                }
            )

    per_page = 6
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    safe_page = max(0, min(page, total_pages - 1))
    chunk = items[safe_page * per_page : (safe_page + 1) * per_page]

    rows = tuple(
        (f"#{it['match_id'][:12]}", f"{it['universe_id']} · {it['game_mode']} · {it['status']}")
        for it in chunk
    )
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton(
                "Active" + (" ✅" if tab == "active" else ""),
                callback_data="adm:m2:tab:active:0",
                style=STYLE_SUCCESS if tab == "active" else None,
            ),
            RichButton(
                "History" + (" ✅" if tab == "history" else ""),
                callback_data="adm:m2:tab:history:0",
                style=STYLE_SUCCESS if tab == "history" else None,
            ),
            RichButton("🔍 Search", callback_data="adm:m2:search", style=STYLE_PRIMARY),
        ),
        (
            RichButton(f"Mode: {m_flt}", callback_data=f"adm:m2:flt:mode:{tab}"),
            RichButton(f"Univ: {u_flt}", callback_data=f"adm:m2:flt:univ:{tab}"),
        ),
    ]
    for it in chunk:
        buttons.append(
            (RichButton(f"🔎 #{it['match_id'][:14]} ({it['universe_id']})", callback_data=f"adm:m2:view:{it['match_id']}"),)
        )
    nav: list[RichButton] = []
    if safe_page > 0:
        nav.append(RichButton("« Prev", callback_data=f"adm:m2:tab:{tab}:{safe_page - 1}"))
    if safe_page + 1 < total_pages:
        nav.append(RichButton("Next »", callback_data=f"adm:m2:tab:{tab}:{safe_page + 1}"))
    if nav:
        buttons.append(tuple(nav))

    return RichDocument(
        title=f"🎮 Match Management ({'Active' if tab == 'active' else 'History'})",
        subtitle=f"{len(items)} match(es) · Page {safe_page + 1}/{total_pages}",
        blocks=(
            RichTable(headers=("Match", "Details"), rows=rows)
            if rows
            else RichParagraph("No matches match the current filters."),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


def _render_match_inspection(
    coordinator: ArenaTelegramCoordinator, match_id: str, access: EffectiveAccess
) -> RichDocument | None:
    m = coordinator.manager.get_match(match_id)
    if m is not None:
        if not access.can_access_universe(m.universe_id):
            return None
        rem = max(0, int(m.turn_deadline_at - datetime.now(timezone.utc).timestamp()))
        rows = (
            ("Match ID", m.match_id),
            ("Universe / Mode", f"{m.universe_id} · {m.game_mode}"),
            ("Dataset", m.dataset_version),
            ("Players", f"{m.players[0]} vs {m.players[1]}"),
            ("Status / Gen", f"{m.status.value} · gen={m.generation}"),
            ("Turn / Deadline", f"Draft rev {m.draft_snapshot.revision} · ~{rem}s"),
        )
        btns: list[tuple[RichButton, ...]] = []
        if access.has("matches.terminate", universe_id=m.universe_id):
            btns.append(
                (
                    RichButton("🔄 Recover UI", callback_data=f"adm:m2:recover:{m.match_id}", style=STYLE_PRIMARY),
                    RichButton("🛑 Terminate", callback_data=f"adm:mterm:{m.match_id}", style=STYLE_DANGER),
                )
            )
        return RichDocument(
            title=f"🔎 Match #{m.match_id}",
            blocks=(RichTable(headers=("Field", "Value"), rows=rows),),
            top_buttons=tuple(btns),
            footer_buttons=((RichButton("« Back to Matches", callback_data="adm:matches", style=STYLE_PRIMARY),),),
        )

    # Check historical match
    if coordinator.store:
        for h in coordinator.store.list_match_history(limit=200, offset=0):
            if h.match_id == match_id and access.can_access_universe(h.universe_id):
                rows = (
                    ("Match ID", h.match_id),
                    ("Universe / Mode", f"{h.universe_id} · {h.game_mode}"),
                    ("Dataset", h.dataset_version),
                    ("Players", f"{h.player_1_id} vs {h.player_2_id}"),
                    ("Outcome", f"{h.outcome_reason.value} · Winner: {h.winner_id or 'None'}"),
                )
                return RichDocument(
                    title=f"📜 Historical Match #{h.match_id}",
                    blocks=(RichTable(headers=("Field", "Value"), rows=rows),),
                    footer_buttons=((RichButton("« Back to History", callback_data="adm:m2:tab:history:0", style=STYLE_PRIMARY),),),
                )
    return None


async def _run_universe_media_sync(
    coordinator: ArenaTelegramCoordinator,
    *,
    universe_id: str,
    mode: str,
    actor_id: str,
) -> dict[str, Any]:
    import os
    import uuid

    _boot_id = globals().setdefault("_MEDIA_BOOT_ID", uuid.uuid4().hex[:8])
    job = _load_media_job(coordinator) or {}
    cur_pid = os.getpid()
    if job.get("status") == "running" and job.get("pid") == cur_pid and job.get("boot_id") == _boot_id:
        return {
            "status": "already_running",
            "universe_id": job.get("universe_id"),
            "owner_id": job.get("owner_id"),
            "uploaded": int(job.get("uploaded", 0)),
            "skipped": int(job.get("skipped", 0)),
            "failed": int(job.get("failed", 0)),
        }
    if (
        job.get("universe_id") == universe_id
        and job.get("mode") == mode
        and job.get("status") in {"cancelled", "running"}
    ):
        processed = set(job.get("processed_ids", []))
        uploaded = int(job.get("uploaded", 0))
        skipped = int(job.get("skipped", 0))
        failed = int(job.get("failed", 0))
        error_counts: dict[str, int] = dict(job.get("error_counts") or {})
    else:
        processed = set()
        uploaded = 0
        skipped = 0
        failed = 0
        error_counts = {}

    job = {
        "job_id": f"media_{universe_id}_{mode}",
        "owner_id": actor_id,
        "pid": cur_pid,
        "boot_id": _boot_id,
        "universe_id": universe_id,
        "mode": mode,
        "status": "running",
        "processed_ids": list(processed),
        "uploaded": uploaded,
        "skipped": skipped,
        "failed": failed,
        "error_counts": error_counts,
    }
    _save_media_job(coordinator, job)

    chars = coordinator.db.list_characters(universe_id)
    archived_ids = (
        set(coordinator.store.list_archived_character_ids())
        if coordinator.store is not None and hasattr(coordinator.store, "list_archived_character_ids")
        else set()
    )
    pipeline = MediaPipeline(coordinator.store) if coordinator.store else None
    for ch in chars:
        cur_job = _load_media_job(coordinator)
        if cur_job and cur_job.get("status") == "cancelled":
            break
        if ch.character_id in archived_ids:
            continue
        if ch.character_id in processed:
            continue
        asset = coordinator.store.get_media_asset_by_character(ch.character_id) if coordinator.store else None
        raw_ref = ch.image.url_or_ref.strip()
        is_valid_cached = bool(
            asset
            and asset.get("upload_status") == "uploaded"
            and str(asset.get("telegram_file_id") or "").strip()
            and (
                not coordinator.config.media_channel_id
                or asset.get("channel_message_id") is not None
            )
            and (
                not raw_ref
                or str(asset.get("source_url") or "").strip() == raw_ref
                or not (ch.image.checksum or "").strip()
            )
        )
        if mode == "sync" and is_valid_cached:
            skipped += 1
        elif mode == "retry" and (not asset or asset.get("upload_status") != "failed"):
            skipped += 1
        elif not ch.image.url_or_ref.strip():
            skipped += 1
        elif pipeline and coordinator.config.media_channel_id:
            fid, err_reason = await pipeline.upload_character_media_detailed(
                coordinator.bot,
                ch,
                channel_id=coordinator.config.media_channel_id,
                bot_username=coordinator.config.bot_username,
                force=(mode == "retry"),
            )
            if fid:
                uploaded += 1
            else:
                failed += 1
                cat, _ = categorize_media_error(err_reason or "")
                error_counts[cat] = error_counts.get(cat, 0) + 1
        else:
            skipped += 1
        processed.add(ch.character_id)
        job.update(
            {
                "processed_ids": list(processed),
                "uploaded": uploaded,
                "skipped": skipped,
                "failed": failed,
                "error_counts": error_counts,
            }
        )
        _save_media_job(coordinator, job)

    final_job = _load_media_job(coordinator) or job
    if final_job.get("status") != "cancelled":
        final_job["status"] = "completed"
        _save_media_job(coordinator, final_job)
    coordinator.record_admin_audit(
        actor_id,
        f"media_{mode}",
        target_type="universe",
        target_id=universe_id,
        details={"uploaded": uploaded, "skipped": skipped, "failed": failed},
    )
    return final_job


def render_manage_artwork_list(
    coordinator: ArenaTelegramCoordinator,
    admin_id: str,
    access: EffectiveAccess,
    *,
    universe_id: str,
    page: int = 0,
    page_size: int = 6,
) -> RichDocument:
    """Searchable, paginated Artwork Manager listing per universe."""
    from app.telegram.media_maintenance import classify_character_artwork_status

    flt = coordinator._char_browser_filters.get(f"art:{admin_id}:{universe_id}", {"q": ""})
    query_str = str(flt.get("q") or "").strip().lower()
    chars = coordinator.db.list_characters(universe_id)
    if query_str:
        chars = [
            c
            for c in chars
            if query_str in c.name.lower()
            or query_str in c.character_id.lower()
            or any(query_str in a.lower() for a in c.aliases)
        ]

    total = len(chars)
    total_pages = max(1, (total + page_size - 1) // page_size)
    safe_page = max(0, min(int(page), total_pages - 1))
    chunk = chars[safe_page * page_size : (safe_page + 1) * page_size]

    lines: list[str] = []
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("🔍 Search", callback_data=f"adm:med2:search:{universe_id}", style=STYLE_PRIMARY),
            RichButton("🔄 Clear Search" if query_str else "📊 Audit", callback_data=f"adm:med2:clearsearch:{universe_id}" if query_str else f"adm:med2:audit:{universe_id}"),
        )
    ]
    row: list[RichButton] = []
    badges = {"Ready": "✅", "Missing": "⚠️", "Failed": "❌", "Processing": "⏳"}
    for c in chunk:
        asset = coordinator.store.get_media_asset_by_character(c.character_id) if coordinator.store else None
        st = classify_character_artwork_status(c, asset)
        lines.append(f"{badges.get(st, '•')} {c.name} — {st}")
        row.append(RichButton(f"{badges.get(st, '•')} {c.name[:16]}", callback_data=f"adm:med2:art:{c.character_id}"))
        if len(row) == 2:
            buttons.append(tuple(row))
            row = []
    if row:
        buttons.append(tuple(row))

    nav: list[RichButton] = []
    if safe_page > 0:
        nav.append(RichButton("« Prev", callback_data=f"adm:med2:mgr:{universe_id}:{safe_page - 1}", style=STYLE_PRIMARY))
    if safe_page + 1 < total_pages:
        nav.append(RichButton("Next »", callback_data=f"adm:med2:mgr:{universe_id}:{safe_page + 1}", style=STYLE_PRIMARY))
    if nav:
        buttons.append(tuple(nav))

    return RichDocument(
        title=f"🎨 Manage Artwork · {universe_id}",
        subtitle=f"{total} character(s) · Page {safe_page + 1}/{total_pages}" + (f" · Filter: {query_str}" if query_str else ""),
        blocks=(RichParagraph("\n".join(lines) if lines else "No matching characters."),),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Media", callback_data="adm:media", style=STYLE_PRIMARY),),),
    )


def render_artwork_detail_doc(
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    character_id: str,
) -> RichDocument:
    """Individual artwork management screen with status, source, permissions, and actions."""
    from app.telegram.media_maintenance import classify_character_artwork_status

    ch = coordinator.db.get_character_entry(character_id)
    asset = coordinator.store.get_media_asset_by_character(character_id) if coordinator.store else None
    st = classify_character_artwork_status(ch, asset)
    art = dict(ch.artwork)
    rows = (
        ("Character", f"{ch.name} ({ch.character_id})"),
        ("Status", st),
        ("Validation", ch.image.status.value),
        ("Cached File ID", "Yes" if (asset and asset.get("telegram_file_id")) else "No"),
        ("Channel Post", str(asset.get("channel_message_id") or "—") if asset else "—"),
    )
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("👁️ Preview", callback_data=f"adm:mprev:{ch.character_id}"),
            RichButton("🔁 Replace", callback_data=f"adm:mrep:{ch.character_id}", style=STYLE_PRIMARY),
        ),
        (
            RichButton("🔄 Refresh", callback_data=f"adm:med2:refresh1:{ch.character_id}"),
            RichButton("👤 Profile", callback_data=f"adm:chview:{ch.character_id}"),
        ),
    ]
    if access.is_owner:
        buttons.append(
            (
                RichButton(
                    "✅ Usage Auth Recorded" if art.get("usage_rights_cleared") else "🏷️ Record Usage Auth",
                    callback_data=f"adm:med2:usage:{ch.character_id}",
                ),
            )
        )
    art_revs = (
        coordinator.store.list_character_revisions(character_id, revision_kind="artwork", limit=1)
        if coordinator.store
        else []
    )
    extra_row: list[RichButton] = []
    if art_revs:
        extra_row.append(
            RichButton("↩️ Restore Previous", callback_data=f"adm:ch2:rev:{art_revs[0]['revision_id']}")
        )
    raw_ref = ch.image.url_or_ref.strip()
    if raw_ref.startswith(("http://", "https://")):
        extra_row.append(RichButton("🔗 Open Source", url=raw_ref))
    if extra_row:
        buttons.append(tuple(extra_row))

    source_details = (
        f"Source URL/Ref: {raw_ref or 'None'}\n"
        f"Source Ref: {ch.image.source_ref or '—'}\n"
        f"Usage Rights: {'Authorized by owner' if art.get('usage_rights_cleared') else 'Unreviewed'}"
    )
    return RichDocument(
        title=f"🖼️ {ch.name}",
        subtitle=f"{ch.universe_id} · Artwork Status: {st}",
        blocks=(
            RichTable(headers=("Field", "Value"), rows=rows),
            RichExpandableQuote(source_details, label="Source & Usage Details"),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=(
            (RichButton("« Back to Artwork List", callback_data=f"adm:med2:mgr:{ch.universe_id}:0", style=STYLE_PRIMARY),),
        ),
    )


def render_failed_artwork_detail_doc(
    coordinator: ArenaTelegramCoordinator,
    character_id: str,
    *,
    scope_label: str = "all",
    page: int = 0,
) -> RichDocument:
    """Actionable failed-artwork inspection screen with retry, replace, reverify, and open source."""
    ch = coordinator.db.get_character_entry(character_id)
    asset = coordinator.store.get_media_asset_by_character(character_id) if coordinator.store else None
    err = str((asset or {}).get("last_error") or "Unknown error")
    cat, action_hint = categorize_media_error(err)
    raw_ref = ch.image.url_or_ref.strip()

    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("♻️ Retry Upload", callback_data=f"adm:med2:retry1:{ch.character_id}:{scope_label}:{page}", style=STYLE_PRIMARY),
            RichButton("✅ Use Current Source", callback_data=f"adm:med2:usecur:{ch.character_id}", style=STYLE_SUCCESS),
        ),
        (
            RichButton("🔁 Replace Artwork", callback_data=f"adm:mrep:{ch.character_id}"),
            RichButton("🔎 Reverify Artwork", callback_data=f"adm:med2:reverify:{ch.character_id}"),
        ),
        (
            RichButton("👁️ Preview", callback_data=f"adm:mprev:{ch.character_id}"),
        ),
    ]
    if raw_ref.startswith(("http://", "https://")):
        buttons.append((RichButton("🔗 Open Source", url=raw_ref),))

    return RichDocument(
        title=f"⚠️ Failed Artwork · {ch.name}",
        subtitle=f"{ch.character_id} · {cat}",
        blocks=(
            RichTable(
                headers=("Field", "Value"),
                rows=(
                    ("Category", cat),
                    ("Error", err[:180]),
                    ("Recommended", action_hint),
                    ("Source", raw_ref[:120] or "None"),
                ),
            ),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=(
            (RichButton("« Back to Failures", callback_data=f"adm:med2:fail:{scope_label}:{page}", style=STYLE_PRIMARY),),
        ),
    )


def render_media_maintenance_doc(
    coordinator: ArenaTelegramCoordinator,
) -> RichDocument:
    """Owner-only Media Channel Maintenance screen."""
    from app.telegram.media_maintenance import audit_media_consistency, get_channel_rebuild_state

    audit = audit_media_consistency(coordinator)
    rb = get_channel_rebuild_state(coordinator)
    rb_txt = "No rebuild in progress."
    if rb:
        rb_txt = (
            f"Target: {rb.get('target_channel_id')} · Status: {rb.get('status')} · "
            f"Uploaded: {rb.get('uploaded', 0)} · Failed: {rb.get('failed', 0)}"
        )

    rows = (
        ("Characters", str(audit["total_characters"])),
        ("Ready / Missing / Failed", f"{audit['Ready']} / {audit['Missing']} / {audit['Failed']}"),
        ("Outdated", str(audit["Outdated"])),
        ("Tracked Active Posts", str(audit["tracked_active_posts"])),
        ("Duplicate Active / Pending Del", f"{audit['duplicate_post_count']} / {audit['pending_deletions']}"),
        ("Inconsistent Cache", str(len(audit["inconsistent_cache"]))),
    )
    buttons: list[tuple[RichButton, ...]] = [
        (
            RichButton("🔍 Audit Consistency", callback_data="adm:med2:audit:all", style=STYLE_PRIMARY),
            RichButton("🔧 Repair Cache", callback_data="adm:med2:repair"),
        ),
        (
            RichButton("👀 Preview Cleanup", callback_data="adm:med2:cleanprev:all"),
            RichButton("🧹 Clean Duplicates", callback_data="adm:med2:cleanconf:all", style=STYLE_DANGER),
        ),
        (
            RichButton("🏗️ Rebuild Channel", callback_data="adm:med2:rebuild"),
            RichButton("↩️ Rollback Rebuild", callback_data="adm:med2:rbback"),
        ),
    ]
    if rb and rb.get("status") == "running":
        buttons.append((RichButton("⏹ Cancel Rebuild", callback_data="adm:med2:rbcancel", style=STYLE_DANGER),))
    elif rb and rb.get("status") == "cancelled":
        buttons.append((RichButton("▶️ Resume Rebuild", callback_data="adm:med2:rbresume", style=STYLE_SUCCESS),))

    return RichDocument(
        title="🛠️ Media Channel Maintenance",
        subtitle="Audit, duplicate cleanup, cache repair, and safe fresh-channel rebuild",
        blocks=(
            RichTable(headers=("Metric", "Value"), rows=rows),
            RichParagraph(rb_txt, bold_label="Channel Rebuild"),
            RichParagraph(
                "Note: Telegram Bot API does not allow bots to enumerate historical channel messages not recorded by the bot. "
                "Duplicate cleanup deletes tracked bot-managed posts; use Rebuild Channel for a clean new channel.",
            ),
        ),
        top_buttons=tuple(buttons),
        footer_buttons=((RichButton("« Back to Media", callback_data="adm:media", style=STYLE_PRIMARY),),),
    )


async def handle_media_match_input(
    message: Message,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    mode: str,
    target_id: str,
) -> bool:
    if mode not in {"m2_search", "med2_search", "med2_rebuild"}:
        return False
    uid = str(message.from_user.id)
    if mode == "med2_search":
        univ_id = target_id
        if not access.has("media.view", universe_id=univ_id):
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
            return True
        flt = coordinator._char_browser_filters.setdefault(f"art:{uid}:{univ_id}", {"q": ""})
        flt["q"] = (message.text or "").strip()
        coordinator.clear_admin_input_state(uid)
        doc = render_manage_artwork_list(coordinator, uid, access, universe_id=univ_id, page=0)
        await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
        return True
    if mode == "med2_rebuild":
        from app.telegram.media_maintenance import start_channel_rebuild

        if not access.is_owner:
            coordinator.clear_admin_input_state(uid)
            await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Owner-only action.")
            return True
        target_ch = (message.text or "").strip()
        coordinator.clear_admin_input_state(uid)
        _ok, msg = await start_channel_rebuild(coordinator, target_channel_id=target_ch, actor_id=uid)
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text=msg)
        return True
    if not access.has("matches.view"):
        coordinator.clear_admin_input_state(uid)
        await send_message_safe(coordinator.bot, chat_id=message.chat.id, text="⛔ Permission denied.")
        return True
    flt = coordinator._char_browser_filters.setdefault(f"m2:{uid}", {"univ": "all", "mode": "all", "q": ""})
    flt["q"] = (message.text or "").strip()
    coordinator.clear_admin_input_state(uid)
    doc = render_match_browser_v2(coordinator, uid, access, tab="active", page=0)
    await send_rich_message_safe(coordinator.bot, chat_id=message.chat.id, document=doc)
    return True


async def handle_media_match_callback(
    query: CallbackQuery,
    coordinator: ArenaTelegramCoordinator,
    access: EffectiveAccess,
    action: str,
    args: list[str],
) -> bool:
    if action not in {"med2", "m2"}:
        return False

    assert query.message is not None and query.from_user is not None
    actor_id = str(query.from_user.id)
    chat_id = str(query.message.chat.id)
    msg_id = query.message.message_id

    if action == "med2":
        sub = args[0] if args else "home"
        if sub == "cancel":
            if not access.has("media.sync"):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            job = _load_media_job(coordinator)
            if job:
                job["status"] = "cancelled"
                cur_before_save = _load_media_job(coordinator)
            if cur_before_save and cur_before_save.get("status") == "cancelled":
                return
            _save_media_job(coordinator, job)
            doc = render_media_manager_v2(coordinator, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Sync cancelled.")
            return True

        if sub == "resume":
            job = _load_media_job(coordinator)
            if not job:
                await answer_callback_safe(query, "No job to resume.", show_alert=True)
                return True
            univ_id = str(job.get("universe_id", ""))
            if not access.has("media.sync", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            await _run_universe_media_sync(
                coordinator, universe_id=univ_id, mode=str(job.get("mode", "sync")), actor_id=actor_id
            )
            doc = render_media_manager_v2(coordinator, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Sync resumed & completed.")
            return True

        if sub in {"sync", "retry"} and len(args) >= 2:
            univ_id = args[1]
            req = "media.sync" if sub == "sync" else "media.edit"
            if not access.has(req, universe_id=univ_id):
                await answer_callback_safe(query, f"⛔ Permission denied ({req}).", show_alert=True)
                return True
            res = await _run_universe_media_sync(
                coordinator, universe_id=univ_id, mode=sub, actor_id=actor_id
            )
            doc = render_media_manager_v2(coordinator, access)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(
                query, f"{sub.title()}: {res['uploaded']} uploaded, {res['skipped']} skipped."
            )
            return True

        if sub == "fail" and len(args) >= 2:
            univ_arg = args[1]
            page = int(args[2]) if len(args) >= 3 and args[2].isdigit() else 0
            uid_scope = None if univ_arg == "all" else univ_arg
            if uid_scope is not None and not access.has("media.view", universe_id=uid_scope):
                await answer_callback_safe(query, "⛔ Permission denied (media.view).", show_alert=True)
                return True
            if uid_scope is None and not access.has("media.view"):
                await answer_callback_safe(query, "⛔ Permission denied (media.view).", show_alert=True)
                return True
            doc = render_media_failures_doc(coordinator, access, universe_id=uid_scope, page=page)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "retry1" and len(args) >= 4:
            page = int(args[-1]) if args[-1].isdigit() else 0
            univ_arg = args[-2]
            cid = ":".join(args[1:-2])
            try:
                entry = coordinator.db.get_character_entry(cid)
            except Exception:
                await answer_callback_safe(query, "❌ Character not found.", show_alert=True)
                return True
            if not (access.has("media.edit", universe_id=entry.universe_id) or access.has("media.sync", universe_id=entry.universe_id)):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            if not coordinator.config.media_channel_id:
                await answer_callback_safe(query, "⚠️ MEDIA_CHANNEL_ID is not configured.", show_alert=True)
                return True
            pipeline = MediaPipeline(coordinator.store) if coordinator.store else None
            if pipeline is None:
                await answer_callback_safe(query, "⚠️ Persistent store unavailable.", show_alert=True)
                return True
            fid, err_reason = await pipeline.upload_character_media_detailed(
                coordinator.bot,
                entry,
                channel_id=coordinator.config.media_channel_id,
                bot_username=coordinator.config.bot_username,
                force=True,
                entry_loader=coordinator.db.get_character_entry,
            )
            uid_scope = None if univ_arg == "all" else univ_arg
            doc = render_media_failures_doc(coordinator, access, universe_id=uid_scope, page=page)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            if fid:
                await answer_callback_safe(query, f"✅ Retried {entry.name}: uploaded.")
            else:
                await answer_callback_safe(query, f"❌ {entry.name}: {(err_reason or 'failed')[:120]}", show_alert=True)
            return True

        if sub == "mgr" and len(args) >= 2:
            univ_id = args[1]
            page = int(args[2]) if len(args) >= 3 and args[2].isdigit() else 0
            if not access.has("media.view", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            doc = render_manage_artwork_list(coordinator, actor_id, access, universe_id=univ_id, page=page)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "search" and len(args) >= 2:
            univ_id = args[1]
            coordinator.set_admin_input_state(actor_id, "med2_search", univ_id)
            await send_message_safe(coordinator.bot, chat_id=chat_id, text=f"Send character name or ID to search in <b>{esc(univ_id)}</b>:")
            await answer_callback_safe(query)
            return True

        if sub == "clearsearch" and len(args) >= 2:
            univ_id = args[1]
            if not access.has("media.view", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            coordinator._char_browser_filters.pop(f"art:{actor_id}:{univ_id}", None)
            doc = render_manage_artwork_list(coordinator, actor_id, access, universe_id=univ_id, page=0)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "art" and len(args) >= 2:
            cid = ":".join(args[1:])
            entry = coordinator.db.get_character_entry(cid)
            if not access.has("media.view", universe_id=entry.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            doc = render_artwork_detail_doc(coordinator, access, cid)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "refresh1" and len(args) >= 2:
            cid = ":".join(args[1:])
            entry = coordinator.db.get_character_entry(cid)
            if not access.has("media.edit", universe_id=entry.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            if not coordinator.config.media_channel_id:
                await answer_callback_safe(query, "⚠️ MEDIA_CHANNEL_ID is not configured.", show_alert=True)
                return True
            pipeline = MediaPipeline(coordinator.store) if coordinator.store else None
            if pipeline is None:
                await answer_callback_safe(query, "⚠️ Persistent store unavailable.", show_alert=True)
                return True
            fid, err_reason = await pipeline.upload_character_media_detailed(
                coordinator.bot,
                entry,
                channel_id=coordinator.config.media_channel_id,
                bot_username=coordinator.config.bot_username,
                force=True,
                entry_loader=coordinator.db.get_character_entry,
            )
            doc = render_artwork_detail_doc(coordinator, access, cid)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "✅ Refreshed." if fid else f"❌ {err_reason}", show_alert=not bool(fid))
            return True

        if sub == "faildet" and len(args) >= 2:
            cid = ":".join(args[1:])
            entry = coordinator.db.get_character_entry(cid)
            if not access.has("media.view", universe_id=entry.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            doc = render_failed_artwork_detail_doc(coordinator, cid)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "retryrec" and len(args) >= 2:
            from app.telegram.media_maintenance import retry_recoverable_failures

            univ_arg = args[1]
            uid_scope = None if univ_arg == "all" else univ_arg
            if not access.has("media.edit", universe_id=uid_scope):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            res = await retry_recoverable_failures(coordinator, universe_id=uid_scope, actor_id=actor_id)
            doc = render_media_failures_doc(coordinator, access, universe_id=uid_scope, page=0)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(
                query,
                f"Retried {res['retried']}: {res['succeeded']} fixed, {res['still_failed']} failed, {res['skipped_permanent']} permanent skipped.",
                show_alert=True,
            )
            return True

        if sub == "reverify" and len(args) >= 2:
            from app.telegram.media_maintenance import reverify_character_artwork

            cid = ":".join(args[1:])
            entry = coordinator.db.get_character_entry(cid)
            if not access.has("media.edit", universe_id=entry.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            ok, msg = await reverify_character_artwork(coordinator, cid, actor_id=actor_id)
            await send_message_safe(coordinator.bot, chat_id=chat_id, text=msg)
            await answer_callback_safe(query, "Reverified." if ok else "Mismatch / failed.")
            return True

        if sub == "usecur" and len(args) >= 2:
            from aiogram.types import BufferedInputFile, InlineKeyboardMarkup
            from app.telegram.media_maintenance import preview_use_current_source
            from app.telegram.safe_api import make_inline_button, send_photo_or_text_safe

            cid = ":".join(args[1:])
            entry = coordinator.db.get_character_entry(cid)
            if not access.has("media.edit", universe_id=entry.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            prev = await preview_use_current_source(coordinator, cid)
            if not prev.get("ok"):
                await answer_callback_safe(query, f"❌ {prev.get('error')}", show_alert=True)
                return True
            sha = str(prev["raw_sha256"])
            photo_file = BufferedInputFile(prev["jpg_bytes"], filename=f"{cid}.jpg")
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        make_inline_button("✅ Confirm & Update Checksum", callback_data=f"adm:med2:usecurc:{cid}", style=STYLE_SUCCESS),
                        make_inline_button("✖ Cancel", callback_data=f"adm:med2:faildet:{cid}"),
                    ]
                ]
            )
            await send_photo_or_text_safe(
                coordinator.bot,
                chat_id=chat_id,
                photo=photo_file,
                caption=(
                    f"🔎 <b>Preview Current Source · {esc(entry.name)}</b>\n"
                    f"New SHA-256: <code>{sha[:16]}…</code>\n"
                    f"Old Checksum: <code>{(prev.get('old_checksum') or 'None')[:16]}</code>\n\n"
                    "Confirm to update checksum, upload/cache, and clear failure?"
                ),
                reply_markup=kb,
            )
            await answer_callback_safe(query)
            return True

        if sub == "usecurc" and len(args) >= 2:
            from app.telegram.media_maintenance import apply_use_current_source

            cid = ":".join(args[1:])
            entry = coordinator.db.get_character_entry(cid)
            if not access.has("media.edit", universe_id=entry.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            ok, msg = await apply_use_current_source(coordinator, cid, actor_id=actor_id)
            await send_message_safe(coordinator.bot, chat_id=chat_id, text=msg)
            await answer_callback_safe(query, "Updated & cached." if ok else "Failed.")
            return True

        if sub == "fixcsum" and len(args) >= 2:
            from app.telegram.media_maintenance import list_checksum_mismatch_failures

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only action.", show_alert=True)
                return True
            univ_arg = args[1]
            uid_scope = None if univ_arg == "all" else univ_arg
            rows = list_checksum_mismatch_failures(coordinator, universe_id=uid_scope)
            if not rows:
                await answer_callback_safe(query, "No checksum-mismatch failures found.", show_alert=True)
                return True
            names = ", ".join(str(r.get("character_id", "")) for r in rows[:10])
            doc = RichDocument(
                title="🔑 Confirm Bulk Checksum Recovery",
                subtitle=f"Scope: {univ_arg} · {len(rows)} mismatch(es)",
                blocks=(
                    RichParagraph(
                        f"This will download, validate, update raw-byte checksums, and re-cache {len(rows)} checksum-mismatch character(s): {names}"
                        + ("…" if len(rows) > 10 else ""),
                    ),
                ),
                top_buttons=(
                    (
                        RichButton(f"✅ Confirm ({len(rows)})", callback_data=f"adm:med2:fixcsumc:{univ_arg}", style=STYLE_SUCCESS),
                        RichButton("✖ Cancel", callback_data=f"adm:med2:fail:{univ_arg}:0"),
                    ),
                ),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "fixcsumc" and len(args) >= 2:
            from app.telegram.media_maintenance import bulk_recover_checksum_mismatches

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only action.", show_alert=True)
                return True
            univ_arg = args[1]
            uid_scope = None if univ_arg == "all" else univ_arg
            res = await bulk_recover_checksum_mismatches(coordinator, universe_id=uid_scope, actor_id=actor_id)
            doc = render_media_failures_doc(coordinator, access, universe_id=uid_scope, page=0)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(
                query,
                f"Checksum recovery: {res['recovered']} fixed, {res['failed']} failed.",
                show_alert=True,
            )
            return True

        if sub == "usage" and len(args) >= 2:
            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only action.", show_alert=True)
                return True
            cid = ":".join(args[1:])
            entry = coordinator.db.get_character_entry(cid)
            art = dict(entry.artwork)
            new_val = not bool(art.get("usage_rights_cleared", False))
            art["usage_rights_cleared"] = new_val
            coordinator.db.update_image_metadata(cid, entry.image, artwork=art)
            coordinator.record_admin_audit(actor_id, "media_usage_auth_toggled", target_type="character", target_id=cid, details={"usage_rights_cleared": new_val})
            doc = render_artwork_detail_doc(coordinator, access, cid)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, f"Usage authorization {'recorded' if new_val else 'cleared'}.")
            return True

        if sub == "maint":
            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            doc = render_media_maintenance_doc(coordinator)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "audit":
            from app.telegram.media_maintenance import audit_media_consistency

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            univ_arg = args[1] if len(args) >= 2 else "all"
            uid_scope = None if univ_arg == "all" else univ_arg
            a = audit_media_consistency(coordinator, universe_id=uid_scope)
            await send_message_safe(
                coordinator.bot,
                chat_id=chat_id,
                text=(
                    f"🔍 <b>Media Audit ({esc(a['universe_id'])})</b>\n"
                    f"Total: {a['total_characters']} | Ready: {a['Ready']} | Missing: {a['Missing']} | "
                    f"Failed: {a['Failed']} | Outdated: {a['Outdated']}\n"
                    f"Active Posts: {a['tracked_active_posts']} | Duplicates: {a['duplicate_post_count']} | "
                    f"Pending Deletions: {a['pending_deletions']} | Inconsistent Cache: {len(a['inconsistent_cache'])}"
                ),
            )
            await answer_callback_safe(query, "Audit complete.")
            return True

        if sub == "cleanprev":
            from app.telegram.media_maintenance import preview_duplicate_cleanup

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            univ_arg = args[1] if len(args) >= 2 else "all"
            uid_scope = None if univ_arg == "all" else univ_arg
            prev = preview_duplicate_cleanup(coordinator, universe_id=uid_scope)
            await send_message_safe(
                coordinator.bot,
                chat_id=chat_id,
                text=(
                    f"👀 <b>Duplicate Cleanup Preview ({esc(univ_arg)})</b>\n"
                    f"Tracked duplicate active posts: <b>{prev['duplicate_active']}</b>\n"
                    f"Tracked superseded/pending posts: <b>{prev['superseded']}</b>\n"
                    f"Total deletable posts: <b>{len(prev['to_delete'])}</b>"
                ),
            )
            await answer_callback_safe(query)
            return True

        if sub == "cleanconf":
            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            univ_arg = args[1] if len(args) >= 2 else "all"
            doc = RichDocument(
                title="⚠️ Confirm Duplicate Cleanup",
                subtitle=f"Scope: {univ_arg}",
                blocks=(
                    RichParagraph("This will delete tracked duplicate and superseded bot-managed posts from the media channel. Active canonical posts and unrelated channel messages are preserved."),
                ),
                top_buttons=(
                    (
                        RichButton("✅ Confirm Cleanup", callback_data=f"adm:med2:cleanexec:{univ_arg}", style=STYLE_DANGER),
                        RichButton("✖ Cancel", callback_data="adm:med2:maint"),
                    ),
                ),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

        if sub == "cleanexec":
            from app.telegram.media_maintenance import execute_duplicate_cleanup

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            univ_arg = args[1] if len(args) >= 2 else "all"
            uid_scope = None if univ_arg == "all" else univ_arg
            res = await execute_duplicate_cleanup(coordinator, universe_id=uid_scope, actor_id=actor_id)
            doc = render_media_maintenance_doc(coordinator)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(
                query, f"Cleanup: {res['deleted']} deleted, {res['failed']} failed.", show_alert=True
            )
            return True

        if sub == "repair":
            from app.telegram.media_maintenance import repair_cache_inconsistencies

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            res = repair_cache_inconsistencies(coordinator, actor_id=actor_id)
            doc = render_media_maintenance_doc(coordinator)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, f"Repaired {res['repaired']} cache entries.", show_alert=True)
            return True

        if sub == "rebuild":
            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            coordinator.set_admin_input_state(actor_id, "med2_rebuild", "")
            await send_message_safe(
                coordinator.bot,
                chat_id=chat_id,
                text="🏗️ Send the replacement Telegram channel ID (e.g. <code>-1001234567890</code>) where the bot is already an admin:",
            )
            await answer_callback_safe(query)
            return True

        if sub == "rbcancel":
            from app.telegram.media_maintenance import cancel_channel_rebuild

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            cancel_channel_rebuild(coordinator)
            doc = render_media_maintenance_doc(coordinator)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, "Rebuild cancelled.")
            return True

        if sub == "rbresume":
            from app.telegram.media_maintenance import resume_channel_rebuild

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            _ok, msg = await resume_channel_rebuild(coordinator, actor_id=actor_id)
            doc = render_media_maintenance_doc(coordinator)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, msg[:180], show_alert=True)
            return True

        if sub == "rbback":
            from app.telegram.media_maintenance import rollback_channel_rebuild

            if not access.is_owner:
                await answer_callback_safe(query, "⛔ Owner-only.", show_alert=True)
                return True
            _ok, msg = rollback_channel_rebuild(coordinator, actor_id=actor_id)
            doc = render_media_maintenance_doc(coordinator)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query, msg[:180], show_alert=True)
            return True

        if sub == "attr" and len(args) >= 2:
            univ_id = args[1]
            if not access.has("media.view", universe_id=univ_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            chars = coordinator.db.list_characters(univ_id)
            lines = [
                f"• {c.name}: {c.image.source_ref or dict(c.artwork).get('permission', 'unverified')}"
                for c in chars[:20]
            ]
            doc = RichDocument(
                title=f"🏷️ Artwork Attribution · {univ_id}",
                blocks=(
                    RichExpandableQuote("\n".join(lines) if lines else "No characters.", label="Sources & Permissions"),
                ),
                footer_buttons=((RichButton("« Back to Media", callback_data="adm:media", style=STYLE_PRIMARY),),),
            )
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True

    if action == "m2":
        if not access.has("matches.view"):
            await answer_callback_safe(query, "⛔ Permission denied (matches.view).", show_alert=True)
            return True
        sub = args[0] if args else "tab"
        if sub == "tab":
            tab = args[1] if len(args) > 1 else "active"
            page = int(args[2]) if len(args) > 2 and args[2].isdigit() else 0
            doc = render_match_browser_v2(coordinator, actor_id, access, tab=tab, page=page)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True
        if sub == "search":
            coordinator.set_admin_input_state(actor_id, "m2_search", "")
            await send_message_safe(coordinator.bot, chat_id=chat_id, text="Send a Match ID or Player ID to search:")
            await answer_callback_safe(query)
            return True
        if sub == "flt" and len(args) >= 3:
            key, tab = args[1], args[2]
            flt = coordinator._char_browser_filters.setdefault(f"m2:{actor_id}", {"univ": "all", "mode": "all", "q": ""})
            if key == "mode":
                order = ("all", "ranked", "friendly")
                cur = flt.get("mode", "all")
                flt["mode"] = order[(order.index(cur) + 1) % len(order)] if cur in order else "all"
            elif key == "univ":
                uids = ["all"] + [u.universe_id for u in coordinator.db.list_universes(active_only=False) if access.can_access_universe(u.universe_id)]
                cur = flt.get("univ", "all")
                flt["univ"] = uids[(uids.index(cur) + 1) % len(uids)] if cur in uids else "all"
            doc = render_match_browser_v2(coordinator, actor_id, access, tab=tab, page=0)
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True
        if sub == "view" and len(args) >= 2:
            doc = _render_match_inspection(coordinator, args[1], access)
            if doc is None:
                await answer_callback_safe(query, "Match not found or outside universe scope.", show_alert=True)
                return True
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=msg_id, document=doc)
            await answer_callback_safe(query)
            return True
        if sub == "recover" and len(args) >= 2:
            mid = args[1]
            m = coordinator.manager.get_match(mid)
            if m is None or not access.has("matches.terminate", universe_id=m.universe_id):
                await answer_callback_safe(query, "⛔ Permission denied.", show_alert=True)
                return True
            if hasattr(coordinator, "recover_match_ui"):
                await coordinator.recover_match_ui(mid)
            coordinator.record_admin_audit(actor_id, "match_ui_recovered", target_type="match", target_id=mid)
            await answer_callback_safe(query, f"Recovered UI for #{mid}", show_alert=True)
            return True

    return True
