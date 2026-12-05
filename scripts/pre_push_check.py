"""Lightweight pre-push verification script for Kayi Arena."""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MODULES_TO_IMPORT = (
    "app.persistence.store",
    "app.persistence.mongo_store",
    "app.telegram.error_center",
    "app.telegram.service",
    "app.telegram.handlers.admin",
    "app.telegram.handlers.admin_system",
    "app.telegram.handlers.admin_quick_ops",
    "app.telegram.handlers.admin_quick",
    "app.telegram.handlers.admin_media_matches",
    "app.telegram.handlers.admin_chars",
)


def main() -> int:
    for mod in MODULES_TO_IMPORT:
        importlib.import_module(mod)
    print(f"Imported {len(MODULES_TO_IMPORT)} core modules cleanly.")
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/test_priority_stabilization_and_studio.py",
            "tests/test_stabilization_regressions.py",
            "-q",
        ],
        check=False,
    )
    return int(res.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
