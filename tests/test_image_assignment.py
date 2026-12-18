"""opt61: images saved by web_search/fetch_url must reach a page. A model run planned to use
candidates 1/2/4/6 and then picked ten layouts without one picture slot; the deck shipped with no image."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from PIL import Image

from ppt_agent.skills import SkillRegistry
from ppt_agent.style_packs import load_pack
from ppt_agent.tools import ToolRuntime

PACK = "brand-creative"


def _runtime(tmp_path, monkeypatch, saved=2) -> Any:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    state = {"loaded_skills": [], "saved_images": []}
    for i in range(saved):
        path = tmp_path / "deck" / "media" / f"s{i}.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (320, 200), "#888").save(path)
        state["saved_images"].append(f"deck/media/s{i}.jpg")
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None, vision=True), state, SkillRegistry(), None)


def _plan(layouts) -> list[Any]:
    kinds = {k: v["pageType"] for k, v in load_pack(PACK)["layouts"].items()}
    return [{"type": "cover" if kinds[l] == "any" and i == 0 else ("content" if kinds[l] == "any" else kinds[l]),
             "layout": l, "title": f"第{i}页"} for i, l in enumerate(layouts)]


def test_saved_images_with_no_picture_layout_get_a_reminder(tmp_path, monkeypatch) -> None:
    runtime = _runtime(tmp_path, monkeypatch)
    result = runtime.execute("init_deck", {"path": "deck", "title": "六一", "style": PACK,
                                           "pages": _plan(["free", "manifesto", "journey", "map", "closing"])})
    assert result["ok"], result
    note = result["images_unassigned"]
    assert note["saved"] == ["deck/media/s0.jpg", "deck/media/s1.jpg"]
    assert {"cover-photo", "spotlight", "work"} <= set(note["picture_layouts"])
    assert "free" in note["note"]


def test_no_reminder_when_a_layout_has_a_picture_slot_or_nothing_was_saved(tmp_path, monkeypatch) -> None:
    runtime = _runtime(tmp_path, monkeypatch)
    result = runtime.execute("init_deck", {"path": "deck", "title": "六一", "style": PACK,
                                           "pages": _plan(["cover-photo", "manifesto", "journey", "closing"])})
    assert result["ok"] and "images_unassigned" not in result
    runtime = _runtime(tmp_path / "b", monkeypatch, saved=0)
    result = runtime.execute("init_deck", {"path": "deck", "title": "六一", "style": PACK,
                                           "pages": _plan(["free", "manifesto", "journey", "closing"])})
    assert result["ok"] and "images_unassigned" not in result
