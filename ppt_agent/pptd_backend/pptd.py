#!/usr/bin/env python3
"""PPTD v2 subset loader and checker（submit/designer 正式包）.

The supported on-disk format follows the real Kimi PPTD field names.  This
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
# bundle 在 designer/assets/fontawesome/（与 render.py 相对定位同源）；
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


def _plain_text(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(?:p|li)>", "\n", text, flags=re.I)
    text = re.sub(r"<li[^>]*>", "• ", text, flags=re.I)
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def _text_weight(text: str) -> float:
    return sum(.55 if ord(char) < 128 else 1.0 for char in text)


def _check_theme_refs(value: Any, theme: dict, page: int, element: str,
                      issues: list[dict], parent: str = "") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "text":
                continue  # 内容文本不是 token 槽（"$2.5B" 等字面量属正常内容）
            _check_theme_refs(child, theme, page, element, issues, key)
    elif isinstance(value, list):
        for child in value:
            _check_theme_refs(child, theme, page, element, issues, parent)
    elif isinstance(value, str) and value.startswith("$"):
        name = value[1:]
        collection = ("tableStyles" if parent == "tableStyle" else
                      "textStyles" if parent in {"style", "textStyle"} else "colors")
        if name not in (theme.get(collection, {}) or {}):
            issues.append(_issue("error", "unknown_theme_token",
                                 f"{value} not found in theme.{collection}",
                                 page=page, element=element))


def _check_bounds(bounds: Any, size: list[float], page: int,
                  element: str, kind: str = "") -> list[dict]:
    if not (isinstance(bounds, list) and len(bounds) == 4
            and all(isinstance(x, (int, float)) and math.isfinite(x) for x in bounds)):
        return [_issue("error", "invalid_bounds", "bounds must be four finite numbers",
                       page=page, element=element)]
    x, y, w, h = bounds
    issues = []
    if (w < 0 or h < 0 or (w == 0 and h == 0)) if kind == "line" else (w <= 0 or h <= 0):
        issues.append(_issue("error", "non_positive_bounds", f"bounds={bounds}",
                             page=page, element=element))
    if x < 0 or y < 0 or x + w > size[0] or y + h > size[1]:
        issues.append(_issue("error", "out_of_bounds", f"bounds={bounds}, canvas={size}",
                             page=page, element=element))
    return issues


def _check_text(element: dict, theme: dict, page: int) -> list[dict]:
    element_id = str(element.get("elementId", ""))
    content = element.get("content")
    if not isinstance(content, dict) or "text" not in content:
        return [_issue("error", "text_content_missing", "text requires content.text",
                       page=page, element=element_id)]
    style = resolve_text_style(content, theme)
    text = _plain_text(content.get("text"))
    _, _, w, h = element["bounds"]
    raw_font = style.get("fontSize", 18)
    try:
        font_size = float(raw_font)
    except (TypeError, ValueError):
        font_size = -1.0
    if font_size <= 0:
        # 旧版 float(... or 18)：0 被静默归一到 18、负值直接过闸
        return [_issue("error", "invalid_font_size",
                       f"fontSize must be a positive number, got {raw_font!r}",
                       page=page, element=element_id)]
    line_height = max(1.15, float(style.get("lineHeight", 1.0) or 1.0))
    capacity = max(1.0, w / max(font_size, 1))
    lines = sum(max(1, math.ceil(_text_weight(line) / capacity))
                if style.get("wrap", True) else 1 for line in text.split("\n"))
    required_height = lines * font_size * line_height + 4
    if required_height > h:
        code = "hard_text_overflow" if required_height > h * 1.3 else "text_overflow_risk"
        return [_issue("warn", code,
                       f"estimated {lines} lines need {required_height:.1f}pt, bounds height={h} (inspect actual rendered image)",
                       page=page, element=element_id)]
    if not style.get("wrap", True) and _text_weight(text) * font_size * .9 > w:
        return [_issue("warn", "single_line_overflow_risk",
                       f"text likely wider than {w}pt", page=page, element=element_id)]
    return []


def _check_image(element: dict, project: Project, page: int) -> list[dict]:
    src = str(element.get("src", ""))
    if not src:
        return [_issue("error", "image_src_missing", "image requires src", page=page,
                       element=str(element.get("elementId", "")))]
    if src.startswith(("http://", "https://", "data:")):
        return []
    target = (project.root / src).resolve()
    try:
        target.relative_to(project.root)
    except ValueError:
        return [_issue("error", "image_path_escape", src, page=page,
                       element=str(element.get("elementId", "")))]
    if not target.is_file():
        return [_issue("error", "image_not_found", src, page=page,
                       element=str(element.get("elementId", "")))]
    return []


def table_spans(rows: list[list[dict]], columns: int) -> tuple[list[tuple], dict, list[tuple[str, str]]]:
    """Resolve origin spans without altering the rectangular Cell grid.

    Callers first validate grid dimensions/Cell types. A covered Cell may retain
    its own fill/borders, but not content or another merge origin.
    """
    merges, occupied, problems = [], {}, []
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            height, width = cell.get("rowSpan", 1), cell.get("colSpan", 1)
            if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in (height, width)):
                problems.append(("table_cell_span", f"cell ({r}, {c}): rowSpan/colSpan must be positive integers"))
                continue
            if height == width == 1:
                continue
            if r + height > len(rows) or c + width > columns:
                problems.append(("table_span_bounds", f"cell ({r}, {c}): span {height}x{width} exceeds table grid"))
                continue
            positions = [(rr, cc) for rr in range(r, r + height) for cc in range(c, c + width)]
            overlaps = [pos for pos in positions if pos in occupied]
            if overlaps:
                problems.append(("table_span_overlap", f"cell ({r}, {c}): span overlaps another origin at {overlaps[0]}"))
                continue
            merges.append((r, c, height, width))
            occupied.update((pos, (r, c)) for pos in positions)
    covered = {pos: origin for pos, origin in occupied.items() if pos != origin}
    for (r, c), origin in covered.items():
        cell = rows[r][c]
        text = _plain_text(_cell_text(cell.get("text", "")))
        paragraphs = cell.get("paragraphs") or []
        paragraph_text = "".join(str(run.get("text", "")) for p in paragraphs if isinstance(p, dict)
                                 for run in p.get("runs", []) if isinstance(run, dict))
        if text or paragraph_text.strip():
            problems.append(("table_span_content", f"cell ({r}, {c}) is covered by {origin}; move its text to the origin"))
    return merges, covered, problems


def _check_table(element: dict, page: int) -> list[dict]:
    element_id = str(element.get("elementId", "")); issues = []
    cols, rows_h, rows = element.get("columnWidths"), element.get("rowHeights"), element.get("rows")
    ratios = lambda values: (isinstance(values, list) and bool(values)
                             and all(isinstance(v, (int, float)) and 0 < v <= 1 for v in values)
                             and abs(sum(values) - 1) <= .011)
    if not ratios(cols):
        issues.append(_issue("error", "table_column_widths", "columnWidths must sum to 1",
                             page=page, element=element_id))
    auto = element.get("fit") == "auto" and rows_h is None and isinstance(rows, list)
    if auto:
        rows_h = [1 / len(rows)] * len(rows) if rows else []   # fit: auto -> the renderer sizes the rows
    elif not ratios(rows_h):
        issues.append(_issue("error", "table_row_heights", "rowHeights must sum to 1",
                             page=page, element=element_id))
    if not isinstance(rows, list) or len(rows) != len(rows_h or []):
        issues.append(_issue("error", "table_rows", "rows length must match rowHeights",
                             page=page, element=element_id))
    elif isinstance(cols, list):
        valid_grid = True
        for index, row in enumerate(rows):
            if not isinstance(row, list) or len(row) != len(cols) or any(not isinstance(cell, dict) for cell in row):
                valid_grid = False
                issues.append(_issue("error", "table_cells", f"row {index}: expected {len(cols)} Cell objects; merged cells unsupported",
                                     page=page, element=element_id))
        if valid_grid:
            _, _, span_problems = table_spans(rows, len(cols))
            issues.extend(_issue("error", code, detail, page=page, element=element_id)
                          for code, detail in span_problems)
    return issues


def _check_chart(element: dict, page: int) -> list[dict]:
    element_id = str(element.get("elementId", "")); issues = []
    data, series = element.get("data"), element.get("series")
    if not isinstance(data, dict) or not isinstance(data.get("cols"), list) \
            or not isinstance(data.get("rows"), list):
        return [_issue("error", "chart_data", "chart requires data.cols and data.rows",
                       page=page, element=element_id)]
    cols = data["cols"]
    if any(not isinstance(c, (str, int, float)) for c in cols) or any(not isinstance(r, list) for r in data["rows"]):
        # ECharts-style {key,label}/{city: ...} objects used to crash this check with "unhashable type: dict".
        return [_issue("error", "chart_data_format",
                       "data.cols must be a list of column-name strings and data.rows a list of row lists, e.g. "
                       "cols: [城市, 营收], rows: [[上海, 1.58], [杭州, 0.97]]; series encode refers to column names",
                       page=page, element=element_id)]
    if len(set(cols)) != len(cols) or any(not str(c) for c in cols):
        issues.append(_issue("error", "chart_columns", "chart columns must be unique/non-empty",
                             page=page, element=element_id))
    for idx, row in enumerate(data["rows"]):
        if not isinstance(row, list) or len(row) != len(cols):
            issues.append(_issue("error", "chart_row_length", f"row {idx} length mismatch",
                                 page=page, element=element_id))
    if not isinstance(series, list) or not series:
        issues.append(_issue("error", "chart_series", "chart requires at least one series",
                             page=page, element=element_id))
    else:
        kinds = {item.get("type") for item in series if isinstance(item, dict)}
        if len(kinds) > 1:
            issues.append(_issue("error", "mixed_chart_types_unsupported",
                                 "Split mixed chart types into separate charts; this renderer does not implement combo plots",
                                 page=page, element=element_id))
        for item in series:
            kind = item.get("type") if isinstance(item, dict) else None
            if kind not in CHART_TYPES:
                issues.append(_issue("error", "unsupported_chart_type", str(kind), page=page,
                                     element=element_id))
            if not isinstance(item, dict):
                continue
            encode = item.get("encode", {}) or {}
            required = {"category", "value"} if kind == "pie" else {"category", "y"} if kind == "radar" else {"x", "y"}
            if not isinstance(encode, dict) or not required.issubset(encode):
                issues.append(_issue("error", "chart_encode", f"{kind} requires {sorted(required)}", page=page, element=element_id))
                continue
            for col in encode.values():
                if col not in cols:
                    issues.append(_issue("error", "unknown_chart_column", str(col), page=page,
                                         element=element_id))
    return issues


def _check_narrow_semantics(elements: list[dict], page: int) -> list[dict]:
    """Catch only arithmetic contradictions that are explicit on one page.

    This deliberately is not a broad semantic taxonomy.  The rule covers the
    recurring market-plan failure where a stated city target contradicts the
    three explicitly numbered rollout batches (for example 12 vs 7+5+4).
    """
    text = "\n".join(
        _plain_text((element.get("content") or {}).get("text", ""))
        for element in elements if element.get("elementType") == "text"
    )
    targets = [int(value) for value in re.findall(
        r"(?:目标|新增|重点开拓|完成)\D{0,10}(\d{1,3})\s*(?:个)?城", text)]
    batches = [int(value) for value in re.findall(
        r"第[一二三四五六七八九十]+批[^\n]{0,28}?[（(]?\s*(\d{1,3})\s*城", text)]
    if targets and len(batches) >= 2 and sum(batches) not in set(targets):
        return [_issue(
            "warn", "explicit_batch_total_conflict",
            f"stated city target(s)={sorted(set(targets))}, explicit batches={batches}, "
            f"sum={sum(batches)}", page=page)]
    return []


# ── 视觉验收确定性检查（M-13/M-15：撤逐页 VLM 的硬前置）──────────────────

CONTRAST_MIN_BODY = 4.5   # WCAG AA 正文对比度下限
CONTRAST_MIN_LARGE = 3.0  # WCAG AA 大字下限（≥18pt，或 ≥14pt 加粗）
CONTENT_UNDERFILL_MIN = 0.6   # 内容区垂直占用下限（FOUNDATION「内容区要铺满」）
TEXT_OCCLUSION_MAX = 0.3      # 两 text 相交面积占较小者上限（对齐 kimi TextOcclusion）

# 内容区几何镜像 agent/patterns.py 的 HEAD_Y=130/BOT=496（单一权威在
# patterns.py，两处必须同步修改；tools 层不 import agent，保持零依赖）。
# 按 manifest size 比例缩放，兼容异尺寸 deck。
_CONTENT_TOP_RATIO = 130 / 540
_CONTENT_BOT_RATIO = 496 / 540


def _luminance(rgba: tuple[int, int, int, int]) -> float:
    """WCAG 相对亮度（sRGB 线性化）。"""
    def lin(c: int) -> float:
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * lin(rgba[0]) + 0.7152 * lin(rgba[1]) + 0.0722 * lin(rgba[2])


def _valid_bounds4(bounds: Any) -> bool:
    return (isinstance(bounds, list) and len(bounds) == 4
            and all(isinstance(v, (int, float)) and math.isfinite(v)
                    for v in bounds))


def _backdrop_rgba(elements: list[dict], idx: int, page_bg, theme: dict):
    """文字底色 = 其下方最上层非文字元素的可定色填充（z 序 = 列表序，后绘在上）。

    压在多个元素上时取最上层非文字元素；无填充 shape/细线透明继续向下找；
    image/chart/table/渐变等实填充但色不可定 → None（跳过判定，不猜）。
    """
    tb = elements[idx].get("bounds") or []
    for el in reversed(elements[:idx]):
        if not isinstance(el, dict) or el.get("elementType") == "text":
            continue
        b = el.get("bounds")
        if not _valid_bounds4(b):
            continue
        if (min(tb[0] + tb[2], b[0] + b[2]) - max(tb[0], b[0]) <= 0
                or min(tb[1] + tb[3], b[1] + b[3]) - max(tb[1], b[1]) <= 0):
            continue
        kind = el.get("elementType")
        if kind == "line":
            continue
        if kind in ("shape", "icon"):
            fill = el.get("fill")
            if not fill:
                continue
            if isinstance(fill, dict) and fill.get("opacity", 1) == 0:
                continue
            if isinstance(fill, dict) and fill.get("opacity", 1) < 1:
                return None
            # Partial overlap is not a uniform backdrop. Avoid guessing a foreground
            # color from a decorative corner or the empty corner of an ellipse.
            corners = [(tb[0], tb[1]), (tb[0] + tb[2], tb[1]),
                       (tb[0], tb[1] + tb[3]), (tb[0] + tb[2], tb[1] + tb[3])]
            if not all(b[0] <= x <= b[0] + b[2] and b[1] <= y <= b[1] + b[3] for x, y in corners):
                return None
            name = el.get("shapeName", "rect")
            if name == "ellipse":
                if b[2] <= 0 or b[3] <= 0 or not all(
                    ((x - b[0] - b[2]/2)/(b[2]/2))**2 +
                    ((y - b[1] - b[3]/2)/(b[3]/2))**2 <= 1 for x, y in corners):
                    return None
            elif name not in ("rect",):
                return None
            if isinstance(fill, dict) and fill.get("type", "solid") == "solid":
                return _rgba(fill.get("color"), theme)
            return None
        return None
    return page_bg


def _hex(rgba: tuple[int, int, int, int]) -> str:
    return "#" + "".join(f"{c:02X}" for c in rgba[:3])


def _check_contrast(elements: list[dict], theme: dict, page: dict,
                    page_no: int) -> list[dict]:
    """文字色 vs 底层填充（shape 填充/页面背景）的 WCAG 对比度检查。"""
    bg = page.get("background")
    if isinstance(bg, dict) and bg.get("type", "solid") == "solid":
        page_bg = _rgba(bg.get("color"), theme)
    elif bg is None:
        page_bg = _rgba("#FFFFFF", theme)  # render._background 缺省白
    else:
        page_bg = None
    issues = []
    for idx, el in enumerate(elements):
        if not isinstance(el, dict) or el.get("elementType") != "text":
            continue
        content = el.get("content")
        if not isinstance(content, dict) or not _plain_text(content.get("text")):
            continue
        if not _valid_bounds4(el.get("bounds")):
            continue
        style = resolve_text_style(content, theme)
        fg = _rgba(style.get("color"), theme)
        back = _backdrop_rgba(elements, idx, page_bg, theme)
        if not fg or not back:
            continue
        try:
            font_size = float(style.get("fontSize", 18))
        except (TypeError, ValueError):
            continue
        threshold = (CONTRAST_MIN_LARGE
                     if font_size >= 18 or (font_size >= 14 and style.get("bold"))
                     else CONTRAST_MIN_BODY)
        hi, lo = max(_luminance(fg), _luminance(back)), \
            min(_luminance(fg), _luminance(back))
        ratio = (hi + 0.05) / (lo + 0.05)
        if ratio < threshold:
            issues.append(_issue(
                "warn", "low_contrast",
                f"对比度 {ratio:.2f}:1 低于阈值 {threshold}:1"
                f"（{_hex(fg)} 压 {_hex(back)}，fontSize={font_size:g}）",
                page=page_no, element=str(el.get("elementId", ""))))
    return issues


def _check_content_fill(elements: list[dict], size: list[float], page: dict,
                        page_no: int) -> list[dict]:
    """内容区垂直占用检查：正文元素 bbox 在内容区的并集高度占比 < 阈值 → warn。
    只判 content 页（cover/toc/divider/end 的稀疏是版式意图）。
    line 是装饰细线不计入；空文本框不可见不计入。"""
    if str(page.get("pageType", "content")) != "content":
        return []
    zone_top = size[1] * _CONTENT_TOP_RATIO
    zone_h = size[1] * (_CONTENT_BOT_RATIO - _CONTENT_TOP_RATIO)
    zone_bot = zone_top + zone_h
    ivs = []
    for el in elements:
        if not isinstance(el, dict) or el.get("elementType") == "line":
            continue
        if el.get("elementType") == "text":
            content = el.get("content")
            if not isinstance(content, dict) \
                    or not _plain_text(content.get("text")):
                continue
        b = el.get("bounds")
        if not _valid_bounds4(b):
            continue
        y0 = min(max(b[1], zone_top), zone_bot)
        y1 = min(max(b[1] + b[3], zone_top), zone_bot)
        if y1 > y0:
            ivs.append((y0, y1))
    union, start, end = 0.0, None, None
    for y0, y1 in sorted(ivs):
        if start is None:
            start, end = y0, y1
        elif y0 <= end:
            end = max(end, y1)
        else:
            union += end - start
            start, end = y0, y1
    if start is not None:
        union += end - start
    ratio = union / zone_h if zone_h > 0 else 0.0
    if ratio >= CONTENT_UNDERFILL_MIN:
        return []
    return [_issue("warn", "content_underfill",
                   f"内容区垂直占用 {ratio:.2f} < {CONTENT_UNDERFILL_MIN}"
                   f"（元素并集 {union:.0f}pt / 内容区 {zone_h:.0f}pt）",
                   page=page_no)]


def _check_text_occlusion(elements: list[dict], page_no: int) -> list[dict]:
    """两 text 元素 bbox 相交面积 > 较小者阈值占比 → error。空文本框不计。"""
    texts = []
    for el in elements:
        if not isinstance(el, dict) or el.get("elementType") != "text":
            continue
        content = el.get("content")
        if not isinstance(content, dict) or not _plain_text(content.get("text")):
            continue
        b = el.get("bounds")
        if _valid_bounds4(b) and b[2] > 0 and b[3] > 0:
            texts.append(el)
    issues = []
    for i, a in enumerate(texts):
        for b in texts[i + 1:]:
            ab, bb = a["bounds"], b["bounds"]
            iw = min(ab[0] + ab[2], bb[0] + bb[2]) - max(ab[0], bb[0])
            ih = min(ab[1] + ab[3], bb[1] + bb[3]) - max(ab[1], bb[1])
            if iw <= 0 or ih <= 0:
                continue
            share = iw * ih / min(ab[2] * ab[3], bb[2] * bb[3])
            if share > TEXT_OCCLUSION_MAX:
                issues.append(_issue(
                    "warn", "text_occlusion",
                    f"「{a.get('elementId')}」与「{b.get('elementId')}」文本相交 "
                    f"{share:.0%}（上限 {TEXT_OCCLUSION_MAX:.0%}；以实际渲染图为准）",
                    page=page_no, element=str(a.get("elementId", ""))))
    return issues


def check_project(project: Project, *, page_labels_only=False) -> dict:
    issues: list[dict] = []
    manifest = project.manifest
    if manifest.get("version") != "v2":
        issues.append(_issue("error", "version", "manifest version must be v2"))
    size = manifest.get("size")
    if not (isinstance(size, list) and len(size) == 2
            and all(isinstance(x, (int, float)) and x > 0 for x in size)):
        issues.append(_issue("error", "size", "manifest size must be [positive width, height]"))
        size = [960, 540]
    declared = manifest.get("pages")
    if not isinstance(declared, list) or not declared:
        issues.append(_issue("error", "pages", "manifest pages must be non-empty"))
    if len(set(declared or [])) != len(declared or []):
        issues.append(_issue("error", "duplicate_page_path", "manifest page paths must be unique"))
    total_pages = manifest.get("totalPages", len(project.pages))
    if (not isinstance(total_pages, int) or isinstance(total_pages, bool)
            or total_pages < len(project.pages)):
        issues.append(_issue(
            "error", "total_pages",
            "manifest totalPages must be an integer >= the number of project pages"))
        total_pages = len(project.pages)
    page_numbers = manifest.get("pageNumbers")
    if page_numbers is None:
        page_numbers = list(range(1, len(project.pages) + 1))
    elif (not isinstance(page_numbers, list)
          or len(page_numbers) != len(project.pages)
          or any(not isinstance(value, int) or isinstance(value, bool)
                 or value < 1 or value > total_pages for value in page_numbers)
          or len(set(page_numbers)) != len(page_numbers)):
        issues.append(_issue(
            "error", "page_numbers",
            "manifest pageNumbers must contain one unique integer in 1..totalPages per project page"))
        page_numbers = list(range(1, len(project.pages) + 1))
    theme = manifest.get("theme", {}) if isinstance(manifest.get("theme"), dict) else {}
    for page_no, (rel, path, page) in enumerate(project.pages, 1):
        if not path.is_file():
            issues.append(_issue("error", "page_not_found", rel, page=page_no)); continue
        if rel in project.load_errors:
            # load 期失败（YAML 语法错/根节点非对象）转成页级 issue，
            # 其余页照常校验——旧版在 load 期抛异常，本分支与 page_not_found 皆不可达
            issues.append(_issue("error", "page_parse_error",
                                 f"{rel}: {project.load_errors[rel]}",
                                 page=page_no)); continue
        elements = page.get("elements")
        if "notes" in page and not isinstance(page["notes"], str):
            issues.append(_issue("error", "notes_invalid", "page.notes must be plain text (a string)", page=page_no))
        if not isinstance(elements, list):
            issues.append(_issue("error", "elements_invalid",
                                 f"page.elements must be a list, got {type(elements).__name__}",
                                 page=page_no))
            continue
        ids = set()
        page_type = str(page.get("pageType", "content"))
        for element in elements:
            if not isinstance(element, dict):
                issues.append(_issue("error", "element", "element must be an object", page=page_no))
                continue
            element_id = str(element.get("elementId", ""))
            kind = element.get("elementType")
            if not element_id:
                issues.append(_issue("error", "element_id", "elementId is required", page=page_no))
            elif element_id in ids:
                issues.append(_issue("error", "duplicate_element_id", element_id, page=page_no,
                                     element=element_id))
            ids.add(element_id)
            if kind not in ELEMENT_TYPES:
                issues.append(_issue("error", "unsupported_element_type", str(kind), page=page_no,
                                     element=element_id))
            bounds_issues = _check_bounds(element.get("bounds"), size, page_no, element_id, str(kind))
            if kind in ("shape", "image"):
                content = element.get("content")
                has_text = isinstance(content, dict) and bool(_plain_text(content.get("text")))
                if not has_text:
                    for bi in bounds_issues:
                        if bi["code"] == "out_of_bounds":
                            bi["level"] = "warn"
                            bi["detail"] += "（全幅/出血视觉元素，以渲染图为准）"
            issues.extend(bounds_issues)
            if kind == "table" and isinstance(element.get("style"), str):
                # 表格的 style 引用 theme.tableStyles（渲染器同口径），不是 textStyles
                _check_theme_refs({k: v for k, v in element.items() if k != "style"},
                                  theme, page_no, element_id, issues)
                _check_theme_refs({"tableStyle": element["style"]}, theme, page_no, element_id, issues)
            else:
                _check_theme_refs(element, theme, page_no, element_id, issues)
            if kind == "text" and not any(i["code"] == "invalid_bounds" for i in bounds_issues):
                issues.extend(_check_text(element, theme, page_no))
            elif kind == "shape":
                shape_name = element.get("shapeName")
                if not shape_name:
                    issues.append(_issue("error", "shape_name", "shape requires shapeName",
                                         page=page_no, element=element_id))
                elif str(shape_name) not in SHAPE_NAMES \
                        and str(shape_name) not in SHAPE_ALIASES:
                    # v1.3：取值校验提前到 gate——错误必须可 retry（repair 环能修），
                    # 而不是渲染期才炸（2026-09-24 评测 case 2：right_arrow 七道
                    # gate 全过后 render 崩、salvage 原样重渲再崩）。
                    issues.append(_issue(
                        "error", "unsupported_shape_name",
                        f"unsupported shapeName: {shape_name} "
                        f"(valid: {'|'.join(sorted(SHAPE_NAMES))}"
                        f"{'|' + '|'.join(sorted(SHAPE_ALIASES)) if SHAPE_ALIASES else ''}; "
                        f"unknown names render as rect)",
                        page=page_no, element=element_id))
            elif kind == "line" and (not element.get("viewBox") or not element.get("points")):
                issues.append(_issue("error", "line_path", "line requires viewBox and points",
                                     page=page_no, element=element_id))
            elif kind == "image":
                issues.extend(_check_image(element, project, page_no))
            elif kind == "icon":
                raw_name = str(element.get("iconName") or "")
                if not raw_name:
                    issues.append(_issue("error", "icon_name",
                                         "icon requires iconName",
                                         page=page_no, element=element_id))
                else:
                    # v1.15：离线可解析性提前到 gate——错误必须可 retry
                    # （设计重试环能修），而不是渲染期才炸转 salvage。
                    verdict = icon_offline_available(raw_name.split(":")[-1])
                    if verdict is False:
                        issues.append(_issue(
                            "error", "unsupported_icon_name",
                            f"iconName {raw_name} 不在离线 Font Awesome 集——"
                            "该图标名离线不可用，请从可用集选择",
                            page=page_no, element=element_id))
                    elif verdict is None:
                        issues.append(_issue(
                            "warn", "icon_bundle_missing",
                            f"Font Awesome bundle 缺失，{raw_name} 离线可用性未校验",
                            page=page_no, element=element_id))
            elif kind == "table":
                issues.extend(_check_table(element, page_no))
            elif kind == "chart":
                issues.extend(_check_chart(element, page_no))
        # Editing: a page label occupies the whole text element. Creation retains the frozen
        # substring-based invariant, including its historical responses for inline ratios/dates.
        page_markers = set()
        for element in elements:
            if not isinstance(element, dict):
                continue
            if element.get("elementType") == "text":
                text = str((element.get("content") or {}).get("text", ""))
                if page_labels_only:
                    marker = re.fullmatch(r"\s*(?:Page\s+|第\s*)?(\d{1,2})\s*/\s*(\d{1,2})(?:\s*页)?\s*",
                                          text, flags=re.IGNORECASE)
                    if marker:
                        page_markers.add((int(marker.group(1)), int(marker.group(2))))
                else:
                    page_markers.update(
                        (int(current), int(total))
                        for current, total in re.findall(
                            r"\b(\d{1,2})\s*/\s*(\d{1,2})\b", text))
        expected_page = page_numbers[page_no - 1]
        for current, total in page_markers:
            if total != total_pages:
                issues.append(_issue("error", "page_total_mismatch",
                                     f"page number says /{total}, manifest totalPages is {total_pages}",
                                     page=page_no))
            if current != expected_page:
                issues.append(_issue("error", "page_number_mismatch",
                                     f"page number says {current}/, expected {expected_page}/",
                                     page=page_no))
        issues.extend(_check_narrow_semantics(elements, page_no))
        issues.extend(_check_contrast(elements, theme, page, page_no))
        issues.extend(_check_content_fill(elements, size, page, page_no))
        issues.extend(_check_text_occlusion(elements, page_no))
    errors = [i for i in issues if i["level"] == "error"]
    warnings = [i for i in issues if i["level"] == "warn"]
    # elements 为 None/非 list 的页按 0 计——旧版 len(None) 直接 TypeError，
    # 整份报告丢失（B2 实证）
    return {"ok": not errors, "pages": len(project.pages), "elements": sum(
        len(page["elements"]) for _, _, page in project.pages
        if isinstance(page.get("elements"), list)),
        "errors": len(errors), "warnings": len(warnings), "issues": issues}
