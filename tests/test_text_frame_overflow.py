"""Rendered frame overflow gate: only overlap with another text frame blocks."""
import sys
from pathlib import Path

import pytest
from pptx import Presentation
from pptx.enum.text import MSO_AUTO_SIZE
from pptx.util import Pt
from reportlab.pdfgen import canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.render_checks import _frame_line_parts, _frame_owner_for_line, text_frame_issues


def _pptx(path: Path, *, second: bool = True, chart: bool = False) -> Path:
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * 12700, 540 * 12700
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    first = slide.shapes.add_textbox(100 * 12700, 100 * 12700, 240 * 12700, 20 * 12700)
    first.name = "PPTD:tag:0"
    first.text = "Added label"
    first.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    first.text_frame.paragraphs[0].runs[0].font.size = Pt(16)
    if second:
        other = slide.shapes.add_textbox(100 * 12700, 120 * 12700, 500 * 12700, 24 * 12700)
        other.name = "PPTD:body:0"
        other.text = "Body below"
        other.text_frame.auto_size = MSO_AUTO_SIZE.NONE
        other.text_frame.paragraphs[0].runs[0].font.size = Pt(16)
    if chart:
        from pptx.chart.data import CategoryChartData
        data = CategoryChartData(); data.categories = ["Added label"]; data.add_series("S", [1])
        slide.shapes.add_chart(51, 100 * 12700, 200 * 12700, 240 * 12700, 120 * 12700, data)
    deck.save(path)
    return path


def _pdf(path: Path, *, overflow: bool = True, duplicate: bool = False) -> Path:
    out = path.with_suffix(".pdf")
    c = canvas.Canvas(str(out), pagesize=(960, 540))
    c.setFont("Helvetica", 16)
    # reportlab's y origin is bottom-left; pdftotext reports top-origin boxes.
    c.drawString(100, 540 - 100 - 12, "Added label")
    if overflow:
        # The glyph box extends below the 20pt frame and into the next frame.
        c.drawString(100, 540 - 132 - 12, "Added label")
    c.drawString(100, 540 - 120 - 12, "Body below")
    if duplicate:
        c.drawString(700, 540 - 100 - 12, "Added label")
    c.save()
    return out


def test_intruding_overflow_is_blocking_and_located(tmp_path) -> None:
    issues = text_frame_issues(_pptx(tmp_path / "bad.pptx"), _pdf(tmp_path / "bad"))
    blocking = [i for i in issues if i["severity"] == "block"]
    assert blocking
    assert blocking[0]["page"] == 1
    assert blocking[0]["text_element"] == "tag"
    assert blocking[0]["intruding_text_elements"] == ["body"]
    assert blocking[0]["overflow_pt"] > 0
    assert "do not shrink" in blocking[0]["hint"]


def test_isolated_overflow_is_warning(tmp_path) -> None:
    issues = text_frame_issues(_pptx(tmp_path / "isolated.pptx", second=False), _pdf(tmp_path / "isolated"))
    assert issues and all(i["severity"] == "warn" for i in issues)


def test_duplicate_text_uses_nearest_owner_and_does_not_create_remote_match(tmp_path) -> None:
    path = _pptx(tmp_path / "dup.pptx")
    deck = Presentation(path)
    far = deck.slides[0].shapes.add_textbox(Pt(700), Pt(100), Pt(200), Pt(30))
    far.name = "PPTD:duplicate:0"; far.text = "Added label"
    far.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    deck.save(path)
    issues = text_frame_issues(path, _pdf(tmp_path / "dup", duplicate=True))
    assert issues
    assert all(i["text_element"] == "tag" for i in issues)
    assert len(issues) == 1


def test_chart_text_is_not_a_text_frame_owner(tmp_path) -> None:
    # The chart label text has no matching text frame; it must not be reported
    # as an overflow of the nearby tag frame.
    pptx = _pptx(tmp_path / "chart.pptx", second=False, chart=True)
    pdf = _pdf(tmp_path / "chart", overflow=False)
    assert not text_frame_issues(pptx, pdf)


