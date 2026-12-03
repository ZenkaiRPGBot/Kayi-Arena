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
    """Return simplified owner-facing status: Ready, Processing, Failed, Outdated, or Missing."""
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
        cached_src = str(asset.get("source_url") or "").strip()
        if cached_src and cached_src != raw_ref:
            return "Outdated"
        expected_cs = (entry.image.checksum or "").strip()
        stored_cs = str(asset.get("source_checksum") or "").strip()
        if expected_cs and stored_cs != expected_cs:
            return "Outdated"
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
    """Repair missing media_cache entries from valid uploaded media_assets."""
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
    """Compare source bytes against reviewed checksum without blindly updating checksums."""
    try:
        entry = coordinator.db.get_character_entry(character_id)
    except Exception:
        return False, "❌ Character not found."
    raw_ref = entry.image.url_or_ref.strip()
    if not raw_ref.startswith(("http://", "https://")):
        return True, f"✅ {entry.name} uses a direct Telegram file reference (no remote URL checksum needed)."
    pipeline = MediaPipeline(coordinator.store)
    try:
        jpg_bytes, digest = await pipeline.download_and_prepare(
            raw_ref,
            rarity=entry.rarity,
            resolve_dns=False,
            expected_sha256=None,
        )
    except Exception as exc:
        return False, f"❌ Reverify download failed: {type(exc).__name__}: {exc}"

    expected = (entry.image.checksum or "").strip()
    actual = digest or hashlib.sha256(jpg_bytes).hexdigest()
    if expected and actual != expected:
        return (
            False,
            f"⚠️ Checksum mismatch: expected <code>{expected[:12]}…</code>, "
            f"source returned <code>{actual[:12]}…</code>. "
            "Use Replace Artwork or /setart to explicitly approve the new bytes.",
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
