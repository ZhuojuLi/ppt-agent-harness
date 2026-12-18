"""Picture/inherited backgrounds must survive import (v1.1 feedback: 换风格/扩页后丢失背景)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

import yaml
from PIL import Image
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.pptd_backend.render import render


def _picture_bg(owner, picture) -> None:
    _, rid = owner.part.get_or_add_image_part(str(picture))
    bg, bgpr, fill, blip = (OxmlElement(t) for t in ("p:bg", "p:bgPr", "a:blipFill", "a:blip"))
    blip.set(qn("r:embed"), rid)
    stretch = OxmlElement("a:stretch"); stretch.append(OxmlElement("a:fillRect"))
    fill.append(blip); fill.append(stretch); bgpr.append(fill); bgpr.append(OxmlElement("a:effectLst"))
    bg.append(bgpr)
    owner._element.find(qn("p:cSld")).insert(0, bg)


def _master_band(deck) -> None:
    """python-pptx cannot add shapes to a master; draw on a scratch slide and move the XML."""
    scratch = deck.slides.add_slide(deck.slide_layouts[6])
    band = scratch.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, deck.slide_width, Inches(0.4))
    band.fill.solid(); band.fill.fore_color.rgb = RGBColor(0x11, 0x22, 0x33)
    deck.slide_master.shapes._spTree.append(band._element)
    ids = deck.slides._sldIdLst
    rid = ids[-1].rId
    deck.part.drop_rel(rid); ids.remove(ids[-1])


def _page(out, n=1) -> Any:
    return yaml.safe_load((out / "pages" / f"{n:02d}.page").read_text(encoding="utf-8"))


def test_slide_picture_background_is_exported(tmp_path) -> None:
    picture = tmp_path / "bg.png"; Image.new("RGB", (160, 90), "#123456").save(picture)
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    _picture_bg(slide, picture)
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = "标题"
    deck.save(tmp_path / "src.pptx")
    convert_pptx(tmp_path / "src.pptx", tmp_path / "out")
    background = _page(tmp_path / "out")["background"]
    assert background["type"] == "image"
    assert (tmp_path / "out" / background["src"]).read_bytes() == picture.read_bytes()
    # And it renders back as a full-slide picture.
    result = render(load_project(tmp_path / "out"), str(tmp_path / "rt.pptx"))
    assert result["ok"]
    shapes = Presentation(tmp_path / "rt.pptx").slides[0].shapes
    assert shapes[0].shape_type == 13 and shapes[0].width == Presentation(tmp_path / "rt.pptx").slide_width


def test_layout_background_and_master_decoration_are_inherited(tmp_path) -> None:
    picture = tmp_path / "bg.png"; Image.new("RGB", (160, 90), "#AA3300").save(picture)
    deck = Presentation()
    layout = deck.slide_layouts[6]
    _picture_bg(layout, picture)
    _master_band(deck)
    deck.slides.add_slide(layout).shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = "正文"
    deck.save(tmp_path / "src.pptx")
    convert_pptx(tmp_path / "src.pptx", tmp_path / "out")
    page = _page(tmp_path / "out")
    assert page["background"]["type"] == "image"
    ids = [e["elementId"] for e in page["elements"]]
    assert any(i.startswith("m") for i in ids), ids          # master band kept
    assert ids.index(next(i for i in ids if i.startswith("m"))) < ids.index(next(i for i in ids if i.startswith("e")))


def test_hidden_master_shapes_are_not_inherited(tmp_path) -> None:
    deck = Presentation()
    _master_band(deck)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide._element.set("showMasterSp", "0")
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text = "正文"
    deck.save(tmp_path / "src.pptx")
    convert_pptx(tmp_path / "src.pptx", tmp_path / "out")
    assert not [e for e in _page(tmp_path / "out")["elements"] if e["elementId"].startswith("m")]
