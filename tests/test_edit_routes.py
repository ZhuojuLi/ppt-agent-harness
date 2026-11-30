"""Edit routes: rebuild for unify/beautify restyles, assemble_pages for expand/shrink, density guards."""
from pathlib import Path
import json
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from pptx import Presentation
from pptx.util import Inches, Pt
import pytest
import yaml

from ppt_agent.edit_ops import density_issues
from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.tools import ToolRuntime


def _deck(path, pages=4, words="内容", size=14, notes=True):
    deck = Presentation()
    for i in range(1, pages + 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(1), Inches(0.5), Inches(8), Inches(1))
        box.text_frame.text = f"第{i}页标题"
        body = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(8), Inches(3))
        body.text_frame.text = f"{words}{i}" * 6
        for p in body.text_frame.paragraphs:
            for r in p.runs:
                r.font.size = Pt(size)
        num = slide.shapes.add_textbox(Inches(9), Inches(7), Inches(1), Inches(0.3))
        num.text_frame.text = f"{i:02d} / {pages:02d}"
        if notes:
            slide.notes_slide.notes_text_frame.text = f"备注{i}"
    deck.save(path)
    return path


def _runtime(tmp_path, original):
    (tmp_path / "inputs").mkdir(exist_ok=True)
    target = tmp_path / "inputs" / "reference.pptx"
    target.write_bytes(Path(original).read_bytes())
    state = {"inputs": ["inputs/reference.pptx"], "reviews": {}, "renders": {}, "seen_images": {}, "queued_images": [],
             "loaded_skills": []}
    from ppt_agent.skills import SkillRegistry
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None, vision=True), state, SkillRegistry(), None), state


def test_rebuild_only_for_restyle_and_requires_same_page_count(tmp_path):
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx"))
    bad = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2,
                                             "approach": "rebuild", "reason": "x"})
    assert not bad["ok"] and "rebuild" in bad["error"]
    ok = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle", "approach": "rebuild",
                                            "reason": "统一版式"})
    assert ok["ok"] and "rebuild_next" in ok
    plan = [{"type": "cover", "title": "封面"}, {"type": "content", "title": "A"}, {"type": "content", "title": "B"}]
    wrong = runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": plan})
    assert not wrong["ok"] and "page count" in wrong["error"]
    built = runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": plan + [{"type": "content", "title": "C"}]})
    assert built["ok"] and len(built["original_pages"]) == 4
    page = yaml.safe_load((tmp_path / "deck" / "pages" / "02-list.page").read_text(encoding="utf-8"))
    assert page["notes"] == "备注2"                      # original notes carried over


def test_keep_layout_restyle_still_blocks_init_deck(tmp_path):
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle", "reason": "换蓝色"})
    result = runtime.execute("init_deck", {"path": "deck", "title": "t", "pages": [{"type": "content", "title": "A"}]})
    assert not result["ok"]


def test_assemble_pages_keeps_original_layout_registers_map_and_renumbers(tmp_path):
    original = _deck(tmp_path / "src.pptx", pages=4)
    runtime, state = _runtime(tmp_path, original)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2, "reason": "4→2"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    result = runtime.execute("assemble_pages", {"source": "deck", "output": "deck2",
                                                "plan": [{"base": 1, "absorb": [2]}, {"base": 3}]})
    assert result["ok"], result
    assert state["content_mapping"]["data"]["page_map"] == {"1": [1], "2": [1], "3": [2], "4": []}
    assert state["content_mapping"]["data"]["notes_map"]["4"] == [2]
    page2 = yaml.safe_load((tmp_path / "deck2" / "pages" / "02.page").read_text(encoding="utf-8"))
    texts = [e["content"]["text"] for e in page2["elements"] if isinstance(e.get("content"), dict)]
    assert "第3页标题" in texts and "02 / 02" in texts      # original page kept, page number renumbered
    # shrink (11-07): a merged page lists its source pages' screenshots and files for the model to merge from
    assert result["pages"][0]["source_files"] == ["deck/pages/01.page", "deck/pages/02.page"]
    assert len(result["pages"][0]["source_images"]) == 2 and "source_files" not in result["pages"][1]
    bad = runtime.execute("assemble_pages", {"source": "deck", "output": "deck3", "plan": [{"base": 1}]})
    assert not bad["ok"] and "target_pages" in bad["error"]


def test_expand_like_pages_start_with_placeholders_and_keep_every_original(tmp_path):
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=2))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand", "target_pages": 3, "reason": "2→3"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    missing = runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1}, {"like": 1}, {"like": 1}]})
    assert not missing["ok"] and "every original page" in missing["error"]
    ok = runtime.execute("assemble_pages", {"source": "deck", "output": "d3", "plan": [{"base": 1}, {"like": 2}, {"base": 2}]})
    assert ok["ok"] and ok["pages"][1]["kind"] == "new_page_from_layout"
    page = (tmp_path / "d3" / "pages" / "02.page").read_text(encoding="utf-8")
    assert "【待填" in page and "02 / 03" in page


def test_density_guards(tmp_path):
    original = _deck(tmp_path / "o.pptx", pages=3, words="正文内容较多", size=14)
    stuffed = _deck(tmp_path / "s.pptx", pages=3, words="很长的合并内容" * 40, size=9)
    issues, _ = density_issues(original, stuffed, "shrink")
    codes = {i["code"] for i in issues}
    assert codes == {"font_shrunk"}                      # 9pt is below the readable floor
    assert next(i for i in issues if i["code"] == "font_shrunk")["min_readable_pt"] == 10.0
    # 11-04: no character ceiling; a dense page at a readable size is judged by the render checks, and a
    # body set a little smaller than the original (14 -> 11pt) is fine
    dense = _deck(tmp_path / "d.pptx", pages=3, words="很长的合并内容" * 40, size=11)
    assert density_issues(original, dense, "shrink")[0] == []
    same, _ = density_issues(original, original, "shrink")
    assert not same
    sparse = _deck(tmp_path / "e.pptx", pages=3, words="", size=14)
    _, warnings = density_issues(original, sparse, "expand")
    assert any(w["code"] == "sparse_page" for w in warnings)


def test_light_deck_may_merge_pages_verbatim(tmp_path):
    """Badcase 10-27 shrink: a deck with little text merges pages without cuts (Doubao does the same);
    the old 1.25x-fullest-page ceiling forced deletions."""
    original = _deck(tmp_path / "o.pptx", pages=4, words="短句", size=14)
    merged = _deck(tmp_path / "m.pptx", pages=2, words="短句短句短句", size=14)
    issues, _ = density_issues(original, merged, "shrink")
    assert not [i for i in issues if i["code"] == "page_overfilled"]
    from ppt_agent.edit_ops import volume_plan
    heavy = _deck(tmp_path / "h.pptx", pages=4, words="这是一段很长的正文内容需要压缩" * 4, size=14)
    # 11-07: shrink has one mode; the model decides how much to cut (free-merge experiment)
    assert volume_plan(original, "shrink", 2)["mode"] == volume_plan(heavy, "shrink", 2)["mode"] == "shrink"
    assert volume_plan(heavy, "expand", 8)["mode"] == "restructure"
    assert volume_plan(original, "expand", 8)["mode"] == "enrich"


