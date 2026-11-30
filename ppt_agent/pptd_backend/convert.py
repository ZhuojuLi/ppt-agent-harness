"""pptx → PPTD v2 转换器（场景三 PPTD 化的入口，kimi convert 同构）。

最短路径版：逐 slide 把形状序列化成 .page 元素（text/shape/line/table/chart），
不支持的类型跳过并记 drops。保真纪律只有一条：文本一个字不丢。
"""
from __future__ import annotations

import json
from pathlib import Path

import yaml
from pptx import Presentation
from pptx.util import Emu
from pptx.oxml.ns import qn

from .diagnostics import (_color_info, _fill_rgb, _hex,
                                     _load_theme_map, _prst_geom)
from .pptd import SHAPE_NAMES, SHAPE_ALIASES

# PPTD v2 画布（与 freeform emit_project 同口径）
CANVAS = (960, 540)


def _rgb_hex(rgb) -> str | None:
    return _hex(rgb) if rgb else None


def _opacity(fill) -> float:
    try:
        nodes = fill._xPr.xpath('./a:solidFill/*/a:alpha')
        return int(nodes[0].get("val")) / 100000 if nodes else 1.0
    except (AttributeError, ValueError):
        return 1.0


def _shape_gradient(shape, theme_map) -> dict | None:
    """Preserve editable source gradient structure with explicit recolorable stops."""
    from lxml import etree

    sppr = getattr(shape._element, "spPr", None)
    gradient = sppr.find(qn("a:gradFill")) if sppr is not None else None
    if gradient is None:
        return None
    namespace = "http://schemas.openxmlformats.org/drawingml/2006/main"
    if any(not isinstance(node.tag, str) or not node.tag.startswith(f"{{{namespace}}}")
           or any(key.startswith("{") for key in node.attrib) for node in gradient.iter()):
        raise ValueError("gradient contains external markup")
    stops = []
    for stop in gradient.findall(qn("a:gsLst") + "/" + qn("a:gs")):
        color = next((node for node in stop if node.tag in {qn("a:srgbClr"), qn("a:schemeClr"),
                                                          qn("a:sysClr")}), None)
        if color is None:
            raise ValueError("gradient stop color is unsupported")
        if color.tag == qn("a:schemeClr"):
            rgb = theme_map.get(color.get("val"))
            value = _hex(rgb) if rgb else None
        else:
            value = color.get("lastClr") if color.tag == qn("a:sysClr") else color.get("val")
            value = "#" + value.upper() if value else None
        if value is None:
            raise ValueError("gradient stop theme color cannot be resolved")
        alpha = color.find(qn("a:alpha"))
        stops.append({"position": int(stop.get("pos", "0")) / 100000, "color": value,
                      "opacity": int(alpha.get("val", "100000")) / 100000 if alpha is not None else 1.0})
    if len(stops) < 2:
        raise ValueError("gradient needs at least two stops")
    clone = etree.fromstring(etree.tostring(gradient))
    etree.cleanup_namespaces(clone)
    return {"type": "gradient", "stops": stops,
            "sourceGradientXml": etree.tostring(clone, encoding="unicode", with_tail=False)}


def _alignment(value):
    name = str(value or "")
    return "center" if "CENTER" in name else "right" if "RIGHT" in name else "left"


def _source_run_flags(shape, paragraph, run) -> dict:
    """Resolve inherited character flags before flattening a source text frame.

    Missing run flags inherit the source paragraph/list/layout, not the first
    run exported into content's convenience style. Persist normal flags too,
    otherwise a bold heading makes later unstyled body runs bold on export.
    """
    level = paragraph.level
    defaults = []
    rpr = run._r.find(qn("a:rPr"))
    if rpr is not None:
        defaults.append(rpr)
    ppr = paragraph._p.find(qn("a:pPr"))
    if ppr is not None:
        default = ppr.find(qn("a:defRPr"))
        if default is not None:
            defaults.append(default)

    def list_defaults(container):
        if container is None:
            return
        for tag in (f"a:lvl{level + 1}pPr", "a:defPPr"):
            properties = container.find(qn(tag))
            if properties is not None:
                default = properties.find(qn("a:defRPr"))
                if default is not None:
                    defaults.append(default)

    def frame_defaults(candidate, inherited=False):
        if getattr(candidate, "has_text_frame", False):
            if inherited:
                for source_paragraph in candidate.text_frame.paragraphs:
                    if source_paragraph.level == level:
                        properties = source_paragraph._p.find(qn("a:pPr"))
                        if properties is not None:
                            default = properties.find(qn("a:defRPr"))
                            if default is not None:
                                defaults.append(default)
                        break
            list_defaults(candidate.text_frame._txBody.find(qn("a:lstStyle")))

    frame_defaults(shape)
    part = getattr(shape, "part", None)
    slide = getattr(part, "slide", None)
    layout = getattr(slide, "slide_layout", None) or getattr(part, "slide_layout", None)
    master = getattr(layout, "slide_master", None) or getattr(part, "slide_master", None)
    placeholder = shape.placeholder_format if getattr(shape, "is_placeholder", False) else None
    if placeholder is not None and layout is not None:
        match = next((p for p in layout.placeholders if p.placeholder_format.idx == placeholder.idx), None)
        if match is not None:
            frame_defaults(match, inherited=True)
    if placeholder is not None and master is not None:
        match = next((p for p in master.placeholders if p.placeholder_format.type == placeholder.type), None)
        if match is not None:
            frame_defaults(match, inherited=True)
    if master is not None:
        kind = str(placeholder.type) if placeholder is not None else ""
        style_name = "titleStyle" if "TITLE" in kind else "bodyStyle" if (
            "BODY" in kind or "OBJECT" in kind or "SUBTITLE" in kind) else "otherStyle"
        list_defaults(master._element.find(qn("p:txStyles") + "/" + qn("p:" + style_name)))
    # The presentation's defaultTextStyle is the final document-level fallback.
    if part is not None:
        for candidate in part.package.iter_parts():
            if str(candidate.partname) == "/ppt/presentation.xml":
                list_defaults(candidate._element.find(qn("p:defaultTextStyle")))
                break
    flags = {}
    for key, attribute in (("bold", "b"), ("italic", "i"), ("underline", "u")):
        value = next((node.get(attribute) for node in defaults if node.get(attribute) is not None), None)
        flags[key] = (value not in (None, "none") if key == "underline"
                      else value in ("1", "true", "on"))
    return flags


