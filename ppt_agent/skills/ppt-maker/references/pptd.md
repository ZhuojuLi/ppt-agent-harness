# 本地 PPTD v2 接口

工程目录 `deck/`：`deck.pptd`、`pages/*.page`、本地 `media/`。YAML，位置与字号单位均为 pt。
保持页文件短小，单页可单独读改。

```yaml
# deck/deck.pptd
version: v2
title: 技术评审
size: [960, 540]
theme:
  colors: {bg: '#F8F7F2', ink: '#203C32', muted: '#607269', accent: '#B87635', line: '#CCD5CE'}
  textStyles:
    title: {fontFamily: Noto Sans CJK SC, fontSize: 28, color: '$ink', bold: true}
    body: {fontFamily: Noto Sans CJK SC, fontSize: 18, color: '$ink', lineHeight: 1.2}
    foot: {fontFamily: Noto Sans CJK SC, fontSize: 10, color: '$muted'}
pages: [pages/01.page, pages/02.page]
```

```yaml
# deck/pages/01.page
background: {type: solid, color: '$bg'}
notes: 来源和完整口径可以保存在这里，但必保可见信息不能悄悄移进备注。
elements:
- elementId: title
  elementType: text
  bounds: [48, 36, 864, 50]
  content: {text: '模型根据工具返回值决定下一步', style: '$title'}
- elementId: model-box
  elementType: shape
  shapeName: rect
  bounds: [48, 160, 240, 100]
  fill: {type: solid, color: '#E7ECE5'}
  border: {color: '$line', width: 1}
- elementId: model-label
  elementType: text
  bounds: [68, 185, 200, 50]
  content: {text: 模型, style: '$body', bold: true, align: [center, middle]}
- elementId: direction
  elementType: line
  bounds: [310, 210, 200, 0]
  viewBox: [1, 1]
  points: '0,0 1,0'
  endArrow: triangle
  border: {color: '$accent', width: 2}
```

画布范围 `[0..960, 0..540]`，左右 60pt 外边距，页脚在底部。新建稿的字级以 `init_deck` 主题为准
（正文 12–14pt、脚注 9pt、页标题 26pt）。中文每个字约占一个字号宽，为换行留足高度。
创建页的标题与说明使用分开的、不重叠的文本框，文字另建 text。
导入稿可保留 shape 的原有 content，以还原形状内原生文字与自动适配。

## 元素

每个元素必有 `elementId`（页内唯一）、`elementType`、`bounds: [x,y,w,h]`。
数组顺序就是图层顺序，背景/形状在前、连线在中、文字在后。

- `text`：`content: {text, style, fontSize, fontFamily, color, bold, italic, wrap, lineHeight, align}`。
  `style: '$body'` 引用主题文字样式，颜色 `$ink` 引用主题颜色。
  `align: [left|center|right, top|middle|bottom]`。换行用 YAML `|` 或双引号 `\n`。
  - **大数字 + 单位同行基线混排（强烈推荐用于所有大指标！）**：同一个文本框可用 `content.paragraphs` 的多 `runs` 实现大号数字紧跟小号单位（绝不把 `亿元`/`元/次` 折到下一行！同时保留 `content.text` 供检查）：
    ```yaml
    - elementId: kpi-rev
      elementType: text
      bounds: [60, 160, 260, 68]
      content:
        text: '4.21 亿元'
        paragraphs:
        - runs:
          - {text: '4.21', fontSize: 52, bold: true, color: '$ink'}
          - {text: ' 亿元', fontSize: 18, bold: false, color: '$muted'}
    ```
- `shape`：`shapeName: rect|roundRect|ellipse|triangle|diamond|chevron|rightArrow|donut|star5|hexagon|pentagon`（高管经营汇报与咨询报告的数据区/卡片优先使用利落直角 `rect`；若用 `roundRect`，其 `adjustments: [0.05]` 为 `0.0–0.5` 比例，切勿写大圆角或胶囊状大框）。
  `fill: {type: solid, color: ...}` 或平滑透明渐变 `fill: {type: gradient, angle: 0, stops: [{color: '$bg', position: 0, opacity: 1}, {color: '$bg', position: 0.35, opacity: 0.85}, {color: '$bg', position: 1, opacity: 0}]}`（**照片与纯色画布衔接时必用宽幅多段渐变过渡，禁止生硬实心竖线硬切！**）；无填充用 `{}`；`border: {color, width, style: solid|dash|dot|none}`。
  导入兼容另支持 parallelogram、fill.opacity（0透明，1不透明）、rotation、adjustments、content.frame（marginLeft/Right/Top/Bottom、wrap、autoSize）。