def test_full_deck_expands_by_topic_and_duplicate_guard(tmp_path):
    """11-05 (replaces the 10-27 spread split): full pages expand by topic; the old "same base twice" plan is
    still accepted for a single-section page, and a copy that keeps the other section's text is blocked."""
    heavy = _deck(tmp_path / "src.pptx", pages=2, words="这是一段很长的正文内容需要压缩" * 4, size=14)
    runtime, state = _runtime(tmp_path, heavy)
    configured = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand",
                                                    "target_pages": 4, "reason": "2→4"})
    assert configured["volume_plan"]["mode"] == "restructure" and "suggested_plan" in configured["assemble_next"]
    assert configured["volume_plan"]["suggested_plan"][0] == {"base": 1}
    from ppt_agent.edit_ops import split_duplicates

    def lines_deck(path, pages):
        deck = Presentation()
        for lines in pages:
            box = deck.slides.add_slide(deck.slide_layouts[6]).shapes.add_textbox(Inches(1), Inches(1), Inches(8), Inches(4))
            box.text_frame.text = "\n".join(lines)
        deck.save(path)
        return path

    section = lambda n: [f"第{n}节的第{k}条原文内容比较长一些" for k in range(4)]
    footer = "经营规划示例，所有金额均为假设说明"
    src = lines_deck(tmp_path / "two.pptx", [section(1) + section(2) + [footer], section(3) + [footer]])
    bad = lines_deck(tmp_path / "bad.pptx", [section(1) + section(2) + [footer], section(1) + section(2) + [footer],
                                              section(3) + [footer]])
    good = lines_deck(tmp_path / "good.pptx", [section(1) + [footer], section(2) + [footer], section(3) + [footer]])
    found = split_duplicates(src, bad)
    assert found and found[0]["code"] == "duplicated_after_split" and found[0]["output_pages"] == [1, 2]
    assert not split_duplicates(src, good)            # repeated footer is not a duplicate


def test_shrink_is_one_short_route_and_copy_of_still_reaches_any_original_page(tmp_path):
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=4, words="短句"))
    configured = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink",
                                                    "target_pages": 2, "reason": "4→2"})
    assert configured["guide"] == "references/shrink.md" and "volume_plan" not in configured
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    out = runtime.execute("assemble_pages", {"source": "deck", "output": "d2",
                                             "plan": [{"base": 1, "absorb": [2]}, {"base": 3, "absorb": [4]}]})
    assert out["ok"] and out["next"].startswith("Group the pages") and len(out["next"]) < 600
    source = yaml.safe_load((tmp_path / "deck" / "pages" / "02.page").read_text(encoding="utf-8"))
    body = next(e for e in source["elements"] if "短句2" in str((e.get("content") or {}).get("text", "")))
    patched = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": "from2", "copy_of": f"p2:{body['elementId']}", "bounds": [500, 150, 400, 200]}]})
    assert patched["ok"], patched
    bad = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": "x", "copy_of": "p2:nope"}]})
    assert not bad["ok"] and "Original page 2" in bad["error"]


def _photo_deck(path, pages=2):
    from PIL import Image
    deck = Presentation()
    for i in range(1, pages + 1):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(1), Inches(0.5), Inches(8), Inches(1))
        run = box.text_frame.paragraphs[0].add_run(); run.text = f"第{i}页标题"; run.font.size = Pt(28)
        body = slide.shapes.add_textbox(Inches(1), Inches(2), Inches(5), Inches(2))
        body.text_frame.text = f"第{i}页正文很长的一句话需要被压缩改写"
        img = path.parent / f"img{i}.png"; Image.new("RGB", (200, 100), (40 * i, 80, 120)).save(img)
        slide.shapes.add_picture(str(img), Inches(6.5), Inches(2), Inches(3), Inches(1.5))
        slide.notes_slide.notes_text_frame.text = f"备注{i}"
    deck.save(path)
    return path


def test_patch_rich_text_and_copy_of(tmp_path):
    runtime, _ = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx"))
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    page = tmp_path / "deck" / "pages" / "01.page"
    data = yaml.safe_load(page.read_text(encoding="utf-8"))
    title = next(e for e in data["elements"] if (e.get("content") or {}).get("text") == "第1页标题")
    assert title["content"].get("paragraphs")
    out = runtime.execute("patch_pptd", {"path": "deck/pages/01.page", "updates": [
        {"elementId": title["elementId"], "content": {"text": "新标题\n第二行"}},
        {"elementId": "extra", "copy_of": title["elementId"], "bounds": [60, 400, 300, 40]}]})
    assert out["ok"], out
    data = yaml.safe_load(page.read_text(encoding="utf-8"))
    by = {e["elementId"]: e for e in data["elements"]}
    runs = [r["text"] for p in by[title["elementId"]]["content"]["paragraphs"] for r in p["runs"]]
    assert runs == ["新标题", "第二行"] and by[title["elementId"]]["content"]["paragraphs"][0]["runs"][0].get("fontSize") == 28
    assert by["extra"]["bounds"] == [60, 400, 300, 40]
    bad = runtime.execute("patch_pptd", {"path": "deck/pages/01.page", "updates": [{"elementId": "nope", "content": {"text": "x"}}]})
    assert not bad["ok"] and "this page has" in bad["error"]


def test_text_patch_retains_emphasis_and_applies_explicit_font_updates(tmp_path):
    from ppt_agent.pptd_backend.pptd import load_project
    from ppt_agent.pptd_backend.render import render
    runtime, _ = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx"))
    convert_pptx(tmp_path / "inputs/reference.pptx", tmp_path / "deck")
    file = tmp_path / "deck/pages/01.page"
    page = yaml.safe_load(file.read_text())
    title = next(e for e in page["elements"] if (e.get("content") or {}).get("text") == "第1页标题")
    title["content"].update(text="本期增长35.5%", paragraphs=[{"align": "left", "runs": [
        {"text": "本期增长", "fontSize": 20, "color": "#333333"},
        {"text": "35.5%", "fontSize": 28, "color": "#C00000", "bold": True}]}])
    file.write_text(yaml.safe_dump(page, allow_unicode=True))
    patched = runtime.execute("patch_pptd", {"path": "deck/pages/01.page", "updates": [
        {"elementId": title["elementId"], "content": {"text": "本季度增长35.5%"}},
        {"elementId": "new_label", "elementType": "text", "bounds": [60, 420, 200, 40], "content": {"text": "新增说明"}}]})
    assert patched["ok"]
    render(load_project(tmp_path / "deck"), str(tmp_path / "result.pptx"))
    shape = next(s for s in Presentation(tmp_path / "result.pptx").slides[0].shapes if s.has_text_frame and "35.5%" in s.text)
    assert shape.text == "本季度增长35.5%"
    highlight = next(r for r in shape.text_frame.paragraphs[0].runs if r.text == "35.5%")
    assert highlight.font.size.pt == 28 and str(highlight.font.color.rgb) == "C00000" and highlight.font.bold
    runtime.execute("patch_pptd", {"path": "deck/pages/01.page", "updates": [
        {"elementId": title["elementId"], "content": {"fontSize": 22, "color": "#003366"}}]})
    data = yaml.safe_load(file.read_text())
    updated = next(e for e in data["elements"] if e["elementId"] == title["elementId"])
    assert all(r["fontSize"] == 22 and r["color"] == "#003366" for p in updated["content"]["paragraphs"] for r in p["runs"])


