"""Edit renders put a table cell's vertical alignment where viewers read it (tcPr@anchor); creation output is frozen
(opt27 books p8/p10: model-built header cells rendered top-aligned although PPTD asked for middle)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

import yaml
from pptx import Presentation

from ppt_agent.pptd import render_project
from ppt_agent.pptd_backend.convert import convert_pptx


def _project(tmp_path) -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * 12700, 540 * 12700
    deck.slides.add_slide(deck.slide_layouts[6]).shapes.add_textbox(12700 * 60, 12700 * 30, 12700 * 400, 12700 * 40).text = "排班"
    deck.save(tmp_path / "src.pptx")
    convert_pptx(tmp_path / "src.pptx", tmp_path / "deck")
    page_file = sorted((tmp_path / "deck").rglob("*.page"))[0]
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    page["elements"].append({"elementId": "t", "elementType": "table", "bounds": [60, 100, 600, 120],
                             "columnWidths": [0.5, 0.5], "rowHeights": [0.5, 0.5],
                             "rows": [[{"text": "时段", "fontSize": 14}, {"text": "事项", "fontSize": 14}],
                                      [{"text": "开站", "fontSize": 14}, {"text": "开门", "fontSize": 14}]]})
    page_file.write_text(yaml.safe_dump(page, allow_unicode=True), encoding="utf-8")
    return tmp_path / "deck"


def _anchors(pptx) -> set[Any]:
    deck = Presentation(pptx)
    table = next(s for s in deck.slides[0].shapes if getattr(s, "has_table", False) and s.has_table).table
    return {cell._tc.tcPr.get("anchor") for row in table.rows for cell in row.cells}


def test_edit_render_centres_cells_where_viewers_read_it(tmp_path) -> None:
    result = render_project(_project(tmp_path), tmp_path / "out", editing=True)
    assert result["ok"], result
    assert _anchors(result["pptx"]) == {"ctr"}


def test_creation_render_is_unchanged(tmp_path) -> None:
    result = render_project(_project(tmp_path), tmp_path / "out")
    assert result["ok"], result
    assert _anchors(result["pptx"]) == {"ctr"}
