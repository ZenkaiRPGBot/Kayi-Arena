"""Safe, read-only production verification checks.

The utility never prints secret values and clearly distinguishes verified,
failed and unavailable checks. It does not modify databases or datasets.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.competitive import audit_competitive_records
from app.scoring import DatasetKind
from app.telegram.config import BotConfig, validate_startup_config

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: str  # verified | unavailable | failed
    detail: str

    def to_dict(self) -> dict[str, str]:
        return {"name": self.name, "status": self.status, "detail": self.detail}


def verify_app_version() -> Check:
    pyproject = ROOT / "pyproject.toml"
    try:
        import tomllib

        with pyproject.open("rb") as handle:
            data = tomllib.load(handle)
        return Check("app_version", "verified", str(data["project"]["version"]))
    except Exception as exc:
        return Check("app_version", "unavailable", type(exc).__name__)


def verify_configuration(config: BotConfig) -> Check:
    issues = validate_startup_config(config)
    critical = [issue for issue in issues if issue.severity == "critical"]
    warnings = [issue for issue in issues if issue.severity == "warning"]
    if critical:
        return Check(
            "configuration",
            "failed",
            "critical=" + ",".join(sorted(issue.code for issue in critical)),
        )
    return Check(
        "configuration",
        "verified",
        "no critical issues; warnings=" + ",".join(sorted(i.code for i in warnings)),
    )


def verify_database(db: Any, store: Any) -> Check:
    try:
        ok, message = store.integrity_check()
        db.get_universe("naruto")
        return Check(
            "database",
            "verified" if ok else "failed",
            message if message else "integrity ok",
        )
    except Exception as exc:
        return Check("database", "unavailable", type(exc).__name__)


def verify_indexes(store: Any) -> Check:
    try:
        if hasattr(store, "_conn"):
            rows = store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            ).fetchall()
            names = {str(row["name"]) for row in rows}
        elif hasattr(store, "_db"):
            names = {
                str(info.get("name", ""))
                for collection in ("matches", "match_history", "active_player_locks")
                for info in store._db[collection].list_indexes()
            }
        else:
            return Check("indexes", "unavailable", "unsupported store")
        required = {"idx_matches_status", "idx_challenges_status"}
        missing = sorted(name for name in required if name not in names)
        return Check(
            "indexes",
            "verified" if not missing else "failed",
            "ok" if not missing else "missing=" + ",".join(missing),
        )
    except Exception as exc:
        return Check("indexes", "unavailable", type(exc).__name__)


def verify_datasets(db: Any) -> Check:
    try:
        universes = db.list_universes()
        with_prod = [
            u.universe_id
            for u in universes
            if db.get_latest_published_version(u.universe_id, kind=DatasetKind.PRODUCTION)
        ]
        return Check(
            "datasets",
            "verified" if with_prod else "failed",
            "published=" + ",".join(sorted(with_prod)),
        )
    except Exception as exc:
        return Check("datasets", "unavailable", type(exc).__name__)


def verify_assets() -> Check:
    try:
        from app.telegram.profile_card import resolve_font_paths, _get_static_layers

        primary, label, fallbacks = resolve_font_paths()
        _get_static_layers()
        if not primary or not label:
            return Check("assets", "failed", "required profile fonts unavailable")
        return Check(
            "assets",
            "verified",
            f"fonts={1 + len(fallbacks)}; profile layers loaded",
        )
    except Exception as exc:
        return Check("assets", "unavailable", type(exc).__name__)


def verify_profile_renderer() -> Check:
    try:
        from app.telegram.profile_card import PlayerCardCache

        cache = PlayerCardCache(max_entries=2)
        return Check("profile_renderer", "verified", type(cache).__name__)
    except Exception as exc:
        return Check("profile_renderer", "unavailable", type(exc).__name__)


def verify_competitive_integrity(store: Any) -> Check:
    try:
        records = store.list_match_history(limit=1000)
        result = audit_competitive_records(records)
        critical = result.severity_counts["critical"]
        return Check(
            "competitive_integrity",
            "failed" if critical else "verified",
            f"records={len(records)}; critical={critical}",
        )
    except Exception as exc:
        return Check("competitive_integrity", "unavailable", type(exc).__name__)


def build_verification_report(config: BotConfig, db: Any, store: Any) -> dict[str, Any]:
    checks = [
        verify_app_version(),
        verify_configuration(config),
        verify_database(db, store),
        verify_indexes(store),
        verify_datasets(db),
        verify_assets(),
        verify_profile_renderer(),
        verify_competitive_integrity(store),
    ]
    return {
        "tool": "production_readiness_verification",
        "read_only": True,
        "secret_values_exposed": False,
        "checks": [check.to_dict() for check in checks],
        "status": {
            "verified": sum(1 for c in checks if c.status == "verified"),
            "failed": sum(1 for c in checks if c.status == "failed"),
            "unavailable": sum(1 for c in checks if c.status == "unavailable"),
        },
    }