def test_record_changes_by_quote_and_like_page_photo_flag(tmp_path):
    from ppt_agent.pptd import check
    runtime, state = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx", pages=2))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand", "target_pages": 3, "reason": "2→3"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    result = runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1}, {"like": 1}, {"base": 2}]})
    assert result["ok"] and result["unused_images"] == []
    report = check(tmp_path / "d2")
    assert any(i["code"] == "placeholder_image" for i in report["issues"])
    page2 = yaml.safe_load((tmp_path / "d2" / "pages" / "02.page").read_text(encoding="utf-8"))
    image = next(e for e in page2["elements"] if e["elementType"] == "image")
    deleted = runtime.execute("patch_pptd", {"path": "d2/pages/02.page", "updates": [{"elementId": image["elementId"], "delete": True}]})
    assert deleted["vacated_image_regions"] == [{"elementId": image["elementId"], "bounds": image["bounds"]}]
    assert "Reflow" in deleted["next"]
    assert not any(i["code"] == "placeholder_image" for i in check(tmp_path / "d2")["issues"])
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    runtime.state["content_mapping"] = None
    from ppt_agent.storage import atomic_json
    atomic_json(tmp_path / "m.json", {"page_map": {"1": [1], "2": [1]}, "changes": {}})
    runtime.execute("set_content_map", {"path": "m.json"})
    out = runtime.execute("record_changes", {"entries": [
        {"source": "第2页正文很长", "action": "rewrite", "replacement": "第2页短句", "reason": "压缩"},
        {"source": "不存在的句子", "action": "omit", "reason": "冗余重复"}]})
    assert out["ok"], out
    assert out["registered_atoms"] == 1 and out["problems"]
    changes = json.loads((tmp_path / "m.json").read_text())["changes"]
    assert list(changes.values())[0]["replacement"] == "第2页短句"


def test_page_context_and_source_page_candidates(tmp_path):
    runtime, state = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx", pages=3))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2, "reason": "3→2"})
    convert_pptx(tmp_path / "inputs/reference.pptx", tmp_path / "deck")
    assembled = runtime.execute("assemble_pages", {"source": "deck", "output": "merged", "plan": [
        {"base": 1, "absorb": [3]}, {"base": 2}]})
    assert assembled["ok"] and assembled["pages"][0]["source_files"]
    focused = runtime.execute("read_pptd", {"path": "merged", "page": 1})
    assert focused["ok"] and focused["file"] == "merged/pages/01.page"
    assert {a["source_page"] for a in focused["original_atoms"]} == {1, 3}
    # 11-10: merged-page chrome keeps text + one style (single-style rich-text runs are dropped to keep the file short)
    assert all((e.get("content") or {}).get("text") for e in focused["elements"] if e.get("elementType") == "text")
    before = (tmp_path / "content-map.json").read_bytes()
    wrong = runtime.execute("record_changes", {"entries": [{"source": "第3页正文很长", "source_page": 1,
        "action": "rewrite", "replacement": "第3页短句", "reason": "压缩"}]})
    assert not wrong["ok"] and wrong["registered_atoms"] == 0
    assert wrong["problems"][0]["candidates"][0]["source_page"] == 3
    assert (tmp_path / "content-map.json").read_bytes() == before
    ambiguous = runtime.execute("record_changes", {"entries": [{"source": "正文很长", "action": "omit", "reason": "冗余"}]})
    assert not ambiguous["ok"] and len(ambiguous["problems"][0]["candidates"]) == 3
    good = runtime.execute("record_changes", {"entries": [{"source": "第3页正文很长", "source_page": 3,
        "action": "rewrite", "replacement": "第3页短句", "reason": "压缩"}]})
    assert good["ok"] and good["registered_atoms"] == 1


def test_rewrite_same_count_has_identity_map_and_retargeting(tmp_path):
    runtime, state = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx", pages=2))
    result = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "rewrite", "target_pages": 2, "reason": "原页改写"})
    assert result["ok"] and state["content_mapping"]["data"]["page_map"] == {"1": [1], "2": [2]}
    result = runtime.execute("record_changes", {"entries": [{"source": "第2页正文很长", "source_page": 2,
        "target_pages": [1], "action": "rewrite", "replacement": "第2页短句", "reason": "合并"}]})
    assert result["ok"] and state["content_mapping"]["data"]["page_map"]["2"] == [1]
    assert state["content_mapping"]["data"]["notes_map"]["2"] == [2]


