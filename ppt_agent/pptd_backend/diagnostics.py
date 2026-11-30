#!/usr/bin/env python3
"""analyze_deck — 确定性结构诊断（零模型）。

直接复用旧管线 submit/deck_diag.py 的 analyze_deck（六个信号与阈值常量
逐项保留），新增 deck 级信号 mixed_bg_pages：逐页背景明度分类
（dark/light），报告跨页深浅背景混用。

信号清单：
① contrast_issues   文字色 vs 所在形状填充/页背景 < 3:1
② hardcode_ratio    硬编码 hex 占比（>0.8 时 theme 换色物理无效）
③ palette_sprawl    全 deck 色相族数（30°/族，灰度不计，>6 = 杂色）
④ shape_variety     每页不同预设几何数（max>4 = 形状混乱嫌疑）
⑤ font_size_spread  正文字号（8–24pt）档位数
⑥ text_overflow_risk 文本长度 vs 形状面积溢出嫌疑（启发式）
⑦ mixed_bg_pages    【新增】逐页背景明度 dark/light 分类与混用报告
"""
from __future__ import annotations

import colorsys
import re
import time
import zipfile
from pathlib import Path

# ── 信号阈值（命名常量，调参只动这里）────────────────────────────────────────
# 对比度下限 3:1：WCAG 2.x SC 1.4.3 大文本（≥18pt/14pt bold）最低对比度要求；
# 正文要求 4.5:1，诊断只抓"明显不可读"，取宽松档 3:1。
CONTRAST_MIN_RATIO = 3.0
# 硬编码 hex 占比 >0.8 → theme 换色物理上无效（theme_fastpath 门，case 11/12/13
# accent_refs=0 同族：色板里没有可改的对象）。
HARDCODE_HEAVY_RATIO = 0.8
# 色相族（30° 一桶，灰度/近黑白不计）超过 6 族 = 杂色过多。
PALETTE_SPRAWL_MAX = 6
# 单页不同预设几何（prstGeom）超过 4 种 = 形状混乱嫌疑。
SHAPE_VARIETY_MAX = 4
# 字号档位数统计只取正文区间（8pt–24pt 以下），标题大字号不计入"档位混乱"。
BODY_SIZE_MIN_PT = 8.0
BODY_SIZE_MAX_PT = 24.0
# 低饱和度/近黑白颜色不参与色相族统计（中性灰不是"杂色"）。
SPRING_SAT_MIN = 0.15
SPRING_VAL_MIN = 0.15
# 观测体积上限：问题实例清单只留前 N 条（完整计数仍在 *_count 字段）。
MAX_ISSUE_INSTANCES = 50
# ── mixed_bg 信号阈值（新增）────────────────────────────────────────────────
# 相对亮度 <0.45 判深色页、>0.6 判浅色页，中间带判 mid（不算混用证据）。
# 0.45 而非 0.5：#2E75B6 这类中蓝（L≈0.42）视觉上就是深色页（比赛 case 实证）。
BG_DARK_MAX_LUM = 0.45
BG_LIGHT_MIN_LUM = 0.6
# 页背景未显式指定（inherited）时的兜底：覆盖页面 ≥85% 面积、位置贴原点的
# solid 形状视为事实背景（比赛 case 常用整页矩形当背景）。
BG_COVER_MIN_RATIO = 0.85
BG_COVER_POS_TOL = 0.05


def _emu_in(value) -> float | None:
    from pptx.util import Emu
    return round(Emu(value).inches, 3) if value is not None else None


