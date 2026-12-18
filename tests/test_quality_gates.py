"""opt20 gates: rendered text leaving its card, write-time PPTD validation, two-column TOC, title count claims,
original-layout provenance for expand/shrink."""
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

import yaml
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.util import Pt
from test_deck_init import PLAN, _fill_placeholders
from test_edit_routes import _deck, _runtime

from ppt_agent.deck_init import init_deck
from ppt_agent.edit_ops import layout_provenance_issues
from ppt_agent.pptd import check
from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.presentation import render_deck
from ppt_agent.render_checks import new_issues, text_container_issues


def _band_deck(path, overflow: bool) -> Any:
    """White text on a dark band; with overflow the paragraph is taller than the band (opt19 e14 p6)."""
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    band = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(40), Pt(300), Pt(600), Pt(60))
    band.fill.solid()
    band.fill.fore_color.rgb = RGBColor(0x10, 0x30, 0x60)
    band.line.fill.background()
    box = slide.shapes.add_textbox(Pt(50), Pt(306), Pt(560), Pt(160 if overflow else 40))
    frame = box.text_frame
    frame.word_wrap = True
    lines = ["市场启示：需求端持续回暖"] + (["渠道下沉带来新增量，竞争格局加速重塑"] * 4 if overflow else [])
    frame.text = lines[0]
    for line in lines[1:]:
        frame.add_paragraph().text = line
    for paragraph in frame.paragraphs:
        for run in paragraph.runs:
            run.font.size = Pt(16)
            run.font.color.rgb = RGBColor(255, 255, 255)
    deck.save(path)
    return path


def test_rendered_text_running_off_its_band_is_blocking(tmp_path) -> None:
    bad = render_deck(_band_deck(tmp_path / "bad.pptx", True), tmp_path / "r1")
    blocking = [i for i in bad["text_layout_issues"] if i.get("severity") == "block"]
    assert blocking and blocking[0]["code"] == "text_outside_container" and blocking[0]["page"] == 1
    good = render_deck(_band_deck(tmp_path / "good.pptx", False), tmp_path / "r2")
    assert not [i for i in good["text_layout_issues"] if i.get("severity") == "block"]
    # issues the original already had are not blamed on the edit
    assert new_issues(bad["text_layout_issues"], bad["text_layout_issues"]) == []


def test_filled_skeleton_has_no_rendered_text_overflow(tmp_path) -> None:
    init_deck(tmp_path / "deck", "测试", PLAN)
    _fill_placeholders(tmp_path / "deck")
    from ppt_agent.pptd import render_project
    built = render_project(tmp_path / "deck", tmp_path / "out")
    pptx = Path(built["pptx"])
    rendered = render_deck(pptx, tmp_path / "renders")
    assert not [i for i in rendered["text_layout_issues"] if i.get("severity") == "block"], rendered["text_layout_issues"]


def test_invalid_page_is_rejected_at_write_time(tmp_path) -> None:
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "src.pptx"))
    invented = "shapes:\n- {type: rect, x: 10}\ntext:\n- {value: 标题}\n"
    result = runtime.execute("write_file", {"path": "deck/pages/01.page", "content": invented})
    assert not result["ok"] and "elements" in result["error"] and "elementType" in result["error"]
    assert (tmp_path / "deck/pages/01.page").exists()          # saved, so edit_file can repair it
    broken = "elements:\n- {elementId: a, elementType: text, bounds: [0, 0, 10, 10]}\n"
    result = runtime.execute("write_file", {"path": "deck/pages/02.page", "content": broken})
    assert not result["ok"] and "content" in result["error"]
    fine = "elements:\n- {elementId: a, elementType: text, bounds: [0, 0, 10, 10], content: {text: hi}}\n"
    assert runtime.execute("write_file", {"path": "deck/pages/03.page", "content": fine})["ok"]
    assert runtime.execute("write_file", {"path": "notes.md", "content": "shapes: free text"})["ok"]


def test_long_toc_uses_two_columns_without_overlap(tmp_path) -> None:
    plan = [{"type": "cover", "title": "年度总结"}, {"type": "toc", "title": "目录"}]
    for i in range(1, 8):
        plan += [{"type": "divider", "title": f"第{i}章"}, {"type": "content", "title": f"内容{i}", "pattern": "list"}]
    plan.append({"type": "end", "title": "谢谢"})
    init_deck(tmp_path / "deck", "年度总结", plan)
    toc = yaml.safe_load(next((tmp_path / "deck" / "pages").glob("02-*.page")).read_text(encoding="utf-8"))
    boxes = [e["bounds"] for e in toc["elements"] if str(e["elementId"]).startswith("chapter-")]
    assert len(boxes) == 14
    for i, a in enumerate(boxes):
        assert a[1] + a[3] <= 470
        for b in boxes[i + 1:]:
            overlap = a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]
            assert not overlap, (a, b)


