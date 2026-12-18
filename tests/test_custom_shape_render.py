"""Imported freeform icons retain their editable paths instead of becoming rectangles."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from pptx import Presentation
from pptx.oxml.ns import qn

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from ppt_agent.pptd_backend.render import _shape

GEOMETRY = '''<a:custGeom xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
<a:avLst/><a:gdLst/><a:ahLst/><a:cxnLst/><a:rect l="0" t="0" r="r" b="b"/>
<a:pathLst><a:path w="100" h="100"><a:moveTo><a:pt x="0" y="50"/></a:moveTo>
<a:cubicBezTo><a:pt x="20" y="70"/><a:pt x="30" y="100"/><a:pt x="40" y="100"/></a:cubicBezTo>
<a:lnTo><a:pt x="100" y="0"/></a:lnTo><a:close/></a:path></a:pathLst></a:custGeom>'''


def test_custom_geometry_renders_as_editable_freeform_with_style_and_transform(tmp_path) -> None:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    element = {"bounds": [10, 20, 30, 40], "shapeName": "rect", "customGeometry": GEOMETRY,
               "flipH": True, "rotation": 15, "fill": {"color": "#228844"},
               "border": {"color": "#114422", "width": 1}, "endArrow": "stealth"}
    _shape(slide, element, SimpleNamespace(manifest={}))
    deck.save(tmp_path / "out.pptx")
    shape = Presentation(tmp_path / "out.pptx").slides[0].shapes[0]
    sppr = shape._element.spPr
    assert sppr.find(qn("a:prstGeom")) is None
    assert sppr.find(qn("a:custGeom")).find(".//" + qn("a:cubicBezTo")) is not None
    assert shape.left.pt == 10 and shape.width.pt == 30 and shape.rotation == 15
    assert sppr.xfrm.get("flipH") == "1"
    assert str(shape.fill.fore_color.rgb) == "228844"
    assert sppr.ln.find(qn("a:tailEnd")).get("type") == "stealth"


def test_invalid_custom_geometry_is_rejected() -> None:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    with pytest.raises(ValueError, match="a:custGeom"):
        _shape(slide, {"bounds": [0, 0, 10, 10], "customGeometry": "<unrelated/>"}, SimpleNamespace(manifest={}))