def test_reused_photo_checked_by_bytes_at_export_and_delivery(tmp_path):
    from ppt_agent.pptd import check
    from ppt_agent.pptd_backend.pptd import load_project
    from ppt_agent.pptd_backend.render import render
    runtime, _ = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx", pages=2))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand", "target_pages": 3, "reason": "2→3"})
    convert_pptx(tmp_path / "inputs/reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "expanded", "plan": [{"base": 1}, {"like": 1}, {"base": 2}]})
    page_path = tmp_path / "expanded/pages/02.page"
    data = yaml.safe_load(page_path.read_text())
    photo = next(e for e in data["elements"] if e["elementType"] == "image")
    renamed = tmp_path / "expanded/media/renamed.png"
    renamed.write_bytes((tmp_path / "expanded" / photo["src"]).read_bytes())
    patched = runtime.execute("patch_pptd", {"path": "expanded/pages/02.page", "updates": [
        {"elementId": photo["elementId"], "src": "media/renamed.png"}]})
    assert patched["ok"]
    assert any(i["code"] == "placeholder_image" for i in check(tmp_path / "expanded")["issues"])
    # A rewritten page may lose its YAML metadata; delivery still knows it was added.
    rewritten = yaml.safe_load(page_path.read_text())
    rewritten.pop("new_page_from_layout")
    rewritten["elements"] = [{k: v for k, v in e.items() if k != "placeholder_image"} for e in rewritten["elements"]]
    page_path.write_text(yaml.safe_dump(rewritten, allow_unicode=True))
    # Export directly to exercise final PPTX preservation even without render_pptd's preflight.
    render(load_project(tmp_path / "expanded"), str(tmp_path / "bad.pptx"))
    result = runtime.execute("check_edit_content", {"pptx": "bad.pptx"})
    flagged = [i for i in result["output_page_issues"] if i["code"] == "reused_photo_on_new_page"]
    assert not result["ok"] and flagged and flagged[0]["output_page"] == 2 and "page" not in flagged[0]
    runtime.execute("patch_pptd", {"path": "expanded/pages/02.page", "updates": [{"elementId": photo["elementId"], "delete": True}]})
    assert not any(i["code"] == "placeholder_image" for i in check(tmp_path / "expanded")["issues"])


def test_focused_content_report_and_isolated_bad_page(tmp_path):
    from ppt_agent.pptd_backend.pptd import load_project
    from ppt_agent.pptd_backend.render import render
    runtime, _ = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx", pages=3))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2, "reason": "合并"})
    convert_pptx(tmp_path / "inputs/reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "merged", "plan": [{"base": 1, "absorb": [3]}, {"base": 2}]})
    _legacy_merge(tmp_path, "merged")   # mechanics below assume the pre-11-07 start
    page = yaml.safe_load((tmp_path / "merged/pages/01.page").read_text())
    title = next(e for e in page["elements"] if (e.get("content") or {}).get("text") == "第1页标题")
    runtime.execute("patch_pptd", {"path": "merged", "page": 1, "updates": [{"elementId": title["elementId"], "delete": True}]})
    render(load_project(tmp_path / "merged"), str(tmp_path / "out.pptx"))
    focused = runtime.execute("check_edit_content", {"pptx": "out.pptx", "source_page": 3})
    # 11-10: a dropped picture is listed (visuals_not_kept), not blocking - shrink first, retention later
    assert focused["issues"] == [] and [v["code"] for v in focused["visuals_not_kept"]] == ["image_lost"]
    # shrink: a deleted title is a detail listed in not_carried_over, not a blocking issue (11-04)
    assert focused["ok"] and focused["focus_ok"] and focused["output_pages"][0]["page"] == 1
    assert any(i["source"] == "第1页标题" for i in focused["not_carried_over"])
    full = json.loads(Path(focused["report"]).read_text())
    assert len(full["issues"]) == focused["issue_count"] == 0
    changed = runtime.execute("patch_pptd", {"path": "merged", "page": 1, "updates": [
        {"elementId": "label", "elementType": "text", "bounds": [60, 420, 200, 40], "content": {"text": "合并说明"}}]})
    assert changed["ok"]
    (tmp_path / "merged/pages/02.page").write_text("")
    assert runtime.execute("read_pptd", {"path": "merged", "page": 1})["ok"]
    assert not runtime.execute("read_pptd", {"path": "merged", "page": 2})["ok"]
    assert runtime.execute("read_pptd", {"path": "merged"})["page_errors"]


def test_rebuild_saved_content_report_matches_effective_preservation_policy(tmp_path):
    from ppt_agent.pptd_backend.pptd import load_project
    from ppt_agent.pptd_backend.render import render
    runtime, _ = _runtime(tmp_path, _photo_deck(tmp_path / "src.pptx", pages=2))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle", "approach": "rebuild", "reason": "统一视觉"})
    convert_pptx(tmp_path / "inputs/reference.pptx", tmp_path / "deck")
    result = runtime.execute("patch_pptd", {"path": "deck", "page": 1, "updates": [
        {"elementId": "header", "elementType": "text", "bounds": [60, 420, 200, 40], "content": {"text": "新增页首"}}]})
    assert result["ok"]
    render(load_project(tmp_path / "deck"), str(tmp_path / "out.pptx"))
    checked = runtime.execute("check_edit_content", {"pptx": "out.pptx"})
    assert checked["ok"]
    saved = json.loads(Path(checked["report"]).read_text())
    assert saved["ok"] and not saved["issues"] and saved["approach"] == "rebuild"


def test_rebuild_can_convert_shape_grid_to_native_table_without_losing_data(tmp_path):
    from ppt_agent.presentation import compare_content
    source = Presentation()
    slide = source.slides.add_slide(source.slide_layouts[6])
    for n, text in enumerate(["营收", "80亿元"]):
        slide.shapes.add_textbox(Inches(1 + n * 3), Inches(2), Inches(3), Inches(1)).text = text
    slide.notes_slide.notes_text_frame.text = "原始备注"
    source.save(tmp_path / "source.pptx")
    target = Presentation(tmp_path / "source.pptx")
    slide = target.slides[0]
    for shape in list(slide.shapes):
        shape._element.getparent().remove(shape._element)
    table = slide.shapes.add_table(1, 2, Inches(1), Inches(2), Inches(6), Inches(1)).table
    table.cell(0, 0).text = "营收"; table.cell(0, 1).text = "80亿元"
    target.save(tmp_path / "table.pptx")
    strict = compare_content(tmp_path / "source.pptx", tmp_path / "table.pptx")
    assert any(i["code"] == "table_changed" for i in strict["issues"])
    rebuilt = compare_content(tmp_path / "source.pptx", tmp_path / "table.pptx", allow_additions=True)
    assert rebuilt["ok"]
    # Existing native data stays protected, including multiplicity, when extra tables are allowed.
    table.cell(0, 1).text = "81亿元"
    target.save(tmp_path / "changed.pptx")
    damaged = compare_content(tmp_path / "table.pptx", tmp_path / "changed.pptx", allow_additions=True)
    assert not damaged["ok"] and any(i["code"] == "table_changed" for i in damaged["issues"])
    runtime, _ = _runtime(tmp_path, tmp_path / "source.pptx")
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle", "approach": "rebuild", "reason": "重建版式"})
    assert runtime.execute("check_edit_content", {"pptx": "table.pptx"})["ok"]


def _registered_text_repairs(tmp_path):
    source = _photo_deck(tmp_path / "src.pptx", pages=2)
    deck = Presentation(source)
    for slide in deck.slides:
        next(s for s in slide.shapes if s.has_text_frame and "正文" in s.text).text = "相同的原句，指标35.5%。"
    deck.save(source)
    runtime, state = _runtime(tmp_path, source)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "rewrite", "target_pages": 2, "reason": "缩短正文"})
    convert_pptx(tmp_path / "inputs/reference.pptx", tmp_path / "deck")
    ids = []
    for n in [1, 2]:
        page = yaml.safe_load((tmp_path / f"deck/pages/{n:02d}.page").read_text())
        element = next(e for e in page["elements"] if (e.get("content") or {}).get("text") == "相同的原句，指标35.5%。")
        ids.append(element["elementId"])
        runtime.execute("patch_pptd", {"path": f"deck/pages/{n:02d}.page", "updates": [
            {"elementId": element["elementId"], "content": {"text": "· 初版短句35.5%。"}}]})
    registered = runtime.execute("record_changes", {"entries": [
        {"source": "相同的原句，指标35.5%。", "source_page": n, "action": "rewrite", "replacement": "初版短句35.5%。", "reason": "精简表达"}
        for n in [1, 2]]})
    assert registered["ok"]
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    assert rendered["ok"] and rendered["content_check"]["ok"]
    return runtime, state, ids, rendered["pptx"]


def test_patch_syncs_unique_rewrite_span_only_on_its_mapped_page(tmp_path):
    runtime, state, ids, _ = _registered_text_repairs(tmp_path)
    previous_sha = state["content_mapping"]["sha256"]
    state["content_review"] = {"verdict": "pass"}
    patched = runtime.execute("patch_pptd", {"path": "deck", "page": 1, "updates": [
        {"elementId": ids[0], "content": {"text": "· Revised 35.5%."}}]})
    assert patched["ok"] and len(patched["updated_rewrite_atoms"]) == 1
    changes = state["content_mapping"]["data"]["changes"]
    first = next(c for key, c in changes.items() if key.startswith("p1."))
    second = next(c for key, c in changes.items() if key.startswith("p2."))
    assert first["replacement"] == "Revised 35.5%." and second["replacement"] == "初版短句35.5%。"
    assert state["content_mapping"]["sha256"] != previous_sha and "content_review" not in state
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    assert rendered["ok"] and rendered["content_check"]["ok"]
    runtime.execute("patch_pptd", {"path": "deck", "page": 1, "updates": [
        {"elementId": ids[0], "content": {"text": "· Numbers omitted."}}]})
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    assert not rendered["content_check"]["ok"]
    assert any(i["code"] == "rewrite_missing_numbers" for i in rendered["content_check"]["issues"])
    deleted = runtime.execute("patch_pptd", {"path": "deck", "page": 1, "updates": [{"elementId": ids[0], "delete": True}]})
    assert deleted["ok"] and not deleted.get("updated_rewrite_atoms")
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    assert not rendered["content_check"]["ok"]  # deletion never silently becomes an authorized omission


