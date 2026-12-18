"""Edit chain must keep source photos (v1.3 edit replay e15: expand 7→12 dropped all 19 photos)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

import yaml
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from ppt_agent.content_map import compare_mapped, inventory
from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.pptd_backend.render import render
from ppt_agent.presentation import inspect_deck


def _deck(tmp_path, with_photo=True, name="src.pptx") -> Any:
    photo = tmp_path / "photo.png"
    if not photo.exists():
        Image.new("RGB", (400, 200), "#336699").save(photo)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(0.5), Inches(6), Inches(1)).text = "标题"
    if with_photo:
        pic = slide.shapes.add_picture(str(photo), Inches(1), Inches(2), Inches(4), Inches(2))
        pic.crop_left, pic.crop_right = 0.2, 0.1
    deck.save(tmp_path / name)
    return tmp_path / name


def test_crop_survives_import_and_render(tmp_path) -> None:
    convert_pptx(_deck(tmp_path), tmp_path / "out")
    page = yaml.safe_load((tmp_path / "out" / "pages" / "01.page").read_text(encoding="utf-8"))
    image = next(e for e in page["elements"] if e["elementType"] == "image")
    assert image["crop"]["left"] == 0.2 and image["crop"]["right"] == 0.1
    render(load_project(tmp_path / "out"), str(tmp_path / "rt.pptx"))
    pic = next(s for s in Presentation(tmp_path / "rt.pptx").slides[0].shapes if s.shape_type == 13)
    assert round(pic.crop_left, 3) == 0.2 and round(pic.crop_right, 3) == 0.1


def test_mapped_edit_requires_source_photos(tmp_path) -> None:
    source = _deck(tmp_path)
    atoms = inventory(inspect_deck(source))["atoms"]
    assert any(a["kind"] == "image" for a in atoms)
    mapping = {"page_map": {"1": [1]}}
    kept = compare_mapped(source, source, "rewrite", 1, mapping)
    assert kept["ok"]
    dropped = compare_mapped(source, _deck(tmp_path, with_photo=False, name="nophoto.pptx"), "rewrite", 1, mapping)
    assert not dropped["ok"] and any(i["code"] == "unaccounted_source_image" for i in dropped["issues"])
    image_id = next(a["id"] for a in atoms if a["kind"] == "image")
    omitted = compare_mapped(source, tmp_path / "nophoto.pptx", "rewrite", 1,
                             {"page_map": {"1": [1]}, "changes": {image_id: {"action": "omit", "reason": "用户要求去图"}}})
    assert omitted["ok"]


def test_edit_schema_and_skill_path_friction_removed() -> None:
    from ppt_agent.skills import SkillRegistry
    from ppt_agent.tools import TOOL_SCHEMAS
    spec = next(t["function"] for t in TOOL_SCHEMAS if t["function"]["name"] == "configure_edit")
    assert "preserve_content" not in spec["parameters"]["properties"] and "policy" in spec["parameters"]["required"]
    assert SkillRegistry().read("ppt-maker", "editing.md")["path"].endswith("references/editing.md")


def test_expansion_photo_check_does_not_depend_on_assembly_metadata(tmp_path) -> None:
    source = _deck(tmp_path)
    expanded = Presentation(source)
    slide = expanded.slides.add_slide(expanded.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = "新增解释"
    added = slide.shapes.add_picture(str(tmp_path / "photo.png"), Inches(1), Inches(2), Inches(4), Inches(2))
    expanded.save(tmp_path / "expanded.pptx")
    mapping = {"page_map": {"1": [1]}}
    bad = compare_mapped(source, tmp_path / "expanded.pptx", "expand", 2, mapping)
    assert not bad["ok"] and any(i["code"] == "extra_source_photo_copies" for i in bad["issues"])
    added._element.getparent().remove(added._element)
    Image.new("RGB", (400, 200), "#997733").save(tmp_path / "new.png")
    slide.shapes.add_picture(str(tmp_path / "new.png"), Inches(1), Inches(2), Inches(4), Inches(2))
    expanded.save(tmp_path / "unique.pptx")
    assert compare_mapped(source, tmp_path / "unique.pptx", "expand", 2, mapping)["ok"]


def test_expansion_retains_preexisting_image_multiplicity(tmp_path) -> None:
    source = _deck(tmp_path)
    deck = Presentation(source)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = "第二页"
    slide.shapes.add_picture(str(tmp_path / "photo.png"), Inches(1), Inches(2), Inches(4), Inches(2))
    deck.save(tmp_path / "repeated.pptx")
    deck.slides.add_slide(deck.slide_layouts[6])
    deck.save(tmp_path / "more.pptx")
    result = compare_mapped(tmp_path / "repeated.pptx", tmp_path / "more.pptx", "expand", 3,
                            {"page_map": {"1": [1], "2": [2]}})
    assert result["ok"]                         # original repetitions are allowed; newly introduced ones are not
