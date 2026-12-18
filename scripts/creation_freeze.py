#!/usr/bin/env python3
"""Creation-chain freeze check: edit-chain changes must not silently drift creation prompts or assets."""
import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "ppt_agent"
BASELINE = ROOT / "tests" / "creation_freeze.json"
SKILL = "skills/ppt-maker"

FROZEN_FILES = [
    "deck_init.py",
    f"{SKILL}/references/create.md",
    f"{SKILL}/references/design.md",
    f"{SKILL}/scripts/starter.py",
    *sorted(str(p.relative_to(PKG)) for p in (PKG / SKILL / "assets").rglob("*") if p.is_file()),
]
SHARED_FILES = [
    "agent.py", "tools.py", "pptd.py", "render_checks.py", "presentation.py", "provider.py",
    "pptd_backend/pptd.py", "pptd_backend/convert.py", "pptd_backend/render.py",
    "pptd_backend/diagnostics.py", "web_search.py",
    f"{SKILL}/SKILL.md", f"{SKILL}/references/pptd.md", f"{SKILL}/references/review.md",
    f"{SKILL}/references/native-pptx.md",
]


def sha(data) -> Any:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def snapshot() -> dict[str, Any]:
    sys.path.insert(0, str(ROOT))
    from ppt_agent.agent import CREATION_SYSTEM, active_tools
    tools = active_tools({})
    return {
        "frozen": {
            **{f: sha((PKG / f).read_bytes()) for f in FROZEN_FILES},
            "<creation system prompt>": sha(CREATION_SYSTEM),
            "<creation tool schemas>": sha(json.dumps(tools, ensure_ascii=False, sort_keys=True)),
        },
        "shared": {f: sha((PKG / f).read_bytes()) for f in SHARED_FILES},
    }


def diff(old, new) -> Any:
    return sorted(k for k in old.keys() | new.keys() if old.get(k) != new.get(k))


def main() -> Any:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--label", default="public-v1")
    args = parser.parse_args()
    current = snapshot()
    if args.write:
        BASELINE.write_text(json.dumps({"baseline": args.label, **current}, ensure_ascii=False, indent=1) + "\n")
        print(f"wrote {BASELINE} ({len(current['frozen'])} frozen, {len(current['shared'])} shared)")
        return 0
    base = json.loads(BASELINE.read_text())
    frozen, shared = diff(base["frozen"], current["frozen"]), diff(base["shared"], current["shared"])
    print(json.dumps({"baseline": base["baseline"], "frozen_changed": frozen,
                      "shared_changed_needs_create_replay": shared}, ensure_ascii=False, indent=1))
    return 1 if frozen else 0


if __name__ == "__main__":
    raise SystemExit(main())
