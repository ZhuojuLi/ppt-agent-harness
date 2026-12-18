"""Root pytest configuration: sys.path bootstrap and clean teardown of RSI scratch folders."""
from __future__ import annotations

import shutil
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
for _extra in (ROOT, ROOT / "rsi", ROOT / "scripts", ROOT / "tests"):
    _path_str = str(_extra)
    if _path_str not in sys.path:
        sys.path.insert(0, _path_str)


@pytest.fixture(scope="session", autouse=True)
def _cleanup_rsi_scratch_dirs() -> Iterator[None]:
    """Ensure tests writing under rsi/artifacts or rsi/exports leave a clean git working tree."""
    scratch_roots = [ROOT / "rsi" / "artifacts", ROOT / "rsi" / "exports"]
    before = {
        sr: ({p for p in sr.iterdir()} if sr.exists() else None)
        for sr in scratch_roots
    }
    yield
    for sr in scratch_roots:
        if not sr.exists():
            continue
        prev = before[sr]
        if prev is None:
            shutil.rmtree(sr, ignore_errors=True)
        else:
            for item in list(sr.iterdir()):
                if item not in prev:
                    if item.is_dir():
                        shutil.rmtree(item, ignore_errors=True)
                    else:
                        item.unlink(missing_ok=True)
            if not any(sr.iterdir()):
                sr.rmdir()