def _load_theme_map(pptx_path) -> dict:
    """theme1.xml clrScheme → {dk1/lt1/.../accent6: (r,g,b)}；无 theme 返回 {}。"""
    from lxml import etree
    ns_a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    out: dict = {}
    try:
        with zipfile.ZipFile(str(pptx_path)) as z:
            names = sorted(n for n in z.namelist()
                           if re.fullmatch(r"ppt/theme/theme\d+\.xml", n))
            if not names:
                return {}
            root = etree.fromstring(z.read(names[0]))
        scheme = root.find(f"{{{ns_a}}}themeElements/{{{ns_a}}}clrScheme")
        if scheme is None:
            return {}
        for child in scheme:
            key = etree.QName(child).localname
            srgb = child.find(f"{{{ns_a}}}srgbClr")
            sysclr = child.find(f"{{{ns_a}}}sysClr")
            hexv = None
            if srgb is not None:
                hexv = srgb.get("val")
            elif sysclr is not None:
                hexv = sysclr.get("lastClr")
            if hexv and re.fullmatch(r"[0-9A-Fa-f]{6}", hexv):
                out[key] = tuple(int(hexv[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:  # noqa: BLE001 —— theme 解析失败 = 无 theme 映射
        return {}
    return out


# python-pptx MSO_THEME_COLOR → clrScheme 键（tx1/bg1 按常见 clrMap 等价
# dk1/lt1；诊断只需近似解析，不做 clrMap 全解析）。
_THEME_NAME_TO_KEY = {
    "DARK_1": "dk1", "TEXT_1": "dk1",
    "LIGHT_1": "lt1", "BACKGROUND_1": "lt1",
    "DARK_2": "dk2", "TEXT_2": "dk2",
    "LIGHT_2": "lt2", "BACKGROUND_2": "lt2",
    "ACCENT_1": "accent1", "ACCENT_2": "accent2", "ACCENT_3": "accent3",
    "ACCENT_4": "accent4", "ACCENT_5": "accent5", "ACCENT_6": "accent6",
}


def _color_info(color_format, theme_map: dict) -> tuple[tuple | None, str]:
    """ColorFormat → ((r,g,b)|None, kind)。kind: hex / theme / none。"""
    try:
        if color_format is None or color_format.type is None:
            return None, "none"
        text = str(color_format.type)
        if text.startswith("MSO_THEME_COLOR"):
            name = str(color_format.theme_color)
            rgb = None
            for token, key in _THEME_NAME_TO_KEY.items():
                if token in name:
                    rgb = theme_map.get(key)
                    break
            return rgb, "theme"
        rgb = color_format.rgb
        if rgb is not None:
            value = str(rgb)
            return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4)), "hex"
    except Exception:  # noqa: BLE001 —— 单个颜色读失败不拖垮整页
        pass
    return None, "none"


def _rel_luminance(rgb: tuple) -> float:
    """相对亮度近似（0..1）：L = 0.2126R+0.7152G+0.0722B，取 sRGB 编码值。"""
    r, g, b = (c / 255.0 for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast_ratio(rgb1: tuple, rgb2: tuple) -> float:
    """WCAG 2.x 对比度公式 (L1+0.05)/(L2+0.05)，L 取 _rel_luminance 近似值。"""
    l1, l2 = sorted((_rel_luminance(rgb1), _rel_luminance(rgb2)), reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def _hex(rgb: tuple) -> str:
    return "#%02X%02X%02X" % rgb


def _prst_geom(shape) -> str | None:
    """预设几何名（a:prstGeom prst 值）；无 → None。"""
    try:
        node = shape._element.spPr.find(  # noqa: SLF001
            "{http://schemas.openxmlformats.org/drawingml/2006/main}prstGeom")
        return node.get("prst") if node is not None else None
    except Exception:  # noqa: BLE001
        return None


def _fill_rgb(shape, theme_map: dict) -> tuple[tuple | None, str, str]:
    """形状填充 → (rgb|None, kind, 描述)。仅 solid 可解析。"""
    try:
        fill = shape.fill
        ftype = str(fill.type)
        if "SOLID" in ftype:
            rgb, kind = _color_info(fill.fore_color, theme_map)
            return rgb, kind, ("solid " + (_hex(rgb) if rgb else kind))
        if "BACKGROUND" in ftype:
            return None, "none", "nofill"
        return None, "none", ftype.split(".")[0].lower()
    except Exception:  # noqa: BLE001
        return None, "none", "?"


def _slide_bg_rgb(slide, theme_map: dict) -> tuple[tuple | None, str]:
    try:
        fill = slide.background.fill
        if "SOLID" in str(fill.type):
            return _color_info(fill.fore_color, theme_map)
    except Exception:  # noqa: BLE001 —— 继承背景按未指定处理
        pass
    return None, "inherited"


def _walk_shapes(shapes, page_no: int, theme_map: dict, out: list) -> None:
    for shape in shapes:
        entry = {"page": page_no, "name": getattr(shape, "name", ""),
                 "type": str(getattr(shape, "shape_type", "?")),
                 "prst": _prst_geom(shape),
                 "L": _emu_in(getattr(shape, "left", None)),
                 "T": _emu_in(getattr(shape, "top", None)),
                 "W": _emu_in(getattr(shape, "width", None)),
                 "H": _emu_in(getattr(shape, "height", None))}
        rgb, kind, desc = _fill_rgb(shape, theme_map)
        entry["fill"] = desc
        entry["fill_rgb"] = rgb
        entry["fill_kind"] = kind
        try:
            line_rgb, line_kind = _color_info(shape.line.color, theme_map)
            width = shape.line.width
            entry["line"] = {"rgb": line_rgb, "kind": line_kind,
                             "w_pt": round(width.pt, 1) if width else None}
        except Exception:  # noqa: BLE001
            entry["line"] = None
        entry["text"] = None
        if getattr(shape, "has_text_frame", False):
            runs = []
            for para in shape.text_frame.paragraphs:
                for run in para.runs:
                    if not run.text:
                        continue
                    size = run.font.size.pt if run.font.size else None
                    rgb2, kind2 = _color_info(run.font.color, theme_map)
                    runs.append({"len": len(run.text), "size_pt": size,
                                 "rgb": rgb2, "kind": kind2})
            text_len = sum(r["len"] for r in runs)
            if runs or shape.text_frame.text.strip():
                entry["text"] = {"len": text_len, "runs": runs}
        out.append(entry)
        if hasattr(shape, "shapes"):  # group 递归
            try:
                _walk_shapes(shape.shapes, page_no, theme_map, out)
            except Exception:  # noqa: BLE001
                pass


def _page_bg_effective(slide: dict, size_in: list[float]) -> tuple[tuple | None, str]:
    """mixed_bg 用的有效背景色：显式背景优先，否则找整页覆盖的 solid 形状。

    返回 (rgb|None, source)：source ∈ background / cover_shape / unknown。
    """
    bg_rgb = slide["background"]["rgb"]
    if bg_rgb is not None:
        return bg_rgb, "background"
    width, height = size_in
    if not width or not height:
        return None, "unknown"
    area = width * height
    for sh in slide["shapes"]:
        if sh["fill_rgb"] is None or not sh["W"] or not sh["H"]:
            continue
        if (sh["W"] * sh["H"] >= area * BG_COVER_MIN_RATIO
                and (sh["L"] or 0) <= width * BG_COVER_POS_TOL
                and (sh["T"] or 0) <= height * BG_COVER_POS_TOL):
            return sh["fill_rgb"], "cover_shape"
    return None, "unknown"


def _mixed_bg(slides: list[dict], size_in: list[float]) -> dict:
    """逐页背景明度分类：dark (L<0.4) / light (L>0.6) / mid / unknown。"""
    per_page = []
    dark, light = [], []
    for slide in slides:
        rgb, source = _page_bg_effective(slide, size_in)
        if rgb is None:
            cls, lum = "unknown", None
        else:
            lum = round(_rel_luminance(rgb), 3)
            cls = ("dark" if lum < BG_DARK_MAX_LUM
                   else "light" if lum > BG_LIGHT_MIN_LUM else "mid")
        if cls == "dark":
            dark.append(slide["page"])
        elif cls == "light":
            light.append(slide["page"])
        per_page.append({"page": slide["page"], "class": cls,
                         "luminance": lum,
                         "rgb": _hex(rgb) if rgb else None,
                         "source": source})
    return {"dark_pages": dark, "light_pages": light,
            "mixed": bool(dark and light), "per_page": per_page}


def analyze_deck(pptx_path) -> dict:
    """确定性结构诊断：每页背景 + 形状清单 + 七个问题信号。零模型。"""
    from pptx import Presentation
    started = time.time()
    pptx_path = Path(pptx_path)
    theme_map = _load_theme_map(pptx_path)
    prs = Presentation(str(pptx_path))
    slides: list[dict] = []
    all_shapes: list[dict] = []
    for page_no, slide in enumerate(prs.slides, 1):
        bg_rgb, bg_kind = _slide_bg_rgb(slide, theme_map)
        shapes: list[dict] = []
        _walk_shapes(slide.shapes, page_no, theme_map, shapes)
        slides.append({"page": page_no,
                       "background": {"rgb": bg_rgb, "kind": bg_kind},
                       "shapes": shapes})
        all_shapes.extend(shapes)

    # ── 信号① hardcode_ratio：形状 solid 填充 + 文字色中硬编码 hex 占比 ──
    hex_n = theme_n = 0
    for sh in all_shapes:
        if sh["fill_kind"] == "hex":
            hex_n += 1
        elif sh["fill_kind"] == "theme":
            theme_n += 1
        for run in (sh["text"] or {}).get("runs", []):
            if run["kind"] == "hex":
                hex_n += 1
            elif run["kind"] == "theme":
                theme_n += 1
    color_specs = hex_n + theme_n
    hardcode_ratio = round(hex_n / color_specs, 3) if color_specs else 0.0

    # ── 信号② contrast_issues：文字色 vs 所在形状填充/页背景 < 3:1 ──
    bg_default = (255, 255, 255)  # 背景不可解析时按白底近似（OOXML 默认）
    contrast_issues: list[dict] = []
    for slide in slides:
        bg_rgb = slide["background"]["rgb"] or bg_default
        for sh in slide["shapes"]:
            text = sh["text"]
            if not text:
                continue
            behind = sh["fill_rgb"] or bg_rgb
            for run in text["runs"]:
                if run["rgb"] is None:
                    continue
                ratio = _contrast_ratio(run["rgb"], behind)
                if ratio < CONTRAST_MIN_RATIO:
                    contrast_issues.append(
                        {"page": sh["page"], "shape": sh["name"],
                         "text_color": _hex(run["rgb"]),
                         "background": _hex(behind),
                         "ratio": round(ratio, 2)})

    # ── 信号③ palette_sprawl：全 deck 实际用色的色相族数（30°/族，灰度不计）──
    families: set[int] = set()
    used_colors: set[str] = set()
    for sh in all_shapes:
        candidates = [sh["fill_rgb"]]
        if sh["line"] and sh["line"].get("rgb"):
            candidates.append(sh["line"]["rgb"])
        candidates.extend(r["rgb"] for r in (sh["text"] or {}).get("runs", []))
        for rgb in candidates:
            if rgb is None:
                continue
            used_colors.add(_hex(rgb))
            h, s, v = colorsys.rgb_to_hsv(*(c / 255.0 for c in rgb))
            if s < SPRING_SAT_MIN or v < SPRING_VAL_MIN:
                continue
            families.add(int(h * 360) // 30)

    # ── 信号④ shape_variety：每页不同预设几何数 ──
    variety_per_page = [
        len({sh["prst"] for sh in slide["shapes"] if sh["prst"]})
        for slide in slides]
    shape_variety_max = max(variety_per_page, default=0)

    # ── 信号⑤ font_size_spread：正文字号（8–24pt）档位数 ──
    body_sizes = sorted({
        round(r["size_pt"], 1) for sh in all_shapes
        for r in (sh["text"] or {}).get("runs", [])
        if r["size_pt"] is not None
        and BODY_SIZE_MIN_PT <= r["size_pt"] < BODY_SIZE_MAX_PT})

    # ── 信号⑥ text_overflow_risk：文本长度 vs 形状面积的溢出嫌疑（启发式）──
    # 粗估：CJK 字形近似占 size_pt² 的面积，行距/边距冗余系数 1.3；
    # 容量 = 形状面积(pt²) / (1.3 × size_pt²)，字符数超容量即记嫌疑。
    overflow_risk: list[dict] = []
    for sh in all_shapes:
        text = sh["text"]
        if not text or not text["runs"] or not sh["W"] or not sh["H"]:
            continue
        sizes = [r["size_pt"] for r in text["runs"] if r["size_pt"]]
        size = sorted(sizes)[len(sizes) // 2] if sizes else 18.0
        area_pt2 = (sh["W"] * 72) * (sh["H"] * 72)
        capacity = area_pt2 / (1.3 * size * size)
        if text["len"] > capacity:
            overflow_risk.append({"page": sh["page"], "shape": sh["name"],
                                  "chars": text["len"],
                                  "est_capacity": int(capacity)})

    # ── 信号⑦ mixed_bg_pages（新增）：逐页背景明度 dark/light 分类 ──
    slide_size_in = [_emu_in(prs.slide_width), _emu_in(prs.slide_height)]
    mixed_bg = _mixed_bg(slides, slide_size_in)

    flags = []
    if contrast_issues:
        flags.append("contrast")
    if hardcode_ratio > HARDCODE_HEAVY_RATIO:
        flags.append("hardcode_heavy")
    if len(families) > PALETTE_SPRAWL_MAX:
        flags.append("palette_sprawl")
    if shape_variety_max > SHAPE_VARIETY_MAX:
        flags.append("shape_chaos")
    if overflow_risk:
        flags.append("overflow_risk")
    if mixed_bg["mixed"]:
        flags.append("mixed_bg")

    signals = {
        "contrast_issues": contrast_issues[:MAX_ISSUE_INSTANCES],
        "contrast_issue_count": len(contrast_issues),
        "hardcode_ratio": hardcode_ratio,
        "hardcode_counts": {"hex": hex_n, "theme": theme_n},
        "palette_sprawl": len(families),
        "palette_families": sorted(families),
        "distinct_colors": len(used_colors),
        "shape_variety": {"max": shape_variety_max,
                          "per_page": variety_per_page},
        "font_size_spread": len(body_sizes),
        "body_font_sizes": body_sizes,
        "text_overflow_risk": overflow_risk[:MAX_ISSUE_INSTANCES],
        "text_overflow_count": len(overflow_risk),
        "mixed_bg": mixed_bg,
        "flags": flags,
    }
    slides_slim = [
        {"page": slide["page"],
         "background": (_hex(slide["background"]["rgb"])
                        if slide["background"]["rgb"]
                        else slide["background"]["kind"]),
         "shapes": [
             {"name": sh["name"], "prst": sh["prst"],
              "L": sh["L"], "T": sh["T"], "W": sh["W"], "H": sh["H"],
              "fill": sh["fill"],
              "text_len": (sh["text"] or {}).get("len", 0),
              "font_sizes": sorted({r["size_pt"] for r in
                                    (sh["text"] or {}).get("runs", [])
                                    if r["size_pt"]}),
              "text_colors": sorted({_hex(r["rgb"]) for r in
                                     (sh["text"] or {}).get("runs", [])
                                     if r["rgb"]})}
             for sh in slide["shapes"]]}
        for slide in slides]
    return {
        "file": pptx_path.name,
        "slide_count": len(slides),
        "slide_size_in": slide_size_in,
        "slides": slides_slim,
        "signals": signals,
        "duration_s": round(time.time() - started, 2),
    }


# ── 设计系统抽取（编辑重建链的源风格注入，程序化零模型）────────────────────
# 语义映射到创建链 contract：内容页多数背景 → bg；封面深色底 → divider_bg
# （dark_cover）；高饱和强调色按出现频率排序 → primary/accent/secondary；
# 标题/正文主色 → ink/muted。字体统计 dominant latin/ea，过 fonts.md
# 可用性校验，不在可用集确定性回落 MiSans（不引入渲染不出来的字体）。

_ACCENT_SAT_MIN = 0.25     # 强调色饱和度下限（灰/米白不入候选）
_ACCENT_VAL_MIN = 0.20     # 强调色明度下限（近黑文字色不入候选）
_ACCENT_FREQ_MIN = 2       # 频率过滤：出现 <2 次的颜色不抢 accent（防噪点色）
_DEFAULT_FONT = "MiSans"


def _mode_color(counter: dict, *, weights: dict | None = None) -> tuple | None:
    """加权众数色：counter={rgb: 次数}，weights={rgb: 权重}（缺省=次数）。"""
    best, best_w = None, -1.0
    for rgb, cnt in counter.items():
        w = (weights or {}).get(rgb, cnt)
        if w > best_w:
            best, best_w = rgb, w
    return best


def _font_inventory(pptx_path) -> dict:
    """统计 dominant latin/ea 字体名（按字符数加权）。ea 读 rPr 的 a:ea
    typeface（python-pptx 的 font.name 只给 latin）。"""
    from pptx import Presentation
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    latin: dict = {}
    ea: dict = {}
    prs = Presentation(str(pptx_path))
    for slide in prs.slides:
        def walk(shapes):
            for shape in shapes:
                if shape.shape_type == 6:
                    walk(shape.shapes)
                    continue
                if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
                    for para in shape.text_frame.paragraphs:
                        for run in para.runs:
                            n = len(run.text.strip())
                            if not n:
                                continue
                            if run.font.name:
                                latin[run.font.name] = \
                                    latin.get(run.font.name, 0) + n
                            rpr = run._r.find(ns + "rPr")  # noqa: SLF001
                            if rpr is not None:
                                e = rpr.find(ns + "ea")
                                if e is not None and e.get("typeface"):
                                    ea[e.get("typeface")] = \
                                        ea.get(e.get("typeface"), 0) + n
        walk(slide.shapes)
    return {"latin": latin, "ea": ea}


def available_fonts(fonts_md=None) -> set | None:
    """guide/fonts.md 可用字体名集合（表格首列）。文件缺失 → None
    （调用方按全部不可用处理，确定性回落默认字体）。"""
    path = (Path(fonts_md) if fonts_md else
            Path(__file__).resolve().parents[2] / "guide" / "fonts.md")
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    names = set()
    for line in text.splitlines():
        m = re.match(r"^\|\s*([^|]+?)\s*\|", line)
        if not m:
            continue
        cell = m.group(1)
        if cell == "Font name" or set(cell) <= {"-", " "}:
            continue
        names.add(cell)
    return names or None


def _pick_font(inv: dict, avail: set | None) -> str:
    """dominant 字体过可用性校验：ea 优先（CJK 覆盖），不在可用集回落默认。"""
    for pool in ("ea", "latin"):
        names = sorted(inv.get(pool, {}).items(), key=lambda kv: -kv[1])
        for name, _ in names:
            if avail is not None and name in avail:
                return name
    return _DEFAULT_FONT


def design_system(pptx_path, *, fonts_md=None) -> dict:
    """从源 pptx 程序化抽取设计系统（零模型）。

    返回 {"palette": {contract 13 键}, "fonts": {"display", "body"},
          "dark_cover": bool, "evidence": {...}}——直接作为编辑重建链
    注入创建链 contract 的覆盖源（palette_rationale 由调用方记
    source-derived）。"""
    from pptx import Presentation
    pptx_path = Path(pptx_path)
    theme_map = _load_theme_map(pptx_path)
    prs = Presentation(str(pptx_path))
    size_in = [_emu_in(prs.slide_width), _emu_in(prs.slide_height)]
    slides: list[dict] = []
    for pno, slide in enumerate(prs.slides, 1):
        bg_rgb, bg_kind = _slide_bg_rgb(slide, theme_map)
        shapes: list[dict] = []
        _walk_shapes(slide.shapes, pno, theme_map, shapes)
        slides.append({"page": pno,
                       "background": {"rgb": bg_rgb, "kind": bg_kind},
                       "shapes": shapes})
    n = len(slides)
    eff_bg = [_page_bg_effective(s, size_in)[0] for s in slides]

    # 内容页多数背景（封面 p1 除外；单页 deck 用首页）
    content_bgs = [c for c in (eff_bg[1:] or eff_bg) if c is not None]
    bg_rgb = _mode_color({c: content_bgs.count(c) for c in set(content_bgs)}) \
        if content_bgs else (255, 255, 255)
    cover_rgb = eff_bg[0] if eff_bg else None
    dark_cover = bool(cover_rgb is not None
                      and _rel_luminance(cover_rgb) < BG_DARK_MAX_LUM)

    # 文字色：ink = 深色彩字符数众数；muted = 次之的中灰。
    # 封面文字色按 字数×字号 加权（视觉显著度），否则小字标签色会盖过大标题。
    text_w: dict = {}
    cover_text_w: dict = {}
    for slide in slides:
        for sh in slide["shapes"]:
            for r in (sh["text"] or {}).get("runs", []):
                if r["rgb"] is None or not r["len"]:
                    continue
                if slide["page"] == 1:
                    w = r["len"] * (r["size_pt"] or 12)
                    cover_text_w[r["rgb"]] = cover_text_w.get(r["rgb"], 0) + w
                else:
                    text_w[r["rgb"]] = text_w.get(r["rgb"], 0) + r["len"]
    darks = {c: w for c, w in text_w.items() if _rel_luminance(c) < 0.6}
    ink_rgb = _mode_color(darks, weights=darks) or (31, 41, 55)
    mids = {c: w for c, w in text_w.items()
            if c != ink_rgb and 0.15 <= _rel_luminance(c) <= 0.85}
    muted_rgb = _mode_color(mids, weights=mids) or (107, 114, 128)

    # 强调色：solid 填充频数（频率过滤噪声色），排除背景近色
    def _near(a: tuple, b: tuple, tol: int = 16) -> bool:
        return all(abs(x - y) <= tol for x, y in zip(a, b))

    fill_n: dict = {}
    line_n: dict = {}
    for slide in slides:
        for sh in slide["shapes"]:
            c = sh["fill_rgb"]
            if c is not None:
                fill_n[c] = fill_n.get(c, 0) + 1
            lc = (sh.get("line") or {}).get("rgb")
            if lc is not None:
                line_n[lc] = line_n.get(lc, 0) + 1
    import colorsys as _cs

    def _satv(c):
        return _cs.rgb_to_hsv(*(x / 255.0 for x in c))[1:]

    accents = []
    for c, cnt in fill_n.items():
        s, v = _satv(c)
        if s < _ACCENT_SAT_MIN or v < _ACCENT_VAL_MIN:
            continue
        if _near(c, bg_rgb) or (cover_rgb and _near(c, cover_rgb)):
            continue
        accents.append((c, cnt))
    accents.sort(key=lambda kv: (-kv[1],))
    frequent = [a for a in accents if a[1] >= _ACCENT_FREQ_MIN] or accents[:1]
    # 默认色标记（case08 母亲节实证）：原稿提取不到饱和填充色时，primary/
    # accent 落的是硬编码默认蓝 (31,78,121)/(46,117,182)——下游把这套
    # 「凭空出来的蓝」当 source-derived 事实采信，会压住 VLM 的真实读图
    # 结论（纯白底黑白稿）。默认值的来源必须显式标记。
    defaulted: list[str] = []
    if dark_cover:
        primary_rgb = cover_rgb
    elif frequent:
        primary_rgb = frequent[0][0]
    else:
        primary_rgb = (31, 78, 121)
        defaulted.append("primary")
    rest = [c for c, _ in frequent if c != primary_rgb]
    if rest:
        accent_rgb = rest[0]
    elif accents:
        accent_rgb = accents[0][0]
    else:
        accent_rgb = (46, 117, 182)
        defaulted.append("accent")
    secondary_rgb = (rest[1] if len(rest) > 1 else accent_rgb)

    # panel：内容页高频浅色填充（≠背景）；line：高频浅色描边
    lights = {c: n for c, n in fill_n.items()
              if _rel_luminance(c) >= 0.8 and not _near(c, bg_rgb)}
    panel_rgb = _mode_color(lights) or (255, 255, 255)
    hairlines = {c: n for c, n in line_n.items()
                 if 0.6 <= _rel_luminance(c) < 0.97}
    line_rgb = _mode_color(hairlines) or (213, 216, 213)

    # divider_*：封面深色底语义；封面文字色（浅色系众数）
    divider_bg = cover_rgb if dark_cover else primary_rgb
    cover_lights = {c: w for c, w in cover_text_w.items()
                    if _rel_luminance(c) >= 0.6}
    divider_text = (_mode_color(cover_lights, weights=cover_lights)
                    if cover_lights else (255, 255, 255))
    if divider_text in cover_lights:
        del cover_lights[divider_text]
    divider_muted = (_mode_color(cover_lights, weights=cover_lights)
                     if cover_lights else (213, 220, 228))

    primary_text = ((255, 255, 255) if _rel_luminance(primary_rgb) < 0.5
                    else ink_rgb)

    inv = _font_inventory(pptx_path)
    font = _pick_font(inv, available_fonts(fonts_md))
    palette = {k: _hex(v) for k, v in {
        "primary": primary_rgb, "secondary": secondary_rgb,
        "accent": accent_rgb, "bg": bg_rgb, "panel": panel_rgb,
        "ink": ink_rgb, "muted": muted_rgb, "line": line_rgb,
        "primary_text": primary_text, "divider_bg": divider_bg,
        "divider_text": divider_text, "divider_accent": accent_rgb,
        "divider_muted": divider_muted}.items()}
    if not dark_cover and "primary" in defaulted:
        # divider_bg 跟随 primary，primary 是默认值时它也是默认来源
        defaulted.append("divider_bg")
    return {"palette": palette,
            "fonts": {"display": font, "body": font},
            "dark_cover": dark_cover,
            "palette_defaulted": sorted(set(defaulted)),
            "evidence": {
                "content_bg": _hex(bg_rgb),
                "cover_bg": _hex(cover_rgb) if cover_rgb else None,
                "accent_freq": [(_hex(c), n) for c, n in accents[:6]],
                "text_colors": [(_hex(c), w) for c, w in
                                sorted(text_w.items(),
                                       key=lambda kv: -kv[1])[:6]],
                "latin_fonts": sorted(inv["latin"].items(),
                                      key=lambda kv: -kv[1])[:4],
                "ea_fonts": sorted(inv["ea"].items(),
                                   key=lambda kv: -kv[1])[:4]}}