def test_title_count_claim_mismatch_is_a_warning(tmp_path) -> None:
    init_deck(tmp_path / "deck", "测试", [{"type": "content", "title": "日常自我关怀的五个练习", "pattern": "cards"}],
              require_bookends=False)
    _fill_placeholders(tmp_path / "deck")
    issues = [i for i in check(tmp_path / "deck")["issues"] if i["code"] == "title_count_mismatch"]
    assert issues and issues[0]["level"] == "warn"
    page = next((tmp_path / "deck" / "pages").glob("*.page"))
    page.write_text(page.read_text(encoding="utf-8").replace("五个练习", "三个练习"), encoding="utf-8")
    assert not [i for i in check(tmp_path / "deck")["issues"] if i["code"] == "title_count_mismatch"]


def test_expand_shrink_pages_must_descend_from_original_layouts(tmp_path) -> None:
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=3))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand", "target_pages": 4, "reason": "3→4"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    assembled = runtime.execute("assemble_pages", {"source": "deck", "output": "out",
                                                   "plan": [{"base": 1}, {"base": 2}, {"like": 2}, {"base": 3}]})
    assert assembled["ok"]
    pages = sorted((tmp_path / "out" / "pages").glob("*.page"))
    assert all(isinstance(yaml.safe_load(p.read_text(encoding="utf-8")).get("layoutFrom"), int) for p in pages)
    assert layout_provenance_issues(tmp_path / "out", tmp_path / "deck") == []
    # a page written from scratch (no original layout) is refused before rendering
    fresh = {"pageType": "content", "background": {"type": "solid", "color": "#FFFFFF"},
             "elements": [{"elementId": "t", "elementType": "text", "bounds": [60, 60, 800, 40], "content": {"text": "新页"}}]}
    pages[2].write_text(yaml.safe_dump(fresh, allow_unicode=True), encoding="utf-8")
    issues = layout_provenance_issues(tmp_path / "out", tmp_path / "deck")
    assert [i["code"] for i in issues] == ["page_without_original_layout"] and issues[0]["page"] == 3
    # v2 free expand: render_pptd no longer hard-blocks on original_layout provenance
    import shutil
    shutil.copytree(tmp_path / "out", tmp_path / "manual")
    rendered_manual = runtime.execute("render_pptd", {"path": "manual"})
    assert rendered_manual.get("stage") != "original_layout"
    # claiming an original page but replacing its look is caught; moving/resizing its cards is fine
    source_page = sorted((tmp_path / "deck" / "pages").glob("*.page"))[1]
    original = yaml.safe_load(source_page.read_text(encoding="utf-8"))
    original["background"] = {"type": "solid", "color": "#0B2545"}
    card = {"elementId": "card", "elementType": "shape", "shapeName": "rect", "bounds": [60, 150, 400, 200],
            "fill": {"type": "solid", "color": "#13315C"}}
    original["elements"].append(card)
    source_page.write_text(yaml.safe_dump(original, allow_unicode=True), encoding="utf-8")
    moved = {**original, "layoutFrom": 2, "elements": [*original["elements"][:-1], {**card, "bounds": [500, 120, 380, 260]}]}
    pages[2].write_text(yaml.safe_dump(moved, allow_unicode=True), encoding="utf-8")
    pages[1].write_text(yaml.safe_dump({**original, "layoutFrom": 2}, allow_unicode=True), encoding="utf-8")
    assert layout_provenance_issues(tmp_path / "out", tmp_path / "deck") == []
    replaced = {**fresh, "layoutFrom": 2,
                "elements": [*fresh["elements"], {**card, "fill": {"type": "solid", "color": "#FFFFFF"}}]}
    pages[2].write_text(yaml.safe_dump(replaced, allow_unicode=True), encoding="utf-8")
    issues = layout_provenance_issues(tmp_path / "out", tmp_path / "deck")
    assert [(i["page"], i["code"]) for i in issues] == [(3, "original_layout_not_kept")]


def test_inherited_overflow_survives_rewrap_and_issue_names_elements() -> None:
    baseline = [{"code": "text_outside_container", "text": "竞争壁垒。"}]
    assert new_issues([{"code": "text_outside_container", "text": "壁垒。"}], baseline) == []
    assert new_issues([{"code": "text_outside_container", "text": "。"}], [{"code": "text_outside_container", "text": "壁垒。"}])
    assert new_issues([{"code": "text_outside_container", "text": "新的一行"}], baseline)


