"""Expand by topic (product decision 11-05, replaces the 10-27 "spread" split).

A full deck is expanded the way Kimi does it: the cover and other structural pages stay as they are; every
content-heavy page is split into its topics (cards / columns / stacked groups), and each topic gets its own
page that keeps the original visual language (background, title style, card colours, icons) but is
re-composed for its content (key figures, point cards, steps, comparisons) instead of one stretched card
holding the original paragraph (1.7 智家 6->15).

This module only reads PPTD page dicts (imported with import_pptx):
- page_blocks: chrome (title, decoration, logo, page number) vs content blocks of one page;
- page_roles / restructure_plan: which pages are split and the suggested plan for the target count;
- restructure_issues: output-page checks for re-composed pages (walls of text, single-card pages, cover).
"""
from __future__ import annotations

import re
from pathlib import Path

PAGE_W, PAGE_H = 960.0, 540.0
HEADER_BOTTOM = 112.0            # titles of 16:9 business decks sit in the top ~110pt
SMALL = 64.0                     # icons, accent bars, number badges: attached to the nearest block
COLUMN_GAP = 30.0                # vertical gap that still reads as one stacked group
STRUCTURAL_CHARS = 80            # cover / divider / thanks pages carry no topics of their own
WALL_CHARS = 60                  # one paragraph this long on a re-composed page reads as a wall of text
                                 # (Kimi 智家 topic pages: longest 40; 1.7 pasted 63-127)
MIN_BLOCKS = 5                   # text elements in the content area of a re-composed page
CARD_MIN_FILL = 0.45             # text in a card should reach this share of its height (Kimi 智家: >=0.54 except one
                                 # icon card; opt49 first run: 0.27-0.47 on 8 pages)
MIN_FILL = 0.75                  # content must reach this share of the way down (Kimi >= 0.92, 1.7 >= 0.8; books p12 0.56)


def _text(element) -> str:
    content = element.get("content") if isinstance(element.get("content"), dict) else {}
    return str(content.get("text", "") or "")


def _font(element) -> float:
    content = element.get("content") if isinstance(element.get("content"), dict) else {}
    sizes = [content.get("fontSize")] + [r.get("fontSize") for p in content.get("paragraphs") or []
                                          for r in p.get("runs") or [] if r.get("text")]
    sizes = [float(s) for s in sizes if isinstance(s, (int, float))]
    return max(sizes) if sizes else 0.0


def _bounds(element):
    b = element.get("bounds")
    if isinstance(b, (list, tuple)) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
        return [float(v) for v in b]
    return None


def _table_text(element) -> str:
    return "".join(str(c.get("text", "")) if isinstance(c, dict) else str(c)
                   for row in element.get("rows") or [] if isinstance(row, list) for c in row)


def _chars(element) -> int:
    text = _text(element) if element.get("elementType") != "table" else _table_text(element)
    return len(re.sub(r"\s", "", text))


def _tile(element, width, height) -> bool:
    x, y, w, h = _bounds(element)
    return w * h < 0.04 * width * height and _chars(element) < 40


PAGE_NO = re.compile(r"^\s*\d{1,3}\s*(/\s*\d{1,3})?\s*$")