def test_patch_leaves_ambiguous_rewrite_spans_explicit(tmp_path):
    runtime, state, ids, _ = _registered_text_repairs(tmp_path)
    previous_sha = state["content_mapping"]["sha256"]
    clone = runtime.execute("patch_pptd", {"path": "deck", "page": 1, "updates": [
        {"elementId": "second-copy", "copy_of": ids[0], "bounds": [60, 400, 300, 40]}]})
    assert clone["ok"] and not clone.get("updated_rewrite_atoms")
    patched = runtime.execute("patch_pptd", {"path": "deck", "page": 1, "updates": [
        {"elementId": ids[0], "content": {"text": "另一种表达。"}}]})
    assert patched["ok"] and not patched.get("updated_rewrite_atoms")
    assert state["content_mapping"]["sha256"] == previous_sha


def test_split_accounting_renumbers_and_accepts_row_split_tables(tmp_path):
    """opt23 cafe: page numbers after a split and a table split by rows over two pages were reported
    as lost content (the model then printed '04（原04）' footers)."""
    from ppt_agent.content_map import compare_mapped

    def deck(path, pages):
        d = Presentation()
        for number, rows in pages:
            slide = d.slides.add_slide(d.slide_layouts[6])
            slide.shapes.add_textbox(Inches(9), Inches(7), Inches(0.6), Inches(0.3)).text_frame.text = number
            if rows:
                table = slide.shapes.add_table(len(rows), 2, Inches(1), Inches(1), Inches(6), Inches(3)).table
                for r, row in enumerate(rows):
                    for c, value in enumerate(row):
                        table.cell(r, c).text = value
        d.save(path)
        return path

    rows = [["项目", "金额"], ["设备", "60,000"], ["装修", "85,000"], ["押金", "54,000"]]
    original = deck(tmp_path / "o.pptx", [("01", rows)])
    split = deck(tmp_path / "s.pptx", [("01", rows[:3]), ("02", [rows[0], rows[3]])])
    result = compare_mapped(original, split, "expand", 2, {"page_map": {"1": [1, 2]}})
    assert result["ok"], result["issues"]
    statuses = {a["status"] for a in result["accounted"]}
    assert "retained_split_table" in statuses
    lost = deck(tmp_path / "l.pptx", [("01", rows[:3]), ("02", [rows[0]])])
    assert not compare_mapped(original, lost, "expand", 2, {"page_map": {"1": [1, 2]}})["ok"]
    renumbered = deck(tmp_path / "r.pptx", [("02", rows), ("03", None)])
    assert compare_mapped(original, renumbered, "expand", 2, {"page_map": {"1": [1, 2]}})["ok"]


def _legacy_merge(tmp_path, project="d2", source="deck"):
    """Merged pages as assembled before 11-07: the base page unchanged (absorbed content not placed).
    Tests of text registration (rewording into base elements) start from that state."""
    import copy, re
    for file in sorted((tmp_path / project / "pages").glob("*.page")):
        page = yaml.safe_load(file.read_text(encoding="utf-8"))
        if not page.get("merged_from"):
            continue
        ref = page["layoutFrom"]
        src = yaml.safe_load((tmp_path / source / "pages" / f"{ref:02d}.page").read_text(encoding="utf-8"))
        numbers = {e["elementId"]: e["content"] for e in page["elements"]
                   if re.fullmatch(r"\s*\d{1,3}\s*(/\s*\d{1,3})?\s*", str((e.get("content") or {}).get("text", "")))}
        restored = []
        for element in src["elements"]:
            element = copy.deepcopy(element)
            if element["elementId"] in numbers:
                element["content"] = numbers[element["elementId"]]        # keep the renumbered page number
            if str((element.get("content") or {}).get("text", "")).strip():
                element["sourceRefs"] = [f"p{ref}:{element['elementId']}"]
            restored.append(element)
        page["elements"] = restored
        page.pop("merged_from")
        file.write_text(yaml.safe_dump(page, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")

def _merge_deck(path):
    deck = Presentation()
    lines = {1: ["第一页的标题", "市场份额连续三年保持15%以上的复合增长率", "用户复购率达到45%并持续攀升"],
             2: ["第二页的标题", "整合电商门店与社交平台的多维数据形成统一中台", "实现全渠道会员一体化运营的目标"]}
    for n in (1, 2):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        for k, text in enumerate(lines[n]):
            box = slide.shapes.add_textbox(Inches(1), Inches(1 + 1.2 * k), Inches(8), Inches(1))
            box.text_frame.text = text
            box.text_frame.paragraphs[0].runs[0].font.size = Pt(14)
    deck.save(path)
    return path


def test_in_place_rewrites_register_themselves(tmp_path):
    """opt23 e14: the model quoted 163 lines back in one record_changes call (and misquoted some). A line
    reworded inside its own element, or condensed into another element on the same page, is registered by
    patch_pptd; numbers that disappear are reported at once; deleted lines are reported, not auto-omitted."""
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    assert runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})["ok"]
    _legacy_merge(tmp_path)   # registration mechanics below assume the pre-11-07 start
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    ids = {e["content"]["text"]: e["elementId"] for e in page["elements"] if isinstance(e.get("content"), dict)}
    out = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": ids["市场份额连续三年保持15%以上的复合增长率"], "content": {"text": "份额三年复合增长超15%"}},
        {"elementId": ids["用户复购率达到45%并持续攀升"],
         "content": {"text": "复购率持续攀升；整合电商门店与社交平台多维数据，形成统一中台"}}]})
    assert out["ok"] and out["auto_registered_rewrites"] == 3, out
    assert out["numbers_dropped"][0]["numbers"] == ["45%"]
    changes = state["content_mapping"]["data"]["changes"]
    assert {c["replacement"] for c in changes.values()} == {"份额三年复合增长超15%",
                                                           "复购率持续攀升；整合电商门店与社交平台多维数据，形成统一中台"}
    # a later edit of the same element keeps its registration current
    again = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": ids["市场份额连续三年保持15%以上的复合增长率"], "content": {"text": "份额连续三年复合增长超15%"}}]})
    assert again["ok"] and "份额连续三年复合增长超15%" in {c["replacement"] for c in
                                                     state["content_mapping"]["data"]["changes"].values()}
    gone = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        {"elementId": ids["第一页的标题"], "delete": True}]})
    assert gone["ok"] and gone["removed_original_lines"][0]["source"] == "第一页的标题"
    assert not any(k for k, c in state["content_mapping"]["data"]["changes"].items() if c["action"] == "omit")


