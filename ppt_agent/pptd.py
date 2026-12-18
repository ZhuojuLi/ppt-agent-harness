"""PPTD v2 adapter backed by the audited local PPTD checker/renderer snapshot."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from typing import Any

from .cover_design import is_free_cover
from .deck_init import PLACEHOLDER, title_problem
from .pptd_backend.pptd import check_project, load_project
from .pptd_backend.render import render
from .storage import atomic_json, digest

HEX = re.compile(r"^#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?$")
HEADER_IDS = ("kicker", "title", "head-rule")


def _issue(level, code, detail, page=None, element=None) -> dict[str, Any]:
    return {"level": level, "code": code, "page": page, "elementId": element, "detail": detail}


def _texts(value) -> Any:
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "text" and isinstance(child, str):
                yield child
            else:
                yield from _texts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _texts(child)


def _literal_colors(value, found) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key != "text":
                _literal_colors(child, found)
    elif isinstance(value, list):
        for child in value:
            _literal_colors(child, found)
    elif isinstance(value, str) and HEX.match(value):
        found.add(value.upper()[:7])


def _placeholders(project) -> Any:
    issues = []
    photos = {}
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        for element in page.get("elements") or []:
            if not isinstance(element, dict) or element.get("elementType") != "image" or not element.get("src"):
                continue
            path = (project.root / element["src"]).resolve()
            key = digest(path) if path.is_relative_to(project.root) and path.is_file() else element["src"]
            photos.setdefault(key, set()).add(page_no)
            # Index by element identity as well; filenames can change without changing the photo.
            photos[(page_no, element["elementId"])] = key
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        for element in (page.get("elements") if isinstance(page, dict) else None) or []:
            if isinstance(element, dict) and PLACEHOLDER in str(element.get("src", "")):
                issues.append(_issue("error", "placeholder_text",
                                     "Image slot still has its placeholder src: point src to a real image saved in this "
                                     "project (media/...), or delete the element and its overlay",
                                     page_no, element.get("elementId")))
            if isinstance(element, dict) and any(PLACEHOLDER in t for t in _texts(element)):
                issues.append(_issue("error", "placeholder_text",
                                     "Skeleton placeholder 【待填…】 remains; write real content or delete the element",
                                     page_no, element.get("elementId")))
            reused = (isinstance(element, dict) and page.get("new_page_from_layout") and
                      photos.get(photos.get((page_no, element.get("elementId"))), set()) - {page_no})
            if reused or (isinstance(element, dict) and element.get("placeholder_image") and not page.get("new_page_from_layout")):
                issues.append(_issue("error", "placeholder_image",
                                     "This new page reuses a photo already shown on another page: patch src to an unused "
                                     "original image (see assemble_pages unused_images), or delete the element. "
                                     "Renaming the file or clearing a flag does not change the photo.", page_no, element.get("elementId")))
    return issues


def _is_free_page(page: dict) -> bool:
    return isinstance(page, dict) and (
        is_free_cover(page) or page.get("layout") == "free" or page.get("designMode") == "free"
    )


_TOC_TITLE = re.compile(r"目录|contents|agenda|议程|纲要|导航", re.I)
_CN_CH_PREFIX = re.compile(r"(?:^|\s)(?:[一二三四五六七八九十]+、|第[一二三四五六七八九十0-9]+章)")
_DIVIDER_FRACTION = re.compile(r"^\(?\s*0?\d+\s*/\s*0?\d+\s*\)?$")


def _toc_consistency(project) -> Any:
    """Advisory checks for TOC position/alignment, duplicate numbering, TOC watermark numbers,
    orphan chapter dividers, and ambiguous (03 / 04) divider fraction labels."""
    issues = []
    toc_pages = []
    dividers = []
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict):
            continue
        kind = page.get("pageType")
        elements = [e for e in page.get("elements") or [] if isinstance(e, dict)]
        all_texts = [t.strip() for t in _texts(page) if isinstance(t, str) and t.strip()]
        title_el = next((e for e in elements if e.get("elementId") == "title"), None)
        title_text = str(((title_el or {}).get("content") or {}).get("text", "")).strip() or str(page.get("title", "")).strip()
        is_toc = kind == "toc" or (bool(title_text) and bool(_TOC_TITLE.search(title_text)) and page_no <= max(4, len(project.pages) // 2))
        if is_toc:
            toc_pages.append((page_no, " ".join(all_texts), all_texts, elements))
        if kind == "divider":
            dividers.append((page_no, title_text or (all_texts[0] if all_texts else ""), all_texts, elements))
            # Check for redundant/confusing "( 03 / 04 )" fraction label alongside large chapter numeral
            has_big_num = any(
                e.get("elementType") == "text"
                and float((e.get("content") or {}).get("fontSize") or 0) >= 60
                and re.fullmatch(r"0?\d", str((e.get("content") or {}).get("text", "")).strip())
                for e in elements
            )
            if has_big_num:
                for e in elements:
                    if e.get("elementType") != "text":
                        continue
                    txt = str((e.get("content") or {}).get("text", "")).strip()
                    if _DIVIDER_FRACTION.match(txt):
                        issues.append(_issue(
                            "warn", "divider_redundant_label",
                            f"Divider page has ambiguous '{txt}' label alongside a large chapter numeral; "
                            "remove the fraction label so readers don't misread it as mixed chapters.",
                            page_no, e.get("elementId")))
    for toc_no, toc_blob, toc_texts, toc_elements in toc_pages:
        if toc_no != 2:
            issues.append(_issue(
                "warn", "toc_position",
                f"TOC is on page {toc_no}; keep the TOC immediately after the cover on page 2 (no body pages before TOC).",
                toc_no))
        # Check for duplicate Arabic + Chinese numbering (e.g. '01' + '一、研究背景')
        has_arabic_nums = sum(1 for t in toc_texts if re.fullmatch(r"0?[1-9]", t)) >= 2
        has_cn_prefixes = sum(1 for t in toc_texts if _CN_CH_PREFIX.search(t)) >= 2
        if has_arabic_nums and has_cn_prefixes:
            issues.append(_issue(
                "warn", "toc_duplicate_numbering",
                "TOC duplicates Arabic numbers (01/02/...) with Chinese numeral prefixes (一、/二、/...); "
                "strip Chinese prefixes and keep one clean numeric sequence across TOC and headers.",
                toc_no))
        # Check for oversized standalone chapter-count watermark numeral (e.g. '04' at 78pt) on TOC
        for e in toc_elements:
            if e.get("elementType") != "text":
                continue
            txt = str((e.get("content") or {}).get("text", "")).strip()
            fs = float((e.get("content") or {}).get("fontSize") or 0)
            if fs >= 48 and re.fullmatch(r"0?\d{1,2}", txt):
                issues.append(_issue(
                    "warn", "toc_watermark_number",
                    f"TOC page has an oversized standalone numeral ('{txt}' at {fs:.0f}pt); "
                    "remove it so readers don't mistake total chapter count for chapter/page number.",
                    toc_no, e.get("elementId")))
        if dividers:
            if len(dividers) == 1 and len(project.pages) >= 6:
                issues.append(_issue(
                    "warn", "orphan_divider",
                    f"Deck has only 1 lone chapter divider (page {dividers[0][0]}) while TOC lists multiple chapters; "
                    "either give every chapter a consistent divider or remove the lone divider.",
                    dividers[0][0]))
            compact_toc = re.sub(r"\s+", "", toc_blob)
            missing = [title for _, title, _, _ in dividers if title and re.sub(r"\s+", "", title) not in compact_toc]
            if missing:
                issues.append(_issue(
                    "warn", "toc_body_mismatch",
                    f"TOC on page {toc_no} does not match divider chapter title(s) verbatim: {missing}. "
                    f"Expected all {len(dividers)} chapters ({[t for _, t, _, _ in dividers]}) to match word-for-word.",
                    toc_no))
    if not toc_pages and len(dividers) == 1 and len(project.pages) >= 8:
        issues.append(_issue(
            "warn", "orphan_divider",
            f"Deck has only 1 lone chapter divider (page {dividers[0][0]}); "
            "chapter dividers should be symmetrical across all chapters or omitted consistently.",
            dividers[0][0]))
    issues.extend(_content_bg_polarity(project))
    issues.extend(_free_cover_restraint(project))
    issues.extend(_fake_textbox_table(project))
    issues.extend(_duplicate_photos(project))
    issues.extend(_white_photo_on_dark_bg(project))
    return issues


def _white_photo_on_dark_bg(project) -> Any:
    """Advisory check: catch opaque bright-white studio product photos pasted directly onto dark slides
    (creating a harsh white sticker box like a raw JPEG pasted over charcoal)."""
    from .cover_craft import is_white_backdrop
    manifest = project.manifest if isinstance(project.manifest, dict) else {}
    colors = (manifest.get("theme") or {}).get("colors") or {}

    def resolve(val) -> Any:
        if not isinstance(val, str):
            return None
        s = val.strip()
        if s.startswith("$"):
            s = str(colors.get(s[1:], "")).strip()
        return s if HEX.match(s) else None

    issues = []
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict):
            continue
        bg = page.get("background")
        raw = bg.get("color") if isinstance(bg, dict) else (bg if isinstance(bg, str) else None)
        lum = _hex_lum(resolve(raw) or resolve(colors.get("bg")))
        if lum is None or lum >= 0.25:
            continue
        for e in (page.get("elements") or []):
            if not isinstance(e, dict) or e.get("elementType") != "image" or not e.get("src"):
                continue
            src = str(e["src"])
            if PLACEHOLDER in src:
                continue
            b = e.get("bounds") if isinstance(e.get("bounds"), list) and len(e["bounds"]) >= 4 else [0, 0, 300, 200]
            if float(b[2]) < 140 and float(b[3]) < 140:
                continue
            path = (project.root / src).resolve()
            if path.is_relative_to(project.root) and path.is_file() and is_white_backdrop(path):
                stem = path.stem
                issues.append(_issue(
                    "warn", "white_photo_on_dark_bg",
                    f"Image '{src}' has a bright-white studio background pasted directly on a dark slide, creating a "
                    f"harsh white sticker cutout. Run `python3 -m ppt_agent.cover_craft cutout {project.root.name}/{src} "
                    f"{project.root.name}/media/{stem}-cutout.png` to strip the white background into a crisp transparent PNG "
                    "(or place the product on a matching light studio canvas).",
                    page_no, e.get("elementId")))
    return issues


def _duplicate_photos(project) -> Any:
    """Advisory check: never repeat the same large photo across two slides (e.g. Cover P1 reused on Closing)."""
    seen: dict[str, list[tuple[int, str]]] = {}
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict):
            continue
        for e in (page.get("elements") or []):
            if not isinstance(e, dict) or e.get("elementType") != "image" or not e.get("src"):
                continue
            src = str(e["src"])
            if PLACEHOLDER in src:
                continue
            b = e.get("bounds") if isinstance(e.get("bounds"), list) and len(e["bounds"]) >= 4 else [0, 0, 300, 200]
            # Ignore small corner logos/badges (<=120x120pt)
            if float(b[2]) <= 120 and float(b[3]) <= 120:
                continue
            path = (project.root / src).resolve()
            key = digest(path) if path.is_relative_to(project.root) and path.is_file() else src
            seen.setdefault(key, []).append((page_no, src))
    issues = []
    for hits in seen.values():
        pages = sorted({p for p, _ in hits})
        if len(pages) >= 2:
            src = hits[-1][1]
            issues.append(_issue(
                "warn", "duplicate_photo",
                f"Large photo '{src}' is reused across multiple pages {pages}. "
                "Never repeat the cover photo on the closing slide or reuse the same photo on two slides — "
                "either use a distinct authentic image or make the closing slide clean typography + CTA.",
                pages[-1]))
    return issues


def _fake_textbox_table(project) -> Any:
    """Advisory check: detect slides that mimic a multi-row table using 16+ tiny aligned textboxes
    instead of using visual proportion bars / charts or a native elementType: table."""
    issues = []
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict) or not _is_free_page(page):
            continue
        elements = [e for e in (page.get("elements") or []) if isinstance(e, dict)]
        if any(e.get("elementType") == "table" for e in elements):
            continue
        small_texts = [
            e for e in elements
            if e.get("elementType") == "text"
            and isinstance(e.get("bounds"), list) and len(e["bounds"]) >= 4
            and float(e["bounds"][3]) <= 34
        ]
        if len(small_texts) < 16:
            continue
        # Group by rounded Y coordinate (bucketed to 6pt) to spot >=4 table-like rows with >=3 columns each
        rows_by_y: dict[int, int] = Counter()
        for e in small_texts:
            y_bucket = round(float(e["bounds"][1]) / 6.0)
            rows_by_y[y_bucket] += 1
        grid_rows = [y for y, cnt in rows_by_y.items() if cnt >= 3]
        if len(grid_rows) >= 5:
            issues.append(_issue(
                "warn", "fake_textbox_table",
                f"Page {page_no} hand-assembles a {len(grid_rows)}-row table out of {len(small_texts)} tiny textboxes. "
                "For demographic/proportion/distribution data, replace it with a native chart or visual 100% stacked "
                "proportion bars; if a real comparison matrix is needed, use native elementType: table with explicit columnWidths.",
                page_no))
    return issues


_COVER_LOGISTICS_RE = re.compile(
    r"(?:\b\d{1,2}:\d{2}\s*[–—\-~～]\s*\d{1,2}:\d{2}\b|场地\s*[:：]|汇报范围\s*[:：]|数据周期\s*[:：]|"
    r"方案草案|内容整理自|数据来源\s*[:：]|公开报道|汇报内容以|内部经营材料)"
)


def _free_cover_restraint(project) -> Any:
    """Advisory check on free-designed covers: keep page 1 unhurried and minimalist
    (<=4 visible text blocks, <=75 chars, no footnote/source/logistics disclaimers, and ensure
    named brand/product subjects aren't buried as tiny eyebrow text)."""
    if not project.pages:
        return []
    _, _, page = project.pages[0]
    if not (is_free_cover(page) or _is_free_page(page)):
        return []
    text_blocks = []
    block_sizes = []
    for e in (page.get("elements") or []):
        if not isinstance(e, dict) or e.get("elementType") != "text":
            continue
        t = "".join(s.strip() for s in _texts(e) if isinstance(s, str)).strip()
        if len(t) >= 3:
            text_blocks.append(t)
            c = e.get("content") or {}
            fs = float(c.get("fontSize") or 0)
            if not fs and isinstance(c.get("paragraphs"), list):
                fs = max((float(r.get("fontSize") or 0) for p in c["paragraphs"]
                          for r in (p.get("runs") or []) if isinstance(r, dict)), default=0.0)
            block_sizes.append((t, fs))
    total_chars = sum(len(t) for t in text_blocks)
    blob = " ".join(text_blocks)
    logistics_hit = _COVER_LOGISTICS_RE.search(blob)
    reasons = []
    if len(text_blocks) >= 5:
        reasons.append(f"{len(text_blocks)} text blocks (target 2-3 clean blocks: bold main title + 1 subtitle + optional short date)")
    if total_chars > 75:
        reasons.append(f"{total_chars} chars (target 15-50 chars)")
    if logistics_hit:
        reasons.append(f"footnote/logistics clutter '{logistics_hit.group(0)}' does not belong on page 1")
    # Catch named brand/product in manifest title being shrunk to tiny kicker (<24pt) while a slogan dominates
    deck_title = str((project.manifest or {}).get("title") or "")
    brand_tokens = [tok for tok in re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", deck_title) if tok.lower() not in {"deck", "slide", "slides", "demo"}]
    for tok in brand_tokens:
        tok_low = tok.lower()
        hits = [fs for txt, fs in block_sizes if tok_low in re.sub(r"\s+", "", txt).lower() and fs > 0]
        max_any = max((fs for _, fs in block_sizes), default=0.0)
        if hits and max(hits) < 28 and max_any >= 38:
            reasons.append(f"core subject/product '{tok}' is tiny ({max(hits):.0f}pt) instead of being the main headline ({max_any:.0f}pt)")
            break
    if reasons:
        issues = [_issue(
            "warn", "cover_overcrowded",
            "Cover page needs refinement (" + "; ".join(reasons) + "). "
            "Pass the 3-second test: make the core subject/product name the huge main headline (48-64pt), keep ONLY "
            "1 short subtitle (zero repetition), remove all source/note/logistics small print, and preserve 40-60% calm whitespace.",
            1)]
    else:
        issues = []
    # Catch tall vertical divider lines / narrow accent bars (w<=10, h>=220) splitting off an empty right region on covers
    elements = [e for e in (page.get("elements") or []) if isinstance(e, dict)]
    for e in elements:
        b = e.get("bounds") if isinstance(e.get("bounds"), list) and len(e["bounds"]) >= 4 else None
        if not b or e.get("elementType") not in ("shape", "line"):
            continue
        x, y, w, h = (float(v) for v in b[:4])
        if 140 <= x <= 820 and w <= 10 and h >= 220:
            has_right_content = any(
                oe is not e and oe.get("elementType") in ("text", "image")
                and isinstance(oe.get("bounds"), list) and len(oe["bounds"]) >= 4
                and float(oe["bounds"][0]) >= x - 4
                for oe in elements
            )
            if not has_right_content:
                issues.append(_issue(
                    "warn", "cover_orphan_vertical_line",
                    f"Cover draws a tall vertical divider ('{e.get('elementId')}' at x={x:.0f}, h={h:.0f}) with no "
                    "real text or photo content on the right side, creating visual split/emptiness. Delete the vertical "
                    "bar and use a unified centered or smooth-gradient composition instead.",
                    1, e.get("elementId")))
                break
    # Catch full-bleed cover photos with a shifted solid-color black/dark bar seam on the left or right edge
    from .cover_craft import has_hard_edge_bar
    size = (project.manifest or {}).get("size") or [960, 540]
    slide_area = float(size[0]) * float(size[1])
    for e in elements:
        b = e.get("bounds") if isinstance(e.get("bounds"), list) and len(e["bounds"]) >= 4 else None
        if not b or e.get("elementType") != "image" or not e.get("src"):
            continue
        if float(b[2]) * float(b[3]) < slide_area * 0.75:
            continue
        img_path = project.root / str(e["src"])
        seam = has_hard_edge_bar(img_path)
        if seam:
            issues.append(_issue(
                "warn", "cover_image_hard_seam",
                f"Cover photo '{e.get('src')}' {seam} (likely from shifting/offsetting the photo on a solid canvas). "
                "Keep the cover photo strictly edge-to-edge with zero black margin bar — generate it cleanly with: "
                "`python3 -m ppt_agent.cover_craft scrim <raw_photo> deck/media/cover-scrim.jpg --side left --color '#0F1311'`.",
                1, e.get("elementId")))
            break
    return issues


def _hex_lum(color: str | None) -> float | None:
    if not isinstance(color, str) or not HEX.match(color.strip()):
        return None
    h = color.strip()[1:7]
    r, g, b = (int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _content_bg_polarity(project) -> Any:
    """Advisory check: regular content/TOC pages should share ONE consistent background polarity
    (either all-light content with dark reserved for cover/dividers/closing, or all-dark monochrome)."""
    if len(project.pages) < 5:
        return []
    manifest = project.manifest if isinstance(project.manifest, dict) else {}
    size = manifest.get("size") if isinstance(manifest.get("size"), list) and len(manifest.get("size")) >= 2 else [960, 540]
    slide_w, slide_h = float(size[0]), float(size[1])
    colors = (manifest.get("theme") or {}).get("colors") or {}

    def resolve(val) -> Any:
        if not isinstance(val, str):
            return None
        s = val.strip()
        if s.startswith("$"):
            s = str(colors.get(s[1:], "")).strip()
        return s if HEX.match(s) else None

    dark_pages, light_pages = [], []
    total = len(project.pages)
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict):
            continue
        kind = page.get("pageType")
        if kind in ("cover", "divider", "end") or page_no in (1, total):
            continue
        elements = [e for e in (page.get("elements") or []) if isinstance(e, dict)]
        # Full-bleed photography hero pages carry natural photo tones
        if any(
            e.get("elementType") == "image"
            and isinstance(e.get("bounds"), list) and len(e["bounds"]) >= 4
            and float(e["bounds"][2]) * float(e["bounds"][3]) >= 0.70 * slide_w * slide_h
            for e in elements
        ):
            continue
        bg = page.get("background")
        raw = bg.get("color") if isinstance(bg, dict) else (bg if isinstance(bg, str) else None)
        resolved = resolve(raw)
        if not resolved and elements:
            first = elements[0]
            b = first.get("bounds") if isinstance(first.get("bounds"), list) and len(first.get("bounds")) >= 4 else None
            fill = first.get("fill") if isinstance(first.get("fill"), dict) else {}
            if (first.get("elementType") == "shape" and b
                    and float(b[2]) >= slide_w * 0.90 and float(b[3]) >= slide_h * 0.90
                    and fill.get("type", "solid") == "solid"):
                resolved = resolve(fill.get("color"))
        if not resolved:
            resolved = resolve(colors.get("bg"))
        lum = _hex_lum(resolved)
        if lum is None:
            continue
        if lum < 0.28:
            dark_pages.append(page_no)
        elif lum > 0.58:
            light_pages.append(page_no)
    if dark_pages and light_pages:
        style = str(project.manifest.get("style") or "")
        # Keynote / Showcase packs (business-stage, tech-engineering, brand-creative) deliberately punctuate
        # crisp light analytical slides with 2+ dark hero spotlight slides (Apple/DJI Keynote rhythm).
        # Still flag a lone accidental 1-page flip or any mixed content polarity in report/academic decks.
        if style in ("business-stage", "tech-engineering", "brand-creative") and len(dark_pages) >= 2 and len(light_pages) >= 2:
            return []
        minor = dark_pages if len(dark_pages) <= len(light_pages) else light_pages
        return [_issue(
            "warn", "inconsistent_content_bg",
            f"Regular content pages mix dark ({dark_pages}) and light ({light_pages}) backgrounds. "
            "Use ONE disciplined polarity architecture: (A) Structural Polarity — keep ALL content/TOC pages on ONE "
            "unified crisp light background ($bg + pure white $panel cards) and reserve dark ($alt_bg) for cover, "
            "symmetrical chapter dividers, and closing; (B) Keynote Spotlight Rhythm (product/tech/brand showcase only) — "
            "pair crisp light analytical pages with 2–4 deliberate dark hero spotlight pages ($alt_bg + luminous $alt_accent); "
            "OR (C) Monochrome Canvas — 100% uniformly dark or light.",
            minor[0])]
    return []


def _creation_consistency(project) -> Any:
    """Advisory checks for new decks: declared page types, TOC alignment, and legacy template consistency.

    Free-designed pages own their own palette, headers and typography; only genuine placeholders block."""
    theme = project.manifest.get("theme", {}) if isinstance(project.manifest.get("theme"), dict) else {}
    palette = {str(v).upper()[:7] for v in (theme.get("colors") or {}).values() if isinstance(v, str)}
    issues, headers = [], {}
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict):
            continue
        kind = page.get("pageType")
        free = _is_free_page(page)
        if is_free_cover(page) and not any(
                e.get("elementType") == "text" and isinstance(e.get("content"), dict)
                and (str(e["content"].get("text", "")).strip() or e["content"].get("paragraphs"))
                for e in page.get("elements") or [] if isinstance(e, dict)):
            issues.append(_issue("error", "cover_unfinished",
                                 "The free cover has no editable title text yet. Design the first .page with write_file before rendering.", page_no))
        if kind not in ("cover", "toc", "divider", "content", "end"):
            issues.append(_issue("warn", "page_type_missing",
                                 "Declare pageType: cover|toc|divider|content|end so layout and review rules apply", page_no))
        found = set()
        _literal_colors({k: v for k, v in page.items() if k != "notes"}, found)
        off = sorted(found - palette)
        if off and not free:
            issues.append(_issue("warn", "off_palette_color",
                                 f"literal colors outside theme.colors: {off[:6]}; use a $token or add one named role to the theme",
                                 page_no))
        title = next((e for e in page.get("elements") or [] if isinstance(e, dict) and e.get("elementId") == "title"), None)
        problem = title_problem(str(kind), (title or {}).get("content", {}).get("text", "")) if title else None
        if problem:
            issues.append(_issue("warn", "structural_title_too_long", problem, page_no, "title"))
        if kind in (None, "content") and not page.get("headerless") and not free:
            by_id = {e.get("elementId"): e for e in page.get("elements") or [] if isinstance(e, dict)}
            headers[page_no] = {i: tuple(round(float(v)) for v in (by_id[i].get("bounds") or [])[:2])
                                for i in HEADER_IDS if i in by_id and isinstance(by_id[i].get("bounds"), list)}
    if len(headers) >= 2:
        for element_id in HEADER_IDS:
            positions = Counter(h[element_id] for h in headers.values() if element_id in h)
            if not positions:
                continue
            usual, count = positions.most_common(1)[0]
            for page_no, header in headers.items():
                if element_id not in header:
                    issues.append(_issue("warn", "header_missing",
                                         f"content page lacks '{element_id}' used by the other content pages", page_no))
                elif count > 1 and max(abs(a - b) for a, b in zip(header[element_id], usual)) > 4:
                    issues.append(_issue("warn", "header_drift",
                                         f"'{element_id}' at {list(header[element_id])}, other content pages use {list(usual)}",
                                         page_no, element_id))
    return issues


COUNT_CLAIM = re.compile(r"(?<![\d.十百千万第])([两二三四五六七八九十]|[2-9])\s*(?:个|项|大|条|种|步|点|类|招|件|位|段|层|阶段|方面|维度|环节)")
CN_NUM = {"两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _count_claims(project) -> Any:
    """Title promises N items but the page shows K equal cards (opt19 e15 p7: 'five exercises' in four cards).
    Advisory: the model judges whether the claim or the layout is wrong."""
    issues = []
    for page_no, (_, _, page) in enumerate(project.pages, 1):
        if not isinstance(page, dict):
            continue
        elements = [e for e in page.get("elements") or [] if isinstance(e, dict)]
        title = next((e for e in elements if e.get("elementId") == "title"), None) or next(
            (e for e in elements if e.get("elementType") == "text" and isinstance(e.get("bounds"), list)
             and len(e["bounds"]) == 4 and e["bounds"][1] < 130 and len(str((e.get("content") or {}).get("text", ""))) > 3), None)
        text = str(((title or {}).get("content") or {}).get("text", ""))
        claims = {CN_NUM.get(m, None) or int(m) for m in COUNT_CLAIM.findall(text)}
        if not claims:
            continue
        sizes = Counter()
        for e in elements:
            b = e.get("bounds")
            if (e.get("elementType") == "shape" and str(e.get("shapeName", "rect")) in ("rect", "roundRect")
                    and isinstance(b, list) and len(b) == 4 and b[2] >= 120 and b[3] >= 60 and b[1] >= 110):
                sizes[(round(b[2] / 4), round(b[3] / 4))] += 1
        if not sizes:
            continue
        (_, count), = sizes.most_common(1)
        if count >= 2 and count not in claims:
            issues.append(_issue("warn", "title_count_mismatch",
                                 f"title says {sorted(claims)} items ('{text[:30]}') but the page shows {count} equal cards; "
                                 "add/split a card or change the title so they match", page_no, "title"))
    return issues


def _check(project, editing=False, *, page_labels_only=True) -> Any:
    result = check_project(project, page_labels_only=True)
    extra = (_placeholders(project) + _count_claims(project) + _toc_consistency(project)
             + ([] if editing else _creation_consistency(project)))
    if not editing and project.manifest.get("style"):
        from .style_packs import stage_issues
        extra += stage_issues(project, _issue)
    result.setdefault("issues", []).extend(extra)
    result["errors"] = sum(i["level"] == "error" for i in result.get("issues", []))
    result["warnings"] = sum(i["level"] == "warn" for i in result.get("issues", []))
    result["ok"] = result["errors"] == 0
    return result


def check(path: Path, *, editing=False, page_labels_only=True) -> Any:
    project = load_project(path)
    return _check(project, editing, page_labels_only=True)


def render_project(path: Path, output: Path, pages=None, *, editing=False, page_labels_only=True) -> Any:
    project = load_project(path)
    result = _check(project, editing, page_labels_only=True)
    errors = [i for i in result.get("issues", []) if i.get("level") == "error"]
    if errors:
        return {"ok": False, "stage": "check", "check": result}
    output.mkdir(parents=True, exist_ok=True)
    built = render(project, str(output / "deck.pptx"), pages=pages, page_labels_only=True,
                   ignore_codes={"hard_text_overflow", "text_occlusion"},
                   cell_anchor=True, shape_text=True)
    return {"ok": True, "pptx": built["pptx"], "check": result, **built}


def write_report(path: Path, report) -> Any:
    target = path / "reports" / "pptd-check.json"
    atomic_json(target, report)
    return target
