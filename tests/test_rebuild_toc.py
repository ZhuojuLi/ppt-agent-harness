"""Rebuilt TOCs inherit source numbering rather than a second skeleton badge sequence."""
import re
import sys
from pathlib import Path
from typing import Any

import yaml
from pptx import Presentation
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from test_edit_routes import _runtime

from ppt_agent.deck_init import init_deck

PLAN = [{"type": "cover", "title": "成果汇报"}, {"type": "toc", "title": "汇报纲要"},
        {"type": "content", "title": "战略背景"}, {"type": "end", "title": "下一步"}]
ENTRIES = [f"{n:02d} 原稿第{n}个章节" for n in range(1, 9)]


def _source(path) -> Any:
    deck = Presentation()
    for lines in (["成果汇报"], ["汇报纲要", *ENTRIES], ["战略背景", "正文原句不变"], ["下一步"]):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for index, text in enumerate(lines):
            slide.shapes.add_textbox(Inches(1), Inches(.5 + .6 * index), Inches(8), Inches(.5)).text_frame.text = text
    deck.save(path)
    return path


def _pages(root) -> list[Any]:
    manifest = yaml.safe_load((root / "deck.pptd").read_text(encoding="utf-8"))
    return [yaml.safe_load((root / relative).read_text(encoding="utf-8")) for relative in manifest["pages"]]


def _is_toc_badge(element) -> Any:
    return re.fullmatch(r"badge-\d+(?:-num)?", element["elementId"])


def test_rebuild_toc_drops_only_template_badges_and_keeps_all_source_entries(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_DESIGN_MODE", "template")
    runtime, _ = _runtime(tmp_path, _source(tmp_path / "source.pptx"))
    configured = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle",
        "approach": "rebuild", "reason": "统一版式保留全部原文"})
    assert configured["ok"]
    # No divider pages: template skeleton otherwise supplies a four-entry TOC.
    raw_root = tmp_path / "raw"
    init_deck(raw_root, "成果汇报", PLAN, require_bookends=False)
    raw = _pages(raw_root)
    result = runtime.execute("init_deck", {"path": "rebuilt", "title": "成果汇报", "pages": PLAN})
    assert result["ok"], result
    rebuilt = _pages(tmp_path / "rebuilt")
    assert not any(_is_toc_badge(e) for e in rebuilt[1]["elements"])
    assert rebuilt[1]["elements"] == [e for e in raw[1]["elements"] if not _is_toc_badge(e)]
    for index in (0, 2, 3):
        assert rebuilt[index]["elements"] == raw[index]["elements"]
    context = runtime.execute("read_pptd", {"path": "rebuilt", "page": 2})
    assert context["ok"]
    original = [atom["source"] for atom in context["original_atoms"] if atom["kind"] == "text"]
    assert all(entry in original for entry in ENTRIES)
    assert "Preserve original visible facts" in result["rebuild_rules"]


def test_creation_toc_keeps_frozen_default_badges_and_return(tmp_path) -> None:
    runtime, state = _runtime(tmp_path, _source(tmp_path / "source.pptx"))
    state["inputs"] = []
    result = runtime.execute("init_deck", {"path": "creation", "title": "成果汇报", "pages": PLAN})
    assert result["ok"]
    # v2 free canvas: TOC starts clean with zero hardcoded badge-1..4 placeholder slots
    page = _pages(tmp_path / "creation")[1]
    assert page["pageType"] == "toc" and page["elements"] == []
    assert "rebuild_rules" not in result
    assert "original_pages" not in result
