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
    """Perform only proven-safe, non-destructive repairs (e.g., clearing stale dead-boot media job status)."""
    repairs: list[str] = []
    errors: list[str] = []
    store = getattr(coordinator, "store", None)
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
                    job["status"] = "interrupted"
                    store.set_setting("media_sync_job", json.dumps(job))
                    msg = f"Marked stale media_sync_job ({job.get('universe_id')}) as interrupted."
                    repairs.append(msg)
                    if hasattr(coordinator, "record_admin_audit"):
                        coordinator.record_admin_audit(
                            actor_id,
                            "health_repair",
                            target_type="media_sync_job",
                            target_id=str(job.get("universe_id") or ""),
                            details={"repair": msg},
                        )
            except Exception as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
    return {"repaired_count": len(repairs), "repairs": repairs, "errors": errors}
