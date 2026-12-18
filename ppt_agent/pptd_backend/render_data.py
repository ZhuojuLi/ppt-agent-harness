"""Native editable OOXML table and chart renderers for PPTD v2."""
from __future__ import annotations

import re
from typing import Any

from pptx.chart.data import ChartData
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
from pptx.enum.text import MSO_ANCHOR
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

from .pptd import Project, resolve_color, table_spans
from .render_primitives import (
    _NON_SERIES_TOKENS,
    _align,
    _contrast_ratio,
    _emu,
    _fill,
    _font_name,
    _luminance,
    _plain_text,
    _rgb,
)


def _chart_surface_bg(element: dict, page: dict | None, theme: dict) -> str:
    """Resolve the actual background color directly behind a chart (page bg or underlying solid card)."""
    bg = "#FFFFFF"
    if isinstance(page, dict):
        pbg = page.get("background")
        if isinstance(pbg, dict):
            if pbg.get("type", "solid") == "solid" and pbg.get("color"):
                bg = resolve_color(pbg.get("color"), theme, "#FFFFFF")
            elif pbg.get("type") == "gradient" and isinstance(pbg.get("stops"), list) and pbg["stops"]:
                bg = resolve_color(pbg["stops"][0].get("color"), theme, "#FFFFFF")
        elif "bg" in (theme.get("colors") or {}):
            bg = resolve_color("$bg", theme, "#FFFFFF")
        cb = element.get("bounds")
        if isinstance(cb, list) and len(cb) == 4 and cb[2] > 0 and cb[3] > 0:
            c_area = float(cb[2]) * float(cb[3])
            for other in page.get("elements") or []:
                if other is element or (isinstance(other, dict) and other.get("elementId") == element.get("elementId")):
                    break
                if not isinstance(other, dict) or other.get("elementType") != "shape":
                    continue
                fill = other.get("fill")
                if not isinstance(fill, dict) or fill.get("type", "solid") != "solid" or not fill.get("color"):
                    continue
                if fill.get("opacity") is not None and float(fill["opacity"]) < 0.45:
                    continue
                ob = other.get("bounds")
                if not (isinstance(ob, list) and len(ob) == 4 and ob[2] > 0 and ob[3] > 0):
                    continue
                iw = min(cb[0] + cb[2], ob[0] + ob[2]) - max(cb[0], ob[0])
                ih = min(cb[1] + cb[3], ob[1] + ob[3]) - max(cb[1], ob[1])
                if iw > 0 and ih > 0 and (iw * ih) / c_area >= 0.45:
                    bg = resolve_color(fill["color"], theme, bg)
    elif "bg" in (theme.get("colors") or {}):
        bg = resolve_color("$bg", theme, "#FFFFFF")
    return bg


def _chart_text_colors(surface_bg: str, theme: dict) -> tuple[str, str, str]:
    """Return contrast-safe (primary_text, muted_text, gridline) hex colors for a chart on surface_bg."""
    is_dark = _luminance(surface_bg) < 0.35
    tc = theme.get("colors") or {}
    primary_candidates = (["$on_dark", "$alt_ink", "$ink", "#F5F7FA"] if is_dark
                          else ["$ink", "$primary", "$alt_ink", "#1A1F2B"])
    muted_candidates = (["$on_dark_muted", "$alt_muted", "$muted", "#CBD5E1"] if is_dark
                        else ["$muted", "$secondary", "$ink", "#475569"])
    fg_primary = "#F5F7FA" if is_dark else "#1A1F2B"
    for cand in primary_candidates:
        if cand.startswith("$") and cand[1:] not in tc:
            continue
        resolved = resolve_color(cand, theme, fg_primary)
        if _contrast_ratio(resolved, surface_bg) >= 4.5:
            fg_primary = resolved
            break
    fg_muted = "#CBD5E1" if is_dark else "#475569"
    for cand in muted_candidates:
        if cand.startswith("$") and cand[1:] not in tc:
            continue
        resolved = resolve_color(cand, theme, fg_muted)
        if _contrast_ratio(resolved, surface_bg) >= 4.5:
            fg_muted = resolved
            break
    grid = "#3A4556" if is_dark else "#CBD5E1"
    return fg_primary, fg_muted, grid


