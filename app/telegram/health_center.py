"""Shared Health Center diagnostics and safe non-destructive repairs."""

from __future__ import annotations

import json
import os
from typing import Any


def run_health_checks(coordinator: Any) -> dict[str, Any]:
    """Run lightweight, non-mutating health checks across DB, universes, jobs, and Error Center."""
    checks: list[dict[str, str]] = []
    store = getattr(coordinator, "store", None)
    db = getattr(coordinator, "db", None)

    if store is not None and hasattr(store, "integrity_check"):
        ok, msg = store.integrity_check()
        checks.append({"name": "Database", "status": "ok" if ok else "error", "detail": str(msg)})
    else:
        checks.append({"name": "Database", "status": "warn", "detail": "Store unavailable"})

    if db is not None and hasattr(db, "list_universes"):
        active = db.list_universes(active_only=True)
        checks.append({"name": "Active Universes", "status": "ok" if active else "warn", "detail": f"{len(active)} active"})
        incomplete_evals = 0
        no_pub = 0
        for u in active:
            for ch in db.list_characters(u.universe_id):
                if ch.power is None or ch.fit is None:
                    incomplete_evals += 1
            if hasattr(db, "list_published_versions") and not db.list_published_versions(u.universe_id):
                no_pub += 1
        checks.append({
            "name": "Published Datasets",
            "status": "ok" if no_pub == 0 else "warn",
            "detail": f"{len(active) - no_pub}/{len(active)} active universes published",
        })
        checks.append({
            "name": "Evaluation Completeness",
            "status": "ok" if incomplete_evals == 0 else "warn",
            "detail": f"{incomplete_evals} incomplete",
        })
        pub_info = getattr(coordinator, "public_info_map", None)
        if isinstance(pub_info, dict):
            total_c = sum(len(db.list_characters(u.universe_id)) for u in active)
            with_desc = sum(
                1
                for u in active
                for ch in db.list_characters(u.universe_id)
                if str(getattr(pub_info.get(ch.character_id), "description", "") or "").strip()
            )
            checks.append({
                "name": "Description Coverage",
                "status": "ok" if with_desc == total_c else "warn",
                "detail": f"{with_desc}/{total_c} covered",
            })
    else:
        checks.append({"name": "Active Universes", "status": "warn", "detail": "DB unavailable"})

    if store is not None and hasattr(store, "list_error_events"):
        open_errs = store.list_error_events(status="open", limit=200)
        checks.append({
            "name": "Open Errors",
            "status": "ok" if not open_errs else "warn",
            "detail": f"{len(open_errs)} open",
        })

    if store is not None and hasattr(store, "get_setting"):
        raw_job = store.get_setting("media_sync_job", "")
        if raw_job:
            try:
                import app.telegram.handlers.admin_media_matches as amm

                cur_boot = getattr(amm, "_MEDIA_BOOT_ID", "")
                job = json.loads(raw_job)
                is_stale = (
                    job.get("status") == "running"
                    and job.get("pid") != os.getpid()
                    and (not cur_boot or job.get("boot_id") != cur_boot)
                )
                if is_stale:
                    checks.append({
                        "name": "Media Sync Job",
                        "status": "warn",
                        "detail": f"Stale running job for {job.get('universe_id')} (pid={job.get('pid')})",
                    })
                else:
                    checks.append({"name": "Media Sync Job", "status": "ok", "detail": str(job.get("status") or "idle")})
            except Exception as exc:
                checks.append({"name": "Media Sync Job", "status": "warn", "detail": f"Unreadable media_sync_job: {type(exc).__name__}"})
        else:
            checks.append({"name": "Media Sync Job", "status": "ok", "detail": "idle"})

    passed = sum(1 for c in checks if c["status"] == "ok")
    warnings = sum(1 for c in checks if c["status"] == "warn")
    errors = sum(1 for c in checks if c["status"] == "error")
    return {"checks": checks, "passed": passed, "warnings": warnings, "errors": errors}


def apply_safe_health_repairs(coordinator: Any, *, actor_id: str = "system") -> dict[str, Any]:
    """Perform only proven-safe, non-destructive repairs.

    Automatic stale-media-job interruption is disabled unless worker inactivity
    is reliably established; operators should inspect and resume/cancel explicitly.
    """
    return {"repaired_count": 0, "repairs": [], "errors": []}


async def send_post_deploy_health_summary(coordinator: Any, *, commit_id: str = "") -> bool:
    """Send a concise, deduplicated, HTML-escaped post-deployment health summary DM to the owner."""
    import html as _html

    owner_id = getattr(getattr(coordinator, "config", None), "owner_id", 0)
    bot = getattr(coordinator, "bot", None)
    store = getattr(coordinator, "store", None)
    if not owner_id or bot is None:
        return False

    startup_errs = getattr(coordinator, "_startup_reconciliation_errors", None) or []
    if startup_errs:
        from app.telegram.error_center import capture_error

        for stage, exc in list(startup_errs):
            await capture_error(
                exc,
                coordinator=coordinator,
                severity="error",
                module="app.telegram.service",
                handler=str(stage),
                notify_owner=False,
            )
        startup_errs.clear()

    if commit_id and store is not None and hasattr(store, "get_setting"):
        if store.get_setting("last_health_summary_commit", "") == commit_id:
            return False

    report = run_health_checks(coordinator)
    cid_badge = f" (<code>{_html.escape(commit_id[:7])}</code>)" if commit_id else ""
    lines = [
        f"🩺 <b>Post-Deploy Health Summary</b>{cid_badge}",
        f"• Passed: {report['passed']} · Warnings: {report['warnings']} · Errors: {report['errors']}",
    ]
    for c in report["checks"]:
        if c["status"] != "ok":
            lines.append(f"• {_html.escape(str(c['name']))}: {_html.escape(str(c['detail']))}")
    try:
        await bot.send_message(chat_id=owner_id, text="\n".join(lines), parse_mode="HTML")
        if commit_id and store is not None and hasattr(store, "set_setting"):
            store.set_setting("last_health_summary_commit", commit_id)
        return True
    except Exception:
        return False