def test_wildcard_omit_covers_only_labels_and_images_and_output_page_issues_are_labelled(tmp_path):
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path)   # registration mechanics below assume the pre-11-07 start
    early = runtime.execute("record_changes", {"entries": [{"source": "*", "source_page": 2, "action": "omit", "reason": "过渡页"}]})
    assert not early["ok"] and "render_pptd" in early["problems"][0]["error"]
    rendered = runtime.execute("render_pptd", {"path": "d2"})
    # 11-08: a missing topic is listed for the delivery note, it does not block
    assert rendered["ok"] and rendered["content_check"]["ok"]
    assert [t["source_page"] for t in rendered["content_check"]["topics_not_found"]] == [2]
    out = runtime.execute("record_changes", {"entries": [{"source": "*", "source_page": 2, "action": "omit",
                                                          "reason": "过渡标题并入第1页"}]})
    assert out["ok"] and out["registered_atoms"] == 1                      # only the short title
    assert len(out["problems"][0]["not_included"]) == 2                    # the two sentences need their own decision
    changes = state["content_mapping"]["data"]["changes"]
    assert [c["action"] for c in changes.values()] == ["omit"]
    report = runtime.execute("check_edit_content", {"pptx": "renders/pptd/deck.pptx"})
    assert report["ok"] and {i["source_page"] for i in report["not_carried_over"]} == {2}


def test_content_check_of_a_stale_pptx_asks_for_a_render(tmp_path):
    """opt24 e14c: checking the previous export right after patching reported the new wording as missing."""
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path)   # mechanics below assume the pre-11-07 start
    assert runtime.execute("render_pptd", {"path": "d2"})["ok"]
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    target = next(e["elementId"] for e in page["elements"] if (e.get("content") or {}).get("text") == "用户复购率达到45%并持续攀升")
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": target, "content": {"text": "复购率45%"}}]})
    stale = runtime.execute("check_edit_content", {"pptx": "renders/pptd/deck.pptx"})
    assert not stale["ok"] and stale["pages_edited_after_export"] == [1] and "render_pptd" in stale["next"]
    fresh = runtime.execute("render_pptd", {"path": "d2"})
    assert not any(i.get("code") == "replacement_not_found" for i in fresh["content_check"]["issues"])


def test_lineage_attributes_heavy_condensation_and_explicit_from(tmp_path):
    """opt25: kept elements carry sourceRefs from assemble_pages; copy_of 'p<m>:<id>' and an explicit
    from: [...] add refs. Attribution follows these facts, so a rewrite with little text overlap is still
    registered to the right original line, without fuzzy matching."""
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path)   # registration mechanics below assume the pre-11-07 start
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    by_text = {e["content"]["text"]: e for e in page["elements"] if isinstance(e.get("content"), dict)}
    growth = by_text["市场份额连续三年保持15%以上的复合增长率"]
    assert growth["sourceRefs"] == [f"p1:{growth['elementId']}"]
    source2 = yaml.safe_load(next((tmp_path / "deck" / "pages").glob("02*.page")).read_text(encoding="utf-8"))
    p2 = {e["content"]["text"]: e["elementId"] for e in source2["elements"] if isinstance(e.get("content"), dict)}
    out = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [
        # almost no character overlap with the original sentence: only lineage can attribute it
        {"elementId": growth["elementId"], "content": {"text": "份额年增逾15%"}},
        # a new card that the model says carries original page 2's data-platform line
        {"elementId": "merged", "elementType": "text", "bounds": [60, 400, 600, 40],
         "content": {"text": "多维数据汇成统一中台", "fontSize": 14}, "from": [f"p2:{p2['整合电商门店与社交平台的多维数据形成统一中台']}"]}]})
    assert out["ok"], out
    changes = state["content_mapping"]["data"]["changes"]
    assert {c["replacement"] for c in changes.values()} == {"份额年增逾15%", "多维数据汇成统一中台"}
    new_page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    merged = next(e for e in new_page["elements"] if e["elementId"] == "merged")
    assert merged["sourceRefs"] == [f"p2:{p2['整合电商门店与社交平台的多维数据形成统一中台']}"] and "from" not in merged
    bad = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": "merged", "from": ["第2页"]}]})
    assert not bad["ok"] and "p15:e11" in bad["error"]


def test_stale_detection_covers_manifest_and_media_changes(tmp_path):
    """opt25: export revision = hash of manifest + pages + media, so a theme or image change also marks
    the older PPTX as stale (opt24 compared page mtimes only)."""
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    assert runtime.execute("render_pptd", {"path": "d2"})["ok"]
    fresh = runtime.execute("check_edit_content", {"pptx": "renders/pptd/deck.pptx"})
    assert "stale_pptx" not in fresh
    manifest = tmp_path / "d2" / "deck.pptd"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# theme tweak\n", encoding="utf-8")
    stale = runtime.execute("check_edit_content", {"pptx": "renders/pptd/deck.pptx"})
    assert not stale["ok"] and stale["pages_edited_after_export"] == ["deck"] and "theme" in stale["next"]
    assert runtime.execute("render_pptd", {"path": "d2"})["ok"]
    (tmp_path / "d2" / "media").mkdir(exist_ok=True)
    (tmp_path / "d2" / "media" / "new.png").write_bytes(b"x")
    assert runtime.execute("check_edit_content", {"pptx": "renders/pptd/deck.pptx"})["pages_edited_after_export"] == ["deck"]


def test_number_normalisation_and_acceptance_signal(tmp_path):
    from ppt_agent.content_map import _number_text
    assert _number_text("4,800万") == _number_text("4800万") and _number_text("１５%") == "15%"
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path)   # registration mechanics below assume the pre-11-07 start
    first = runtime.execute("render_pptd", {"path": "d2"})
    # Absorbed page 2 missing is advisory only, never blocks render
    assert first["ok"] and first["content_check"]["topics_not_found"]
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    body = next(e["elementId"] for e in page["elements"] if (e.get("content") or {}).get("text") == "用户复购率达到45%并持续攀升")
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": body, "content": {
        "text": "用户复购率达到45%并持续攀升\n整合多维数据形成统一中台，实现全渠道会员一体化"}}]})
    second = runtime.execute("render_pptd", {"path": "d2"})
    assert second["ok"] and second["content_check"]["ok"] and not second["content_check"]["topics_not_found"]


def test_edit_check_issues_name_the_page_file(tmp_path):
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path, "d2")   # mechanics below assume the pre-11-07 start
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    target = next(e["elementId"] for e in page["elements"] if isinstance(e.get("content"), dict))
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": target, "bounds": [2000, 10, 100, 40]}]})
    failed = runtime.execute("render_pptd", {"path": "d2"})
    assert not failed["ok"]
    assert all(i.get("file") == "d2/pages/01.page" for i in failed["check"]["issues"] if i.get("page") == 1)


