"""Shrink acceptance is visual (11-08 user decision): pictures, charts and tables survive, table figures stay;
wording and topics are the model's call. Table geometry is completed by the tool instead of refused."""
import sys
from pathlib import Path
from typing import Any

import yaml
from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches, Pt  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_edit_routes import _runtime

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.shrink_checks import kept_visual_issues

ROWS = [["项目", "金额"], ["房租", "2.2 万"], ["人工", "3.4 万"], ["水电", "0.5 万"]]


def _image(tmp, name, colour) -> Any:
    path = tmp / name
    Image.new("RGB", (120, 80), colour).save(path)
    return str(path)


def _table(slide, rows, x=1) -> None:
    table = slide.shapes.add_table(len(rows), len(rows[0]), Inches(x), Inches(3), Inches(4), Inches(2)).table
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            table.cell(r, c).text = text


def _deck(tmp, path, photo=True, icon=True, chart=True, rows=ROWS, table_as_text=False) -> Any:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(0.4), Inches(8), Inches(0.8)).text_frame.text = "开业投入与成本"
    if photo:
        slide.shapes.add_picture(_image(tmp, "photo.png", (200, 120, 40)), Inches(6), Inches(1.5), Inches(3), Inches(2))
    if icon:
        slide.shapes.add_picture(_image(tmp, "icon.png", (20, 20, 200)), Inches(1), Inches(1.5), Inches(0.4), Inches(0.4))
    if table_as_text:
        slide.shapes.add_textbox(Inches(1), Inches(3), Inches(4), Inches(2)).text_frame.text = \
            "；".join(f"{a} {b}" for a, b in rows[1:])
    elif rows:
        _table(slide, rows)
    if chart:
        data = CategoryChartData()
        data.categories = ["100单", "120单", "150单"]
        data.add_series("月结余", (-1.6, -0.4, 0.3))
        slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(5.5), Inches(4), Inches(4), Inches(3), data)
    deck.save(path)
    return path


def _codes(tmp, **kw) -> list[Any]:
    original = _deck(tmp, tmp / "orig.pptx")
    edited = _deck(tmp, tmp / "out.pptx", **kw)
    return [i["code"] for i in kept_visual_issues(original, edited)]


def test_all_kept_passes_and_icons_are_decoration(tmp_path) -> None:
    assert _codes(tmp_path) == []
    assert _codes(tmp_path, icon=False) == []        # a 0.4" card icon may go


def test_missing_picture_chart_and_table_block(tmp_path) -> None:
    assert _codes(tmp_path, photo=False) == ["image_lost"]
    assert _codes(tmp_path, chart=False) == ["chart_lost"]
    assert _codes(tmp_path, rows=None) == ["table_lost"]
    flat = kept_visual_issues(_deck(tmp_path, tmp_path / "o.pptx"), _deck(tmp_path, tmp_path / "f.pptx", table_as_text=True))
    assert [i["code"] for i in flat] == ["table_lost"] and "written as text" in flat[0]["hint"]
    # 11-09: a table restated as a sentence keeps its content; the share found is reported (the gate lists it only)
    assert flat[0]["content_found"] >= 0.5 and _codes(tmp_path, rows=None)[0] == "table_lost"


def test_table_rows_and_wording_may_change_but_figures_stay(tmp_path) -> None:
    assert _codes(tmp_path, rows=[["固定成本", "金额"], ["房租", "2.2万"], ["人工", "3.4万"]]) == []
    changed = kept_visual_issues(_deck(tmp_path, tmp_path / "o.pptx"),
                                 _deck(tmp_path, tmp_path / "c.pptx", rows=[["项目", "金额"], ["房租", "2.5 万"], ["人工", "3.4 万"]]))
    assert [i["code"] for i in changed] == ["table_number_changed"] and changed[0]["cells"] == ["2.5 万"]


def test_omitted_atoms_do_not_block(tmp_path) -> None:
    original = _deck(tmp_path, tmp_path / "orig.pptx")
    edited = _deck(tmp_path, tmp_path / "out.pptx", photo=False, chart=False)
    atoms = {i["atom"] for i in kept_visual_issues(original, edited)}
    assert len(atoms) == 2 and kept_visual_issues(original, edited, atoms) == []


