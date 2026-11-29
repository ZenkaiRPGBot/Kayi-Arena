# Profile Card V2 Rendering Performance Optimization

Branch: `feature/profile-render-performance`  
Base: `main` at `c1e3929`  
Implementation commit: `a665e19`  
Prepared: 2026-11-29

## 1. Problem

The Production Reliability report measured cold profile rendering as the dominant isolated bottleneck:

- p50 3,743.391 ms
- p95 9,391.814 ms

A dedicated cold/warm benchmark on the same isolated Windows host reproduced the issue before changes:

| Metric | Before |
|---|---:|
| Cold render p50 | 5,393.269 ms |
| Cold render p95 | 6,395.400 ms |
| Cold render max | 9,186.435 ms |
| Warm cache p50 | 0.006 ms |
| Warm cache p95 | 1.837 ms |

Warm cache hits were already fast; cold rendering was the problem.

## 2. Root causes investigated

- Full-card RGBA layers and full-card Gaussian blurs for every neon path.
- Repeated font file loading and glyph probing for every text element and every fitted size.
- Gradient row-by-row construction repeated for every text element.
- Repeated icon drawing, resizing and blur.
- Avatar layer preparation repeated for every render.
- Telegram avatar bytes fetched on each profile request.
- Conservative fixed render concurrency of two.
- Default PNG compression level.

## 3. Implemented optimizations

- **Cropped neon layers:** `_neon_path` now blurs a small bounding-box layer rather than a 1900×800 layer, preserving appearance while avoiding large Gaussian blurs.
- **Font caching:** `_load_font` is LRU-cached by path/size; `_has_glyph` is LRU-cached by font/character.
- **Gradient templates:** gradient images are cached by dimensions, colors, padding and text height, then copied before alpha application.
- **Icon templates:** four stat icons are drawn once per color and reused.
- **Avatar layer cache:** prepared circular avatars are bounded to 64 entries and guarded by a lock for concurrent render workers.
- **Avatar bytes cache:** Telegram avatar downloads are cached per user ID with a 300-second TTL and bounded to 128 entries.
- **Bounded concurrency:** render concurrency is configurable via `PROFILE_RENDER_CONCURRENCY`, default 4, capped at 8.
- **PNG encoding:** lossless PNG compression level reduced from default to 3.

## 4. Appearance preservation

Rendered output was compared before and after for identical inputs:

- decoded size: 1900×800 in both cases;
- `ImageChops.difference(...).getbbox()` returned `None`;
- visual output is unchanged.

File byte size/hash differs only because of PNG compression settings, not pixels.

## 5. Cache safety and isolation

- The card cache key includes renderer version, player ID, name, wins, losses, draws and avatar hash.
- A different player with identical stats cannot reuse another player's cached card.
- Any stat change invalidates the cached card.
- Avatar bytes are cached strictly by numeric user ID; tests confirm no cross-user reuse.
- Avatar layer cache is bounded and thread-safe for off-event-loop render workers.
- No cached card can display outdated statistics because stats are part of the key.

## 6. Measured improvement

| Metric | Before | After | Improvement |
|---|---:|---:|---:|
| Cold render p50 | 5,393.269 ms | 1,438.233 ms | ~73% lower |
| Cold render p95 | 6,395.400 ms | 2,341.461 ms | ~63% lower |
| Cold render max | 9,186.435 ms | 4,095.976 ms | ~55% lower |
| Warm cache p50 | 0.006 ms | 0.007 ms | unchanged |
| Warm cache p95 | 1.837 ms | 0.009 ms | substantially lower spike |

Benchmark files:

- `data/profile_render_benchmark_before.json`
- `data/profile_render_benchmark_after.json`
- `scripts/profile_render_benchmark.py`

## 7. Validation

- Focused profile performance tests: **5 passed**
- Complete repository regression suite: **265 passed**
- CodeRabbit: multiple rounds; final review **0 findings**
- Visual pixel comparison: unchanged

## 8. Limitations

- These are isolated Windows host measurements, not Render Linux production capacity.
- Avatar bytes TTL may show a recently changed Telegram photo for up to 300 seconds; statistics remain immediately invalidated.
- PNG files are slightly larger due to faster compression level; network transfer impact should be measured on production.
- Render concurrency above the default should be validated on the deployed plan's CPU/memory limits.
- No production cache or live user data was inspected or modified.
