"""pptx → PPTD v2 转换器（原生 PPTX 导入声明式 PPTD 的入口）。

最短路径版：逐 slide 把形状序列化成 .page 元素（text/shape/line/table/chart），
不支持的类型跳过并记 drops。保真纪律只有一条：文本一个字不丢。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml
from pptx import Presentation
from pptx.oxml.ns import qn
from pptx.util import Emu

from .convert_elements import (
    _ARROW_TYPES,
    _FLOWCHART_EQUIV,
    CANVAS,
    _alignment,
    _cell_border,
    _chart_element,
    _custom_geometry_xml,
    _custom_line_geometry,
    _line_arrows,
    _line_border,
    _line_points,
    _opacity,
    _pie_style,
    _ratios,
    _rgb_hex,
    _shape_gradient,
    _source_run_flags,
    _table_cell,
    _table_element,
    _text_content,
)
from .diagnostics import _color_info, _fill_rgb, _hex, _load_theme_map, _prst_geom
from .pptd import SHAPE_ALIASES, SHAPE_NAMES


def _shape_bounds(shape: Any, sx: float, sy: float) -> list[float]:
    return [
        round(Emu(shape.left).pt * sx, 1),
        round(Emu(shape.top).pt * sy, 1),
        round(Emu(shape.width).pt * sx, 1),
        round(Emu(shape.height).pt * sy, 1),
    ]


def _text_element(shape: Any, eid: str, bounds: list[float], content: dict[str, Any]) -> dict[str, Any]:
    el: dict[str, Any] = {"elementType": "text", "elementId": eid, "bounds": bounds, "content": content}
    if shape.rotation:
        el["rotation"] = float(shape.rotation)
    return el


def _convert_picture_shape(
    shape: Any,
    eid: str,
    bounds: list[float],
    page_no: int,
    idx: int,
    out_dir: Path,
    drops: list[dict[str, Any]],
) -> dict[str, Any]:
    image = shape.image
    rel = f"media/p{page_no:02d}-{idx}.{image.ext}"
    (out_dir / "media").mkdir(exist_ok=True)
    (out_dir / rel).write_bytes(image.blob)
    element: dict[str, Any] = {
        "elementType": "image",
        "elementId": eid,
        "bounds": bounds,
        "src": rel,
        "fit": {"mode": "fill"},
    }
    crop = {key: round(float(getattr(shape, f"crop_{key}", 0) or 0), 5) for key in ("left", "right", "top", "bottom")}
    if any(crop.values()):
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
                if any(
                    not isinstance(node.tag, str)
                    or not node.tag.startswith(f"{{{namespace}}}")
                    or any(key.startswith("{") for key in node.attrib)
                    for node in geometry.iter()
                ):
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
            drops.append({"page": page_no, "what": eid, "reason": f"图片裁剪几何无法保留: {exc}"})
    return element


def _build_shape_element(
    shape: Any,
    eid: str,
    b: list[float],
    page_no: int,
    prst: str | None,
    custom_xml: str | None,
    fill_rgb: Any,
    gradient: dict[str, Any] | None,
    content: dict[str, Any] | None,
    theme_map: dict[str, Any],
    drops: list[dict[str, Any]],
) -> dict[str, Any]:
    el: dict[str, Any] = {
        "elementType": "shape",
        "elementId": eid,
        "bounds": b,
        "shapeName": _FLOWCHART_EQUIV.get(prst, prst) or "rect",
    }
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
                el["border"] = {
                    "color": _hex(rgb),
                    "width": shape.line.width.pt if shape.line.width else 1,
                    "opacity": _opacity(shape.line.fill),
                }
    except (AttributeError, TypeError):
        pass
    if shape.rotation:
        el["rotation"] = float(shape.rotation)
    if content:
        el["content"] = content
    return el


def _convert_autoshape_or_line(
    shape: Any,
    eid: str,
    stype: str,
    b: list[float],
    page_no: int,
    prefix: str,
    idx: int,
    skip_placeholders: bool,
    theme_map: dict[str, Any],
    elements: list[dict[str, Any]],
    drops: list[dict[str, Any]],
) -> None:
    custom = shape._element.find(qn("p:spPr") + "/" + qn("a:custGeom"))
    custom_xml = None
    if custom is not None:
        try:
            custom_xml = _custom_geometry_xml(custom)
        except ValueError as exc:
            drops.append({"page": page_no, "what": eid, "reason": f"自定义几何无法保留: {exc}"})
            content = _text_content(shape, theme_map)
            if content:
                elements.append(_text_element(shape, eid, b, content))
            return
        if not _text_content(shape, theme_map):
            geometry = _custom_line_geometry(shape, custom, b)
            if geometry is not None:
                line = {
                    "elementType": "line",
                    "elementId": eid,
                    **geometry,
                    "border": _line_border(shape, theme_map),
                    **_line_arrows(shape),
                }
                elements.append(line)
                return
    if "LINE" in stype or "CONNECTOR" in stype or _prst_geom(shape) in ("line", "straightConnector1"):
        try:
            line = {
                "elementType": "line",
                "elementId": eid,
                "bounds": b,
                "viewBox": [1, 1],
                "points": _line_points(shape),
                "border": _line_border(shape, theme_map),
            }
            line.update(_line_arrows(shape))
            if shape.rotation:
                line["rotation"] = float(shape.rotation)
            elements.append(line)
        except Exception:  # noqa: BLE001
            drops.append({"page": page_no, "what": "line", "reason": "读取失败"})
        return
    content = _text_content(shape, theme_map)
    fill_rgb, _, _ = _fill_rgb(shape, theme_map)
    gradient = None
    try:
        gradient = _shape_gradient(shape, theme_map)
    except (ValueError, TypeError) as exc:
        drops.append({"page": page_no, "what": eid, "reason": f"渐变填充无法保留: {exc}"})
    prst = _prst_geom(shape)
    if skip_placeholders and content:
        drops.append(
            {
                "page": page_no,
                "what": f"{prefix}{idx}",
                "reason": "母版/版式上的文字未复制到页面，如需显示请手动加回",
            }
        )
        content = None
        if fill_rgb is None and gradient is None:
            return
    is_text_box = not custom_xml and ("TEXT_BOX" in stype or prst in (None, "rect"))
    if content and (is_text_box and fill_rgb is None and gradient is None):
        elements.append(_text_element(shape, eid, b, content))
        return
    if content or fill_rgb is not None or gradient is not None or custom_xml:
        elements.append(
            _build_shape_element(shape, eid, b, page_no, prst, custom_xml, fill_rgb, gradient, content, theme_map, drops)
        )


def _walk_shapes(
    shapes: Any,
    *,
    prefix: str,
    skip_placeholders: bool,
    counter: list[int],
    page_no: int,
    theme_map: dict[str, Any],
    sx: float,
    sy: float,
    out_dir: Path | None,
    elements: list[dict[str, Any]],
    drops: list[dict[str, Any]],
) -> None:
    for shape in shapes:
        if skip_placeholders and getattr(shape, "is_placeholder", False):
            continue
        counter[0] += 1
        eid = f"{prefix}{counter[0]}"
        try:
            b = _shape_bounds(shape, sx, sy)
        except Exception:  # noqa: BLE001
            drops.append({"page": page_no, "what": getattr(shape, "name", "?"), "reason": "无坐标"})
            continue
        if getattr(shape, "has_chart", False) and shape.has_chart:
            chart, err = _chart_element(shape)
            if chart:
                elements.append({"elementType": "chart", "elementId": eid, "bounds": b, **chart})
            else:
                drops.append({"page": page_no, "what": "chart", "reason": err})
            continue
        if getattr(shape, "has_table", False) and shape.has_table:
            tbl = _table_element(shape, theme_map)
            if tbl:
                elements.append({"elementType": "table", "elementId": eid, "bounds": b, **tbl})
            continue
        stype = str(getattr(shape, "shape_type", ""))
        if "PICTURE" in stype and out_dir is not None:
            elements.append(_convert_picture_shape(shape, eid, b, page_no, counter[0], out_dir, drops))
            continue
        if "PICTURE" in stype or "MEDIA" in stype:
            drops.append({"page": page_no, "what": "图片/媒体", "reason": "无媒体管线，跳过"})
            continue
        if "GROUP" in stype:
            try:
                _walk_shapes(
                    shape.shapes,
                    prefix=prefix,
                    skip_placeholders=skip_placeholders,
                    counter=counter,
                    page_no=page_no,
                    theme_map=theme_map,
                    sx=sx,
                    sy=sy,
                    out_dir=out_dir,
                    elements=elements,
                    drops=drops,
                )
            except Exception:  # noqa: BLE001
                drops.append({"page": page_no, "what": "group", "reason": "组递归失败"})
            continue
        _convert_autoshape_or_line(
            shape, eid, stype, b, page_no, prefix, counter[0], skip_placeholders, theme_map, elements, drops
        )


def _convert_slide(
    slide: Any,
    page_no: int,
    theme_map: dict[str, Any],
    sx: float,
    sy: float,
    drops: list[dict[str, Any]],
    out_dir: Path | None = None,
) -> dict[str, Any]:
    elements: list[dict[str, Any]] = []
    counter = [0]
    for source, prefix in _inherited_sources(slide):
        _walk_shapes(
            source.shapes,
            prefix=prefix,
            skip_placeholders=True,
            counter=counter,
            page_no=page_no,
            theme_map=theme_map,
            sx=sx,
            sy=sy,
            out_dir=out_dir,
            elements=elements,
            drops=drops,
        )
    _walk_shapes(
        slide.shapes,
        prefix="e",
        skip_placeholders=False,
        counter=counter,
        page_no=page_no,
        theme_map=theme_map,
        sx=sx,
        sy=sy,
        out_dir=out_dir,
        elements=elements,
        drops=drops,
    )
    page: dict[str, Any] = {"elements": elements}
    background = _background(slide, page_no, theme_map, drops, out_dir)
    if background:
        page["background"] = background
    if slide.has_notes_slide:
        notes_frame = slide.notes_slide.notes_text_frame
        if notes_frame is not None and notes_frame.text:
            page["notes"] = notes_frame.text
    return page


def _shows_master_shapes(element: Any) -> bool:
    return element.get("showMasterSp", "1") not in ("0", "false")


def _inherited_sources(slide: Any) -> list[tuple[Any, str]]:
    """Master then layout, honouring showMasterSp on slide and layout."""
    if not _shows_master_shapes(slide._element):
        return []
    layout = slide.slide_layout
    sources: list[tuple[Any, str]] = []
    if _shows_master_shapes(layout._element):
        sources.append((layout.slide_master, "m"))
    sources.append((layout, "l"))
    return sources


def _background(
    slide: Any,
    page_no: int,
    theme_map: dict[str, Any],
    drops: list[dict[str, Any]],
    out_dir: Path | None,
) -> dict[str, Any] | None:
    """Resolve the effective background: slide, else layout, else master."""
    layout = slide.slide_layout
    for owner, label in ((slide, "slide"), (layout, "layout"), (layout.slide_master, "master")):
        bg = owner._element.find(qn("p:cSld") + "/" + qn("p:bg"))
        if bg is None:
            continue
        bgpr = bg.find(qn("p:bgPr"))
        if bgpr is None:
            rgb, _, _ = _fill_rgb(owner.background, theme_map) if hasattr(owner, "background") else (None, None, None)
            if rgb:
                return {"type": "solid", "color": _hex(rgb)}
            drops.append(
                {
                    "page": page_no,
                    "what": f"{label} background",
                    "reason": "主题背景样式引用(bgRef)未能解析，请对照原稿恢复背景",
                }
            )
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
                    stops.append(
                        {"color": "#" + clr.get("val").upper(), "position": int(gs.get("pos", "0")) / 100000}
                    )
            if len(stops) >= 2:
                return {"type": "gradient", "stops": stops}
            drops.append({"page": page_no, "what": f"{label} background", "reason": "渐变背景使用主题色，未精确保留"})
            return None
        rgb, _, _ = _fill_rgb(owner.background, theme_map)
        if rgb:
            return {"type": "solid", "color": _hex(rgb), "opacity": _opacity(owner.background.fill)}
        if bgpr.find(qn("a:noFill")) is None:
            drops.append(
                {
                    "page": page_no,
                    "what": f"{label} background",
                    "reason": "背景填充类型（如图案）未保留，请对照原稿",
                }
            )
        return None
    return None


def convert_pptx(
    pptx_path: str | Path,
    out_dir: str | Path,
    palette: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """转换入口。返回 {"project": 目录, "pages": 页数, "drops": [...]}。"""
    from .diagnostics import design_system

    pptx_path = Path(pptx_path)
    out = Path(out_dir)
    (out / "pages").mkdir(parents=True, exist_ok=True)
    theme_map = _load_theme_map(pptx_path)
    prs = Presentation(str(pptx_path))
    canvas = (Emu(prs.slide_width).pt, Emu(prs.slide_height).pt)
    drops: list[dict[str, Any]] = []
    page_files: list[str] = []
    for pno, slide in enumerate(prs.slides, 1):
        doc = _convert_slide(slide, pno, theme_map, 1.0, 1.0, drops, out)
        rel = f"pages/{pno:02d}.page"
        (out / rel).write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
        page_files.append(rel)
    design = design_system(pptx_path)
    manifest = {
        "version": "v2",
        "title": pptx_path.stem,
        "size": list(canvas),
        "theme": {
            "colors": palette or design["palette"],
            "textStyles": {"body": {"fontSize": 12, "color": "$ink", "lineHeight": 1.5}},
        },
        "totalPages": len(page_files),
        "pages": page_files,
    }
    (out / "deck.pptd").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (out / "convert-report.json").write_text(
        json.dumps({"pages": len(page_files), "drops": drops}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return {"project": str(out), "pages": len(page_files), "drops": drops}


__all__ = [
    "CANVAS",
    "_ARROW_TYPES",
    "_FLOWCHART_EQUIV",
    "_alignment",
    "_background",
    "_cell_border",
    "_chart_element",
    "_convert_slide",
    "_custom_geometry_xml",
    "_custom_line_geometry",
    "_inherited_sources",
    "_line_arrows",
    "_line_border",
    "_line_points",
    "_opacity",
    "_pie_style",
    "_ratios",
    "_rgb_hex",
    "_shape_gradient",
    "_shows_master_shapes",
    "_source_run_flags",
    "_table_cell",
    "_table_element",
    "_text_content",
    "convert_pptx",
]
