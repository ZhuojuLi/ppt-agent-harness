"""Checks on the actual rendered PDF (what the viewer sees), not on XML geometry.

text_container_issues: a rendered text line that starts on a filled shape (card, band, panel) but runs past
that shape's edge — e.g. white text whose lower half falls off a dark band onto a white page (opt19 e14 p6),
or a card's last line hanging below the card (v1.1 feedback). Bounds/char checks cannot see this.
"""
from __future__ import annotations

import html
import re
import subprocess
from pathlib import Path
from typing import Any

LINE = re.compile(r'<line xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</line>', re.S)
PAGE = re.compile(r'<page width="([\d.]+)" height="([\d.]+)">(.*?)</page>', re.S)
WORD = re.compile(r'>([^<]+)</word>')
TOLERANCE = 2.0          # pt a glyph box may exceed its container (anti-aliasing, metric slack)
PPTD_NAME = re.compile(r"^PPTD:(.+):\d+$")


def _element_id(shape) -> str | None:
    match = PPTD_NAME.match(shape.name or "")
    return match.group(1) if match else None


def rendered_lines(pdf: Path, timeout: float = 60) -> list[list[dict]]:
    out = subprocess.run(["pdftotext", "-bbox-layout", str(pdf), "-"], capture_output=True, text=True,
                         timeout=timeout, check=True).stdout
    pages = []
    for page in PAGE.finditer(out):
        lines = []
        for m in LINE.finditer(page.group(3)):
            x0, y0, x1, y1 = map(float, m.groups()[:4])
            text = html.unescape("".join(WORD.findall(m.group(5))))
            if text.strip():
                lines.append({"box": (x0, y0, x1, y1), "text": text})
        pages.append(lines)
    return pages


def _filled_shapes(pptx: Path) -> tuple[list[list[tuple]], tuple[float, float]]:
    shapes, size, _ = _shapes(pptx)
    return shapes, size


def _shapes(pptx: Path) -> Any:
    """Filled rectangular containers (x0, y0, x1, y1, elementId) and text frames per slide."""
    from pptx import Presentation
    from pptx.enum.dml import MSO_FILL
    deck = Presentation(pptx)
    width, height = deck.slide_width / 12700, deck.slide_height / 12700
    pages, texts, graphics = [], [], []
    for slide in deck.slides:
        boxes, frames, objects = [], [], []
        for shape in slide.shapes:                         # top level; PPTD output has no groups
            if getattr(shape, "has_chart", False) and shape.has_chart or getattr(shape, "has_table", False) and shape.has_table:
                x, y, w, h = (v / 12700 for v in (shape.left, shape.top, shape.width, shape.height))
                objects.append((x, y, x + w, y + h))
            if getattr(shape, "has_text_frame", False) and shape.has_text_frame and shape.text_frame.text.strip():
                x, y, w, h = (v / 12700 for v in (shape.left, shape.top, shape.width, shape.height))
                frames.append((x, y, x + w, y + h, _element_id(shape), shape.text_frame.text))
            if shape.shape_type == 13 or shape.has_chart or shape.has_table or getattr(shape, "is_placeholder", False):
                continue
            try:
                filled = shape.fill.type == MSO_FILL.SOLID
            except (AttributeError, TypeError, ValueError):
                filled = False
            if not filled or abs(float(shape.rotation or 0)) > 0.5:
                continue
            try:     # cards, bands and panels are rectangles; circles and arrows are decoration, not containers
                kind = str(shape.auto_shape_type) if shape.shape_type == 1 else "TEXT_BOX"
            except (AttributeError, ValueError, NotImplementedError):
                kind = "TEXT_BOX"
            if "RECTANGLE" not in kind and kind != "TEXT_BOX":
                continue
            x, y, w, h = (v / 12700 for v in (shape.left, shape.top, shape.width, shape.height))
            if w * h >= 0.9 * width * height or min(w, h) < 12:  # page backgrounds, rules and thin bars
                continue
            boxes.append((x, y, x + w, y + h, _element_id(shape)))
        pages.append(boxes)
        texts.append(frames)
        graphics.append(objects)
    _shapes.graphics = graphics          # chart/table frames per slide, read by text_container_issues
    return pages, (width, height), texts


