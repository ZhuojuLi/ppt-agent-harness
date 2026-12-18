"""Flowcharts survive import (arrows, elbows, decision) and rebuild must keep their branches."""
import yaml
from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.oxml.ns import qn
from pptx.util import Inches, Pt

from ppt_agent.edit_ops import _diagram, diagram_issues, diagram_signature
from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.pptd_backend.render import render


def make_flowchart(path) -> None:
    d = Presentation(); d.slide_width, d.slide_height = Inches(13.333), Inches(7.5)
    s = d.slides.add_slide(d.slide_layouts[6])
    s.background.fill.solid(); s.background.fill.fore_color.rgb = RGBColor(0x80, 0xFF, 0)
    s.shapes.add_textbox(Inches(1), Inches(0.4), Inches(8), Inches(1)).text_frame.text = "需求变更处理"

    def box(txt, x, y, w=2, h=0.8, kind=MSO_SHAPE.RECTANGLE) -> None:
        b = s.shapes.add_shape(kind, Inches(x), Inches(y), Inches(w), Inches(h))
        b.text_frame.text = txt; b.fill.solid(); b.fill.fore_color.rgb = RGBColor(255, 255, 255)
        b.text_frame.paragraphs[0].runs[0].font.color.rgb = RGBColor(0, 0, 0)

    box("提出变更", 1, 2.5); box("影响评估", 4, 2.5); box("批准？", 7, 2.3, 2.2, 1.2, MSO_SHAPE.FLOWCHART_DECISION)
    box("更新计划", 7, 4.8); box("记录结论", 3.5, 4.8)

    def arrow(x1, y1, x2, y2, kind=MSO_CONNECTOR.STRAIGHT) -> None:
        c = s.shapes.add_connector(kind, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
        c.line.color.rgb = RGBColor(0, 0, 0); c.line.width = Pt(2)
        etree.SubElement(c.line._get_or_add_ln(), qn("a:tailEnd")).set("type", "triangle")

    arrow(3, 2.9, 4, 2.9); arrow(6, 2.9, 7, 2.9); arrow(8.1, 3.5, 8.1, 4.8)
    arrow(7, 2.9, 4.5, 4.8, MSO_CONNECTOR.ELBOW)
    s.shapes.add_textbox(Inches(8.3), Inches(3.9), Inches(0.6), Inches(0.4)).text_frame.text = "是"
    s.shapes.add_textbox(Inches(5.4), Inches(3.6), Inches(0.6), Inches(0.4)).text_frame.text = "否"
    d.save(path)


def test_flowchart_import_keeps_arrows_elbow_and_decision(tmp_path) -> None:
    make_flowchart(tmp_path / "flow.pptx")
    convert_pptx(tmp_path / "flow.pptx", tmp_path / "deck")
    page = yaml.safe_load(next((tmp_path / "deck" / "pages").glob("*.page")).read_text())
    lines = [e for e in page["elements"] if e["elementType"] == "line"]
    assert all(e.get("endArrow") == "triangle" for e in lines)
    assert "1,0 0.5,0 0.5,1 0,1" in [e["points"] for e in lines]          # right-to-left elbow, not a diagonal
    assert any(e.get("shapeName") == "diamond" for e in page["elements"])
    diagram = _diagram(page)
    assert diagram["arrows"] == 4 and diagram["decisions"] == ["批准？"]
    render(load_project(tmp_path / "deck"), str(tmp_path / "out.pptx"))
    assert diagram_signature(tmp_path / "out.pptx") == diagram_signature(tmp_path / "flow.pptx")
    assert not diagram_issues(tmp_path / "flow.pptx", tmp_path / "out.pptx")


def test_rebuild_that_drops_the_decision_is_flagged(tmp_path) -> None:
    make_flowchart(tmp_path / "flow.pptx")
    linear = Presentation()
    slide = linear.slides.add_slide(linear.slide_layouts[6])
    for i, text in enumerate(["提出变更", "影响评估", "批准？", "更新计划", "记录结论"]):
        slide.shapes.add_textbox(Inches(1 + 1.6 * i), Inches(2), Inches(1.4), Inches(0.6)).text_frame.text = text
    linear.save(tmp_path / "linear.pptx")
    issues = diagram_issues(tmp_path / "flow.pptx", tmp_path / "linear.pptx")
    assert issues and issues[0]["code"] == "flowchart_branch_lost"
