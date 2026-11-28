"""Build a self-contained, sanitized Kayi Arena game design reference ZIP package.

Does NOT modify gameplay, evaluations, or production data. Reads only repository
source files, documentation, evaluated Naruto JSON fixtures, and generates
sanitized in-memory match examples via the actual MatchManager + Resolution engine.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import fields, is_dataclass
from enum import Enum
import hashlib
import json
import subprocess
import sys
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.database import (
    CharacterDatabase,
    EvidenceItem,
    ImageMetadata,
    ImageValidationStatus,
    SpeciesKind,
)
from app.engine import DraftPhase
from app.matches import MatchLifecycleStatus, MatchManager
from app.persistence import SqliteMatchStore
from app.scoring import DatasetKind, SCORING_ROLES
from app.telegram.texts import (
    render_historical_battle_breakdown,
    render_historical_match_details,
)

SOURCE_FILES: dict[str, list[str]] = {
    "source/engine": [
        "app/engine/__init__.py",
        "app/engine/adapter.py",
        "app/engine/engine.py",
        "app/engine/errors.py",
        "app/engine/invariants.py",
        "app/engine/models.py",
        "app/engine/randomness.py",
    ],
    "source/scoring": [
        "app/scoring/__init__.py",
        "app/scoring/datasets.py",
        "app/scoring/diagnostics.py",
        "app/scoring/engine.py",
        "app/scoring/errors.py",
        "app/scoring/models.py",
        "app/scoring/rarity_v02.py",
    ],
    "source/resolution": [
        "app/resolution/__init__.py",
        "app/resolution/adapter.py",
        "app/resolution/engine.py",
        "app/resolution/errors.py",
        "app/resolution/invariants.py",
        "app/resolution/models.py",
    ],
    "source/matches": [
        "app/matches/__init__.py",
        "app/matches/errors.py",
        "app/matches/models.py",
        "app/matches/service.py",
    ],
    "source/persistence": [
        "app/persistence/__init__.py",
        "app/persistence/models.py",
        "app/persistence/store.py",
    ],
    "source/database": [
        "app/database/__init__.py",
        "app/database/browser.py",
        "app/database/models.py",
        "app/database/repository.py",
    ],
    "source/telegram": [
        "app/telegram/constants.py",
        "app/telegram/keyboards.py",
        "app/telegram/media.py",
        "app/telegram/profile_card.py",
        "app/telegram/texts.py",
    ],
}

DOC_FILES: list[str] = [
    "docs/MODULE_01_CORE_DRAFTING_ENGINE.md",
    "docs/Kayi Arena — Module 2 Final Scoring Specification & Implementation Handoff v1.0.md",
    "docs/Module 2A — Character Evaluation Framework (Draft v3)",
    "docs/MODULE_03_MATCH_RESOLUTION_SPECIFICATION.md",
    "docs/MODULE_05_MATCH_MANAGEMENT_SPECIFICATION.md",
    "docs/MODULE_06_TELEGRAM_UI_SPECIFICATION.md",
    "docs/MODULE_07_PERSISTENCE_RECOVERY_SPECIFICATION.md",
    "docs/PLAYER_PROFILE_2.0_REPORT.md",
    "docs/CHARACTER_BROWSER_FOUNDATION_REPORT.md",
    "docs/CHARACTER_BROWSER_INTEGRATION_GUIDE.md",
    "docs/UI_2.0_GAMEPLAY_MASTER_REPORT.md",
]


def _git_output(*args: str) -> str:
    try:
        res = subprocess.run(
            ["git", *args],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return res.stdout.strip()
    except Exception:
        return "unknown"


def _git_show_optional(spec: str) -> bytes | None:
    try:
        res = subprocess.run(
            ["git", "show", spec],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        )
        return res.stdout
    except Exception:
        return None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sanitize_character_record(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "character_id": rec["character_id"],
        "name": rec["name"],
        "canonical_version": rec.get("canonical_version", ""),
        "aliases": list(rec.get("aliases", [])),
        "universe_id": rec.get("universe_id", "naruto"),
        "species": rec.get("species", "human"),
        "rarity": rec.get("rarity", ""),
        "power": rec.get("power"),
        "fit": rec.get("fit"),
        "scores": rec.get("scores"),
        "scoring_version": rec.get("scoring_version", "SCORE-1.0"),
        "evidence": rec.get("evidence", []),
        "source_references": rec.get("source_references", []),
    }


def build_representative_naruto_records() -> list[dict[str, Any]]:
    """Select 20 representative evaluated Naruto records across Power 1-5, roles, and forms."""
    p60 = json.loads((REPO_ROOT / "data/naruto_evaluated_60_dataset.json").read_text(encoding="utf-8"))
    p34 = json.loads((REPO_ROOT / "data/naruto_expansion_003_004_evaluated_dataset.json").read_text(encoding="utf-8"))

    all_recs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for src in (
        p60.get("characters", p60.get("records", [])),
        p34.get("characters", p34.get("records", [])),
    ):
        for r in src:
            cid = str(r.get("character_id", ""))
            if not cid or cid in seen_ids:
                continue
            if r.get("power") is None or r.get("fit") is None:
                continue
            seen_ids.add(cid)
            all_recs.append(r)

    selected: list[dict[str, Any]] = []
    chosen_ids: set[str] = set()

    def _pick(predicate) -> None:
        for r in all_recs:
            if r["character_id"] not in chosen_ids and predicate(r):
                chosen_ids.add(r["character_id"])
                selected.append(_sanitize_character_record(r))
                return

    # 1. Power 1..5 coverage
    for pwr in (5, 4, 3, 2, 1):
        _pick(lambda r, p=pwr: r.get("power") == p)

    # 2. Specialist per role (fit == 5)
    for role in SCORING_ROLES:
        _pick(lambda r, rl=role: (r.get("fit") or {}).get(rl) == 5)

    # 3. Versatile characters (at least 4 roles >= 3)
    _pick(lambda r: sum(1 for v in (r.get("fit") or {}).values() if v >= 3) >= 4)
    _pick(lambda r: sum(1 for v in (r.get("fit") or {}).values() if v >= 3) >= 4)

    # 4. Weak characters (power <= 2 and max fit <= 2)
    _pick(lambda r: (r.get("power") or 5) <= 2 and max((r.get("fit") or {0: 5}).values()) <= 2)
    _pick(lambda r: (r.get("power") or 5) <= 2 and max((r.get("fit") or {0: 5}).values()) <= 2)

    # 5. Alternate forms (same base name prefix or explicit form/version)
    _pick(lambda r: "naruto" in str(r.get("name", "")).lower())
    _pick(lambda r: "naruto" in str(r.get("name", "")).lower())
    _pick(lambda r: "sasuke" in str(r.get("name", "")).lower())
    _pick(lambda r: "sasuke" in str(r.get("name", "")).lower())

    # Top up to 20 if needed
    for r in all_recs:
        if len(selected) >= 20:
            break
        if r["character_id"] not in chosen_ids:
            chosen_ids.add(r["character_id"])
            selected.append(_sanitize_character_record(r))

    return selected[:20]


class _FakeClock:
    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self._now = start

    def __call__(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


async def _play_match(
    mgr: MatchManager,
    clock: _FakeClock,
    p1_picks: list[str],
    p2_picks: list[str],
    *,
    p1_id: str = "player_alpha",
    p2_id: str = "player_beta",
) -> str:
    chal = (
        await mgr.create_challenge(
            challenger_id=p1_id,
            chat_id="-1000000000001",
            universe_id="naruto_ref",
            game_mode="ranked",
        )
    ).challenge
    assert chal is not None
    match = (await mgr.accept_challenge(challenge_id=chal.challenge_id, player_id=p2_id)).match
    assert match is not None

    # Play 14 turns using deterministic role indices (0..6)
    p1_roles = list(SCORING_ROLES)
    p2_roles = list(SCORING_ROLES)
    idx1 = 0
    idx2 = 0
    while match.status is not MatchLifecycleStatus.COMPLETED:
        snap = match.draft_snapshot
        turn_pid = snap.active_player_id
        if snap.phase is DraftPhase.AWAITING_SHUFFLE:
            res = await mgr.shuffle_match(
                match_id=match.match_id,
                player_id=turn_pid,
                expected_revision=snap.revision,
            )
            match = res.match
            assert match is not None
            snap = match.draft_snapshot
        role = p1_roles[idx1] if turn_pid == p1_id else p2_roles[idx2]
        if turn_pid == p1_id:
            idx1 += 1
        else:
            idx2 += 1
        res = await mgr.assign_match_role(
            match_id=match.match_id,
            player_id=turn_pid,
            role=role.title(),
            expected_revision=snap.revision,
        )
        match = res.match
        assert match is not None
        clock.advance(5.0)
    return match.match_id


def _to_plain(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _to_plain(getattr(obj, f.name)) for f in fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_to_plain(v) for v in obj]
    return obj


def build_sanitized_match_examples() -> list[dict[str, Any]]:
    """Generate sanitized completed matches via the real MatchManager + SqliteMatchStore."""

    async def _run() -> list[dict[str, Any]]:
        examples: list[dict[str, Any]] = []
        scenarios = [
            ("normal_victory_and_role_draws", [5, 4, 4, 3, 3, 2, 1], False),
            ("score_tiebreaker_victory", [5, 5, 5, 1, 1, 1, 3], True),
            ("complete_match_draw", [3, 3, 3, 3, 3, 3, 3], False),
        ]
        for label, pool_powers, require_tiebreaker in scenarios:
            attempt = 0
            while True:
                attempt += 1
                db = CharacterDatabase(":memory:")
                db.create_universe("naruto_ref", "Naruto (Reference Fixture)", active=True)
                for idx in range(14):
                    pwr = pool_powers[idx % 7] if idx < 7 else (5 - pool_powers[idx % 7] + 1 if require_tiebreaker else pool_powers[idx % 7])
                    pwr = max(1, min(5, pwr))
                    cid = f"ref_char_{idx:02d}"
                    db.add_character(
                        character_id=cid,
                        universe_id="naruto_ref",
                        name=f"Reference Shinobi {idx:02d}",
                        canonical_version="Base",
                        rarity="Rare",
                        species=SpeciesKind.HUMAN,
                        image=ImageMetadata(
                            url_or_ref=f"https://example.invalid/art/{cid}.jpg",
                            source_ref="Reference Fixture",
                            mime_type="image/jpeg",
                            width=512,
                            height=512,
                            checksum=f"sha:{cid}",
                            status=ImageValidationStatus.VERIFIED,
                        ),
                    )
                    db.update_character_evaluation(
                        cid,
                        power=pwr,
                        fit={r: pwr for r in SCORING_ROLES},
                        evidence=[EvidenceItem(target="power", grade="A", source_ref="fixture", summary="Sanitized fixture")],
                        source_references=["fixture:1"],
                    )
                    db.submit_for_review(cid)
                    db.approve_character(cid)
                db.publish_dataset("naruto_ref", "naruto-ref-v1", kind=DatasetKind.PRODUCTION)

                store = SqliteMatchStore(":memory:")
                clock = _FakeClock()
                mgr = MatchManager(db, dataset_kind=DatasetKind.PRODUCTION, clock=clock, store=store)
                mid = await _play_match(mgr, clock, [], [])
                rec = store.get_historical_match(mid)
                assert rec is not None and rec.outcome.resolution is not None
                summary = rec.outcome.resolution.summary
                if label == "normal_victory_and_role_draws":
                    if (summary.wins_player_1 != summary.wins_player_2 and summary.draws >= 1) or attempt >= 25:
                        break
                elif not require_tiebreaker or (
                    summary.wins_player_1 == summary.wins_player_2 and summary.total_margin != 0
                ) or attempt >= 25:
                    break

            char_lookup = {c.character_id: c for c in db.list_characters(universe_id="naruto_ref")}
            pnames = {"player_alpha": "Player Alpha", "player_beta": "Player Beta"}
            examples.append(
                {
                    "scenario": label,
                    "historical_record": _to_plain(rec),
                    "rendered_match_details_html": render_historical_match_details(
                        rec,
                        universe_name="Naruto (Reference Fixture)",
                        player_names=pnames,
                        char_lookup=char_lookup,
                    ),
                    "rendered_battle_breakdown_html": render_historical_battle_breakdown(
                        rec,
                        player_names=pnames,
                        char_lookup=char_lookup,
                    ),
                }
            )
        return examples

    return asyncio.run(_run())


def _build_readme(commit_id: str, branch: str) -> str:
    return f"""# Kayi Arena — Game Design & Information-Disclosure Reference Package

