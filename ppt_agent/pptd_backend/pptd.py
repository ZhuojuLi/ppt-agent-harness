#!/usr/bin/env python3
"""PPTD v2 subset loader and checker（submit/designer 正式包）.

The supported on-disk format follows the declarative PPTD v2 field schema.  This
module intentionally validates primitives, not slide archetypes or layouts.
"""
from __future__ import annotations

import html
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


ELEMENT_TYPES = {"text", "shape", "line", "image", "icon", "table", "chart"}
CHART_TYPES = {"bar", "line", "pie", "radar"}

# v1.3：shapeName 取值单一权威表（render.py 从本表建 MSO 映射，gate 从本表校验；
# 新增形状只允许改这里）。别名列 snake_case 常见漂移，render 归一后执行。
SHAPE_NAMES = frozenset({
    "rect", "roundRect", "ellipse", "triangle", "diamond", "chevron",
    "rightArrow", "donut", "star5", "hexagon", "pentagon", "parallelogram",
})
SHAPE_ALIASES = {
    "right_arrow": "rightArrow",
    "round_rect": "roundRect",
    "star_5": "star5",
}

# v1.3 单一权威忽略清单：deck 级页码不变量（页内任何 "N/M" 文本都会撞，
# 单页嫁接工程结构性误报，2026-09-24 评测 case 13 实证 5/5 误杀）。
# 页码正确性由语义 gate 的 deck 级词表守护（665049a gate deck 化），
# 渲染前的结构检查统一从此表过滤，各调用点不得私建词表。
IGNORABLE_CODES = frozenset({"page_total_mismatch", "page_number_mismatch"})

# ── icon 离线可解析性（v1.15，2026-09-28 评测 c07/c10 实证）─────────────────
# CREATE/SOURCE_BOUND 设计链幻觉离线 FA 不存在的图标名（glass-water、
# fragment），prompt 白名单只是软约束，渲染期才 RuntimeError → 整 deck 转
# salvage。此处把它提前为 gate 的 HARD error（可进设计重试环修复）。
# 判定逻辑与 render.py `_icon_definition` 同源，两处必须同步修改：
# fas: 前缀取 ":" 后段 → FA7→FA5 别名映射 → FA5 bundle 正则提取 path 存在性。
# bundle 与 render.py 同目录相对定位；
# bundle 缺失时降级 warn 不阻断（与 render 行为对齐：缺 bundle 由 render
# 抛 FileNotFoundError，gate 不抢判）。
ICON_ALIASES = {
    # render.py `_ICON_ALIASES` 的镜像（PPTD v2 用 FA7 名，离线 bundle 是 FA5）。
    "shield-halved": "shield-alt",
    "triangle-exclamation": "exclamation-triangle",
    "circle-exclamation": "exclamation-circle",
    "magnifying-glass": "search",
    "chart-column": "chart-bar",
    "people-group": "users",
    "location-dot": "map-marker-alt",
}
ICON_FA_BUNDLE = Path(__file__).resolve().parent / "fontawesome.all.min.js"

_icon_bundle_cache: dict[str, str | None] = {}


def _fa_bundle_text(path: Path) -> str | None:
    key = str(path)
    if key not in _icon_bundle_cache:
        try:
            _icon_bundle_cache[key] = (path.read_text(encoding="utf-8")
                                       if path.is_file() else None)
        except OSError:
            _icon_bundle_cache[key] = None
    return _icon_bundle_cache[key]


def icon_offline_available(name: str, bundle_path: Path | None = None
                           ) -> bool | None:
    """iconName（":" 后段）离线可解析性；None = bundle 缺失无法判定。"""
    text = _fa_bundle_text(bundle_path or ICON_FA_BUNDLE)
    if text is None:
        return None
    resolved = ICON_ALIASES.get(name, name)
    pattern = (r'(?:"' + re.escape(resolved) + r'"|(?<![\w-])'
               + re.escape(resolved)
               + r'):\[(\d+),(\d+),\[[^\]]*\],"[0-9a-f]+","([^"]+)"\]')
    return re.search(pattern, text) is not None