def _text_content(shape, theme_map) -> dict | None:
    """文本框 → content dict：段落拼 \n，样式取首个 run。"""
    if not getattr(shape, "has_text_frame", False):
        return None
    tf = shape.text_frame
    paras = [p for p in tf.paragraphs]
    lines = [p.text.replace("\v", "\n") for p in paras]
    text = "\n".join(lines).strip()
    if not text:
        return None
    content: dict = {"text": text, "lineHeight": 1.0}
    for p in paras:
        for r in p.runs:
            if not r.text.strip():
                continue
            if r.font.size:
                content["fontSize"] = round(r.font.size.pt, 1)
            if r.font.bold:
                content["bold"] = True
            rgb, _ = _color_info(r.font.color, theme_map)
            if rgb:
                content["color"] = _hex(rgb)
            if r.font.name:
                content["fontFamily"] = r.font.name
            break
        if "fontSize" in content or "color" in content:
            break
    try:
        align = str(paras[0].alignment or "")
        if "CENTER" in align:
            content["align"] = ["center", "top"]
        elif "RIGHT" in align:
            content["align"] = ["right", "top"]
        else:
            content["align"] = ["left", "top"]
        anchor = str(tf.vertical_anchor or "")
        if "MIDDLE" in anchor:
            content["align"][1] = "middle"
        elif "BOTTOM" in anchor:
            content["align"][1] = "bottom"
    except Exception:  # noqa: BLE001
        pass
    rich = []
    for p in paras:
        runs = []
        source_runs = iter(p.runs)
        for child in p._p:
            if child.tag == qn("a:br"):
                runs.append({"break": True})
            elif child.tag == qn("a:r"):
                r = next(source_runs)
                item = {"text": r.text}
                for key, value in (("fontSize", r.font.size.pt if r.font.size else None),
                                   ("fontFamily", r.font.name), ("bold", r.font.bold),
                                   ("italic", r.font.italic), ("underline", r.font.underline)):
                    if value is not None:
                        item[key] = value if key != "underline" else bool(value)
                item.update(_source_run_flags(shape, p, r))
                rgb, _ = _color_info(r.font.color, theme_map)
                if rgb:
                    item["color"] = _hex(rgb)
                runs.append(item)
            elif child.tag == qn("a:fld"):
                runs.append({"text": "".join(child.itertext())})
        item = {"runs": runs, "align": _alignment(p.alignment)}
        if isinstance(p.line_spacing, float):
            item["lineHeight"] = p.line_spacing
        elif p.line_spacing is not None:
            item["lineSpacingPt"] = Emu(p.line_spacing).pt
        for key, value in (("spaceBefore", p.space_before), ("spaceAfter", p.space_after)):
            if value is not None:
                item[key] = Emu(value).pt
        rich.append(item)
    content["paragraphs"] = rich
    content["frame"] = {"marginLeft": Emu(tf.margin_left).pt, "marginRight": Emu(tf.margin_right).pt,
                        "marginTop": Emu(tf.margin_top).pt, "marginBottom": Emu(tf.margin_bottom).pt,
                        "wrap": tf.word_wrap is not False}
    if tf.auto_size is not None:
        content["frame"]["autoSize"] = int(tf.auto_size)
    return content