def test_focused_check_stays_valid_when_other_pages_changed(tmp_path):
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=4))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 2, "reason": "4→2"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}, {"base": 3, "absorb": [4]}]})
    _legacy_merge(tmp_path)   # registration mechanics below assume the pre-11-07 start
    assert runtime.execute("render_pptd", {"path": "d2"})["ok"]
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "02.page").read_text(encoding="utf-8"))
    target = next(e["elementId"] for e in page["elements"] if (e.get("content") or {}).get("text") == "第3页标题")
    runtime.execute("patch_pptd", {"path": "d2", "page": 2, "updates": [{"elementId": target, "content": {"text": "第3页新标题"}}]})
    unrelated = runtime.execute("check_edit_content", {"pptx": "renders/pptd/deck.pptx", "source_page": 1})
    assert "stale_pptx" not in unrelated and unrelated["source_page"] == 1
    related = runtime.execute("check_edit_content", {"pptx": "renders/pptd/deck.pptx", "source_page": 3})
    assert related["pages_edited_after_export"] == [2]


def test_restyle_text_check_names_missing_lines(tmp_path):
    from ppt_agent.presentation import compare_content
    def deck(path, lines):
        d = Presentation()
        slide = d.slides.add_slide(d.slide_layouts[6])
        for k, text in enumerate(lines):
            slide.shapes.add_textbox(Inches(1), Inches(1 + k), Inches(8), Inches(1)).text_frame.text = text
        d.save(path)
        return path
    original = deck(tmp_path / "o.pptx", ["为什么数字化——双重必然", "头部竞品已完成全渠道数字化基建，流量被持续虹吸。"])
    edited = deck(tmp_path / "e.pptx", ["为什么数字化", "——双重必然", "头部竞品已完成全渠道数字化基建"])
    issue = compare_content(original, edited, allow_additions=True)["issues"][0]
    assert issue["missing_lines"] == ["头部竞品已完成全渠道数字化基建，流量被持续虹吸。"]   # split title is not reported


def test_split_page_renumbering_and_retitled_ordinals_are_not_lost_numbers(tmp_path):
    """opt25 cafe: after a split, the old page number '03' was auto-registered as a rewrite to '05' and the
    section heading '01  客群…' retitled to '客群…' — both reported as lost numbers (13 false issues)."""
    from ppt_agent.content_map import data_numbers
    assert data_numbers("01  客群与消费场景") == [] and data_numbers("3. 渠道下沉，增长15%") == ["15%"]
    assert data_numbers("2026年营收80亿元") == ["2026", "80"]
    def deck(path):
        d = Presentation()
        slide = d.slides.add_slide(d.slide_layouts[6])
        for k, text in enumerate(["01  客群与消费场景", "通勤客占比约60%，早高峰集中", "02  选址与空间规划", "客流按15分钟记录"]):
            slide.shapes.add_textbox(Inches(1), Inches(0.8 + k), Inches(8), Inches(0.8)).text_frame.text = text
        slide.shapes.add_textbox(Inches(9), Inches(7), Inches(0.6), Inches(0.3)).text_frame.text = "01"
        d.save(path)
        return path
    runtime, state = _runtime(tmp_path, deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand", "target_pages": 2, "reason": "1→2"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1}, {"base": 1}]})
    for n, keep, drop in ((1, "01  客群与消费场景", ("02  选址与空间规划", "客流按15分钟记录")),
                          (2, "02  选址与空间规划", ("01  客群与消费场景", "通勤客占比约60%，早高峰集中"))):
        page = yaml.safe_load((tmp_path / "d2" / "pages" / f"{n:02d}.page").read_text(encoding="utf-8"))
        ids = {e["content"]["text"]: e["elementId"] for e in page["elements"] if isinstance(e.get("content"), dict)}
        runtime.execute("patch_pptd", {"path": "d2", "page": n, "updates": [
            {"elementId": ids[keep], "content": {"text": keep.split("  ")[1]}},
            *({"elementId": ids[t], "delete": True} for t in drop)]})
    rendered = runtime.execute("render_pptd", {"path": "d2"})
    issues = rendered["content_check"]["issues"]
    assert not [i for i in issues if i["code"] in ("rewrite_missing_numbers", "replacement_not_found")], issues


def test_check_pptd_reports_hand_copied_expand_pages_early(tmp_path):
    """v2 free expand: hand-written or copied expand pages are no longer hard-blocked by original_layout provenance."""
    import shutil
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=2))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand", "target_pages": 3, "reason": "2→3"})
    runtime.execute("import_pptx", {"path": "inputs/reference.pptx", "output": "deck"})
    shutil.copy(tmp_path / "deck" / "pages" / "01.page", tmp_path / "deck" / "pages" / "03.page")
    manifest = yaml.safe_load((tmp_path / "deck" / "deck.pptd").read_text(encoding="utf-8"))
    manifest["pages"].append("pages/03.page")
    manifest["totalPages"] = 3
    (tmp_path / "deck" / "deck.pptd").write_text(yaml.safe_dump(manifest, allow_unicode=True), encoding="utf-8")
    result = runtime.execute("check_pptd", {"path": "deck"})
    assert "original_layout" not in result


def test_model_registered_rewrites_follow_their_element(tmp_path):
    """1.7 cafe_shrink: lines the model registered itself went stale each time it condensed the same element
    again (96 stale records over 9 renders), and it restored cut wording to satisfy them. A registered
    replacement that lived in one edited element now follows that element; deleting it still never becomes
    an authorized omission."""
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path)   # registration mechanics below assume the pre-11-07 start
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    body = next(e["elementId"] for e in page["elements"]
                if (e.get("content") or {}).get("text") == "用户复购率达到45%并持续攀升")
    first = "用户复购率达到45%并持续攀升\n目标：全渠道会员一体化运营（统一数据中台）"
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": body, "content": {"text": first}}]})
    out = runtime.execute("record_changes", {"entries": [
        {"source": "第二页的标题", "source_page": 2, "action": "rewrite",
         "replacement": "目标：全渠道会员一体化运营（统一数据中台）", "reason": "过渡标题并入正文"}]})
    assert out["ok"], out
    atom = next(k for k, c in state["content_mapping"]["data"]["changes"].items()
                if c.get("reason") == "过渡标题并入正文")
    second = "用户复购率达到45%并持续攀升\n全渠道会员一体化：统一数据中台"
    patched = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": body, "content": {"text": second}}]})
    assert patched["ok"] and atom in patched["updated_rewrite_atoms"], patched
    change = state["content_mapping"]["data"]["changes"][atom]
    assert change["replacement"] == "全渠道会员一体化：统一数据中台" and change["reason"] == "过渡标题并入正文"
    rendered = runtime.execute("render_pptd", {"path": "d2"})
    assert not any(i.get("code") == "replacement_not_found" for i in rendered["content_check"]["issues"])
    runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": body, "delete": True}]})
    assert atom not in state["content_mapping"]["data"]["changes"]
    rendered = runtime.execute("render_pptd", {"path": "d2"})
    # deleting never becomes an authorized omission: the lines are listed as not carried over
    assert "第二页的标题" in {i["source"] for i in rendered["content_check"]["not_carried_over"]}


