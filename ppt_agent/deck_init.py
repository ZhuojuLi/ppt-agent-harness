"""Deck skeleton for creation tasks: one design contract, stable header/footer, planned page types.

The model still decides the page plan, palette and every content area. This module only turns that
plan into a consistent starting project so pages don't drift apart (v1.1 场景1/2 反馈：格式过于放飞).
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import yaml

SKELETON = Path(__file__).parent / "skills" / "ppt-maker" / "assets" / "skeleton"
PAGE_TYPES = ("cover", "toc", "divider", "content", "end")
PATTERNS = ("free", "list", "kpi", "chart", "process", "cards", "table")
PLACEHOLDER = "【待填"
# Divider titles are chapter names. Weighted length: CJK = 1, ASCII = 0.5. Cover/end titles had a 20-unit cap
# (v1.2 c8: a 21-unit conclusion wrapped into the subtitle); user decision 11-07: drop it. Across opt45-opt51 it
# rejected 26 whole init_deck plans, 18 of them readable decision/recommendation end titles of 21-28 units.
# A title that really does not fit is still caught by the rendered overflow/occlusion checks.
TITLE_LIMITS = {"divider": 14}


def title_units(text: str) -> float:
    return sum(0.5 if ord(ch) < 128 else 1 for ch in str(text).strip())


def title_problem(kind: str, text: str) -> str | None:
    limit = TITLE_LIMITS.get(kind)
    if limit and title_units(text) > limit:
        return (f"{kind} title '{text}' is {title_units(text):g} units (> {limit}). A {kind} title is the deck/"
                "chapter name, e.g. '2026年第一季度招聘复盘', not a conclusion sentence; put numbers and "
                "conclusions in the subtitle or a content page")
    return None
TEMPLATES = {"cover": "01-cover.page", "toc": "02-toc.page", "divider": "03-divider.page", "end": "09-end.page",
             "list": "04-content-list.page", "kpi": "10-content-kpi.page", "chart": "05-content-chart.page",
             "process": "06-content-process.page", "cards": "07-content-cards.page", "table": "08-content-table.page"}


def _quote(text: str) -> str:
    return json.dumps(str(text), ensure_ascii=False)  # JSON strings are valid YAML flow scalars


def _set_text(page: str, element_id: str, text: str) -> str:
    pattern = re.compile(r"(elementId: %s, elementType: text, .*?content: \{text: )('[^']*'|\"[^\"]*\")"
                         % re.escape(element_id))
    return pattern.sub(lambda m: m.group(1) + _quote(text), page, count=1)


def _toc_rows(template: str, chapters: list[str]) -> str:
    """Rebuild TOC rows for the real chapter count (1-6), evenly spaced in the content area."""
    head, _, rest = template.partition("- {elementId: badge-1,")
    footer = rest[rest.index("- {elementId: foot-note"):]
    if len(chapters) > 5:
        return head + _toc_two_columns(chapters) + footer
    step = min(86, 340 // max(1, len(chapters)))
    rows = []
    for i, name in enumerate(chapters, 1):
        y = 150 + (i - 1) * step
        rows.append(
            f"- {{elementId: badge-{i}, elementType: shape, shapeName: rect, bounds: [60, {y}, 40, 40], fill: {{}}, border: {{color: '$primary', width: 1}}}}\n"
            f"- {{elementId: badge-{i}-num, elementType: text, bounds: [60, {y}, 40, 40], content: {{text: '{i:02d}', style: '$badge'}}}}\n"
            f"- {{elementId: chapter-{i}, elementType: text, bounds: [124, {y + 5}, 340, 31], content: {{text: {_quote(name)}, style: '$h3', fontSize: 19, fontFamily: Noto Serif CJK SC, color: '$primary', align: [left, middle]}}}}\n"
            f"- {{elementId: chapter-{i}-desc, elementType: text, bounds: [480, {y + 8}, 420, 26], content: {{text: '【待填：本章解决什么，一句话】', style: '$note', fontSize: 13, align: [right, middle]}}}}\n")
    return head + "".join(rows) + footer


def _toc_two_columns(chapters: list[str]) -> str:
    """6-10 chapters: two columns, name with its one-line description underneath (no overlap)."""
    per_column = (len(chapters) + 1) // 2
    step = min(76, 340 // per_column)
    rows = []
    for i, name in enumerate(chapters, 1):
        column, row = divmod(i - 1, per_column)
        x, y = 60 + column * 430, 146 + row * step
        rows.append(
            f"- {{elementId: badge-{i}, elementType: shape, shapeName: rect, bounds: [{x}, {y}, 36, 36], fill: {{}}, border: {{color: '$primary', width: 1}}}}\n"
            f"- {{elementId: badge-{i}-num, elementType: text, bounds: [{x}, {y}, 36, 36], content: {{text: '{i:02d}', style: '$badge'}}}}\n"
            f"- {{elementId: chapter-{i}, elementType: text, bounds: [{x + 52}, {y - 2}, 350, 24], content: {{text: {_quote(name)}, style: '$h3', color: '$primary', align: [left, middle]}}}}\n"
            f"- {{elementId: chapter-{i}-desc, elementType: text, bounds: [{x + 52}, {y + 22}, 350, 20], content: {{text: '【待填：本章解决什么，一句话】', style: '$note', align: [left, middle]}}}}\n")
    return "".join(rows)


def init_deck(target: Path, title: str, pages: list[dict], display_path: str | None = None,
              require_bookends: bool = True) -> dict:
    if target.exists() and any(target.iterdir()):
        raise ValueError("init_deck target must be a new or empty directory")
    if not pages:
        raise ValueError("Plan at least one page")
    total = len(pages)
    chapters = [p["title"] for p in pages if p["type"] == "divider"]
    if require_bookends and total >= 4 and (pages[0].get("type") != "cover" or pages[-1].get("type") != "end"):
        # v1.2 replay c8 planned five bare content pages: no title page, no closing page.
        raise ValueError("A deck of 4+ pages starts with a cover page and ends with an end page "
                         "(name-style cover title; end page = closing actions/summary). Add them to the plan.")
    # Validate the whole plan before writing anything, so a rejected call never leaves a
    # half-built directory that blocks the corrected retry.
    for index, plan in enumerate(pages, 1):
        if plan.get("type") not in PAGE_TYPES or not plan.get("title"):
            raise ValueError(f"page {index}: type must be one of {PAGE_TYPES} and title is required")
        if plan.get("pattern") and plan["pattern"] not in PATTERNS:
            raise ValueError(f"page {index}: pattern must be one of {PATTERNS}")
    (target / "pages").mkdir(parents=True, exist_ok=True)
    files, chapter_no, chapter_name, summary = [], 0, None, []
    has_explicit_pattern = any(p.get("pattern") and p.get("pattern") != "free" for p in pages)
    free_default = os.getenv("PPT_DESIGN_MODE", "free").strip().lower() != "template"
    for index, plan in enumerate(pages, 1):
        kind = plan["type"]
        raw_pattern = plan.get("pattern")
        if raw_pattern == "free" or (raw_pattern is None and not has_explicit_pattern and free_default and require_bookends):
            if kind == "divider":
                chapter_no += 1
                chapter_name = plan["title"]
            page_obj = {
                "designMode": "free",
                "pageType": kind,
                "headerless": True,
                "title": plan["title"],
                "background": {"type": "solid", "color": "$dark" if kind in ("cover", "divider", "end") else "$bg"},
                "elements": [],
            }
            page = yaml.safe_dump(page_obj, allow_unicode=True, sort_keys=False, width=1000)
            name = f"pages/{index:02d}-{kind}.page"
            (target / name).write_text(page, encoding="utf-8")
            files.append(name)
            slots = {}
            if kind == "toc" and chapters:
                slots["chapters_verbatim"] = f"Include all {len(chapters)} chapters verbatim on page 2: {chapters}"
            summary.append({"page": index, "file": f"{(display_path or target.name).rstrip('/')}/{name}",
                            "type": kind, "designMode": "free", "slots": slots})
            continue
        pattern = raw_pattern or "list"   # ignored for non-content pages
        key = pattern if kind == "content" else kind
        page = (SKELETON / "pages" / TEMPLATES[key]).read_text(encoding="utf-8")
        page = re.sub(r"'\d\d / \d\d'", f"'{index:02d} / {total:02d}'", page)
        if kind == "divider":
            chapter_no += 1
            chapter_name = plan["title"]
            page = page.replace("text: '01', fontFamily", f"text: '{chapter_no:02d}', fontFamily")
            page = page.replace("content: {text: '01', style: '$badge'", f"content: {{text: '{chapter_no:02d}', style: '$badge'")
            page = page.replace("PART 01 · 共 04 章", f"PART {chapter_no:02d} · 共 {len(chapters):02d} 章")
        if kind == "toc" and chapters:
            page = _toc_rows(page, chapters)
        if kind in ("content", "toc") and "kicker" in page:
            label = ("目录 · CONTENTS" if kind == "toc" else
                     f"{chapter_no:02d} · {chapter_name}" if chapter_name else title)
            page = _set_text(page, "kicker", label)
        page = _set_text(page, "title", plan["title"])
        name = f"pages/{index:02d}-{key}.page"
        (target / name).write_text(page, encoding="utf-8")
        files.append(name)
        slots = {}
        for e in yaml.safe_load(page)["elements"]:
            if isinstance(e.get("content"), dict) and PLACEHOLDER in str(e["content"].get("text", "")):
                slots[e["elementId"]] = e["content"]["text"]
            elif e.get("elementType") == "table":
                slots[e["elementId"]] = (f"table: patch with the COMPLETE 'rows' list ({len(e['rows'])} rows incl. header, "
                                         f"{len(e['columnWidths'])} columns; each cell {{text: ...}}); also columnWidths/"
                                         "rowHeights if the shape changes. Lists are replaced whole, not merged.")
            elif e.get("elementType") == "chart":
                slots[e["elementId"]] = ("chart: patch data: {cols: [类别, 数值], rows: [[A, 3], [B, 5]]} — cols are column-name "
                                         "strings, rows are lists of plain values — plus series [{type, name, encode: {x: 类别, "
                                         "y: 数值}}] naming those columns. Lists are replaced whole.")
        summary.append({"page": index, "file": f"{(display_path or target.name).rstrip('/')}/{name}", "type": kind,
                        **({"pattern": pattern} if kind == "content" else {}), "slots": slots})
    manifest = (SKELETON / "deck.pptd").read_text(encoding="utf-8")
    manifest = manifest.replace("title: 【待填：演示标题】", f"title: {_quote(title)}")
    manifest = manifest[:manifest.index("totalPages:")] + yaml.safe_dump(
        {"totalPages": total, "pages": files}, allow_unicode=True, sort_keys=False)
    (target / "deck.pptd").write_text(manifest, encoding="utf-8")
    theme = yaml.safe_load(manifest)["theme"]
    return {"project": str(target), "pages": summary,
            "palette_tokens": theme["colors"], "text_styles": sorted(theme["textStyles"]),
            "next": ("1) Edit deck.pptd theme.colors to the palette chosen for this topic (keep token names). "
                     "2) Fill pages with patch_pptd using the slots above, e.g. updates=[{elementId: 'item-1', "
                     "content: {text: '...'}}]; delete unused optional elements with {elementId, delete: true}. "
                     "Several patch_pptd calls (several pages) may go in one response; no need to read_file first. "
                     "Rewrite a whole page with write_file only when its content area needs a different structure "
                     "(keep kicker/title/head-rule/footer/page-no unchanged). "
                     "3) render_pptd. Placeholders left in any page are a check error.")}
