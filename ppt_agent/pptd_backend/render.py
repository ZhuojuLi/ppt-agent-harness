#!/usr/bin/env python3
"""Primitive-only local PPTD -> native PPTX renderer.

No slide archetypes, cards, dashboards, timelines or layout APIs live here.
The model supplies final bounds in each .page file; this module only maps the
seven PPTD primitives to python-pptx objects.
"""
from __future__ import annotations

import copy

import html
import json
import os
import re
import subprocess
import urllib.request
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from PIL import Image
from lxml import etree
from pptx import Presentation
from pptx.chart.data import ChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION, XL_TICK_LABEL_POSITION
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Emu, Pt

HERE = Path(__file__).resolve().parent
FA_BUNDLE = HERE / "fontawesome.all.min.js"
from .pptd import IGNORABLE_CODES, Project, SHAPE_ALIASES, check_project, load_project, resolve_color, resolve_text_style, table_spans  # noqa: E402


PT2EMU = 12700


def _emu(value: float) -> Emu:
    return Emu(int(round(float(value) * PT2EMU)))


# 背景/线/面板/文字类 token 不做系列色：取到 bg 会让柱/扇区与底色同色隐形（v1.1 饼图反馈）
_NON_SERIES_TOKENS = ("background", "bg", "stroke", "line", "panel", "paper", "surface",
                      "card", "divider", "ink", "text", "muted", "white", "black")


