"""opt31 flow: accepted shape.content.text must survive edit export as native text."""
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pptx import Presentation
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.pptd import render_project
from ppt_agent.pptd_backend.convert import convert_pptx


def _project(tmp_path) -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * 12700, 540 * 12700
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(60 * 12700, 30 * 12700, 600 * 12700, 40 * 12700).text = "采购审核"
    deck.save(tmp_path / "source.pptx")
    root = tmp_path / "deck"
    convert_pptx(tmp_path / "source.pptx", root)
    page_file = next((root / "pages").glob("*.page"))
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    page["elements"].extend([
        {"elementId": "review", "elementType": "shape", "shapeName": "roundRect",
         "bounds": [100, 150, 400, 100], "rotation": 5,
         "fill": {"color": "#EEEEEE"}, "border": {"color": "#114422", "width": 1.5},
         "content": {"text": "采购组与法务组均完成\n再汇总采购方案", "fontSize": 20,
                     "fontFamily": "Noto Sans CJK SC", "color": "#114422", "bold": True,
                     "align": ["center", "middle"], "wrap": False, "lineHeight": 1.2}},
        {"elementId": "rich-review", "elementType": "shape", "shapeName": "rect",
         "bounds": [100, 300, 400, 100], "fill": {"color": "#FFFFFF"},
         "content": {"text": "原有富文本", "align": ["left", "bottom"],
                     "frame": {"marginLeft": 8, "autoSize": 0},
                     "paragraphs": [{"runs": [
                         {"text": "原有", "fontSize": 18, "color": "#000000"},
                         {"text": "富文本", "fontSize": 22, "color": "#114422", "bold": True}]}]}},
        {"elementId": "decoration", "elementType": "shape", "shapeName": "rect",
         "bounds": [600, 150, 100, 100], "fill": {"color": "#EEEEEE"}},
    ])
    page_file.write_text(yaml.safe_dump(page, allow_unicode=True), encoding="utf-8")
    return root


def _shapes(pptx) -> dict[str, Any]:
    return {shape.name: shape for shape in Presentation(pptx).slides[0].shapes}


@pytest.mark.parametrize("mode", [{"editing": True}, {"page_labels_only": True}],
                         ids=["keep-layout-edit", "rebuild-edit"])
def test_edit_export_keeps_plain_text_inside_its_native_shape(tmp_path, mode) -> None:
    root = _project(tmp_path)
    original = {p: p.read_bytes() for p in root.rglob("*.page")}
    result = render_project(root, tmp_path / "out", **mode)
    assert result["ok"], result
    shapes = _shapes(result["pptx"])
    shape = shapes["PPTD:review:0"]
    assert shape.text == "采购组与法务组均完成\n再汇总采购方案"
    assert shape.rotation == 5
    assert str(shape.fill.fore_color.rgb) == "EEEEEE"
    assert str(shape.line.color.rgb) == "114422"
    frame = shape.text_frame
    assert frame.vertical_anchor == MSO_ANCHOR.MIDDLE
    assert frame.word_wrap is False
    assert len(frame.paragraphs) == 2
    for paragraph in frame.paragraphs:
        assert paragraph.alignment == PP_ALIGN.CENTER
        assert paragraph.line_spacing == pytest.approx(1.2)
        assert paragraph.runs[0].font.size.pt == 20
        assert paragraph.runs[0].font.bold
        assert str(paragraph.runs[0].font.color.rgb) == "114422"
    assert sum(s.text.count("再汇总采购方案") for s in shapes.values() if s.has_text_frame) == 1
    assert {p: p.read_bytes() for p in original} == original


@pytest.mark.parametrize("mode", [{}, {"editing": True}, {"page_labels_only": True}],
                         ids=["frozen-creation", "keep-layout-edit", "rebuild-edit"])
def test_rich_text_and_empty_shapes_keep_existing_export_behavior(tmp_path, mode) -> None:
    result = render_project(_project(tmp_path), tmp_path / "out", **mode)
    assert result["ok"], result
    shapes = _shapes(result["pptx"])
    rich = shapes["PPTD:rich-review:0"]
    assert rich.text == "原有富文本"
    assert rich.text_frame.margin_left.pt == 8
    assert rich.text_frame.vertical_anchor == MSO_ANCHOR.BOTTOM
    runs = rich.text_frame.paragraphs[0].runs
    assert [(r.text, r.font.size.pt, bool(r.font.bold)) for r in runs] == [
        ("原有", 18, False), ("富文本", 22, True)]
    assert shapes["PPTD:decoration:0"].text == ""
    assert shapes["PPTD:review:0"].text == "采购组与法务组均完成\n再汇总采购方案"
