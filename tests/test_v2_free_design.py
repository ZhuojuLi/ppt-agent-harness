"""Regression tests for v2 free-design creation, chart readability, TOC advisory, and relaxed edit harness."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from pptx import Presentation

from ppt_agent.pptd import check, render_project
from ppt_agent.pptd_backend.render import _chart, _contrast_ratio
from ppt_agent.skills import SkillRegistry
from ppt_agent.style_packs import all_packs, pack_problems
from ppt_agent.tools import ToolRuntime


def _runtime(tmp_path, state=None) -> Any:
    state = {"loaded_skills": [], "renders": {}, "reviews": {}, "seen_images": {}, "queued_images": [], **(state or {})}
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None, vision=False, shell=False), state, SkillRegistry(), None), state


def test_chart_dark_background_and_dark_card_get_high_contrast_text_and_legend() -> None:
    page_dark = {
        "pageType": "content",
        "background": {"type": "solid", "color": "#0B1120"},
        "elements": [{
            "elementId": "c1", "elementType": "chart", "bounds": [60, 120, 600, 320],
            "title": "各季度收入对比",
            "data": {"cols": ["季度", "实际", "目标"], "rows": [["Q1", 10, 12], ["Q2", 15, 14]]},
            "series": [
                {"type": "bar", "name": "实际（亿）", "encode": {"x": "季度", "y": "实际"}, "dataLabels": {"show": True}},
                {"type": "bar", "name": "目标（亿）", "encode": {"x": "季度", "y": "目标"}},
            ],
            "legend": {"show": True, "position": "bottom"},
        }],
    }
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    proj = SimpleNamespace(manifest={"theme": {"colors": {"bg": "#0B1120", "ink": "#F5F7FA", "muted": "#475569", "accent": "#38BDF8"}}},
                           _current_page=page_dark)
    _chart(slide, page_dark["elements"][0], proj)
    ch = slide.shapes[0].chart
    assert ch.has_legend
    legend_hex = "#" + str(ch.legend.font.color.rgb)
    title_hex = "#" + str(ch.chart_title.text_frame.paragraphs[0].font.color.rgb)
    label_hex = "#" + str(ch.plots[0].data_labels.font.color.rgb)
    cat_hex = "#" + str(ch.category_axis.tick_labels.font.color.rgb)
    for col in (legend_hex, title_hex, label_hex, cat_hex):
        assert _contrast_ratio(col, "#0B1120") >= 4.5, f"{col} low contrast on #0B1120"

    # Light page, but chart sits inside a dark card shape underneath it.
    page_card = {
        "pageType": "content",
        "background": {"type": "solid", "color": "#FFFFFF"},
        "elements": [
            {"elementId": "card", "elementType": "shape", "shapeName": "rect", "bounds": [40, 100, 660, 360],
             "fill": {"type": "solid", "color": "#14213D"}},
            page_dark["elements"][0],
        ],
    }
    slide2 = deck.slides.add_slide(deck.slide_layouts[6])
    proj2 = SimpleNamespace(manifest={"theme": {"colors": {"bg": "#FFFFFF", "ink": "#1A1F2B", "muted": "#555555"}}},
                            _current_page=page_card)
    _chart(slide2, page_card["elements"][1], proj2)
    ch2 = slide2.shapes[0].chart
    assert _contrast_ratio("#" + str(ch2.legend.font.color.rgb), "#14213D") >= 4.5
    assert _contrast_ratio("#" + str(ch2.category_axis.tick_labels.font.color.rgb), "#14213D") >= 4.5


def test_toc_position_and_verbatim_chapter_advisory(tmp_path) -> None:
    (tmp_path / "pages").mkdir()
    (tmp_path / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "演示", "size": [960, 540],
        "theme": {"colors": {"bg": "#FFFFFF", "ink": "#111111"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
        "pages": ["pages/01.page", "pages/02.page", "pages/03.page", "pages/04.page", "pages/05.page"],
    }, allow_unicode=True))
    pages = [
        {"pageType": "cover", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 200, 600, 60], "content": {"text": "封面", "style": "$body"}}]},
        {"pageType": "content", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 40, 600, 40], "content": {"text": "提前出现的正文", "style": "$body"}}]},
        {"pageType": "toc", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 40, 600, 40], "content": {"text": "目录", "style": "$body"}},
                                         {"elementId": "items", "elementType": "text", "bounds": [60, 120, 600, 200], "content": {"text": "01 背景介绍\n02 不存在的章节", "style": "$body"}}]},
        {"pageType": "divider", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 200, 600, 60], "content": {"text": "背景介绍", "style": "$body"}}]},
        {"pageType": "divider", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 200, 600, 60], "content": {"text": "核心方案", "style": "$body"}}]},
    ]
    for i, p in enumerate(pages, 1):
        (tmp_path / f"pages/{i:02d}.page").write_text(yaml.safe_dump(p, allow_unicode=True))
    report = check(tmp_path)
    assert report["ok"] is True  # advisory only, never hard-blocks rendering
    codes = {i["code"] for i in report["issues"]}
    assert {"toc_position", "toc_body_mismatch"} <= codes


def test_all_seven_theme_skills_and_aesthetics_guide_available(monkeypatch, tmp_path) -> None:
    packs = all_packs()
    expected = {"academic-defense", "analysis-decision", "brand-creative", "business-stage",
                "education-training", "management-report", "tech-engineering"}
    assert expected <= set(packs)
    for pack_id in expected:
        assert pack_problems(pack_id) == []
    aesthetics = SkillRegistry().read("ppt-maker", "references/aesthetics.md")["content"]
    assert "Bento Grid" in aesthetics and "Neo-Brutalist" in aesthetics and "Scholarly Paper" in aesthetics

    # Omitting layout starts every slide as a clean free-design blank canvas (no old slots/deco-ring)
    monkeypatch.setenv("PPT_STYLE_PACKS", ",".join(sorted(expected)))
    runtime, _ = _runtime(tmp_path)
    out = runtime.execute("init_deck", {
        "path": "deck", "title": "路演", "style": "business-stage",
        "palette": {"main": "#2563EB", "accent": "#F59E0B"},
        "pages": [{"type": "cover", "title": "封面"}, {"type": "content", "title": "痛点"},
                  {"type": "content", "title": "方案"}, {"type": "end", "title": "行动"}],
    })
    assert out["ok"], out
    assert all(p.get("designMode") == "free" for p in out["pages"])
    p1 = yaml.safe_load((tmp_path / "deck/pages/01-cover.page").read_text())
    assert p1["elements"] == [] and p1["designMode"] == "free"


def test_free_page_keeps_custom_font_and_connect_works_without_pack(tmp_path) -> None:
    runtime, _ = _runtime(tmp_path)
    (tmp_path / "deck/pages").mkdir(parents=True)
    (tmp_path / "deck/deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "t", "size": [960, 540],
        "theme": {"colors": {"bg": "#FFFFFF", "ink": "#111111", "secondary": "#2563EB"},
                  "textStyles": {"body": {"fontFamily": "Noto Sans CJK SC", "fontSize": 14, "color": "$ink"}}},
        "pages": ["pages/01.page"],
    }, allow_unicode=True))
    page = {
        "designMode": "free", "pageType": "content", "headerless": True,
        "elements": [
            {"elementId": "a", "elementType": "shape", "shapeName": "rect", "bounds": [80, 180, 180, 80], "fill": {"type": "solid", "color": "#EEF2FF"}},
            {"elementId": "b", "elementType": "shape", "shapeName": "rect", "bounds": [520, 180, 180, 80], "fill": {"type": "solid", "color": "#EEF2FF"}},
            {"elementId": "edge", "elementType": "line", "connect": {"from": "a", "to": "b", "label": "流转"}},
            {"elementId": "t", "elementType": "text", "bounds": [80, 40, 500, 50],
             "content": {"text": "自定义衬线标题 3/5", "fontFamily": "Noto Serif CJK SC", "fontSize": 28, "color": "$ink"}},
        ],
    }
    res = runtime.execute("write_file", {"path": "deck/pages/01.page", "content": yaml.safe_dump(page, allow_unicode=True)})
    assert res["ok"], res
    saved = yaml.safe_load((tmp_path / "deck/pages/01.page").read_text())
    edge = next(e for e in saved["elements"] if e["elementId"] == "edge")
    assert edge.get("points")  # auto-routed even without pack/edit mode
    rendered = render_project(tmp_path / "deck", tmp_path / "out")
    assert rendered["ok"], rendered
    assert not any(i["code"] == "page_total_mismatch" for i in rendered["check"]["issues"])  # 3/5 fraction not misread


def test_chart_uses_calm_primary_navy_before_accent_and_honors_fillColor() -> None:
    page = {
        "pageType": "content",
        "background": {"type": "solid", "color": "#F9FAFB"},
        "elements": [{
            "elementId": "c-rev", "elementType": "chart", "bounds": [60, 120, 500, 260],
            "data": {"cols": ["城市", "营收"], "rows": [["上海", 1.58], ["杭州", 0.97]]},
            "series": [{"type": "bar", "name": "营收（亿元）", "encode": {"x": "城市", "y": "营收"}}],
        }, {
            "elementId": "c-explicit", "elementType": "chart", "bounds": [60, 120, 500, 260],
            "data": {"cols": ["渠道", "去年", "本期"], "rows": [["线上", 29, 37], ["线下", 71, 63]]},
            "series": [
                {"type": "bar", "name": "去年", "encode": {"x": "渠道", "y": "去年"}, "fillColor": "#94A3B8"},
                {"type": "bar", "name": "本期", "encode": {"x": "渠道", "y": "本期"}, "fillColor": "$primary"},
            ],
        }],
    }
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    proj = SimpleNamespace(
        manifest={"theme": {"colors": {"bg": "#F9FAFB", "primary": "#0F2744", "secondary": "#3B6EA5", "accent": "#B93815"}}},
        _current_page=page,
    )
    _chart(slide, page["elements"][0], proj)
    _chart(slide, page["elements"][1], proj)
    # Default series 0 picks deep navy primary (#0F2744), NOT alarm red accent (#B93815)
    assert str(slide.shapes[0].chart.series[0].format.fill.fore_color.rgb) == "0F2744"
    # Explicit fillColor is honored on both series
    assert str(slide.shapes[1].chart.series[0].format.fill.fore_color.rgb) == "94A3B8"
    assert str(slide.shapes[1].chart.series[1].format.fill.fore_color.rgb) == "0F2744"


def test_compaction_preserves_creation_deck_plan_and_live_page_backgrounds(monkeypatch, tmp_path) -> None:
    from ppt_agent.agent import Agent
    from ppt_agent.config import Config
    monkeypatch.setenv("PPT_STYLE_PACKS", ",".join(all_packs()))
    runtime, state = _runtime(tmp_path)
    out = runtime.execute("init_deck", {
        "path": "deck", "title": "论文答辩", "style": "academic-defense", "theme": "light",
        "pages": [{"type": "cover", "title": "封面"}, {"type": "toc", "title": "目录"},
                  {"type": "content", "title": "研究背景"}, {"type": "end", "title": "致谢"}],
    })
    assert out["ok"] and state["deck_plan"]["has_dividers"] is False
    # Write a light page on disk and trigger _compact() with empty notes
    (tmp_path / "deck/pages/03-content.page").write_text(yaml.safe_dump({
        "pageType": "content", "background": {"type": "solid", "color": "#FAF9F5"},
        "elements": [{"elementId": "t", "elementType": "text", "bounds": [60, 60, 400, 40], "content": {"text": "背景"}}],
    }, allow_unicode=True))
    cfg = Config(base_url="http://test", model="test", context_chars=2500)
    agent = Agent(tmp_path, cfg)
    state.update({
        "notes": "", "recent_tools": [], "turns": 12, "known_tokens": 1000, "compactions": 0,
        "messages": [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "task"},
            {"role": "assistant", "content": "a1 " + ("x" * 1600)},
            {"role": "assistant", "content": "a2 " + ("y" * 1600)},
            {"role": "assistant", "content": "a3"},
        ],
    })
    agent._compact(state)
    checkpoint_msg = state["messages"][2]["content"]
    assert '"has_dividers": false' in checkpoint_msg
    assert '"live_deck_pages"' in checkpoint_msg
    assert '"#FAF9F5"' in checkpoint_msg


def test_advisory_checks_flag_orphan_divider_duplicate_toc_watermark_and_fraction(tmp_path) -> None:
    (tmp_path / "pages").mkdir()
    (tmp_path / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "演示", "size": [960, 540],
        "theme": {"colors": {"bg": "#FFFFFF", "ink": "#111111"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
        "pages": [f"pages/{i:02d}.page" for i in range(1, 7)],
    }, allow_unicode=True))
    pages = [
        {"pageType": "cover", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 200, 600, 60], "content": {"text": "封面", "style": "$body"}}]},
        {"pageType": "toc", "elements": [
            {"elementId": "title", "elementType": "text", "bounds": [60, 40, 200, 40], "content": {"text": "目录", "style": "$body"}},
            {"elementId": "wm", "elementType": "text", "bounds": [760, 40, 120, 90], "content": {"text": "04", "fontSize": 78, "color": "#CCCCCC"}},
            {"elementId": "n1", "elementType": "text", "bounds": [60, 120, 40, 20], "content": {"text": "01", "style": "$body"}},
            {"elementId": "t1", "elementType": "text", "bounds": [110, 120, 300, 24], "content": {"text": "一、研究背景", "style": "$body"}},
            {"elementId": "n2", "elementType": "text", "bounds": [60, 160, 40, 20], "content": {"text": "02", "style": "$body"}},
            {"elementId": "t2", "elementType": "text", "bounds": [110, 160, 300, 24], "content": {"text": "二、研究方法", "style": "$body"}},
        ]},
        {"pageType": "content", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 40, 600, 40], "content": {"text": "内容一", "style": "$body"}}]},
        {"pageType": "divider", "elements": [
            {"elementId": "lbl", "elementType": "text", "bounds": [60, 58, 200, 20], "content": {"text": "( 03 / 04 )", "fontSize": 13}},
            {"elementId": "big", "elementType": "text", "bounds": [60, 82, 200, 160], "content": {"text": "03", "fontSize": 150}},
            {"elementId": "title", "elementType": "text", "bounds": [60, 250, 400, 50], "content": {"text": "二、研究方法", "style": "$body"}},
        ]},
        {"pageType": "content", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 40, 600, 40], "content": {"text": "内容二", "style": "$body"}}]},
        {"pageType": "end", "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 200, 600, 60], "content": {"text": "致谢", "style": "$body"}}]},
    ]
    for i, p in enumerate(pages, 1):
        (tmp_path / f"pages/{i:02d}.page").write_text(yaml.safe_dump(p, allow_unicode=True))
    report = check(tmp_path)
    assert report["ok"] is True  # all advisory warnings, never hard-blocks
    codes = {i["code"] for i in report["issues"]}
    assert {"orphan_divider", "toc_duplicate_numbering", "toc_watermark_number", "divider_redundant_label"} <= codes


def test_inconsistent_content_bg_catches_random_flips_and_allows_structural_polarity(tmp_path) -> None:
    def _build(sub, bg_color, page_specs) -> Any:
        root = tmp_path / sub
        (root / "pages").mkdir(parents=True)
        (root / "deck.pptd").write_text(yaml.safe_dump({
            "version": "v2", "title": "演示", "size": [960, 540],
            "theme": {"colors": {"bg": bg_color, "ink": "#111111"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
            "pages": [f"pages/{i:02d}.page" for i in range(1, len(page_specs) + 1)],
        }, allow_unicode=True))
        for i, (ptype, pbg) in enumerate(page_specs, 1):
            pg = {"pageType": ptype, "elements": [{"elementId": "title", "elementType": "text",
                                                   "bounds": [60, 40, 400, 40], "content": {"text": f"页{i}", "style": "$body"}}]}
            if pbg:
                pg["background"] = {"type": "solid", "color": pbg}
            (root / f"pages/{i:02d}.page").write_text(yaml.safe_dump(pg, allow_unicode=True))
        return check(root)

    # 1) Mixed dark & warm-white ordinary content pages (motus ds4 bad pattern) -> flagged!
    r_mixed = _build("mixed", "#0E1117", [
        ("cover", "#0E1117"), ("toc", "#0E1117"), ("content", "#0E1117"),
        ("content", "#F5F2EB"), ("content", "#0E1117"), ("end", "#0E1117"),
    ])
    assert r_mixed["ok"] is True
    assert "inconsistent_content_bg" in {i["code"] for i in r_mixed["issues"]}

    # 2) Structural polarity (v5/k04 good pattern: dark cover/dividers/closing + all-light content/TOC) -> 0 warnings!
    r_struct = _build("struct", "#F6F8FA", [
        ("cover", "#0E1117"), ("toc", "#F6F8FA"), ("divider", "#0E1117"),
        ("content", "#F6F8FA"), ("divider", "#0E1117"), ("content", "#F6F8FA"), ("end", "#0E1117"),
    ])
    assert "inconsistent_content_bg" not in {i["code"] for i in r_struct["issues"]}

    # 3) All-dark monochrome -> 0 warnings!
    r_dark = _build("dark", "#0E1117", [
        ("cover", "#0E1117"), ("toc", "#0E1117"), ("content", "#0E1117"),
        ("content", "#141923"), ("end", "#0E1117"),
    ])
    assert "inconsistent_content_bg" not in {i["code"] for i in r_dark["issues"]}

    # 4) Keynote Spotlight Rhythm in business-stage (2+ dark hero slides + 2+ crisp light slides) -> 0 warnings!
    root_spot = tmp_path / "spotlight"
    (root_spot / "pages").mkdir(parents=True)
    (root_spot / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "产品发布", "style": "business-stage", "size": [960, 540],
        "theme": {"colors": {"bg": "#F5F6F3", "ink": "#111613"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
        "pages": [f"pages/{i:02d}.page" for i in range(1, 8)],
    }, allow_unicode=True))
    spot_specs = [
        ("cover", "#0F1311"), ("content", "#F5F6F3"), ("content", "#0F1311"),
        ("content", "#F5F6F3"), ("content", "#0F1311"), ("content", "#F5F6F3"), ("end", "#0F1311"),
    ]
    for i, (ptype, pbg) in enumerate(spot_specs, 1):
        pg = {"pageType": ptype, "background": {"type": "solid", "color": pbg},
              "elements": [{"elementId": "title", "elementType": "text", "bounds": [60, 40, 400, 40], "content": {"text": f"页{i}", "style": "$body"}}]}
        (root_spot / f"pages/{i:02d}.page").write_text(yaml.safe_dump(pg, allow_unicode=True))
    assert "inconsistent_content_bg" not in {i["code"] for i in check(root_spot)["issues"]}


def test_free_cover_restraint_flags_overcrowded_and_logistics_and_allows_minimal_cover(tmp_path) -> None:
    def _check_cover(sub, cover_texts) -> Any:
        root = tmp_path / sub
        (root / "pages").mkdir(parents=True)
        (root / "deck.pptd").write_text(yaml.safe_dump({
            "version": "v2", "title": "奇趣童年岛", "size": [960, 540],
            "theme": {"colors": {"bg": "#F6E7DC", "ink": "#1A1A1A"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
            "pages": ["pages/01.page"],
        }, allow_unicode=True))
        pg = {
            "pageType": "cover", "coverDesign": "free", "headerless": True,
            "elements": [
                {"elementId": f"t{i}", "elementType": "text", "bounds": [60, 60 + i * 40, 400, 34],
                 "content": {"text": txt, "style": "$body"}}
                for i, txt in enumerate(cover_texts)
            ],
        }
        (root / "pages/01.page").write_text(yaml.safe_dump(pg, allow_unicode=True))
        return check(root)

    # 1) Overcrowded c3 ds4 cover (7 blocks + redundant subtitle + hours + venue + draft note) -> flagged!
    r_bad = _check_cover("bad", [
        "六一国际儿童节 · 活动策划方案",
        "奇趣童年岛",
        "亲子游园会 · 一本护照逛五座岛",
        "孩子拿着护照跑岛、集章、换礼物，家长只负责陪玩。",
        "6月1日 09:00–16:30",
        "场地：社区广场 / 校园操场 / 商业中庭（待定）",
        "方案草案 v1 · 供讨论",
    ])
    assert r_bad["ok"] is True
    assert "cover_overcrowded" in {i["code"] for i in r_bad["issues"]}

    # 2) Clean graceful minimalist cover (4 blocks, 40 chars, no logistics) -> 0 warnings!
    r_good = _check_cover("good", [
        "六一国际儿童节 · 活动策划方案",
        "奇趣童年岛",
        "亲子游园会 · 一本护照逛五座岛",
        "2026 年 6 月",
    ])
    assert "cover_overcrowded" not in {i["code"] for i in r_good["issues"]}

    # 3) Product name shrunk to 12pt kicker + source disclaimer (motus ds4 bad pattern) -> flagged!
    root = tmp_path / "motus_bad"
    (root / "pages").mkdir(parents=True)
    (root / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "RoboCore · 通用具身大脑基座", "size": [960, 540],
        "theme": {"colors": {"bg": "#0E1117", "ink": "#F8FAFC"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
        "pages": ["pages/01.page"],
    }, allow_unicode=True))
    (root / "pages/01.page").write_text(yaml.safe_dump({
        "pageType": "cover", "coverDesign": "free", "headerless": True,
        "elements": [
            {"elementId": "k", "elementType": "text", "bounds": [60, 100, 260, 20], "content": {"text": "ROBO CORE", "fontSize": 12}},
            {"elementId": "t", "elementType": "text", "bounds": [60, 160, 420, 100], "content": {"text": "给机器人一个通用的具身大脑", "fontSize": 46}},
            {"elementId": "s", "elementType": "text", "bounds": [60, 440, 400, 20], "content": {"text": "内容整理自 docs.robocore.org 与公开报道", "fontSize": 11}},
        ],
    }, allow_unicode=True))
    r_motus = check(root)
    assert any(i["code"] == "cover_overcrowded" and "RoboCore" in i["detail"] and "内容整理自" in i["detail"]
               for i in r_motus["issues"])


def test_fake_textbox_table_flags_scattered_grid_and_allows_native_table(tmp_path) -> None:
    root = tmp_path / "fake_tbl"
    (root / "pages").mkdir(parents=True)
    (root / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "测试", "size": [960, 540],
        "theme": {"colors": {"bg": "#FAF9F5", "ink": "#1A1A1A"}, "textStyles": {"body": {"fontSize": 13, "color": "$ink"}}},
        "pages": ["pages/01.page"],
    }, allow_unicode=True))
    els = []
    for r in range(6):
        for c in range(4):
            els.append({
                "elementId": f"c_{r}_{c}", "elementType": "text",
                "bounds": [60 + c * 90, 130 + r * 24, 80, 20],
                "content": {"text": f"v{r}{c}", "style": "$body"},
            })
    (root / "pages/01.page").write_text(yaml.safe_dump({"pageType": "content", "layout": "free", "elements": els}, allow_unicode=True))
    rep = check(root)
    assert rep["ok"] is True
    assert "fake_textbox_table" in {i["code"] for i in rep["issues"]}


def test_border_type_none_never_renders_black_outline() -> None:
    from types import SimpleNamespace

    from pptx import Presentation
    from pptx.enum.dml import MSO_FILL

    from ppt_agent.pptd_backend.render import _shape

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    proj = SimpleNamespace(manifest={"theme": {"colors": {"bg": "#0F2744"}}})
    for idx, border in enumerate([{"type": "none"}, {"style": "none"}, {"color": "transparent"}, {}]):
        shapes = _shape(slide, {
            "elementId": f"s{idx}", "elementType": "shape", "shapeName": "rect",
            "bounds": [100, 100 + idx * 20, 200, 2],
            "fill": {"type": "solid", "color": "#9AB4CE"},
            "border": border,
        }, proj)
        assert shapes[0].line.fill.type == MSO_FILL.BACKGROUND


def test_line_element_reads_line_alias_and_lifts_invisible_dark_arrows() -> None:
    from types import SimpleNamespace

    from pptx import Presentation

    from ppt_agent.pptd_backend.render import _contrast_ratio, _line_element

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    proj = SimpleNamespace(
        manifest={"theme": {"colors": {"bg": "#0E1117", "line": "#2A313D"}}},
        _current_page={"background": {"type": "solid", "color": "#0E1117"}},
    )
    # 1) Model writes `line: {color: '#5B6675', width: 1.25}` on a dark slide (motus ds4 P6 bug!)
    c1 = _line_element(slide, {
        "elementId": "c1", "elementType": "line",
        "bounds": [240, 218, 60, 0], "viewBox": [60, 1], "points": "0,0 60,0",
        "connect": {"from": "n1", "to": "n2"}, "endArrow": "triangle",
        "line": {"color": "#5B6675", "width": 1.25},
    }, proj)[0]
    rgb1 = "#" + str(c1.line.color.rgb)
    assert rgb1 != "#000000"
    assert _contrast_ratio(rgb1, "#0E1117") >= 3.5

    # 2) Omitted color or pure-black arrow on dark slide -> automatically lifted to crisp visible contrast!
    c2 = _line_element(slide, {
        "elementId": "c2", "elementType": "line",
        "bounds": [240, 260, 60, 0], "viewBox": [60, 1], "points": "0,0 60,0",
        "endArrow": "triangle", "border": {"color": "#000000", "width": 1},
    }, proj)[0]
    rgb2 = "#" + str(c2.line.color.rgb)
    assert _contrast_ratio(rgb2, "#0E1117") >= 3.5


def test_curated_palettes_all_pass_wcag_and_randomize_in_free_mode(monkeypatch, tmp_path) -> None:
    from ppt_agent.style_packs import (
        CURATED_PALETTES,
        _luminance,
        apply_curated_preset,
        apply_palette,
        contrast,
        load_pack,
    )

    monkeypatch.setenv("PPT_STYLE_PACKS", ",".join(all_packs()))
    # Every curated palette across all 7 packs must deliver crisp light surfaces (L>=0.90), pure-white elevated
    # panels (#FFFFFF), deep velvety dark alt_bg (L<=0.05), luminous alt_accent (>=6:1), exact vivid/accent hues
    # untouched, and readable neutral ink!
    for pack_id, pool in CURATED_PALETTES.items():
        assert len(pool) >= 6
        pack = load_pack(pack_id)
        base_colors = yaml.safe_load((pack["root"] / pack["themes"][pack["default_theme"]]).read_text())["theme"]["colors"]
        for preset in pool:
            colors = apply_curated_preset(base_colors, preset)
            assert _luminance(colors["bg"]) >= 0.90, f"{pack_id} {preset['name']} bg too muddy: {colors['bg']}"
            assert colors["panel"].upper() == "#FFFFFF", f"{pack_id} {preset['name']} panel must be crisp white"
            assert contrast(colors["ink"], colors["bg"]) >= 7.0
            assert colors["accent"].upper() == preset["accent"].upper()
            assert colors["secondary"].upper() == preset["main"].upper()
            assert colors["primary"].upper() == preset["main"].upper()
            assert colors["vivid"].startswith("#")
            if "alt_bg" in colors and "alt_ink" in colors:
                assert _luminance(colors["alt_bg"]) <= 0.05, f"{pack_id} {preset['name']} alt_bg not deep enough"
                assert contrast(colors["alt_ink"], colors["alt_bg"]) >= 7.0
                assert contrast(colors["alt_accent"], colors["alt_bg"]) >= 6.0, (pack_id, preset["name"], colors["alt_accent"], colors["alt_bg"])
            # Also verify custom apply_palette stays crisp (L>=0.90) AND preserves exact chosen main/accent untouched
            custom, _ = apply_palette(base_colors, {"main": preset["main"], "accent": preset["accent"]})
            assert _luminance(custom["bg"]) >= 0.90
            assert _luminance(custom["panel"]) >= 0.94
            assert custom["secondary"].upper() == preset["main"].upper()
            assert custom["accent"].upper() == preset["accent"].upper()

    # Calling init_deck without palette in free mode picks a curated preset and exposes palette_preset + vivid token
    runtime, _ = _runtime(tmp_path)
    out = runtime.execute("init_deck", {
        "path": "deck_curated", "title": "演示", "style": "education-training",
        "pages": [{"type": "cover", "title": "封面"}, {"type": "content", "title": "正文"},
                  {"type": "content", "title": "正文二"}, {"type": "end", "title": "致谢"}],
    })
    assert out["ok"] is True
    assert out["palette_preset"] in {p["name"] for p in CURATED_PALETTES["education-training"]}
    assert "vivid" in out["palette_tokens"]


def test_palette_preserves_exact_hex_and_init_deck_seeds_spotlight_rhythm(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", ",".join(all_packs()))
    runtime, _ = _runtime(tmp_path)

    # 1) Custom bright accent (#E7A23A) & vivid lime (#B8E935) are NEVER darkened to muddy brown;
    #    11-page business-stage light deck automatically seeds non-adjacent dark Keynote spotlight slides!
    pages_11 = [{"type": "cover", "title": "DJI Power 1000"}] + [
        {"type": "content", "title": f"卖点 {i}"} for i in range(1, 10)
    ] + [{"type": "end", "title": "购买入口"}]
    b01 = runtime.execute("init_deck", {
        "path": "b01_deck", "title": "DJI Power 1000", "style": "business-stage", "theme": "light",
        "palette": {"main": "#14532D", "accent": "#E7A23A", "vivid": "#B8E935"},
        "pages": pages_11,
    })
    assert b01["ok"], b01
    toks = b01["palette_tokens"]
    assert toks["primary"].upper() == "#14532D"
    assert toks["secondary"].upper() == "#14532D"
    assert toks["accent"].upper() == "#E7A23A"
    assert toks["vivid"].upper() == "#B8E935"
    assert toks["alt_accent"].upper() == "#B8E935"
    assert any("unchanged" in n for n in b01["palette"]["notes"])
    # Check seeded alternating dark/light spotlight pages on disk
    dark_nums = [p["page"] for p in b01["pages"] if p["tone"] == "dark"]
    assert 1 in dark_nums and 11 in dark_nums
    dark_content = [n for n in dark_nums if 1 < n < 11]
    assert len(dark_content) >= 2 and all(b - a >= 2 for a, b in zip(dark_content, dark_content[1:]))
    for p in b01["pages"]:
        pg = yaml.safe_load((tmp_path / p["file"]).read_text())
        expected_bg = "$alt_bg" if p["tone"] == "dark" else "$bg"
        assert pg["background"]["color"] == expected_bg

    # 2) tech-engineering dark-primary deck with explicit tone='light' UI pages (obsidian + warm ivory contrast)
    #    and analogous-blue advisory note (still preserving exact chosen hexes!)
    motus = runtime.execute("init_deck", {
        "path": "motus_deck", "title": "RoboCore", "style": "tech-engineering", "theme": "dark",
        "palette": {"main": "#16305C", "accent": "#007A8D"},
        "pages": [
            {"type": "cover", "title": "RoboCore"},
            {"type": "content", "title": "定位", "tone": "light"},
            {"type": "content", "title": "架构总览"},
            {"type": "content", "title": "跨本体", "visual": "四个大数字 + 机器人真图（深色聚光页）"},
            {"type": "content", "title": "平台界面", "tone": "light"},
            {"type": "end", "title": "共建生态"},
        ],
    })
    assert motus["ok"], motus
    assert motus["palette_tokens"]["secondary"].upper() == "#16305C"
    assert motus["palette_tokens"]["accent"].upper() == "#007A8D"
    assert any("analogous" in n for n in motus["palette"]["notes"])
    # alt_bg on dark theme is crisp light warm ivory so tone='light' pages work cleanly!
    from ppt_agent.style_packs import _luminance
    assert _luminance(motus["palette_tokens"]["alt_bg"]) >= 0.90
    tones = [p["tone"] for p in motus["pages"]]
    assert tones == ["dark", "light", "dark", "dark", "light", "dark"]
    assert yaml.safe_load((tmp_path / motus["pages"][1]["file"]).read_text())["background"]["color"] == "$alt_bg"
    assert yaml.safe_load((tmp_path / motus["pages"][2]["file"]).read_text())["background"]["color"] == "$bg"


def test_duplicate_large_photo_across_cover_and_closing_is_flagged(tmp_path) -> None:
    root = tmp_path / "dup_img"
    (root / "pages").mkdir(parents=True)
    (root / "media").mkdir(parents=True)
    # Create a tiny valid PNG file
    from PIL import Image
    Image.new("RGB", (400, 240), "#112233").save(root / "media/hero.png")
    Image.new("RGB", (64, 64), "#FFFFFF").save(root / "media/logo.png")
    (root / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "测试", "size": [960, 540],
        "theme": {"colors": {"bg": "#FFFFFF", "ink": "#111111"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
        "pages": ["pages/01.page", "pages/02.page"],
    }, allow_unicode=True))
    p1 = {"pageType": "cover", "elements": [
        {"elementId": "hero", "elementType": "image", "bounds": [0, 0, 960, 540], "src": "media/hero.png"},
        {"elementId": "logo", "elementType": "image", "bounds": [40, 30, 80, 30], "src": "media/logo.png"},
    ]}
    p2 = {"pageType": "end", "elements": [
        {"elementId": "hero-end", "elementType": "image", "bounds": [460, 0, 500, 540], "src": "media/hero.png"},
        {"elementId": "logo-end", "elementType": "image", "bounds": [40, 30, 80, 30], "src": "media/logo.png"},
    ]}
    (root / "pages/01.page").write_text(yaml.safe_dump(p1, allow_unicode=True))
    (root / "pages/02.page").write_text(yaml.safe_dump(p2, allow_unicode=True))
    rep = check(root)
    assert rep["ok"] is True
    dup_issues = [i for i in rep["issues"] if i["code"] == "duplicate_photo"]
    # Flags the repeated large hero photo (page 2), ignores the small 80x30 corner logo!
    assert len(dup_issues) == 1
    assert dup_issues[0]["page"] == 2 and "hero.png" in dup_issues[0]["detail"]


def test_crimson_never_turns_pink_on_dark_and_cover_orphan_vertical_bar_is_flagged(tmp_path) -> None:
    import colorsys

    from ppt_agent.style_packs import _readable, _rgb, contrast

    # 1) Deep crimson #BE123C lifted on dark navy #142A45 shifts warm (coral/orange), NEVER Barbie pink (hue 0.85..0.99)
    lifted = _readable("#BE123C", "#142A45", 4.5)
    assert contrast(lifted, "#142A45") >= 4.5
    h, _, _ = colorsys.rgb_to_hls(*_rgb(lifted))
    assert not (0.80 <= h <= 0.99), f"expected warm shift, got pink {lifted} (h={h:.3f})"

    # 2) Tall vertical divider bar on cover with empty right half (k04 ds6 P1 pattern) -> flagged!
    root = tmp_path / "orphan_vbar"
    (root / "pages").mkdir(parents=True)
    (root / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "华东区域经营汇报", "size": [960, 540],
        "theme": {"colors": {"bg": "#142A45", "ink": "#F8FAFC"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
        "pages": ["pages/01.page"],
    }, allow_unicode=True))
    (root / "pages/01.page").write_text(yaml.safe_dump({
        "pageType": "cover", "designMode": "free", "layout": "free",
        "elements": [
            {"elementId": "band-1", "elementType": "shape", "shapeName": "rect", "bounds": [632, 0, 328, 540], "fill": {"type": "solid", "color": "#1B3453"}},
            {"elementId": "accent-bar", "elementType": "shape", "shapeName": "rect", "bounds": [632, 0, 4, 540], "fill": {"type": "solid", "color": "#F59E0B"}},
            {"elementId": "main-title", "elementType": "text", "bounds": [80, 184, 520, 130], "content": {"text": "华东区域经营汇报", "fontSize": 50}},
        ],
    }, allow_unicode=True))
    rep = check(root)
    assert rep["ok"] is True
    assert "cover_orphan_vertical_line" in {i["code"] for i in rep["issues"]}


def test_cover_craft_cutout_glow_and_white_photo_on_dark_bg_detection(tmp_path) -> None:
    from PIL import Image, ImageDraw

    from ppt_agent.cover_craft import cutout_white_bg, is_white_backdrop, make_ambient_backdrop

    # Build a synthetic studio product photo: dark product box centered on pure white background
    media = tmp_path / "media"
    media.mkdir()
    src = media / "prod.jpg"
    im = Image.new("RGB", (400, 300), "#FFFFFF")
    ImageDraw.Draw(im).rectangle((100, 80, 300, 220), fill="#2B3038")
    ImageDraw.Draw(im).rectangle((140, 120, 180, 160), fill="#FFFFFF")  # interior white logo must survive!
    im.save(src, format="JPEG", quality=95)
    assert is_white_backdrop(src) is True

    # 1) check() flags white-backdrop product photo pasted on dark slide
    (tmp_path / "pages").mkdir()
    (tmp_path / "deck.pptd").write_text(yaml.safe_dump({
        "version": "v2", "title": "产品发布", "size": [960, 540],
        "theme": {"colors": {"bg": "#101216", "ink": "#F8FAFC"}, "textStyles": {"body": {"fontSize": 16, "color": "$ink"}}},
        "pages": ["pages/01.page"],
    }, allow_unicode=True))
    (tmp_path / "pages/01.page").write_text(yaml.safe_dump({
        "pageType": "cover", "designMode": "free", "layout": "free",
        "background": {"type": "solid", "color": "#101216"},
        "elements": [
            {"elementId": "hero", "elementType": "image", "bounds": [480, 90, 400, 300], "src": "media/prod.jpg"},
            {"elementId": "t", "elementType": "text", "bounds": [60, 200, 380, 60], "content": {"text": "产品发布", "fontSize": 56}},
        ],
    }, allow_unicode=True))
    rep_before = check(tmp_path)
    assert "white_photo_on_dark_bg" in {i["code"] for i in rep_before["issues"]}

    # 2) cutout_white_bg removes exterior white to transparent PNG while preserving interior white logo!
    cut = media / "prod-cutout.png"
    res = cutout_white_bg(src, cut)
    assert res["ok"] is True and res["removed_bg_pct"] > 50
    assert is_white_backdrop(cut) is False
    with Image.open(cut) as out_im:
        assert out_im.mode == "RGBA"
        assert out_im.getpixel((2, 2))[3] == 0  # transparent corner!
        cx, cy = out_im.width // 2, out_im.height // 2
        assert out_im.getpixel((cx, cy))[3] == 255  # solid product interior!

    # 3) Switching src to transparent cutout clears the white_photo_on_dark_bg warning
    (tmp_path / "pages/01.page").write_text(yaml.safe_dump({
        "pageType": "cover", "designMode": "free", "layout": "free",
        "background": {"type": "solid", "color": "#101216"},
        "elements": [
            {"elementId": "hero", "elementType": "image", "bounds": [480, 90, 400, 300], "src": "media/prod-cutout.png"},
            {"elementId": "t", "elementType": "text", "bounds": [60, 200, 380, 60], "content": {"text": "产品发布", "fontSize": 56}},
        ],
    }, allow_unicode=True))
    rep_after = check(tmp_path)
    assert "white_photo_on_dark_bg" not in {i["code"] for i in rep_after["issues"]}

    # 4) Ambient glow backdrop generator outputs crisp 1920x1080 PNG
    glow = media / "cover-glow.png"
    gres = make_ambient_backdrop(glow, bg="#0B1324", glow1="#1D4ED8", glow2="#F59E0B", pos="right", grid=True)
    assert gres["ok"] is True and glow.is_file() and Image.open(glow).size == (1920, 1080)

    # 5) Full-bleed cover photo shifted right leaving a black left bar triggers cover_image_hard_seam;
    #    make_photo_scrim produces a seamless 1920x1080 full-bleed cover with zero edge bar!
    from ppt_agent.cover_craft import has_hard_edge_bar, make_photo_scrim
    raw_scene = media / "scene.jpg"
    scene = Image.new("RGB", (600, 360), "#2A4035")
    sdraw = ImageDraw.Draw(scene)
    for y in range(0, 360, 12):
        sdraw.rectangle((0, y, 600, y + 6), fill="#5E7265" if (y // 12) % 2 else "#1F2E26")
    scene.save(raw_scene, format="JPEG", quality=92)
    shifted = Image.new("RGB", (640, 360), (16, 25, 23))
    shifted.paste(scene, (60, 0))  # simulates build_cover.py SHIFT=140 bug!
    bad_cover = media / "bad-shifted.jpg"
    shifted.save(bad_cover, format="JPEG", quality=92)
    assert has_hard_edge_bar(bad_cover) is not None
    (tmp_path / "pages/01.page").write_text(yaml.safe_dump({
        "pageType": "cover", "designMode": "free", "layout": "free",
        "elements": [
            {"elementId": "bg", "elementType": "image", "bounds": [0, 0, 960, 540], "src": "media/bad-shifted.jpg"},
            {"elementId": "t", "elementType": "text", "bounds": [60, 200, 380, 60], "content": {"text": "产品发布", "fontSize": 56}},
        ],
    }, allow_unicode=True))
    assert "cover_image_hard_seam" in {i["code"] for i in check(tmp_path)["issues"]}

    clean_cover = media / "clean-scrim.jpg"
    sres = make_photo_scrim(raw_scene, clean_cover, side="left", color="#0F1311", strength=0.84)
    assert sres["ok"] is True and Image.open(clean_cover).size == (1920, 1080)
    assert has_hard_edge_bar(clean_cover) is None


def test_round_rect_normalizes_percentage_adjustments_and_uses_crisp_default_corners() -> None:
    from ppt_agent.pptd_backend.render import _shape

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    proj = SimpleNamespace(manifest={"theme": {"colors": {"bg": "#FFFFFF", "primary": "#273449"}}})

    # 1) Model writes adjustments: [6] thinking 6% (previously clamped to 0.5 giant oval/pill on k04 P3/P8!)
    s_pct = _shape(slide, {
        "elementId": "hero", "elementType": "shape", "shapeName": "roundRect",
        "bounds": [60, 118, 380, 300], "fill": {"type": "solid", "color": "$primary"},
        "adjustments": [6],
    }, proj)[0]
    assert abs(s_pct.adjustments[0] - 0.06) < 1e-4

    # 2) Valid normalized [0.12] stays exact
    s_norm = _shape(slide, {
        "elementId": "norm", "elementType": "shape", "shapeName": "roundRect",
        "bounds": [60, 118, 380, 120], "fill": {"type": "solid", "color": "$primary"},
        "adjustments": [0.12],
    }, proj)[0]
    assert abs(s_norm.adjustments[0] - 0.12) < 1e-4

    # 3) Omitted adjustments on large card gets crisp ~6pt corner (not PowerPoint's bulbous 0.1667!)
    s_def = _shape(slide, {
        "elementId": "def", "elementType": "shape", "shapeName": "roundRect",
        "bounds": [60, 118, 380, 300], "fill": {"type": "solid", "color": "$primary"},
    }, proj)[0]
    assert s_def.adjustments[0] <= 0.025
