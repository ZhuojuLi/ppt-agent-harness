"""Scenario style packs: hidden unless enabled, default creation unchanged, business-stage pack builds and checks clean."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.agent import CREATION_SYSTEM, active_tools, system_prompt
from ppt_agent.pptd import check
from ppt_agent.skills import SkillRegistry
from ppt_agent.style_packs import STYLES, load_pack
from ppt_agent.tools import ToolRuntime

PACK = "business-stage"


def _init_schema(state=None) -> Any:
    return next(t for t in active_tools(state or {}) if t["function"]["name"] == "init_deck")["function"]["parameters"]


def _runtime(tmp_path, state=None) -> Any:
    state = {"loaded_skills": [], **(state or {})}
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None), state, SkillRegistry(), None), state


def _plan(layouts) -> list[Any]:
    kinds = {k: v["pageType"] for k, v in load_pack(PACK)["layouts"].items()}
    return [{"type": kinds[l], "layout": l, "title": t} for l, t in layouts]


def test_disabled_by_default_schema_and_prompt_unchanged(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("PPT_STYLE_PACKS", raising=False)
    schema = _init_schema()
    assert "style" not in schema["properties"] and "layout" not in schema["properties"]["pages"]["items"]["properties"]
    assert system_prompt({}) == CREATION_SYSTEM
    runtime, _ = _runtime(tmp_path)
    result = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                           "pages": [{"type": "cover", "title": "封面"}]})
    assert not result["ok"] and "not enabled" in result["error"]


def test_enabled_exposes_fields_and_routing(monkeypatch) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    schema = _init_schema()
    assert {"style", "theme"} <= set(schema["properties"])
    assert {"layout", "reader_task", "budget", "visual"} <= set(schema["properties"]["pages"]["items"]["properties"])
    prompt = system_prompt({})
    assert prompt.startswith(CREATION_SYSTEM) and "styles/<id>/style.md" in prompt and "references/aesthetics.md" in prompt
    assert "- business-stage (" in prompt
    edit = {"editing": {"policy": "restyle"}}
    # v2: style fields stay available when packs are enabled so expand/shrink/rebuild can adopt theme skills
    assert "style" in _init_schema(edit)["properties"] and "Theme Differentiation" not in system_prompt(edit)


def test_pack_files_are_consistent() -> None:
    pack = yaml.safe_load((STYLES / PACK / "pack.yaml").read_text())
    for name, spec in pack["layouts"].items():
        page = yaml.safe_load((STYLES / PACK / "pages" / spec["file"]).read_text())
        assert page["pageType"] == spec["pageType"] or (spec["pageType"] == "any" and page["pageType"] == "content"), name
        assert bool(page.get("headerless")) == bool(spec.get("headerless")), name
        ids = [e["elementId"] for e in page["elements"]]
        assert len(ids) == len(set(ids)) and "title" in ids, name
        assert spec["budget"], name
    for theme in pack["themes"].values():
        assert yaml.safe_load((STYLES / PACK / theme).read_text())["theme"]["colors"]["accent"]
    assert (STYLES / PACK / "style.md").is_file()


def test_build_validates_layouts(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, state = _runtime(tmp_path)
    # In default free mode, omitting layout creates a clean blank canvas; invalid layout names are still rejected
    free_ok = runtime.execute("init_deck", {"path": "free_a", "title": "t", "style": PACK,
                                            "pages": [{"type": "content", "title": "x"}]})
    assert free_ok["ok"] and free_ok["pages"][0]["layout"] == "free"
    bad_layout = runtime.execute("init_deck", {"path": "bad_l", "title": "t", "style": PACK,
                                               "pages": [{"type": "content", "layout": "nonexistent", "title": "x"}]})
    assert not bad_layout["ok"] and "not in [" in bad_layout["error"]
    wrong = runtime.execute("init_deck", {"path": "b", "title": "t", "style": PACK,
                                          "pages": [{"type": "content", "layout": "cover", "title": "x"}]})
    assert not wrong["ok"] and "type must be 'cover'" in wrong["error"]
    theme = runtime.execute("init_deck", {"path": "c", "title": "t", "style": PACK, "theme": "neon",
                                          "pages": [{"type": "cover", "layout": "cover", "title": "x"}]})
    assert not theme["ok"] and "theme must be one of" in theme["error"]
    ok = runtime.execute("init_deck", {"path": "deck", "title": "平台介绍", "style": PACK, "theme": "light",
                                       "pages": _plan([("cover", "平台介绍"), ("statement", "一句主张"), ("diagram", "机制"),
                                                       ("section", "生态"), ("roadmap", "路线"), ("closing", "加入我们")])})
    assert ok["ok"], ok
    assert ok["style"] == PACK and ok["theme"] == "light" and state["style_pack"] == {"style": PACK, "theme": "light"}
    assert ok["pages"][0]["slots"]["cover-image"].startswith("image:")
    assert ok["pages"][2]["budget"].startswith("3-5 个节点")
    page4 = (tmp_path / "deck/pages/04-section.page").read_text()
    assert "text: \"01\"" in page4 or "text: '01'" in page4
    assert "B04D1E" in (tmp_path / "deck/deck.pptd").read_text().upper()


def test_unfilled_image_slot_blocks_and_headerless_pages_do_not_warn(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                  "pages": _plan([("cover", "封面"), ("bignumber", "数字"), ("statement", "主张"),
                                                  ("fullimage", "场景"), ("closing", "收尾")])})
    issues = check(tmp_path / "deck")["issues"]
    image_errors = [i for i in issues if i["code"] == "placeholder_text" and i["elementId"] in ("cover-image", "bg-image")]
    assert {i["elementId"] for i in image_errors} == {"cover-image", "bg-image"}
    assert not [i for i in issues if i["code"] in ("header_missing", "header_drift")]


def test_style_fields_rejected_in_edits(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path, {"editing": {"policy": "restyle", "approach": "keep_layout"}})
    result = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                           "pages": [{"type": "cover", "layout": "cover", "title": "x"}]})
    assert not result["ok"]


def test_style_doc_readable_through_skill() -> None:
    content = SkillRegistry().read("ppt-maker", "styles/business-stage/style.md")["content"]
    assert "business-stage" in content and "Keynote" in content


def test_stage_checks_flag_dense_cards_small_and_repeats(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                  "pages": _plan([("cover", "封面"), ("statement", "主张一"), ("statement", "主张二"),
                                                  ("contrast", "对照"), ("closing", "收尾")])})
    page = tmp_path / "deck/pages/03-statement.page"
    data = yaml.safe_load(page.read_text())
    data["elements"].append({"elementId": "long", "elementType": "text", "bounds": [64, 440, 832, 40],
                             "content": {"text": "这是一段很长的解释" * 12, "style": "$body", "fontSize": 11}})
    data["elements"] += [{"elementId": f"c{i}", "elementType": "shape", "shapeName": "rect", "bounds": [64 + i * 280, 200, 260, 200],
                          "fill": {"type": "solid", "color": "$panel"}} for i in range(3)]
    page.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))
    codes = {(i["code"], i["page"]) for i in check(tmp_path / "deck")["issues"] if i["code"].startswith("stage_")}
    assert {("stage_dense_page", 3), ("stage_paragraph", 3), ("stage_small_text", 3), ("stage_card_grid", 3),
            ("stage_repeated_layout", 3)} <= codes
    assert not [c for c in codes if c[1] in (2, 4)]           # untouched template pages are clean


def test_stage_checks_never_apply_to_default_decks(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("PPT_STYLE_PACKS", raising=False)
    runtime, _ = _runtime(tmp_path)
    runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": [{"type": "cover", "title": "封面"},
                    {"type": "content", "pattern": "cards", "title": "卡片"}, {"type": "content", "pattern": "cards", "title": "卡片二"},
                    {"type": "end", "title": "结束"}]})
    assert not [i for i in check(tmp_path / "deck")["issues"] if i["code"].startswith("stage_")]


def test_template_residue_is_flagged(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    built = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                          "pages": _plan([("cover", "封面"), ("bignumber", "数字"), ("closing", "收尾")])})
    runtime.execute("patch_pptd", {"path": built["pages"][1]["file"], "updates": [
        {"elementId": "num-1", "content": {"text": "xx%"}}, {"elementId": "label-1", "content": {"text": "核心指标（≤24字）"}},
        {"elementId": "num-2", "content": {"text": "35%"}}]})
    flagged = {i["elementId"] for i in check(tmp_path / "deck")["issues"] if i["code"] == "stage_template_residue"}
    assert {"num-1", "label-1"} <= flagged and "num-2" not in flagged


def test_pack_reminders_only_when_enabled(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("PPT_STYLE_PACKS", raising=False)
    runtime, state = _runtime(tmp_path, {"web_search_calls": 1})
    plain = runtime.execute("read_skill", {"name": "ppt-maker", "resource": "references/create.md"})
    assert "style_pack_check" not in plain and "scenario style pack" not in plain["research_deck_override"]
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, state = _runtime(tmp_path, {"web_search_calls": 1})
    packed = runtime.execute("read_skill", {"name": "ppt-maker", "resource": "references/create.md"})
    assert "init_deck(style=...)" in packed["style_pack_check"]
    assert "scenario style pack matches" in packed["research_deck_override"]


@pytest.mark.parametrize("style", [None, PACK])
def test_init_deck_keeps_research_media(monkeypatch, tmp_path, style) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    (tmp_path / "deck/media").mkdir(parents=True)
    (tmp_path / "deck/media/shot.jpg").write_bytes(b"jpg")
    runtime, _ = _runtime(tmp_path)
    pages = (_plan([("cover", "封面"), ("statement", "主张"), ("closing", "收尾")]) if style else
             [{"type": "cover", "title": "封面"}, {"type": "content", "pattern": "list", "title": "内容"}, {"type": "end", "title": "结束"}])
    result = runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": pages, **({"style": style} if style else {})})
    assert result["ok"], result
    assert (tmp_path / "deck/media/shot.jpg").read_bytes() == b"jpg" and (tmp_path / "deck/deck.pptd").exists()
    (tmp_path / "other").mkdir(); (tmp_path / "other/x.txt").write_text("x")
    assert not runtime.execute("init_deck", {"path": "other", "title": "t", "pages": pages, **({"style": style} if style else {})})["ok"]


def test_free_layout_takes_the_planned_page_type(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    built = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK, "pages": [
        {"type": "cover", "layout": "free", "title": "封面"}, {"type": "content", "layout": "free", "title": "架构"},
        {"type": "content", "layout": "free", "title": "机制"}, {"type": "end", "layout": "free", "title": "收尾"}]})
    assert built["ok"], built
    kinds = [yaml.safe_load((tmp_path / "deck" / p["file"].split("deck/")[1]).read_text())["pageType"] for p in built["pages"]]
    assert kinds == ["cover", "content", "content", "end"]
    assert not [i for i in check(tmp_path / "deck")["issues"] if i["code"] == "stage_repeated_layout"]
    assert "alt_bg" in built["palette_tokens"] and "alt_accent" in built["palette_tokens"]


def test_free_page_without_headerless_flag_is_not_header_checked(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    built = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                          "pages": _plan([("cover", "封面"), ("diagram", "机制"), ("bignumber", "数字"), ("closing", "收尾")])
                                          [:3] + [{"type": "content", "layout": "free", "title": "自由"}] + _plan([("closing", "收尾")])})
    free = tmp_path / "deck" / built["pages"][3]["file"].split("deck/")[1]
    free.write_text(free.read_text().replace("headerless: true\n", "").replace("[64, 60, 832, 44]", "[64, 120, 600, 60]"))
    assert not [i for i in check(tmp_path / "deck")["issues"] if i["code"] in ("header_drift", "header_missing") and i["page"] == 4]


def test_pack_reasoning_effort_switch(monkeypatch) -> None:
    from ppt_agent.style_packs import pack_reasoning_effort
    monkeypatch.delenv("PPT_PACK_REASONING_EFFORT", raising=False)
    assert pack_reasoning_effort({"style_pack": {"style": PACK}}) is None
    monkeypatch.setenv("PPT_PACK_REASONING_EFFORT", "medium")
    assert pack_reasoning_effort({}) is None
    assert pack_reasoning_effort({"loaded_skills": ["ppt-maker/references/create.md"]}) is None
    assert pack_reasoning_effort({"loaded_skills": ["ppt-maker/styles/business-stage/style.md"]}) == "medium"
    assert pack_reasoning_effort({"style_pack": {"style": PACK}}) == "medium"
    assert pack_reasoning_effort({"style_pack": {"style": PACK}, "editing": {"policy": "restyle"}}) == "medium"
    monkeypatch.setenv("PPT_PACK_REASONING_EFFORT", "extreme")
    assert pack_reasoning_effort({"style_pack": {"style": PACK}}) is None


def test_provider_receives_effort_override(monkeypatch) -> None:
    import io

    from ppt_agent.config import Config
    from ppt_agent.provider import ChatProvider
    sent = []

    class Response(io.BytesIO):
        def __enter__(self) -> Any: return self
        def __exit__(self, *a) -> bool: return False

    def fake(request, timeout) -> Any:
        sent.append(json.loads(request.data))
        return Response(json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}}).encode())
    monkeypatch.setattr("urllib.request.urlopen", fake)
    provider = ChatProvider(Config(base_url="http://x/v1", model="m", reasoning_effort="low"))
    provider.complete([{"role": "user", "content": "hi"}], [], 10, 100)
    provider.complete([{"role": "user", "content": "hi"}], [], 10, 100, reasoning_effort="medium")
    assert [s["reasoning_effort"] for s in sent] == ["low", "medium"]


@pytest.mark.parametrize("pack_id", __import__("ppt_agent.style_packs", fromlist=["all_packs"]).all_packs())
def test_every_pack_is_structurally_sound_and_builds(pack_id, monkeypatch, tmp_path) -> None:
    """Generic gate for every pack under styles/: static validation + an init_deck build using all layouts."""
    from ppt_agent.style_packs import pack_problems
    assert pack_problems(pack_id) == []
    monkeypatch.setenv("PPT_STYLE_PACKS", pack_id)
    pack = yaml.safe_load((STYLES / pack_id / "pack.yaml").read_text())
    layouts = pack["layouts"]
    cover = next(k for k, v in layouts.items() if v["pageType"] in ("cover", "any"))
    end = next(k for k, v in layouts.items() if v["pageType"] in ("end", "any") and k != cover) if \
        any(v["pageType"] == "end" for v in layouts.values()) else cover
    pages = [{"type": "cover", "layout": cover, "title": "封面"}]
    pages += [{"type": "content" if v["pageType"] == "any" else v["pageType"], "layout": k,
               "title": "章节" if v["pageType"] == "divider" else "内容页"} for k, v in layouts.items() if k not in (cover, end)]
    pages.append({"type": "end", "layout": end, "title": "收尾"})
    for theme in pack["themes"]:
        runtime, _ = _runtime(tmp_path / theme)
        built = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": pack_id, "theme": theme, "pages": pages})
        assert built["ok"], built
        assert all(p["slots"] or layouts[p["layout"]]["pageType"] == "any" for p in built["pages"])
    cases = STYLES / pack_id / "eval-cases.json"
    assert cases.is_file(), "each pack keeps its eval cases (positive and negative routing) in eval-cases.json"
    data = json.loads(cases.read_text())
    assert any(c.get("expect") == pack_id for c in data.values()) and any(c.get("expect") is None for c in data.values())


def test_table_and_chart_placeholders_are_slots_and_block_until_filled(monkeypatch, tmp_path) -> None:
    from ppt_agent.style_packs import all_packs
    monkeypatch.setenv("PPT_STYLE_PACKS", ",".join(all_packs()))
    pack = "academic-defense"
    if pack not in all_packs():
        pytest.skip("academic-defense pack not present")
    layouts = yaml.safe_load((STYLES / pack / "pack.yaml").read_text())["layouts"]
    data_layouts = [k for k, v in layouts.items()
                    if any(e.get("elementType") in ("table", "chart") for e in
                           yaml.safe_load((STYLES / pack / "pages" / v["file"]).read_text())["elements"])]
    assert data_layouts
    cover = next(k for k, v in layouts.items() if v["pageType"] == "cover")
    end = next(k for k, v in layouts.items() if v["pageType"] == "end")
    runtime, _ = _runtime(tmp_path)
    built = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": pack, "pages":
        [{"type": "cover", "layout": cover, "title": "封面"}] +
        [{"type": layouts[k]["pageType"], "layout": k, "title": "结果"} for k in data_layouts] +
        [{"type": "end", "layout": end, "title": "收尾"}]})
    assert built["ok"], built
    data_slots = [h for p in built["pages"] for h in p["slots"].values() if h.startswith(("table:", "chart:"))]
    assert data_slots and all("【待填" in h for h in data_slots)
    issues = [i for i in check(tmp_path / "deck")["issues"] if i["code"] == "placeholder_text" and i["level"] == "error"]
    assert any(i["elementId"] in ("table", "chart") for i in issues)


def test_pack_problems_flag_bare_brackets_and_missing_limits(monkeypatch, tmp_path) -> None:
    import shutil

    from ppt_agent import style_packs
    root = tmp_path / "styles"
    shutil.copytree(STYLES / PACK, root / PACK)
    page = root / PACK / "pages" / "03-statement.page"
    page.write_text(page.read_text().replace("【待填：一句话主张，≤24字】", "【待填：一句话主张】")
                    .replace("【待填：小标签，如“我们的判断”】", "【小标签】"))
    monkeypatch.setattr(style_packs, "STYLES", root)
    problems = style_packs.pack_problems(PACK)
    assert any("needs a length limit" in p for p in problems)
    assert any("must start with 【待填" in p for p in problems)


def test_evidence_rules_and_today_only_with_packs(monkeypatch) -> None:
    """gs-v2 smoke: wrong access years, uncomputed paybacks, 显著 on one run, README-unimplemented features as current."""
    monkeypatch.delenv("PPT_STYLE_PACKS", raising=False)
    assert "Evidence rules" not in system_prompt({"today": "2026-11-03"})
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    prompt = system_prompt({"today": "2026-11-03"})
    assert "Today is 2026-11-03" in prompt and "README" in prompt and "显著" in prompt
    assert "exactly one request" in prompt   # gs-v2e te01: a 20k-token reasoning turn invented a QuTiP task
    assert "Evidence rules" not in system_prompt({"today": "2026-11-03", "editing": {"policy": "restyle"}})


def test_authored_blanks_block_pack_decks_but_open_items_pass(monkeypatch, tmp_path) -> None:
    """gs-v2 ac02 cover: '答辩人：［姓名］ · 指导教师：［导师］' and '（待补充）' were delivered."""
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    built = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                          "pages": _plan([("cover", "封面"), ("statement", "主张"), ("closing", "收尾")])})
    runtime.execute("patch_pptd", {"path": built["pages"][0]["file"], "updates": [
        {"elementId": "presenter", "content": {"text": "答辩人：［姓名］ · 指导教师：（待补充）"}},
        {"elementId": "subtitle", "content": {"text": "接入范围与成功标准（待确认）"}}]})
    blanks = [i for i in check(tmp_path / "deck")["issues"] if i["code"] == "placeholder_text" and i["page"] == 1
              and "blank to fill" in i["detail"]]
    assert [i["elementId"] for i in blanks] == ["presenter"] and blanks[0]["level"] == "error"


def test_connect_lines_route_in_pack_decks_only(monkeypatch, tmp_path) -> None:
    """v2: connect lines route cleanly in all decks (both pack decks and plain free-canvas decks)."""
    page = {"pageType": "content", "elements": [
        {"elementId": "n-a", "elementType": "shape", "shapeName": "rect", "bounds": [80, 200, 160, 80]},
        {"elementId": "n-b", "elementType": "shape", "shapeName": "rect", "bounds": [600, 200, 160, 80]},
        {"elementId": "l-ab", "elementType": "line", "connect": {"from": "n-a", "to": "n-b", "label": "调用"}},
        {"elementId": "l-ba", "elementType": "line", "connect": {"from": "n-b", "to": "n-a", "label": "反馈"}}]}
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    for label, state in (("pack", {"style_pack": {"style": PACK}}), ("plain", {})):
        runtime, _ = _runtime(tmp_path / label, state)
        result = runtime.execute("write_file", {"path": "deck/pages/01.page", "content": yaml.safe_dump(page, allow_unicode=True)})
        saved = yaml.safe_load((tmp_path / label / "deck/pages/01.page").read_text())
        lines = {e["elementId"]: e for e in saved["elements"] if e["elementType"] == "line"}
        assert "points" in lines["l-ab"] or lines["l-ab"].get("bounds", [0, 0, 1, 1]) != [0, 0, 1, 1], result
        assert lines["l-ab"]["bounds"] != lines["l-ba"]["bounds"] or lines["l-ab"].get("points") != lines["l-ba"].get("points")


def test_cover_photo_must_blend(monkeypatch, tmp_path) -> None:
    """User review 11-03: br02 covers pasted a hard-edged photo block next to the title; bs01 faded covers read well."""
    from PIL import Image
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    built = runtime.execute("init_deck", {"path": "deck", "title": "t", "style": PACK,
                                          "pages": _plan([("cover", "封面"), ("statement", "主张"), ("closing", "收尾")])})
    (tmp_path / "deck" / "media").mkdir(exist_ok=True)
    Image.new("RGB", (400, 300), (200, 120, 40)).save(tmp_path / "deck" / "media" / "busy.jpg")
    runtime.execute("patch_pptd", {"path": built["pages"][0]["file"], "updates": [{"elementId": "cover-image", "src": "media/busy.jpg"}]})
    def codes() -> list[Any]:
        return [i["elementId"] for i in check(tmp_path / "deck")["issues"] if i["code"] == "cover_image_hard_edge"]
    assert codes() == []                                    # the template's cover-fade blends it
    runtime.execute("patch_pptd", {"path": built["pages"][0]["file"], "updates": [{"elementId": "cover-fade", "delete": True}, {"elementId": "cover-fade-foot", "delete": True}]})
    assert codes() == ["cover-image"]                       # hard block without a fade
    theme_bg = yaml.safe_load((tmp_path / "deck" / "deck.pptd").read_text())["theme"]["colors"]["bg"]
    Image.new("RGB", (400, 300), theme_bg).save(tmp_path / "deck" / "media" / "busy.jpg")
    assert codes() == []                                    # photo edge already in the background tone


def test_significance_claim_without_test_warns_in_evidence_packs(monkeypatch, tmp_path) -> None:
    """gs-v2 ac02: '检索质量显著高于基线' on one 240-question run with no test, even after the prompt rule (1/2)."""
    from ppt_agent.style_packs import significance_issues
    project = SimpleNamespace(manifest={"style": "academic-defense"}, pages=[(0, None, {"elements": [
        {"elementId": "a", "elementType": "text", "content": {"text": "检索质量显著高于基线"}},
        {"elementId": "b", "elementType": "text", "content": {"text": "单次运行，未做显著性检验"}},
        {"elementId": "c", "elementType": "text", "content": {"text": "能否显著降低延迟？"}}]})])
    def found() -> list[Any]:
        return [i[4] for i in significance_issues(project, lambda *a: a)]
    assert found() == ["a"]
    project.pages[0][2]["elements"].append({"elementId": "d", "elementType": "text", "content": {"text": "McNemar 检验 p<0.01"}})
    assert found() == []
    project.pages[0][2]["elements"].pop()
    project.manifest["style"] = "business-stage"
    assert found() == []


@pytest.mark.parametrize("pack", sorted(p.name for p in STYLES.iterdir() if (p / "pack.yaml").exists()))
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_subject_palette_recolours_every_pack_and_keeps_text_readable(monkeypatch, tmp_path, pack, theme) -> None:
    """Subject palette recolours surfaces gently, preserves the model's EXACT chosen main/accent/vivid hex colours
    unchanged (ZERO forced darkening), and keeps neutral body text tokens contrast-safe."""
    from ppt_agent.style_packs import contrast
    monkeypatch.setenv("PPT_STYLE_PACKS", pack)
    runtime, _ = _runtime(tmp_path)
    layouts = load_pack(pack)["layouts"]
    cover = next(k for k, v in layouts.items() if v["pageType"] == "cover")
    out = runtime.execute("init_deck", {"path": "deck", "title": "智慧农业", "style": pack, "theme": theme,
                                        "palette": {"main": "#3E8E2F", "accent": "#F2C230"},
                                        "pages": [{"type": "cover", "layout": cover, "title": "智慧农业"}]})
    assert out["ok"], out
    colors = yaml.safe_load((tmp_path / "deck/deck.pptd").read_text())["theme"]["colors"]
    assert out["palette_tokens"] == colors
    # Model's exact chosen theme hues are honored verbatim without silent darkening/mutilation!
    assert colors["secondary"].upper() == "#3E8E2F"
    assert colors["accent"].upper() == "#F2C230"
    assert colors["vivid"].upper() == "#F2C230"
    if "alt_accent" in colors:
        assert colors["alt_accent"].upper() == "#F2C230"
    # Neutral body ink tokens remain contrast-safe on the derived surfaces
    for key, ratio in (("muted", 4.5), ("ink", 7.0)):
        for surface in ("bg", "panel"):
            assert contrast(colors[key], colors[surface]) >= ratio - 0.01, (key, surface, colors[key], colors[surface])
    pack_info = load_pack(pack)
    base = yaml.safe_load((pack_info["root"] / pack_info["themes"][theme]).read_text())["theme"]["colors"]
    def g(v: str) -> int:
        return int(v[3:5], 16) - int(v[1:3], 16)
    assert g(colors["bg"]) > g(base["bg"]) and g(colors["panel"]) > g(base["panel"])
    bad = runtime.execute("init_deck", {"path": "deck2", "title": "x", "style": pack, "palette": {"main": "green"},
                                        "pages": [{"type": "cover", "layout": cover, "title": "x"}]})
    assert not bad["ok"] and "#RRGGBB" in bad["error"]


def test_brand_creative_has_no_meaningless_rings() -> None:
    """1.7 feedback: a big empty ring with '＊'/'色' or an arrow sat in the top-right of the manifesto and closing pages."""
    root = STYLES / "brand-creative" / "pages"
    for name in ("03-manifesto.page", "11-closing.page"):
        page = yaml.safe_load((root / name).read_text())
        assert not [e for e in page["elements"] if e.get("shapeName") == "ellipse" and e["bounds"][2] >= 100], name
        assert not [e for e in page["elements"] if e.get("elementType") == "text"
                    and len(str((e.get("content") or {}).get("text", "")).strip()) == 1], name


# --- Typography (opt50): one font pairing per pack, minimum sizes raised by the tool -------------------------
def _add(page_file, *elements) -> None:
    data = yaml.safe_load(page_file.read_text())
    data["elements"] += list(elements)
    page_file.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def _elements(page_file) -> dict[str, Any]:
    return {e["elementId"]: e for e in yaml.safe_load(page_file.read_text())["elements"]}


def test_pack_deck_fonts_follow_the_pack_and_small_text_is_raised(monkeypatch, tmp_path) -> None:
    """1.8 feedback: one brief page mixed Noto Serif body boxes into a Noto Sans page, plus 9-10pt notes."""
    monkeypatch.setenv("PPT_STYLE_PACKS", "analysis-decision")
    runtime, _ = _runtime(tmp_path)
    kinds = {k: v["pageType"] for k, v in load_pack("analysis-decision")["layouts"].items()}
    plan = [{"type": kinds[l], "layout": l, "title": t} for l, t in
            [("cover", "具身智能研究"), ("brief", "核心判断"), ("decision", "建议"), ("free", "收尾")]]
    plan[-1]["type"] = "end"
    init = runtime.execute("init_deck", {"path": "deck", "title": "具身智能研究", "style": "analysis-decision", "pages": plan})
    assert init["ok"], init
    assert "Fonts are fixed by the pack" in init["typography"]
    page = tmp_path / "deck/pages/02-brief.page"
    _add(page,
         {"elementId": "claim", "elementType": "text", "bounds": [60, 200, 500, 120],
          "content": {"text": "出货拐点已确立，可按长期赛道持续跟踪", "fontSize": 30, "fontFamily": "Noto Serif CJK SC"}},
         {"elementId": "basis", "elementType": "text", "bounds": [60, 330, 500, 40],
          "content": {"text": "依据：市场规模近万亿、出货量倍增、政策升为国家增长点", "style": "$body",
                      "fontFamily": "Noto Serif CJK SC"}},
         {"elementId": "note", "elementType": "text", "bounds": [60, 380, 500, 20],
          "content": {"text": "条长按占比比例绘制，基准100%=400px", "fontSize": 9}},
         {"elementId": "code", "elementType": "text", "bounds": [60, 410, 500, 20],
          "content": {"text": "pip install motus", "fontSize": 12, "fontFamily": "Noto Sans Mono CJK SC"}})
    result = runtime.execute("check_pptd", {"path": "deck"})
    assert "2 text element(s)" in result["typography"]["fonts_unified"]
    assert {(c["elementId"], tuple(c["fontSize"])) for c in result["typography"]["sizes_raised"]} == {("note", (9, 12.0))}
    after = _elements(page)
    assert after["claim"]["content"]["fontFamily"] == "Noto Sans CJK SC"
    assert "fontFamily" not in after["basis"]["content"]                 # the $body style already has the pack font
    assert after["note"]["content"]["fontSize"] == 12.0
    assert after["code"]["content"]["fontFamily"] == "Noto Sans Mono CJK SC"  # monospace is a deliberate choice
    again = runtime.execute("check_pptd", {"path": "deck"})
    assert "typography" not in again                                     # idempotent: nothing left to fix
    assert not [i for i in check(tmp_path / "deck")["issues"] if i["code"] == "stage_small_text"]


def test_serif_heading_pack_keeps_one_pairing(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", "brand-creative")
    runtime, _ = _runtime(tmp_path)
    kinds = {k: v["pageType"] for k, v in load_pack("brand-creative")["layouts"].items()}
    plan = [{"type": kinds[l], "layout": l, "title": t} for l, t in [("cover", "敦煌色"), ("free", "主张"),
                                                                       ("numbers", "数字"), ("closing", "收尾")]]
    plan[1]["type"] = "content"
    assert runtime.execute("init_deck", {"path": "deck", "title": "敦煌色", "style": "brand-creative", "pages": plan})["ok"]
    # Legacy template page ('numbers') still normalizes font pairing; free page ('02-free.page') preserves author choice
    template_page = tmp_path / "deck/pages/03-numbers.page"
    _add(template_page,
         {"elementId": "big", "elementType": "text", "bounds": [60, 120, 800, 80],
          "content": {"text": "让千年色彩走进日常", "fontSize": 44, "fontFamily": "Noto Sans CJK SC"}},
         {"elementId": "stat", "elementType": "text", "bounds": [60, 220, 300, 80],
          "content": {"text": "1.2万", "fontSize": 60, "fontFamily": "Noto Serif CJK SC"}},
         {"elementId": "para", "elementType": "text", "bounds": [60, 320, 600, 60],
          "content": {"text": "以壁画色谱为线索，串起展览、课程与文创三条线", "fontSize": 15, "fontFamily": "Noto Serif CJK SC"}})
    free_page = tmp_path / "deck/pages/02-free.page"
    _add(free_page,
         {"elementId": "custom", "elementType": "text", "bounds": [60, 120, 800, 80],
          "content": {"text": "自由排版字号与字体", "fontSize": 44, "fontFamily": "Noto Sans CJK SC"}})
    runtime.execute("render_pptd", {"path": "deck"})
    after = _elements(template_page)
    assert after["big"]["content"]["fontFamily"] == "Noto Serif CJK SC"     # display line = heading font
    assert after["stat"]["content"]["fontFamily"] == "Noto Sans CJK SC"     # numbers font
    assert after["para"]["content"]["fontFamily"] == "Noto Sans CJK SC"     # body font
    assert _elements(free_page)["custom"]["content"]["fontFamily"] == "Noto Sans CJK SC"  # free page keeps author font
    theme = yaml.safe_load((tmp_path / "deck/deck.pptd").read_text())["theme"]["textStyles"]
    assert theme["title"]["fontFamily"] == "Noto Serif CJK SC" and theme["body"]["fontFamily"] == "Noto Sans CJK SC"


def test_default_decks_are_never_normalized(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    runtime, _ = _runtime(tmp_path)
    assert runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": [
        {"type": "cover", "title": "封面"}, {"type": "content", "pattern": "cards", "title": "内容"},
        {"type": "content", "pattern": "cards", "title": "内容二"}, {"type": "end", "title": "谢谢"}]})["ok"]
    page = sorted((tmp_path / "deck/pages").glob("02-*.page"))[0]
    _add(page, {"elementId": "tiny", "elementType": "text", "bounds": [60, 400, 400, 20],
                "content": {"text": "很小的注释文字很小的注释", "fontSize": 8, "fontFamily": "Noto Serif CJK SC"}})
    before = page.read_text()
    result = runtime.execute("check_pptd", {"path": "deck"})
    assert "typography" not in result and page.read_text() == before


@pytest.mark.parametrize("pack_id", sorted(p.parent.name for p in STYLES.glob("*/pack.yaml")))
def test_pack_templates_already_follow_their_typography(pack_id) -> None:
    """Templates must be clean, otherwise every deck starts with tool rewrites (and the model copies the style)."""
    import copy

    from ppt_agent.style_packs import normalize_page_typography, normalize_theme_typography, pack_typography
    pack, typo = yaml.safe_load((STYLES / pack_id / "pack.yaml").read_text()), pack_typography(pack_id)
    assert pack.get("typography"), "declare the pack's font pairing in pack.yaml typography"
    for theme_file in pack["themes"].values():
        theme = yaml.safe_load((STYLES / pack_id / theme_file).read_text())["theme"]
        assert normalize_theme_typography(copy.deepcopy(theme), typo) == [], theme_file
        for layout, spec in pack["layouts"].items():
            page = yaml.safe_load((STYLES / pack_id / "pages" / spec["file"]).read_text())
            assert normalize_page_typography(page, theme, typo) == [], (theme_file, layout)
