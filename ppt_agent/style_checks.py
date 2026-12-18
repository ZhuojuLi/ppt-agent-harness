"""Stage density, cover blend, statistical significance, and pack structure checks."""
from __future__ import annotations

import re
from typing import Any

import yaml

from . import style_packs as _sp
from .cover_design import is_free_cover
from .deck_init import PLACEHOLDER

FOOTER_IDS = {"foot-note", "page-no", "kicker"}
WHOLE_BRACKET = re.compile(r"【[^】]{1,30}】")


def _strings(value) -> Any:
    if isinstance(value, dict):
        for key, child in value.items():
            if key not in ("style", "fill", "border"):
                yield from _strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _strings(child)
    elif isinstance(value, str):
        yield value
# Template residue left on a finished stage slide (opt40 c10: "xx%", "20XX", "（≤24字）", "写清口径").
RESIDUE = re.compile(r"(?<![A-Za-z])(?:xx|XX)(?![A-Za-z])|20XX|（≤\d+字）|\(≤\d+字\)|写清口径|一句话）$")
# Blanks the model wrote itself for facts it did not have (gs-v2 ac02 cover: "答辩人：［姓名］ · 指导教师：［导师］").
# 待定/待确认 stay allowed: a plan may honestly mark an open item (te01 "接入范围与成功标准（待确认）").
AUTHORED_BLANK = re.compile(r"[\[［【〔(（]\s*(?:待补充|待填写?|姓名|名字|导师|指导教师|院系|学院|专业|学号|班级|"
                            r"学校|公司|公司名称|日期|电话|邮箱|联系方式|[Xx×]{2,})\s*[\]］】〕)）]")


def _text_elements(page) -> Any:
    for element in page.get("elements") or []:
        if isinstance(element, dict) and element.get("elementType") == "text" and isinstance(element.get("content"), dict):
            yield element


def _hex(value, colors) -> Any:
    value = str(value or "")
    value = colors.get(value[1:], value) if value.startswith("$") else value
    return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5)) if re.fullmatch(r"#[0-9A-Fa-f]{6}([0-9A-Fa-f]{2})?", value) else None


def _overlap(a, b) -> Any:
    return max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0])) * max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))


