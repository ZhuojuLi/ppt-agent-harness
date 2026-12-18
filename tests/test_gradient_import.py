"""Imported gradient cards retain native geometry and recolorable gradient stops."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.oxml.ns import qn
from pptx.util import Pt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
from ppt_agent.pptd_backend.convert import convert_pptx  # noqa: E402
from ppt_agent.pptd_backend.pptd import load_project  # noqa: E402
from ppt_agent.pptd_backend.render import _fill, _shape, render  # noqa: E402

GRADIENT = '''<a:gradFill xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" rotWithShape="0" flip="xy">
<a:gsLst><a:gs pos="0"><a:srgbClr val="FFF7ED"><a:alpha val="90000"/></a:srgbClr></a:gs>
<a:gs pos="36000"><a:srgbClr val="FFAA66"><a:alpha val="70000"/></a:srgbClr></a:gs>
<a:gs pos="100000"><a:srgbClr val="FF7300"/></a:gs></a:gsLst>
<a:lin ang="5400000" scaled="0"/><a:tileRect l="5000" t="0" r="0" b="0"/></a:gradFill>'''


def _signature(node) -> list[Any]:
    return [(n.tag, dict(n.attrib)) for n in node.iter()]


def _source(tmp_path, path_gradient=False) -> Any:
    deck = Presentation(); deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    slide.background.fill.solid(); slide.background.fill.fore_color.rgb = RGBColor(255, 255, 255)
    card = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Pt(100), Pt(100), Pt(410), Pt(85))
    card.adjustments[0] = .12
    card.fill.gradient()
    gradient = etree.fromstring(GRADIENT.encode())
    if path_gradient:
        gradient.remove(gradient.find(qn("a:lin")))
        path = etree.SubElement(gradient, qn("a:path")); path.set("path", "circle")
        rect = etree.SubElement(path, qn("a:fillToRect")); rect.set("l", "25000"); rect.set("r", "25000")
    card._element.spPr.replace(card._element.spPr.find(qn("a:gradFill")), gradient)
    deck.save(tmp_path / "source.pptx")
    return card, gradient


@pytest.mark.parametrize("path_gradient", [False, True])
def test_gradient_only_shape_roundtrip_retains_all_stops_alpha_angle_and_path(tmp_path, path_gradient) -> None:
    source, gradient = _source(tmp_path, path_gradient)
    result = convert_pptx(tmp_path / "source.pptx", tmp_path / "deck")
    assert not result["drops"]
    project = load_project(tmp_path / "deck")
    card, = project.pages[0][2]["elements"]
    assert card["elementType"] == "shape" and card["shapeName"] == "roundRect"
    assert card["fill"]["stops"] == [
        {"position": 0, "color": "#FFF7ED", "opacity": .9},
        {"position": .36, "color": "#FFAA66", "opacity": .7},
        {"position": 1, "color": "#FF7300", "opacity": 1},
    ]
    render(project, str(tmp_path / "roundtrip.pptx"))
    restored = Presentation(tmp_path / "roundtrip.pptx").slides[0].shapes[0]
    assert _signature(restored._element.spPr.find(qn("a:gradFill"))) == _signature(gradient)
    assert _signature(restored._element.spPr.find(qn("a:prstGeom"))) == _signature(source._element.spPr.find(qn("a:prstGeom")))


def test_canonical_stops_control_imported_gradient_color_position_and_alpha(tmp_path) -> None:
    _source(tmp_path)
    convert_pptx(tmp_path / "source.pptx", tmp_path / "deck")
    card = load_project(tmp_path / "deck").pages[0][2]["elements"][0]
    original_xml = card["fill"]["sourceGradientXml"]
    card["fill"]["stops"][0].update(color="$blue", opacity=.5)
    card["fill"]["stops"][1].update(color="#5588DD", position=.45)
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    _shape(slide, card, SimpleNamespace(manifest={"theme": {"colors": {"blue": "#2255BB"}}}))
    gradient = slide.shapes[0]._element.spPr.find(qn("a:gradFill"))
    stops = gradient.findall(qn("a:gsLst") + "/" + qn("a:gs"))
    assert stops[0].find(qn("a:srgbClr")).get("val") == "2255BB"
    assert stops[0].find(qn("a:srgbClr") + "/" + qn("a:alpha")).get("val") == "50000"
    assert stops[1].get("pos") == "45000"
    assert stops[1].find(qn("a:srgbClr")).get("val") == "5588DD"
    assert gradient.find(qn("a:lin")).get("ang") == "5400000"
    assert card["fill"]["sourceGradientXml"] == original_xml


def test_gradient_without_import_xml_keeps_creation_output_unchanged() -> None:
    deck = Presentation(); slide = deck.slides.add_slide(deck.slide_layouts[6])
    first = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(0), Pt(0), Pt(100), Pt(100))
    second = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(0), Pt(0), Pt(100), Pt(100))
    fill = {"type": "gradient", "stops": [{"color": "#224466", "position": 0}, {"color": "#88AACC", "position": 1}]}
    _fill(first, fill, {})
    second.fill.gradient()
    for native, source in zip(second.fill.gradient_stops, fill["stops"]):
        native.color.rgb = RGBColor.from_string(source["color"].lstrip("#")); native.position = source["position"]
    assert first._element.spPr.xml == second._element.spPr.xml


@pytest.mark.skipif(not (ROOT / "reports/replay-materials/originals/e11.pptx").exists(), reason="Local replay input unavailable")
def test_e11_eight_gradient_cards_retain_native_geometry_and_accept_blue_stops(tmp_path) -> None:
    source_path = ROOT / "reports/replay-materials/originals/e11.pptx"
    original = Presentation(source_path)
    source_cards = [s for s in original.slides[1].shapes if s._element.find('.//' + qn("a:gradFill")) is not None]
    assert len(source_cards) == 8
    convert_pptx(source_path, tmp_path / "deck")
    project = load_project(tmp_path / "deck")
    cards = [e for e in project.pages[1][2]["elements"] if e.get("fill", {}).get("sourceGradientXml")]
    assert len(cards) == 8
    render(project, str(tmp_path / "roundtrip.pptx"), pages=[2], ignore_codes={"hard_text_overflow"}, page_labels_only=True)
    restored_cards = [s for s in Presentation(tmp_path / "roundtrip.pptx").slides[0].shapes if s._element.find('.//' + qn("a:gradFill")) is not None]
    for source, restored in zip(source_cards, restored_cards):
        assert [source.left, source.top, source.width, source.height] == [restored.left, restored.top, restored.width, restored.height]
        assert _signature(source._element.spPr.find(qn("a:prstGeom"))) == _signature(restored._element.spPr.find(qn("a:prstGeom")))
        assert _signature(source._element.spPr.find(qn("a:gradFill"))) == _signature(restored._element.spPr.find(qn("a:gradFill")))
    for card in cards:
        for stop in card["fill"]["stops"]:
            stop["color"] = "#2463EB"
    render(project, str(tmp_path / "blue.pptx"), pages=[2], ignore_codes={"hard_text_overflow"}, page_labels_only=True)
    for shape in Presentation(tmp_path / "blue.pptx").slides[0].shapes:
        gradient = shape._element.find('.//' + qn("a:gradFill"))
        if gradient is None:
            continue
        assert all(s.find(qn("a:srgbClr")).get("val") == "2463EB" for s in gradient.findall(qn("a:gsLst") + "/" + qn("a:gs")))