def page_blocks(page: dict, size=(PAGE_W, PAGE_H)) -> dict:
    """Split one page into chrome and content blocks.

    chrome: background-size shapes, decoration bleeding off the slide, the header title (top band, largest
    type), page numbers and edge logos. Content elements are grouped: an element inside a card goes with the
    card; elements stacked in the same column (overlapping x, similar width, small gap) form one group.
    Small elements (icons, accent bars) join the block that contains or is nearest to them."""
    width, height = size
    elements = [e for e in page.get("elements") or [] if isinstance(e, dict) and _bounds(e)]
    chrome, content = [], []
    header_texts = [e for e in elements if _text(e).strip() and _bounds(e)[1] < 64
                    and _bounds(e)[1] + _bounds(e)[3] <= HEADER_BOTTOM + 10]
    for e in elements:
        x, y, w, h = _bounds(e)
        text = _text(e).strip()
        bleeds = x < -1 or y < -1 or x + w > width + 1 or y + h > height + 1
        full = w * h >= 0.85 * width * height
        panel = not text and e.get("elementType") == "shape" and w * h >= 0.4 * width * height
        if full or panel or (bleeds and not text):
            chrome.append(e)
        elif text and PAGE_NO.match(text) and h <= 40:
            chrome.append(e)
        elif e in header_texts:
            chrome.append(e)                    # title, kicker and lead line
        elif text and y >= height - 40 and h <= 26:
            chrome.append(e)                    # footer note / source line
        elif not text and e.get("elementType") in ("image", "icon") and w <= 0.15 * width and (
                x + w >= width - 2 or x <= 2) and (y + h >= height - 2 or y <= 2):
            chrome.append(e)                    # corner logo
        elif not text and e.get("elementType") == "line" and y + h <= HEADER_BOTTOM:
            chrome.append(e)                    # rule under the title
        else:
            content.append(e)
    big = [e for e in content if not (_bounds(e)[2] <= SMALL and _bounds(e)[3] <= SMALL)
           and not (_bounds(e)[3] <= 6 and _bounds(e)[2] <= 80)]
    small = [e for e in content if e not in big]
    parent = {id(e): id(e) for e in big}

    def find(k):
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def union(a, b):
        parent[find(id(a))] = find(id(b))

    def inside(inner, outer):
        x, y, w, h = _bounds(inner)
        X, Y, W, H = _bounds(outer)
        cx, cy = x + w / 2, y + h / 2
        return X - 1 <= cx <= X + W + 1 and Y - 1 <= cy <= Y + H + 1 and w * h < W * H

    for i, a in enumerate(big):
        for b in big[i + 1:]:
            if (inside(a, b) and b.get("elementType") in ("shape", "image")) or \
               (inside(b, a) and a.get("elementType") in ("shape", "image")):
                union(a, b)
                continue
            ax, ay, aw, ah = _bounds(a)
            bx, by, bw, bh = _bounds(b)
            overlap = min(ax + aw, bx + bw) - max(ax, bx)
            narrow, wide = min(aw, bw), max(aw, bw)
            gap = max(by - (ay + ah), ay - (by + bh))
            if overlap >= 0.5 * narrow and narrow >= 0.55 * wide and gap <= COLUMN_GAP:
                union(a, b)
            elif abs(ax - bx) <= 4 and narrow >= 0.4 * wide and gap <= 40:
                union(a, b)                    # left-aligned stack (KPI tiles over their note)
    # Second pass: a row/grid of small figure tiles ("600 本 / 560 本 / 75%") is one group, not separate topics.
    # Only groups without a paragraph qualify, so columns of cards with matching subtitles stay apart.
    longest = {}
    for e in big:
        longest[find(id(e))] = max(longest.get(find(id(e)), 0), _chars(e))
    for i, a in enumerate(big):
        for b in big[i + 1:]:
            ax, ay, aw, ah = _bounds(a)
            bx, by, bw, bh = _bounds(b)
            if not (_tile(a, width, height) and _tile(b, width, height)) or find(id(a)) == find(id(b)):
                continue
            if longest.get(find(id(a)), 0) >= 60 or longest.get(find(id(b)), 0) >= 60:
                continue
            if min(aw, bw) < 0.7 * max(aw, bw) or min(ah, bh) < 0.7 * max(ah, bh):
                continue
            v_overlap = min(ay + ah, by + bh) - max(ay, by)
            h_overlap = min(ax + aw, bx + bw) - max(ax, bx)
            h_gap = max(bx - (ax + aw), ax - (bx + bw))
            v_gap = max(by - (ay + ah), ay - (by + bh))
            if (v_overlap >= 0.5 * min(ah, bh) and h_gap <= 40) or (h_overlap >= 0.5 * min(aw, bw) and v_gap <= 40):
                ra, rb = find(id(a)), find(id(b))
                union(a, b)
                longest[find(id(a))] = max(longest.get(ra, 0), longest.get(rb, 0))
    # Connector lines tie the boxes at their two ends together (a flowchart is one topic, never split).
    for line in [e for e in content if e.get("elementType") == "line" or (
            e.get("elementType") == "shape" and min(_bounds(e)[2], _bounds(e)[3]) <= 3)]:
        x, y, w, h = _bounds(line)
        ends = [(x, y), (x + w, y + h)] if w >= h else [(x, y), (x + w, y + h)]
        touched = []
        for px, py in ends:
            for other in big:
                if other is line:
                    continue
                X, Y, W, H = _bounds(other)
                if X - 6 <= px <= X + W + 6 and Y - 6 <= py <= Y + H + 6 and other.get("elementType") != "line":
                    touched.append(other)
                    break
        if len(touched) == 2 and touched[0] is not touched[1]:
            union(touched[0], touched[1])
            if line in big:
                union(line, touched[0])
    groups = {}
    for e in big:
        groups.setdefault(find(id(e)), []).append(e)
    blocks = list(groups.values())
    for e in small:
        x, y, w, h = _bounds(e)
        cx, cy = x + w / 2, y + h / 2

        def distance(block):
            X = min(_bounds(m)[0] for m in block); Y = min(_bounds(m)[1] for m in block)
            R = max(_bounds(m)[0] + _bounds(m)[2] for m in block); B = max(_bounds(m)[1] + _bounds(m)[3] for m in block)
            dx = max(X - cx, 0, cx - R); dy = max(Y - cy, 0, cy - B)
            return (dx * dx + dy * dy) ** 0.5
        if blocks:
            min(blocks, key=distance).append(e)
        else:
            blocks.append([e])
    out = []
    for block in blocks:
        X = min(_bounds(m)[0] for m in block); Y = min(_bounds(m)[1] for m in block)
        R = max(_bounds(m)[0] + _bounds(m)[2] for m in block); B = max(_bounds(m)[1] + _bounds(m)[3] for m in block)
        chars = sum(_chars(m) for m in block)
        texts = sorted((m for m in block if _text(m).strip()), key=lambda m: (_bounds(m)[1], _bounds(m)[0]))
        heading = next((_text(m).strip().splitlines()[0] for m in texts), "")
        lines = sum(1 for m in block if m.get("elementType") == "line" or isinstance(m.get("connect"), dict))
        out.append({"ids": [m["elementId"] for m in block], "chars": chars, "heading": heading[:40],
                    "bounds": [round(X), round(Y), round(R - X), round(B - Y)],
                    **({"diagram": True} if lines >= 2 else {})})
    kinds = {e["elementId"]: e.get("elementType") for e in content}
    out = [b for b in out if b["chars"] > 0 or any(kinds.get(i) in ("image", "table", "chart") for i in b["ids"])]
    # Reading order: rows (by top edge, 60pt bands) then left to right.
    out.sort(key=lambda b: (round(b["bounds"][1] / 60), b["bounds"][0]))
    _merge_takeaways(out)
    return {"chrome": [e["elementId"] for e in chrome],
            "title": _text(max(header_texts, key=lambda e: (_font(e), len(_text(e))))).strip() if header_texts else "",
            "blocks": out}


