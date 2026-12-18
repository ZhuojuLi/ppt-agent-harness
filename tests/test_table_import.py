"""Imported tables keep the original look (badcase 10-27: expanded cafe deck lost header fill and grid)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

import yaml
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.pptd_backend.render import render


def _deck(path) -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.333), Inches(7.5)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    graphic = slide.shapes.add_table(3, 2, Inches(1), Inches(1), Inches(6), Inches(2))
    table = graphic.table
    table.columns[0].width, table.columns[1].width = Inches(1.5), Inches(4.5)
    for r in range(3):
        for c in range(2):
            cell = table.cell(r, c)
            cell.text = f"r{r}c{c}"
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor(0x4D, 0x30, 0x25) if r == 0 else RGBColor(0xFF, 0xFF, 0xFF)
            run = cell.text_frame.paragraphs[0].runs[0]
            run.font.size = Pt(16)
            run.font.bold = r == 0
            run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF) if r == 0 else RGBColor(0x36, 0x26, 0x1F)
            cell.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER
            cell._tc.get_or_add_tcPr().set("anchor", "ctr")
    # only the left cell of row 1 declares its right edge: the neighbour must inherit it as its left edge
    tcpr = table.cell(1, 0)._tc.get_or_add_tcPr()
    tcpr.insert(0, tcpr.makeelement("{http://schemas.openxmlformats.org/drawingml/2006/main}lnR",
                                    {"w": "9525"}))
    line = tcpr[0]
    fill = line.makeelement("{http://schemas.openxmlformats.org/drawingml/2006/main}solidFill", {})
    clr = fill.makeelement("{http://schemas.openxmlformats.org/drawingml/2006/main}srgbClr", {"val": "B69A7E"})
    fill.append(clr); line.append(fill)
    deck.save(path)
    return path


def test_table_import_keeps_widths_fills_fonts_alignment_and_shared_edges(tmp_path) -> None:
    src = _deck(tmp_path / "t.pptx")
    convert_pptx(src, tmp_path / "deck")
    page = yaml.safe_load(next((tmp_path / "deck" / "pages").glob("*.page")).read_text())
    table = next(e for e in page["elements"] if e["elementType"] == "table")
    assert table["columnWidths"] == [0.25, 0.75]
    head, body = table["rows"][0][0], table["rows"][1][1]
    assert head["fill"]["color"] == "#4D3025" and head["color"] == "#FFFFFF" and head["bold"]
    assert head["fontSize"] == 16 and head["align"] == ["center", "middle"]
    assert body["fill"]["color"] == "#FFFFFF" and body["color"] == "#36261F"
    assert table["rows"][1][0]["border"][1] == {"color": "#B69A7E", "width": 0.75}
    assert body["border"][3] == {"color": "#B69A7E", "width": 0.75}
    result = render(load_project(tmp_path / "deck"), str(tmp_path / "out.pptx"))
    assert result["ok"]
    cell = Presentation(tmp_path / "out.pptx").slides[0].shapes[0].table.cell(0, 0)
    assert str(cell.fill.fore_color.rgb) == "4D3025"
    assert cell.text_frame.paragraphs[0].runs[0].font.size == Pt(16)
