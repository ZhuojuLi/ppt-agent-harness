"""Pie/doughnut regressions from v1.1 feedback: one-colour discs, bg-coloured slices, lost labels."""
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE
from pptx.oxml.ns import qn
from pptx.util import Inches

from ppt_agent.pptd_backend.convert import _chart_element
from ppt_agent.pptd_backend.render import _chart, _chart_palette

PIE = {"bounds": [60, 60, 600, 340],
       "data": {"cols": ["渠道", "预算"], "rows": [["线上", 40], ["门店", 35], ["社群", 25]]},
       "series": [{"type": "pie", "name": "预算", "encode": {"category": "渠道", "value": "预算"}}]}


def _render(element, colors) -> Any:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    _chart(slide, element, SimpleNamespace(manifest={"theme": {"colors": colors}}))
    return slide.shapes[0].chart


def _point_colors(chart) -> list[Any]:
    return [str(p.format.fill.fore_color.rgb) for p in chart.series[0].points]


def test_pie_slices_get_distinct_colors_and_percent_labels() -> None:
    chart = _render(PIE, {"primary": "#B44F73", "accent": "#3366FF"})
    colors = _point_colors(chart)
    assert len(set(colors)) == 3
    assert chart.plots[0].has_data_labels and chart.plots[0].data_labels.show_percentage


def test_bg_panel_and_text_tokens_never_become_slice_colors() -> None:
    theme = {"bg": "#F7F5F0", "panel": "#EFEAE2", "ink": "#1B1B19", "primary": "#B44F73", "accent": "#3366FF"}
    colors = _point_colors(_render(PIE, theme))
    assert not {"F7F5F0", "EFEAE2", "1B1B19"} & set(colors)
    assert len(set(colors)) == 3
    assert "#F7F5F0" not in _chart_palette({"colors": theme})


def test_explicit_slice_colors_win() -> None:
    element = {**PIE, "series": [{**PIE["series"][0], "fill": ["#111111", "#222222", "#333333"]}]}
    assert _point_colors(_render(element, {"primary": "#B44F73"})) == ["111111", "222222", "333333"]


def test_doughnut_import_keeps_hole_colors_and_labels() -> None:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    data = CategoryChartData()
    data.categories = ["A", "B", "C"]
    data.add_series("Budget", [40, 35, 25])
    shape = slide.shapes.add_chart(XL_CHART_TYPE.DOUGHNUT, Inches(1), Inches(1), Inches(6), Inches(4), data)
    plot = shape.chart.plots[0]
    plot._element.find(qn("c:holeSize")).set("val", "65")
    plot.has_data_labels = True
    plot.data_labels.show_percentage = True
    plot.data_labels.show_value = False
    for point, color in zip(shape.chart.series[0].points, ["3366FF", "44AA77", "EE9933"]):
        point.format.fill.solid()
        point.format.fill.fore_color.rgb = RGBColor.from_string(color)
    element, error = _chart_element(shape)
    assert not error
    series = element["series"][0]
    assert series["innerRadius"] == 0.65
    assert series["fill"] == ["#3366FF", "#44AA77", "#EE9933"]
    assert series["dataLabels"]["content"] == "percentage"
    # Round trip keeps the visual settings.
    chart = _render({"bounds": [0, 0, 400, 300], **element}, {"bg": "#FFFFFF"})
    assert chart.chart_type == XL_CHART_TYPE.DOUGHNUT
    assert _point_colors(chart) == ["3366FF", "44AA77", "EE9933"]
    assert chart.plots[0]._element.find(qn("c:holeSize")).get("val") == "65"