def _chart_element(shape) -> tuple[dict | None, str | None]:
    """chart → chart 元素（bar/line/pie）；其他类型返回 (None, 原因)。"""
    try:
        chart = shape.chart
        ctype = str(chart.chart_type)
        if "PIE" in ctype or "DOUGHNUT" in ctype:
            kind = "pie"
        elif "LINE" in ctype:
            kind = "line"
        elif "COLUMN" in ctype or "BAR" in ctype:
            kind = "bar"
        else:
            return None, f"chart 类型 {ctype} 不支持"
        if len(chart.plots) > 1:
            return None, "组合图不能无损转换；使用原始图表数据人工重建"
        cats = [str(c.label) for c in chart.plots[0].categories]
        cols = ["类别"] + [str(s.name or f"系列{i+1}")
                           for i, s in enumerate(chart.series)]
        rows = []
        for ci, cat in enumerate(cats):
            row = [cat]
            for s in chart.series:
                try:
                    value = s.values[ci]
                    row.append(float(value) if value is not None else None)
                except Exception:  # noqa: BLE001
                    row.append(None)
            rows.append(row)
        series = []
        for i, s in enumerate(chart.series):
            enc = ({"category": "类别", "value": cols[i + 1]} if kind == "pie"
                   else {"x": "类别", "y": cols[i + 1]})
            # An unnamed source series stays unnamed on export (the column still needs a label).
            item = {"type": kind, "name": str(s.name or ""), "encode": enc}
            if kind == "pie":
                item.update(_pie_style(chart, s, len(cats)))
            series.append(item)
        return {"data": {"cols": cols, "rows": rows}, "series": series}, None
    except Exception as e:  # noqa: BLE001
        return None, f"chart 读取失败：{type(e).__name__}"


def _pie_style(chart, series, count: int) -> dict:
    """保留饼/环的内孔、逐扇区颜色与数据标签；丢掉它们会得到同色实心圆。"""
    style: dict = {}
    hole = chart._chartSpace.find(".//" + qn("c:holeSize"))
    if "DOUGHNUT" in str(chart.chart_type):
        value = int(hole.get("val", "50")) if hole is not None else 50
        style["innerRadius"] = round(max(10, min(90, value)) / 100, 2)
    colors: dict[int, str] = {}
    for dpt in series._element.findall(qn("c:dPt")):
        idx = dpt.find(qn("c:idx"))
        clr = dpt.find(qn("c:spPr") + "/" + qn("a:solidFill") + "/" + qn("a:srgbClr"))
        if idx is not None and clr is not None:
            colors[int(idx.get("val"))] = "#" + clr.get("val").upper()
    if colors and len(colors) >= min(count, 2):
        fallback = list(colors.values())
        style["fill"] = [colors.get(i, fallback[i % len(fallback)]) for i in range(count)]
    labels = series._element.find(qn("c:dLbls"))
    if labels is None:
        for plot_tag in ("c:pieChart", "c:doughnutChart"):
            labels = chart._chartSpace.find(".//" + qn(plot_tag) + "/" + qn("c:dLbls"))
            if labels is not None:
                break
    if labels is not None:
        def flag(name):
            node = labels.find(qn(name))
            return node is not None and node.get("val", "1") in ("1", "true")
        content = ("percentage" if flag("c:showPercent") else "value" if flag("c:showVal")
                   else "category" if flag("c:showCatName") else None)
        if content:
            style["dataLabels"] = {"show": True, "content": content, "fontSize": 11}
    return style


def _ratios(values: list) -> list[float]:
    """Source lengths → ratios that sum to exactly 1 (last absorbs rounding); even split if unusable."""
    n = len(values)
    if not n:
        return []
    if any(not v or v <= 0 for v in values):
        values = [1] * n
    total = float(sum(values))
    out = [round(v / total, 4) for v in values[:-1]]
    return out + [round(1 - sum(out), 4)]


def _cell_border(tcpr, tag: str, theme_map):
    """a:lnX of a table cell → PPTD border dict, 'none' for explicit noFill, None if not set."""
    if tcpr is None:
        return None
    line = tcpr.find(qn("a:" + tag))
    if line is None:
        return None
    if line.find(qn("a:noFill")) is not None:
        return "none"
    srgb = line.find(qn("a:solidFill") + "/" + qn("a:srgbClr"))
    scheme = line.find(qn("a:solidFill") + "/" + qn("a:schemeClr"))
    color = srgb.get("val") if srgb is not None else None
    if color is None and scheme is not None:
        rgb = theme_map.get(scheme.get("val"))
        color = _hex(rgb).lstrip("#") if rgb else None
    if color is None:
        return None
    width = int(line.get("w", "12700")) / 12700
    return {"color": "#" + color.upper(), "width": round(width, 2)}


