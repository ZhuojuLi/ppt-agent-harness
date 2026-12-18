"""Creation chain is frozen at 1.5: edit-chain work must not change what creation mode sees."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("creation_freeze", ROOT / "scripts" / "creation_freeze.py")
freeze = importlib.util.module_from_spec(spec)
spec.loader.exec_module(freeze)


def test_creation_assets_and_prompt_unchanged() -> None:
    base = json.loads(freeze.BASELINE.read_text())
    changed = freeze.diff(base["frozen"], freeze.snapshot()["frozen"])
    assert not changed, (f"creation chain frozen at {base['baseline']}; changed: {changed}. "
                         "Gate the change behind edit mode, or re-baseline on purpose with --write.")