def test_auto_grow_is_exempt_but_no_autofit_is_checked(tmp_path) -> None:
    path = _pptx(tmp_path / "autosize.pptx")
    deck = Presentation(path)
    deck.slides[0].shapes[0].text_frame.auto_size = MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT
    deck.save(path)
    assert not text_frame_issues(path, _pdf(tmp_path / "autosize"))


def test_baseline_can_exclude_existing_issue(tmp_path) -> None:
    pptx = _pptx(tmp_path / "source.pptx")
    pdf = _pdf(tmp_path / "source")
    current = text_frame_issues(pptx, pdf)
    assert current
    assert text_frame_issues(pptx, pdf, baseline=current) == []


def test_isolated_source_warning_does_not_excuse_new_intrusion(tmp_path) -> None:
    pptx = _pptx(tmp_path / "changed.pptx")
    pdf = _pdf(tmp_path / "changed")
    current = text_frame_issues(pptx, pdf)
    baseline = [{**issue, "severity": "warn", "intruding_text_elements": []} for issue in current]
    assert any(i["severity"] == "block" for i in text_frame_issues(pptx, pdf, baseline=baseline))


@pytest.mark.parametrize(("word", "remote_text"), [("3", "32"), ("110", "110"), ("35", "35%")])
@pytest.mark.parametrize("auto_first", [False, True])
def test_autogrow_owns_its_numbers_before_exemption_in_either_shape_order(tmp_path, word, remote_text, auto_first) -> None:
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    def add(name, text, y, height, auto) -> None:
        shape = slide.shapes.add_textbox(Pt(100), Pt(y), Pt(400), Pt(height))
        shape.name = f"PPTD:{name}:0"; shape.text = text
        shape.text_frame.auto_size = auto
    order = [True, False] if auto_first else [False, True]
    for auto in order:
        if auto:
            add("actual-autogrow", f"Target {word} shown here", 230, 70, MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT)
        else:
            add("remote-kpi", remote_text, 100, 94, MSO_AUTO_SIZE.NONE)
    # The genuine auto-growing frame overlaps another intended text region, as in cafe's new
    # daypart note. It must not become a blocker attached to the distant matching KPI.
    add("adjacent-note", "Other text", 230, 30, MSO_AUTO_SIZE.NONE)
    pptx = tmp_path / "numbers.pptx"; deck.save(pptx)
    pdf = tmp_path / "numbers.pdf"
    out = canvas.Canvas(str(pdf), pagesize=(960, 540)); out.setFont("Helvetica", 16)
    out.drawString(110, 540 - 235 - 12, word); out.save()
    assert text_frame_issues(pptx, pdf) == []


def test_mixed_pdf_line_assigns_autogrow_words_locally_before_fixed_frame_part() -> None:
    frames = [
        {"id": "remote-kpi", "text": "32 110 35%", "box": (100, 100, 400, 194), "auto_size": False},
        {"id": "auto-note", "text": "3 110 35", "box": (100, 230, 280, 280), "auto_size": True},
        {"id": "fixed-note", "text": "Body", "box": (300, 230, 500, 280), "auto_size": False},
    ]
    line = {"text": "3 110 35 Body", "box": (110, 235, 340, 250), "words": [
        {"text": "3", "box": (110, 235, 120, 250)},
        {"text": "110", "box": (130, 235, 155, 250)},
        {"text": "35", "box": (165, 235, 185, 250)},
        {"text": "Body", "box": (300, 235, 340, 250)},
    ]}
    assert [(part["text"], owner["id"]) for part, owner in _frame_line_parts(line, frames)] == [
        ("311035", "auto-note"), ("Body", "fixed-note")]