def _text_owner(line, frames) -> Any:
    """The text element a rendered line belongs to: its text contains the line and its box is nearest."""
    x0, y0, x1, y1 = line["box"]
    key = line["text"].replace(" ", "")[:8]
    best = None
    for fx0, fy0, fx1, fy1, eid, text in frames:
        if key and key not in text.replace(" ", "").replace("\n", ""):
            continue
        distance = max(0, fx0 - x0, x0 - fx1) + max(0, fy0 - y0, y0 - fy1)
        if best is None or distance < best[0]:
            best = (distance, eid, fx0, fy0, fx1, fy1)
    return best


def text_container_issues(pptx: Path, pdf: Path, *, frame_ownership: bool = False) -> list[dict]:
    """Check rendered text against filled cards/bands.

    Edit-mode ownership requires the start of the owner's first line to be on a card, not just its frame's
    top edge. An independent caption/footer may have a few points of empty frame touching a nearby card
    while every glyph is below it (opt31 flow b p11/c p6). The default keeps frozen creation feedback.
    """
    shapes, (width, height), texts = _shapes(pptx)
    graphics = getattr(_shapes, "graphics", [[] for _ in shapes])
    issues = []
    for page_no, (lines, boxes, frames, objects) in enumerate(zip(rendered_lines(pdf), shapes, texts, graphics), 1):
        for line in lines:
            x0, y0, x1, y1 = line["box"]
            px, py = x0 + 2, y0 + (y1 - y0) * 0.3          # where the line starts
            if any(gx0 - 2 <= px <= gx1 + 2 and gy0 - 2 <= py <= gy1 + 2 for gx0, gy0, gx1, gy1 in objects):
                continue      # chart axis labels / table cells: drawn by the chart/table, not by a text box
            # A container holds the whole line width-wise when laid out as intended and is taller than one line;
            # small icon squares or accent bars the line merely starts on are not containers.
            holders = [b for b in boxes if b[0] <= px <= b[2] and b[1] <= py <= b[3]
                       and (b[2] - b[0]) >= 0.6 * (x1 - x0) and (b[3] - b[1]) >= 0.8 * (y1 - y0)]
            owner = _text_owner(line, frames)
            # A line far from every text box with its words is not that box's overflow: the same words can be
            # a chart label or another element (opt23d e12 p8, 210 pt "overflow" of a card that fit).
            if owner and owner[0] > 1.5 * max(y1 - y0, 1) + max(0.0, owner[5] - owner[3]):
                owner = None
            if not holders and owner:
                # The whole line fell out of its card (e.g. white text below a dark band on a white page):
                # the card is the one its text element starts in.
                fx = owner[2] + 2
                # A frame that only grazes a card's bottom is not evidence that the card owns its text.
                # Sample half a first-line height into the frame; genuinely overflowing multi-line text still
                # starts within its card, even when the particular rendered line is completely below it.
                fy = owner[3] + (0.5 * min(owner[5] - owner[3], max(y1 - y0, 1)) if frame_ownership else 2)
                holders = [b for b in boxes if b[0] <= fx <= b[2] and b[1] <= fy <= b[3]
                           and (b[2] - b[0]) >= 0.6 * (x1 - x0) and (b[3] - b[1]) >= 0.8 * (y1 - y0)]
            if not holders:
                continue
            # The surface the text is drawn on is the TOPMOST filled shape at its start (shapes are in z-order);
            # the smallest one is often a decorative circle behind the card.
            bx0, by0, bx1, by1, container = holders[-1]
            vertical, horizontal = max(y1 - by1, by0 - y0), x1 - bx1
            over = max(vertical, horizontal)
            if over > TOLERANCE:
                height_pt = max(y1 - y0, 1)
                # A quarter of a line hanging off a card is visibly broken (e14 p6, e15 p2, c5 p5); a 2-4 pt graze
                # of the edge is cosmetic.
                severity = "block" if (vertical >= 0.25 * height_pt or horizontal >= 0.6 * height_pt) else "warn"
                issue = {"page": page_no, "code": "text_outside_container", "text": line["text"][:40],
                         "overflow_pt": round(over, 1), "severity": severity}
                if container:
                    issue["container"] = container
                    issue["container_bounds_pt"] = [round(bx0), round(by0), round(bx1 - bx0), round(by1 - by0)]
                if owner and owner[1]:
                    issue["text_element"] = owner[1]
                where = "below the bottom" if y1 - by1 >= max(by0 - y0, horizontal) else (
                    "above the top" if by0 - y0 >= horizontal else "past the right edge")
                issue["hint"] = (f"Rendered line '{line['text'][:16]}' of {issue.get('text_element', 'a text element')} ends "
                                 f"{round(over, 1)}pt {where} of {container or 'its card/band'}. Fix by ONE of: grow "
                                 f"{container or 'the container'} by at least {int(over) + 6}pt (move what sits below it), "
                                 "shorten that text by a line, or move it inside; do not shrink the font below body size. "
                                 "Rendered line breaks differ from character estimates, so leave ~1 line of slack.")
                issues.append(issue)
        for line in lines:
            x0, y0, x1, y1 = line["box"]
            if y1 > height + TOLERANCE or x1 > width + TOLERANCE or y0 < -TOLERANCE or x0 < -TOLERANCE:
                issues.append({"page": page_no, "code": "text_outside_page", "text": line["text"][:40], "severity": "block",
                               "hint": "Rendered text extends past the slide edge"})
    return issues