@dataclass
class Project:
    manifest_path: Path
    root: Path
    manifest: dict
    pages: list[tuple[str, Path, dict]]
    # 单页载入失败（文件缺失/YAML 解析错）不抛异常，记录为 rel → 原因，
    # 由 checker 转成该页 issue（page_not_found / page_parse_error），
    # 其余页照常校验——旧版 load 期直接炸，一个坏页毁掉全部页的报告（B2）。
    load_errors: dict = field(default_factory=dict)


def _yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        value = yaml.safe_load(fh)
    if not isinstance(value, dict):
        raise ValueError(f"{path}: YAML root must be an object")
    return value


def load_project(path: str | Path) -> Project:
    candidate = Path(path).resolve()
    if candidate.is_dir():
        manifests = sorted(candidate.glob("*.pptd"))
        if len(manifests) != 1:
            raise ValueError(f"project directory must contain exactly one .pptd: {candidate}")
        candidate = manifests[0]
    manifest = _yaml(candidate)
    root = candidate.parent
    pages = []
    load_errors = {}
    for rel in manifest.get("pages", []) or []:
        page_path = (root / str(rel)).resolve()
        try:
            page_path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"page path escapes project: {rel}") from exc
        try:
            page = _yaml(page_path)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            # 单页失败（缺文件/语法错/根节点非对象）转 issue，不毁掉整份校验；
            # manifest 级问题（manifest 缺失/损坏/页路径越界）依旧抛异常 → exit 2
            load_errors[str(rel)] = f"{type(exc).__name__}: {exc}"
            page = {}
        pages.append((str(rel), page_path, page))
    return Project(candidate, root, manifest, pages, load_errors)


_FLAT_TABLE_KEYS = ("columnWidths", "rowHeights", "headerBg", "headerColor",
                    "bodyBg", "bodyColor", "fontSize", "fontFamily", "align",
                    "border", "lineHeight")


def _cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _even_ratios(count: int) -> list[float]:
    if count <= 0:
        return []
    ratios = [1.0 / count] * count
    ratios[-1] = 1.0 - sum(ratios[:-1])
    return ratios


def _rescaled(values: list[float]) -> list[float]:
    total = sum(values)
    if total <= 0:
        return _even_ratios(len(values))
    scaled = [value / total for value in values]
    scaled[-1] = 1.0 - sum(scaled[:-1])
    return scaled


def _valid_ratios(values: Any, count: int) -> bool:
    return (isinstance(values, list) and len(values) == count
            and all(isinstance(v, (int, float)) and v > 0 for v in values))


def normalize_table(element: dict) -> dict:
    """Translate model-side table dialects into the canonical PPTD v2 shape.

    Format work only: fields written in the wrong place are relocated, missing
    ratio lists are completed with even distribution, cell values become text.
    Column counts, cell content and layout decisions stay with the model.
    Merged tables retain the full rectangular grid: an origin Cell carries
    rowSpan/colSpan (omitted means 1), and covered Cells have empty text.
    Keep those Cell objects unchanged rather than filling defaults or dropping
    covered Cells, so an ordinary unmerged table normalizes exactly as before.
    """
    if element.get("elementType") != "table":
        return element
    style = element.get("style") if isinstance(element.get("style"), dict) else {}
    data = element.get("data") if isinstance(element.get("data"), dict) else None
    rows = element.get("rows")
    converted = False
    if rows is None and data and isinstance(data.get("cols"), list) \
            and isinstance(data.get("rows"), list):
        rows = [[{"text": _cell_text(cell)} for cell in data["cols"]]]
        for row in data["rows"]:
            # Keep malformed rows untouched so the checker reports them
            # honestly instead of normalization silently dropping content.
            rows.append([{ "text": _cell_text(cell)} for cell in row]
                        if isinstance(row, list) else row)
        converted = True
    if rows is None:
        return element

    widths = element.get("columnWidths")
    if widths is None:
        widths = style.get("columnWidths")
    if not _valid_ratios(widths, len(rows[0]) if rows else 0):
        widths = _even_ratios(len(rows[0]) if rows else 0)
    elif abs(sum(widths) - 1) > 1e-9:
        widths = _rescaled(widths)

    heights = element.get("rowHeights")
    if heights is None:
        heights = style.get("rowHeights")
    if not _valid_ratios(heights, len(rows)):
        heights = _even_ratios(len(rows))
    elif abs(sum(heights) - 1) > 1e-9:
        heights = _rescaled(heights)

    canonical_style = style
    if any(key in style for key in _FLAT_TABLE_KEYS):
        cell_style = dict(style.get("cellStyle") or {})
        for key in ("fontSize", "fontFamily", "align", "border", "lineHeight"):
            if key in style and key not in cell_style:
                cell_style[key] = style[key]
        if "bodyColor" in style and "color" not in cell_style:
            cell_style["color"] = style["bodyColor"]
        if "bodyBg" in style and "fill" not in cell_style:
            cell_style["fill"] = {"type": "solid", "color": style["bodyBg"]}
        first_row = dict(style.get("firstRowStyle") or {})
        if "headerBg" in style and "fill" not in first_row:
            first_row["fill"] = {"type": "solid", "color": style["headerBg"]}
        if "headerColor" in style and "color" not in first_row:
            first_row["color"] = style["headerColor"]
        first_row.setdefault("bold", True)
        canonical_style = {key: value for key, value in style.items()
                          if key not in _FLAT_TABLE_KEYS}
        canonical_style["cellStyle"] = cell_style
        canonical_style["firstRowStyle"] = first_row

    normalized = dict(element)
    normalized["rows"] = rows
    normalized["columnWidths"] = widths
    normalized["rowHeights"] = heights
    normalized["style"] = canonical_style
    if converted:
        del normalized["data"]
    return normalized


