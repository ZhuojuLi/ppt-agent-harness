"""Edit-mode table patches must take effect or be refused (opt26b cafe_shrink: table:{rows}, content.fontSize and
colWidths all returned ok=True while the exported table stayed 9pt; the model then fought a correct font gate)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml
from test_edit_routes import _merge_deck, _runtime

from ppt_agent.pptd_backend.convert import convert_pptx


def _table_page(tmp_path) -> Any:
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    rows = [[{"text": "项", "fontSize": 9}, {"text": "值", "fontSize": 9}], [{"text": "客单", "fontSize": 9}, {"text": "32元", "fontSize": 9}]]
    made = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": "tb", "elementType": "table", "bounds": [60, 380, 400, 80], "columnWidths": [0.5, 0.5],
         "rowHeights": [0.5, 0.5], "rows": rows}]})
    assert made["ok"], made
    return runtime


def _sizes(tmp_path) -> Any:
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    table = next(e for e in page["elements"] if e["elementId"] == "tb")
    return sorted({c.get("fontSize") for row in table["rows"] for c in row}), table


def test_nested_table_rows_and_aliases_are_applied(tmp_path) -> None:
    runtime = _table_page(tmp_path)
    rows14 = [[{"text": "项", "fontSize": 14}, {"text": "值", "fontSize": 14}],
              [{"text": "客单", "fontSize": 14}, {"text": "32元", "fontSize": 14}]]
    out = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": "tb", "table": {"rows": rows14}, "colWidths": [0.3, 0.7]}]})
    assert out["ok"], out
    sizes, table = _sizes(tmp_path)
    assert sizes == [14] and table["columnWidths"] == [0.3, 0.7] and "table" not in table and "colWidths" not in table
    assert out["elements"][0]["table"]["cell_font_pt"] == [14, 14]
    assert out["normalized"]


def test_ineffective_table_content_is_refused_with_effective_sizes(tmp_path) -> None:
    runtime = _table_page(tmp_path)
    out = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": "tb", "content": {"fontSize": 14}}]})
    assert not out["ok"] and "rows" in out["error"] and "9" in out["error"]
    assert _sizes(tmp_path)[0] == [9]                    # nothing half-applied


def test_documented_cell_style_dict_is_flattened(tmp_path) -> None:
    runtime = _table_page(tmp_path)
    out = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": "tb", "rows": [
        [{"text": "项", "style": {"fontSize": 16}}, {"text": "值", "style": {"fontSize": 16}}],
        [{"text": "客单", "style": {"fontSize": 14}}, {"text": "32元", "style": {"fontSize": 14}}]]}]})
    assert out["ok"], out
    sizes, table = _sizes(tmp_path)
    assert sizes == [14, 16] and all("style" not in c for row in table["rows"] for c in row)


def test_new_table_created_with_nested_keys_is_clean(tmp_path) -> None:
    runtime = _table_page(tmp_path)
    out = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": "tb2", "elementType": "table", "bounds": [400, 380, 300, 80],
         "table": {"rows": [[{"text": "a", "fontSize": 14}], [{"text": "b", "fontSize": 14}]],
                   "columnWidths": [1.0], "rowHeights": [0.5, 0.5]}}]})
    assert out["ok"], out
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    table = next(e for e in page["elements"] if e["elementId"] == "tb2")
    assert "table" not in table and table["rows"][0][0]["fontSize"] == 14
    assert runtime.execute("render_pptd", {"path": "d2"})["ok"]


def test_ratios_off_by_rounding_are_rescaled(tmp_path) -> None:
    runtime = _table_page(tmp_path)
    out = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": "tb", "table": {"rowHeights": [0.45, 0.52]}}]})
    assert out["ok"] and any("rescaled" in n for n in out["normalized"])
    table = _sizes(tmp_path)[1]
    assert abs(sum(table["rowHeights"]) - 1) < 1e-9