def _visible_series_color(color: str, surface_bg: str) -> str:
    """Shift a series fill/line color away from surface_bg only when it would nearly blend in."""
    if _contrast_ratio(color, surface_bg) >= 1.8:
        return color
    import colorsys
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    s = max(s, 0.35)
    step = 0.08 if _luminance(surface_bg) < 0.35 else -0.08
    for _ in range(10):
        l = max(0.12, min(0.88, l + step))
        nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
        cand = f"#{round(nr * 255):02X}{round(ng * 255):02X}{round(nb * 255):02X}"
        if _contrast_ratio(cand, surface_bg) >= 2.2:
            return cand
    return "#58A6FF" if _luminance(surface_bg) < 0.35 else "#2563EB"


def _chart_palette(theme: dict, surface_bg: str | None = None) -> list[str]:
    """Distinct, visible series/category colors: graph_* first, then calm primary/secondary
    theme tokens BEFORE accent so data bars don't default to alarm red, then tints/shades."""
    tc = theme.get("colors", {}) or {}
    graph = [resolve_color(v, theme) for k, v in tc.items() if str(k).startswith("graph_")]
    if graph:
        return graph
    # Order structural data colors (primary, secondary) before alert/highlight accent.
    priority = ("primary", "secondary", "accent")
    ordered_items = ([(k, tc[k]) for k in priority if k in tc]
                     + [(k, v) for k, v in tc.items() if k not in priority])
    base = []
    for key, value in ordered_items:
        lowered = str(key).lower()
        if any(token in lowered for token in _NON_SERIES_TOKENS):
            continue
        color = resolve_color(value, theme)
        lum = _luminance(color)
        # Allow rich dark primaries (e.g. #0F2744 navy, lum ~0.02) on light surfaces as long
        # as they have strong contrast against surface_bg; avoid near-white/near-bg washout.
        if surface_bg:
            usable = _contrast_ratio(color, surface_bg) >= 2.0 and lum < 0.88
        else:
            usable = 0.015 < lum < 0.85
        if usable and color not in base:
            base.append(color)
    if not base:
        base = ["#1F4E79", "#3B6EA5", "#C0662E"]
    extended = list(base)
    for factor in (1.45, 0.65):   # 同族明暗，扇区或多系列超出主题色数时补足
        for color in base:
            rgb = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
            mixed = [min(255, int(c * factor)) if factor < 1 else int(c + (255 - c) * (factor - 1)) for c in rgb]
            candidate = "#" + "".join(f"{c:02X}" for c in mixed)
            if candidate not in extended and _luminance(candidate) < 0.9:
                extended.append(candidate)
    return extended



