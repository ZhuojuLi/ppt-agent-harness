"""init_deck skeleton + creation consistency checks."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

import pytest
import yaml

from ppt_agent.deck_init import PATTERNS, init_deck
from ppt_agent.pptd import check, render_project

PLAN = [
    {"type": "cover", "title": "儿童节亲子活动策划"},
    {"type": "toc", "title": "三件事讲清这场活动"},
    {"type": "divider", "title": "活动设计"},
    {"type": "content", "title": "四个环节串起半天流程", "pattern": "process"},
    {"type": "content", "title": "预算向互动区倾斜", "pattern": "chart"},
    {"type": "divider", "title": "执行保障"},
    {"type": "content", "title": "三项保障缺一不可", "pattern": "cards"},
    {"type": "end", "title": "下周五前确认场地与预算"},
]


def _fill_placeholders(project: Path) -> None:
    for page in (project / "pages").glob("*.page"):
        page.write_text(page.read_text(encoding="utf-8").replace("【待填", "【示例"), encoding="utf-8")


def test_init_deck_builds_numbered_consistent_project(tmp_path) -> None:
    result = init_deck(tmp_path / "deck", "儿童节亲子活动策划", PLAN)
    manifest = yaml.safe_load((tmp_path / "deck" / "deck.pptd").read_text(encoding="utf-8"))
    assert manifest["totalPages"] == 8 and len(manifest["pages"]) == 8
    pages = [yaml.safe_load((tmp_path / "deck" / p).read_text(encoding="utf-8")) for p in manifest["pages"]]
    assert [p["pageType"] for p in pages] == [p["type"] for p in PLAN]
    def by_id(page: dict[str, Any]) -> dict[str, Any]:
        return {e["elementId"]: e for e in page["elements"]}
    assert by_id(pages[0])["title"]["content"]["text"] == "儿童节亲子活动策划"
    assert by_id(pages[3])["page-no"]["content"]["text"] == "04 / 08"
    assert by_id(pages[3])["kicker"]["content"]["text"] == "01 · 活动设计"
    assert by_id(pages[6])["kicker"]["content"]["text"] == "02 · 执行保障"
    assert by_id(pages[5])["badge-num"]["content"]["text"] == "02"
    assert by_id(pages[5])["kicker"]["content"]["text"] == "PART 02 · 共 02 章"
    toc = by_id(pages[1])
    assert [toc[f"chapter-{i}"]["content"]["text"] for i in (1, 2)] == ["活动设计", "执行保障"]
    assert "chapter-3" not in toc
    assert [p["pattern"] for p in result["pages"] if p["type"] == "content"] == ["process", "chart", "cards"]


def test_placeholders_block_render_and_filled_skeleton_renders(tmp_path) -> None:
    init_deck(tmp_path / "deck", "测试", PLAN)
    report = check(tmp_path / "deck")
    assert not report["ok"] and any(i["code"] == "placeholder_text" for i in report["issues"])
    _fill_placeholders(tmp_path / "deck")
    report = check(tmp_path / "deck")
    assert report["ok"], [i for i in report["issues"] if i["level"] == "error"]
    assert not [i for i in report["issues"] if i["code"] in ("header_drift", "off_palette_color", "page_type_missing")]
    built = render_project(tmp_path / "deck", tmp_path / "out")
    assert built["ok"] and built["slides"] == 8


def test_every_pattern_template_is_valid(tmp_path) -> None:
    plan = ([{"type": "cover", "title": "模式"}] + [{"type": "content", "title": f"模式 {p}", "pattern": p} for p in PATTERNS]
            + [{"type": "end", "title": "结束"}])
    init_deck(tmp_path / "deck", "模式", plan)
    _fill_placeholders(tmp_path / "deck")
    assert check(tmp_path / "deck")["ok"]


def test_drift_and_off_palette_are_reported(tmp_path) -> None:
    init_deck(tmp_path / "deck", "测试", [{"type": "content", "title": "A", "pattern": "list"}] * 3)
    _fill_placeholders(tmp_path / "deck")
    page = tmp_path / "deck" / "pages" / "03-list.page"
    text = page.read_text(encoding="utf-8")
    text = text.replace("bounds: [60, 58, 840, 40]", "bounds: [120, 90, 780, 40]")
    text = text.replace("color: '$accent'}}", "color: '#FF00AA'}}", 1)
    page.write_text(text, encoding="utf-8")
    codes = {(i["code"], i["page"]) for i in check(tmp_path / "deck")["issues"]}
    assert ("header_drift", 3) in codes and ("off_palette_color", 3) in codes
    # Editing tasks are not judged by creation consistency rules.
    assert not [i for i in check(tmp_path / "deck", editing=True)["issues"] if i["code"] == "header_drift"]


def test_init_deck_refuses_non_empty_target(tmp_path) -> None:
    (tmp_path / "deck").mkdir(); (tmp_path / "deck" / "x").write_text("x")
    with pytest.raises(ValueError):
        init_deck(tmp_path / "deck", "t", PLAN)


def test_pattern_on_non_content_pages_is_ignored_and_bad_plan_writes_nothing(tmp_path) -> None:
    plan = [{"type": "cover", "title": "封面", "pattern": "cards"}, {"type": "content", "title": "A"}]
    result = init_deck(tmp_path / "deck", "t", plan)
    assert [p["type"] for p in result["pages"]] == ["cover", "content"]
    with pytest.raises(ValueError):
        init_deck(tmp_path / "bad", "t", [{"type": "content", "title": "A"}, {"type": "chart", "title": "B"}])
    assert not (tmp_path / "bad").exists()


def test_recent_writes_are_not_archived() -> None:
    """The model's own last write must stay visible, otherwise it rewrites the same file in a loop."""
    import json as _json

    from ppt_agent.agent import Agent
    big = "x" * 900
    def turn(i) -> list[Any]:
        call = {"id": f"c{i}", "type": "function", "function": {"name": "write_file",
                "arguments": _json.dumps({"path": f"p{i}.page", "content": big})}}
        return [{"role": "assistant", "content": None, "tool_calls": [call]},
                {"role": "tool", "tool_call_id": f"c{i}", "content": _json.dumps({"ok": True})}]
    state = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}] + turn(1) + turn(2) + turn(3)}
    Agent._archive_written_content(state)
    contents = [_json.loads(m["tool_calls"][0]["function"]["arguments"])["content"]
                for m in state["messages"] if m.get("tool_calls")]
    assert contents == [big, big]                        # the two most recent writes stay verbatim
    # 11-10: the archived write leaves no write_file call to imitate - a plain note, and its result is dropped
    first = state["messages"][2]
    assert "tool_calls" not in first and "p1.page" in first["content"] and "900 characters" in first["content"]
    assert not any(m.get("tool_call_id") == "c1" for m in state["messages"])
    assert "write_file succeeded" not in _json.dumps(state["messages"])


