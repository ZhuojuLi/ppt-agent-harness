"""Edit-mode read_pptd shows tables as text + row styles and omits vector paths; patching text-only rows keeps cell
styles; summaries copied back never overwrite real data (opt28 cafe_shrink: imported per-cell styles and paths filled
the 128k context, 11 compactions)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml
from pptx import Presentation
from pptx.util import Inches
from test_edit_routes import _legacy_merge, _runtime

from ppt_agent.pptd_backend.convert import convert_pptx

GEOMETRY = ('<a:custGeom xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:avLst/><a:gdLst/>'
            '<a:ahLst/><a:cxnLst/><a:rect l="l" t="t" r="r" b="b"/><a:pathLst><a:path w="100" h="80">'
            '<a:moveTo><a:pt x="0" y="0"/></a:moveTo><a:lnTo><a:pt x="100" y="0"/></a:lnTo>'
            '<a:lnTo><a:pt x="50" y="80"/></a:lnTo><a:close/></a:path></a:pathLst></a:custGeom>')


def _setup(tmp_path) -> Any:
    deck = Presentation()
    for title in ("成本", "附页"):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(0.4), Inches(8), Inches(0.8)).text_frame.text = title
        if title == "成本":
            table = slide.shapes.add_table(3, 2, Inches(1), Inches(1.5), Inches(6), Inches(1.5)).table
            for r, (a, b) in enumerate((("项目", "金额"), ("房租", "2.2 万"), ("人工", "3.4 万"))):
                table.cell(r, 0).text, table.cell(r, 1).text = a, b
    deck.save(tmp_path / "src.pptx")
    runtime, state = _runtime(tmp_path, tmp_path / "src.pptx")
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path, "d2")   # mechanics below assume the pre-11-07 start
    page_file = tmp_path / "d2" / "pages" / "01.page"
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    table = next(e for e in page["elements"] if e["elementType"] == "table")
    for row in table["rows"]:
        for cell in row:
            cell.update(sourceCell={"marginLeft": 7.2, "verticalAnchor": "middle"}, border=["none", "none", {"color": "#D7CDBD", "width": 1.0}, "none"], fontSize=14.0)
    page["elements"].append({"elementId": "blob", "elementType": "shape", "bounds": [560, 300, 100, 80], "shapeName": "rect",
                             "fill": {"type": "solid", "color": "#C15F3C"},
                             "customGeometry": GEOMETRY})
    page_file.write_text(yaml.safe_dump(page, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return runtime, state, table["elementId"], page_file


def test_read_view_is_compact_and_lossless_on_write_back(tmp_path) -> None:
    runtime, state, table_id, page_file = _setup(tmp_path)
    read = runtime.execute("read_pptd", {"path": "d2", "page": 1})
    table = next(e for e in read["elements"] if e["elementId"] == table_id)
    assert table["rows"] == [["项目", "金额"], ["房租", "2.2 万"], ["人工", "3.4 万"]]
    assert table["row_styles"] and "rows_note" in table
    blob = next(e for e in read["elements"] if e["elementId"] == "blob")
    assert "omitted" in blob["customGeometry"]
    # The model writes the read view back with one cell changed and a row added, plus the geometry summary.
    rows = table["rows"] + [["水电", "0.5 万"]]
    rows[1][1] = "2.4 万"
    result = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": table_id, "rows": rows, "row_styles": table["row_styles"]},
        {"elementId": "blob", "bounds": [540, 300, 100, 80], "customGeometry": blob["customGeometry"]}]})
    assert result["ok"], result
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    saved = next(e for e in page["elements"] if e["elementId"] == table_id)
    assert "row_styles" not in saved
    assert saved["rows"][1][1]["text"] == "2.4 万" and saved["rows"][1][1]["fontSize"] == 14.0
    assert saved["rows"][3][0]["sourceCell"]["verticalAnchor"] == "middle"       # added row copies the last row
    assert saved["rows"][3][1]["border"][2]["color"] == "#D7CDBD"
    geometry = next(e for e in page["elements"] if e["elementId"] == "blob")["customGeometry"]
    assert geometry == GEOMETRY
    assert runtime.execute("render_pptd", {"path": "d2"})["ok"]


def test_explicit_cell_style_still_wins(tmp_path) -> None:
    runtime, state, table_id, page_file = _setup(tmp_path)
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": table_id, "rows": [["项目", "金额"], [{"text": "房租", "fontSize": 16}, "2.2 万"], ["人工", "3.4 万"]]}]})
    saved = next(e for e in yaml.safe_load(page_file.read_text(encoding="utf-8"))["elements"] if e["elementId"] == table_id)
    assert saved["rows"][1][0]["fontSize"] == 16 and saved["rows"][1][1]["fontSize"] == 14.0


def test_creation_read_is_unchanged(tmp_path) -> None:
    from ppt_agent.tools import _compact_element_for_edit  # noqa: F401  (exists, but only edit context uses it)
    runtime, state, table_id, page_file = _setup(tmp_path)
    state.pop("editing")
    read = runtime.execute("read_pptd", {"path": "d2", "page": 1})
    table = next(e for e in read["elements"] if e["elementId"] == table_id)
    assert isinstance(table["rows"][0][0], dict) and "row_styles" not in table
    assert next(e for e in read["elements"] if e["elementId"] == "blob")["customGeometry"] == GEOMETRY


def test_table_patches_take_effect_or_fail_loudly(tmp_path) -> None:
    """1.7 cafe_shrink t32-t42: rows as {"0": ...} dicts were accepted (table became 2 rows x 0 columns) and
    row_styles, read_pptd's own format, were dropped silently twice; the model then rebuilt the table with a
    script and bumped font sizes with sed."""
    import pytest
    runtime, state, table_id, page_file = _setup(tmp_path)
    before = page_file.read_bytes()
    with pytest.raises(ValueError, match="every row must be a list"):
        runtime.patch_pptd("d2", [{"elementId": table_id, "rows": [{"0": "项目", "1": "金额"}]}], page=1)
    assert page_file.read_bytes() == before
    styled = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": table_id, "row_styles": [{"rows": 0, "cells": [{"fontSize": 16, "bold": True}] * 2},
                                               {"rows": "1-2", "cells": [{"fontSize": 13}, {"fontSize": 13}]}]}]})
    assert styled["ok"] and "row_styles applied to rows [0, 1, 2]" in " ".join(styled["normalized"])
    saved = next(e for e in yaml.safe_load(page_file.read_text(encoding="utf-8"))["elements"] if e["elementId"] == table_id)
    assert [c["fontSize"] for row in saved["rows"] for c in row] == [16, 16, 13, 13, 13, 13]
    assert saved["rows"][2][1]["text"] == "3.4 万" and saved["rows"][2][1]["sourceCell"]["verticalAnchor"] == "middle"
    with pytest.raises(ValueError, match="not a row number"):
        runtime.patch_pptd("d2", [{"elementId": table_id, "row_styles": [{"rows": "odd", "cells": [{}]}]}], page=1)
    # a table whose cells are plain strings (e.g. written by hand) still gets Cell objects the renderer accepts
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    table = next(e for e in page["elements"] if e["elementId"] == table_id)
    table["rows"] = [[c["text"] for c in row] for row in table["rows"]]
    page_file.write_text(yaml.safe_dump(page, allow_unicode=True, sort_keys=False), encoding="utf-8")
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": table_id, "rows": [["项目", "金额"], ["房租", "2.4 万"], ["人工", "3.4 万"]]}]})
    saved = next(e for e in yaml.safe_load(page_file.read_text(encoding="utf-8"))["elements"] if e["elementId"] == table_id)
    assert all(isinstance(c, dict) for row in saved["rows"] for c in row)
    assert runtime.execute("render_pptd", {"path": "d2"})["ok"]