def _cell_style(cell, style: dict, theme: dict, cell_anchor: bool = False) -> None:
    fill = style.get("fill")
    _fill(cell, fill, theme)
    cell.margin_left = cell.margin_right = Pt(4)
    cell.margin_top = cell.margin_bottom = Pt(2)
    source_cell = style.get("sourceCell")
    if isinstance(source_cell, dict):
        for key, attribute in (("marginLeft", "margin_left"), ("marginRight", "margin_right"),
                               ("marginTop", "margin_top"), ("marginBottom", "margin_bottom")):
            if key in source_cell:
                setattr(cell, attribute, Pt(float(source_cell[key])))
    tcpr = cell._tc.get_or_add_tcPr()
    border = style.get("border")
    borders = border if isinstance(border, list) else [border] * 4
    if len(borders) == 2:
        borders = borders * 2
    for tag, value in zip(("lnT", "lnR", "lnB", "lnL"), borders):
        previous = tcpr.find(qn("a:" + tag))
        if previous is not None:
            tcpr.remove(previous)
        edge = OxmlElement("a:" + tag)
        if isinstance(value, dict) and value:
            edge.set("w", str(_emu(value.get("width", 1))))
            solid = OxmlElement("a:solidFill"); color = OxmlElement("a:srgbClr")
            color.set("val", resolve_color(value.get("color"), theme).lstrip("#"))
            solid.append(color); edge.append(solid)
        else:
            # 非 dict 的 border 值（模型偶发写 "none" 等字符串，
            # c08 channel_table 实证 'str' has no 'get'）按无边框处理
            edge.append(OxmlElement("a:noFill"))
        tcpr.append(edge)
    if isinstance(source_cell, dict):
        # DrawingML requires cell borders before fill, in L/R/T/B order. Keeping
        # source ordering also prevents consumers disagreeing on shared edges.
        for index, tag in enumerate(("lnL", "lnR", "lnT", "lnB")):
            edge = tcpr.find(qn("a:" + tag))
            if edge is not None:
                tcpr.remove(edge)
                tcpr.insert(index, edge)
    tf = cell.text_frame; tf.word_wrap = True
    align, vertical = _align(style.get("align", ["left", "middle"]))
    tf.vertical_anchor = vertical
    if isinstance(source_cell, dict):
        cell.vertical_anchor = {"middle": MSO_ANCHOR.MIDDLE, "bottom": MSO_ANCHOR.BOTTOM}.get(
            source_cell.get("verticalAnchor"), MSO_ANCHOR.TOP)
    elif cell_anchor:
        # Viewers read a table cell's vertical alignment from tcPr@anchor; bodyPr@anchor alone is ignored, so
        # model-built 'middle' cells rendered top-aligned (opt27 books p8/p10 header text stuck to the band top).
        # Edit renders only: the frozen creation chain keeps its exact output.
        cell.vertical_anchor = vertical
    for p in tf.paragraphs:
        p.alignment = align
        p.line_spacing = float(style.get("lineHeight", 1.0))
        p.space_before = p.space_after = Pt(0)
        for run in p.runs:
            run.font.name = _font_name(style.get("fontFamily"))
            run.font.size = Pt(float(style.get("fontSize", 11) or 11))
            run.font.bold = bool(style.get("bold", False))
            run.font.color.rgb = _rgb(style.get("color"), theme)
            ea = OxmlElement("a:ea"); ea.set("typeface", _font_name(style.get("fontFamily")))
            run._r.get_or_add_rPr().append(ea)


FIT_MAX_PT, FIT_MIN_PT = 16.0, 10.5   # 10.5: readable floor; a table that still does not fit overflows visibly
FIT_LINE = 1.4            # rendered CJK line height per point of font size (LibreOffice, Noto/PingFang)


_FIT_FONTS: dict = {}


def _fit_font(family: str | None, bold: bool, cjk: bool) -> Any:
    """The face LibreOffice will draw with (fontconfig fallback: a CJK face for Chinese, the family's Latin
    fallback - often DejaVu, wider - for digits and letters), for measuring line breaks."""
    key = (family or "", bold, cjk)
    if key not in _FIT_FONTS:
        font = None
        try:
            import subprocess

            from PIL import ImageFont
            pattern = (family or "sans-serif") + (":lang=zh-cn" if cjk else "") + (":bold" if bold else "")
            path = subprocess.run(["fc-match", "-f", "%{file}", pattern], capture_output=True, text=True,
                                  timeout=5).stdout.strip()
            font = ImageFont.truetype(path, 100) if path else None
        except Exception:  # noqa: BLE001 - no fontconfig/PIL: fall back to the em estimate
            font = None
        _FIT_FONTS[key] = font
    return _FIT_FONTS[key]


def _wrapped_lines(text: str, size: float, avail: float, family: str | None, bold: bool) -> int:
    """Greedy line breaking like the viewer: CJK characters break anywhere, Latin words and numbers stay whole."""
    import unicodedata

    def width(token: str) -> float:
        total = 0.0
        for ch in token:
            cjk = unicodedata.east_asian_width(ch) in ("W", "F")
            font = _fit_font(family, bold, cjk)
            measured = font.getlength(ch) * size / 100 if font is not None else size * (1.0 if cjk else 0.6)
            # LibreOffice set a digit between CJK characters wider than its Latin face (opt55: "第4周前" 58pt
            # at 14pt), so Latin is never counted below 0.7em
            total += measured if cjk or ch.isspace() else max(measured, 0.7 * size)
        return total
    lines = 0
    for part in str(text).split("\n"):
        tokens = re.findall(r"[A-Za-z0-9.,:%/+\-—–_]+|\s+|.", part) or [""]
        count, used = 1, 0.0
        avail_line = avail * 0.92            # viewer metrics run a little wider than the font file
        for token in tokens:
            extra = width(token)
            if used and used + extra > avail_line and not token.isspace():
                count, used = count + 1, extra
            else:
                used += extra
            while used > avail_line:            # a word or number wider than the cell is broken by the viewer
                count, used = count + 1, used - avail_line
        lines += count
    return lines


