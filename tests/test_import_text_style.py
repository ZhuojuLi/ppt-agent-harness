"""Import preserves source run emphasis and table cell geometry without creation drift."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pptx import Presentation
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.pptd_backend.convert import _table_cell, _table_element, _text_content
from ppt_agent.pptd_backend.render import _rich_text, _table


def _text_fixture() -> Any:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    return deck, slide.shapes.add_textbox(Pt(20), Pt(20), Pt(300), Pt(180))


def test_mixed_source_runs_do_not_inherit_first_runs_emphasis() -> None:
    _, shape = _text_fixture()
    tf = shape.text_frame
    heading = tf.paragraphs[0].add_run(); heading.text = "节点标题"
    heading.font.bold = heading.font.italic = heading.font.underline = True
    body = tf.add_paragraph().add_run(); body.text = "正常副文"
    assert body.font.bold is None
    explicit = tf.add_paragraph().add_run(); explicit.text = "明确正常字重"; explicit.font.bold = False
    content = _text_content(shape, {})
    assert content["paragraphs"][1]["runs"][0]["bold"] is False
    assert content["paragraphs"][1]["runs"][0]["italic"] is False
    assert content["paragraphs"][1]["runs"][0]["underline"] is False
    output = shape._parent.add_textbox(Pt(20), Pt(220), Pt(300), Pt(180))
    _rich_text(output, content, SimpleNamespace(manifest={"theme": {}}))
    assert output.text == shape.text
    assert output.text_frame.paragraphs[0].runs[0].font.bold is True
    assert output.text_frame.paragraphs[1].runs[0].font.bold is False
    assert output.text_frame.paragraphs[1].runs[0].font.italic is False
    assert output.text_frame.paragraphs[1].runs[0].font.underline is False
    assert output.text_frame.paragraphs[2].runs[0].font.bold is False


def test_run_flags_resolve_paragraph_defaults_and_explicit_false() -> None:
    _, shape = _text_fixture()
    paragraph = shape.text_frame.paragraphs[0]
    paragraph.font.bold = paragraph.font.italic = True
    inherited = paragraph.add_run(); inherited.text = "继承段落字重"
    normal = paragraph.add_run(); normal.text = "明确正常"; normal.font.bold = normal.font.italic = False
    runs = _text_content(shape, {})["paragraphs"][0]["runs"]
    assert runs[0]["bold"] is True and runs[0]["italic"] is True
    assert runs[1]["bold"] is False and runs[1]["italic"] is False


def test_run_flags_resolve_text_level_and_layout_placeholder_defaults() -> None:
    deck, shape = _text_fixture()
    style = shape.text_frame._txBody.find(qn("a:lstStyle"))
    level = OxmlElement("a:lvl1pPr"); default = OxmlElement("a:defRPr")
    default.set("b", "1"); level.append(default); style.append(level)
    shape.text = "继承本地列表样式"
    assert _text_content(shape, {})["paragraphs"][0]["runs"][0]["bold"] is True

    slide = deck.slides.add_slide(deck.slide_layouts[1])
    placeholder = next(s for s in slide.placeholders if s.placeholder_format.idx == 1)
    layout_placeholder = next(s for s in slide.slide_layout.placeholders if s.placeholder_format.idx == 1)
    layout_placeholder.text_frame.paragraphs[0].font.bold = True
    placeholder.text = "继承版式样式"
    assert _text_content(placeholder, {})["paragraphs"][0]["runs"][0]["bold"] is True
    placeholder.text_frame.paragraphs[0].runs[0].font.bold = False
    assert _text_content(placeholder, {})["paragraphs"][0]["runs"][0]["bold"] is False


def test_imported_table_retains_tcpr_anchor_margins_and_border_order() -> None:
    source = Presentation()
    slide = source.slides.add_slide(source.slide_layouts[6])
    cell = slide.shapes.add_table(1, 1, Pt(20), Pt(20), Pt(300), Pt(100)).table.cell(0, 0)
    cell.text = "居中内容"
    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
    cell.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE
    cell.margin_left, cell.margin_right = Pt(7.2), Pt(8.4)
    cell.margin_top, cell.margin_bottom = Pt(3.6), Pt(4.8)
    cell.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER
    cell.text_frame.paragraphs[0].runs[0].font.size = Pt(14)
    imported = _table_cell(cell, {})
    element = {"bounds": [20, 20, 300, 100], "columnWidths": [1], "rowHeights": [1], "rows": [[imported]]}
    output = Presentation(); out_slide = output.slides.add_slide(output.slide_layouts[6])
    _table(out_slide, element, SimpleNamespace(manifest={"theme": {}}))
    restored = out_slide.shapes[0].table.cell(0, 0)
    assert restored.vertical_anchor == MSO_ANCHOR.MIDDLE
    assert restored.text_frame.vertical_anchor == MSO_ANCHOR.MIDDLE
    assert [getattr(restored, "margin_" + side) for side in ("left", "right", "top", "bottom")] == [Pt(7.2), Pt(8.4), Pt(3.6), Pt(4.8)]
    assert restored.text_frame.paragraphs[0].alignment == PP_ALIGN.CENTER
    assert restored.text_frame.paragraphs[0].runs[0].font.size == Pt(14)
    assert [node.tag for node in restored._tc.tcPr][:4] == [qn("a:" + name) for name in ("lnL", "lnR", "lnT", "lnB")]


def test_new_table_without_import_fields_keeps_legacy_cell_defaults() -> None:
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    _table(slide, {"bounds": [20, 20, 300, 100], "columnWidths": [1], "rowHeights": [1],
                   "rows": [[{"text": "新建内容", "align": ["center", "middle"]}]]},
           SimpleNamespace(manifest={"theme": {}}))
    cell = slide.shapes[0].table.cell(0, 0)
    assert cell.vertical_anchor is None
    assert cell.text_frame.vertical_anchor == MSO_ANCHOR.MIDDLE
    assert cell.margin_left == cell.margin_right == Pt(4)
    assert cell.margin_top == cell.margin_bottom == Pt(2)


def test_imported_table_does_not_gain_default_style_that_hides_shared_borders() -> None:
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    graphic = slide.shapes.add_table(2, 1, Pt(20), Pt(20), Pt(300), Pt(100))
    properties = graphic.table._tbl.tblPr
    source_id = properties.find(qn("a:tableStyleId"))
    properties.remove(source_id)
    for row in graphic.table.rows:
        cell = row.cells[0]
        cell.text = "表内数据"
        bottom = OxmlElement("a:lnB"); bottom.set("w", "12700")
        fill = OxmlElement("a:solidFill"); color = OxmlElement("a:srgbClr"); color.set("val", "D8D1C4")
        fill.append(color); bottom.append(fill); cell._tc.get_or_add_tcPr().append(bottom)
    imported = _table_element(graphic, {})
    imported["bounds"] = [20, 20, 300, 100]
    assert imported["sourceTableStyle"] is None
    out = Presentation(); out_slide = out.slides.add_slide(out.slide_layouts[6])
    _table(out_slide, imported, SimpleNamespace(manifest={"theme": {}}))
    restored = out_slide.shapes[0].table
    assert restored._tbl.tblPr.find(qn("a:tableStyleId")) is None
    for row in restored.rows:
        bottom = row.cells[0]._tc.tcPr.find(qn("a:lnB"))
        assert bottom.get("w") == "12700"
        assert bottom.find(qn("a:solidFill") + "/" + qn("a:srgbClr")).get("val") == "D8D1C4"
    imported["sourceTableStyle"] = "{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"
    _table(out_slide, imported, SimpleNamespace(manifest={"theme": {}}))
    assert out_slide.shapes[1].table._tbl.tblPr.find(qn("a:tableStyleId")).text == imported["sourceTableStyle"]