def _luminance(hex_color: str) -> float:
    r, g, b = (int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in (r, g, b)]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast_ratio(hex_a: str, hex_b: str) -> float:
    la, lb = sorted((_luminance(hex_a), _luminance(hex_b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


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


def _rgb(value: Any, theme: dict, default: str = "#000000") -> RGBColor:
    return RGBColor.from_string(resolve_color(value, theme, default).lstrip("#"))


def _no_theme_effect(shape) -> None:
    """python-pptx 默认 p:style 引用 effectRef idx=1（主题阴影）；LibreOffice/Office 会给
    细线和面板画出投影，hairline 变成模糊灰条。显式颜色已写在 spPr，这里只关掉效果引用。"""
    style = shape._element.find(qn("p:style"))
    if style is not None:
        effect = style.find(qn("a:effectRef"))
        if effect is not None:
            effect.set("idx", "0")


def _tag(shapes: list, element_id: str) -> None:
    for idx, shape in enumerate(shapes):
        shape.name = f"PPTD:{element_id}:{idx}"


def _fill(target, fill: dict | None, theme: dict) -> None:
    if not fill or not isinstance(fill, dict):
        target.fill.background(); return
    kind = fill.get("type", "solid")
    if kind == "solid":
        target.fill.solid(); target.fill.fore_color.rgb = _rgb(fill.get("color"), theme)
        opacity = fill.get("opacity")
        if opacity is not None and float(opacity) < 1:
            # 模板半透明填充：写入 OOXML alpha（float 0-1 → 千分比）
            srgb = target.fill._xPr.find(qn("a:solidFill")).find(qn("a:srgbClr"))
            alpha = OxmlElement("a:alpha")
            alpha.set("val", str(int(float(opacity) * 100000)))
            srgb.append(alpha)
    elif kind == "gradient" and fill.get("stops"):
        if "sourceGradientXml" in fill:
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            gradient = etree.fromstring(str(fill["sourceGradientXml"]).encode("utf-8"), parser)
            namespace = "http://schemas.openxmlformats.org/drawingml/2006/main"
            if gradient.tag != qn("a:gradFill") or gradient.getroottree().docinfo.doctype:
                raise ValueError("sourceGradientXml must be an a:gradFill element without a document type")
            if any(not isinstance(node.tag, str) or not node.tag.startswith(f"{{{namespace}}}")
                   or any(key.startswith("{") for key in node.attrib) for node in gradient.iter()):
                raise ValueError("sourceGradientXml must not contain external markup or entity references")
            native_stops = gradient.findall(qn("a:gsLst") + "/" + qn("a:gs"))
            stops = fill["stops"]
            if len(native_stops) != len(stops):
                raise ValueError("source gradient stop count must match fill.stops")
            for native, source in zip(native_stops, stops):
                color = next((node for node in native if node.tag in {qn("a:srgbClr"), qn("a:schemeClr"),
                                                                     qn("a:sysClr")}), None)
                if color is None:
                    raise ValueError("source gradient stop color is unsupported")
                if color.tag != qn("a:srgbClr"):
                    resolved = OxmlElement("a:srgbClr")
                    for child in list(color):
                        resolved.append(child)
                    native.replace(color, resolved)
                    color = resolved
                color.set("val", resolve_color(source.get("color"), theme).lstrip("#"))
                if "position" in source:
                    native.set("pos", str(round(float(source["position"]) * 100000)))
                if "opacity" in source:
                    opacity = round(float(source["opacity"]) * 100000)
                    alpha = color.find(qn("a:alpha"))
                    if alpha is not None:
                        alpha.set("val", str(opacity))
                    elif opacity != 100000:
                        alpha = OxmlElement("a:alpha"); alpha.set("val", str(opacity)); color.append(alpha)
            # Obtain the right shape/cell/background fill parent from python-pptx,
            # then replace only the gradient. Original angle/path/tile attributes
            # remain native, while canonical stops drive subsequent theme edits.
            target.fill.gradient()
            parent = target.fill._xPr
            previous = parent.find(qn("a:gradFill"))
            parent.replace(previous, gradient)
            return
        target.fill.gradient()
        stops = fill.get("stops", [])
        gs_list = target.fill._xPr.find(qn("a:gradFill")).find(qn("a:gsLst"))
        native = gs_list.findall(qn("a:gs"))
        # Up to 4 stops (python-pptx starts with 2): clone the last stop for extra ones.
        while len(native) < min(len(stops), 4):
            clone = copy.deepcopy(native[-1]); gs_list.append(clone); native.append(clone)
        for idx, stop in enumerate(target.fill.gradient_stops):
            source = stops[min(idx, len(stops) - 1)]
            stop.color.rgb = _rgb(source.get("color"), theme)
            if source.get("position") is not None:
                stop.position = float(source["position"])
            elif len(stops) > 1:
                stop.position = idx / (len(target.fill.gradient_stops) - 1)
            if source.get("opacity") is not None and float(source["opacity"]) < 1:
                color = native[idx].find(qn("a:srgbClr"))
                for old_alpha in color.findall(qn("a:alpha")):
                    color.remove(old_alpha)
                alpha = OxmlElement("a:alpha"); alpha.set("val", str(int(float(source["opacity"]) * 100000)))
                color.append(alpha)
        if fill.get("angle") is not None:
            target.fill.gradient_angle = float(fill["angle"]) % 360
    else:
        target.fill.background()


def _line(shape, border: dict | None, theme: dict) -> None:
    if (not border
            or border.get("style") in ("none", "hidden")
            or border.get("type") in ("none", "hidden")
            or border.get("color") in (None, "", "none", "transparent")
            or border.get("width") == 0):
        shape.line.fill.background(); return
    shape.line.color.rgb = _rgb(border.get("color"), theme)
    if border.get("opacity") is not None and float(border["opacity"]) < 1:
        color = shape.line.fill._xPr.find(qn("a:solidFill")).find(qn("a:srgbClr"))
        alpha = OxmlElement("a:alpha")
        alpha.set("val", str(round(float(border["opacity"]) * 100000)))
        color.append(alpha)
    shape.line.width = Pt(float(border.get("width", 1) or 1))
    dash = str(border.get("style", "solid"))
    shape.line.dash_style = {
        "dash": MSO_LINE_DASH_STYLE.DASH,
        "dot": MSO_LINE_DASH_STYLE.ROUND_DOT,
        "solid": MSO_LINE_DASH_STYLE.SOLID,
    }.get(dash, MSO_LINE_DASH_STYLE.SOLID)


def _shape_type(name: str):
    shapes = {
        "rect": MSO_SHAPE.RECTANGLE, "roundRect": MSO_SHAPE.ROUNDED_RECTANGLE,
        "ellipse": MSO_SHAPE.OVAL, "triangle": MSO_SHAPE.ISOSCELES_TRIANGLE,
        "diamond": MSO_SHAPE.DIAMOND, "chevron": MSO_SHAPE.CHEVRON,
        "rightArrow": MSO_SHAPE.RIGHT_ARROW, "donut": MSO_SHAPE.DONUT,
        "star5": MSO_SHAPE.STAR_5_POINT, "hexagon": MSO_SHAPE.HEXAGON,
        "pentagon": MSO_SHAPE.PENTAGON, "parallelogram": MSO_SHAPE.PARALLELOGRAM,
    }
    key = SHAPE_ALIASES.get(str(name), str(name))
    if key not in shapes:
        # v1.3 永不 crash：未知 shapeName 降级矩形（gate 已报可 retry 的
        # unsupported_shape_name；走到这里是兜底，不是默认路径）。
        return MSO_SHAPE.RECTANGLE
    return shapes[key]


def _plain_text(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(?:p|li)>", "\n", text, flags=re.I)
    text = re.sub(r"<li[^>]*>", "• ", text, flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def _font_name(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("ea") or value.get("latin")
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "Noto Sans CJK SC").split(",")[0].strip()


def _align(value: Any) -> tuple[PP_ALIGN, MSO_ANCHOR]:
    if not isinstance(value, list):
        value = [value or "left", "top"]
    horizontal = {"center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT,
                  "justify": PP_ALIGN.JUSTIFY, "distributed": PP_ALIGN.DISTRIBUTE}.get(
                      str(value[0]).lower(), PP_ALIGN.LEFT)
    vertical = {"middle": MSO_ANCHOR.MIDDLE, "bottom": MSO_ANCHOR.BOTTOM}.get(
        str(value[1] if len(value) > 1 else "top").lower(), MSO_ANCHOR.TOP)
    return horizontal, vertical


def _text(slide, element: dict, project: Project) -> list:
    x, y, w, h = element["bounds"]
    shape = slide.shapes.add_textbox(_emu(x), _emu(y), _emu(w), _emu(h))
    content = element.get("content", {})
    if content.get("paragraphs"):
        _rich_text(shape, content, project)
        if element.get("rotation"):
            shape.rotation = float(element["rotation"])
        return [shape]
    _simple_text(shape, content, project)
    if element.get("rotation"):
        shape.rotation = float(element["rotation"])
    return [shape]


def _simple_text(shape, content, project):
    """Render concise PPTD text in an existing text box or native edit shape."""
    style = resolve_text_style(content, project.manifest.get("theme", {}))
    tf = shape.text_frame; tf.clear(); tf.word_wrap = bool(style.get("wrap", True))
    if not tf.word_wrap:
        # 不换行 + spAutoFit 时 LibreOffice 以框中心收缩，左对齐标题会被渲染成居中
        tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Pt(0)
    horizontal, vertical = _align(style.get("align"))
    tf.vertical_anchor = vertical
    lines = _plain_text(content.get("text", "")).splitlines() or [""]
    for idx, line in enumerate(lines):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.alignment = horizontal
        p.line_spacing = float(style.get("lineHeight", 1.0) or 1.0)
        run = p.add_run(); run.text = line
        run.font.name = _font_name(style.get("fontFamily"))
        run.font.size = Pt(float(style.get("fontSize", 18) or 18))
        run.font.bold = bool(style.get("bold", False)); run.font.italic = bool(style.get("italic", False))
        run.font.color.rgb = _rgb(style.get("color"), project.manifest.get("theme", {}))
        ea = run._r.get_or_add_rPr().find(qn("a:ea"))
        if ea is None:
            from pptx.oxml.xmlchemy import OxmlElement
            ea = OxmlElement("a:ea"); run._r.get_or_add_rPr().append(ea)
        ea.set("typeface", _font_name(style.get("fontFamily")))
        if style.get("letterSpacing"):
            run._r.get_or_add_rPr().set("spc", str(int(float(style["letterSpacing"]) * 100)))


def _rich_text(shape, content, project):
    """Imported text retains paragraph/run formatting and native shape text geometry.

    Existing simple creation text continues through _text's original implementation.
    """
    theme = project.manifest.get("theme", {})
    base = resolve_text_style(content, theme)
    frame = content.get("frame", {})
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = bool(frame.get("wrap", True))
    for key, attr in (("marginLeft", "margin_left"), ("marginRight", "margin_right"),
                      ("marginTop", "margin_top"), ("marginBottom", "margin_bottom")):
        setattr(tf, attr, Pt(float(frame.get(key, 0))))
    _, vertical = _align(base.get("align"))
    tf.vertical_anchor = vertical
    tf.auto_size = MSO_AUTO_SIZE(int(frame["autoSize"])) if "autoSize" in frame else None
    for index, paragraph in enumerate(content["paragraphs"]):
        p = tf.paragraphs[0] if index == 0 else tf.add_paragraph()
        p.alignment = {"center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}.get(paragraph.get("align"), PP_ALIGN.LEFT)
        p.line_spacing = (Pt(float(paragraph["lineSpacingPt"])) if "lineSpacingPt" in paragraph
                          else float(paragraph.get("lineHeight", base.get("lineHeight", 1.0))))
        for key, attr in (("spaceBefore", "space_before"), ("spaceAfter", "space_after")):
            if key in paragraph:
                setattr(p, attr, Pt(float(paragraph[key])))
        for source in paragraph.get("runs", []):
            if source.get("break"):
                p.add_line_break()
                continue
            style = {**base, **source}
            run = p.add_run()
            run.text = str(source.get("text", ""))
            run.font.size = Pt(float(style.get("fontSize", 18)))
            run.font.name = _font_name(style.get("fontFamily"))
            run.font.bold = bool(style.get("bold", False))
            run.font.italic = bool(style.get("italic", False))
            run.font.underline = bool(style.get("underline", False))
            run.font.color.rgb = _rgb(style.get("color"), theme)
            ea = OxmlElement("a:ea")
            ea.set("typeface", _font_name(style.get("fontFamily")))
            run._r.get_or_add_rPr().append(ea)


def _shape(slide, element: dict, project: Project) -> list:
    x, y, w, h = element["bounds"]
    shape_kind = _shape_type(str(element.get("shapeName", "rect")))
    shape = slide.shapes.add_shape(shape_kind, _emu(x), _emu(y), _emu(w), _emu(h))
    if "customGeometry" in element:
        # Imported filled freeforms (for example checkmarks) remain editable geometry,
        # rather than silently becoming the preset rectangle used to allocate the shape.
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        geometry = etree.fromstring(str(element["customGeometry"]).encode("utf-8"), parser)
        if geometry.tag != qn("a:custGeom") or geometry.getroottree().docinfo.doctype:
            raise ValueError("customGeometry must be an a:custGeom element without a document type")
        if any(not isinstance(node.tag, str) for node in geometry.iter()):
            raise ValueError("customGeometry must not contain entity references or processing instructions")
        sppr = shape._element.spPr
        preset = sppr.find(qn("a:prstGeom"))
        index = sppr.index(preset) if preset is not None else 1
        if preset is not None:
            sppr.remove(preset)
        sppr.insert(index, geometry)
        for key in ("flipH", "flipV"):
            if key in element:
                sppr.get_or_add_xfrm().set(key, "1" if element[key] else "0")
    theme = project.manifest.get("theme", {})
    _fill(shape, element.get("fill"), theme); _line(shape, element.get("border"), theme)
    if "customGeometry" in element:
        for key, tag in (("startArrow", "a:headEnd"), ("endArrow", "a:tailEnd")):
            if element.get(key) in {"triangle", "arrow", "diamond", "oval", "stealth"}:
                arrow = OxmlElement(tag)
                arrow.set("type", element[key])
                shape._element.spPr.get_or_add_ln().append(arrow)
    shape.shadow.inherit = False
    _no_theme_effect(shape)
    if "sourceBounds" in element:
        style = shape._element.find(qn("p:style"))
        if style is not None:
            shape._element.remove(style)
    raw_adj = list(element.get("adjustments") or [])
    if shape_kind == MSO_SHAPE.ROUNDED_RECTANGLE and not element.get("sourceBounds"):
        short = max(1.0, min(float(w), float(h)))
        if raw_adj:
            # OOXML roundRect adjustment is a normalized [0.0, 0.5] fraction of min(w, h).
            # Models often write 5/6/12/50 thinking percentage (5%..50%) or raw OOXML 5000..50000,
            # which otherwise clamps to 0.5 and turns large cards into ugly full-circle capsules.
            norm = []
            for idx, v in enumerate(raw_adj):
                fv = float(v)
                if idx == 0:
                    if fv > 50.0:
                        fv = fv / 100000.0
                    elif fv > 0.5:
                        fv = fv / 100.0
                    fv = max(0.0, min(0.5, fv))
                norm.append(fv)
            raw_adj = norm
        elif element.get("cornerRadius") is not None:
            raw_adj = [max(0.0, min(0.5, float(element["cornerRadius"]) / short))]
        elif short >= 48.0:
            raw_adj = [min(0.08, 6.0 / short)]
    for index, value in enumerate(raw_adj):
        if index < len(shape.adjustments):
            shape.adjustments[index] = float(value)
    if element.get("fill", {}).get("sourceGradientXml") and element.get("adjustments"):
        # The regular setter truncates some float guides by one unit (14117
        # becomes 14116). Retain exact source integer precision on this import
        # path while still allowing canonical adjustments to be edited.
        preset = shape._element.spPr.find(qn("a:prstGeom"))
        guides = preset.findall(qn("a:avLst") + "/" + qn("a:gd")) if preset is not None else []
        for index, guide in enumerate(guides):
            if index < len(element.get("adjustments", [])):
                guide.set("fmla", f"val {round(float(element['adjustments'][index]) * 100000)}")
    if element.get("content", {}).get("paragraphs"):
        _rich_text(shape, element["content"], project)
    elif getattr(project, "_edit_shape_text", False) and element.get("content", {}).get("text"):
        # opt31 flow edits used valid concise shape text. Previously it passed checks but vanished in PPTX,
        # forcing the model to split every node into a shape and a separate text box after rendering.
        # Keep the text in its native shape; imported rich text and frozen creation retain their paths.
        _simple_text(shape, element["content"], project)
    if element.get("rotation"):
        shape.rotation = float(element["rotation"])
    return [shape]


def _points(value: str) -> list[tuple[float, float]]:
    points = []
    for part in str(value).split():
        x, y = part.split(",", 1); points.append((float(x), float(y)))
    return points


def _line_surface_bg(project: Project, theme: dict) -> str:
    page = getattr(project, "_current_page", None)
    if isinstance(page, dict):
        bg = page.get("background")
        if isinstance(bg, dict) and bg.get("color"):
            return resolve_color(bg["color"], theme, "#FFFFFF")
        if isinstance(bg, str) and bg:
            return resolve_color(bg, theme, "#FFFFFF")
    if "bg" in (theme.get("colors") or {}):
        return resolve_color("$bg", theme, "#FFFFFF")
    return "#FFFFFF"


def _ensure_visible_line_color(color_val: Any, surface_bg: str, theme: dict, is_arrow: bool) -> str:
    is_dark = _luminance(surface_bg) < 0.30
    fallback = "#94A3B8" if is_dark else "#475569"
    if not color_val or str(color_val).strip().lower() in ("none", "transparent"):
        return fallback
    hex_c = resolve_color(color_val, theme, fallback)
    min_ratio = 4.5 if (is_arrow and is_dark) else (3.5 if is_arrow else (3.5 if is_dark else 1.5))
    if _contrast_ratio(hex_c, surface_bg) >= min_ratio:
        return hex_c
    import colorsys
    r, g, b = (int(hex_c[i:i + 2], 16) / 255 for i in (1, 3, 5))
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    step = 0.06 if is_dark else -0.06
    for _ in range(14):
        l = max(0.08, min(0.92, l + step))
        nr, ng, nb = colorsys.hls_to_rgb(h, l, s)
        cand = f"#{round(nr * 255):02X}{round(ng * 255):02X}{round(nb * 255):02X}"
        if _contrast_ratio(cand, surface_bg) >= min_ratio:
            return cand
    return "#CBD5E1" if is_dark else "#334155"


def _line_element(slide, element: dict, project: Project) -> list:
    x, y, w, h = element["bounds"]
    view_w, view_h = element.get("viewBox", [1, 1])
    points = _points(element.get("points", "0,0 1,1"))
    theme = project.manifest.get("theme", {})
    surface_bg = _line_surface_bg(project, theme)
    # Honor border, line, stroke, dict-style, and top-level color/width aliases so connectors never silently turn #000000.
    raw_spec = (element.get("border") or element.get("line") or element.get("stroke")
                or (element.get("style") if isinstance(element.get("style"), dict) else None) or {})
    spec = dict(raw_spec) if isinstance(raw_spec, dict) else {}
    for k in ("color", "width", "style", "opacity"):
        if k not in spec and k in element and not isinstance(element[k], dict):
            spec[k] = element[k]
    is_arrow = bool(element.get("connect") or element.get("startArrow") or element.get("endArrow"))
    spec["color"] = _ensure_visible_line_color(spec.get("color"), surface_bg, theme, is_arrow)
    width = float(spec.get("width", 1.5 if is_arrow else 1) or (1.5 if is_arrow else 1))
    if is_arrow and width < 1.25:
        width = 1.25
    spec["width"] = width
    connectors = []
    for idx, (start, end) in enumerate(zip(points, points[1:])):
        x1, y1 = x + start[0] / view_w * w, y + start[1] / view_h * h
        x2, y2 = x + end[0] / view_w * w, y + end[1] / view_h * h
        connector = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, _emu(x1), _emu(y1),
                                               _emu(x2), _emu(y2))
        _line(connector, spec, theme)
        _no_theme_effect(connector)
        if element.get("rotation"):
            connector.rotation = float(element["rotation"])
        for key, tag, enabled in (("startArrow", "a:headEnd", idx == 0),
                                  ("endArrow", "a:tailEnd", idx == len(points) - 2)):
            if enabled and element.get(key) in {"triangle", "arrow", "diamond", "oval", "stealth"}:
                arrow = OxmlElement(tag); arrow.set("type", element[key])
                connector._element.spPr.get_or_add_ln().append(arrow)
        connectors.append(connector)
    return connectors


def _image_path(src: str, project: Project) -> tuple[str, NamedTemporaryFile | None]:
    if src.startswith(("http://", "https://")):
        temp = NamedTemporaryFile(prefix="pptd-image-", suffix=Path(src).suffix or ".png",
                                  delete=False)
        temp.write(urllib.request.urlopen(src, timeout=45).read()); temp.close()
        return temp.name, temp
    return str((project.root / src).resolve()), None


def _image_geometry(picture, element: dict):
    """Keep imported photo masks editable without touching ordinary image output."""
    if "sourceImageGeometry" not in element:
        return picture
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    geometry = etree.fromstring(str(element["sourceImageGeometry"]).encode("utf-8"), parser)
    namespace = "http://schemas.openxmlformats.org/drawingml/2006/main"
    if geometry.tag not in {qn("a:prstGeom"), qn("a:custGeom")} or geometry.getroottree().docinfo.doctype:
        raise ValueError("sourceImageGeometry must be an a:prstGeom/a:custGeom element without a document type")
    if any(not isinstance(node.tag, str) or not node.tag.startswith(f"{{{namespace}}}")
           or any(key.startswith("{") for key in node.attrib) for node in geometry.iter()):
        raise ValueError("sourceImageGeometry must not contain external markup or entity references")
    if geometry.tag == qn("a:custGeom") and geometry.find(qn("a:pathLst")) is None:
        raise ValueError("sourceImageGeometry custom geometry needs a path list")
    sppr = picture._element.spPr
    old = sppr.find(qn("a:prstGeom"))
    if old is None:
        old = sppr.find(qn("a:custGeom"))
    index = sppr.index(old) if old is not None else 1
    if old is not None:
        sppr.remove(old)
    sppr.insert(index, geometry)
    for key in ("flipH", "flipV"):
        if key in element:
            sppr.get_or_add_xfrm().set(key, "1" if element[key] else "0")
    if element.get("rotation"):
        picture.rotation = float(element["rotation"])
    return picture


def _image(slide, element: dict, project: Project) -> list:
    x, y, w, h = element["bounds"]
    path, temp = _image_path(str(element["src"]), project)
    try:
        with Image.open(path) as image:
            iw, ih = image.size
        mode = str((element.get("fit") or {}).get("mode", "cover"))
        crop = element.get("crop") if isinstance(element.get("crop"), dict) else None
        if crop:
            # Explicit source crop (fractions of the image removed per side), as imported from PPTX.
            picture = slide.shapes.add_picture(path, _emu(x), _emu(y), _emu(w), _emu(h))
            for side in ("left", "right", "top", "bottom"):
                setattr(picture, f"crop_{side}", float(crop.get(side, 0) or 0))
            return [_image_geometry(picture, element)]
        if mode == "fill":
            picture = slide.shapes.add_picture(path, _emu(x), _emu(y), _emu(w), _emu(h))
        elif mode == "contain":
            scale = min(w / iw, h / ih); pw, ph = iw * scale, ih * scale
            picture = slide.shapes.add_picture(path, _emu(x + (w - pw) / 2),
                                               _emu(y + (h - ph) / 2), _emu(pw), _emu(ph))
        else:
            picture = slide.shapes.add_picture(path, _emu(x), _emu(y), _emu(w), _emu(h))
            target, source = w / h, iw / ih
            if source > target:
                shown = target / source; picture.crop_left = picture.crop_right = (1 - shown) / 2
            else:
                shown = source / target; picture.crop_top = picture.crop_bottom = (1 - shown) / 2
        return [_image_geometry(picture, element)]
    finally:
        if temp:
            try:
                os.unlink(temp.name)
            except OSError:
                pass


_ICON_ALIASES = {
    # PPTD v2 documents Font Awesome 7 names; the bundled offline library is
    # FA5.  These aliases keep common v7 names deterministic and offline.
    "shield-halved": "shield-alt",
    "triangle-exclamation": "exclamation-triangle",
    "circle-exclamation": "exclamation-circle",
    "magnifying-glass": "search",
    "chart-column": "chart-bar",
    "people-group": "users",
    "location-dot": "map-marker-alt",
}


def _icon_definition(name: str) -> tuple[int, int, str]:
    if not FA_BUNDLE.is_file():
        raise FileNotFoundError(f"Font Awesome bundle not found: {FA_BUNDLE}")
    name = _ICON_ALIASES.get(name, name)
    bundle = FA_BUNDLE.read_text(encoding="utf-8")
    pattern = (r'(?:"' + re.escape(name) + r'"|(?<![\w-])' + re.escape(name)
               + r'):\[(\d+),(\d+),\[[^\]]*\],"[0-9a-f]+","([^"]+)"\]')
    matches = list(re.finditer(pattern, bundle))
    if not matches:
        raise ValueError(f"unsupported offline Font Awesome icon: {name}")
    match = matches[-1]
    return int(match.group(1)), int(match.group(2)), match.group(3)


def _icon_png(name: str, color: str, pixels: int = 512) -> str:
    """Rasterize the exact bundled Font Awesome path without a web service."""
    from reportlab.graphics import renderPDF
    from reportlab.graphics.shapes import Drawing, Group
    from reportlab.graphics.svgpath import SvgPath
    from reportlab.lib.colors import HexColor

    width, height, path_data = _icon_definition(name)
    scale = pixels / max(width, height)
    drawing = Drawing(pixels, pixels)
    group = Group()
    path = SvgPath(path_data)
    path.fillColor = HexColor(color); path.strokeColor = None
    group.add(path)
    # Font Awesome path 数据是 SVG 惯例 y 轴向下，reportlab 画布 y 轴向上，
    # 需要垂直翻转（旧版缺翻转，所有图标渲染成上下颠倒）。
    # transform=(a,b,c,d,e,f)：x'=a*x+c*y+e，y'=b*x+d*y+f。
    group.transform = (scale, 0, 0, -scale,
                       (pixels - scale * width) / 2,
                       (pixels + scale * height) / 2)
    drawing.add(group)
    pdf = NamedTemporaryFile(prefix="pptd-icon-", suffix=".pdf", delete=False)
    png = NamedTemporaryFile(prefix="pptd-icon-", suffix=".png", delete=False)
    pdf.close(); png.close(); os.unlink(png.name)
    try:
        renderPDF.drawToFile(drawing, pdf.name)
        completed = subprocess.run(
            ["pdftocairo", "-png", "-transp", "-singlefile", "-r", "72",
             pdf.name, png.name[:-4]], capture_output=True, text=True,
            timeout=30, check=False)
        if completed.returncode != 0 or not Path(png.name).is_file():
            raise RuntimeError(f"Font Awesome raster failed: {completed.stderr[-400:]}")
        return png.name
    finally:
        try:
            os.unlink(pdf.name)
        except OSError:
            pass


def _icon(slide, element: dict, project: Project) -> list:
    x, y, w, h = element["bounds"]
    name = str(element.get("iconName", "fas:circle")).split(":")[-1]
    theme = project.manifest.get("theme", {})
    fill = element.get("fill") or {"type": "solid", "color": "$primary"}
    if fill.get("type", "solid") != "solid":
        raise ValueError("icon renderer currently requires a solid fill")
    color = resolve_color(fill.get("color"), theme)
    path = _icon_png(name, color)
    try:
        picture = slide.shapes.add_picture(path, _emu(x), _emu(y), _emu(w), _emu(h))
        if element.get("rotation"):
            picture.rotation = float(element["rotation"])
        return [picture]
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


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


def _fit_font(family: str | None, bold: bool, cjk: bool):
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
    import re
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


def _chart(slide, element: dict, project: Project) -> list:
    data = element["data"]; cols = data["cols"]; rows = data["rows"]
    index = {name: idx for idx, name in enumerate(cols)}
    series = element["series"]; first = series[0]; kind = first["type"]
    encode = first["encode"]
    if kind == "pie":
        enum = XL_CHART_TYPE.DOUGHNUT if float(first.get("innerRadius", 0) or 0) > 0 else XL_CHART_TYPE.PIE
        cat_col, val_col = encode["category"], encode["value"]
    elif kind == "radar":
        enum = XL_CHART_TYPE.RADAR_MARKERS; cat_col, val_col = encode["category"], encode["y"]
    elif kind == "line":
        enum = XL_CHART_TYPE.LINE_MARKERS; cat_col, val_col = encode["x"], encode["y"]
    else:
        horizontal = (element.get("yAxis", {}).get("type") == "category"
                      or (rows and isinstance(rows[0][index[encode["y"]]], str)
                          and isinstance(rows[0][index[encode["x"]]], (float, int))))
        enum = XL_CHART_TYPE.BAR_CLUSTERED if horizontal else XL_CHART_TYPE.COLUMN_CLUSTERED
        cat_col, val_col = (encode["y"], encode["x"]) if horizontal else (encode["x"], encode["y"])
    chart_data = ChartData(); chart_data.categories = [str(row[index[cat_col]]) for row in rows]
    for item in series:
        enc = item["encode"]
        value_key = "value" if item["type"] == "pie" else ("x" if kind == "bar" and horizontal else "y")
        values = [float(row[index[enc[value_key]]]) if row[index[enc[value_key]]] is not None else None for row in rows]
        chart_data.add_series(str(item.get("name", enc[value_key])), values)
    x, y, w, h = element["bounds"]
    graphic = slide.shapes.add_chart(enum, _emu(x), _emu(y), _emu(w), _emu(h), chart_data)
    chart = graphic.chart; theme = project.manifest.get("theme", {})
    surface_bg = _chart_surface_bg(element, getattr(project, "_current_page", None), theme)
    fg_primary, fg_muted, grid_color = _chart_text_colors(surface_bg, theme)
    chart.font.name = "Noto Sans CJK SC"; chart.font.size = Pt(12)
    chart.font.color.rgb = _rgb(fg_primary, theme)
    sppr = chart._chartSpace.find(qn("c:spPr"))
    if sppr is None:
        sppr = OxmlElement("c:spPr"); chart._chartSpace.append(sppr)
    sppr.append(OxmlElement("a:noFill"))
    border = OxmlElement("a:ln"); border.append(OxmlElement("a:noFill")); sppr.append(border)
    chart.has_title = bool(element.get("title"))
    if chart.has_title:
        title_cfg = element["title"] if isinstance(element["title"], dict) else {}
        chart.chart_title.text_frame.text = (element["title"] if isinstance(element["title"], str)
                                             else title_cfg.get("text", ""))
        title_color = title_cfg.get("color") or fg_primary
        for para in chart.chart_title.text_frame.paragraphs:
            para.font.name = "Noto Sans CJK SC"
            para.font.size = Pt(float(title_cfg.get("fontSize", 13)))
            para.font.bold = bool(title_cfg.get("bold", True))
            para.font.color.rgb = _rgb(title_color, theme)
    default_legend = (kind == "pie" or len(series) > 1)
    legend = element.get("legend", default_legend)
    chart.has_legend = legend is not False and (not isinstance(legend, dict) or legend.get("show", True))
    if chart.has_legend:
        config = legend if isinstance(legend, dict) else {}
        chart.legend.position = {"top": XL_LEGEND_POSITION.TOP, "left": XL_LEGEND_POSITION.LEFT,
                                 "right": XL_LEGEND_POSITION.RIGHT}.get(config.get("position"), XL_LEGEND_POSITION.BOTTOM)
        chart.legend.include_in_layout = False
        chart.legend.font.name = "Noto Sans CJK SC"
        chart.legend.font.size = Pt(float(config.get("fontSize", 11)))
        chart.legend.font.color.rgb = _rgb(config.get("color") or fg_primary, theme)
    # 系列取色 fallback：优先 graph_* 图表色板；按 dict 序裸取会把
    # background（#F6F7FC）当第二系列色——x01 p4 白柱在白卡上不可见
    # （fable 复审 A3 残留）。background/stroke/line 类 token 永不做系列色
    colors = (element.get("colors") if isinstance(element.get("colors"), list) and element.get("colors")
              else _chart_palette(theme, surface_bg))
    for s_idx, series_obj in enumerate(chart.series):
        s_cfg = series[s_idx] if s_idx < len(series) else {}
        if kind in {"line", "radar"}:
            requested = s_cfg.get("lineColor") or s_cfg.get("color") or s_cfg.get("fillColor") or s_cfg.get("fill")
        else:
            requested = s_cfg.get("fill") or s_cfg.get("fillColor") or s_cfg.get("color")
        if kind == "pie":
            # 饼/环：一个系列多个类别，必须按类别（point）着色并用底色边分隔扇区；
            # 按系列着色会得到一个同色实心圆（v1.1 反馈：预算占比饼图不可读）。
            explicit_list = isinstance(requested, list) and bool(requested)
            point_colors = requested if explicit_list else (
                s_cfg.get("colors") if isinstance(s_cfg.get("colors"), list) else colors)
            for p_idx, point in enumerate(series_obj.points):
                raw_hex = resolve_color(point_colors[p_idx % len(point_colors)], theme)
                final_hex = raw_hex if explicit_list else _visible_series_color(raw_hex, surface_bg)
                point.format.fill.solid(); point.format.fill.fore_color.rgb = _rgb(final_hex, theme)
                point.format.line.color.rgb = _rgb(surface_bg, theme, "#FFFFFF")
                point.format.line.width = Pt(1.5)
            continue
        raw_series = resolve_color(requested if isinstance(requested, str) else colors[s_idx % len(colors)], theme)
        final_series = raw_series if isinstance(requested, str) else _visible_series_color(raw_series, surface_bg)
        series_obj.format.fill.solid(); series_obj.format.fill.fore_color.rgb = _rgb(final_series, theme)
        if kind in {"line", "radar"}:
            # 多系列折线异色（codex 三审：x04 双线都落 $primary 同色不可辨）
            series_obj.format.line.color.rgb = _rgb(final_series, theme)
            series_obj.format.line.width = Pt(float(series[s_idx].get("width", 2)))
        else:
            series_obj.format.line.fill.background()
    plot = chart.plots[0]
    if kind == "pie":
        plot.vary_by_categories = True
    is_doughnut = kind == "pie" and float(first.get("innerRadius", 0) or 0) > 0
    if is_doughnut:
        # python-pptx 没有 hole_size 属性（旧代码赋值是静默空操作），直接写 c:holeSize
        hole = plot._element.find(qn("c:holeSize"))
        if hole is None:
            hole = OxmlElement("c:holeSize"); plot._element.append(hole)
        hole.set("val", str(max(10, min(90, round(float(first["innerRadius"]) * 100)))))
    labels = first.get("dataLabels") or element.get("dataLabels")
    if kind == "pie" and labels is None:
        # 饼/环默认显示百分比，否则只有图例、读不出占比
        labels = {"show": True, "content": "percentage", "fontSize": 11}
    if isinstance(labels, dict) and labels.get("show", False):
        plot.has_data_labels = True
        plot.data_labels.font.name = "Noto Sans CJK SC"
        plot.data_labels.font.size = Pt(float(labels.get("fontSize", 11) if isinstance(labels, dict) else 11))
        label_color = labels.get("color") or fg_primary
        plot.data_labels.font.color.rgb = _rgb(label_color, theme)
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
        axis_pairs = [(chart.category_axis, "yAxis" if kind == "bar" and horizontal else "xAxis"),
                      (chart.value_axis, "xAxis" if kind == "bar" and horizontal else "yAxis")]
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
    return [graphic]


RENDERERS = {"text": _text, "shape": _shape, "line": _line_element,
             "image": _image, "icon": _icon, "table": _table, "chart": _chart}


def _background(slide, page: dict, project: Project, size: list[float]) -> None:
    background = page.get("background") or {"type": "solid", "color": "#FFFFFF"}
    theme = project.manifest.get("theme", {})
    if background.get("type", "solid") == "solid":
        slide.background.fill.solid(); slide.background.fill.fore_color.rgb = _rgb(
            background.get("color"), theme, "#FFFFFF")
    elif background.get("type") == "image":
        _tag(_image(slide, {"elementId": "background", "elementType": "image",
                            "bounds": [0, 0, *size], "src": background["src"],
                            "fit": background.get("fit", {"mode": "cover"})}, project),
             "background")
    else:
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, _emu(size[0]), _emu(size[1]))
        _fill(shape, background, theme); shape.line.fill.background(); shape.name = "PPTD:background:0"
        _no_theme_effect(shape)


def render(project: Project, output: str, pages: list[int] | None = None,
           ignore_codes: frozenset | set | None = None, *, page_labels_only=False, cell_anchor=False,
           shape_text=False) -> dict:
    # 【ppt-skill-agent 适配】ignore_codes 参数替代旧管线对
    # render_module.check_project 的 monkeypatch 绕过；默认 None 时行为与
    # 旧版逐字一致（仅豁免 IGNORABLE_CODES）。
    skip = set(IGNORABLE_CODES if ignore_codes is None else ignore_codes)
    check = check_project(project, page_labels_only=page_labels_only)
    if not check["ok"]:
        # v1.3：deck 级页码不变量（IGNORABLE_CODES，单一权威源在 pptd.py）对
        # 单页嫁接工程结构性误报，过滤后再判；其余 error 照常阻断。
        errors = [i for i in check.get("issues", [])
                  if i.get("level") == "error"
                  and i.get("code") not in skip]
        if errors:
            raise ValueError(f"PPTD check failed with {len(errors)} error(s)")
    project._edit_cell_anchor = cell_anchor
    project._edit_shape_text = shape_text
    size = project.manifest["size"]
    prs = Presentation(); prs.slide_width = _emu(size[0]); prs.slide_height = _emu(size[1])
    selected = set(pages or range(1, len(project.pages) + 1))
    built, failures = [], []
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if page_no not in selected: continue
        slide = prs.slides.add_slide(prs.slide_layouts[6]); _background(slide, page, project, size)
        if page.get("notes"):
            slide.notes_slide.notes_text_frame.text = str(page["notes"])
        page_count = 0
        project._current_page = page
        project._page_table_pt = _page_table_pt(page, project.manifest.get("theme", {}))
        for element in page.get("elements", []):
            try:
                shapes = RENDERERS[element["elementType"]](slide, element, project)
                _tag(shapes, str(element["elementId"])); page_count += 1
            except Exception as exc:  # noqa: BLE001
                failures.append({"page": page_no, "elementId": element.get("elementId"),
                                 "error": f"{type(exc).__name__}: {exc}"})
        built.append({"page": page_no, "elements": page_count, "shapes": len(slide.shapes)})
    if failures:
        raise RuntimeError(f"primitive render failures: {json.dumps(failures, ensure_ascii=False)}")
    target = Path(output).resolve(); target.parent.mkdir(parents=True, exist_ok=True); prs.save(target)
    reopened = Presentation(target)
    objects = {"text": 0, "table": 0, "chart": 0, "image": 0, "shape_or_line": 0}
    for slide in reopened.slides:
        for shape in slide.shapes:
            if shape.has_table:
                objects["table"] += 1
            elif shape.has_chart:
                objects["chart"] += 1
            elif shape.shape_type == 13:
                objects["image"] += 1
            elif shape.has_text_frame and shape.text:
                objects["text"] += 1
            else:
                objects["shape_or_line"] += 1
    return {"ok": True, "pptx": str(target), "slides": len(prs.slides),
            "elements": sum(x["elements"] for x in built), "pages": built,
            "editable_objects": objects}