def normalize_page(page: dict) -> dict:
    elements = page.get("elements")
    if not isinstance(elements, list):
        return page
    normalized = dict(page)
    normalized["elements"] = [normalize_table(element) if isinstance(element, dict)
                             else element for element in elements]
    return normalized


def _issue(level: str, code: str, detail: str, *, page: int = 0,
           element: str = "") -> dict:
    return {"level": level, "code": code, "page": page,
            **({"elementId": element} if element else {}), "detail": detail}


def _rgba(value: Any, theme: dict) -> tuple[int, int, int, int] | None:
    if value is None:
        return None
    text = str(value).strip()
    if text.startswith("$"):
        text = str((theme.get("colors", {}) or {}).get(text[1:], ""))
    if not re.fullmatch(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", text):
        return None
    raw = text[1:]
    rgb = tuple(int(raw[i:i + 2], 16) for i in (0, 2, 4))
    return (*rgb, int(raw[6:8], 16) if len(raw) == 8 else 255)


def resolve_color(value: Any, theme: dict, default: str = "#000000") -> str:
    resolved = _rgba(value, theme) or _rgba(default, theme) or (0, 0, 0, 255)
    return "#" + "".join(f"{x:02X}" for x in resolved[:3])


def resolve_text_style(content: dict, theme: dict) -> dict:
    base = {}
    ref = content.get("style")
    if isinstance(ref, str) and ref.startswith("$"):
        base.update((theme.get("textStyles", {}) or {}).get(ref[1:], {}) or {})
    base.update({k: v for k, v in content.items() if k != "style"})
    base.setdefault("fontSize", 18)
    base.setdefault("fontFamily", "Noto Sans CJK SC")
    base.setdefault("color", "#000000")
    base.setdefault("bold", False)
    base.setdefault("italic", False)
    base.setdefault("lineHeight", 1.0)
    base.setdefault("letterSpacing", 0)
    base.setdefault("wrap", True)
    base.setdefault("align", ["left", "top"])
    return base



from .pptd_checks import (  # noqa: E402
    CONTENT_UNDERFILL_MIN,
    CONTRAST_MIN_BODY,
    CONTRAST_MIN_LARGE,
    TEXT_OCCLUSION_MAX,
    _backdrop_rgba,
    _check_bounds,
    _check_chart,
    _check_content_fill,
    _check_contrast,
    _check_image,
    _check_narrow_semantics,
    _check_table,
    _check_text,
    _check_text_occlusion,
    _check_theme_refs,
    _hex,
    _luminance,
    _plain_text,
    _text_weight,
    _valid_bounds4,
    check_project,
    table_spans,
)
