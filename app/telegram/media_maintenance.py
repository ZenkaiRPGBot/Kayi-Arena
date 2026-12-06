"""Media lifecycle maintenance: audit, duplicate cleanup, cache repair, failure recovery, and channel rebuild."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.database import ImageValidationStatus
from app.telegram.media import MediaPipeline, categorize_media_error


def is_recoverable_media_error(last_error: str) -> bool:
    """Return True for transient/rate-limit/network failures; False for permanent errors."""
    msg = (last_error or "").lower()
    permanent_markers = (
        "checksum",
        "404",
        "410",
        "403",
        "401",
        "unsafemediaurl",
        "unsafe url",
        "invalid image",
        "unidentifiedimage",
        "missing source",
        "forbidden",
        "badrequest",
        "chat not found",
        "not enough rights",
        "too large",
    )
    if any(m in msg for m in permanent_markers):
        return False
    transient_markers = (
        "429",
        "retryafter",
        "timeout",
        "network",
        "connect",
        "500",
        "502",
        "503",
        "504",
        "remoteprotocol",
        "temporarily",
    )
    return any(m in msg for m in transient_markers)


def classify_character_artwork_status(
    entry: Any, asset: dict[str, Any] | None
) -> str:
    """Return simplified owner-facing status: Ready, Processing, Failed, or Missing."""
    raw_ref = (entry.image.url_or_ref or "").strip()
    if not raw_ref:
        return "Missing"
    if asset is None:
        if entry.image.status is ImageValidationStatus.VERIFIED and not raw_ref.startswith(("http://", "https://")):
            return "Ready"
        return "Missing"
    up_status = str(asset.get("upload_status") or "")
    if up_status == "failed":
        return "Failed"
    if up_status in {"pending", "processing"}:
        return "Processing"
    if up_status == "uploaded" and str(asset.get("telegram_file_id") or "").strip():
        expected_cs = (entry.image.checksum or "").strip()
        stored_cs = str(asset.get("source_checksum") or "").strip()
        if expected_cs and stored_cs != expected_cs:
            return "Missing"
        return "Ready"
    return "Missing"


def audit_media_consistency(
    coordinator: Any, *, universe_id: str | None = None
) -> dict[str, Any]:
    """Audit character artwork, media_assets cache, and tracked channel posts without merging distinct characters."""
    universes = (
        [coordinator.db.get_universe(universe_id)]
        if universe_id
        else list(coordinator.db.list_universes(active_only=False))
    )
    chars = [
        c
        for u in universes
        for c in coordinator.db.list_characters(u.universe_id)
    ]
    store = coordinator.store
    assets = (
        store.list_media_assets(universe_id=universe_id)
        if store and hasattr(store, "list_media_assets")
        else []
    )
    posts = (
        store.list_media_channel_posts(universe_id=universe_id)
        if store and hasattr(store, "list_media_channel_posts")
        else []
    )

    latest_asset_by_char: dict[str, dict[str, Any]] = {}
    for a in assets:
        cid = str(a.get("character_id", ""))
        if cid and cid not in latest_asset_by_char:
            latest_asset_by_char[cid] = a

    counts = {"Ready": 0, "Missing": 0, "Failed": 0, "Outdated": 0, "Processing": 0}
    inconsistent_cache: list[str] = []
    for c in chars:
        asset = latest_asset_by_char.get(c.character_id)
        st = classify_character_artwork_status(c, asset)
        counts[st] = counts.get(st, 0) + 1
        if asset and asset.get("upload_status") == "uploaded" and asset.get("media_key") and store:
            if not store.get_media_cache(str(asset["media_key"])):
                inconsistent_cache.append(c.character_id)

    active_posts_by_char: dict[str, list[dict[str, Any]]] = {}
    pending_deletions: list[dict[str, Any]] = []
    for p in posts:
        pst = str(p.get("status") or "")
        if pst == "active":
            active_posts_by_char.setdefault(str(p.get("character_id", "")), []).append(p)
        elif pst in {"superseded", "pending_deletion"}:
            pending_deletions.append(p)

    duplicate_active_chars = {
        cid: plist for cid, plist in active_posts_by_char.items() if len(plist) > 1
    }
    duplicate_post_count = sum(len(plist) - 1 for plist in duplicate_active_chars.values())

    return {
        "universe_id": universe_id or "all",
        "total_characters": len(chars),
        **counts,
        "inconsistent_cache": inconsistent_cache,
        "duplicate_active_characters": len(duplicate_active_chars),
        "duplicate_post_count": duplicate_post_count,
        "pending_deletions": len(pending_deletions),
        "tracked_active_posts": sum(len(v) for v in active_posts_by_char.values()),
    }


def preview_duplicate_cleanup(
    coordinator: Any, *, universe_id: str | None = None
) -> dict[str, Any]:
    """Preview known superseded/duplicate bot-managed channel posts without deleting anything."""
    store = coordinator.store
    if store is None or not hasattr(store, "list_media_channel_posts"):
        return {"to_delete": [], "duplicate_active": 0, "superseded": 0}
    posts = store.list_media_channel_posts(universe_id=universe_id)
    active_by_char: dict[str, list[dict[str, Any]]] = {}
    superseded_posts: list[dict[str, Any]] = []
    for p in posts:
        st = str(p.get("status") or "")
        if st == "active":
            active_by_char.setdefault(str(p.get("character_id", "")), []).append(p)
        elif st in {"superseded", "pending_deletion"}:
            superseded_posts.append(p)

    dup_posts: list[dict[str, Any]] = []
    for plist in active_by_char.values():
        if len(plist) > 1:
            ordered = sorted(plist, key=lambda x: int(x.get("message_id") or 0), reverse=True)
            dup_posts.extend(ordered[1:])

    return {
        "to_delete": dup_posts + superseded_posts,
        "duplicate_active": len(dup_posts),
        "superseded": len(superseded_posts),
    }


async def execute_duplicate_cleanup(
    coordinator: Any, *, universe_id: str | None = None, actor_id: str = ""
) -> dict[str, Any]:
    """Delete known duplicate and superseded bot-managed channel posts."""
    store = coordinator.store
    preview = preview_duplicate_cleanup(coordinator, universe_id=universe_id)
    targets = preview["to_delete"]
    deleted = 0
    failed = 0
    for p in targets:
        ch_id = str(p.get("channel_id") or "")
        msg_id = p.get("message_id")
        cid = str(p.get("character_id") or "")
        if not ch_id or msg_id is None:
            continue
        if p.get("status") == "active" and store and hasattr(store, "mark_channel_post_superseded"):
            store.mark_channel_post_superseded(
                character_id=cid,
                channel_id=ch_id,
                keep_message_id=None,
                reason="duplicate_cleanup",
            )
            # Re-keep the newest active post if needed: handled by preview keeping ordered[0]
        if hasattr(coordinator.bot, "delete_message"):
            try:
                await coordinator.bot.delete_message(chat_id=ch_id, message_id=int(msg_id))
                if store and hasattr(store, "mark_channel_post_deleted"):
                    store.mark_channel_post_deleted(ch_id, int(msg_id))
                deleted += 1
                continue
            except Exception as exc:
                if store and hasattr(store, "record_channel_post_delete_failure"):
                    store.record_channel_post_delete_failure(
                        ch_id, int(msg_id), f"{type(exc).__name__}: {exc}"
                    )
                failed += 1
        else:
            failed += 1

    if actor_id and hasattr(coordinator, "record_admin_audit"):
        coordinator.record_admin_audit(
            actor_id,
            "media_duplicate_cleanup",
            target_type="universe",
            target_id=universe_id or "all",
            details={"targeted": len(targets), "deleted": deleted, "failed": failed},
        )
    return {"targeted": len(targets), "deleted": deleted, "failed": failed}


def repair_cache_inconsistencies(
    coordinator: Any, *, universe_id: str | None = None, actor_id: str = ""
) -> dict[str, Any]:
    """Repair missing media_cache entries and reconcile safe legacy metadata without reuploading."""
    store = coordinator.store
    if store is None or not hasattr(store, "list_media_assets"):
        return {"repaired": 0}
    repaired = 0
    for asset in store.list_media_assets(universe_id=universe_id):
        if asset.get("upload_status") == "uploaded":
            mkey = str(asset.get("media_key") or "")
            fid = str(asset.get("telegram_file_id") or "")
            if mkey and fid and not store.get_media_cache(mkey):
                store.save_media_cache(mkey, fid)
                repaired += 1
            cid = str(asset.get("character_id") or "")
            if cid and fid:
                try:
                    entry = coordinator.db.get_character_entry(cid)
                    if not (entry.image.checksum or "").strip():
                        expected_key = coordinator.media_resolver._cache_key(entry, entry.image.url_or_ref.strip())
                        if expected_key != mkey and not store.get_media_cache(expected_key):
                            store.save_media_cache(expected_key, fid)
                            repaired += 1
                except Exception:
                    pass
    if actor_id and hasattr(coordinator, "record_admin_audit"):
        coordinator.record_admin_audit(
            actor_id,
            "media_cache_repaired",
            target_type="universe",
            target_id=universe_id or "all",
            details={"repaired": repaired},
        )
    return {"repaired": repaired}


async def retry_recoverable_failures(
    coordinator: Any, *, universe_id: str | None = None, actor_id: str = ""
) -> dict[str, Any]:
    """Retry only transient/recoverable failed artworks; skip permanent failures."""
    store = coordinator.store
    if store is None or not coordinator.config.media_channel_id:
        return {"retried": 0, "succeeded": 0, "still_failed": 0, "skipped_permanent": 0}
    failed_rows = store.list_failed_media_assets(universe_id=universe_id, limit=500)
    pipeline = MediaPipeline(store)
    retried = 0
    succeeded = 0
    still_failed = 0
    skipped_permanent = 0
    for row in failed_rows:
        err = str(row.get("last_error") or "")
        if not is_recoverable_media_error(err):
            skipped_permanent += 1
            continue
        cid = str(row.get("character_id") or "")
        try:
            entry = coordinator.db.get_character_entry(cid)
        except Exception:
            skipped_permanent += 1
            continue
        retried += 1
        fid, _new_err = await pipeline.upload_character_media_detailed(
            coordinator.bot,
            entry,
            channel_id=coordinator.config.media_channel_id,
            bot_username=coordinator.config.bot_username,
            force=True,
            entry_loader=coordinator.db.get_character_entry,
        )
        if fid:
            succeeded += 1
        else:
            still_failed += 1
    if actor_id and hasattr(coordinator, "record_admin_audit"):
        coordinator.record_admin_audit(
            actor_id,
            "media_retry_recoverable",
            target_type="universe",
            target_id=universe_id or "all",
            details={
                "retried": retried,
                "succeeded": succeeded,
                "still_failed": still_failed,
                "skipped_permanent": skipped_permanent,
            },
        )
    return {
        "retried": retried,
        "succeeded": succeeded,
        "still_failed": still_failed,
        "skipped_permanent": skipped_permanent,
    }


async def reverify_character_artwork(
    coordinator: Any, character_id: str, *, actor_id: str = ""
) -> tuple[bool, str]:
    """Compare raw source bytes against reviewed checksum with full URL validation."""
    try:
        entry = coordinator.db.get_character_entry(character_id)
    except Exception:
        return False, "❌ Character not found."
    raw_ref = entry.image.url_or_ref.strip()
    if not raw_ref.startswith(("http://", "https://")):
        return True, f"✅ {entry.name} uses a direct Telegram file reference (no remote URL checksum needed)."
    pipeline = MediaPipeline(coordinator.store)
    pipeline._last_raw_sha256 = ""
    try:
        jpg_bytes, digest = await pipeline.download_and_prepare(
            raw_ref,
            rarity=entry.rarity,
            resolve_dns=True,
            expected_sha256=None,
        )
    except Exception as exc:
        return False, f"❌ Reverify download failed: {type(exc).__name__}: {exc}"

    expected = (entry.image.checksum or "").strip().lower()
    actual = (getattr(pipeline, "_last_raw_sha256", "") or digest or hashlib.sha256(jpg_bytes).hexdigest()).lower()
    if expected and actual != expected:
        return (
            False,
            f"⚠️ Checksum mismatch: expected <code>{expected[:12]}…</code>, "
            f"source returned <code>{actual[:12]}…</code>. "
            "Use 'Use Current Source' or 'Replace Artwork' to explicitly confirm the new image.",
        )
    from dataclasses import replace as _replace
    updated_img = _replace(entry.image, status=ImageValidationStatus.VERIFIED)
    coordinator.db.update_image_metadata(character_id, updated_img)
    if actor_id and hasattr(coordinator, "record_admin_audit"):
        coordinator.record_admin_audit(
            actor_id,
            "media_artwork_reverified",
            target_type="character",
            target_id=character_id,
            details={"checksum_prefix": actual[:12]},
        )
    return True, f"✅ Verified source bytes for <b>{entry.name}</b> ({actual[:12]}…)."


async def preview_use_current_source(
    coordinator: Any, character_id: str
) -> dict[str, Any]:
    """Download and validate the existing source URL and return preview metadata."""
    try:
        entry = coordinator.db.get_character_entry(character_id)
    except Exception:
        return {"ok": False, "error": "Character not found."}
    raw_ref = entry.image.url_or_ref.strip()
    if not raw_ref.startswith(("http://", "https://")):
        return {"ok": False, "error": "Character does not use an HTTP/HTTPS source URL."}
    pipeline = MediaPipeline(coordinator.store)
    pipeline._last_raw_sha256 = ""
    try:
        jpg_bytes, digest = await pipeline.download_and_prepare(
            raw_ref,
            rarity=entry.rarity,
            resolve_dns=True,
            expected_sha256=None,
        )
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    raw_sha = (getattr(pipeline, "_last_raw_sha256", "") or digest or hashlib.sha256(jpg_bytes).hexdigest()).lower()
    return {
        "ok": True,
        "entry": entry,
        "jpg_bytes": jpg_bytes,
        "raw_sha256": raw_sha,
        "old_checksum": (entry.image.checksum or "").strip(),
    }


async def apply_use_current_source(
    coordinator: Any,
    character_id: str,
    *,
    actor_id: str,
    expected_checksum: str | None = None,
) -> tuple[bool, str]:
    """Confirm and apply the existing source URL with its validated raw-byte checksum."""
    from dataclasses import replace as _replace
    from app.telegram.media import _owner_artwork_fields, _persist_owner_artwork_override

    prev = await preview_use_current_source(coordinator, character_id)
    if not prev.get("ok"):
        return False, f"❌ Validation failed (previous artwork preserved): {prev.get('error')}"
    entry = prev["entry"]
    raw_sha = str(prev["raw_sha256"])
    if expected_checksum and raw_sha != expected_checksum:
        return False, "❌ Source image bytes changed after preview; please run preview again."
    new_img = _replace(
        entry.image,
        checksum=raw_sha,
        status=ImageValidationStatus.VERIFIED,
    )
    candidate = _replace(entry, image=new_img, artwork=_owner_artwork_fields(entry.artwork))

    uploaded_id: str | None = None
    if coordinator.config.media_channel_id:
        pipeline = MediaPipeline(coordinator.store)
        uploaded_id, err = await pipeline.upload_character_media_detailed(
            coordinator.bot,
            candidate,
            channel_id=coordinator.config.media_channel_id,
            bot_username=coordinator.config.bot_username,
            force=True,
            entry_loader=None,
        )
        if not uploaded_id:
            return False, f"❌ Channel upload failed (previous artwork preserved): {err}"

    coordinator.media_resolver.invalidate_character_cache(entry)
    coordinator.invalidate_character_cache(character_id)
    updated = coordinator.db.update_image_metadata(
        character_id,
        new_img,
        artwork=_owner_artwork_fields(entry.artwork),
    )
    if uploaded_id:
        coordinator.media_resolver.record_telegram_file_id(
            updated, uploaded_id, source_checksum=raw_sha
        )
    if coordinator.store:
        _persist_owner_artwork_override(
            coordinator.store,
            character_id,
            updated.image.url_or_ref,
            telegram_file_id=uploaded_id or "",
        )
    if hasattr(coordinator, "record_admin_audit"):
        coordinator.record_admin_audit(
            actor_id,
            "media_use_current_source",
            target_type="character",
            target_id=character_id,
            details={"checksum_prefix": raw_sha[:12], "uploaded": bool(uploaded_id)},
        )
    return True, f"✅ Updated checksum & cached current source for <b>{entry.name}</b> (<code>{raw_sha[:12]}…</code>)."


def list_checksum_mismatch_failures(
    coordinator: Any, *, universe_id: str | None = None
) -> list[dict[str, Any]]:
    if coordinator.store is None:
        return []
    rows = coordinator.store.list_failed_media_assets(universe_id=universe_id, limit=500)
    return [r for r in rows if "checksum" in str(r.get("last_error") or "").lower()]


async def bulk_recover_checksum_mismatches(
    coordinator: Any, *, universe_id: str | None = None, actor_id: str = ""
) -> dict[str, int]:
    targets = list_checksum_mismatch_failures(coordinator, universe_id=universe_id)
    recovered = 0
    failed = 0
    for row in targets:
        ok, _msg = await apply_use_current_source(
            coordinator, str(row.get("character_id") or ""), actor_id=actor_id
        )
        if ok:
            recovered += 1
        else:
            failed += 1
    return {"targeted": len(targets), "recovered": recovered, "failed": failed}


def get_channel_rebuild_state(coordinator: Any) -> dict[str, Any] | None:
    if coordinator.store is None:
        return None
    raw = coordinator.store.get_setting("media_rebuild_state", "")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def _save_channel_rebuild_state(coordinator: Any, state: dict[str, Any]) -> None:
    if coordinator.store is not None:
        coordinator.store.set_setting("media_rebuild_state", json.dumps(state, separators=(",", ":")))


async def start_channel_rebuild(
    coordinator: Any, *, target_channel_id: str, actor_id: str
) -> tuple[bool, str]:
    """Validate target channel permissions and initialize a safe fresh-channel rebuild."""
    target = target_channel_id.strip()
    if not target:
        return False, "❌ Target channel ID is required."
    if hasattr(coordinator.bot, "get_chat"):
        try:
            await coordinator.bot.get_chat(chat_id=target)
        except Exception as exc:
            return False, f"❌ Cannot access target channel <code>{target}</code>: {type(exc).__name__}: {exc}"
    state = {
        "status": "running",
        "previous_channel_id": str(coordinator.config.media_channel_id or ""),
        "target_channel_id": target,
        "processed_ids": [],
        "uploaded": 0,
        "failed": 0,
        "actor_id": actor_id,
    }
    _save_channel_rebuild_state(coordinator, state)
    return await resume_channel_rebuild(coordinator, actor_id=actor_id)


async def resume_channel_rebuild(coordinator: Any, *, actor_id: str) -> tuple[bool, str]:
    state = get_channel_rebuild_state(coordinator)
    if not state:
        return False, "❌ No channel rebuild in progress."
    if state.get("status") == "cancelled":
        state["status"] = "running"
    target = str(state["target_channel_id"])
    processed = set(state.get("processed_ids", []))
    uploaded = int(state.get("uploaded", 0))
    failed = int(state.get("failed", 0))
    pipeline = MediaPipeline(coordinator.store)

    all_chars = [
        c
        for u in coordinator.db.list_universes(active_only=False)
        for c in coordinator.db.list_characters(u.universe_id)
    ]
    for ch in all_chars:
        cur = get_channel_rebuild_state(coordinator)
        if cur and cur.get("status") == "cancelled":
            return False, f"⏹ Rebuild cancelled after {uploaded} uploads ({failed} failed). Active cache preserved."
        if ch.character_id in processed or not ch.image.url_or_ref.strip():
            continue
        fid, _err = await pipeline.upload_character_media_detailed(
            coordinator.bot,
            ch,
            channel_id=target,
            bot_username=coordinator.config.bot_username,
            force=True,
        )
        if fid:
            uploaded += 1
        else:
            failed += 1
        processed.add(ch.character_id)
        state.update(
            {
                "processed_ids": list(processed),
                "uploaded": uploaded,
                "failed": failed,
            }
        )
        _save_channel_rebuild_state(coordinator, state)

    state["status"] = "completed"
    _save_channel_rebuild_state(coordinator, state)
    if coordinator.store is not None:
        coordinator.store.set_setting("active_media_channel_id", target)
    if hasattr(coordinator, "record_admin_audit"):
        coordinator.record_admin_audit(
            actor_id,
            "media_channel_rebuilt",
            target_type="channel",
            target_id=target,
            details={"uploaded": uploaded, "failed": failed},
        )
    return True, (
        f"✅ Fresh-channel rebuild completed for <code>{target}</code>: "
        f"{uploaded} uploaded, {failed} failed. Previous channel was not modified."
    )


def cancel_channel_rebuild(coordinator: Any) -> bool:
    state = get_channel_rebuild_state(coordinator)
    if not state or state.get("status") not in {"running"}:
        return False
    state["status"] = "cancelled"
    _save_channel_rebuild_state(coordinator, state)
    return True


def rollback_channel_rebuild(coordinator: Any, *, actor_id: str) -> tuple[bool, str]:
    state = get_channel_rebuild_state(coordinator)
    if not state:
        return False, "❌ No channel rebuild record found to roll back."
    prev = str(state.get("previous_channel_id") or "")
    state["status"] = "rolled_back"
    _save_channel_rebuild_state(coordinator, state)
    if coordinator.store is not None:
        coordinator.store.set_setting("active_media_channel_id", prev)
    if hasattr(coordinator, "record_admin_audit"):
        coordinator.record_admin_audit(
            actor_id,
            "media_channel_rebuild_rollback",
            target_type="channel",
            target_id=prev or "none",
            details={},
        )
    return True, f"↩️ Rolled back active media channel reference to <code>{prev or 'default'}</code>."


async def apply_bulk_artwork_manifest(
    coordinator: Any,
    manifest: dict[str, Any],
    *,
    actor_id: str = "owner",
    dry_run: bool = True,
) -> dict[str, Any]:
    """Preview or apply a character-ID-keyed bulk artwork replacement manifest."""
    from dataclasses import replace as _replace

    records = manifest.get("records") if isinstance(manifest.get("records"), dict) else manifest
    if not isinstance(records, dict):
        return {"ok": False, "error": "Manifest must be a dict keyed by character_id."}

    archived_ids = (
        set(coordinator.store.list_archived_character_ids())
        if getattr(coordinator, "store", None) is not None
        and hasattr(coordinator.store, "list_archived_character_ids")
        else set()
    )

    eligible: list[tuple[str, dict[str, Any], Any]] = []
    skipped_owner = 0
    skipped_archived = 0
    unavailable = 0
    missing_in_db = 0

    for cid, info in records.items():
        if not isinstance(info, dict):
            continue
        try:
            entry = coordinator.db.get_character_entry(cid)
        except Exception:
            missing_in_db += 1
            continue
        if cid in archived_ids:
            skipped_archived += 1
            continue
        if cid == "attack_on_titan_kiyomi" or (isinstance(entry.artwork, dict) and entry.artwork.get("owner_replaced")):
            skipped_owner += 1
            continue
        src = str(
            info.get("replacement_url")
            or info.get("image_url")
            or info.get("source_url")
            or info.get("url_or_ref")
            or ""
        ).strip()
        if not src:
            unavailable += 1
            continue
        eligible.append((cid, info, entry))

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "total": len(records),
            "eligible": len(eligible),
            "unavailable": unavailable,
            "skipped_owner": skipped_owner,
            "skipped_archived": skipped_archived,
            "missing_in_db": missing_in_db,
        }

    updated = 0
    failed = 0
    pipeline = MediaPipeline(coordinator.store) if (coordinator.store and getattr(coordinator.config, "media_channel_id", "")) else None
    for cid, info, entry in eligible:
        src = str(
            info.get("replacement_url")
            or info.get("image_url")
            or info.get("source_url")
            or info.get("url_or_ref")
            or ""
        ).strip()
        chk = str(info.get("checksum") or info.get("sha256") or "").strip()
        new_img = _replace(entry.image, url_or_ref=src, checksum=chk, status=ImageValidationStatus.VERIFIED)
        new_art = {
            **dict(entry.artwork or {}),
            "source_url": src,
            "checksum": chk,
            "technical_validation_status": "verified",
            "owner_replaced": False,
            "provenance": str(info.get("attribution") or info.get("provenance") or "manifest_replacement"),
        }
        candidate = _replace(entry, image=new_img, artwork=new_art)
        if pipeline is not None:
            fid, _err = await pipeline.upload_character_media_detailed(
                coordinator.bot,
                candidate,
                channel_id=coordinator.config.media_channel_id,
                bot_username=coordinator.config.bot_username,
                force=True,
                entry_loader=None,
            )
            if not fid:
                failed += 1
                continue
        if hasattr(coordinator, "media_resolver") and hasattr(coordinator.media_resolver, "invalidate_character_cache"):
            coordinator.media_resolver.invalidate_character_cache(entry)
        if hasattr(coordinator, "invalidate_character_cache"):
            coordinator.invalidate_character_cache(cid)
        coordinator.db.update_image_metadata(cid, new_img, artwork=new_art)
        updated += 1

    return {
        "ok": True,
        "dry_run": False,
        "total": len(records),
        "updated": updated,
        "failed": failed,
        "unavailable": unavailable,
        "skipped_owner": skipped_owner,
        "skipped_archived": skipped_archived,
        "missing_in_db": missing_in_db,
    }


def render_bulk_art_progress(job: dict[str, Any]) -> Any:
    """Render a RichDocument for live bulk artwork replacement progress."""
    from app.telegram.rich_messages import RichButton, RichDocument, RichParagraph, RichTable, STYLE_DANGER, STYLE_PRIMARY

    total = max(1, int(job.get("eligible_total") or job.get("total") or 1))
    processed = int(job.get("processed") or 0)
    pct = min(100, int((processed * 100) / total))
    filled = pct // 10
    bar = "█" * filled + "░" * (10 - filled)
    status = str(job.get("status") or "running")
    elapsed = int(job.get("elapsed_sec") or 0)
    eta = str(job.get("eta_str") or "-")
    rows = (
        ("Status", f"{status.upper()} · [{bar}] {pct}%"),
        ("Processed", f"{processed}/{total}"),
        ("Updated / Failed", f"{job.get('updated', 0)} / {job.get('failed', 0)}"),
        ("Unavailable / Protected", f"{job.get('unavailable', 0)} / {int(job.get('skipped_owner', 0)) + int(job.get('skipped_archived', 0))}"),
        ("Current", str(job.get("current_character") or "-")),
        ("Elapsed / ETA", f"{elapsed}s / {eta}"),
    )
    btns: list[tuple[RichButton, ...]] = []
    if status == "running":
        btns.append((
            RichButton("🔄 Refresh", callback_data="adm:artjob:refresh", style=STYLE_PRIMARY),
            RichButton("⏹ Cancel", callback_data="adm:artjob:cancel", style=STYLE_DANGER),
        ))
    elif int(job.get("failed") or 0) > 0:
        btns.append((
            RichButton("🔎 View Failures", callback_data="adm:artjob:failures", style=STYLE_PRIMARY),
            RichButton("🔄 Retry Failed", callback_data="adm:artjob:retry", style=STYLE_DANGER),
        ))
        btns.append((
            RichButton("🛠 Fix Checksums", callback_data="adm:artjob:fixchecksums", style=STYLE_PRIMARY),
        ))
    return RichDocument(
        title="🖼 Bulk Artwork Replacement",
        blocks=(RichTable(headers=("Metric", "Value"), rows=rows),),
        top_buttons=tuple(btns),
        footer_buttons=((RichButton("« Back to Admin", callback_data="adm:dash", style=STYLE_PRIMARY),),),
    )


async def run_bulk_artwork_manifest_job(
    coordinator: Any,
    manifest: dict[str, Any],
    *,
    actor_id: str = "owner",
    chat_id: int = 0,
    message_id: int = 0,
) -> dict[str, Any]:
    """Run bulk artwork replacement in the background with throttled live progress edits."""
    import json as _json
    import time as _time
    from dataclasses import replace as _replace
    from app.telegram.safe_api import edit_rich_message_safe

    store = getattr(coordinator, "store", None)
    if store is not None:
        raw = store.get_setting("bulk_art_job", "")
        if raw:
            try:
                cur = _json.loads(raw)
                if cur.get("status") == "running":
                    return {"ok": False, "status": "already_running"}
            except Exception:
                pass

    prev = await apply_bulk_artwork_manifest(coordinator, manifest, actor_id=actor_id, dry_run=True)
    if not prev.get("ok"):
        return prev

    records = manifest.get("records") if isinstance(manifest.get("records"), dict) else manifest
    archived_ids = (
        set(store.list_archived_character_ids())
        if store is not None and hasattr(store, "list_archived_character_ids")
        else set()
    )
    t0 = _time.monotonic()
    last_edit = 0.0
    job: dict[str, Any] = {
        "status": "running",
        "owner_id": actor_id,
        "total": prev["total"],
        "eligible_total": prev["eligible"],
        "processed": 0,
        "updated": 0,
        "failed": 0,
        "unavailable": prev["unavailable"],
        "skipped_owner": prev["skipped_owner"],
        "skipped_archived": prev["skipped_archived"],
        "current_character": "-",
        "elapsed_sec": 0,
        "eta_str": "-",
        "failed_items": {},
    }
    if store is not None:
        store.set_setting("bulk_art_job", _json.dumps(job))

    pipeline = MediaPipeline(store) if (store and getattr(coordinator.config, "media_channel_id", "")) else None
    for cid, info in records.items():
        if store is not None:
            try:
                cur = _json.loads(store.get_setting("bulk_art_job", "{}") or "{}")
                if cur.get("status") == "cancelled":
                    job["status"] = "cancelled"
                    break
            except Exception:
                pass
        if not isinstance(info, dict) or cid in archived_ids:
            continue
        try:
            entry = coordinator.db.get_character_entry(cid)
        except Exception:
            continue
        if cid == "attack_on_titan_kiyomi" or (isinstance(entry.artwork, dict) and entry.artwork.get("owner_replaced")):
            continue
        src = str(info.get("replacement_url") or info.get("image_url") or info.get("source_url") or info.get("url_or_ref") or "").strip()
        if not src:
            continue

        job["current_character"] = entry.name
        chk = str(info.get("checksum") or info.get("sha256") or "").strip()
        new_img = _replace(entry.image, url_or_ref=src, checksum=chk, status=ImageValidationStatus.VERIFIED)
        new_art = {
            **dict(entry.artwork or {}),
            "source_url": src,
            "checksum": chk,
            "technical_validation_status": "verified",
            "owner_replaced": False,
            "provenance": str(info.get("attribution") or info.get("provenance") or "manifest_replacement"),
        }
        candidate = _replace(entry, image=new_img, artwork=new_art)
        if pipeline is not None:
            fid, _err = await pipeline.upload_character_media_detailed(
                coordinator.bot,
                candidate,
                channel_id=coordinator.config.media_channel_id,
                bot_username=coordinator.config.bot_username,
                force=True,
                entry_loader=None,
            )
            if not fid:
                job["failed"] += 1
                job.setdefault("failed_items", {})[cid] = str(_err or "Upload failed")[:200]
            else:
                coordinator.db.update_image_metadata(cid, new_img, artwork=new_art)
                job["updated"] += 1
        else:
            coordinator.db.update_image_metadata(cid, new_img, artwork=new_art)
            job["updated"] += 1

        job["processed"] += 1
        elapsed = max(1.0, _time.monotonic() - t0)
        job["elapsed_sec"] = int(elapsed)
        rem = max(0, job["eligible_total"] - job["processed"])
        rate = job["processed"] / elapsed
        job["eta_str"] = f"{int(rem / rate)}s" if rate > 0 else "-"
        if store is not None:
            store.set_setting("bulk_art_job", _json.dumps(job))
        if chat_id and message_id and (_time.monotonic() - last_edit >= 2.5):
            last_edit = _time.monotonic()
            await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=message_id, document=render_bulk_art_progress(job))

    if job["status"] == "running":
        job["status"] = "completed"
    job["current_character"] = "-"
    if store is not None:
        store.set_setting("bulk_art_job", _json.dumps(job))
    if chat_id and message_id:
        await edit_rich_message_safe(coordinator.bot, chat_id=chat_id, message_id=message_id, document=render_bulk_art_progress(job))
    return {"ok": True, **job}


def reconcile_media_state(coordinator: Any, *, dry_run: bool = True) -> dict[str, Any]:
    """Inspect and optionally reconcile authoritative media state across non-archived characters."""
    store = getattr(coordinator, "store", None)
    db = getattr(coordinator, "db", None)
    if db is None:
        return {"ok": False, "error": "Database unavailable."}
    archived_ids = (
        set(store.list_archived_character_ids())
        if store is not None and hasattr(store, "list_archived_character_ids")
        else set()
    )
    counts = {
        "total_active": 0,
        "archived_skipped": 0,
        "verified_source": 0,
        "cached_file_id": 0,
        "canonical_channel_post": 0,
        "missing_source": 0,
        "pending_sync": 0,
        "failed_sync": 0,
    }
    for u in db.list_universes(active_only=False):
        for ch in db.list_characters(u.universe_id):
            if ch.character_id in archived_ids:
                counts["archived_skipped"] += 1
                continue
            counts["total_active"] += 1
            src = str(ch.image.url_or_ref or "").strip()
            if not src:
                counts["missing_source"] += 1
                continue
            if ch.image.status == ImageValidationStatus.VERIFIED:
                counts["verified_source"] += 1
            asset = store.get_media_asset_by_character(ch.character_id) if store else None
            if asset:
                if asset.get("upload_status") == "failed":
                    counts["failed_sync"] += 1
                elif asset.get("upload_status") == "uploaded" and str(asset.get("telegram_file_id") or "").strip():
                    counts["cached_file_id"] += 1
                    if asset.get("channel_message_id") is not None:
                        counts["canonical_channel_post"] += 1
                    elif not dry_run and store is not None and hasattr(store, "upsert_media_asset"):
                        store.upsert_media_asset(
                            media_key=str(asset.get("media_key") or ""),
                            character_id=ch.character_id,
                            universe_id=u.universe_id,
                            source_url=src,
                            source_checksum=str(ch.image.checksum or ""),
                            telegram_file_id=str(asset.get("telegram_file_id") or ""),
                            upload_status="pending",
                            channel_id="",
                            channel_message_id=None,
                        )
                        counts["reconciled"] = counts.get("reconciled", 0) + 1
                else:
                    counts["pending_sync"] += 1
            else:
                counts["pending_sync"] += 1
    return {"ok": True, "dry_run": dry_run, **counts}
