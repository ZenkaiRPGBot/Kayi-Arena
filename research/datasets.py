"""Authoritative Naruto dataset loader for isolated strategic gameplay research.

Loads real evaluated records without mutating production data or evaluations:
- ``naruto_60``: Initial 60 evaluated characters (``data/naruto_evaluated_60_dataset.json``).
- ``naruto_184``: Reconstructed non-Held roster (Initial 60 + Batches 003-004).
- ``naruto_236``: ``naruto_184`` + 52 Batch 005 audited evaluations.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from app.database import DEFAULT_RARITY_WEIGHTS, RARITY_SET
from app.engine import CatalogEntry
from app.scoring import (
    DatasetKind,
    DatasetManifest,
    DatasetRecord,
    GoverningVersions,
    RatingInput,
    RecordStatus,
    SCORE_1_0_CONFIG,
    SCORING_ROLES,
    build_signed_manifest,
    classify_rarity_v02,
    score_record,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True, slots=True)
class EvaluatedCharacterInfo:
    character_id: str
    name: str
    rarity: str
    power: int
    fit: Mapping[str, int]
    scores: Mapping[str, int]
    source_batch: str


@dataclass(frozen=True, slots=True)
class LoadedNarutoDataset:
    dataset_name: str
    source_files: tuple[str, ...]
    checksum_sha256: str
    characters: Mapping[str, EvaluatedCharacterInfo]
    catalog: tuple[CatalogEntry, ...]
    records_by_id: Mapping[str, DatasetRecord]
    manifest: DatasetManifest
    rarity_weights: Mapping[str, float]


def _extract_rarity(raw: dict[str, Any], power: int, fit: Mapping[str, int]) -> str:
    r = raw.get("rarity")
    if isinstance(r, str) and r in RARITY_SET:
        return r
    if isinstance(r, dict):
        fr = r.get("final_rarity") or r.get("base_rarity")
        if isinstance(fr, str) and fr in RARITY_SET:
            return fr
    return classify_rarity_v02(power=power, role_fits=fit).final_rarity


def _load_records_from_file(path: Path, batch_label: str) -> list[tuple[dict[str, Any], str]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    recs = data.get("characters", data.get("records", data.get("evaluations", [])))
    out: list[tuple[dict[str, Any], str]] = []
    for r in recs:
        if r.get("power") is None or r.get("fit") is None:
            continue
        if r.get("held") is True or str(r.get("status", "")).lower() == "held":
            continue
        out.append((r, batch_label))
    return out


def load_naruto_dataset(dataset_name: str = "naruto_184") -> LoadedNarutoDataset:
    """Load an authoritative Naruto evaluation dataset by name."""
    if dataset_name not in {"naruto_60", "naruto_184", "naruto_236"}:
        raise ValueError(f"Unsupported dataset_name: {dataset_name!r}")

    files: list[tuple[Path, str]] = [
        (REPO_ROOT / "data/naruto_evaluated_60_dataset.json", "initial_60"),
    ]
    if dataset_name in {"naruto_184", "naruto_236"}:
        files.append((REPO_ROOT / "data/naruto_expansion_003_004_evaluated_dataset.json", "batches_003_004"))
    if dataset_name == "naruto_236":
        files.append((REPO_ROOT / "data/naruto_batch_005_audited_evaluations.json", "batch_005"))

    by_id: dict[str, EvaluatedCharacterInfo] = {}
    h = hashlib.sha256()
    for fp, label in files:
        h.update(fp.read_bytes())
        for raw, batch in _load_records_from_file(fp, label):
            cid = str(raw["character_id"]).strip()
            if not cid or cid in by_id:
                continue
            scored = score_record(
                RatingInput(character_id=cid, power=int(raw["power"]), fit=raw["fit"]),
                SCORE_1_0_CONFIG,
            )
            rar = _extract_rarity(raw, scored.power, scored.fit)
            by_id[cid] = EvaluatedCharacterInfo(
                character_id=cid,
                name=str(raw.get("name") or raw.get("catalogue_name") or cid),
                rarity=rar,
                power=scored.power,
                fit=scored.fit,
                scores=scored.scores,
                source_batch=batch,
            )

    ordered_ids = sorted(by_id.keys())
    catalog = tuple(CatalogEntry(character_id=cid, rarity_id=by_id[cid].rarity) for cid in ordered_ids)
    records_by_id = {
        cid: DatasetRecord(
            character_id=cid,
            power=by_id[cid].power,
            fit=dict(by_id[cid].fit),
            scores=dict(by_id[cid].scores),
            status=RecordStatus.APPROVED,
            revision_ref=f"research-{dataset_name}",
            scoring_version=SCORE_1_0_CONFIG.version,
        )
        for cid in ordered_ids
    }
    manifest = build_signed_manifest(
        dataset_version=f"{dataset_name}-lab",
        kind=DatasetKind.PRODUCTION,
        config=SCORE_1_0_CONFIG,
        records=tuple(records_by_id[cid] for cid in ordered_ids),
        governing_versions=GoverningVersions(
            universe_policy_version="UP-1.0",
            anchor_set_version="ANCHOR-1.0",
            calibration_set_version="CAL-1.0",
        ),
        created_at="2026-11-29T00:00:00Z",
    )
    return LoadedNarutoDataset(
        dataset_name=dataset_name,
        source_files=tuple(str(fp.relative_to(REPO_ROOT)).replace("\\", "/") for fp, _ in files),
        checksum_sha256=h.hexdigest()[:16],
        characters=MappingProxyType(by_id),
        catalog=catalog,
        records_by_id=MappingProxyType(records_by_id),
        manifest=manifest,
        rarity_weights=MappingProxyType(dict(DEFAULT_RARITY_WEIGHTS)),
    )
