"""Free cover design changes page one only; existing content and edit behaviour stay intact."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from ppt_agent.skills import SkillRegistry
from ppt_agent.style_packs import all_packs, normalize_page_typography, pack_typography
from ppt_agent.tools import ToolRuntime


def runtime(workspace, state=None) -> Any:
    workspace.mkdir(parents=True, exist_ok=True)
    return ToolRuntime(workspace, SimpleNamespace(api_key=None), {"loaded_skills": [], **(state or {})}, SkillRegistry(), None)


@pytest.mark.parametrize("style", [None, "management-report", "business-stage", "brand-creative", "analysis-decision", "academic-defense"])
def test_free_cover_removes_template_and_leaves_all_other_files_identical(monkeypatch, tmp_path, style) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", ",".join(all_packs()))
    layouts = {"management-report": "executive", "business-stage": "statement", "brand-creative": "manifesto",
               "analysis-decision": "brief", "academic-defense": "question"}
    endings = {"management-report": "decisions", "business-stage": "closing", "brand-creative": "closing",
               "analysis-decision": "decision", "academic-defense": "closing"}
    pages = [{"type": "cover", "title": "人工智能应用的机会与边界"},
             {"type": "content", "title": "实际能力"}, {"type": "end", "title": "下一步"}]
    if style:
        for p, layout in zip(pages, ["cover", layouts[style], endings[style]]):
            p["layout"] = layout
    args = {"path": "deck", "title": pages[0]["title"], "pages": pages, **({"style": style} if style else {})}
    monkeypatch.setenv("PPT_COVER_DESIGN", "template")
    old = runtime(tmp_path / "old").execute("init_deck", args)
    assert old["ok"], old
    monkeypatch.setenv("PPT_COVER_DESIGN", "free")
    new = runtime(tmp_path / "new").execute("init_deck", args)
    assert new["ok"], new
    assert new["cover_design"]["mode"] == "free"
    assert new["cover_design"]["exploration"]["tool"] == "choose_cover_direction"
    manifest = yaml.safe_load((tmp_path / "new/deck/deck.pptd").read_text())
    for filename in ["deck.pptd", *manifest["pages"][1:]]:
        assert (tmp_path / "old/deck" / filename).read_bytes() == (tmp_path / "new/deck" / filename).read_bytes(), filename
    assert old["pages"][1:] == new["pages"][1:]
    cover = yaml.safe_load((tmp_path / "new/deck" / manifest["pages"][0]).read_text())
    assert cover["pageType"] == "cover" and cover["coverDesign"] == "free"
    assert cover["elements"] == [] and cover["title"] == pages[0]["title"]


def test_pack_cover_keeps_selected_font_but_content_keeps_pack_font() -> None:
    typo = pack_typography("management-report")
    cover = {"pageType": "cover", "coverDesign": "free", "elements": [{"elementId": "title", "elementType": "text",
             "bounds": [64, 80, 800, 120], "content": {"text": "AI应用", "fontFamily": "Noto Serif CJK SC", "fontSize": 48}}]}
    content = copy.deepcopy(cover)
    content["pageType"] = "content"
    normalize_page_typography(cover, {}, typo)
    normalize_page_typography(content, {}, typo)
    assert cover["elements"][0]["content"]["fontFamily"] == "Noto Serif CJK SC"
    assert content["elements"][0]["content"]["fontFamily"] == typo["heading"]
    cover["elements"][0]["content"].update(fontSize=3, text="来源说明")
    normalize_page_typography(cover, {}, typo)
    assert cover["elements"][0]["content"]["fontSize"] >= 10.5


def test_free_cover_guidance_is_absent_from_edits_and_reference_pptx(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_COVER_DESIGN", "free")
    monkeypatch.setenv("PPT_DESIGN_MODE", "template")
    editing = runtime(tmp_path / "edit", {"editing": {"policy": "restyle"}})
    guide = editing.execute("read_skill", {"name": "ppt-maker", "resource": "references/create.md"})
    assert guide["ok"] and "cover_design" not in guide
    reference = runtime(tmp_path / "reference", {"inputs": ["inputs/template.pptx"]})
    built = reference.execute("init_deck", {"path": "deck", "title": "test", "pptx_is_reference_only": True,
                              "pages": [{"type": "cover", "title": "题名"}]})
    assert built["ok"] and "cover_design" not in built
    cover = yaml.safe_load((tmp_path / "reference/deck/pages/01-cover.page").read_text())
    assert any(e["elementId"] == "deco-ring" for e in cover["elements"])


def test_existing_default_behavior_is_available_without_switch(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("PPT_COVER_DESIGN", raising=False)
    monkeypatch.setenv("PPT_DESIGN_MODE", "template")
    result = runtime(tmp_path).execute("init_deck", {"path": "deck", "title": "t", "pages": [{"type": "cover", "title": "题名"}]})
    assert result["ok"] and "cover_design" not in result
    assert "deco-ring" in (tmp_path / "deck/pages/01-cover.page").read_text()


def test_system_cover_override_is_scoped_and_leaves_legacy_prompt_unchanged(monkeypatch) -> None:
    from ppt_agent.agent import system_prompt
    monkeypatch.setenv("PPT_COVER_DESIGN", "template")
    original = system_prompt({})
    editing = system_prompt({"editing": {"policy": "restyle"}})
    monkeypatch.setenv("PPT_COVER_DESIGN", "free")
    assert system_prompt({}).startswith(original)
    assert "shared-header/type-scale/palette" in system_prompt({})
    assert system_prompt({"editing": {"policy": "restyle"}}) == editing
    assert system_prompt({"inputs": ["inputs/template.pptx"]}) == original


def test_empty_free_cover_is_unfinished_and_real_overflow_still_blocks(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PPT_COVER_DESIGN", "free")
    r = runtime(tmp_path)
    built = r.execute("init_deck", {"path": "deck", "title": "AI应用", "pages": [{"type": "cover", "title": "AI应用"}]})
    report = r.execute("check_pptd", {"path": "deck"})
    assert not report["ok"] and any(i["code"] == "cover_unfinished" for i in report["issues"])
    page = yaml.safe_load((tmp_path / built["pages"][0]["file"]).read_text())
    page["background"] = {"type": "solid", "color": "#FFFFFF"}
    page["elements"] = [{"elementId": "title", "elementType": "text", "bounds": [64, 80, 832, 120],
                         "content": {"text": "AI应用", "fontFamily": "Noto Sans CJK SC", "fontSize": 48, "color": "#0A427A"}}]
    r.execute("write_file", {"path": built["pages"][0]["file"], "content": yaml.safe_dump(page, allow_unicode=True)})
    report = r.execute("check_pptd", {"path": "deck"})
    assert report["ok"], report
    assert not any(i["code"] == "off_palette_color" for i in report["issues"])
    page["elements"][0]["bounds"] = [900, 80, 832, 120]
    r.execute("write_file", {"path": built["pages"][0]["file"], "content": yaml.safe_dump(page, allow_unicode=True)})
    report = r.execute("check_pptd", {"path": "deck"})
    assert not report["ok"] and any(i["code"] == "out_of_bounds" for i in report["issues"])


def test_photo_fade_is_optional_only_on_the_free_cover(tmp_path) -> None:
    from ppt_agent.style_packs import cover_blend_issues
    cover = {"pageType": "cover", "coverDesign": "free", "elements": [
        {"elementType": "image", "elementId": "photo", "bounds": [500, 0, 460, 540], "src": "photo.jpg"}]}
    project = SimpleNamespace(root=tmp_path, manifest={"size": [960, 540], "theme": {"colors": {"bg": "#FFFFFF"}}})
    def issue(level: str, code: str, *args: Any) -> dict[str, str]:
        return {"level": level, "code": code}
    assert cover_blend_issues(project, 1, cover, issue) == []
    cover.pop("coverDesign")
    assert any(i["code"] == "cover_image_hard_edge" for i in cover_blend_issues(project, 1, cover, issue))


def test_cover_direction_is_selected_after_proposals_and_reused_on_resume(monkeypatch, tmp_path) -> None:
    from ppt_agent.agent import active_tools
    monkeypatch.setenv("PPT_COVER_DESIGN", "free")
    r = runtime(tmp_path)
    built = r.execute("init_deck", {"path": "deck", "title": "AI应用", "pages": [{"type": "cover", "title": "AI应用"}]})
    page = built["pages"][0]["file"]
    directions = [{"concept": f"方向{i}", "composition": f"构图{i}", "palette": f"配色{i}", "typography": f"字体{i}"}
                  for i in range(3)]
    chosen = r.execute("choose_cover_direction", {"path": page, "directions": directions, "selected": 2})
    assert chosen["ok"], chosen
    assert chosen["selected"] == 2 and chosen["direction"] == directions[1]
    resumed = runtime(tmp_path, copy.deepcopy(r.state))
    assert resumed.execute("choose_cover_direction", {"path": page, "directions": directions, "selected": 1})["selected"] == 2
    assert not r.execute("choose_cover_direction", {"path": "deck/pages/02-content.page", "directions": directions})["ok"]
    for state in [{"editing": {"policy": "restyle"}}, {"inputs": ["inputs/template.pptx"]}]:
        assert "choose_cover_direction" not in {s["function"]["name"] for s in active_tools(state)}
    monkeypatch.delenv("PPT_COVER_DESIGN")
    assert "choose_cover_direction" not in {s["function"]["name"] for s in active_tools({})}
    assert not r.execute("choose_cover_direction", {"path": page, "directions": directions})["ok"]
