"""Shrink merged pages must keep the absorbed page's structure (12->6 merge layout preservation)."""
import sys
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.util import Pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.shrink_checks import item_label, structure_issues

NODES = ["01\n看到门店\n橱窗 / 社群", "02\n进店点单\n柜台 / 预点单", "03\n制作取餐\n标准杯贴",
         "04\n入座 / 带走\n叫号交付", "05\n会员登记\n自愿授权", "06\n7 日回访\n优惠券 / 反馈"]
ROWS = [["岗位", "人数", "核心职责"], ["店长", "1", "排班、订货、投诉与复盘"], ["咖啡师", "2", "出品、设备清洁与杯贴核对"],
        ["烘焙 / 轻食", "1", "备货、加热、报损记录"], ["兼职", "1", "引导、收台与外带交付"]]


def _deck() -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    return deck


def _box(slide, x, y, w, h, text) -> None:
    frame = slide.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h)).text_frame
    lines = text.split("\n")
    frame.text = lines[0]
    for line in lines[1:]:
        frame.add_paragraph().text = line


def _original(path) -> None:
    deck = _deck()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    _box(slide, 48, 52, 820, 44, "顾客旅程：六个顺序节点")
    for i, text in enumerate(NODES):
        _box(slide, 58 + 140 * i, 172, 100, 72, text)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    _box(slide, 48, 52, 820, 44, "5 人团队覆盖全日营业")
    table = slide.shapes.add_table(len(ROWS), 3, Pt(48), Pt(120), Pt(860), Pt(250)).table
    for r, row in enumerate(ROWS):
        for c, value in enumerate(row):
            table.cell(r, c).text = value
    deck.save(path)


def _output(path, flatten) -> None:
    deck = _deck()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    _box(slide, 48, 52, 820, 44, "24 个核心 SKU 支撑六个顾客节点")
    if flatten:
        _box(slide, 48, 400, 860, 60, "顾客旅程：看到门店（橱窗 / 社群）→ 进店点单（柜台 / 预点单）→ 制作取餐（标准杯贴）"
                                      "→ 入座 / 带走 → 会员登记（自愿授权）→ 7 日回访（优惠券 / 反馈）")
        # 1.8 opt46 cafe: "店长 1（排班订货复盘，现场调度）｜咖啡师 2（出品与清洁，高峰双人吧台）｜…" in one paragraph
        _box(slide, 48, 470, 860, 60, "人员：店长 1（排班订货、投诉与复盘，现场调度）｜咖啡师 2（出品、设备清洁与杯贴核对，"
                                      "双人吧台）｜烘焙 1（备货、加热、报损记录）｜兼职 1（引导、收台与外带交付，午晚两段）")
    else:
        for i, text in enumerate(NODES):
            _box(slide, 48 + 144 * i, 350, 128, 64, text.replace("\n", " "))
        _box(slide, 48, 430, 300, 90, "5 人团队\n店长 1 排班订货\n咖啡师 2 出品清洁\n烘焙 1 备货报损\n兼职 1 引导交付")
    deck.save(path)


def test_labels_skip_numbering_and_split_segments() -> None:
    assert item_label("01\n看到门店\n橱窗 / 社群") == "看到门店"
    assert item_label("早餐外带｜目标 35 单") == "早餐外带"
    assert item_label("07:30–10:30") == ""


def test_nodes_and_table_pasted_into_one_text_box_are_flagged(tmp_path) -> None:
    _original(tmp_path / "orig.pptx")
    _output(tmp_path / "bad.pptx", flatten=True)
    issues = structure_issues(tmp_path / "orig.pptx", tmp_path / "bad.pptx")
    kinds = sorted(i["kind"] for i in issues)
    assert kinds == ["nodes", "table"], issues
    assert all(i["code"] == "structure_flattened" and i["output_page"] == 1 for i in issues)
    assert "copy_of 'p1:" in next(i for i in issues if i["kind"] == "nodes")["hint"]


def test_kept_structure_and_short_list_lines_pass(tmp_path) -> None:
    _original(tmp_path / "orig.pptx")
    _output(tmp_path / "good.pptx", flatten=False)
    assert structure_issues(tmp_path / "orig.pptx", tmp_path / "good.pptx") == []
    assert structure_issues(tmp_path / "orig.pptx", tmp_path / "orig.pptx") == []


def test_merged_page_is_the_deck_chrome_with_one_title_placeholder(tmp_path) -> None:
    import yaml

    from ppt_agent.edit_ops import assemble_pages
    from ppt_agent.pptd_backend.convert import convert_pptx
    _original(tmp_path / "orig.pptx")
    convert_pptx(tmp_path / "orig.pptx", tmp_path / "deck")
    result = assemble_pages(tmp_path / "deck", tmp_path / "out", [{"base": 1, "absorb": [2]}], "shrink", 2, mode="shrink")
    entry = result["pages"][0]
    assert entry["kind"] == "merged_page" and entry["merged"]["sources"] == [1, 2]
    page = yaml.safe_load((tmp_path / "out" / "pages" / "01.page").read_text(encoding="utf-8"))
    texts = [str((e.get("content") or {}).get("text", "")) for e in page["elements"]]
    assert not any("看到门店" in t for t in texts)                           # content area is empty
    assert sum("【待填" in t for t in texts) == 1                             # one title placeholder
    assert page["merged_from"] == [1, 2] and page["layoutFrom"] == 1


def test_merged_page_without_a_title_does_not_crash(tmp_path) -> None:
    from ppt_agent.shrink_compose import compose_merged_page
    page = {"elements": [{"elementId": "bg", "elementType": "shape", "bounds": [0, 0, 960, 540]},
                         {"elementId": "logo", "elementType": "image", "bounds": [900, 500, 40, 30]}]}
    result = compose_merged_page(page, [(2, page)], 1)
    assert result["page"]["merged_from"] == [1, 2]
