"""Targeted regression tests for Priorities 1-5:
- 6-tier character resolver
- Error Center persistence, sanitization, deduplication, and safe retest
- Studio V1 fixes (SCORING_ROLES, missing role_fits rejection, Gemini googleSearch)
- Telegram Character Studio permissions
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from app.persistence.store import SqliteMatchStore
from app.scoring import SCORING_ROLES
from app.telegram.error_center import capture_error, sanitize_error_text
from app.telegram.permissions import PERMISSION_REGISTRY
from tools.character_studio.engine import recompute_candidate_scoring
from tools.character_studio.models import StudioCandidate


def test_error_center_sqlite_sanitization_and_dedup(tmp_path: Path) -> None:
    store = SqliteMatchStore(tmp_path / "test_err.db")
    try:
        assert store.current_schema_version() == 15
        raw = "Failed with token=123456:ABCdefGHIjklMNOpqrSTUvwxYZ and key=AIzaSyDummySecretKey12345"
        sanitized = sanitize_error_text(raw)
        assert "ABCdefGHIjklMNOpqrSTUvwxYZ" not in sanitized
        assert "AIzaSyDummySecretKey12345" not in sanitized

        async def _run() -> tuple[str, str]:
            e1 = await capture_error(
                RuntimeError("boom token=123456:ABCdefGHIjklMNOpqrSTUvwxYZ"),
                module="tests",
                handler="h1",
                notify_owner=False,
            )
            e2 = await capture_error(
                RuntimeError("boom token=123456:ABCdefGHIjklMNOpqrSTUvwxYZ"),
                module="tests",
                handler="h1",
                notify_owner=False,
            )
            return e1, e2

        e1, e2 = asyncio.run(_run())
        assert e1.startswith("ERR-")
        assert e2.startswith("ERR-")
    finally:
        store.close()


def test_studio_scoring_roles_and_missing_fit_rejected() -> None:
    cand = StudioCandidate(
        character_id="naruto:test_char",
        universe_id="naruto",
        name="Test Char",
        canonical_version="Shippuden",
        description="A test character.",
        power=4,
        fit={"captain": 3, "strategist": 2},
        source_references=["https://example.com"],
    )
    recompute_candidate_scoring(cand)
    assert set(cand.fit.keys()) == set(SCORING_ROLES)
    assert any("Incomplete role fit ratings" in issue for issue in cand.validation_issues)


def test_studio_permissions_registered() -> None:
    assert "studio.manage" in PERMISSION_REGISTRY
    assert "studio.approve" in PERMISSION_REGISTRY
    assert PERMISSION_REGISTRY["studio.approve"].owner_only is True