def test_rendered_overflow_issue_names_pptd_elements(tmp_path) -> None:
    init_deck(tmp_path / "deck", "测试", [{"type": "content", "title": "三个要点", "pattern": "cards"}], require_bookends=False)
    _fill_placeholders(tmp_path / "deck")
    page = next((tmp_path / "deck" / "pages").glob("*.page"))
    data = yaml.safe_load(page.read_text(encoding="utf-8"))
    data["elements"] = [e for e in data["elements"] if e["elementId"] != "card-1-foot"]
    body = next(e for e in data["elements"] if e["elementId"] == "card-1-text")
    body["content"]["text"] = "这一段文字故意写得很长，超出卡片底边。" * 6
    body["bounds"][3] = 210                                  # card-1 ends at 472, the text runs to ~494
    page.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    from ppt_agent.pptd import render_project
    built = render_project(tmp_path / "deck", tmp_path / "out", editing=True)
    assert built["ok"], built
    issues = [i for i in render_deck(Path(built["pptx"]), tmp_path / "r")["text_layout_issues"] if i.get("container")]
    assert issues and issues[0]["container"] == "card-1" and issues[0]["text_element"] == "card-1-text"
    assert issues[0]["severity"] == "block" and "grow card-1" in issues[0]["hint"]


def test_rewriting_an_assembled_page_keeps_its_original_layout_link(tmp_path) -> None:
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=3))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2, "reason": "3→2"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    assert runtime.execute("assemble_pages", {"source": "deck", "output": "out",
                                              "plan": [{"base": 1}, {"base": 2, "absorb": [3]}]})["ok"]
    target = sorted((tmp_path / "out" / "pages").glob("*.page"))[1]
    data = yaml.safe_load(target.read_text(encoding="utf-8"))
    data.pop("layoutFrom")
    result = runtime.execute("write_file", {"path": f"out/pages/{target.name}", "content": yaml.safe_dump(data, allow_unicode=True)})
    assert result["ok"] and "layoutFrom" in result
    assert yaml.safe_load(target.read_text(encoding="utf-8"))["layoutFrom"] == 2


def test_assembled_base_survives_shell_rewrites_and_scratch_pages_warn_early(tmp_path) -> None:
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=3))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2, "reason": "3→2"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    assert runtime.execute("assemble_pages", {"source": "deck", "output": "out",
                                              "plan": [{"base": 1}, {"base": 2, "absorb": [3]}]})["ok"]
    for page in (tmp_path / "out" / "pages").glob("*.page"):       # a shell script rewrote every page
        data = yaml.safe_load(page.read_text(encoding="utf-8"))
        data.pop("layoutFrom", None)
        page.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    assert runtime._provenance(tmp_path / "out") == []
    scratch = "elements:\n- {elementId: a, elementType: text, bounds: [0, 0, 10, 10], content: {text: hi}}\n"
    result = runtime.execute("write_file", {"path": "other/pages/01.page", "content": scratch})
    assert result["ok"] and "warning" not in result          # shrink pages are written freely (11-07)



def test_configure_edit_announces_assemble_pages_for_expand(tmp_path) -> None:
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=2))
    result = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand", "target_pages": 3, "reason": "2→3"})
    assert "assemble_pages is available now" in result["assemble_next"]


def test_chart_label_matching_a_card_title_is_not_card_overflow(tmp_path) -> None:
    """opt23d e12 p8: a chart category '项目总投入' far below the card titled '项目总投入：4,800 万元' was
    attributed to the card ('ends 210pt below take-1'); delivery was refused 3 times for a card that fit."""
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    card = slide.shapes.add_shape(1, Pt(520), Pt(150), Pt(380), Pt(94))
    card.fill.solid(); card.fill.fore_color.rgb = RGBColor(0xEE, 0xF2, 0xF8); card.name = "PPTD:take-1:0"
    title = slide.shapes.add_textbox(Pt(588), Pt(157), Pt(300), Pt(20)); title.name = "PPTD:take-1-t:0"
    title.text_frame.text = "项目总投入：4,800 万元"
    data = CategoryChartData(); data.categories = ["项目总投入", "年化综合收益"]; data.add_series("万元", (4800, 8300))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Pt(40), Pt(300), Pt(440), Pt(220), data)
    path = tmp_path / "chart.pptx"; deck.save(path)
    subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp_path / 'lo_profile'}", "--headless", "--convert-to", "pdf", "--outdir", str(tmp_path), str(path)],
                   check=True, capture_output=True, timeout=120)
    issues = text_container_issues(path, tmp_path / "chart.pdf")
    assert not [i for i in issues if i.get("container") == "take-1"], issues
