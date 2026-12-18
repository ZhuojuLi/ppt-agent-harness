"""Shrink: merged pages must keep the structure of what they absorbed (product decision 11-07).

Deck shrinking re-composes every merged page in the original style: one title covering both topics,
and each topic keeps its own structure (table, node cards, timeline, dark panel) with fewer, shorter items.
1.8 kept one original page as it was and pasted the other page's table/nodes/timeline into one text box as
"A → B → C" or "W1 …; W2 …" lines (cafe 12->6: 7 boxes of 80+ characters vs 1 in clean merges).

structure_issues finds, for every original structure (a table, or 3+ same-size text boxes in a row or column:
nodes, cards, checklist rows), the output text frame that now carries its items. When 3+ items sit in one
plain text frame as inline text or long list lines, the structure was flattened.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

LABEL_CHARS = 4          # item label = first 4 meaningful characters of its first segment
MIN_ITEMS = 3            # a structure has at least 3 items; flattening = 3+ of them in one text frame
LIST_LINE_CHARS = 30     # one item per short line is a list (fine); longer lines read as a text block
INLINE_CHARS = 40        # "房租 2.2｜人工 3.4｜水电 0.5" is a compact figure line (compact figure line); "A（…）→ B（…）→ …" over 40 is not
SIZE_TOLERANCE = 0.12    # same-size boxes: width and height within 12%
ALIGN = 6.0              # same row / column: top or left edge within 6pt
NUMBERING = re.compile(r"^[\s\d０-９①-⑩一二三四五六七八九十.、·:：()（）/|｜—\-□✓√]+")


def normalized(text: str) -> str:
    return re.sub(r"[\s　，,。.、；;：:！!？?（）()\[\]【】“”\"'‘’·/|｜—\-→>＞→✓√□]+", "", str(text or ""))


LETTERS = re.compile(r"[A-Za-z\u4e00-\u9fff]")


def _segments(text: str) -> list[str]:
    """Meaningful pieces of an item: '01 / 看到门店 / 橱窗' -> ['看到门店', '橱窗']; numbers-only pieces dropped."""
    out = []
    for line in str(text or "").replace("\n", "/").split("/"):
        for piece in re.split(r"[｜|：:，,；;（(）)、]", NUMBERING.sub("", line.strip())):
            label = normalized(piece)
            if len(LETTERS.findall(label)) >= 2:
                out.append(label[:LABEL_CHARS])
    return out


def item_label(text: str) -> str:
    """'01 / 看到门店 / 橱窗' -> '看到门店'; '早餐外带｜目标 35 单' -> '早餐外带'."""
    segments = _segments(text)
    return segments[0] if segments else ""


def _signature(cells: list[str]) -> tuple[str, str | None]:
    """(label, second token). A 2-character label ('店长', '咖啡') also needs its second token nearby,
    otherwise every mention of a role or product would count as the item."""
    segments = [s for c in cells for s in _segments(c)]
    if not segments:
        return "", None
    return segments[0], (segments[1] if len(segments) > 1 else None)


def _hit(signature, text: str) -> bool:
    label, second = signature
    return bool(label) and label in text and (len(label) >= 3 or second is None or second in text)


def _shapes(shapes) -> Any:
    for shape in shapes:
        if str(shape.shape_type).startswith("GROUP"):
            yield from _shapes(shape.shapes)
        else:
            yield shape


def _pages(path: Path) -> Any:
    """Per slide: text frames [{name, box, text, paragraphs}] and tables [{name, rows: [[cell text]]}]."""
    from pptx import Presentation
    pages = []
    for slide in Presentation(path).slides:
        frames, tables = [], []
        for shape in _shapes(slide.shapes):
            box = (shape.left / 12700, shape.top / 12700, shape.width / 12700, shape.height / 12700)
            if getattr(shape, "has_table", False) and shape.has_table:
                tables.append({"name": shape.name, "box": box,
                               "rows": [[cell.text.strip() for cell in row.cells] for row in shape.table.rows]})
            elif shape.has_text_frame and shape.text_frame.text.strip():
                frames.append({"name": shape.name, "box": box, "text": shape.text_frame.text.strip(),
                               "paragraphs": [p.text.strip() for p in shape.text_frame.paragraphs if p.text.strip()]})
        pages.append({"frames": frames, "tables": tables})
    return pages


def _same_size(a, b) -> bool:
    return (abs(a[2] - b[2]) <= SIZE_TOLERANCE * max(a[2], b[2]) and
            abs(a[3] - b[3]) <= SIZE_TOLERANCE * max(a[3], b[3]))


def structures(page: dict) -> list[dict]:
    """Tables (one item per data row) and runs of 3+ same-size text boxes sharing a row or a column."""
    found = []
    for table in page["tables"]:
        rows = [r for r in table["rows"][1:] if any(c for c in r)]
        signatures = [_signature(r) for r in rows]
        signatures = [s for s in signatures if s[0]]
        if len(signatures) >= MIN_ITEMS:
            found.append({"kind": "table", "signatures": signatures, "box": table["box"]})
    frames = [f for f in page["frames"] if f["box"][1] > 100 and f["box"][1] < 490]   # below the title, above footer
    used = set()
    for axis, edge in (("row", 1), ("column", 0)):
        for i, frame in enumerate(frames):
            if i in used:
                continue
            run = [j for j, other in enumerate(frames) if j not in used and _same_size(frame["box"], other["box"])
                   and abs(frame["box"][edge] - other["box"][edge]) <= ALIGN]
            if len(run) >= MIN_ITEMS:
                items = [frames[j]["text"] for j in sorted(run, key=lambda j: frames[j]["box"][1 - edge])]
                signatures = [_signature([t]) for t in items]
                signatures = [s for s in signatures if s[0]]
                if len({s[0] for s in signatures}) >= MIN_ITEMS:       # not the same label repeated
                    used.update(run)
                    found.append({"kind": "nodes" if axis == "row" else "rows", "signatures": signatures,
                                  "box": frames[run[0]]["box"]})
    for s in found:
        s["labels"] = [sig[0] for sig in s["signatures"]]
    return found


def _carrier(frame: dict, signatures: list) -> Any:
    """How one text frame holds a structure's items: inline (2+ items in one long paragraph) or as long lines."""
    text = normalized(frame["text"])
    hits = [s for s in signatures if _hit(s, text)]
    if len(hits) < MIN_ITEMS:
        return None
    lines = [p for p in frame["paragraphs"] if any(_hit(s, normalized(p)) for s in hits)]
    inline = any(sum(_hit(s, normalized(p)) for s in hits) >= 2 and len(normalized(p)) > INLINE_CHARS for p in lines)
    long_lines = sum(len(normalized(p)) for p in lines) / max(len(lines), 1) > LIST_LINE_CHARS
    if not (inline or long_lines):
        return None
    return {"frame": frame, "hits": [s[0] for s in hits], "inline": inline}


