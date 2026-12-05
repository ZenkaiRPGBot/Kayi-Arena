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


def _check_deleted_module_refs() -> list[str]:
    bad: list[str] = []
    patterns = (
        "from app.telegram.handlers.admin_studio",
        "import app.telegram.handlers.admin_studio",
        "from tools.character_studio",
        "import tools.character_studio",
    )
    for base in (ROOT / "app", ROOT / "tests"):
        for py_file in base.rglob("*.py"):
            txt = py_file.read_text(encoding="utf-8", errors="ignore")
            if any(p in txt for p in patterns):
                bad.append(str(py_file.relative_to(ROOT)))
    return bad


def main() -> int:
    bad_refs = _check_deleted_module_refs()
    if bad_refs:
        print(f"Found references to retired Studio modules: {bad_refs}")
        return 1
    for mod in MODULES_TO_IMPORT:
        importlib.import_module(mod)
    print(f"Imported {len(MODULES_TO_IMPORT)} core modules cleanly.")
    try:
        ruff_res = subprocess.run(
            [sys.executable, "-m", "ruff", "check", "--select", "F821", "app", "tests"],
            capture_output=True,
            text=True,
            check=False,
        )
        if "No module named ruff" in (ruff_res.stderr or ""):
            print("ruff not installed; skipping F821 check.")
        elif ruff_res.returncode != 0:
            print(ruff_res.stdout or ruff_res.stderr)
            return 1
    except Exception:
        pass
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