def test_table_geometry_is_completed_not_refused(tmp_path) -> None:
    src = _deck(tmp_path, tmp_path / "src.pptx")
    deck = Presentation(src)
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(src)
    runtime, _ = _runtime(tmp_path, src)
    assert runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1,
                                              "reason": "x"})["ok"]
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    page = {"elements": [{"elementId": "t1", "elementType": "table", "bounds": [60, 120, 500, 200],
                          "columnWidths": [2, 3, 3], "rowHeights": [30, 30],
                          "rows": [["项目", "金额", "备注"], ["房租", "2.2 万"], ["人工", "3.4 万", "两班"]]}]}
    out = runtime.execute("write_file", {"path": "deck/pages/01.page", "content": yaml.safe_dump(page, allow_unicode=True)})
    assert out["ok"] and out["tables_completed"]
    table = yaml.safe_load((tmp_path / "deck/pages/01.page").read_text(encoding="utf-8"))["elements"][0]
    assert table["columnWidths"] == [0.25, 0.375, 0.375] and table["rows"][1][2] == {"text": ""}
    # shrink tables size font and rows from bounds (11-09): rowHeights are dropped, fit: auto is set
    assert table["fit"] == "auto" and "rowHeights" not in table
    check = runtime.execute("check_pptd", {"path": "deck"})
    assert not [i for i in check["issues"] if str(i.get("code", "")).startswith("table_")]
    # a page written by a shell script is completed at check time
    page["elements"][0]["columnWidths"] = [120, 200, 300]
    (tmp_path / "deck/pages/01.page").write_text(yaml.safe_dump(page, allow_unicode=True), encoding="utf-8")
    check = runtime.execute("check_pptd", {"path": "deck"})
    assert check["tables_completed"] and not [i for i in check["issues"] if str(i.get("code", "")).startswith("table_")]


def _edit_runtime(tmp_path) -> Any:
    src = _deck(tmp_path, tmp_path / "src.pptx")
    deck = Presentation(src)
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(src)
    runtime, state = _runtime(tmp_path, src)
    assert runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1,
                                              "reason": "x"})["ok"]
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    return runtime, state


def test_archived_write_note_never_overwrites_a_page(tmp_path) -> None:
    """opt53/54: after context archiving the model re-sent its own archived write_file call 19 times."""
    runtime, _ = _edit_runtime(tmp_path)
    page = tmp_path / "deck/pages/01.page"
    before = page.read_bytes()
    out = runtime.execute("write_file", {"path": "deck/pages/01.page", "content":
        "[write_file succeeded: 2542 characters were saved to deck/pages/01.page and the file on disk is complete. "
        "The text is omitted here only to save context; do not rewrite it unless you intend to change it.]"})
    assert not out["ok"] and "unchanged" in out["error"] and page.read_bytes() == before


def test_missing_shape_name_and_merges_over_text_are_completed(tmp_path) -> None:
    runtime, _ = _edit_runtime(tmp_path)
    page = {"elements": [
        {"elementId": "bar", "elementType": "shape", "bounds": [60, 60, 200, 10], "fill": {"type": "solid", "color": "#333333"}},
        {"elementId": "t1", "elementType": "table", "bounds": [60, 120, 500, 200], "columnWidths": [0.5, 0.5],
         "rowHeights": [0.5, 0.5], "rows": [[{"text": "项目", "colSpan": 2}, {"text": "金额"}], [{"text": "房租"}, {"text": "2.2 万"}]]}]}
    out = runtime.execute("write_file", {"path": "deck/pages/01.page", "content": yaml.safe_dump(page, allow_unicode=True)})
    assert out["ok"] and len(out["tables_completed"]) == 3
    saved = yaml.safe_load((tmp_path / "deck/pages/01.page").read_text(encoding="utf-8"))["elements"]
    assert saved[0]["shapeName"] == "rect" and "colSpan" not in saved[1]["rows"][0][0]
    check = runtime.execute("check_pptd", {"path": "deck"})
    assert not [i for i in check["issues"] if i.get("code") in ("shape_name", "table_span_content")]


