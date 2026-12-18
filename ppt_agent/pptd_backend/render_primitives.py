"""Primitive OOXML shape, text, line, and image builders for PPTD rendering."""
from __future__ import annotations

import copy
import html
import os
import re
import urllib.request
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from lxml import etree
from PIL import Image
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Emu, Pt

from .pptd import SHAPE_ALIASES, Project, resolve_color, resolve_text_style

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


def _shape_type(name: str) -> Any:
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


def _simple_text(shape, content, project) -> None:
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


def _rich_text(shape, content, project) -> None:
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


def _image_geometry(picture, element: dict) -> Any:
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