def _edge_matches(path, box, page_w, bg) -> Any:
    """True when the photo's inner edges (those not on the page border) already have the background tone,
    e.g. a product shot on black used on a dark theme: it blends without a fade."""
    try:
        from PIL import Image, ImageStat
        image = Image.open(path).convert("RGB")
    except Exception:  # noqa: BLE001 - missing/unreadable images are reported elsewhere
        return False
    w, h = image.size
    strips = []
    if box[0] > 4:
        strips.append(image.crop((0, 0, max(1, w // 25), h)))
    if box[0] + box[2] < page_w - 4:
        strips.append(image.crop((w - max(1, w // 25), 0, w, h)))
    return bool(strips) and all(sum(abs(a - b) for a, b in zip(ImageStat.Stat(s).mean, bg)) < 75 for s in strips)


def cover_blend_issues(project, page_no, page, issue) -> Any:
    """gs-v2 user review: covers that drop a hard-edged photo block beside the text look pasted-in; the good ones
    fade the photo into the background (gradient overlay) so image and title both read and feel like one piece."""
    if is_free_cover(page):
        return []
    colors = ((project.manifest.get("theme") or {}).get("colors") or {})
    page_w, page_h = (project.manifest.get("size") or (960, 540))[:2]
    background = page.get("background") or {}
    bg = _hex(background.get("color") if background.get("type", "solid") == "solid" else None, colors) or _hex("$bg", colors)
    elements = [e for e in page.get("elements") or [] if isinstance(e, dict)]
    issues = []
    for index, image in enumerate(elements):
        box = image.get("bounds")
        if image.get("elementType") != "image" or not (isinstance(box, list) and len(box) == 4):
            continue
        if box[2] * box[3] < 0.2 * page_w * page_h:
            continue
        if box[0] > 4 and box[1] > 4 and box[0] + box[2] < page_w - 4 and box[1] + box[3] < page_h - 4:
            continue   # a floating framed card (e.g. a UI screenshot with margins) is a deliberate design, not a pasted block
        above = [e for e in elements[index + 1:] if e.get("elementType") == "shape" and isinstance(e.get("bounds"), list)
                 and len(e["bounds"]) == 4 and _overlap(e["bounds"], box) > 0]
        if any((e.get("fill") or {}).get("type") == "gradient" for e in above):
            continue
        full_bleed = box[2] * box[3] >= 0.9 * page_w * page_h
        if full_bleed and any((e.get("fill") or {}).get("opacity") is not None for e in above):
            continue
        src = project.root / str(image.get("src", ""))
        if bg and src.is_file() and _edge_matches(src, box, page_w, bg):
            continue
        issues.append(issue("warn", "cover_image_hard_edge",
                            "cover photo sits as a hard-edged block: blend it into the background with a gradient shape "
                            "above it (fill {type: gradient, angle: 0, stops $bg opacity 1 → 0.88 → 0} over the edge that "
                            "faces the text, plus a bottom fade under footer text), or make it full-bleed with a gradient "
                            "scrim; keep the subject visible on the clear side and the title on the solid side",
                            page_no, image.get("elementId")))
    return issues


# gs-v2 ac02: "检索显著提升质量" on a single 240-question run with no test (4/4 runs, again 1/2 after the prompt rule).
SIGNIFICANT = re.compile(r"(?<![未无不非])显著(?!性)|significant(?:ly)?", re.I)
STAT_TEST = re.compile(r"p\s*[<=＜≤]\s*0?\.\d|p值|t检验|t-test|卡方|置信区间|confidence interval|bootstrap|Wilcoxon|McNemar|ANOVA|显著性水平", re.I)


EVIDENCE_PACKS = {"academic-defense", "analysis-decision", "management-report", "tech-engineering"}


def significance_issues(project, issue) -> list:
    """Evidence packs only: in a pitch or event deck "显著降低成本" is plain speech, not a statistical claim."""
    if project.manifest.get("style") not in EVIDENCE_PACKS:
        return []
    texts = [(n, e) for n, (_, _, page) in enumerate(project.pages, 1) if isinstance(page, dict)
             for e in page.get("elements") or [] if isinstance(e, dict)]
    if any(STAT_TEST.search(s) for _, e in texts for s in _strings(e)):
        return []
    found = []
    for page_no, element in texts:
        hit = next((s for s in _strings(element) if SIGNIFICANT.search(s) and not s.rstrip().endswith(("？", "?"))), None)
        if hit:
            found.append(issue("warn", "unsupported_significance",
                               f"'{hit[:40]}' claims significance but the deck shows no statistical test: state the "
                               "difference with its numbers (e.g. 高 7.5 个百分点, 单次运行) instead of 显著", page_no,
                               element.get("elementId")))
    return found


def stage_issues(project, issue) -> list:
    """Pack-scoped advisory checks (warnings): text budget, paragraphs, small text, layout rhythm, card grids.
    Only for decks built from a style pack (manifest style); the default skeleton is never checked here."""
    style = project.manifest.get("style")
    try:
        rules = yaml.safe_load((_sp.STYLES / style / "pack.yaml").read_text(encoding="utf-8")).get("checks") if style else None
    except (OSError, ValueError):
        rules = None
    if not rules:
        return []
    styles = (project.manifest.get("theme") or {}).get("textStyles") or {}
    typo = _sp.pack_typography(style)
    layouts = yaml.safe_load((_sp.STYLES / style / "pack.yaml").read_text(encoding="utf-8")).get("layouts") or {}
    issues, previous = significance_issues(project, issue), None
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict):
            continue
        layout = page.get("layout")
        free_design = page.get("designMode") == "free"
        if page.get("pageType") == "cover" and not free_design:
            issues += cover_blend_issues(project, page_no, page, issue)
        for element in page.get("elements") or []:
            blanks = sorted({m.group(0) for s in _strings(element) for m in AUTHORED_BLANK.finditer(s)})
            if blanks:
                issues.append(issue("error", "placeholder_text",
                                    f"blank to fill {blanks[:4]} on a finished slide: write the real value from the "
                                    "material, or delete that line/element when the user did not give it", page_no,
                                    element.get("elementId") if isinstance(element, dict) else None))
            if not isinstance(element, dict) or element.get("elementType") not in ("table", "chart"):
                continue
            left = sorted({s for s in _strings(element) if PLACEHOLDER in s or WHOLE_BRACKET.fullmatch(s.strip())})
            if left:
                issues.append(issue("error", "placeholder_text",
                                    f"{element['elementType']} still has template placeholders {left[:4]}: patch its "
                                    "rows/data/series with real or labelled example values (template numbers are not data)",
                                    page_no, element.get("elementId")))
        if free_design:
            continue
        if page.get("pageType") == "content":
            texts = [e for e in _text_elements(page) if e.get("elementId") not in FOOTER_IDS]
            chars = sum(len(str(e["content"].get("text", "")).replace("\n", "")) for e in texts)
            limit = (layouts.get(layout) or {}).get("max_chars", rules["max_page_chars"])
            if chars > limit:
                issues.append(issue("warn", "stage_dense_page",
                                    f"{chars} visible characters (stage budget ≤{limit}, layout {layout}): "
                                    "cut to short phrases or split into two pages; do not shrink the font", page_no))
            for e in texts:
                text = str(e["content"].get("text", "")).replace("\n", "")
                if len(text) > rules["max_block_chars"]:
                    issues.append(issue("warn", "stage_paragraph",
                                        f"{len(text)}-character block: stage slides use phrases (≤{rules['max_block_chars']}); "
                                        "keep the claim, drop the explanation", page_no, e.get("elementId")))
        for e in _text_elements(page):
            residue = RESIDUE.search(str(e["content"].get("text", "")))
            if residue:
                issues.append(issue("warn", "stage_template_residue",
                                    f"'{residue.group(0)}' is fill-in template text: write the real or clearly labelled "
                                    "example content (see the pack's style.md) instead of a blank to fill", page_no, e.get("elementId")))
            style_ref = str(e["content"].get("style", "")).lstrip("$")
            size = e["content"].get("fontSize") or (styles.get(style_ref) or {}).get("fontSize")
            if typo and isinstance(size, (int, float)) and not isinstance(size, bool):
                floor = _sp.size_floor(_sp.text_role(e, e["content"], float(size), typo, styles), e["content"].get("text", ""), typo)
                # A three-line sentence at display size next to 14pt text (1.8 brief page) reads as a size jump.
                if size >= 28 and _sp._visible(e["content"].get("text", "")) > 40:
                    issues.append(issue("warn", "stage_display_paragraph",
                                        f"{_sp._visible(e['content'].get('text', ''))}-character sentence at {size}pt: keep "
                                        "display size for a short claim and put the rest in body text, or use "
                                        "$statement", page_no, e.get("elementId")))
                if size < floor:
                    issues.append(issue("warn", "stage_small_text",
                                        f"{size}pt text (pack minimum {floor:g}pt): render enlarges it, so cut words "
                                        "or give the box room instead of shrinking", page_no, e.get("elementId")))
        if layout and layout == previous and layout not in rules.get("repeat_ok", []):
            issues.append(issue("warn", "stage_repeated_layout",
                                f"same layout '{layout}' as the previous page: alternate layouts so the deck has rhythm", page_no))
        previous = layout
        if layout not in rules.get("grid_ok", []):
            boxes = {}
            for e in page.get("elements") or []:
                b = e.get("bounds") if isinstance(e, dict) else None
                if (isinstance(e, dict) and e.get("elementType") == "shape" and e.get("shapeName", "rect") in ("rect", "roundRect")
                        and isinstance(b, list) and len(b) == 4 and b[2] >= 120 and b[3] >= 90 and (e.get("fill") or {}).get("color")):
                    boxes[(round(b[2] / 8), round(b[3] / 8))] = boxes.get((round(b[2] / 8), round(b[3] / 8)), 0) + 1
            if boxes and max(boxes.values()) >= 3:
                issues.append(issue("warn", "stage_card_grid",
                                    f"{max(boxes.values())} equal filled boxes form a card grid: use this pack's layouts "
                                    "(see its style.md) with whitespace, lines and type contrast instead", page_no))
    return issues


PAGE_TYPES = ("cover", "toc", "divider", "content", "end", "any")
SLOT_LIMIT = re.compile(r"≤\s*\d+\s*字")


def slot_capacity(element, text_styles) -> int:
    """Rough CJK capacity of a text box (80 %), used to suggest '≤N字' for a slot."""
    content = element.get("content") or {}
    style = text_styles.get(str(content.get("style", "")).lstrip("$"), {})
    size = float(content.get("fontSize") or style.get("fontSize") or 14)
    line = float(content.get("lineHeight") or style.get("lineHeight") or 1.3)
    w, h = (element.get("bounds") or [0, 0, 100, 20])[2:4]
    per_line, lines = max(1, int((w - 4) // size)), max(1, int(h // (size * line)))
    return max(2, int(per_line * lines * 0.8))
TOKEN = re.compile(r"'\$([a-z_]+)'")
REQUIRED_CHECKS = ("max_page_chars", "max_block_chars", "min_font")


def pack_problems(pack_id: str) -> list[str]:
    """Static validation of one pack directory (no model, no rendering). Empty list = structurally sound.
    Used by scripts/check_style_pack.py and tests; does not need the pack to be enabled."""
    root, problems = _sp.STYLES / pack_id, []
    try:
        pack = yaml.safe_load((root / "pack.yaml").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [f"pack.yaml unreadable: {exc}"]
    for key in ("id", "name", "when", "default_theme", "themes", "layouts", "checks", "next"):
        if not pack.get(key):
            problems.append(f"pack.yaml missing '{key}'")
    if problems:
        return problems
    if pack["id"] != pack_id:
        problems.append(f"pack.yaml id '{pack['id']}' must equal the directory name '{pack_id}'")
    if "TODO" in str(pack["name"]) + str(pack["when"]) or "TODO" in ((root / "style.md").read_text(encoding="utf-8")
                                                                     if (root / "style.md").is_file() else ""):
        problems.append("TODO left in pack.yaml name/when or style.md (scaffold not finished)")
    if "不用于" not in str(pack["when"]):
        problems.append("'when' must state exclusions ('不用于：...') so packs do not steal each other's requests")
    if pack["default_theme"] not in pack["themes"]:
        problems.append("default_theme is not one of themes")
    missing = [k for k in REQUIRED_CHECKS if k not in pack["checks"]]
    if missing:
        problems.append(f"checks missing {missing}")
    themes, themes_styles = {}, {}
    for name, file in pack["themes"].items():
        try:
            manifest = yaml.safe_load((root / file).read_text(encoding="utf-8"))
            text = (root / file).read_text(encoding="utf-8")
            if "title: 【待填：演示标题】" not in text or "totalPages:" not in text:
                problems.append(f"theme {name}: keep the 'title: 【待填：演示标题】' and 'totalPages:' lines (init_deck replaces them)")
            themes[name] = set(manifest["theme"]["colors"]) | set(manifest["theme"]["textStyles"])
            if name == pack["default_theme"]:
                themes_styles.update(manifest["theme"]["textStyles"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"theme {name} ({file}) unreadable: {exc}")
    kinds = set()
    style_md = (root / "style.md").read_text(encoding="utf-8") if (root / "style.md").is_file() else ""
    if not style_md:
        problems.append("style.md missing")
    for layout, spec in pack["layouts"].items():
        where = f"layout {layout}"
        if spec.get("pageType") not in PAGE_TYPES:
            problems.append(f"{where}: pageType must be one of {PAGE_TYPES}")
            continue
        kinds.add(spec["pageType"])
        if not spec.get("budget"):
            problems.append(f"{where}: budget (text limit the model plans with) is required")
        if style_md and f"| {layout} |" not in style_md and f"`{layout}`" not in style_md:
            problems.append(f"{where}: not described in style.md (add it to the layout table)")
        try:
            raw = (root / "pages" / spec["file"]).read_text(encoding="utf-8")
            page = yaml.safe_load(raw)
        except (OSError, ValueError, KeyError) as exc:
            problems.append(f"{where}: page file unreadable: {exc}")
            continue
        expected = "content" if spec["pageType"] == "any" else spec["pageType"]
        if page.get("pageType") != expected:
            problems.append(f"{where}: page file pageType '{page.get('pageType')}' should be '{expected}'")
        if bool(page.get("headerless")) != bool(spec.get("headerless")):
            problems.append(f"{where}: headerless differs between pack.yaml and the page file")
        ids = [e.get("elementId") for e in page.get("elements") or []]
        if len(ids) != len(set(ids)):
            problems.append(f"{where}: duplicate elementId")
        for needed in ("title", "page-no"):
            if needed not in ids:
                problems.append(f"{where}: needs a '{needed}' element")
        for e in page.get("elements") or []:
            b = e.get("bounds")
            if not (isinstance(b, list) and len(b) == 4 and b[0] >= 0 and b[1] >= 0 and b[0] + b[2] <= 960 and b[1] + b[3] <= 540):
                problems.append(f"{where}: element {e.get('elementId')} bounds {b} outside the 960x540 canvas")
        odd = sorted({m for m in re.findall(r"【[^】]*】", raw) if not m.startswith(PLACEHOLDER)})
        if odd:
            problems.append(f"{where}: placeholders must start with 【待填 so checks catch them if left unfilled: {odd[:4]}")
        for e in page.get("elements") or []:
            text = str((e.get("content") or {}).get("text", "")) if isinstance(e.get("content"), dict) else ""
            if PLACEHOLDER in text and not SLOT_LIMIT.search(text) and e.get("elementId") not in ("kicker",):
                problems.append(f"{where}: text slot {e.get('elementId')} needs a length limit '≤N字' "
                                f"(about {slot_capacity(e, themes_styles)} fits its box)")
        for token in sorted(set(TOKEN.findall(raw))):
            for name, defined in themes.items():
                if token not in defined:
                    problems.append(f"{where}: token ${token} is not defined in theme {name}")
    if not kinds & {"cover", "any"} or not kinds & {"end", "any"}:
        problems.append("a pack needs a cover layout and an end layout (decks of 4+ pages must start/end with them)")
    return problems


def all_packs() -> list[str]:
    return sorted(p.parent.name for p in _sp.STYLES.glob("*/pack.yaml"))
