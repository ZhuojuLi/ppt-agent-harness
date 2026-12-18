"""A nearby card does not own an independent text frame that merely grazes its edge."""
import sys
from pathlib import Path
from typing import Any

import pytest
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Pt
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.render_checks import text_container_issues


def _case(tmp_path, *, caption="11 / 12", card_bottom=510, frame_top=506,
          frame_height=16, glyph_top=513) -> Any:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    card = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Pt(700), Pt(470), Pt(200), Pt(card_bottom - 470))
    card.name = "PPTD:outcome-card:0"
    card.fill.solid()
    card.fill.fore_color.rgb = RGBColor(0xCC, 0x66, 0x22)
    box = slide.shapes.add_textbox(Pt(744), Pt(frame_top), Pt(156), Pt(frame_height))
    box.name = "PPTD:separate-text:0"
    box.text = caption
    box.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    box.text_frame.paragraphs[0].runs[0].font.size = Pt(10)
    path = tmp_path / "fixture.pptx"
    deck.save(path)
    pdf = tmp_path / "fixture.pdf"
    out = canvas.Canvas(str(pdf), pagesize=(960, 540))
    out.setFont("Helvetica", 10)
    out.drawString(770, 540 - glyph_top - 7, caption)
    out.save()
    return path, pdf


@pytest.mark.parametrize("caption", ["11 / 12", "Separate caption"])
def test_independent_frame_grazing_card_edge_is_not_its_overflow(tmp_path, caption) -> None:
    # opt31: the frame starts 4pt above the card bottom; its actual glyphs are below the card.
    # This is an ownership error for ordinary captions too, not a page-number exemption.
    assert text_container_issues(*_case(tmp_path, caption=caption), frame_ownership=True) == []


def test_default_creation_feedback_is_unchanged(tmp_path) -> None:
    issues = text_container_issues(*_case(tmp_path))
    assert [(i["container"], i["text_element"], i["severity"]) for i in issues] == [
        ("outcome-card", "separate-text", "block")]


def test_first_line_of_text_intended_for_card_still_blocks_when_it_spills(tmp_path) -> None:
    # Unlike the independent frame above, the start of this text frame is well inside its card.
    issues = text_container_issues(*_case(tmp_path, frame_top=482, frame_height=44), frame_ownership=True)
    assert [(i["container"], i["text_element"], i["severity"]) for i in issues] == [
        ("outcome-card", "separate-text", "block")]


def test_rendered_text_really_crossing_card_edge_still_blocks(tmp_path) -> None:
    # The glyphs themselves start on the card and extend below it.
    issues = text_container_issues(*_case(tmp_path, frame_top=496, frame_height=26, glyph_top=506), frame_ownership=True)
    assert [(i["container"], i["severity"]) for i in issues] == [("outcome-card", "block")]
