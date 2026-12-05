"""Shared input digest for the Attack on Titan research pipeline.

The audit, import validation and builder must agree on what "the current
dataset" means, so they all hash the same files. Each file is hashed separately
and folded in with its name so that moving bytes between files cannot produce
the same digest.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

_CORE_FILES = (
    "census.json",
    "attack_on_titan_catalogue.json",
    "attack_on_titan_evaluations.json",
    "sources/aot_wiki_census_raw.json",
)


def inputs_sha256(base: Path) -> str:
    digest = hashlib.sha256()
    for name in _CORE_FILES:
        file_digest = hashlib.sha256((base / name).read_bytes()).hexdigest()
        digest.update(f"FILE:{name}:{file_digest}\n".encode("utf-8"))
    manifest = base / "artwork_manifest.json"
    # Distinguish "no manifest" from "empty manifest".
    if manifest.exists():
        manifest_digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        digest.update(f"FILE:artwork_manifest.json:{manifest_digest}\n".encode("utf-8"))
    else:
        digest.update(b"FILE:artwork_manifest.json:ABSENT\n")
    return digest.hexdigest()