def _table_cell(cell, theme_map) -> dict:
    """Cell text plus the explicit look the original had: fill, borders, font, alignment.
    Earlier imports kept only text, so tables lost their header colour and grid (badcase 10-27 cafe)."""
    out: dict = {"text": cell.text.strip()}
    # Keep the full rectangular grid; only the visible merge origin declares its span.
    # Covered cells can themselves carry OOXML span flags, which must not become extra merges.
    if cell.is_merge_origin:
        if cell.span_height > 1:
            out["rowSpan"] = cell.span_height
        if cell.span_width > 1:
            out["colSpan"] = cell.span_width
    try:
        if "SOLID" in str(cell.fill.type):
            rgb, _ = _color_info(cell.fill.fore_color, theme_map)
            if rgb:
                out["fill"] = {"type": "solid", "color": _hex(rgb)}
    except Exception:  # noqa: BLE001
        pass
    tcpr = cell._tc.tcPr
    # Cell vertical alignment belongs to tcPr@anchor (not only text bodyPr).
    # Preserve imported padding separately so new tables keep their own defaults.
    anchor = cell.vertical_anchor
    if anchor is None:
        anchor = cell.text_frame.vertical_anchor
    vertical = "middle" if "MIDDLE" in str(anchor) else "bottom" if "BOTTOM" in str(anchor) else "top"
    out["sourceCell"] = {"marginLeft": Emu(cell.margin_left).pt, "marginRight": Emu(cell.margin_right).pt,
                         "marginTop": Emu(cell.margin_top).pt, "marginBottom": Emu(cell.margin_bottom).pt,
                         "verticalAnchor": vertical}
    borders = [_cell_border(tcpr, tag, theme_map) for tag in ("lnT", "lnR", "lnB", "lnL")]
    if any(b is not None for b in borders):
        out["border"] = borders          # None = unset here; resolved against neighbours in _table_element
    for paragraph in cell.text_frame.paragraphs:
        run = next((r for r in paragraph.runs if r.text.strip()), None)
        if run is None:
            continue
        if run.font.size:
            out["fontSize"] = round(run.font.size.pt, 1)
        if run.font.bold:
            out["bold"] = True
        rgb, _ = _color_info(run.font.color, theme_map)
        if rgb:
            out["color"] = _hex(rgb)
        if run.font.name:
            out["fontFamily"] = run.font.name
        horizontal = _alignment(paragraph.alignment)
        out["align"] = [horizontal, vertical]
        break
    return out


def _table_element(shape, theme_map=None) -> dict | None:
    try:
        tbl = shape.table
        theme_map = theme_map or {}
        rows = [[_table_cell(cell, theme_map) for cell in row.cells] for row in tbl.rows]
        ncols = max((len(r) for r in rows), default=0)
        if not rows or not ncols:
            return None
        # PowerPoint draws a shared edge from either neighbour; PPTD cells own all four edges.
        if any(cell.get("border") for row in rows for cell in row):
            for row in rows:
                for cell in row:
                    cell.setdefault("border", [None] * 4)
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                edges = cell.get("border")
                if edges is None:
                    continue
                if edges[3] is None and c and rows[r][c - 1].get("border"):
                    edges[3] = rows[r][c - 1]["border"][1]
                if edges[0] is None and r and c < len(rows[r - 1]) and rows[r - 1][c].get("border"):
                    edges[0] = rows[r - 1][c]["border"][2]
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                edges = cell.get("border")
                if edges is None:
                    continue
                if edges[1] is None and c + 1 < len(row) and row[c + 1].get("border"):
                    edges[1] = row[c + 1]["border"][3]
                if edges[2] is None and r + 1 < len(rows) and c < len(rows[r + 1]) and rows[r + 1][c].get("border"):
                    edges[2] = rows[r + 1][c]["border"][0]
                cell["border"] = [e if e is not None else "none" for e in edges]
        # check 硬约束：rowHeights 与行数一致且总和恰为 1（末行吸收舍入）；比例沿用原表
        col_w = _ratios([int(c.width or 0) for c in tbl.columns]) if len(tbl.columns) == ncols \
            else _ratios([1] * ncols)
        row_h = _ratios([int(r.height or 0) for r in tbl.rows])
        table_style = tbl._tbl.tblPr.find(qn("a:tableStyleId"))
        return {"rows": rows, "columnWidths": col_w, "rowHeights": row_h,
                "sourceTableStyle": table_style.text if table_style is not None else None}
    except Exception:  # noqa: BLE001
        return None


def _line_points(shape) -> str:
    """Connector path in a 1x1 box honouring flips and elbows. Every line used to become "0,0 1,1",
    so elbow connectors turned into diagonals and right-to-left arrows pointed the wrong way
    (badcase 10-27: the 否 branch of a decision flowchart)."""
    prst = _prst_geom(shape) or ""
    xfrm = shape._element.find(".//" + qn("a:xfrm"))
    flip_h = xfrm is not None and xfrm.get("flipH") in ("1", "true")
    flip_v = xfrm is not None and xfrm.get("flipV") in ("1", "true")
    if prst == "bentConnector2":
        points = [(0, 0), (1, 0), (1, 1)]
    elif prst.startswith("bentConnector"):
        try:
            mid = float(shape.adjustments[0]) if len(shape.adjustments) else 0.5
        except Exception:  # noqa: BLE001
            mid = 0.5
        points = [(0, 0), (mid, 0), (mid, 1), (1, 1)]
    else:
        points = [(0, 0), (1, 1)]
    points = [((1 - x) if flip_h else x, (1 - y) if flip_v else y) for x, y in points]
    return " ".join(f"{round(x, 4):g},{round(y, 4):g}" for x, y in points)


