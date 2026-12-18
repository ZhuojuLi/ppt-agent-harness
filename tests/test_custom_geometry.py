"""Custom open paths stay lines; filled native geometry retains its editable paths."""
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.pptd_backend.render import render


def _point(command, points) -> Any:
    node = OxmlElement(f"a:{command}")
    for x, y in points:
        point = OxmlElement("a:pt")
        point.set("x", str(x)); point.set("y", str(y))
        node.append(point)
    return node


def _custom_shape(slide, commands, *, filled=False, rotation=0, flip_h=False, flip_v=False) -> Any:
    shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(100), Pt(100), Pt(200), Pt(100))
    shape.fill.solid() if filled else shape.fill.background()
    if filled:
        shape.fill.fore_color.rgb = RGBColor(0x12, 0x67, 0xAB)
    shape.line.color.rgb = RGBColor(0x24, 0x68, 0xAC)
    shape.line.width = Pt(1.3)
    sppr = shape._element.spPr
    sppr.remove(sppr.find(qn("a:prstGeom")))
    geometry = OxmlElement("a:custGeom")
    for name in ("avLst", "gdLst", "ahLst", "cxnLst"):
        geometry.append(OxmlElement(f"a:{name}"))
    rect = OxmlElement("a:rect")
    for attr, value in (("l", "l"), ("t", "t"), ("r", "r"), ("b", "b")):
        rect.set(attr, value)
    geometry.append(rect)
    paths = OxmlElement("a:pathLst")
    path = OxmlElement("a:path"); path.set("w", "100"); path.set("h", "50")
    for command, points in commands:
        path.append(_point(command, points))
    paths.append(path); geometry.append(paths); sppr.insert(1, geometry)
    shape.rotation = rotation
    xfrm = sppr.find(qn("a:xfrm"))
    if flip_h:
        xfrm.set("flipH", "1")
    if flip_v:
        xfrm.set("flipV", "1")
    return shape


def _deck() -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.background.fill.solid(); slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)
    return deck, slide


def _import(deck, tmp_path) -> Any:
    source = tmp_path / "source.pptx"
    deck.save(source)
    result = convert_pptx(source, tmp_path / "deck")
    page = yaml.safe_load((tmp_path / "deck" / "pages" / "01.page").read_text(encoding="utf-8"))
    return result, page


def _arrow(shape, tag, kind) -> None:
    node = OxmlElement(f"a:{tag}"); node.set("type", kind)
    shape._element.spPr.get_or_add_ln().append(node)


def _absolute_points(element) -> list[Any]:
    x, y, w, h = element["bounds"]
    vw, vh = element["viewBox"]
    return [(x + float(p.split(",")[0]) / vw * w, y + float(p.split(",")[1]) / vh * h)
            for p in element["points"].split()]


def test_unfilled_custom_polyline_keeps_turns_arrows_dash_and_endpoints(tmp_path) -> None:
    deck, slide = _deck()
    shape = _custom_shape(slide, [("moveTo", [(0, 0)]), ("lnTo", [(100, 0)]), ("lnTo", [(100, 50)])])
    _arrow(shape, "headEnd", "diamond"); _arrow(shape, "tailEnd", "arrow")
    dash = OxmlElement("a:prstDash"); dash.set("val", "dash")
    shape._element.spPr.get_or_add_ln().append(dash)
    result, page = _import(deck, tmp_path)
    assert result["drops"] == []
    line, = page["elements"]
    assert line["elementType"] == "line" and line["points"] == "0,0 1,0 1,1"
    assert line["startArrow"] == "diamond" and line["endArrow"] == "arrow"
    assert line["border"]["style"] == "dash" and line["border"]["width"] == 1.3
    output = tmp_path / "roundtrip.pptx"
    assert render(load_project(tmp_path / "deck"), str(output))["ok"]
    shapes = list(Presentation(output).slides[0].shapes)
    assert len(shapes) == 2
    assert shapes[0]._element.find(".//" + qn("a:headEnd")).get("type") == "diamond"
    assert shapes[1]._element.find(".//" + qn("a:tailEnd")).get("type") == "arrow"
    assert (shapes[0].begin_x, shapes[0].begin_y) == (Pt(100), Pt(100))
    assert (shapes[1].end_x, shapes[1].end_y) == (Pt(300), Pt(200))


