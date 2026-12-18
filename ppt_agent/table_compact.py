"""Compact tables for the edit chain (user decision 11-09: the intermediate representation must be concise,
readable and reproducible efficiently).

The importer writes every cell of a PPTX table with its own fill, four borders, margins (sourceCell), font, size
and alignment; YAML then adds &id/*id anchors. A 5x3 table became 397 lines (opt54 cafe8 p6), the model read it
through sed, rewrote tables as text + fontSize only and chose 10.5pt.

compact_table folds the cells into one table style:
  style.cellStyle      what most body cells share (font, colour, one border, alignment)
  style.firstRowStyle  header differences (fill, colour, bold; header centred)
  style.bodyStyles     alternating body fills when the original banded its rows
  cells                {text} plus only what differs from the style chain (a highlighted row, a red figure)
and drops margins (sourceCell), per-cell font sizes and row heights: the renderer fits one font size to the
table frame (render.py _fit_table, edit renders only).
"""
from __future__ import annotations

import copy
import json
from collections import Counter
from typing import Any

STYLE_KEYS = ("fill", "border", "bold", "italic", "color", "fontFamily", "align")
SHARE = 0.6          # a value is the table's when this share of the cells has it


def _key(value) -> Any:
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _border(cell) -> None:
    """Four equal edges -> one edge; 'none' edges stay as they are."""
    border = cell.get("border")
    if isinstance(border, list) and border and all(_key(b) == _key(border[0]) for b in border):
        cell["border"] = copy.deepcopy(border[0])


def _common(cells, key, share=SHARE) -> Any:
    values = [_key(c[key]) for c in cells if key in c]
    if not values:
        return None
    value, count = Counter(values).most_common(1)[0]
    return json.loads(value) if count >= share * len(cells) else None


def _horizontal(align) -> Any:
    return align[0] if isinstance(align, list) and align else align if isinstance(align, str) else None


def compact_table(element: dict) -> dict:
    """Return a compact copy of an imported table element (text and spans unchanged)."""
    out = {k: copy.deepcopy(v) for k, v in element.items()
           if k not in ("rows", "rowHeights", "style", "sourceTableStyle")}
    rows = [[dict(c) if isinstance(c, dict) else {"text": "" if c is None else str(c)} for c in row]
            for row in element.get("rows") or []]
    if not rows:
        return copy.deepcopy(element)
    for row in rows:
        for cell in row:
            cell.pop("sourceCell", None)
            cell.pop("fontSize", None)
            _border(cell)
    header, body = rows[0], [c for row in rows[1:] for c in row]
    cell_style = {}
    for key in STYLE_KEYS:
        value = _common(body or header, key)
        if value is not None:
            cell_style[key] = value
    horizontal = _horizontal(cell_style.get("align")) or "left"
    cell_style["align"] = [horizontal, "middle"]
    first = {}
    for key in STYLE_KEYS:
        value = _common(header, key)
        if value is not None and _key(value) != _key(cell_style.get(key)):
            first[key] = value
    first["align"] = ["center", "middle"]                     # header centred (user 11-09)
    bands = []
    if len(rows) > 3 and "fill" not in cell_style:
        fills = [_common(row, "fill", 0.99) for row in rows[1:]]
        pattern = fills[:2]
        if all(f is not None for f in pattern) and all(_key(f) == _key(pattern[i % 2]) for i, f in enumerate(fills)):
            bands = [{"fill": f} for f in pattern]
    style = {"cellStyle": cell_style, **({"firstRowStyle": first} if first else {}), **({"bodyStyles": bands} if bands else {})}
    compact_rows = []
    for r, row in enumerate(rows):
        expected = dict(cell_style)
        if r > 0 and bands:
            expected.update(bands[(r - 1) % len(bands)])
        if r == 0:
            expected.update(first)
        new_row = []
        for cell in row:
            kept = {"text": cell.get("text", "")}
            for key in ("rowSpan", "colSpan"):
                if key in cell:
                    kept[key] = cell[key]
            for key in STYLE_KEYS:
                if key == "align":
                    if r > 0 and _horizontal(cell.get("align")) not in (None, _horizontal(expected.get("align"))):
                        kept["align"] = [_horizontal(cell["align"]), "middle"]
                    continue
                if key in cell and _key(cell[key]) != _key(expected.get(key)):
                    kept[key] = cell[key]
            new_row.append(kept)
        compact_rows.append(new_row)
    out["style"] = style
    out["rows"] = compact_rows
    out["fit"] = "auto"                                      # font size and row heights come from the frame
    return out


def compact_page(page: dict) -> dict:
    page = copy.deepcopy(page)
    page["elements"] = [compact_table(e) if isinstance(e, dict) and e.get("elementType") == "table" else e
                        for e in page.get("elements") or []]
    return page
