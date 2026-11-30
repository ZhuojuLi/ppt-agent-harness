"""Runnable native-object example and small drawing helpers. No model calls.

python starter.py --output /path/to/example.pptx
The chart data is explicitly synthetic and is not an agent benchmark.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION
from pptx.enum.shapes import MSO_AUTO_SHAPE_TYPE, MSO_CONNECTOR
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Inches, Pt


INK, MUTED, ACCENT, PAPER, LINE = "23302C", "65716A", "22785D", "F8F7F2", "D6DDD5"
FONT = "Noto Sans CJK SC"


def rgb(hex_color):
    return RGBColor.from_string(hex_color)


def text(slide, value, x, y, w, h, size=22, color=INK, bold=False):
    shape = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    frame = shape.text_frame
    frame.word_wrap = True
    frame.margin_left = frame.margin_right = 0
    frame.margin_top = frame.margin_bottom = 0
    for index, line in enumerate(value.split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.text = line
        paragraph.font.name = FONT
        paragraph.font.size = Pt(size)
        paragraph.font.bold = bold
        paragraph.font.color.rgb = rgb(color)
        paragraph.space_after = Pt(10)
    return shape


def rect(slide, x, y, w, h, fill, stroke=LINE):
    shape = slide.shapes.add_shape(MSO_AUTO_SHAPE_TYPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.fill.solid()
    shape.fill.fore_color.rgb = rgb(fill)
    shape.line.color.rgb = rgb(stroke)
    return shape


def arrow(slide, x1, y1, x2, y2, color=ACCENT):
    shape = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    shape.line.color.rgb = rgb(color)
    shape.line.width = Pt(2)
    line = shape._element.spPr.get_or_add_ln()
    end = OxmlElement("a:tailEnd")
    end.set("type", "triangle")
    line.append(end)
    return shape


def slide_base(prs, title, page, section="PPT AGENT / NATIVE EXAMPLE"):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = rgb(PAPER)
    text(slide, section, .65, .35, 11, .35, 10, MUTED)
    text(slide, title, .65, .95, 12, .8, 30, bold=True)
    text(slide, "本页为工具示例，不代表模型生成或评测结果", .65, 7.05, 11, .25, 10, MUTED)
    text(slide, f"{page:02d}", 12.05, 7.05, .6, .25, 10, MUTED)
    return slide


def build_example(output: Path):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
    slide = slide_base(prs, "让模型根据证据决定下一步", 1)
    text(slide, "自主编排的演示文稿 Agent", .7, 2.2, 11.7, .9, 38, ACCENT, True)
    text(slide, "任务与材料 → 工具行动 → 观察结果 → 下一步决定", .72, 3.5, 11.5, .8, 25)
    text(slide, "交付可编辑 PPTX、可复现源码与检查记录", .72, 5.2, 11.5, .7, 22, MUTED)
    slide = slide_base(prs, "工具提供能力，模型安排顺序", 2)
    labels = [("读取材料", .8), ("编写页面", 4.7), ("检查成品", 8.6)]
    for label, x in labels:
        rect(slide, x, 2.7, 3.1, 1.15, "EDF1EA")
        text(slide, label, x + .3, 3.02, 2.5, .5, 25, bold=True)
    arrow(slide, 3.95, 3.27, 4.55, 3.27)
    arrow(slide, 7.85, 3.27, 8.45, 3.27)
    arrow(slide, 10.15, 4.15, 6.25, 4.15)
    text(slide, "发现缺陷后，可以回到内容与代码继续修改", 2.4, 4.6, 9.5, .7, 22, ACCENT)
    text(slide, "这只是可选行动示意；宿主不固定这些步骤的次序。", .85, 5.8, 11.5, .6, 19, MUTED)
    slide = slide_base(prs, "趋势图保留时间顺序与数值", 3)
    data = CategoryChartData()
    data.categories = ["第一轮", "第二轮", "第三轮"]
    data.add_series("演示用待处理项", [12, 8, 5])
    chart = slide.shapes.add_chart(XL_CHART_TYPE.LINE_MARKERS, Inches(.8), Inches(2.2), Inches(7.9), Inches(3.9), data).chart
    chart.has_legend = False
    chart.value_axis.minimum_scale = 0
    chart.value_axis.maximum_scale = 15
    chart.value_axis.tick_labels.font.size = Pt(12)
    chart.category_axis.tick_labels.font.size = Pt(12)
    chart.series[0].format.line.color.rgb = rgb(ACCENT)
    plot = chart.plots[0]
    plot.has_data_labels = True
    plot.data_labels.position = XL_LABEL_POSITION.ABOVE
    plot.data_labels.font.size = Pt(14)
    text(slide, "12 → 5", 9.1, 2.6, 3.4, .8, 36, ACCENT, True)
    text(slide, "图表为原生对象\n类别与数值可继续编辑", 9.1, 3.8, 3.3, 1.4, 22)
    text(slide, "数据来源：示例脚本内合成数据，仅测试图表能力。", .85, 6.4, 11.5, .4, 13, MUTED)
    slide.notes_slide.notes_text_frame.text = "合成数据：第一轮12、第二轮8、第三轮5。不是Agent性能或质量测量。"
    slide = slide_base(prs, "交付同时提供成品与可复现证据", 4)
    for number, title, detail, y in [
        ("01", "可编辑成品", "文字、关系图与图表仍是原生对象", 2.25),
        ("02", "制作源码", "脚本和数据能再次生成这份文件", 3.65),
        ("03", "实际检查", "结构读取与实际渲染回答不同问题", 5.05),
    ]:
        text(slide, number, .8, y, 1.1, .6, 28, ACCENT, True)
        text(slide, title, 2.1, y, 4.1, .6, 26, bold=True)
        text(slide, detail, 6.35, y + .06, 6.1, .6, 20, MUTED)
    output.parent.mkdir(parents=True, exist_ok=True)
    prs.save(output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(build_example(args.output.resolve()))
