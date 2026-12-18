"""Rewrites must follow content when it moves (opt26b cafe_shrink: lines auto-registered to one long paragraph kept
reporting replacement_not_found after the paragraph was split into a table, even where the original line was back
verbatim). Real loss must still be reported."""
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

A = "早班07:00—15:00负责开店备料与早高峰出品"
B = "晚班13:00—21:00负责晚高峰与闭店清洁盘点"


def _setup(tmp_path) -> Any:
    deck = Presentation()
    for title in ("排班安排", "附页"):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        slide.shapes.add_textbox(Inches(1), Inches(0.4), Inches(8), Inches(0.8)).text_frame.text = title
        if title == "排班安排":
            slide.shapes.add_textbox(Inches(1), Inches(1.5), Inches(8), Inches(1.5)).text_frame.text = f"{A}\n{B}"
    deck.save(tmp_path / "src.pptx")
    runtime, state = _runtime(tmp_path, tmp_path / "src.pptx")
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path, "d2")   # mechanics below assume the pre-11-07 start
    runtime.execute("record_changes", {"entries": [{"source": "附页", "source_page": 2, "action": "omit", "reason": "空白附页"}]})
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    body = next(e["elementId"] for e in page["elements"] if A in str((e.get("content") or {}).get("text", "")))
    return runtime, state, body


def _issues(runtime) -> list[Any]:
    rendered = runtime.execute("render_pptd", {"path": "d2"})
    return [(i["code"], i.get("source") or i.get("value")) for i in rendered["content_check"]["issues"]]


def test_auto_rewrite_binds_to_the_matching_line_not_the_whole_paragraph(tmp_path) -> None:
    runtime, state, body = _setup(tmp_path)
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": body, "content": {"text": "排班：\n早班07:00—15:00开店备料\n晚班13:00—21:00闭店盘点"}}]})
    replacements = {c["replacement"] for c in state["content_mapping"]["data"]["changes"].values() if c["action"] == "rewrite"}
    assert replacements == {"早班07:00—15:00开店备料", "晚班13:00—21:00闭店盘点"}


def test_content_moved_into_a_table_verbatim_is_retained(tmp_path) -> None:
    runtime, state, body = _setup(tmp_path)
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": body, "content": {"text": "排班：早班开店备料；晚班闭店盘点（07:00—15:00/13:00—21:00）"}}]})
    assert len(state["content_mapping"]["data"]["changes"]) >= 2
    moved = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": body, "delete": True},
        {"elementId": "shift", "elementType": "table", "bounds": [60, 120, 560, 80], "columnWidths": [1.0],
         "rowHeights": [0.5, 0.5], "rows": [[{"text": A, "fontSize": 14}], [{"text": B, "fontSize": 14}]]}]})
    assert moved["ok"], moved
    assert _issues(runtime) == []


def test_content_moved_into_a_table_reworded_is_registered_to_its_cell(tmp_path) -> None:
    runtime, state, body = _setup(tmp_path)
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": body, "delete": True},
        {"elementId": "shift", "elementType": "table", "bounds": [60, 120, 560, 80], "columnWidths": [1.0],
         "rowHeights": [0.5, 0.5], "rows": [[{"text": "早班07:00—15:00：开店备料、早高峰出品", "fontSize": 14}],
                                            [{"text": "晚班13:00—21:00：晚高峰、闭店清洁盘点", "fontSize": 14}]]}]})
    assert _issues(runtime) == []


def test_deleting_the_rewrite_home_reports_real_loss(tmp_path) -> None:
    runtime, state, body = _setup(tmp_path)
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": body, "content": {"text": "早班07:00—15:00开店备料；晚班13:00—21:00闭店盘点"}}]})
    gone = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": body, "delete": True}]})
    assert gone["ok"] and len(gone["removed_original_lines"]) == 2
    assert not [c for c in state["content_mapping"]["data"]["changes"].values() if c["action"] == "rewrite"]
    rendered = runtime.execute("render_pptd", {"path": "d2"})["content_check"]
    # not silently accepted, not a stale replacement error: the lines are listed as lost and, since nothing of
    # that original page is left, its topic is listed for the delivery note (11-08: listed, not blocking)
    assert [i["code"] for i in rendered["not_carried_over"]].count("unaccounted_source_content") == 2
    assert rendered["issues"] == [] and len(rendered["topics_not_found"]) == 1


def test_verbatim_original_beats_a_stale_manual_rewrite(tmp_path) -> None:
    from ppt_agent.content_map import compare_mapped, inventory
    from ppt_agent.presentation import inspect_deck

    def deck(path, lines) -> Any:
        d = Presentation()
        slide = d.slides.add_slide(d.slide_layouts[6])
        for k, text in enumerate(lines):
            slide.shapes.add_textbox(Inches(1), Inches(1 + k), Inches(8), Inches(0.8)).text_frame.text = text
        d.save(path)
        return path
    original = deck(tmp_path / "o.pptx", [A, B])
    restored = deck(tmp_path / "r.pptx", [A, "晚班闭店"])
    atoms = {a["value"]: a["id"] for a in inventory(inspect_deck(original))["atoms"]}
    mapping = {"page_map": {"1": [1]}, "changes": {
        atoms[A]: {"action": "rewrite", "replacement": "早班开店（旧写法）", "reason": "manual"},
        atoms[B]: {"action": "rewrite", "replacement": "晚班清洁（旧写法）", "reason": "manual"}}}
    result = compare_mapped(original, restored, "rewrite", 1, mapping)
    codes = {i["source"]: i["code"] for i in result["issues"]}
    assert codes == {B: "replacement_not_found"}           # A is back verbatim; B really changed and must be fixed