- `line`：`viewBox: [1,1]`，`points: '0,0 1,1'` 定义归一化相对坐标，可多段折线。
  **画流程图/架构图优先使用自动正交连线（无需手算坐标）**：
  `{elementId: l-a-b, elementType: line, connect: {from: node-a, to: node-b, label: '调用'}, endArrow: triangle, border: {color: '$secondary', width: 1.5}}`（可选 `fromSide`/`toSide`: `left|right|top|bottom`），写入时自动贴节点边缘绕框布线并放置标签。
  `startArrow/endArrow: triangle|arrow|diamond|oval`，水平/竖直线可有一个维度为0。
- `image`：`src: media/photo.png`，`fit: {mode: contain|cover|fill}`，使用本地素材。
- `icon`：`iconName: 'fas:check'` 等本地 Font Awesome 名，`fill: {type: solid, color: '$accent'}`；未知图标报错。
- `table`：`columnWidths`、`rowHeights` 分别是总和为1的正数数组；`rows` 为单元格数组，
  单元格 `{text: '...', style: {fontSize: 14, color: '$ink'}}`（缩/扩页也可设 `fit: auto` 由渲染器自动定行高与字号）。
- `chart`：下例。所有系列必须同类型；混合柱线、双轴拆为两个图表，不得错误量纲共轴。渲染器会自动按图表底层背景/卡片明暗确保标题、图例、数据标签和坐标轴文字高对比可读，柱/条形图支持在系列上直接写 `fill: '$primary'` / `fillColor: '#0F2744'` 或在图表根写 `colors: ['#0F2744', '#64748B']` 显式控色（默认优先走沉稳的 `$primary`/`$secondary` 而非刺眼警示红）。**多系列图、分组对比图与饼/环图务必保留 `legend: {show: true, ...}` 并使用清晰的中文系列名。**

```yaml
- elementId: trend
  elementType: chart
  bounds: [70, 150, 600, 290]
  data:
    cols: [月份, 实际完成, 目标基线]
    rows: [[1月, 100, 95], [2月, 120, 110], [3月, 115, 115]]
  series:
  - type: line
    name: 实际完成（万）
    encode: {x: 月份, y: 实际完成}
    lineColor: '$accent'
    dataLabels: {show: true, content: value, fontSize: 11}
  - type: line
    name: 目标基线（万）
    encode: {x: 月份, y: 目标基线}
    lineColor: '$secondary'
  legend: {show: true, position: bottom, fontSize: 11}
  xAxis: {type: category, axisLine: true, label: {fontSize: 11}}
  yAxis: {type: value, min: 0, axisLine: false, gridLine: true, label: {fontSize: 11}}
```

`bar` 使用 `{x: 类别列, y: 数值列}`；水平条形设 `yAxis.type: category` 并交换编码。
`pie` 使用 `{category: 类别列, value: 数值列}`，`innerRadius: 0.6` 为环形；扇区按类别自动取不同颜色、
默认显示百分比，可用 `fill: ['$primary', '$accent', ...]` 逐扇区指定；类别超过 5 个改用条形图。支持 `radar`。
新建稿用 `init_deck` 起工程（见 create.md）；页面可声明 `pageType: cover|toc|divider|content|end`。
数值写成数值，单位单独标注。示例数据仅说明格式，不能当作用户任务的真实证据。

## 最短操作

一批 `write_file` 写清单和页文件，然后 `render_pptd(path='deck')`。
工具自动校验，错误按页/元素返回；成功返回原生 PPTX、逐页图和总览。
局部修复用 `patch_pptd(path='deck/pages/02.page', updates=[{elementId: 'label', bounds: [100,150,180,30]}])`，
可递归合并 `content` 等字段，保留未指定的文字和属性，避免全文件字符串替换。
`view_image` 打开实际页图，下一轮记录观察。只改相关 `.page`，再次渲染。
交付 `sources: ['deck']`，保留整个工程。不用回读整个工程、不用自己写渲染脚本。