def _norm_text(value: str) -> str:
    """Normalize PDF/PPT text just enough to associate a rendered line with its frame."""
    return re.sub(r"\s+", "", str(value or "")).replace("\u200b", "")


def _text_frame_infos(pptx: Path) -> tuple[list[list[dict]], tuple[float, float]]:
    """Return text-frame geometry without treating tables/charts as text owners.

    The existing `_shapes` helper intentionally returns a compact tuple for the
    card overflow check. This separate view keeps the new gate independent of
    that output and records auto-size/placeholder metadata for its exclusions.
    """
    from pptx import Presentation
    from pptx.enum.text import MSO_AUTO_SIZE

    deck = Presentation(pptx)
    size = (deck.slide_width / 12700, deck.slide_height / 12700)
    pages, tables = [], []
    for slide in deck.slides:
        frames, page_tables = [], []
        for shape in slide.shapes:
            if getattr(shape, "has_table", False) and shape.has_table:
                x, y, w, h = (v / 12700 for v in (shape.left, shape.top, shape.width, shape.height))
                cells = [_norm_text(cell.text) for row in shape.table.rows for cell in row.cells]
                page_tables.append({"box": (x, y, x + w, y + h), "id": _element_id(shape) or shape.name or "table",
                                    "cells": [c for c in cells if c]})
                continue
            if getattr(shape, "has_chart", False) and shape.has_chart:
                continue
            if not getattr(shape, "has_text_frame", False) or not shape.has_text_frame:
                continue
            text = shape.text_frame.text or ""
            if not text.strip() or getattr(shape, "is_placeholder", False):
                continue
            x, y, w, h = (v / 12700 for v in (shape.left, shape.top, shape.width, shape.height))
            auto = shape.text_frame.auto_size
            frames.append({"box": (x, y, x + w, y + h),
                           "id": _element_id(shape) or shape.name,
                           "text": text,
                           "auto_size": auto == MSO_AUTO_SIZE.SHAPE_TO_FIT_TEXT})
        pages.append(frames)
        tables.append(page_tables)
    _text_frame_infos.tables = tables     # table frames + cell texts per slide, read by text_frame_issues
    return pages, size