def _merge_takeaways(blocks):
    """A thin full-width band under the topics ("核心洞察：…") belongs with the topic before it rather than
    becoming a page of its own; so does any block with very little text next to bigger ones."""
    total = sum(b["chars"] for b in blocks) or 1
    widths = sorted(b["bounds"][2] for b in blocks)
    median_width = widths[len(widths) // 2] if widths else 0
    i = 0
    while len(blocks) > 1 and i < len(blocks):
        b = blocks[i]
        band = b["chars"] < 0.3 * total and (b["bounds"][3] <= 64 or (
            len(blocks) >= 3 and b["bounds"][3] <= 80 and b["bounds"][2] >= 1.8 * median_width))
        if band or b["chars"] < max(30, 0.12 * total):
            j = i - 1 if i > 0 else i + 1
            other = blocks[j]
            other["ids"] += b["ids"]
            other["chars"] += b["chars"]
            X = min(other["bounds"][0], b["bounds"][0]); Y = min(other["bounds"][1], b["bounds"][1])
            R = max(other["bounds"][0] + other["bounds"][2], b["bounds"][0] + b["bounds"][2])
            B = max(other["bounds"][1] + other["bounds"][3], b["bounds"][1] + b["bounds"][3])
            other["bounds"] = [X, Y, R - X, B - Y]
            other.setdefault("takeaway", b["heading"])
            blocks.pop(i)
            i = 0
            continue
        i += 1


def page_roles(pages: list[dict]) -> list[dict]:
    """cover = page 1; structural = little text (contents, dividers, thanks); body = everything else."""
    roles = []
    for n, page in enumerate(pages, 1):
        info = page_blocks(page)
        chars = sum(b["chars"] for b in info["blocks"])
        role = "cover" if n == 1 else "structural" if chars < STRUCTURAL_CHARS else "body"
        roles.append({"page": n, "role": role, "chars": chars, "title": info["title"][:40],
                      "sections": [{"part": k, "heading": b["heading"], "chars": b["chars"],
                                    **({"diagram": True} if b.get("diagram") else {}),
                                    **({"takeaway": b["takeaway"][:30]} if b.get("takeaway") else {})}
                                   for k, b in enumerate(info["blocks"], 1)] if role == "body" else []})
    return roles


def restructure_plan(pages: list[dict], target: int) -> dict:
    """Suggested assemble_pages plan: cover and structural pages kept, body pages split into their
    sections (one topic per page), a contents page after the cover when there is room, adjacent small
    sections of one page merged when the target is smaller, the largest sections shared over two pages when
    it is larger."""
    roles = page_roles(pages)
    units = []          # [page, [parts], chars]
    for r in roles:
        if r["role"] == "body" and len(r["sections"]) > 1:
            units += [[r["page"], [s["part"]], s["chars"]] for s in r["sections"]]
        else:
            units.append([r["page"], None, r["chars"]])
    has_contents = any(re.search(r"目录|contents|agenda|议程", r["title"], re.I) for r in roles)
    contents = (not has_contents) and target >= 8
    while len(units) + contents > target:
        pairs = [(units[i][2] + units[i + 1][2], i) for i in range(len(units) - 1)
                 if units[i][0] == units[i + 1][0] and units[i][1] and units[i + 1][1]]
        if not pairs:
            if contents:
                contents = False
                continue
            break
        _, i = min(pairs)
        a, b = units[i], units.pop(i + 1)
        a[1] = a[1] + b[1]
        a[2] += b[2]
        if len(a[1]) == len(roles[a[0] - 1]["sections"]):
            a[1] = None                       # every section back together: keep the original page whole
    def diagram(unit):
        sections = roles[unit[0] - 1]["sections"]
        parts = unit[1] or [s["part"] for s in sections]
        return any(s.get("diagram") for s in sections if s["part"] in parts)

    copies = [1] * len(units)
    while len(units) + contents + sum(copies) - len(copies) < target:
        # A flowchart/diagram is one picture: share text sections over two pages, not a diagram.
        body = [i for i, u in enumerate(units) if roles[u[0] - 1]["role"] == "body" and not diagram(u)] or \
               [i for i, u in enumerate(units) if roles[u[0] - 1]["role"] == "body"]
        if not body:
            break
        i = max(body, key=lambda k: units[k][2] / copies[k])
        copies[i] += 1
    plan = []
    for u, count in zip(units, copies):
        parts = u[1] or ([s["part"] for s in roles[u[0] - 1]["sections"]] if count > 1 else None)
        for k in range(count):
            item = {"base": u[0]}
            if parts:
                item["part"] = parts
            if count > 1:
                item["note"] = (f"share {k + 1}/{count}: the same section(s) over {count} pages; each page "
                                "carries a different part of the content")
            plan.append(item)
        if contents and u[0] == 1 and roles[0]["role"] == "cover" and not any("contents" in p for p in plan):
            plan.append({"contents": True})
    if contents and not any("contents" in p for p in plan):
        plan.insert(1, {"contents": True})
    return {"roles": roles, "suggested_plan": plan}


def section_elements(page: dict, parts: list[int]) -> tuple[set, set, list[dict]]:
    """(element ids to keep, chrome ids, selected blocks) for a page split by section."""
    info = page_blocks(page)
    blocks = info["blocks"]
    bad = [p for p in parts if not isinstance(p, int) or not 1 <= p <= len(blocks)]
    if bad:
        raise ValueError(f"part {bad} is not a section of this page; it has sections 1..{len(blocks)}: "
                         + "; ".join(f"{k}={b['heading'][:20]}" for k, b in enumerate(blocks, 1)))
    chosen = [blocks[p - 1] for p in parts]
    keep = set(info["chrome"]) | {i for b in chosen for i in b["ids"]}
    return keep, set(info["chrome"]), chosen


# ---------------------------------------------------------------- checks on re-composed output pages

def _pptx_pages(path: Path):
    from pptx import Presentation
    deck = Presentation(path)
    W, H = deck.slide_width / 12700, deck.slide_height / 12700
    pages, extents, card_lists, structures = [], [], [], []
    for slide in deck.slides:
        items, boxes, cards, structured = [], [], [], [0]

        def walk(shapes):
            for shape in shapes:
                if str(shape.shape_type).startswith("GROUP"):
                    walk(shape.shapes)
                    continue
                boxes.append((shape.left / 12700, shape.top / 12700, shape.width / 12700, shape.height / 12700,
                              shape.has_text_frame and shape.text_frame.text.strip() or ""))
                text = shape.has_text_frame and shape.text_frame.text.strip()
                if getattr(shape, "has_table", False) and shape.has_table or getattr(shape, "has_chart", False) and shape.has_chart:
                    structured[0] += 1
                if not text and shape.shape_type == 1:          # AUTO_SHAPE without text: a card / panel
                    cards.append((shape.left / 12700, shape.top / 12700, shape.width / 12700, shape.height / 12700))
                if shape.has_text_frame and shape.text_frame.text.strip():
                    paragraphs = [p.text for p in shape.text_frame.paragraphs]
                    items.append({"name": shape.name, "x": shape.left / 12700, "y": shape.top / 12700,
                                  "w": shape.width / 12700, "h": shape.height / 12700,
                                  "text": shape.text_frame.text.strip(), "paragraphs": paragraphs,
                                  "text_h": _text_height(shape)})
        walk(slide.shapes)
        pages.append(items)
        extents.append(boxes)
        card_lists.append(cards)
        structures.append(structured[0])
    _pptx_pages.extents = extents
    _pptx_pages.cards = card_lists
    _pptx_pages.structures = structures
    return pages, (W, H)


def _text_height(shape) -> float:
    """Rough rendered height of a text frame (CJK ~0.95 em per character, 1.35 line height). The frame's own
    height says nothing: imported and copied text boxes are often as tall as their card."""
    import math
    width = max(shape.width / 12700 - 10, 20)
    height = 0.0
    for paragraph in shape.text_frame.paragraphs:
        size = max([r.font.size.pt for r in paragraph.runs if r.font.size] or [12])
        lines = max(1, math.ceil(len(paragraph.text) * size * 0.95 / width)) if paragraph.text else 1
        height += lines * size * 1.35
    return min(height + 6, shape.height / 12700) if shape.height else height + 6


def _element_id(name: str) -> str | None:
    match = re.match(r"PPTD:([^:]+):", name or "")
    return match.group(1) if match else None


def restructure_issues(original: Path, edited: Path, restructured: list[int], cover_kept: bool = True,
                       contents: list[int] | None = None) -> list[dict]:
    """Blocking findings on re-composed pages (output page numbers).

    - paragraph_wall: a paragraph of 60+ characters. Kimi's re-composed pages never exceed ~40; 1.7 pasted the
      original 63-127 character paragraphs into one widened card.
    - single_card_page: fewer than 5 text elements under the title, i.e. one stretched card instead of
      key figures + points (1.7: 3-4, Kimi: 8-21).
    - cover_changed: the cover lost most of its original text."""
    pages, (W, H) = _pptx_pages(edited)
    issues = []
    for n in restructured:
        if not 1 <= n <= len(pages) or n in (contents or []):
            continue
        items = pages[n - 1]
        header = [i for i in items if i["y"] < HEADER_BOTTOM - 20 and i["y"] + i["h"] <= HEADER_BOTTOM + 10]
        header_bottom = max([i["y"] + i["h"] for i in header] or [HEADER_BOTTOM - 10])
        body = [i for i in items if i["y"] >= header_bottom - 5 and not PAGE_NO.match(i["text"])
                and not (i["h"] <= 26 and i["y"] >= H - 40)]
        walls = [(i, max(len(re.sub(r"\s", "", p)) for p in i["paragraphs"])) for i in body]
        walls = [(i, n_chars) for i, n_chars in walls if n_chars >= WALL_CHARS]
        for item, n_chars in walls[:3]:
            issues.append({"code": "paragraph_wall", "output_page": n, "elementId": _element_id(item["name"]),
                           "characters": n_chars, "text": item["text"][:30],
                           "hint": f"OUTPUT page {n}: a {n_chars}-character paragraph. A topic page shows its content "
                                   "as structure: a key figure with its label, 2-4 short point cards, steps or a "
                                   "comparison, each line under ~40 characters. Keep every fact and number."})
        low = max([y + h for x, y, w, h, t in _pptx_pages.extents[n - 1]
                   if y >= header_bottom - 20 and w * h < 0.85 * W * H and x >= -1 and y + h <= H + 1
                   and not (t and (PAGE_NO.match(t) or (h <= 26 and y >= H - 45)))] or [header_bottom])
        used = (min(low, H - 30) - header_bottom) / max(H - 30 - header_bottom, 1)
        if used < MIN_FILL:
            issues.append({"code": "page_half_empty", "output_page": n, "content_reaches": round(used, 2),
                           "hint": f"OUTPUT page {n}: content stops {round(used * 100)}% of the way down; the rest of the "
                                   "page is empty. Enlarge and spread the cards/rows to fill the content area, or move "
                                   "a related section of the same topic here."})
        hollow = []
        for cx, cy, cw, ch in _pptx_pages.cards[n - 1]:
            if cw * ch < 0.05 * W * H or cw * ch >= 0.85 * W * H or cy < header_bottom - 20:
                continue
            inside = [i for i in body if cx - 2 <= i["x"] + i["w"] / 2 <= cx + cw + 2 and cy - 2 <= i["y"] + 5 <= cy + ch + 2]
            if inside:
                reach = (max(i["y"] + i["text_h"] for i in inside) - cy) / ch
                if reach < CARD_MIN_FILL:
                    hollow.append(round(reach, 2))
        if len(hollow) >= 2:
            issues.append({"code": "cards_mostly_empty", "output_page": n, "cards": len(hollow),
                           "text_reaches": hollow[:4],
                           "hint": f"OUTPUT page {n}: {len(hollow)} cards are mostly empty (their text ends "
                                   f"{round(max(hollow) * 100)}% of the way down or less). Make cards as tall as their "
                                   "content and use the space: a key figure, another point row, a short timeline or a "
                                   "takeaway band; or set the body text one size larger. Do not pad with repeated text."})
        if len(body) + 3 * _pptx_pages.structures[n - 1] < MIN_BLOCKS:      # a table or chart is structure
            issues.append({"code": "single_card_page", "output_page": n, "text_elements": len(body),
                           "hint": f"OUTPUT page {n} has only {len(body)} text elements under the title (one card). "
                                   "Re-compose it for its topic: e.g. a key-figure panel plus 3 point cards, a "
                                   "timeline, or a two-column comparison, filling the page in the original style."})
    for n in contents or []:
        if 1 <= n <= len(pages) and len(pages[n - 1]) < 4:
            issues.append({"code": "contents_empty", "output_page": n,
                           "hint": f"OUTPUT page {n} is the contents page: list each chapter (number, name, the topics "
                                   "it covers, page range) in the deck's card/number style."})
    if cover_kept and pages:
        from .content_map import normalized
        before, _ = _pptx_pages(original)
        if before:
            lines = [normalized(line) for i in before[0] for line in i["text"].splitlines() if len(normalized(line)) >= 4]
            shown = normalized("".join(i["text"] for i in pages[0]))
            kept = sum(len(line) for line in lines if line in shown)
            total = sum(len(line) for line in lines) or 1
            # Structure, not wording: a cover whose cards were split off to other pages (1.7) fails; a cover whose
            # card copy was tightened in place (Kimi) keeps its blocks and passes.
            blocks_kept = len(pages[0]) >= 0.8 * len(before[0])
            if kept / total < 0.7 and not blocks_kept:
                issues.append({"code": "cover_changed", "output_page": 1, "kept_share": round(kept / total, 2),
                               "text_elements": len(pages[0]), "original_text_elements": len(before[0]),
                               "hint": "The cover stays as in the original (title, subtitle and its cards); only "
                                       "words like 极简版/6页 that no longer fit may change. Restore it."})
    return issues
