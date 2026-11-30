# 使用 python-pptx 制作原生对象

本项目直接生成 OOXML/PPTX，不依赖 Kimi 私有编辑器或 PPTD 浏览器导出器。
当前首选 `python-pptx`，可以写自己的 Python 程序；工具不会替你决定页型或限制对象词汇。

技能目录中的 `scripts/starter.py` 是可运行示例。用 `read_skill` 读它后可复制绘图函数，
或通过返回的绝对路径在 shell 中运行。它包含文本、矩形、带箭头的连接线与原生图表。
每个工作区独立保存自己的源码和数据，不要修改安装位置的示例。

基本 API：

```python
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.chart.data import CategoryChartData
from pptx.enum.chart import XL_CHART_TYPE

prs = Presentation()
prs.slide_width, prs.slide_height = Inches(13.333), Inches(7.5)
slide = prs.slides.add_slide(prs.slide_layouts[6])
box = slide.shapes.add_textbox(Inches(.7), Inches(.6), Inches(11), Inches(.8))
p = box.text_frame.paragraphs[0]
p.text = '具体的页面结论'
p.font.name, p.font.size = 'Noto Sans CJK SC', Pt(30)
p.font.color.rgb = RGBColor.from_string('20282D')
prs.save('final.pptx')
```

- 文本框显式设置内边距、自动换行和段落间距。`fit_text` 依赖可用字体文件，不能替代真实渲染。
- 使用 `slide.shapes.add_chart` 创建可编辑图表，数值与标签从同一份数据映射。
  一个图表的第二系列不会因为字典里写 `type: line` 就变成折线，必须确认实际 chart plot 的 OOXML。
  首版优先使用支持良好的单量纲图表，复杂组合图可拆成两个原生图表。
- 用 `MSO_CONNECTOR` 创建原生连线，给方向性关系明确箭头；检查实际起点、终点及阅读顺序。
- `notes_slide.notes_text_frame.text` 可存讲者备注，但不得悄悄把用户要求展示的数据移到备注。
- python-pptx 对 SmartArt、复杂动画、嵌入字体及部分高级对象支持有限。不要承诺完全无损编辑。
- 生成后用 `inspect_pptx` 确认文字、表格、系列与页数；使用 `render_pptx` 看实际导出的版本。

源码与必要数据建议放在 `src/`，成品可放 `output/final.pptx`；目录命名不强制。
让制作程序接受输出路径，并保证从工作区再次运行可以重建成品。