def _table_style_of(element: dict, theme: dict) -> dict:
    style_ref = element.get("style")
    if isinstance(style_ref, str) and style_ref.startswith("$"):
        return (theme.get("tableStyles", {}) or {}).get(style_ref[1:], {}) or {}
    return style_ref if isinstance(style_ref, dict) else {}


def _page_table_pt(page: dict, theme: dict) -> float | None:
    """fit: auto tables on one page share one font size (the smallest that fits all of them): side-by-side
    tables at 14.5 and 12.5pt looked unrelated (opt55 experiment)."""
    sizes = []
    for e in page.get("elements") or []:
        if isinstance(e, dict) and e.get("elementType") == "table" and e.get("fit") == "auto":
            try:
                _, _, w, h = (float(v) for v in e["bounds"])
                sizes.append(_fit_table(e.get("rows") or [], e.get("columnWidths") or [], w, h,
                                        _table_style_of(e, theme))[0])
            except Exception:  # noqa: BLE001 - a broken table is reported by its own render
                continue
    return min(sizes) if len(sizes) > 1 else None


def _fit_table(rows: list, cols: list, w: float, h: float, table_style: dict,
               cap: float | None = None) -> tuple[float, list[float], float, float]:
    """fit: auto (compact edit tables, 11-09): one font size for the whole table and row heights that fill the
    frame, so text is as large as the frame allows and rows do not grow past bounds when rendered."""
    base = dict(table_style.get("cellStyle") or {})
    head = {**base, **(table_style.get("firstRowStyle") or {})}
    top = min(FIT_MAX_PT, cap) if cap else FIT_MAX_PT
    for size in [top - 0.5 * i for i in range(int((top - FIT_MIN_PT) * 2) + 1)]:
        lr, tb = max(4.0, 0.5 * size), max(2.0, 0.3 * size)
        heights = []
        for r, row in enumerate(rows):
            tallest, c = 1, 0
            for cell in row:
                if c >= len(cols):
                    break
                cell = cell if isinstance(cell, dict) else {"text": cell}
                look = {**(head if r == 0 else base), **cell}
                span = int(cell.get("colSpan", 1) or 1)
                avail = max(8.0, w * sum(float(v) for v in cols[c:c + span]) - 2 * lr - 3)
                lines = _wrapped_lines(cell.get("text", ""), size, avail, look.get("fontFamily"), bool(look.get("bold")))
                if int(cell.get("rowSpan", 1) or 1) == 1:
                    tallest = max(tallest, lines)
                c += 1
            heights.append(tallest * size * FIT_LINE + 2 * tb)
        if sum(heights) <= h or size == FIT_MIN_PT:
            scale = h / sum(heights) if sum(heights) < h else 1.0
            return size, [v * scale for v in heights], lr, tb
    return FIT_MIN_PT, [h / len(rows)] * len(rows), 4.0, 2.0


