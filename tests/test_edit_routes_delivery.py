"""Edit routes delivery, lineage accounting, and stale-check tests."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import yaml
from pptx import Presentation
from pptx.util import Inches, Pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from types import SimpleNamespace

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.tools import ToolRuntime


def _deck(path: Path, pages: int = 4, words: str = "内容", size: int = 14, notes: bool = True) -> Path:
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


def _runtime(tmp_path: Path, original: Path) -> tuple[ToolRuntime, dict]:
    (tmp_path / "inputs").mkdir(exist_ok=True)
    target = tmp_path / "inputs" / "reference.pptx"
    target.write_bytes(Path(original).read_bytes())
    state = {
        "inputs": ["inputs/reference.pptx"],
        "reviews": {},
        "renders": {},
        "seen_images": {},
        "queued_images": [],
        "loaded_skills": [],
    }
    from ppt_agent.skills import SkillRegistry

    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None, vision=True), state, SkillRegistry(), None), state


def _legacy_merge(tmp_path, project="d2", source="deck") -> None:
    """Merged pages as assembled before 11-07: the base page unchanged (absorbed content not placed).
    Tests of text registration (rewording into base elements) start from that state."""
    import copy
    import re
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

def _merge_deck(path) -> Any:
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


def test_in_place_rewrites_register_themselves(tmp_path) -> None:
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


def test_wildcard_omit_covers_only_labels_and_images_and_output_page_issues_are_labelled(tmp_path) -> None:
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


def test_content_check_of_a_stale_pptx_asks_for_a_render(tmp_path) -> None:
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


def test_lineage_attributes_heavy_condensation_and_explicit_from(tmp_path) -> None:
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


def test_stale_detection_covers_manifest_and_media_changes(tmp_path) -> None:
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


def test_number_normalisation_and_acceptance_signal(tmp_path) -> None:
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


def test_edit_check_issues_name_the_page_file(tmp_path) -> None:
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


def test_focused_check_stays_valid_when_other_pages_changed(tmp_path) -> None:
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


def test_restyle_text_check_names_missing_lines(tmp_path) -> None:
    from ppt_agent.presentation import compare_content
    def deck(path, lines) -> Any:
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


def test_split_page_renumbering_and_retitled_ordinals_are_not_lost_numbers(tmp_path) -> None:
    """opt25 cafe: after a split, the old page number '03' was auto-registered as a rewrite to '05' and the
    section heading '01  客群…' retitled to '客群…' — both reported as lost numbers (13 false issues)."""
    from ppt_agent.content_map import data_numbers
    assert data_numbers("01  客群与消费场景") == [] and data_numbers("3. 渠道下沉，增长15%") == ["15%"]
    assert data_numbers("2026年营收80亿元") == ["2026", "80"]
    def deck(path) -> Any:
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


def test_check_pptd_reports_hand_copied_expand_pages_early(tmp_path) -> None:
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


def test_model_registered_rewrites_follow_their_element(tmp_path) -> None:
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


def test_shrink_keeps_topics_not_lines_and_has_no_character_limit(tmp_path) -> None:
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


def _pass_all_reviews(state, edited) -> None:
    from ppt_agent.presentation import inspect_deck
    report = inspect_deck(edited)
    state["reviews"] = {report["sha256"]: {str(n): {"verdict": "pass"} for n in range(1, report["page_count"] + 1)}}


def test_deliver_refuses_restyle_rebuild_that_drops_original_text(tmp_path) -> None:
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


def test_deliver_refuses_unmapped_free_rebuild(tmp_path) -> None:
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


def test_deliver_allows_registered_authorized_local_edit(tmp_path) -> None:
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


def test_deliver_allows_registered_authorized_edit_in_rebuild(tmp_path) -> None:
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


def test_registered_rewrite_with_invisible_replacement_still_refuses(tmp_path) -> None:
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
