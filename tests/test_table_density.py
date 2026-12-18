"""Condensing a deck must not hide smaller native-table fonts behind small source footnotes."""
import sys
from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation
from pptx.util import Pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.edit_ops import density_issues, text_stats

STAFF = [["岗位", "人数", "核心职责", "高峰安排"],
         ["店长", "1", "排班、订货、投诉与复盘", "现场调度"],
         ["咖啡师", "2", "出品、设备清洁与杯贴核对", "双人吧台"],
         ["烘焙轻食", "1", "备货、加热、报损记录", "早餐支援"],
         ["兼职", "1", "引导、收台与外带交付", "午晚两段"]]
MODEL = [["指标", "M1", "M2", "M3", "计算口径"],
         ["日均订单", "80", "100", "110", "测试假设"],
         ["营业收入（万元）", "7.68", "9.60", "10.56", "订单×32元×30天"],
         ["固定成本（万元）", "6.60", "6.60", "6.60", "房租人工水电其他"],
         ["经营结果（万元）", "-1.61", "-0.36", "+0.26", "变动后贡献减固定成本"]]


def _deck(path, tables, *, footnote_size=9, small_source_cells=False) -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    body = slide.shapes.add_textbox(Pt(40), Pt(40), Pt(800), Pt(40))
    body.text_frame.text = "保留原始表格的信息和阅读字号，缩页应压缩表达和重排内容。"
    for p in body.text_frame.paragraphs:
        for run in p.runs:
            run.font.size = Pt(15)
    footer = slide.shapes.add_textbox(Pt(40), Pt(500), Pt(800), Pt(20))
    footer.text_frame.text = "测试假设、不构成投资承诺；这段脚注只应影响原有脚注字体，不应允许表格正文一并缩小。"
    for p in footer.text_frame.paragraphs:
        for run in p.runs:
            run.font.size = Pt(footnote_size)
    for index, (name, rows, font_size) in enumerate(tables):
        graphic = slide.shapes.add_table(len(rows), len(rows[0]), Pt(40 + index * 450), Pt(100), Pt(430), Pt(340))
        graphic.name = f"PPTD:{name}:0"
        for r, row in enumerate(rows):
            for c, text in enumerate(row):
                cell = graphic.table.cell(r, c)
                cell.text = text
                for p in cell.text_frame.paragraphs:
                    for run in p.runs:
                        run.font.size = Pt(13 if small_source_cells and r == 1 and c == 1 else font_size)
                        run.font.bold = r == 0
    deck.save(path)
    return path


def test_text_stats_keeps_table_cell_font_runs_and_positions(tmp_path) -> None:
    source = _deck(tmp_path / "source.pptx", [("staff", STAFF, 14)])
    table = text_stats(source)[0]["tables"][0]
    assert table["elementId"] == "staff"
    cell = next(c for c in table["cells"] if c["row"] == 1 and c["col"] == 2)
    assert cell["text"] == STAFF[1][2] and cell["runs"] == [(14, len(STAFF[1][2]))]


@pytest.mark.parametrize(("rows", "font_size", "element"), [(STAFF, 8, "teamtbl"), (MODEL, 9, "modeltbl"),
                                                           (STAFF, 8, "new-table")])
def test_unreadable_table_body_is_blocked_despite_small_source_footnote(tmp_path, rows, font_size, element) -> None:
    source = _deck(tmp_path / "source.pptx", [("original", rows, 14)])
    output = _deck(tmp_path / "output.pptx", [(element, rows, font_size)])
    issues, _ = density_issues(source, output, "shrink")
    table_issue, = [i for i in issues if i["code"] == "font_shrunk" and i.get("kind") == "table"]
    assert table_issue["output_page"] == 1 and table_issue["elementId"] == element
    assert table_issue["min_readable_pt"] == 10
    assert all(c["pt"] == font_size and c["source_pt"] == 10 for c in table_issue["small_text"])
    assert table_issue["small_text"][0]["cell"] == "rows[0][0]"


@pytest.mark.parametrize("font_size", [11, 10])
def test_somewhat_smaller_readable_table_is_accepted(tmp_path, font_size) -> None:
    """11-04: readability, not fidelity. 14pt -> 10/11pt in a merged table no longer blocks (1.7 cafe_shrink
    bumped table fonts back with sed after per-cell comparisons with the original)."""
    source = _deck(tmp_path / "source.pptx", [("original", STAFF, 14)])
    output = _deck(tmp_path / "output.pptx", [("teamtbl", STAFF, font_size)])
    assert not density_issues(source, output, "shrink")[0]


def test_existing_14pt_table_with_smaller_cells_and_footnotes_does_not_fail_itself(tmp_path) -> None:
    source = _deck(tmp_path / "source.pptx", [("staff", STAFF, 14)], small_source_cells=True)
    issues, _ = density_issues(source, source, "shrink")
    assert not [i for i in issues if i["code"] == "font_shrunk"]


def test_matching_table_local_baseline_preserves_original_small_table(tmp_path) -> None:
    tiny = [["资料项", "值"], ["原本很小的附表", "保留原来字号"], ["说明", "无需强制扩大"]]
    source = _deck(tmp_path / "source.pptx", [("staff", STAFF, 14), ("small", tiny, 8)])
    output = _deck(tmp_path / "output.pptx", [("renamed-small", tiny, 8), ("new-staff", STAFF, 8)])
    issues, _ = density_issues(source, output, "shrink")
    findings = [i for i in issues if i["code"] == "font_shrunk" and i.get("kind") == "table"]
    assert [i["elementId"] for i in findings] == ["new-staff"]


def test_table_issue_gets_page_file_from_existing_edit_feedback(tmp_path) -> None:
    from test_edit_routes import _runtime
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "source.pptx", [("original", STAFF, 14)]))
    configured = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "rewrite",
                                                    "target_pages": 1, "reason": "缩短文字"})
    assert configured["ok"]
    from ppt_agent.pptd_backend.convert import convert_pptx
    convert_pptx(tmp_path / "inputs/reference.pptx", tmp_path / "deck")
    runtime.state["edit_project"] = str(tmp_path / "deck")
    output = _deck(tmp_path / "output.pptx", [("new-staff", STAFF, 8)])
    issues, _ = density_issues(tmp_path / "inputs/reference.pptx", output, "rewrite")
    response = runtime._content_feedback({"ok": False, "issues": issues}, output)
    issue, = [i for i in response["output_page_issues"] if i.get("kind") == "table"]
    assert issue["file"] == "deck/pages/01.page" and issue["elementId"] == "new-staff"
    assert issue["small_text"][0]["row"] == 0 and issue["small_text"][0]["col"] == 0