def _table(slide, element: dict, project: Project) -> list:
    rows = element.get("rows", []); cols = element.get("columnWidths", [])
    x, y, w, h = element["bounds"]
    graphic = slide.shapes.add_table(len(rows), len(cols), _emu(x), _emu(y), _emu(w), _emu(h))
    table = graphic.table; theme = project.manifest.get("theme", {})
    table.first_row = False; table.horz_banding = False
    if "sourceTableStyle" in element:
        # add_table injects a built-in style even for an unstyled imported table.
        # LibreOffice then changes shared-edge precedence and drops explicit
        # horizontal borders. Keep the source style identity, including no style.
        properties = table._tbl.tblPr
        for node in list(properties.findall(qn("a:tableStyleId"))):
            properties.remove(node)
        if element["sourceTableStyle"]:
            node = OxmlElement("a:tableStyleId")
            node.text = str(element["sourceTableStyle"])
            properties.append(node)
    for idx, ratio in enumerate(cols): table.columns[idx].width = _emu(w * float(ratio))
    style_ref = element.get("style")
    if isinstance(style_ref, str) and style_ref.startswith("$"):
        table_style = (theme.get("tableStyles", {}) or {}).get(style_ref[1:], {}) or {}
    elif isinstance(style_ref, dict): table_style = style_ref
    else: table_style = {}
    fit = None
    if element.get("fit") == "auto":
        fit = _fit_table(rows, cols, w, h, table_style, cap=getattr(project, "_page_table_pt", None))
        for idx, height in enumerate(fit[1]): table.rows[idx].height = _emu(height)
    else:
        for idx, ratio in enumerate(element.get("rowHeights", [])): table.rows[idx].height = _emu(h * float(ratio))
    merges, _, span_problems = table_spans(rows, len(cols))
    if span_problems:
        raise ValueError(span_problems[0][1])
    # Merge while every native cell is still empty. python-pptx otherwise moves
    # covered-cell paragraphs into the origin, adding blank lines or content.
    # The existing text/style path below then writes each source Cell once.
    for r, c, height, width in merges:
        table.cell(r, c).merge(table.cell(r + height - 1, c + width - 1))
    for r, row in enumerate(rows):
        for c, source in enumerate(row):
            if c >= len(cols): break
            source = source if isinstance(source, dict) else {"text": source}
            cell = table.cell(r, c); cell.text = _plain_text(source.get("text", ""))
            cell_style = dict(table_style.get("cellStyle", {}) or {})
            body = table_style.get("bodyStyles", []) or []
            if r > 0 and body: cell_style.update(body[(r - 1) % len(body)] or {})
            if r == 0: cell_style.update(table_style.get("firstRowStyle", {}) or {})
            cell_style.update(source)
            if fit:
                cell_style.setdefault("fontSize", fit[0])
                cell_style.setdefault("sourceCell", {"marginLeft": fit[2], "marginRight": fit[2], "marginTop": fit[3],
                                                     "marginBottom": fit[3], "verticalAnchor": "middle"})
            _cell_style(cell, cell_style, theme, getattr(project, "_edit_cell_anchor", False))
    return [graphic]


def _style_chart_series(
    chart: Any,
    series: list[dict[str, Any]],
    kind: str,
    colors: list[str],
    surface_bg: str,
    theme: dict[str, Any],
) -> None:
    for s_idx, series_obj in enumerate(chart.series):
        s_cfg = series[s_idx] if s_idx < len(series) else {}
        if kind in {"line", "radar"}:
            requested = s_cfg.get("lineColor") or s_cfg.get("color") or s_cfg.get("fillColor") or s_cfg.get("fill")
        else:
            requested = s_cfg.get("fill") or s_cfg.get("fillColor") or s_cfg.get("color")
        if kind == "pie":
            explicit_list = isinstance(requested, list) and bool(requested)
            point_colors = requested if explicit_list else (s_cfg.get("colors") if isinstance(s_cfg.get("colors"), list) else colors)
            for p_idx, point in enumerate(series_obj.points):
                raw_hex = resolve_color(point_colors[p_idx % len(point_colors)], theme)
                final_hex = raw_hex if explicit_list else _visible_series_color(raw_hex, surface_bg)
                point.format.fill.solid()
                point.format.fill.fore_color.rgb = _rgb(final_hex, theme)
                point.format.line.color.rgb = _rgb(surface_bg, theme, "#FFFFFF")
                point.format.line.width = Pt(1.5)
            continue
        raw_series = resolve_color(requested if isinstance(requested, str) else colors[s_idx % len(colors)], theme)
        final_series = raw_series if isinstance(requested, str) else _visible_series_color(raw_series, surface_bg)
        series_obj.format.fill.solid()
        series_obj.format.fill.fore_color.rgb = _rgb(final_series, theme)
        if kind in {"line", "radar"}:
            series_obj.format.line.color.rgb = _rgb(final_series, theme)
            series_obj.format.line.width = Pt(float(series[s_idx].get("width", 2)))
        else:
            series_obj.format.line.fill.background()


