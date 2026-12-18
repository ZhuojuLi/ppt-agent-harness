"""Topic expansion (11-05, replaces the 10-27 spread split): cover kept, each section of a full page on its own
re-composed page, contents page, gates against stretched single cards / paragraph walls / lost figures."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

import yaml
from pptx import Presentation
from pptx.util import Pt

from ppt_agent.content_map import compare_mapped
from ppt_agent.expand_plan import page_blocks, restructure_issues, restructure_plan
from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.tools import ToolRuntime

P = 12700


def _box(slide, x, y, w, h, text, size=12, card=False) -> Any:
    if card:
        shape = slide.shapes.add_shape(5, x * P, y * P, w * P, h * P)
        shape.fill.solid()
        from pptx.dml.color import RGBColor
        shape.fill.fore_color.rgb = RGBColor(0xE8, 0xF4, 0xFF)
        shape.line.fill.background()
        return shape
    box = slide.shapes.add_textbox(x * P, y * P, w * P, h * P)
    box.text_frame.word_wrap = True
    box.text_frame.text = text
    for paragraph in box.text_frame.paragraphs:
        for run in paragraph.runs:
            run.font.size = Pt(size)
    return box


PARA = ("这一段是原稿卡片里的说明文字，内容比较完整，包含背景、做法和预期结果，用来模拟内容很满的商务汇报页面正文。"
        "第二句继续补充执行细节与限制条件，第三句说明负责人、时间节点和验收口径，第四句再写一条风险提示和应对办法。")


def _full_deck(path) -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * P, 540 * P
    cover = deck.slides.add_slide(deck.slide_layouts[6])
    _box(cover, 60, 40, 840, 60, "新品上市计划（极简版）", 32)
    for k, (x, y) in enumerate([(60, 250), (495, 250), (60, 390), (495, 390)], 1):
        _box(cover, x, y, 405, 125, "", card=True)
        _box(cover, x + 15, y + 12, 370, 28, f"要点{k}：标题", 16)
        _box(cover, x + 15, y + 48, 370, 65, PARA[:60] + f"{k}00台", 11)
    for page, heads in ((2, ("01 市场机遇", "02 竞争格局", "03 目标用户")), (3, ("01 时间规划", "02 团队配置", "03 预算规划"))):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        _box(slide, 60, 40, 840, 60, f"第{page}页·三合一", 28)
        for k, head in enumerate(heads):
            x = 60 + k * 286
            _box(slide, x, 130, 266, 340, "", card=True)
            _box(slide, x + 20, 150, 226, 30, head, 18)
            _box(slide, x + 20, 205, 226, 50, f"{1850 + k * page}亿元", 24)
            _box(slide, x + 20, 280, 226, 170, PARA, 12)
            _box(slide, x + 20, 455, 226, 14, PARA[:40] + head, 9)
    deck.save(path)
    return path


def _runtime(tmp_path, original) -> Any:
    (tmp_path / "inputs").mkdir(exist_ok=True)
    (tmp_path / "inputs" / "o.pptx").write_bytes(Path(original).read_bytes())
    state = {"inputs": ["inputs/o.pptx"], "reviews": {}, "renders": {}, "seen_images": {}, "queued_images": [],
             "loaded_skills": []}
    from ppt_agent.skills import SkillRegistry
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None, vision=False), state, SkillRegistry(), None), state


def _pages(tmp_path, original) -> list[Any]:
    convert_pptx(original, tmp_path / "imp")
    manifest = yaml.safe_load((tmp_path / "imp" / "deck.pptd").read_text(encoding="utf-8"))
    return [yaml.safe_load((tmp_path / "imp" / p).read_text(encoding="utf-8")) for p in manifest["pages"]]


def test_sections_found_and_cover_never_split(tmp_path) -> None:
    pages = _pages(tmp_path, _full_deck(tmp_path / "o.pptx"))
    blocks = page_blocks(pages[1])["blocks"]
    assert [b["heading"] for b in blocks] == ["01 市场机遇", "02 竞争格局", "03 目标用户"]
    plan = restructure_plan(pages, 9)
    assert plan["roles"][0]["role"] == "cover"
    suggested = plan["suggested_plan"]
    assert suggested[0] == {"base": 1} and suggested[1] == {"contents": True} and len(suggested) == 9
    assert {"base": 2, "part": [2]} in suggested and not any(p.get("base") == 1 and p.get("part") for p in suggested)
    # Fewer pages: adjacent sections of one page share a page instead of dropping the contents page first.
    assert len(restructure_plan(pages, 6)["suggested_plan"]) == 6


def test_assemble_topic_pages_contents_and_plan_guards(tmp_path) -> None:
    original = _full_deck(tmp_path / "o.pptx")
    runtime, state = _runtime(tmp_path, original)
    configured = runtime.execute("configure_edit", {"original": "inputs/o.pptx", "policy": "expand",
                                                    "target_pages": 9, "reason": "3→9"})
    assert configured["volume_plan"]["mode"] == "restructure"
    plan = configured["volume_plan"]["suggested_plan"]
    convert_pptx(tmp_path / "inputs" / "o.pptx", tmp_path / "deck")
    bad = runtime.execute("assemble_pages", {"source": "deck", "output": "x1", "plan": plan[1:] + [{"base": 1}]})
    assert not bad["ok"] and "cover" in bad["error"]
    lost = [p for p in plan if p != {"base": 2, "part": [3]}] + [{"contents": True}]
    bad = runtime.execute("assemble_pages", {"source": "deck", "output": "x2", "plan": lost})
    assert not bad["ok"] and "sections [3]" in bad["error"]
    out = runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": plan})
    assert out["ok"], out
    kinds = [p["kind"] for p in out["pages"]]
    assert kinds[0] == "kept_page" and kinds[1] == "contents"
    assert sum(k.startswith("topic_page") for k in kinds) == 7 and "topic_page share 2/2" in kinds   # 8 topics -> 9
    number = next(n for n, p in enumerate(plan, 1) if p.get("base") == 2 and p.get("part") == [2])
    topic = yaml.safe_load((tmp_path / "d2" / "pages" / f"{number:02d}.page").read_text(encoding="utf-8"))
    texts = [e["content"]["text"] for e in topic["elements"] if isinstance(e.get("content"), dict)]
    assert "02 竞争格局" in texts and "01 市场机遇" not in texts and "第2页·三合一" in texts
    assert topic["layoutFrom"] == 2 and topic["topic_of"]["sections"] == ["02 竞争格局"]
    assert state["restructured_pages"] == [2, 3, 4, 5, 6, 7, 8, 9] and state["contents_pages"] == [2]
    assert "TOPIC MODE" in out["next"]


def _recomposed(path, cover_ok=True, wall=False, single=False, short=False) -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * P, 540 * P
    cover = deck.slides.add_slide(deck.slide_layouts[6])
    _box(cover, 60, 40, 840, 60, "新品上市计划", 32)
    for k in range(1, 5 if cover_ok else 2):
        _box(cover, 60, 200 + k * 60, 400, 28, f"要点{k}：标题", 16)
        _box(cover, 500, 200 + k * 60, 400, 28, PARA[:28] + f"{k}号", 11)
    page = deck.slides.add_slide(deck.slide_layouts[6])
    _box(page, 60, 40, 840, 60, "市场机遇｜需求扩容", 28)
    if single:
        _box(page, 60, 130, 840, 60, "01 市场机遇", 18)
        _box(page, 60, 200, 840, 280, PARA if wall else PARA[:30], 12)
    else:
        _box(page, 60, 130, 400, 60, "1850亿元", 36)
        _box(page, 60, 200, 400, 30, "2026年市场规模预测", 12)
        step = 40 if short else 115
        for k in range(3):
            _box(page, 500, 130 + k * step, 400, 30, f"驱动因素{k + 1}", 16)
            _box(page, 500, 160 + k * step, 400, 20 if short else 40, (PARA if wall and k == 0 else PARA[:28]), 12)
    deck.save(path)
    return path


def test_restructure_gates_block_stretched_cards_and_walls_but_pass_recomposed_pages(tmp_path) -> None:
    original = _recomposed(tmp_path / "o.pptx")
    good = restructure_issues(original, _recomposed(tmp_path / "good.pptx"), [2])
    assert good == []
    single = restructure_issues(original, _recomposed(tmp_path / "s.pptx", single=True, wall=True), [2])
    assert {i["code"] for i in single} == {"single_card_page", "paragraph_wall"}
    assert all(i["output_page"] == 2 for i in single)
    short = restructure_issues(original, _recomposed(tmp_path / "h.pptx", short=True), [2])
    assert [i["code"] for i in short] == ["page_half_empty"]          # o49 books p12: content stopped mid-page
    split_cover = restructure_issues(original, _recomposed(tmp_path / "c.pptx", cover_ok=False), [2])
    assert [i["code"] for i in split_cover] == ["cover_changed"]


def test_hollow_cards_are_blocked(tmp_path) -> None:
    """o49 智家 first run: three tall copied cards with two lines of text each (text reached 33-47% of the card)."""
    original = _recomposed(tmp_path / "o.pptx")
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * P, 540 * P
    deck.slides.add_slide(deck.slide_layouts[6])
    page = deck.slides.add_slide(deck.slide_layouts[6])
    _box(page, 60, 40, 840, 60, "执行｜团队配置", 28)
    for k in range(3):
        x = 60 + k * 286
        _box(page, x, 130, 266, 360, "", card=True)
        _box(page, x + 20, 145, 226, 30, f"要点{k}", 16)
        _box(page, x + 20, 185, 226, 290, PARA[:50], 12)
    hollow = tmp_path / "hollow.pptx"
    deck.save(hollow)
    codes = [i["code"] for i in restructure_issues(original, hollow, [2], cover_kept=False)]
    assert codes == ["cards_mostly_empty"]


def test_restructure_content_check_is_by_figure_not_by_line(tmp_path) -> None:
    original = _full_deck(tmp_path / "o.pptx")
    deck = Presentation(original)
    # Reword one paragraph (allowed) and drop a figure (blocked).
    slide = deck.slides[1]
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text == PARA:
            shape.text_frame.text = "改写后的要点"
            break
    for shape in slide.shapes:
        if shape.has_text_frame and shape.text_frame.text == "1852亿元":
            shape.text_frame.text = "规模"
    edited = tmp_path / "e.pptx"
    deck.save(edited)
    mapping = {"page_map": {"1": [1], "2": [2], "3": [3]}}
    result = compare_mapped(original, edited, "expand", 3, mapping, "restructure")
    codes = [i["code"] for i in result["issues"]]
    assert codes == ["number_lost"] and result["issues"][0]["numbers"] == ["1852"]
    assert result["reworded"]
    old = compare_mapped(original, edited, "expand", 3, mapping)
    assert "unaccounted_source_content" in {i["code"] for i in old["issues"]}   # other expand modes unchanged
