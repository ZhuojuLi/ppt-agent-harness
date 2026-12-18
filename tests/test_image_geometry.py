"""Imported rounded photographs retain their mask, adjustment, crop and transform."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lxml import etree
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.pptd_backend.render import _image, render


def _source(tmp_path) -> Any:
    photo = tmp_path / "photo.png"; Image.new("RGB", (400, 240), "#325C90").save(photo)
    deck = Presentation(); deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.background.fill.solid(); slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)
    picture = slide.shapes.add_picture(str(photo), Pt(100), Pt(110), Pt(300), Pt(180))
    geometry = picture._element.spPr.find(qn("a:prstGeom")); geometry.set("prst", "roundRect")
    guide = OxmlElement("a:gd"); guide.set("name", "adj"); guide.set("fmla", "val 6185")
    geometry.find(qn("a:avLst")).append(guide)
    picture.crop_left, picture.crop_right, picture.crop_top = .2, .1, .05
    picture._element.spPr.xfrm.set("flipH", "1")
    picture.rotation = 15
    deck.save(tmp_path / "source.pptx")
    return photo, picture


def test_roundtrip_rounded_photo_preserves_native_mask_crop_flip_and_blob(tmp_path) -> None:
    _, original = _source(tmp_path)
    result = convert_pptx(tmp_path / "source.pptx", tmp_path / "deck")
    assert not result["drops"]
    project = load_project(tmp_path / "deck")
    element = next(e for e in project.pages[0][2]["elements"] if e["elementType"] == "image")
    assert element["flipH"] is True and element["rotation"] == 15
    geometry = etree.fromstring(element["sourceImageGeometry"].encode())
    assert geometry.get("prst") == "roundRect"
    assert geometry.find(qn("a:avLst") + "/" + qn("a:gd")).get("fmla") == "val 6185"
    render(project, str(tmp_path / "roundtrip.pptx"))
    restored = next(s for s in Presentation(tmp_path / "roundtrip.pptx").slides[0].shapes if hasattr(s, "image"))
    assert restored.image.blob == original.image.blob
    assert [restored.left, restored.top, restored.width, restored.height] == [original.left, original.top, original.width, original.height]
    assert [getattr(restored, "crop_" + side) for side in ("left", "right", "top", "bottom")] == [getattr(original, "crop_" + side) for side in ("left", "right", "top", "bottom")]
    assert restored.rotation == original.rotation
    assert restored._element.spPr.xfrm.get("flipH") == "1"
    assert [(n.tag, dict(n.attrib)) for n in restored._element.spPr.find(qn("a:prstGeom")).iter()] == [(n.tag, dict(n.attrib)) for n in original._element.spPr.find(qn("a:prstGeom")).iter()]


@pytest.mark.parametrize("mode", ["fill", "contain", "cover", "crop"])
def test_default_image_output_is_unchanged_and_geometry_applies_to_every_fit_path(tmp_path, mode) -> None:
    photo = tmp_path / "photo.png"; Image.new("RGB", (400, 240), "#325C90").save(photo)
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    element = {"src": "photo.png", "bounds": [100, 110, 300, 150], "fit": {"mode": mode}}
    if mode == "crop":
        element["crop"] = {"left": .2, "right": .1}
    project = SimpleNamespace(root=tmp_path)
    regular, = _image(slide, element, project)
    expected_deck = Presentation(); expected_slide = expected_deck.slides.add_slide(expected_deck.slide_layouts[6])
    if mode == "contain":
        expected = expected_slide.shapes.add_picture(str(photo), Pt(125), Pt(110), Pt(250), Pt(150))
    else:
        expected = expected_slide.shapes.add_picture(str(photo), Pt(100), Pt(110), Pt(300), Pt(150))
        if mode == "crop":
            expected.crop_left, expected.crop_right = .2, .1
        elif mode == "cover":
            expected.crop_top = expected.crop_bottom = (1 - (400 / 240) / 2) / 2
    assert regular._element.xml == expected._element.xml
    assert regular._element.spPr.find(qn("a:prstGeom")).get("prst") == "rect"
    assert "sourceImageGeometry" not in element
    before = regular._element.spPr.xml
    geometry = '<a:prstGeom xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" prst="roundRect"><a:avLst/></a:prstGeom>'
    rounded, = _image(slide, {**element, "sourceImageGeometry": geometry}, project)
    assert rounded._element.spPr.find(qn("a:prstGeom")).get("prst") == "roundRect"
    assert regular._element.spPr.xml == before
    assert [rounded.left, rounded.top, rounded.width, rounded.height] == [regular.left, regular.top, regular.width, regular.height]
    assert [getattr(rounded, "crop_" + side) for side in ("left", "right", "top", "bottom")] == [getattr(regular, "crop_" + side) for side in ("left", "right", "top", "bottom")]


def test_default_rect_import_does_not_add_source_geometry(tmp_path) -> None:
    photo = tmp_path / "photo.png"; Image.new("RGB", (400, 240), "#325C90").save(photo)
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.shapes.add_picture(str(photo), Pt(100), Pt(110), Pt(300), Pt(180))
    deck.save(tmp_path / "source.pptx")
    convert_pptx(tmp_path / "source.pptx", tmp_path / "deck")
    image = next(e for e in load_project(tmp_path / "deck").pages[0][2]["elements"] if e["elementType"] == "image")
    assert "sourceImageGeometry" not in image


@pytest.mark.parametrize("geometry", ["<unrelated/>",
    '<a:prstGeom xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:embed="rId1"/>',
    '<!DOCTYPE x [<!ENTITY leak SYSTEM "file:///etc/passwd">]><a:prstGeom xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">&leak;</a:prstGeom>'])
def test_external_image_geometry_is_rejected_without_resolving_entities(tmp_path, geometry) -> None:
    photo = tmp_path / "photo.png"; Image.new("RGB", (4, 4), "#325C90").save(photo)
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    with pytest.raises(ValueError, match="sourceImageGeometry"):
        _image(slide, {"src": "photo.png", "bounds": [0, 0, 20, 20], "sourceImageGeometry": geometry},
               SimpleNamespace(root=tmp_path))
