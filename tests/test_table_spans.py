"""Merged table cells preserve their grid, visible text and native PPTX spans."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import _check_table, load_project, normalize_table
from ppt_agent.pptd_backend.render import _table, render


def _element() -> dict[str, Any]:
    return {"elementType": "table", "elementId": "table", "bounds": [30, 30, 600, 240],
            "columnWidths": [0.25] * 4, "rowHeights": [0.25] * 4,
            "rows": [[{"text": ""} for _ in range(4)] for _ in range(4)]}


def test_span_defaults_leave_unmerged_cells_and_output_unchanged() -> None:
    element = _element()
    element["rows"][0][0]["text"] = "未合并"
    original = copy.deepcopy(element)
    normalized = normalize_table(element)
    assert normalized["rows"] == original["rows"]
    assert element == original
    assert not _check_table(normalized, 1)

    def native_xml(source) -> Any:
        deck = Presentation()
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        _table(slide, source, SimpleNamespace(manifest={"theme": {}}))
        return slide.shapes[0]._element.xml

    defaults = copy.deepcopy(element)
    for row in defaults["rows"]:
        for cell in row:
            cell.update(rowSpan=1, colSpan=1)
    assert native_xml(element) == native_xml(defaults)


@pytest.mark.parametrize("key,value", [("rowSpan", 0), ("colSpan", -1),
                                        ("rowSpan", 1.5), ("colSpan", True),
                                        ("rowSpan", "2")])
def test_invalid_span_size_is_reported(key, value) -> None:
    element = _element()
    element["rows"][0][0][key] = value
    issues = _check_table(normalize_table(element), 3)
    assert any(i["code"] == "table_cell_span" and i["page"] == 3 and i["elementId"] == "table"
               for i in issues)


def test_spans_reject_out_of_bounds_overlap_and_covered_text() -> None:
    element = _element()
    element["rows"][3][3]["rowSpan"] = 2
    assert any(i["code"] == "table_span_bounds" for i in _check_table(element, 1))

    element = _element()
    element["rows"][0][0].update(rowSpan=2, colSpan=2)
    element["rows"][1][1]["colSpan"] = 2
    assert any(i["code"] == "table_span_overlap" for i in _check_table(element, 1))

    element = _element()
    element["rows"][0][0].update(rowSpan=2, colSpan=2)
    element["rows"][1][1]["text"] = "不可静默丢弃"
    assert any(i["code"] == "table_span_content" for i in _check_table(element, 1))
    element["rows"][1][1]["text"] = 0
    assert any(i["code"] == "table_span_content" for i in _check_table(element, 1))


def test_native_render_merges_before_text_without_appending_blank_paragraphs() -> None:
    element = _element()
    origin = element["rows"][0][0]
    origin.update(text="W1\n预热", rowSpan=2, colSpan=2, fontSize=16,
                  bold=True, color="#FFFFFF", fill={"type": "solid", "color": "#2F5945"},
                  align=["center", "middle"])
    element["rows"][2][1].update(text="横向合并", colSpan=3)
    element["rows"][2][0].update(text="纵向合并", rowSpan=2)
    assert not _check_table(element, 1)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    _table(slide, element, SimpleNamespace(manifest={"theme": {}}))
    table = slide.shapes[0].table
    cell = table.cell(0, 0)
    assert cell.is_merge_origin and cell.span_height == 2 and cell.span_width == 2
    assert cell.text == "W1\n预热" and len(cell.text_frame.paragraphs) == 2
    assert table.cell(0, 1).is_spanned and table.cell(1, 0).is_spanned
    assert table.cell(1, 1).text == ""
    assert str(cell.fill.fore_color.rgb) == "2F5945"
    assert cell.text_frame.paragraphs[0].alignment == PP_ALIGN.CENTER
    for paragraph in cell.text_frame.paragraphs:
        assert paragraph.runs[0].font.size == Pt(16)
        assert paragraph.runs[0].font.bold
        assert str(paragraph.runs[0].font.color.rgb) == "FFFFFF"
    assert table.cell(2, 1).span_width == 3
    assert table.cell(2, 0).span_height == 2


def test_import_and_roundtrip_vertical_horizontal_and_rectangular_merges(tmp_path) -> None:
    source = Presentation()
    slide = source.slides.add_slide(source.slide_layouts[6])
    table = slide.shapes.add_table(4, 4, Inches(1), Inches(1), Inches(7), Inches(4)).table
    for first, last, text in [((0, 0), (1, 0), "W1\n预热"),
                              ((0, 1), (0, 2), "两条渠道"),
                              ((2, 1), (3, 3), "验收与负责人")]:
        table.cell(*first).merge(table.cell(*last))
        cell = table.cell(*first)
        cell.text = text
        cell.fill.solid()
        cell.fill.fore_color.rgb = RGBColor.from_string("2F5945")
        for paragraph in cell.text_frame.paragraphs:
            paragraph.alignment = PP_ALIGN.CENTER
            for run in paragraph.runs:
                run.font.size = Pt(16)
                run.font.bold = True
                run.font.color.rgb = RGBColor.from_string("FFFFFF")
    table.cell(1, 1).text = "社区群"
    table.cell(1, 2).text = "到店顾客"
    source.save(tmp_path / "source.pptx")
    convert_pptx(tmp_path / "source.pptx", tmp_path / "deck")
    project = load_project(tmp_path / "deck")
    element = next(e for e in project.pages[0][2]["elements"] if e["elementType"] == "table")
    assert element["rows"][0][0]["rowSpan"] == 2
    assert element["rows"][0][1]["colSpan"] == 2
    assert element["rows"][2][1]["rowSpan"] == 2 and element["rows"][2][1]["colSpan"] == 3
    assert "rowSpan" not in element["rows"][1][0] and "colSpan" not in element["rows"][1][0]
    assert element["rows"][1][0]["text"] == ""
    assert not _check_table(element, 1)
    render(project, str(tmp_path / "roundtrip.pptx"))
    result = next(sh.table for sh in Presentation(tmp_path / "roundtrip.pptx").slides[0].shapes if sh.has_table)
    assert result.cell(0, 0).text == "W1\n预热"
    assert result.cell(0, 0).span_height == 2
    assert result.cell(0, 1).span_width == 2
    assert result.cell(2, 1).span_height == 2 and result.cell(2, 1).span_width == 3
    assert result.cell(1, 1).text == "社区群" and result.cell(1, 2).text == "到店顾客"
    assert str(result.cell(0, 0).fill.fore_color.rgb) == "2F5945"
    assert result.cell(0, 0).text_frame.paragraphs[0].runs[0].font.size == Pt(16)
