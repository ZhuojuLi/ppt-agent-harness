"""record_changes must accept the table/chart atoms read_pptd lists (opt27 cafe_b: 'p6.o4.table' and cell quotes
like '2.2 万' were rejected 4 times with text-line candidates only)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from pptx import Presentation
from pptx.util import Inches
from test_edit_routes import _runtime

from ppt_agent.content_map import inventory
from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.presentation import inspect_deck


def _setup(tmp_path) -> Any:
    deck = Presentation()
    for title in ("固定成本", "附页"):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(0.4), Inches(8), Inches(0.8)).text_frame.text = title
        if title == "固定成本":
            table = slide.shapes.add_table(3, 2, Inches(1), Inches(1.5), Inches(6), Inches(1.5)).table
            for r, (a, b) in enumerate((("项目", "金额"), ("房租", "2.2 万"), ("人工", "3.4 万"))):
                table.cell(r, 0).text, table.cell(r, 1).text = a, b
    deck.save(tmp_path / "src.pptx")
    runtime, state = _runtime(tmp_path, tmp_path / "src.pptx")
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    table_id = next(a["id"] for a in inventory(inspect_deck(tmp_path / "inputs" / "reference.pptx"))["atoms"]
                    if a["kind"] == "table")
    return runtime, state, table_id


def test_cell_quote_points_to_the_table_atom(tmp_path) -> None:
    runtime, state, table_id = _setup(tmp_path)
    result = runtime.execute("record_changes", {"entries": [
        {"source": "2.2 万", "source_page": 1, "action": "omit", "reason": "合并"}]})
    assert result["ok"] is False
    assert table_id in result["problems"][0]["error"]
    assert result["problems"][0]["candidates"][0]["id"] == table_id


def test_table_atom_is_registered_by_id(tmp_path) -> None:
    runtime, state, table_id = _setup(tmp_path)
    result = runtime.execute("record_changes", {"entries": [
        {"source": table_id, "source_page": 1, "action": "rewrite", "replacement": "房租 2.2 万", "reason": "表格压缩"}]})
    assert result["registered_atoms"] == 1, result
    assert state["content_mapping"]["data"]["changes"][table_id]["action"] == "rewrite"


def test_wrong_page_for_table_id_is_not_registered(tmp_path) -> None:
    runtime, state, table_id = _setup(tmp_path)
    result = runtime.execute("record_changes", {"entries": [
        {"source": table_id, "source_page": 2, "action": "omit", "reason": "x"}]})
    assert not result.get("registered_atoms"), result
