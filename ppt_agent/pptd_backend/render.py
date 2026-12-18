"""Primitive-only local PPTD -> native PPTX renderer."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE

from .pptd import IGNORABLE_CODES, Project, SHAPE_ALIASES, check_project, load_project, resolve_color, resolve_text_style, table_spans
from .render_data import (
    _cell_style,
    _chart,
    _chart_palette,
    _chart_surface_bg,
    _chart_text_colors,
    _fit_font,
    _fit_table,
    _page_table_pt,
    _table,
    _table_style_of,
    _visible_series_color,
    _wrapped_lines,
)
from .render_primitives import (
    PT2EMU,
    _NON_SERIES_TOKENS,
    _align,
    _contrast_ratio,
    _emu,
    _ensure_visible_line_color,
    _fill,
    _font_name,
    _image,
    _image_geometry,
    _image_path,
    _line,
    _line_element,
    _line_surface_bg,
    _luminance,
    _no_theme_effect,
    _plain_text,
    _points,
    _rgb,
    _rich_text,
    _shape,
    _shape_type,
    _simple_text,
    _tag,
    _text,
)

HERE = Path(__file__).resolve().parent
FA_BUNDLE = HERE / "fontawesome.all.min.js"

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