def _table_for_word(word: dict, tables: list[dict], frames: list[dict] = ()) -> dict | None:
    """The table that drew this PDF word: in its columns, from its top to a row-growth margin below its declared
    bottom, and its text is in one of its cells. Rows grow to fit text, so the last rows of a table can render
    below the frame's declared height; such words used to be handed to the nearest text frame with the same
    character and reported as that frame overflowing (opt27 cafe_b p5: table '0.5 万' blamed on a formula line
    below it for 57 turns). Below the declared bottom, a word centred inside a text frame that contains it stays
    with that frame (a '合计' caption under a table with a '合计' cell)."""
    text = _norm_text(word["text"])
    if not text:
        return None
    x0, y0, x1, y1 = word["box"]
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    for table in tables:
        tx0, ty0, tx1, ty1 = table["box"]
        if not (tx0 - 2 <= cx <= tx1 + 2 and ty0 - 2 <= cy <= ty1 + max(40.0, ty1 - ty0)):
            continue
        if not any(text in cell for cell in table["cells"]):
            continue
        if cy > ty1 + 2 and any(f["box"][0] <= cx <= f["box"][2] and f["box"][1] <= cy <= f["box"][3]
                                and text in _norm_text(f["text"]) for f in frames):
            continue
        return table
    return None


def _split_table_words(line: dict, tables: list[dict], frames: list[dict] = ()) -> tuple[dict | None, list[tuple[dict, dict]]]:
    """Separate words drawn by a table from a PDF line; return the remaining line and (word, table) pairs."""
    words = line.get("words") or [{"box": line["box"], "text": line["text"]}]
    rest, drawn = [], []
    for word in words:
        table = _table_for_word(word, tables, frames) if tables else None
        (drawn.append((word, table)) if table else rest.append(word))
    if not drawn:
        return line, []
    if not rest or not _norm_text("".join(w["text"] for w in rest)):
        return None, drawn
    boxes = [w["box"] for w in rest]
    return ({"text": "".join(w["text"] for w in rest), "words": rest,
             "box": (min(b[0] for b in boxes), min(b[1] for b in boxes),
                     max(b[2] for b in boxes), max(b[3] for b in boxes))}, drawn)


def _box_intersection(a, b) -> tuple[float, float, float, float] | None:
    x0, y0, x1, y1 = a; u0, v0, u1, v1 = b
    overlap = (max(x0, u0), max(y0, v0), min(x1, u1), min(y1, v1))
    return overlap if overlap[2] > overlap[0] and overlap[3] > overlap[1] else None


def _frame_owner_for_line(line: dict, frames: list[dict]) -> dict | None:
    """Choose the nearest matching frame, preferring geometric overlap.

    Duplicate labels are common in KPI cards. Text equality alone would attach
    a line to the first duplicate and report a false overflow; the overlap and
    distance tie-breakers keep ownership local.
    """
    box = line["box"]
    line_text = _norm_text(line["text"])
    if not line_text:
        return None
    candidates = []
    for frame in frames:
        frame_text = _norm_text(frame["text"])
        if line_text not in frame_text:
            continue
        intersection = _box_intersection(box, frame["box"])
        area = 0.0 if not intersection else (intersection[2] - intersection[0]) * (intersection[3] - intersection[1])
        fx0, fy0, fx1, fy1 = frame["box"]
        line_height = max(box[3] - box[1], 1.0)
        horizontal_gap = max(0, fx0 - box[2], box[0] - fx1)
        vertical_gap = max(0, fy0 - box[3], box[1] - fy1)
        if horizontal_gap > 1.5 * line_height or vertical_gap > max(fy1 - fy0, 3 * line_height):
            continue
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        fc_x, fc_y = (fx0 + fx1) / 2, (fy0 + fy1) / 2
        distance = abs(cx - fc_x) + abs(cy - fc_y)
        candidates.append((1 if area else 0, area, -distance, frame))
    if not candidates:
        return None
    return max(candidates, key=lambda x: (x[0], x[1], x[2]))[3]