def _style_chart_labels_and_axes(
    chart: Any,
    element: dict[str, Any],
    first: dict[str, Any],
    kind: str,
    horizontal: bool,
    fg_primary: str,
    fg_muted: str,
    grid_color: str,
    theme: dict[str, Any],
) -> None:
    plot = chart.plots[0]
    if kind == "pie":
        plot.vary_by_categories = True
    is_doughnut = kind == "pie" and float(first.get("innerRadius", 0) or 0) > 0
    if is_doughnut:
        hole = plot._element.find(qn("c:holeSize"))
        if hole is None:
            hole = OxmlElement("c:holeSize")
            plot._element.append(hole)
        hole.set("val", str(max(10, min(90, round(float(first["innerRadius"]) * 100)))))
    labels = first.get("dataLabels") or element.get("dataLabels")
    if kind == "pie" and labels is None:
        labels = {"show": True, "content": "percentage", "fontSize": 11}
    if isinstance(labels, dict) and labels.get("show", False):
        plot.has_data_labels = True
        plot.data_labels.font.name = "Noto Sans CJK SC"
        plot.data_labels.font.size = Pt(float(labels.get("fontSize", 11)))
        plot.data_labels.font.color.rgb = _rgb(labels.get("color") or fg_primary, theme)
        if kind == "bar" or (kind == "pie" and not is_doughnut):
            try:
                plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
            except ValueError:
                pass
        content = labels.get("content", "value")
        plot.data_labels.show_value = content == "value"
        plot.data_labels.show_percentage = content == "percentage"
        plot.data_labels.show_category_name = content == "category"
        plot.data_labels.show_legend_key = False
        if labels.get("numberFormat"):
            plot.data_labels.number_format = labels["numberFormat"]
    if kind in {"bar", "line"}:
        axis_pairs = [
            (chart.category_axis, "yAxis" if kind == "bar" and horizontal else "xAxis"),
            (chart.value_axis, "xAxis" if kind == "bar" and horizontal else "yAxis"),
        ]
        for axis, key in axis_pairs:
            config = element.get(key, {})
            axis.visible = config.get("show", True)
            axis.has_major_gridlines = bool(config.get("gridLine", False))
            if axis.has_major_gridlines:
                axis.major_gridlines.format.line.color.rgb = _rgb(grid_color, theme)
                axis.major_gridlines.format.line.width = Pt(0.5)
            label = config.get("label", {})
            if label is False:
                axis.tick_label_position = XL_TICK_LABEL_POSITION.NONE
            else:
                label = label if isinstance(label, dict) else {}
                axis.tick_labels.font.name = "Noto Sans CJK SC"
                axis.tick_labels.font.size = Pt(float(label.get("fontSize", 11)))
                axis.tick_labels.font.color.rgb = _rgb(label.get("color") or fg_muted, theme)
                if label.get("numberFormat"):
                    axis.tick_labels.number_format = label["numberFormat"]
            if config.get("axisLine", True) is False:
                axis.format.line.fill.background()
            else:
                axis.format.line.color.rgb = _rgb(grid_color, theme)
            axis.reverse_order = bool(config.get("reverse", False))
            for field, attr in (("min", "minimum_scale"), ("max", "maximum_scale")):
                if field in config and hasattr(axis, attr):
                    setattr(axis, attr, float(config[field]))