def test_long_cover_and_end_titles_are_not_rejected_by_length(tmp_path) -> None:
    # User decision 11-07 / v2: cover/end/divider titles do not crash init_deck; long dividers warn softly.
    long_cover = [{"type": "cover", "title": "总体概览：计划38人，实际入职36人，完成率94.7%"}, {"type": "content", "title": "A", "pattern": "list"},
                  {"type": "end", "title": "请决策：履约成本管控、招聘加速、南京整改三项需管理层确认"}]
    init_deck(tmp_path / "deck", "t", long_cover)
    _fill_placeholders(tmp_path / "deck")
    report = check(tmp_path / "deck")
    assert not any(i["code"] == "structural_title_too_long" for i in report["issues"])
    init_deck(tmp_path / "long_div", "t", [{"type": "cover", "title": "封面"},
                                           {"type": "divider", "title": "第一部分：这是一个明显超过十四个字的章节标题"}],
              require_bookends=False)
    _fill_placeholders(tmp_path / "long_div")
    div_report = check(tmp_path / "long_div")
    assert div_report["ok"]  # advisory only, never hard-blocking


def test_init_deck_refuses_when_user_uploaded_a_pptx(tmp_path) -> None:
    """Scene 3: an uploaded deck must go through configure_edit/import_pptx, not a blank skeleton."""
    from types import SimpleNamespace

    from ppt_agent.tools import ToolRuntime
    state = {"inputs": ["inputs/reference.pptx"]}
    runtime = ToolRuntime(tmp_path, SimpleNamespace(api_key=None), state, None, None)
    plan = [{"type": "cover", "title": "标题"}, {"type": "content", "title": "A"}]
    result = runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": plan})
    assert not result["ok"] and "configure_edit" in result["error"] and not (tmp_path / "deck").exists()
    state["editing"] = {"original": "inputs/reference.pptx"}
    assert not runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": plan, "pptx_is_reference_only": True})["ok"]
    state.pop("editing")
    assert runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": plan, "pptx_is_reference_only": True})["ok"]
    state["inputs"] = ["inputs/brief.docx"]
    assert runtime.execute("init_deck", {"path": "deck2", "title": "t", "pages": plan})["ok"]


def test_echarts_style_chart_data_is_a_clear_error_not_a_crash(tmp_path) -> None:
    init_deck(tmp_path / "deck", "t", [{"type": "content", "title": "图", "pattern": "chart"}])
    _fill_placeholders(tmp_path / "deck")
    page = tmp_path / "deck" / "pages" / "01-chart.page"
    data = yaml.safe_load(page.read_text(encoding="utf-8"))
    chart = next(e for e in data["elements"] if e["elementType"] == "chart")
    chart["data"] = {"cols": [{"key": "city", "label": "城市"}], "rows": [{"city": "上海"}]}
    page.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    report = check(tmp_path / "deck")
    assert not report["ok"] and any(i["code"] == "chart_data_format" for i in report["issues"])


def test_workspace_name_prefix_in_paths_is_tolerated(tmp_path) -> None:
    from types import SimpleNamespace

    from ppt_agent.tools import ToolRuntime
    workspace = tmp_path / "agent"; (workspace / "renders").mkdir(parents=True)
    (workspace / "renders" / "a.txt").write_text("x")
    runtime = ToolRuntime(workspace, SimpleNamespace(api_key=None), {}, None, None)
    assert runtime.path("agent/renders/a.txt") == (workspace / "renders" / "a.txt").resolve()
    assert runtime.path("renders/a.txt") == (workspace / "renders" / "a.txt").resolve()


def test_longer_decks_need_cover_and_end(tmp_path) -> None:
    with pytest.raises(ValueError, match="cover"):
        init_deck(tmp_path / "a", "t", [{"type": "content", "title": f"P{i}"} for i in range(5)])
    assert not (tmp_path / "a").exists()
    init_deck(tmp_path / "b", "t", [{"type": "content", "title": "P"}] * 3)   # short decks exempt