def _frame_rendered_lines(pdf: Path) -> list[list[dict]]:
    """Keep PDF word boxes for lines merged across adjacent/overlapping frames.

    This helper is private to the frame check so existing container-check and
    creation observations retain the exact old `rendered_lines` behavior.
    """
    out = subprocess.run(["pdftotext", "-bbox-layout", str(pdf), "-"], capture_output=True, text=True,
                         timeout=60, check=True).stdout
    word_box = re.compile(r'<word xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</word>', re.S)
    pages = []
    for page in PAGE.finditer(out):
        lines = []
        for match in LINE.finditer(page.group(3)):
            words = [{"box": tuple(map(float, word.groups()[:4])),
                      "text": html.unescape(re.sub(r"<[^>]+>", "", word.group(5)))}
                     for word in word_box.finditer(match.group(5))]
            text = "".join(w["text"] for w in words)
            if text.strip():
                lines.append({"box": tuple(map(float, match.groups()[:4])), "text": text, "words": words})
        pages.append(lines)
    return pages


def _frame_line_parts(line: dict, frames: list[dict]) -> list[tuple[dict, dict]]:
    """Split a PDF line only when one text frame cannot own all its words."""
    owner = _frame_owner_for_line(line, frames)
    if owner:
        return [(line, owner)]
    parts = []
    current, current_owner = [], None
    for word in line.get("words", []):
        owner = _frame_owner_for_line(word, frames)
        if current and owner is not current_owner:
            parts.append((current, current_owner))
            current = []
        current.append(word)
        current_owner = owner
    if current:
        parts.append((current, current_owner))
    result = []
    for words, owner in parts:
        if owner is None:
            continue
        boxes = [word["box"] for word in words]
        result.append(({"text": "".join(word["text"] for word in words),
                        "box": (min(b[0] for b in boxes), min(b[1] for b in boxes),
                                max(b[2] for b in boxes), max(b[3] for b in boxes))}, owner))
    return result


def _table_spill_issues(page_no: int, table_words: list[tuple[dict, dict]], frames: list[dict]) -> list[dict]:
    """A table whose rows grew past its declared bottom into a text frame: name the table, not the neighbour."""
    worst = {}
    for word, table in table_words:
        over = word["box"][3] - table["box"][3]
        if over < max(2.0, 0.25 * max(word["box"][3] - word["box"][1], 1.0)):
            continue
        hit = [f["id"] for f in frames if _box_intersection(word["box"], f["box"])]
        if not hit:
            continue
        prev = worst.get(table["id"])
        if prev is None or over > prev["overflow_pt"]:
            worst[table["id"]] = {"overflow_pt": round(over, 1), "text": word["text"][:80],
                                  "hit": list(dict.fromkeys((prev or {}).get("hit", []) + hit))}
        else:
            prev["hit"] = list(dict.fromkeys(prev["hit"] + hit))
    return [{"page": page_no, "code": "text_outside_frame", "text_element": tid, "element_type": "table",
             "text": item["text"], "overflow_pt": item["overflow_pt"], "severity": "block", "direction": "below",
             "intruding_text_elements": item["hit"],
             "hint": (f"Table {tid} renders {item['overflow_pt']}pt below its bounds (rows grow to fit their text) "
                      f"and runs into {', '.join(item['hit'])}. Give the table more height in bounds and move what "
                      "follows down, or cut rows/shorten cells; do not shrink cell text below body size.")}
            for tid, item in worst.items()]