def test_actual_cafe_short_words_remain_owned_by_autogrow_frame_geometry() -> None:
    # Final failed cafe PPTX geometry: e13's valid 3/110/35 words were previously assigned to
    # e8/e9/e10 because e13 was removed before choosing an owner.
    frames = [
        {"id": "e8", "text": "32 元\n测算客单价", "box": (558, 238, 858, 332), "auto_size": False},
        {"id": "e9", "text": "110 单", "box": (558, 342, 888, 400), "auto_size": False},
        {"id": "e10", "text": "测算口径 35% 110 单 第3个月", "box": (56, 500, 856, 520), "auto_size": False},
        {"id": "e13", "text": "时段目标（第3个月测试假设，合计110单）\n07:30–10:30 35单", "box": (520, 420, 912, 488), "auto_size": True},
    ]
    for text, box in [("3", (603, 420, 612, 436)), ("110", (748, 420, 768, 436)),
                      ("35", (604, 442, 620, 457))]:
        assert _frame_owner_for_line({"text": text, "box": box}, frames)["id"] == "e13"


def _table_spill_case(tmp_path: Path, *, spill: bool) -> tuple[Path, Path]:
    """opt27 cafe_b p5: a fixed-height table whose last row renders below its bounds, a KPI line under it and a
    formula line that shares the unit word with the table cells."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * 12700, 540 * 12700
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    rows = [("Rent", "2.2 wan"), ("Staff", "3.4 wan"), ("Power", "0.5 wan"), ("Other", "0.5 wan")]
    table = slide.shapes.add_table(4, 2, 562 * 12700, 166 * 12700, 394 * 12700, 104 * 12700)
    table.name = "PPTD:e24b:0"
    for r, (label, value) in enumerate(rows):
        table.table.cell(r, 0).text, table.table.cell(r, 1).text = label, value
    for eid, y, h, text in (("e27", 280, 24, "approx 106 per day"), ("e28", 306, 18, "6.6 wan / 32 / 65% / 30")):
        box = slide.shapes.add_textbox(562 * 12700, y * 12700, 394 * 12700, h * 12700)
        box.name = f"PPTD:{eid}:0"
        box.text = text
        box.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    pptx = deck.save(tmp_path / "spill.pptx") or tmp_path / "spill.pptx"
    out = tmp_path / "spill.pdf"
    c = canvas.Canvas(str(out), pagesize=(960, 540))
    c.setFont("Helvetica", 14)
    tops = [180, 205, 230, 272 if spill else 252]
    for (label, value), top in zip(rows, tops):
        c.drawString(570, 540 - top - 11, label)
        c.drawString(800, 540 - top - 11, value)
    c.drawString(570, 540 - 284 - 11, "approx 106 per day")
    c.drawString(570, 540 - 308 - 11, "6.6 wan / 32 / 65% / 30")
    c.save()
    return pptx, out


def test_table_row_growth_is_blamed_on_the_table_not_a_frame_sharing_its_unit(tmp_path) -> None:
    issues = text_frame_issues(*_table_spill_case(tmp_path, spill=True))
    assert not [i for i in issues if i["text_element"] == "e28"], issues
    blocking = [i for i in issues if i["severity"] == "block"]
    assert [(i["text_element"], i.get("element_type")) for i in blocking] == [("e24b", "table")], issues
    assert "e27" in blocking[0]["intruding_text_elements"]
    assert "Table e24b" in blocking[0]["hint"]


def test_table_inside_its_bounds_reports_nothing(tmp_path) -> None:
    assert text_frame_issues(*_table_spill_case(tmp_path, spill=False)) == []


def _collision_case(tmp_path: Path, *, kpi_bottom: float) -> tuple[Path, Path]:
    """opt27 books p10: a 36pt KPI caption spills a few points (under a quarter line) onto the label below."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = 960 * 12700, 540 * 12700
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    for eid, box, text in (("e5", (528, 104, 384, kpi_bottom - 104), "Expected sales"),
                           ("e6", (528, 194, 90, 24), "Ledger")):
        shape = slide.shapes.add_textbox(*(int(v * 12700) for v in box))
        shape.name = f"PPTD:{eid}:0"
        shape.text = text
        shape.text_frame.auto_size = MSO_AUTO_SIZE.NONE
    deck.save(tmp_path / "kpi.pptx")
    out = tmp_path / "kpi.pdf"
    c = canvas.Canvas(str(out), pagesize=(960, 540))
    c.setFont("Helvetica", 36)
    c.drawString(528, 540 - 196, "Expected sales")
    c.setFont("Helvetica", 16)
    c.drawString(528, 540 - 210, "Ledger")
    c.save()
    return tmp_path / "kpi.pptx", out