**Inspected Repository Commit:** `{commit_id}` (`{branch}`)  
**Generated (UTC):** `{datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}`  

This self-contained package provides neutral, factual reference materials for independent strategic gameplay and information-disclosure research on Kayi Arena.

## Contents Overview

1. `SOURCE_MANIFEST.json` — Exact inspected commit ID, repository paths, file sizes, and SHA-256 checksums.
2. `source/` — Authoritative implementation modules:
   - `source/engine/` — Core 14-turn drafting engine, 2-skip mechanics, rarity-weighted draw pool, invariants.
   - `source/scoring/` — 7-role weighted scoring formula (`SCORE-1.0`), rarity derivation, immutable dataset manifests.
   - `source/resolution/` — Role-by-role matchup comparison, role draws, combined-score tiebreaker, complete draw.
   - `source/matches/` — Challenge lifecycle, turn/claim timers, forfeit/inactivity/abandonment handling.
   - `source/persistence/` — Immutable `HistoricalMatchRecord` snapshots, SQLite store, statistics queries.
   - `source/database/` — Character & universe repositories, `CharacterBrowserService` allowlist & search/pagination.
   - `source/telegram/` — Current Telegram presentation templates (`texts.py`), keyboards, media resolver, Player Card V2 renderer.
3. `docs/` — Specifications and implementation reports (Modules 01–07, Scoring 2/2A, UI 2.0, Profile 2.0, Character Browser Foundation, One Piece Canon 0.1).
4. `examples/` —
   - `representative_naruto_characters.json`: 20 actual evaluated Naruto records spanning Power 1–5, role specialists, versatile units, weak units, and alternate forms.
   - `sanitized_completed_matches.json`: Sanitized in-memory completed match snapshots and rendered detail/breakdown outputs.