def _collisions(line: dict, owner: dict, candidates: list[tuple[dict, dict]]) -> list[str]:
    """Ids of other frames whose rendered lines this line overlaps by more than metric slack."""
    hit = []
    for other, other_owner in candidates:
        if other_owner is owner or other is line:
            continue
        overlap = _box_intersection(line["box"], other["box"])
        if not overlap:
            continue
        short = min(line["box"][3] - line["box"][1], other["box"][3] - other["box"][1])
        if overlap[3] - overlap[1] >= max(3.0, 0.3 * short) and overlap[2] - overlap[0] >= 0.5 * short:
            hit.append(other_owner["id"])
    return list(dict.fromkeys(hit))


def _collides(line: dict, owner: dict, candidates: list[tuple[dict, dict]]) -> bool:
    """Does this rendered line overlap a rendered line of another frame by more than metric slack?"""
    return bool(_collisions(line, owner, candidates))


def text_frame_issues(pptx: Path, pdf: Path, baseline: list[dict] | None = None) -> list[dict]:
    """Find rendered text that leaves its own frame and intrudes another frame.

    PDF coordinates are compared with the PPTX text-frame coordinates in points.
    A small metric allowance is expected. A line becomes blocking only when the
    overflow reaches another text frame; isolated overflow is returned as a
    warning so intentional overlays and source quirks remain reviewable.
    Charts and tables have no text-frame owners here and are therefore excluded.
    ``baseline`` can exclude issues already present in the source deck; this
    leaves responsibility for computing that baseline with the edit caller.
    """
    pages, _ = _text_frame_infos(pptx)
    tables = getattr(_text_frame_infos, "tables", [[] for _ in pages])
    _shapes(pptx)
    graphics = getattr(_shapes, "graphics", [[] for _ in pages])
    issues = []
    for page_no, (lines, frames, objects, page_tables) in enumerate(
            zip(_frame_rendered_lines(pdf), pages, graphics, tables), 1):
        candidates, table_words = [], []
        for line in lines:
            line, drawn = _split_table_words(line, page_tables, frames)
            table_words.extend(drawn)
            if line is not None:
                candidates.extend(_frame_line_parts(line, frames))
        issues.extend(_table_spill_issues(page_no, table_words, frames))
        for line, owner in candidates:
            x0, y0, x1, y1 = line["box"]
            fx0, fy0, fx1, fy1 = owner["box"]
            line_height = max(y1 - y0, 1.0)
            # PDF glyph boxes can graze a frame edge by a few points because of
            # ascent/descent metrics and antialiasing.
            over_left = max(0.0, fx0 - x0)
            over_right = max(0.0, x1 - fx1)
            over_top = max(0.0, fy0 - y0)
            over_bottom = max(0.0, y1 - fy1)
            overflow = max(over_left, over_right, over_top, over_bottom)
            if owner["auto_size"]:
                # Auto-growing frames still own their rendered words. Removing them from owner
                # candidates made short repeated numbers inside them attach to a remote KPI or
                # footer and appear to overflow that unrelated frame (opt26 cafe: 3/110/35).
                # Growing past the declared bounds is their job, so only text that grew onto
                # another frame's rendered text counts. Imported decks are spAutoFit throughout;
                # skipping them entirely passed bullets drawn over the footer on every merged
                # page (opt58b cafe8b p2-p4).
                hit = _collisions(line, owner, candidates) if overflow >= 2.0 else []
                if hit:
                    direction = ("below" if over_bottom >= max(over_top, over_left, over_right) else
                                 "above" if over_top >= max(over_left, over_right) else
                                 "past the right edge" if over_right else "past the left edge")
                    issues.append({
                        "page": page_no, "code": "text_outside_frame", "text_element": owner["id"],
                        "text": line["text"][:80], "overflow_pt": round(overflow, 1), "severity": "block",
                        "direction": direction, "intruding_text_elements": hit,
                        "hint": (f"{owner['id']} grows to fit its text and now renders {round(overflow, 1)}pt "
                                 f"{direction} its bounds, drawn over {', '.join(hit)}. Give it room (move or shrink "
                                 "what is above, or move it up), shorten the text, or split it; do not shrink the "
                                 "font below body size.")})
                continue
            if any(gx0 - 2 <= (x0 + x1) / 2 <= gx1 + 2 and gy0 - 2 <= (y0 + y1) / 2 <= gy1 + 2
                   for gx0, gy0, gx1, gy1 in objects):
                continue
            severe_v = max(over_top, over_bottom) >= max(2.0, line_height * 0.25)
            severe_h = max(over_left, over_right) >= max(2.0, line_height * 0.6)
            if not (severe_v or severe_h) and overflow >= 2.0 and _collides(line, owner, candidates):
                # Under a quarter line out of the frame, but drawn over another frame's rendered text: big KPI
                # captions spilling 8-10 pt onto the label below passed (opt27 books p10 '预计售出收入'/'售出台账').
                severe_v = max(over_top, over_bottom) >= 2.0
                severe_h = not severe_v
            if not (severe_v or severe_h):
                continue
            # Only another text frame makes this a delivery blocker. Check the
            # actual rendered line against other frames, so a frame that merely
            # sits nearby cannot create a false positive.
            intruders = []
            for other in frames:
                if other is owner:
                    continue
                overlap = _box_intersection(line["box"], other["box"])
                if overlap:
                    intruders.append(other["id"])
            severity = "block" if intruders and (severe_v or severe_h) else "warn"
            direction = ("below" if over_bottom >= max(over_top, over_left, over_right) else
                         "above" if over_top >= max(over_left, over_right) else
                         "past the right edge" if over_right else "past the left edge")
            issue = {"page": page_no, "code": "text_outside_frame",
                     "text_element": owner["id"], "text": line["text"][:80],
                     "overflow_pt": round(overflow, 1), "severity": severity,
                     "direction": direction, "intruding_text_elements": intruders,
                     "hint": (f"Rendered text in {owner['id']} extends {round(overflow, 1)}pt {direction} its own frame"
                              + (" and overlaps another text element. " if intruders else "; inspect whether the overflow is intentional. ")
                              + "Grow the frame and move what follows, shorten the "
                              "line, or move it inside; do not shrink the font below body size.")}
            issues.append(issue)
    # A wrapped label may generate several overflowing PDF lines. Surface one
    # actionable item per element, retaining the most severe tail and all
    # neighbours it reaches instead of returning a bag of single characters.
    grouped = {}
    for issue in issues:
        key = (issue["page"], issue["text_element"])
        previous = grouped.get(key)
        if previous is None:
            grouped[key] = issue
            continue
        neighbours = list(dict.fromkeys(previous["intruding_text_elements"] + issue["intruding_text_elements"]))
        if (issue["severity"] == "block", issue["overflow_pt"]) > (previous["severity"] == "block", previous["overflow_pt"]):
            grouped[key] = issue
        grouped[key]["intruding_text_elements"] = neighbours
    result = list(grouped.values())
    return new_issues(result, baseline or []) if baseline is not None else result


def _same_line(a: str, b: str) -> bool:
    """The same overflowing tail survives light edits with different wrapping ('竞争壁垒。' -> '壁垒。')."""
    a, b = a.strip(), b.strip()
    return a == b or (min(len(a), len(b)) >= 2 and (a.endswith(b) or b.endswith(a)))


def new_issues(current: list[dict], baseline: list[dict]) -> list[dict]:
    """Issues not already present in the original deck (edits must not be blamed for source quirks).
    opt20 e14 spent ~40 turns on an overflow the original already had, because one rewrap changed the line text."""
    return [i for i in current
            if not any(i["code"] == b.get("code") and _same_line(i["text"], b.get("text", ""))
                       and not (i["code"] == "text_outside_frame" and i.get("severity") == "block"
                                and b.get("severity") != "block") for b in baseline)]