def structure_issues(original: Path, edited: Path) -> list[dict]:
    """structure_flattened: an original table / node row / card column whose items now sit in one text frame
    as inline text or long lines. Structures the original already showed that way are not reported."""
    before, after = _pages(original), _pages(edited)
    inherited = {normalized(f["text"]) for page in before for f in page["frames"]}
    all_frames = [(n, f) for n, page in enumerate(after, 1) for f in page["frames"]
                  if normalized(f["text"]) not in inherited]
    issues, reported = [], set()
    for source_page, page in enumerate(before, 1):
        for s in structures(page):
            if len(s["signatures"]) < MIN_ITEMS:
                continue
            carriers = [(n, c) for n, frame in all_frames if (c := _carrier(frame, s["signatures"]))]
            if not carriers:
                continue
            n, c = max(carriers, key=lambda x: len(x[1]["hits"]))
            key = (n, c["frame"]["name"], c["frame"]["text"][:60])
            # Still shown as a structure on that page (a table, or separate boxes per item) -> fine.
            separate = sum(1 for m, f in all_frames if m == n and f is not c["frame"]
                           and sum(_hit(sig, normalized(f["text"])) for sig in s["signatures"]) == 1)
            tabled = any(sum(_hit(sig, normalized("".join(sum(t["rows"], [])))) for sig in s["signatures"]) >= MIN_ITEMS
                         for t in after[n - 1]["tables"])
            if tabled or separate >= MIN_ITEMS or key in reported:
                continue
            reported.add(key)
            what = {"table": "table", "nodes": "row of node cards", "rows": "column of cards/rows"}[s["kind"]]
            how = "inline text" if c["inline"] else "long text lines"
            issues.append({
                "code": "structure_flattened", "output_page": n, "source_page": source_page, "kind": s["kind"],
                "items": len(s["signatures"]), "in_one_text_frame": len(c["hits"]), "text": c["frame"]["text"][:40],
                "elementId": _element_id(c["frame"]["name"]),
                "hint": (f"OUTPUT page {n}: the {what} from original page {source_page} ({', '.join(s['labels'][:6])}) "
                         f"is now {how} in one text box. Keep it as a {what} in the original style - copy the "
                         f"original cells/cards (copy_of 'p{source_page}:<id>'), fewer items or shorter words if "
                         "space is short - and give the page one title that covers both merged topics.")})
    return issues


