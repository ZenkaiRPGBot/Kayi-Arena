"""Focused tests for Kayi Character Studio V1 and Studio bundle import."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app.database import EvaluationStatus
from app.scoring import SCORING_ROLES
from tests.test_admin_foundation_2 import _setup_env
from tools.character_studio import engine as studio_engine
from tools.character_studio.providers import MockResearchProvider


@pytest.mark.asyncio
async def test_studio_research_job_dedup_scoring_export_and_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(studio_engine, "DATA_DIR", tmp_path / "studio_data")
    monkeypatch.setattr(studio_engine, "JOBS_DIR", tmp_path / "studio_data" / "jobs")
    monkeypatch.setattr(studio_engine, "CACHE_FILE", tmp_path / "studio_data" / "cache.json")

    mock = MockResearchProvider(
        responses=[
            {
                "candidates": [
                    {
                        "name": "Monkey D. Luffy",  # existing duplicate -> must be excluded
                        "canonical_version": "Wano",
                        "description": "Duplicate.",
                        "power": 5,
                        "fit": {r: 5 for r in SCORING_ROLES},
                    },
                    {
                        "name": "Vegapunk Lilith",
                        "aliases": ["Punk-02"],
                        "canonical_version": "Egghead",
                        "description": "Satellite body of Dr. Vegapunk.",
                        "abilities": ["Brain-Brain Tech"],
                        "affiliation": "Egghead",
                        "power": 3,
                        "fit": {r: 3 for r in SCORING_ROLES},
                        "evidence": [{"target": "overall", "grade": "B", "source_ref": "ch.1061", "summary": "Egghead debut"}],
                        "source_references": ["One Piece ch. 1061"],
                        "confidence": "high",
                        "artwork_urls": [],
                    },
                ]
            }
        ]
    )

    job = await studio_engine.run_research_job(
        mock, universe_id="one_piece", mode="discover_missing", batch_size=5
    )
    assert job.status == "completed"
    assert len(job.candidates) == 1
    cand = job.candidates[0]
    assert cand.name == "Vegapunk Lilith"
    assert cand.rarity in {"Common", "Uncommon", "Rare", "Epic", "Legendary"}
    assert len(cand.role_scores) == len(SCORING_ROLES)
    assert job.api_usage["requests"] == 1

    # Approve and export bundle
    cand.review_status = "approved"
    bundle_path = tmp_path / "bundle.json"
    bundle = studio_engine.export_approved_bundle(job, bundle_path)
    assert len(bundle["characters"]) == 1

    # Import into Kayi Arena DB (and verify duplicate prevention on re-import)
    from app.telegram.handlers.admin_chars import import_studio_bundle

    db, store, bot, coord = _setup_env(tmp_path, admin_ids=())
    for i in range(14):
        db.add_character(
            character_id=f"one_piece_seed_{i}",
            universe_id="one_piece",
            name=f"Seed {i}",
            aliases=(),
            canonical_version="Wano",
            rarity="Rare" if i % 2 else "Epic",
            power=3,
            fit={r: 3 for r in SCORING_ROLES},
            status=EvaluationStatus.APPROVED,
        )
    res1 = await import_studio_bundle(coord, bundle, actor_id="1001")
    assert res1["imported"] == 1
    assert res1["published_version"] is not None
    assert db.get_character_entry(cand.character_id).status is EvaluationStatus.APPROVED

    res2 = await import_studio_bundle(coord, bundle, actor_id="1001")
    assert res2["imported"] == 0
    assert res2["skipped_dups"] == 1

    await coord.shutdown()
    store.close()
    db.close()