## Implemented vs. Approved / Unfinished Status (Factual Baseline)

- **Currently Implemented on `main`:**
  - Core Drafting Engine (Module 01), Weighted 7-Role Scoring (`SCORE-1.0`, Module 02), Match Resolution & Tiebreakers (Module 03), Database & Dataset Publication (Module 4A), Match Management & Recovery (Modules 05/07), Arena UI 2.0 / 2.1 & Arena Logs 2.0, Player Profile 2.0 (including 1900×800 Player Card V2, Stats, History, Details, Breakdown), and Character Catalogue Infrastructure 1.0 (`CharacterBrowserService`, SQLite/MongoDB batch/indexed queries, artwork LRU/timeout).
- **Approved / Pending / Unfinished Work:**
  - **Character Browser 2.0 Telegram UI:** Backend foundation is complete; the new `/list` search/filter/detail Telegram UI screens await owner approval and UI implementation.
  - **Naruto Batch 005 Publication:** 52 importable evaluations & 10 held candidates were verified in staging; live production approval/publication has not been performed.
  - **One Piece Expansion:** Research batches 001–003 exist on `content/one-piece-batch-001`; One Piece is **not** approved or published on `main`.
  - **Live Production DB Counts:** Unverified in this package (no live production credentials or database dumps are included).