def _chart(slide: Any, element: dict[str, Any], project: Project) -> list[Any]:
    data = element["data"]
    cols, rows = data["cols"], data["rows"]
    index = {name: idx for idx, name in enumerate(cols)}
    series = element["series"]
    first = series[0]
    kind = first["type"]
    encode = first["encode"]
    horizontal = False
    if kind == "pie":
        enum = XL_CHART_TYPE.DOUGHNUT if float(first.get("innerRadius", 0) or 0) > 0 else XL_CHART_TYPE.PIE
        cat_col = encode["category"]
    elif kind == "radar":
        enum = XL_CHART_TYPE.RADAR_MARKERS
        cat_col = encode["category"]
    elif kind == "line":
        enum = XL_CHART_TYPE.LINE_MARKERS
        cat_col = encode["x"]
    else:
        horizontal = element.get("yAxis", {}).get("type") == "category" or (
            bool(rows) and isinstance(rows[0][index[encode["y"]]], str) and isinstance(rows[0][index[encode["x"]]], (float, int))
        )
        enum = XL_CHART_TYPE.BAR_CLUSTERED if horizontal else XL_CHART_TYPE.COLUMN_CLUSTERED
        cat_col = encode["y"] if horizontal else encode["x"]
    chart_data = ChartData()
    chart_data.categories = [str(row[index[cat_col]]) for row in rows]
    for item in series:
        enc = item["encode"]
        value_key = "value" if item["type"] == "pie" else ("x" if kind == "bar" and horizontal else "y")
        values = [float(row[index[enc[value_key]]]) if row[index[enc[value_key]]] is not None else None for row in rows]
        chart_data.add_series(str(item.get("name", enc[value_key])), values)
    x, y, w, h = element["bounds"]
    graphic = slide.shapes.add_chart(enum, _emu(x), _emu(y), _emu(w), _emu(h), chart_data)
    chart = graphic.chart
    theme = project.manifest.get("theme", {})
    surface_bg = _chart_surface_bg(element, getattr(project, "_current_page", None), theme)
    fg_primary, fg_muted, grid_color = _chart_text_colors(surface_bg, theme)
    chart.font.name = "Noto Sans CJK SC"
    chart.font.size = Pt(12)
    chart.font.color.rgb = _rgb(fg_primary, theme)
    sppr = chart._chartSpace.find(qn("c:spPr"))
    if sppr is None:
        sppr = OxmlElement("c:spPr")
        chart._chartSpace.append(sppr)
    sppr.append(OxmlElement("a:noFill"))
    border = OxmlElement("a:ln")
    border.append(OxmlElement("a:noFill"))
    sppr.append(border)
    chart.has_title = bool(element.get("title"))
    if chart.has_title:
        title_cfg = element["title"] if isinstance(element["title"], dict) else {}
        chart.chart_title.text_frame.text = element["title"] if isinstance(element["title"], str) else title_cfg.get("text", "")
        for para in chart.chart_title.text_frame.paragraphs:
            para.font.name = "Noto Sans CJK SC"
            para.font.size = Pt(float(title_cfg.get("fontSize", 13)))
            para.font.bold = bool(title_cfg.get("bold", True))
            para.font.color.rgb = _rgb(title_cfg.get("color") or fg_primary, theme)
    legend = element.get("legend", kind == "pie" or len(series) > 1)
    chart.has_legend = legend is not False and (not isinstance(legend, dict) or legend.get("show", True))
    if chart.has_legend:
        cfg = legend if isinstance(legend, dict) else {}
        chart.legend.position = {
            "top": XL_LEGEND_POSITION.TOP,
            "left": XL_LEGEND_POSITION.LEFT,
            "right": XL_LEGEND_POSITION.RIGHT,
        }.get(cfg.get("position"), XL_LEGEND_POSITION.BOTTOM)
        chart.legend.include_in_layout = False
        chart.legend.font.name = "Noto Sans CJK SC"
        chart.legend.font.size = Pt(float(cfg.get("fontSize", 11)))
        chart.legend.font.color.rgb = _rgb(cfg.get("color") or fg_primary, theme)
    colors = element.get("colors") if isinstance(element.get("colors"), list) and element.get("colors") else _chart_palette(theme, surface_bg)
    _style_chart_series(chart, series, kind, colors, surface_bg, theme)
    _style_chart_labels_and_axes(chart, element, first, kind, horizontal, fg_primary, fg_muted, grid_color, theme)
    return [graphic]