@pytest.mark.parametrize(("rotation", "flip_h", "flip_v", "expected"), [
    (0, True, False, [(300, 100), (100, 100), (100, 200)]),
    (0, False, True, [(100, 200), (300, 200), (300, 100)]),
    (90, True, False, [(250, 250), (250, 50), (150, 50)]),
])
def test_custom_line_bakes_whole_path_transform_without_breaking_elbows(tmp_path, rotation, flip_h, flip_v, expected) -> None:
    deck, slide = _deck()
    shape = _custom_shape(slide, [("moveTo", [(0, 0)]), ("lnTo", [(100, 0)]), ("lnTo", [(100, 50)])],
                          rotation=rotation, flip_h=flip_h, flip_v=flip_v)
    _arrow(shape, "tailEnd", "triangle")
    result, page = _import(deck, tmp_path)
    assert result["drops"] == []
    line, = page["elements"]
    assert "rotation" not in line
    for actual, target in zip(_absolute_points(line), expected):
        assert actual == pytest.approx(target, abs=.001)
    output = tmp_path / "roundtrip.pptx"
    assert render(load_project(tmp_path / "deck"), str(output))["ok"]
    connectors = list(Presentation(output).slides[0].shapes)
    assert (connectors[0].end_x, connectors[0].end_y) == (connectors[1].begin_x, connectors[1].begin_y)
    for connector, start, end in zip(connectors, expected, expected[1:]):
        assert (connector.begin_x / 12700, connector.begin_y / 12700) == pytest.approx(start, abs=.001)
        assert (connector.end_x / 12700, connector.end_y / 12700) == pytest.approx(end, abs=.001)


def test_filled_cubic_geometry_preserves_native_xml_and_transforms(tmp_path) -> None:
    deck, slide = _deck()
    shape = _custom_shape(slide, [("moveTo", [(0, 25)]),
        ("cubicBezTo", [(20, 0), (80, 0), (100, 25)]), ("lnTo", [(60, 50)]), ("close", [])],
        filled=True, rotation=30, flip_h=True, flip_v=True)
    geometry = shape._element.find(".//" + qn("a:custGeom"))
    original_path = [(node.tag, dict(node.attrib)) for node in geometry.find(qn("a:pathLst")).iter()]
    result, page = _import(deck, tmp_path)
    assert result["drops"] == []
    element, = page["elements"]
    assert element["elementType"] == "shape" and isinstance(element["customGeometry"], str)
    assert element["fill"]["color"] == "#1267AB"
    assert element["rotation"] == 30 and element["flipH"] and element["flipV"]
    parsed = etree.fromstring(element["customGeometry"].encode())
    assert parsed.tag == qn("a:custGeom") and parsed.find(".//" + qn("a:cubicBezTo")) is not None
    assert [(node.tag, dict(node.attrib)) for node in parsed.find(qn("a:pathLst")).iter()] == original_path
    assert len(parsed.findall(".//" + qn("a:pt"))) == 5
    output = tmp_path / "roundtrip.pptx"
    assert render(load_project(tmp_path / "deck"), str(output))["ok"]
    restored = Presentation(output).slides[0].shapes[0]
    assert restored._element.find(".//" + qn("a:custGeom")) is not None
    assert restored._element.find(".//" + qn("a:prstGeom")) is None
    assert str(restored.fill.fore_color.rgb) == "1267AB"
    assert restored.rotation == 30
    assert restored._element.spPr.xfrm.get("flipH") == "1"
    assert restored._element.spPr.xfrm.get("flipV") == "1"


def test_external_custom_geometry_is_reported_without_fake_rectangle(tmp_path) -> None:
    deck, slide = _deck()
    shape = _custom_shape(slide, [("moveTo", [(0, 0)]), ("lnTo", [(100, 50)])], filled=True)
    geometry = shape._element.find(".//" + qn("a:custGeom"))
    geometry.set(qn("r:embed"), "rId999")
    result, page = _import(deck, tmp_path)
    assert len(result["drops"]) == 1 and "自定义几何" in result["drops"][0]["reason"]
    assert page["elements"] == []