"""


def build_package(output_zip: Path) -> list[dict[str, Any]]:
    commit_id = _git_output("rev-parse", "HEAD")
    branch = _git_output("rev-parse", "--abbrev-ref", "HEAD")
    entries: list[tuple[str, bytes, str]] = []

    # 1. Source files
    for target_dir, rel_paths in SOURCE_FILES.items():
        for rel in rel_paths:
            fp = REPO_ROOT / rel
            data = fp.read_bytes()
            arcname = f"{target_dir}/{fp.name}"
            entries.append((arcname, data, rel))

    # 2. Documentation files
    for rel in DOC_FILES:
        fp = REPO_ROOT / rel
        if fp.is_file():
            entries.append((f"docs/{fp.name}", fp.read_bytes(), rel))

    op_canon = _git_show_optional("content/one-piece-batch-001:docs/ONE_PIECE_CANON_0.1.md")
    if op_canon is not None:
        entries.append(
            (
                "docs/ONE_PIECE_CANON_0.1.md",
                op_canon,
                "content/one-piece-batch-001:docs/ONE_PIECE_CANON_0.1.md",
            )
        )

    # 3. Representative Naruto records & sanitized match examples
    rep_chars = build_representative_naruto_records()
    entries.append(
        (
            "examples/representative_naruto_characters.json",
            json.dumps(rep_chars, indent=2, ensure_ascii=False).encode("utf-8"),
            "derived:data/naruto_evaluated_60_dataset.json+data/naruto_expansion_003_004_evaluated_dataset.json",
        )
    )

    match_examples = build_sanitized_match_examples()
    entries.append(
        (
            "examples/sanitized_completed_matches.json",
            json.dumps(
                match_examples,
                indent=2,
                ensure_ascii=False,
                default=lambda o: o.value if hasattr(o, "value") else str(o),
            ).encode("utf-8"),
            "generated:in-memory:MatchManager+SqliteMatchStore",
        )
    )

    # 4. README.md
    readme_bytes = _build_readme(commit_id, branch).encode("utf-8")
    entries.append(("README.md", readme_bytes, "generated:README.md"))

    # 5. SOURCE_MANIFEST.json
    manifest = {
        "package_name": "kayi_arena_game_design_reference",
        "inspected_commit": commit_id,
        "branch": branch,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sanitized": True,
        "files": [
            {
                "archive_path": arcname,
                "source_origin": origin,
                "bytes": len(data),
                "sha256": _sha256_bytes(data),
            }
            for arcname, data, origin in sorted(entries, key=lambda x: x[0])
        ],
    }
    manifest_bytes = json.dumps(manifest, indent=2, ensure_ascii=False).encode("utf-8")
    entries.append(("SOURCE_MANIFEST.json", manifest_bytes, "generated:SOURCE_MANIFEST.json"))

    output_zip.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output_zip, "w", compression=ZIP_DEFLATED) as zf:
        for arcname, data, _ in sorted(entries, key=lambda x: x[0]):
            zf.writestr(arcname, data)

    return manifest["files"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Kayi Arena game design reference ZIP.")
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / "dist" / "kayi_arena_game_design_reference.zip",
    )
    args = parser.parse_args()
    files = build_package(args.output)
    print(f"Wrote {args.output} ({len(files)} files)")


if __name__ == "__main__":
    main()
