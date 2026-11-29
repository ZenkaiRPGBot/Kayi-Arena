"""Reproducible isolated performance probe for Kayi Arena.

These are synthetic, isolated measurements. They are not live production
capacity measurements.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.competitive import demo_records
from app.persistence.models import summarize_player_records
from app.database import (
    CharacterBrowserService,
    CharacterDatabase,
    ImageMetadata,
    ImageValidationStatus,
    SpeciesKind,
)
from app.engine import CatalogEntry, SeededDrawSource, assign_role, shuffle, start_draft
from app.matches import MatchManager
from app.persistence import SqliteMatchStore
from app.scoring import SCORING_ROLES, DatasetKind
from app.telegram.profile_card import PlayerCardCache, render_player_card_async


def _percentiles(samples: list[float]) -> dict[str, float]:
    if not samples:
        return {"count": 0, "p50": 0.0, "p95": 0.0, "p99": 0.0, "max": 0.0}
    ordered = sorted(samples)
    return {
        "count": float(len(ordered)),
        "p50": round(ordered[len(ordered) // 2], 3),
        "p95": round(ordered[min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))], 3),
        "p99": round(ordered[min(len(ordered) - 1, int(0.99 * (len(ordered) - 1)))], 3),
        "max": round(ordered[-1], 3),
    }


async def _time_calls(fn: Callable[[int], Any], count: int) -> dict[str, float]:
    samples: list[float] = []
    for index in range(count):
        start = time.perf_counter()
        result = fn(index)
        if inspect.isawaitable(result):
            await result
        samples.append((time.perf_counter() - start) * 1000.0)
    return _percentiles(samples)


def _seed_db(db: CharacterDatabase, count: int = 200) -> None:
    db.create_universe("naruto", "Naruto", active=True)
    rarities = ("Common", "Uncommon", "Rare", "Epic", "Legendary")
    for i in range(count):
        cid = f"naruto_perf_{i:04d}"
        db.add_character(
            character_id=cid,
            universe_id="naruto",
            name=f"Perf Ninja {i:04d}",
            species=SpeciesKind.HUMAN,
            rarity=rarities[i % len(rarities)],
            power=(i % 5) + 1,
            fit={role: ((i + idx) % 5) + 1 for idx, role in enumerate(SCORING_ROLES)},
            canonical_version="perf-v1",
            image=ImageMetadata(url_or_ref=f"https://example.com/{cid}.png", status=ImageValidationStatus.VERIFIED),
        )
        db.submit_for_review(cid)
        db.approve_character(cid)
    db.publish_dataset("naruto", "naruto-perf-v1", kind=DatasetKind.PRODUCTION)


async def _draft_once(index: int, catalog: tuple[CatalogEntry, ...]) -> None:
    draw = SeededDrawSource(seed=1000 + index)
    snap = start_draft(
        match_id=f"perf-{index}",
        players=(f"p{index}a", f"p{index}b"),
        universe_id="naruto",
        mode="ranked",
        catalog=catalog,
        rarity_weights={"Common": 30.0, "Uncommon": 30.0, "Rare": 22.0, "Epic": 13.0, "Legendary": 5.0},
        dataset_version="perf-v1",
        draw_source=draw,
    ).snapshot
    while snap.status.value == "awaiting_shuffle" or snap.status.value == "active":
        actor = snap.active_player_id
        if actor is None:
            break
        snap = shuffle(snap, player_id=actor, expected_revision=snap.revision, draw_source=draw).snapshot
        if snap.held_character is None:
            break
        roles = snap.remaining_roles()[actor]
        snap = assign_role(snap, player_id=actor, role=roles[0], expected_revision=snap.revision).snapshot
        if snap.status.value == "completed":
            break


async def main() -> None:
    report: dict[str, Any] = {
        "scope": "isolated_synthetic_performance_probe",
        "not_live_production_capacity": True,
        "seeds": {"draw": 1000, "profile": 42},
    }

    db = CharacterDatabase(":memory:")
    _seed_db(db)
    catalog = tuple(CatalogEntry(f"naruto_perf_{i:04d}", ("Common", "Uncommon", "Rare", "Epic", "Legendary")[i % 5]) for i in range(60))
    report["concurrent_drafts_40"] = await _time_calls(lambda i: _draft_once(i, catalog), 40)

    cache = PlayerCardCache(max_entries=64)
    report["profile_renders_40"] = await _time_calls(
        lambda i: render_player_card_async(
            cache=cache,
            player_id=f"p{i}",
            name=f"Player {i}",
            wins=i,
            losses=max(0, 10 - i),
            draws=1,
            avatar_bytes=None,
        ),
        40,
    )

    browser = CharacterBrowserService(db, dataset_kind=DatasetKind.PRODUCTION)
    report["catalogue_search_100"] = await _time_calls(
        lambda i: browser.search_characters(f"Ninja {i % 20:04d}", universe_id="naruto", page_size=12),
        100,
    )

    records = []
    for i in range(100):
        records.extend(demo_records())
    report["statistics_100"] = await _time_calls(
        lambda i: summarize_player_records(records[: max(1, (i % 6) + 1) * 6], "p1"),
        100,
    )

    store_path = Path("data/perf_state.sqlite3")
    store_path.parent.mkdir(exist_ok=True)
    if store_path.exists():
        store_path.unlink()
    store = SqliteMatchStore(store_path)
    mgr = MatchManager(db, store=store)
    report["startup_reconciliation_10"] = await _time_calls(lambda _: mgr.recover_from_store(), 10)
    store.close()
    db.close()

    out = Path("data/production_performance_report.json")
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