def _custom_geometry_xml(geometry) -> str:
    """A custom geometry is self-contained DrawingML: guides, handles and paths, without relationships."""
    from lxml import etree

    namespace = "http://schemas.openxmlformats.org/drawingml/2006/main"
    if geometry.tag != f"{{{namespace}}}custGeom" or geometry.find(qn("a:pathLst")) is None:
        raise ValueError("custom geometry has no path list")
    for node in geometry.iter():
        if not isinstance(node.tag, str) or not node.tag.startswith(f"{{{namespace}}}"):
            raise ValueError("custom geometry contains unsupported external markup")
        if any(key.startswith("{") for key in node.attrib):
            raise ValueError("custom geometry contains external/namespaced attributes")
    clone = etree.fromstring(etree.tostring(geometry))
    etree.cleanup_namespaces(clone)
    return etree.tostring(clone, encoding="unicode", with_tail=False)


def _custom_line_geometry(shape, geometry, bounds) -> dict | None:
    """Express an unfilled, open moveTo/lnTo path as a line without losing its intermediate vertices.
    Other custom geometry stays native via customGeometry rather than being approximated as a rect."""
    import math

    sppr = shape._element.find(qn("p:spPr"))
    if sppr is None or sppr.find(qn("a:noFill")) is None:
        return None
    paths = geometry.findall(qn("a:pathLst") + "/" + qn("a:path"))
    if len(paths) != 1 or paths[0].get("stroke", "1") in ("0", "false"):
        return None
    path = paths[0]
    try:
        view_w, view_h = float(path.get("w", "0")), float(path.get("h", "0"))
        if not all(math.isfinite(v) and v > 0 for v in (view_w, view_h)):
            return None
        points = []
        for index, command in enumerate(path):
            if command.tag != qn("a:moveTo" if index == 0 else "a:lnTo"):
                return None                  # multiple subpaths, curves and closed shapes stay native
            point = command.find(qn("a:pt"))
            if point is None:
                return None
            x, y = float(point.get("x", "")) / view_w, float(point.get("y", "")) / view_h
            if not math.isfinite(x) or not math.isfinite(y):
                return None
            points.append((x, y))
    except (ValueError, TypeError, ZeroDivisionError):
        return None                          # formula coordinates can still be preserved natively
    if len(points) < 2:
        return None
    xfrm = sppr.find(qn("a:xfrm"))
    flip_h = xfrm is not None and xfrm.get("flipH") in ("1", "true")
    flip_v = xfrm is not None and xfrm.get("flipV") in ("1", "true")
    points = [(1 - x if flip_h else x, 1 - y if flip_v else y) for x, y in points]
    if shape.rotation:
        # The renderer emits one connector per segment. Bake rotation around the WHOLE path's
        # centre into coordinates; rotating each segment separately would break an elbow apart.
        angle = math.radians(float(shape.rotation))
        cosine, sine = math.cos(angle), math.sin(angle)
        left, top, width, height = bounds
        def rotate(x, y):
            dx, dy = (x - .5) * width, (y - .5) * height
            return left + width / 2 + dx * cosine - dy * sine, top + height / 2 + dx * sine + dy * cosine
        corners = [rotate(x, y) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]
        rotated = [rotate(x, y) for x, y in points]
        x0, y0 = min(x for x, _ in corners), min(y for _, y in corners)
        width = max(x for x, _ in corners) - x0
        height = max(y for _, y in corners) - y0
        if width <= 0 or height <= 0:
            return None
        bounds = [round(v, 6) for v in (x0, y0, width, height)]
        points = [((x - x0) / width, (y - y0) / height) for x, y in rotated]
    return {"bounds": bounds, "viewBox": [1, 1],
            "points": " ".join(f"{x:.8g},{y:.8g}" for x, y in points)}


def _line_border(shape, theme_map) -> dict:
    line = shape._element.find(".//" + qn("a:ln"))
    if line is not None and line.find(qn("a:noFill")) is not None:
        return {"style": "none", "width": 0}
    color, _ = _color_info(shape.line.color, theme_map)
    width = shape.line.width
    border = {"color": _rgb_hex(color) or "#000000", "width": round(width.pt, 2) if width else 1,
              "opacity": _opacity(shape.line.fill)}
    dash = line.find(qn("a:prstDash")) if line is not None else None
    if dash is not None:
        preset = dash.get("val", "solid")
        border["style"] = "dot" if "dot" in preset.lower() and "dash" not in preset.lower() else (
            "dash" if "dash" in preset.lower() else "solid")
    return border


_ARROW_TYPES = {"triangle": "triangle", "arrow": "arrow", "stealth": "arrow", "diamond": "diamond", "oval": "oval"}
# Flowchart presets drawn with the nearest PPTD shape; a decision used to fall back to rect and lose its meaning.
_FLOWCHART_EQUIV = {"flowChartDecision": "diamond", "flowChartProcess": "rect", "flowChartAlternateProcess": "roundRect",
                    "flowChartTerminator": "roundRect", "flowChartConnector": "ellipse",
                    "flowChartInputOutput": "parallelogram", "flowChartPreparation": "hexagon"}