def test_small_spill_drawn_over_another_frames_text_blocks(tmp_path) -> None:
    from ppt_agent.render_checks import _frame_rendered_lines
    pptx, pdf = _collision_case(tmp_path, kpi_bottom=196)
    line = next(l for l in _frame_rendered_lines(pdf)[0] if "Expected" in l["text"])
    spill = line["box"][3] - 196
    assert 2 <= spill < 0.25 * (line["box"][3] - line["box"][1])        # below the old quarter-line threshold
    blocking = [i for i in text_frame_issues(pptx, pdf) if i["severity"] == "block"]
    assert [(i["text_element"], i["intruding_text_elements"]) for i in blocking] == [("e5", ["e6"])]


def test_frame_that_holds_its_text_does_not_collide(tmp_path) -> None:
    pptx, pdf = _collision_case(tmp_path, kpi_bottom=230)
    assert not [i for i in text_frame_issues(pptx, pdf) if i["text_element"] == "e5" and i["severity"] == "block"]


def _autogrow_footer_case(tmp_path: Path, *, collide: bool) -> tuple[Path, Path]:
    """opt58b cafe8b p2: imported frames are all spAutoFit. A 28pt bullet box (y489) grows to three
    rendered lines and its last lines are drawn over the footer note (y517) and page number."""
    deck = Presentation()
    deck.slide_width, deck.slide_height = Pt(960), Pt(540)
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    def add(name, text, x, y, w, h) -> None:
        shape = slide.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
        shape.name = f"PPTD:{name}:0"; shape.text = text
        shape.text_frame.auto_size = MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT
    add("c1b", "Observe walk-by and stop rates\nRoute check by queue", 18, 489, 451, 28)
    footer_x = 18.8 if collide else 520     # otherwise the footer sits right of the grown lines
    add("e3", "Planning example only", footer_x, 516.8, 300, 16.5)
    add("e4", "02", 907.5, 513.8, 36, 20)
    pptx = tmp_path / "autogrow.pptx"; deck.save(pptx)
    pdf = tmp_path / "autogrow.pdf"
    out = canvas.Canvas(str(pdf), pagesize=(960, 540)); out.setFont("Helvetica", 12)
    def draw(x, top, text) -> None:
        out.drawString(x, 540 - top - 10, text)
    draw(18, 492, "Observe walk-by and stop rates")
    draw(footer_x, 518, "Planning example only")
    draw(907.5, 516, "02")
    draw(18, 516, "Route check by queue")    # grown past the 28pt frame
    out.save()
    return pptx, pdf


def test_autogrow_text_drawn_over_footer_blocks(tmp_path) -> None:
    issues = text_frame_issues(*_autogrow_footer_case(tmp_path, collide=True))
    blocking = [i for i in issues if i["severity"] == "block"]
    assert [i["text_element"] for i in blocking] == ["c1b"]
    assert "e3" in blocking[0]["intruding_text_elements"]
    assert blocking[0]["direction"] == "below"


def test_autogrow_into_empty_space_stays_exempt(tmp_path) -> None:
    assert text_frame_issues(*_autogrow_footer_case(tmp_path, collide=False)) == []