def test_shrink_record_changes_says_text_needs_no_registration(tmp_path) -> None:
    runtime, _ = _edit_runtime(tmp_path)
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    out = runtime.execute("record_changes", {"entries": [{"source": "开业投入与成本", "action": "omit", "reason": "并入"}]})
    assert "No line-by-line record_changes" in out["note"]


def test_restated_table_is_a_note_not_a_blocker(tmp_path) -> None:
    """11-09 user decision: a table turned into a chart, a sentence or a summary row passes the shrink."""
    src = _deck(tmp_path, tmp_path / "src.pptx", photo=False, icon=False, chart=False)
    deck = Presentation(src)
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(src)
    runtime, _ = _runtime(tmp_path, src)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "x"})
    runtime.execute("import_pptx", {"path": "inputs/reference.pptx", "output": "src"})
    assert runtime.execute("assemble_pages", {"source": "src", "output": "d", "plan": [{"base": 1, "absorb": [2]}]})["ok"]
    page = {"elements": [
        {"elementId": "t", "elementType": "text", "bounds": [60, 40, 560, 50], "content": {"text": "开业投入与成本", "fontSize": 28}},
        {"elementId": "b", "elementType": "text", "bounds": [60, 140, 560, 60],
         "content": {"text": "固定成本：房租 2.2 万，人工 3.4 万，水电 0.5 万", "fontSize": 16}}], "layoutFrom": 1}
    assert runtime.execute("write_file", {"path": "d/pages/01.page", "content": yaml.safe_dump(page, allow_unicode=True)})["ok"]
    rendered = runtime.execute("render_pptd", {"path": "d"})
    check = rendered.get("content_check") or rendered
    assert check["ok"], check.get("check", {}).get("issues") or check.get("issues")
    restated, = check["tables_restated"]
    assert restated["source_page"] == 1 and restated["content_found"] >= 0.6


def test_half_empty_cards_get_larger_text_after_checks_pass(tmp_path) -> None:
    """v2: render_pptd no longer silently mutates authored font sizes behind the model's back; visual review owns layout polish."""
    src = _deck(tmp_path, tmp_path / "src.pptx", photo=False, icon=False, chart=False, rows=None)
    deck = Presentation(src)
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(src)
    runtime, state = _runtime(tmp_path, src)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2, "reason": "x"})
    runtime.execute("import_pptx", {"path": "inputs/reference.pptx", "output": "src"})
    assert runtime.execute("assemble_pages", {"source": "src", "output": "d", "plan": [{"base": 1}, {"base": 2, "absorb": [3]}]})["ok"]
    cards = [{"elementId": f"c{i}", "elementType": "text", "bounds": [40 + 220 * i, 150, 200, 200],
              "content": {"text": "早餐外带｜目标 35 单\n快咖啡 + 烘焙，优先交付速度", "fontSize": 10}} for i in range(3)]
    page = {"elements": [{"elementId": "t", "elementType": "text", "bounds": [40, 40, 640, 50],
                          "content": {"text": "四个时段共同承担", "fontSize": 26}}] + cards, "layoutFrom": 2}
    assert runtime.execute("write_file", {"path": "d/pages/02.page", "content": yaml.safe_dump(page, allow_unicode=True)})["ok"]
    rendered = runtime.execute("render_pptd", {"path": "d"})
    assert rendered["ok"] and rendered["render"]["pages"]
    saved = yaml.safe_load((tmp_path / "d/pages/02.page").read_text(encoding="utf-8"))
    assert all(e["content"]["fontSize"] == 10 for e in saved["elements"] if e["elementId"].startswith("c"))