def _line_arrows(shape) -> dict:
    ln = shape._element.find(".//" + qn("a:ln"))
    out = {}
    if ln is None:
        return out
    for tag, key in (("a:headEnd", "startArrow"), ("a:tailEnd", "endArrow")):
        node = ln.find(qn(tag))
        kind = _ARROW_TYPES.get(node.get("type", "none")) if node is not None else None
        if kind:
            out[key] = kind
    return out


def _convert_slide(slide, page_no: int, theme_map, sx: float, sy: float,
                   drops: list, out_dir: Path | None = None) -> dict:
    elements: list[dict] = []
    counter = [0]

    def _bounds(shape) -> list[float]:
        return [round(Emu(shape.left).pt * sx, 1),
                round(Emu(shape.top).pt * sy, 1),
                round(Emu(shape.width).pt * sx, 1),
                round(Emu(shape.height).pt * sy, 1)]

    def text_element(shape, eid, bounds, content):
        el = {"elementType": "text", "elementId": eid, "bounds": bounds, "content": content}
        if shape.rotation:
            el["rotation"] = float(shape.rotation)
        return el

    def walk(shapes, prefix="e", skip_placeholders=False):
        for shape in shapes:
            if skip_placeholders and getattr(shape, "is_placeholder", False):
                continue  # 版式/母版占位符不直接显示；幻灯片自身的占位符已在 slide.shapes 中
            counter[0] += 1
            eid = f"{prefix}{counter[0]}"
            try:
                b = _bounds(shape)
            except Exception:  # noqa: BLE001
                drops.append({"page": page_no, "what": getattr(
                    shape, "name", "?"), "reason": "无坐标"})
                continue
            if getattr(shape, "has_chart", False) and shape.has_chart:
                chart, err = _chart_element(shape)
                if chart:
                    elements.append({"elementType": "chart", "elementId": eid,
                                     "bounds": b, **chart})
                else:
                    drops.append({"page": page_no, "what": "chart",
                                  "reason": err})
                continue
            if getattr(shape, "has_table", False) and shape.has_table:
                tbl = _table_element(shape, theme_map)
                if tbl:
                    elements.append({"elementType": "table", "elementId": eid,
                                     "bounds": b, **tbl})
                continue
            stype = str(getattr(shape, "shape_type", ""))
            if "PICTURE" in stype and out_dir is not None:
                image = shape.image
                rel = f"media/p{page_no:02d}-{counter[0]}.{image.ext}"
                (out_dir / "media").mkdir(exist_ok=True)
                (out_dir / rel).write_bytes(image.blob)
                element = {"elementType": "image", "elementId": eid, "bounds": b,
                           "src": rel, "fit": {"mode": "fill"}}
                crop = {key: round(float(getattr(shape, f"crop_{key}", 0) or 0), 5)
                        for key in ("left", "right", "top", "bottom")}
                if any(crop.values()):
                    # Keep the source crop exactly; dropping it made photos look distorted and led the
                    # agent to discard them as "decorative" (v1.3 edit replay e15: 19 photos → 0).
                    element["crop"] = crop
                sppr = shape._element.spPr
                geometry = sppr.find(qn("a:custGeom"))
                if geometry is None:
                    geometry = sppr.find(qn("a:prstGeom"))
                if geometry is not None and (geometry.tag == qn("a:custGeom") or geometry.get("prst") != "rect"):
                    try:
                        if geometry.tag == qn("a:custGeom"):
                            element["sourceImageGeometry"] = _custom_geometry_xml(geometry)
                        else:
                            from lxml import etree
                            namespace = "http://schemas.openxmlformats.org/drawingml/2006/main"
                            if any(not isinstance(node.tag, str) or not node.tag.startswith(f"{{{namespace}}}")
                                   or any(key.startswith("{") for key in node.attrib) for node in geometry.iter()):
                                raise ValueError("picture geometry contains external markup")
                            clone = etree.fromstring(etree.tostring(geometry))
                            etree.cleanup_namespaces(clone)
                            element["sourceImageGeometry"] = etree.tostring(clone, encoding="unicode", with_tail=False)
                        xfrm = sppr.find(qn("a:xfrm"))
                        if xfrm is not None:
                            for key in ("flipH", "flipV"):
                                if xfrm.get(key) in ("1", "true"):
                                    element[key] = True
                        if shape.rotation:
                            element["rotation"] = float(shape.rotation)
                    except ValueError as exc:
                        drops.append({"page": page_no, "what": eid,
                                      "reason": f"图片裁剪几何无法保留: {exc}"})
                elements.append(element)
                continue
            if "PICTURE" in stype or "MEDIA" in stype:
                drops.append({"page": page_no, "what": "图片/媒体",
                              "reason": "无媒体管线，跳过"})
                continue
            if "GROUP" in stype:
                try:
                    walk(shape.shapes, prefix, skip_placeholders)  # 递归拍平（坐标近似：直接用子形状坐标）
                except Exception:  # noqa: BLE001
                    drops.append({"page": page_no, "what": "group",
                                  "reason": "组递归失败"})
                continue
            custom = shape._element.find(qn("p:spPr") + "/" + qn("a:custGeom"))
            custom_xml = None
            if custom is not None:
                try:
                    custom_xml = _custom_geometry_xml(custom)
                except ValueError as exc:
                    drops.append({"page": page_no, "what": eid, "reason": f"自定义几何无法保留: {exc}"})
                    content = _text_content(shape, theme_map)
                    if content:
                        elements.append(text_element(shape, eid, b, content))
                    continue
                if not _text_content(shape, theme_map):
                    geometry = _custom_line_geometry(shape, custom, b)
                    if geometry is not None:
                        line = {"elementType": "line", "elementId": eid, **geometry,
                                "border": _line_border(shape, theme_map), **_line_arrows(shape)}
                        elements.append(line)
                        continue
            if "LINE" in stype or "CONNECTOR" in stype or _prst_geom(shape) in ("line", "straightConnector1"):
                try:
                    line = {
                        "elementType": "line", "elementId": eid, "bounds": b,
                        "viewBox": [1, 1], "points": _line_points(shape),
                        "border": _line_border(shape, theme_map)}
                    line.update(_line_arrows(shape))
                    if shape.rotation:
                        line["rotation"] = float(shape.rotation)
                    elements.append(line)
                except Exception:  # noqa: BLE001
                    drops.append({"page": page_no, "what": "line",
                                  "reason": "读取失败"})
                continue
            content = _text_content(shape, theme_map)
            fill_rgb, _, _ = _fill_rgb(shape, theme_map)
            gradient = None
            try:
                gradient = _shape_gradient(shape, theme_map)
            except (ValueError, TypeError) as exc:
                drops.append({"page": page_no, "what": eid, "reason": f"渐变填充无法保留: {exc}"})
            prst = _prst_geom(shape)
            if skip_placeholders and content:
                # 母版/版式文字不进入逐页文字清单，复制会被内容保真检查判为新增；只继承视觉装饰
                drops.append({"page": page_no, "what": f"{prefix}{counter[0]}",
                              "reason": "母版/版式上的文字未复制到页面，如需显示请手动加回"})
                content = None
                if fill_rgb is None and gradient is None:
                    continue
            is_text_box = not custom_xml and ("TEXT_BOX" in stype or prst in (None, "rect"))
            if content and (is_text_box and fill_rgb is None and gradient is None):
                elements.append(text_element(shape, eid, b, content))
                continue
            if content or fill_rgb is not None or gradient is not None or custom_xml:
                el = {"elementType": "shape", "elementId": eid, "bounds": b,
                      "shapeName": _FLOWCHART_EQUIV.get(prst, prst) or "rect"}
                if custom_xml:
                    el["customGeometry"] = custom_xml
                    el.update(_line_arrows(shape))
                    xfrm = shape._element.find(qn("p:spPr") + "/" + qn("a:xfrm"))
                    if xfrm is not None:
                        for key in ("flipH", "flipV"):
                            if xfrm.get(key) in ("1", "true"):
                                el[key] = True
                if el["shapeName"] not in SHAPE_NAMES and el["shapeName"] not in SHAPE_ALIASES:
                    drops.append({"page": page_no, "what": eid, "reason": f"形状{prst}暂不支持，降为rect"})
                    el["shapeName"] = "rect"
                el["sourceBounds"] = list(b)
                if len(shape.adjustments):
                    el["adjustments"] = list(shape.adjustments)
                if fill_rgb:
                    el["fill"] = {"type": "solid", "color": _hex(fill_rgb), "opacity": _opacity(shape.fill)}
                elif gradient is not None:
                    el["fill"] = gradient
                try:
                    if custom_xml:
                        el["border"] = _line_border(shape, theme_map)
                    else:
                        rgb, _ = _color_info(shape.line.color, theme_map)
                        if rgb:
                            el["border"] = {"color": _hex(rgb), "width": shape.line.width.pt if shape.line.width else 1,
                                            "opacity": _opacity(shape.line.fill)}
                except (AttributeError, TypeError):
                    pass
                if shape.rotation:
                    el["rotation"] = float(shape.rotation)
                if content:
                    el["content"] = content
                elements.append(el)
            # 既无文本又无填充的形状（纯装饰线框等）静默跳过，不记 drops

    # 母版/版式上的可见装饰（插画、色带、Logo）在原稿中显示，但不在 slide.shapes 里；
    # 旧转换器只遍历 slide.shapes，导致“扩页/换风格后丢失原背景素材”。
    for source, prefix in _inherited_sources(slide):
        walk(source.shapes, prefix, skip_placeholders=True)
    walk(slide.shapes)
    page = {"elements": elements}
    background = _background(slide, page_no, theme_map, drops, out_dir)
    if background:
        page["background"] = background
    # Preserve existing notes without creating a notes part on slides that had none.
    # Adding new speaker notes and retaining source notes are distinct operations.
    if slide.has_notes_slide:
        notes_frame = slide.notes_slide.notes_text_frame
        if notes_frame is not None and notes_frame.text:
            page["notes"] = notes_frame.text
    return page