# 11-08 user decision: shrink content is the model's to re-compose; acceptance is visual. What must survive is
# what a reader sees as material, not wording: every content picture and every chart with its data; a table
# that stays a table keeps its figures. 11-09: a table restated as a chart/sentence/summary row is allowed
# (table_lost is a note with content_found; empirical audit: every "lost" table's content was still there).
IMAGE_MIN_SIDE = 0.8     # inches; card icons (0.3-0.6") and small logos are decoration
BACKGROUND_SHARE = 0.85  # a picture covering most of the slide is a background
TABLE_MIN_ROWS = 2       # data rows; a one-row strip is layout, not a table
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _numbers(text: str) -> set[str]:
    import unicodedata
    folded = unicodedata.normalize("NFKC", str(text or ""))
    return {n.replace(",", "") for n in NUMBER.findall(folded)}


def kept_visual_issues(original: Path, edited: Path, omitted: set[str] = frozenset()) -> list[dict]:
    """image_lost / chart_lost / table_lost / table_number_changed for a shrink. Atom ids are the content-map ids
    (p<page>.o<shape>.image|chart|table); an id in `omitted` was dropped on purpose via record_changes."""
    from .presentation import inspect_deck
    before, after = inspect_deck(Path(original)), inspect_deck(Path(edited))
    slide_area = before["size_inches"][0] * before["size_inches"][1]
    objects = [o for s in after["slides"] for o in s["objects"]]
    out_images = {o["image"] for o in objects if "image" in o}
    out_charts = [o["chart"] for o in objects if "chart" in o]
    out_tables = [(n, o) for n, s in enumerate(after["slides"], 1) for o in s["objects"] if "table" in o]
    deck_numbers = set()
    for s in before["slides"]:
        for o in s["objects"]:
            deck_numbers |= _numbers(o.get("text", ""))
            deck_numbers |= {n for row in o.get("table", []) for c in row for n in _numbers(c)}
            if "chart" in o:
                deck_numbers |= {n for ser in o["chart"]["series"] for v in ser["values"] for n in _numbers(f"{v:g}" if isinstance(v, float) else v)}
                deck_numbers |= {n for c in o["chart"]["categories"] for n in _numbers(c)}
    issues, seen_images, matched_tables = [], set(), set()
    for s in before["slides"]:
        page = s["page"]
        for o in s["objects"]:
            atom = f"p{page}.o{o['id']}"
            if "image" in o and f"{atom}.image" not in omitted and o["image"] not in seen_images:
                w, h = o["box_inches"][2], o["box_inches"][3]
                if min(w, h) >= IMAGE_MIN_SIDE and w * h < BACKGROUND_SHARE * slide_area:
                    seen_images.add(o["image"])
                    if o["image"] not in out_images:
                        issues.append({"code": "image_lost", "source_page": page, "atom": f"{atom}.image",
                                       "size_inches": [round(w, 1), round(h, 1)],
                                       "hint": f"The picture on original page {page} ({w:.1f}x{h:.1f} in) is missing. Put it "
                                               f"back on the page that carries this topic: copy_of 'p{page}:<id>' or an image "
                                               "element with the same imported media file. If it is truly redundant, "
                                               f"record_changes [{{source: '{atom}.image', action: omit, reason: ...}}]."})
            if "chart" in o and f"{atom}.chart" not in omitted:
                chart = o["chart"]
                values = [list(ser["values"]) for ser in chart["series"]]
                kept = any(all(v in [list(x["values"]) for x in c["series"]] for v in values) for c in out_charts)
                if not kept:
                    issues.append({"code": "chart_lost", "source_page": page, "atom": f"{atom}.chart",
                                   "categories": [str(c) for c in chart["categories"]][:6],
                                   "hint": f"The chart on original page {page} is missing or its data changed. Keep it as a "
                                           f"chart with the same data (copy_of 'p{page}:<id>'); resize it to fit. If it is truly "
                                           f"redundant, record_changes [{{source: '{atom}.chart', action: omit, reason: ...}}]."})
            if "table" in o and f"{atom}.table" not in omitted:
                rows = [[normalized(c) for c in row] for row in o["table"]]
                data = [r for r in rows[1:] if sum(1 for c in r if c) >= 1]
                if len(data) < TABLE_MIN_ROWS or max((len(r) for r in rows), default=0) < 2:
                    continue
                cells = {c for r in rows for c in r if c}
                best, best_hits = None, 0
                for n, t in out_tables:
                    text = "".join(normalized(c) for row in t["table"] for c in row)
                    hits = sum(1 for r in data if any(len(c) >= 2 and c in text for c in r[:2] if c))
                    exact = len(cells & {normalized(c) for row in t["table"] for c in row})
                    score = max(hits, exact / 2)
                    if score > best_hits:
                        best, best_hits = (n, t), score
                if best is None or best_hits < min(2, len(data)):
                    flat = any(sum(1 for r in data if r[0] and len(r[0]) >= 2 and r[0] in normalized(x.get("text", ""))) >= 2
                               for x in objects if "text" in x)
                    issues.append({"code": "table_lost", "source_page": page, "atom": f"{atom}.table",
                                   "header": [c for c in o["table"][0]][:6],
                                   "content_found": _restated_share(o["table"], after),
                                   "hint": f"The table on original page {page} ({' | '.join(o['table'][0][:4])}) "
                                           + ("is now written as text" if flat else "is gone")
                                           + f". Keep it as a table in the deck's table style (copy_of 'p{page}:<id>'); you may "
                                             "drop rows or columns and shorten wording, but keep the figures. If the whole "
                                             f"table is truly redundant, record_changes [{{source: '{atom}.table', action: omit, reason: ...}}]."})
                    continue
                matched_tables.add(id(best[1]))
    for n, t in out_tables:
        if id(t) not in matched_tables:
            continue          # a table the model built from text is its own composition
        changed = [c for row in t["table"] for c in row if _numbers(c) - deck_numbers]
        if changed:
            issues.append({"code": "table_number_changed", "output_page": n, "elementId": _element_id(t.get("name", "")),
                           "cells": [c[:30] for c in changed[:6]],
                           "hint": f"OUTPUT page {n}: these table cells show figures that are not in the original deck. "
                                   "Table figures stay as in the original - restore them from the source table."})
    return issues


def _restated_share(table: list[list[str]], after: dict) -> float:
    """Share of a table's cells still recognisable anywhere in the output (verbatim or condensed): a table that
    became a chart, a summary row or a sentence keeps most of it (typical structured merges retain 47-93%)."""
    from .content_map import _contained, visible
    from .content_map import normalized as plain
    pages = [visible(s) for s in after["slides"]]
    deck = "".join(pages)
    cells = [plain(c) for row in table for c in row if len(plain(c)) >= 2]
    found = [c for c in cells if c in deck or (len(c) >= 6 and max(_contained(c, p) for p in pages) >= 0.5)]
    return round(len(found) / len(cells), 2) if cells else 1.0


def _element_id(name: str) -> str | None:
    match = re.match(r"PPTD:([^:]+):", name or "")
    return match.group(1) if match else None