def test_merged_page_carries_the_originals_as_a_compact_draft(tmp_path) -> None:
    """11-09: a merged page starts with its original pages' content under `draft` (no new-plan authoring from a
    blank page), tables compact with fit: auto; the merge plan survives context compaction via state."""
    src = _deck(tmp_path, tmp_path / "src.pptx", photo=False, icon=False, chart=False)
    deck = Presentation(src)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(0.4), Inches(8), Inches(0.8)).text_frame.text = "第二页标题"
    slide.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1)).text_frame.text = "供货中断时缩减菜单并核对替代品"
    deck.save(src)
    runtime, state = _runtime(tmp_path, src)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "x"})
    imported = runtime.execute("import_pptx", {"path": "inputs/reference.pptx", "output": "src"})
    assert "fit: auto" in imported["tables"]
    table = next(e for e in yaml.safe_load((tmp_path / "src/pages/01.page").read_text(encoding="utf-8"))["elements"]
                 if e["elementType"] == "table")
    assert table["fit"] == "auto" and "rowHeights" not in table and "cellStyle" in table["style"]
    assert "&id" not in (tmp_path / "src/pages/01.page").read_text(encoding="utf-8")
    out = runtime.execute("assemble_pages", {"source": "src", "output": "d", "plan": [{"base": 1, "absorb": [2]}]})
    assert out["ok"]
    page = yaml.safe_load((tmp_path / "d/pages/01.page").read_text(encoding="utf-8"))
    sources = page["draft"]["sources"]
    assert [s["original_page"] for s in sources] == [1, 2]
    texts = [b.get("text") for s in sources for b in s["blocks"]]
    assert "供货中断时缩减菜单并核对替代品" in texts
    # 11-10 compact draft: one line per block, id p<page>_<element>, old bounds, table rows as "a | b" strings
    assert all(b["id"].startswith(f"p{s['original_page']}_") and "bounds" not in b and "was" in b
               for s in sources for b in s["blocks"])
    table_block = next(b for b in sources[0]["blocks"] if b["type"] == "table")
    assert table_block["rows"][1] == "房租 | 2.2 万"
    raw = (tmp_path / "d/pages/01.page").read_text(encoding="utf-8")
    assert "- {id: p2_" in raw and len(raw.splitlines()) < 120
    plan = state["merge_plan"]["pages"]
    assert plan == [{"output_page": 1, "file": "d/pages/01.page", "original_pages": [1, 2]}]


def test_tables_on_one_page_share_one_fitted_font(tmp_path) -> None:
    from ppt_agent.pptd_backend.render import _fit_table, _page_table_pt
    rows = [[{"text": "项目"}, {"text": "金额"}]] + [[{"text": f"第{i}项费用说明"}, {"text": f"{i}.2 万"}] for i in range(6)]
    small = {"elementType": "table", "fit": "auto", "bounds": [0, 0, 200, 120], "columnWidths": [0.6, 0.4], "rows": rows}
    big = {"elementType": "table", "fit": "auto", "bounds": [300, 0, 400, 300], "columnWidths": [0.6, 0.4], "rows": rows}
    alone = [_fit_table(rows, [0.6, 0.4], b[2], b[3], {})[0] for b in (small["bounds"], big["bounds"])]
    assert alone[0] < alone[1] and _page_table_pt({"elements": [small, big]}, {}) == alone[0]
    assert _fit_table(rows, [0.6, 0.4], 30, 20, {})[0] == 10.5           # never below the readable floor


def test_text_fit_lifts_a_page_to_one_body_size(tmp_path) -> None:
    """11-10: a merged page must not keep some blocks large and others small. The fit raises every body frame
    on the page to ONE size (the largest all can take); frames already at that size are left alone."""
    from ppt_agent import fit_text
    lines = [[]]
    page = {"elements": [
        {"elementId": "a", "elementType": "text", "bounds": [40, 100, 400, 200], "content": {"text": "x" * 40, "fontSize": 11}},
        {"elementId": "b", "elementType": "text", "bounds": [500, 100, 400, 200], "content": {"text": "y" * 40, "fontSize": 14}}]}
    # a: 11pt using 30% of its frame, b: 14pt using 85% (full) -> target is b's size, a is lifted to 14
    lines = [[], [{"box": (40, 100, 400, 160), "text": "x"}, {"box": (500, 100, 900, 270), "text": "y"}]]
    plan = fit_text.plan_growth([{"elements": []}, page], lines, [])
    assert set(plan) == {(2, "a")} and round(11 * plan[(2, "a")], 1) == 14.0
    notes = fit_text.type_notes([{}, page], [])
    assert notes == [{"page": 2, "characters_below_readable": 40, "body_sizes_pt": [11.0, 14.0]}]