def _shows_master_shapes(element) -> bool:
    return element.get("showMasterSp", "1") not in ("0", "false")


def _inherited_sources(slide) -> list:
    """Master then layout, honouring showMasterSp on slide and layout."""
    if not _shows_master_shapes(slide._element):
        return []
    layout = slide.slide_layout
    sources = []
    if _shows_master_shapes(layout._element):
        sources.append((layout.slide_master, "m"))
    sources.append((layout, "l"))
    return sources


def _background(slide, page_no: int, theme_map, drops: list, out_dir: Path | None) -> dict | None:
    """Resolve the effective background: slide, else layout, else master.

    Picture fills are exported to media/ instead of being silently dropped; fills this
    format cannot express are reported in drops so the agent can restore them."""
    layout = slide.slide_layout
    for owner, label in ((slide, "slide"), (layout, "layout"), (layout.slide_master, "master")):
        bg = owner._element.find(qn("p:cSld") + "/" + qn("p:bg"))
        if bg is None:
            continue
        bgpr = bg.find(qn("p:bgPr"))
        if bgpr is None:
            # p:bgRef：主题背景样式引用，常见为纯色；无法精确解析时上报
            rgb, _, _ = _fill_rgb(owner.background, theme_map) if hasattr(owner, "background") else (None, None, None)
            if rgb:
                return {"type": "solid", "color": _hex(rgb)}
            drops.append({"page": page_no, "what": f"{label} background",
                          "reason": "主题背景样式引用(bgRef)未能解析，请对照原稿恢复背景"})
            return None
        blip = bgpr.find(qn("a:blipFill") + "/" + qn("a:blip"))
        if blip is not None:
            rid = blip.get(qn("r:embed"))
            if out_dir is None or not rid:
                drops.append({"page": page_no, "what": f"{label} background", "reason": "图片背景无法导出"})
                return None
            part = owner.part.related_part(rid)
            ext = Path(str(part.partname)).suffix.lstrip(".") or "png"
            rel = f"media/bg-p{page_no:02d}.{ext}"
            (out_dir / "media").mkdir(exist_ok=True)
            (out_dir / rel).write_bytes(part.blob)
            return {"type": "image", "src": rel, "fit": {"mode": "cover"}}
        if bgpr.find(qn("a:gradFill")) is not None:
            stops = []
            for gs in bgpr.findall(".//" + qn("a:gs")):
                clr = gs.find(qn("a:srgbClr"))
                if clr is not None:
                    stops.append({"color": "#" + clr.get("val").upper(),
                                  "position": int(gs.get("pos", "0")) / 100000})
            if len(stops) >= 2:
                return {"type": "gradient", "stops": stops}
            drops.append({"page": page_no, "what": f"{label} background",
                          "reason": "渐变背景使用主题色，未精确保留"})
            return None
        rgb, _, _ = _fill_rgb(owner.background, theme_map)
        if rgb:
            return {"type": "solid", "color": _hex(rgb), "opacity": _opacity(owner.background.fill)}
        if bgpr.find(qn("a:noFill")) is None:
            drops.append({"page": page_no, "what": f"{label} background",
                          "reason": "背景填充类型（如图案）未保留，请对照原稿"})
        return None
    return None


