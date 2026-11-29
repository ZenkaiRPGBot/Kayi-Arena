"""Reproducible cold/warm profile-card rendering benchmark.

Local Windows measurements; not Render Linux production capacity.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.telegram.profile_card import (
    PlayerCardCache,
    render_player_card_async,
    render_player_card_png,
)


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


def _stat(i: int) -> tuple[str, int, int, int]:
    return (f"Benchmark Player {i:02d}", 100 + i, 40 + i, i)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cold", type=int, default=12)
    parser.add_argument("--warm", type=int, default=24)
    parser.add_argument("--out", default="data/profile_render_benchmark.json")
    args = parser.parse_args()

    cold_samples: list[float] = []
    for i in range(args.cold):
        name, wins, losses, draws = _stat(i)
        start = time.perf_counter()
        render_player_card_png(name=name, wins=wins, losses=losses, draws=draws)
        cold_samples.append((time.perf_counter() - start) * 1000.0)

    cache = PlayerCardCache(max_entries=64)
    keys: list[tuple] = []
    for i in range(args.warm):
        name, wins, losses, draws = _stat(i)
        key, _ = await render_player_card_async(
            cache=cache,
            player_id=f"p{i}",
            name=name,
            wins=wins,
            losses=losses,
            draws=draws,
            avatar_bytes=None,
        )
        keys.append(key)

    warm_samples: list[float] = []
    for i, key in enumerate(keys):
        name, wins, losses, draws = _stat(i)
        start = time.perf_counter()
        await render_player_card_async(
            cache=cache,
            player_id=f"p{i}",
            name=name,
            wins=wins,
            losses=losses,
            draws=draws,
            avatar_bytes=None,
        )
        warm_samples.append((time.perf_counter() - start) * 1000.0)

    report = {
        "scope": "isolated_local_profile_render_benchmark",
        "not_render_production_capacity": True,
        "cold_render_ms": _percentiles(cold_samples),
        "warm_cache_hit_ms": _percentiles(warm_samples),
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