def test_shrink_keeps_topics_not_lines_and_has_no_character_limit(tmp_path):
    """11-04 product decision: shrink is judged by topics, readable size and clean layout. A stacked page is not
    blocked for its character count (1.7 cafe_shrink trimmed a few characters per render for ~100 turns), lines
    that are cut are listed in not_carried_over. Since 11-08 a vanished topic is listed too (topics_not_found)."""
    runtime, state = _runtime(tmp_path, _merge_deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink", "target_pages": 1, "reason": "2→1"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    out = runtime.execute("assemble_pages", {"source": "deck", "output": "d2", "plan": [{"base": 1, "absorb": [2]}]})
    _legacy_merge(tmp_path)   # registration mechanics below assume the pre-11-07 start
    assert "page_budgets" not in out
    page = yaml.safe_load((tmp_path / "d2" / "pages" / "01.page").read_text(encoding="utf-8"))
    body = next(e["elementId"] for e in page["elements"] if (e.get("content") or {}).get("text") == "用户复购率达到45%并持续攀升")
    lost = runtime.execute("render_pptd", {"path": "d2"})
    assert [t["source_page"] for t in lost["content_check"]["topics_not_found"]] == [2]
    assert lost["content_check"]["ok"] and "deliver_blocked_by" not in lost
    patched = runtime.execute("patch_pptd", {"path": "d2", "page": 1, "updates": [{"elementId": body, "content": {
        "text": "复购率持续攀升\n整合电商门店与社交平台数据，形成统一中台"}}]})
    assert "page_chars" not in patched
    kept = runtime.execute("render_pptd", {"path": "d2"})
    check = kept["content_check"]
    assert check["ok"] and "deliver_blocked_by" not in kept and not check["topics_not_found"], check
    carried = {i["source"] for i in check["not_carried_over"]}
    assert "实现全渠道会员一体化运营的目标" in carried and "第二页的标题" in carried
    assert any(i.get("numbers") == ["45%"] for i in check["not_carried_over"])     # listed, not blocking


def _pass_all_reviews(state, edited):
    from ppt_agent.presentation import inspect_deck
    report = inspect_deck(edited)
    state["reviews"] = {report["sha256"]: {str(n): {"verdict": "pass"} for n in range(1, report["page_count"] + 1)}}


def test_deliver_refuses_restyle_rebuild_that_drops_original_text(tmp_path):
    """2026-11-26 regression: v2 made preservation advisory-only, so a restyle rebuild could ship a
    brand-new deck that dropped original lines. Delivery must refuse until the loss is fixed."""
    original = _deck(tmp_path / "src.pptx", pages=4)
    runtime, state = _runtime(tmp_path, original)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle",
                                       "approach": "rebuild", "reason": "统一版式"})
    edited = _deck(tmp_path / "edited.pptx", pages=4)
    deck = Presentation(str(edited))
    body = [s for s in deck.slides[1].shapes if s.has_text_frame][1]
    body.text_frame.text = "重建时全新撰写的营销文案"
    deck.save(str(edited))
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    _pass_all_reviews(state, edited)
    result = runtime.execute("deliver", {"pptx": "edited.pptx", "sources": ["deck"], "summary": "s", "limitations": []})
    assert not result["ok"] and "preservation" in result["error"].lower(), result


def test_deliver_refuses_unmapped_free_rebuild(tmp_path):
    """Free-form expand/shrink/rewrite rebuilds without set_content_map had NO content check at all;
    delivery must require registered page destinations so original content is accounted for."""
    original = _deck(tmp_path / "src.pptx", pages=4)
    runtime, state = _runtime(tmp_path, original)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "expand",
                                       "target_pages": 5, "reason": "4→5"})
    edited = _deck(tmp_path / "edited.pptx", pages=5)
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    _pass_all_reviews(state, edited)
    result = runtime.execute("deliver", {"pptx": "edited.pptx", "sources": ["deck"], "summary": "s", "limitations": []})
    assert not result["ok"] and "set_content_map" in result["error"], result


def test_deliver_allows_registered_authorized_local_edit(tmp_path):
    """A user-authorized local change (改第3页标题) is not content loss: restyle can register it with
    record_changes (rewrite + reason), then deliver. Unregistered losses stay blocked."""
    original = _deck(tmp_path / "src.pptx", pages=4)
    runtime, state = _runtime(tmp_path, original)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle",
                                       "reason": "用户只要求改第3页标题"})
    edited = tmp_path / "edited.pptx"
    edited.write_bytes(Path(original).read_bytes())
    deck = Presentation(str(edited))
    title = [s for s in deck.slides[2].shapes if s.has_text_frame][0]
    title.text_frame.text = "社区客群与选址逻辑"
    deck.save(str(edited))
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    out = runtime.execute("record_changes", {"entries": [
        {"source": "第3页标题", "source_page": 3, "action": "rewrite",
         "replacement": "社区客群与选址逻辑", "reason": "用户指定修改第3页标题"}]})
    assert out["ok"], out
    _pass_all_reviews(state, edited)
    result = runtime.execute("deliver", {"pptx": "edited.pptx", "sources": ["deck"], "summary": "s", "limitations": []})
    assert result["ok"], result
    assert result["content_preservation"]["ok"]


def test_deliver_allows_registered_authorized_edit_in_rebuild(tmp_path):
    """The authorization channel also works for restyle rebuilds (allow_additions=True path)."""
    original = _deck(tmp_path / "src.pptx", pages=4)
    runtime, state = _runtime(tmp_path, original)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle",
                                       "approach": "rebuild", "reason": "统一版式并改第3页标题"})
    edited = tmp_path / "edited.pptx"
    edited.write_bytes(Path(original).read_bytes())
    deck = Presentation(str(edited))
    title = [s for s in deck.slides[2].shapes if s.has_text_frame][0]
    title.text_frame.text = "社区客群与选址逻辑"
    deck.save(str(edited))
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    out = runtime.execute("record_changes", {"entries": [
        {"source": "第3页标题", "source_page": 3, "action": "rewrite",
         "replacement": "社区客群与选址逻辑", "reason": "用户指定修改第3页标题"}]})
    assert out["ok"], out
    _pass_all_reviews(state, edited)
    result = runtime.execute("deliver", {"pptx": "edited.pptx", "sources": ["deck"], "summary": "s", "limitations": []})
    assert result["ok"], result


def test_registered_rewrite_with_invisible_replacement_still_refuses(tmp_path):
    """Registrations cannot launder dropped content: if the registered replacement is not actually
    visible on the page, the original line stays missing and delivery is refused."""
    original = _deck(tmp_path / "src.pptx", pages=4)
    runtime, state = _runtime(tmp_path, original)
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle",
                                       "reason": "改第3页标题"})
    edited = tmp_path / "edited.pptx"
    edited.write_bytes(Path(original).read_bytes())
    deck = Presentation(str(edited))
    title = [s for s in deck.slides[2].shapes if s.has_text_frame][0]
    title.text_frame.text = "另一个完全不同的标题"
    deck.save(str(edited))
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    out = runtime.execute("record_changes", {"entries": [
        {"source": "第3页标题", "source_page": 3, "action": "rewrite",
         "replacement": "登记了但页面上并没有的替换文本", "reason": "试图用登记掩盖真实改动"}]})
    assert out["ok"], out
    _pass_all_reviews(state, edited)
    result = runtime.execute("deliver", {"pptx": "edited.pptx", "sources": ["deck"], "summary": "s", "limitations": []})
    assert not result["ok"] and "replacement_not_found" in result["error"], result