def convert_pptx(pptx_path: str | Path, out_dir: str | Path,
                 palette: dict | None = None) -> dict:
    """转换入口。返回 {"project": 目录, "pages": 页数, "drops": [...]}。"""
    from .diagnostics import design_system
    pptx_path = Path(pptx_path)
    out = Path(out_dir)
    (out / "pages").mkdir(parents=True, exist_ok=True)
    theme_map = _load_theme_map(pptx_path)
    prs = Presentation(str(pptx_path))
    src_w, src_h = Emu(prs.slide_width).pt, Emu(prs.slide_height).pt
    canvas = (src_w, src_h)
    sx, sy = 1.0, 1.0
    drops: list[dict] = []
    page_files = []
    for pno, slide in enumerate(prs.slides, 1):
        doc = _convert_slide(slide, pno, theme_map, sx, sy, drops, out)
        rel = f"pages/{pno:02d}.page"
        (out / rel).write_text(yaml.safe_dump(doc, allow_unicode=True,
                                              sort_keys=False),
                               encoding="utf-8")
        page_files.append(rel)
    design = design_system(pptx_path)
    manifest = {
        "version": "v2", "title": pptx_path.stem, "size": list(canvas),
        "theme": {"colors": palette or design["palette"],
                  "textStyles": {"body": {"fontSize": 12, "color": "$ink",
                                          "lineHeight": 1.5}}},
        "totalPages": len(page_files), "pages": page_files,
    }
    (out / "deck.pptd").write_text(yaml.safe_dump(manifest, allow_unicode=True,
                                                  sort_keys=False),
                                   encoding="utf-8")
    (out / "convert-report.json").write_text(
        json.dumps({"pages": len(page_files), "drops": drops},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    return {"project": str(out), "pages": len(page_files), "drops": drops}
