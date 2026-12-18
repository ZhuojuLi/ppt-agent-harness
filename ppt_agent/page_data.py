"""Page data helpers used by the tool adapter.

These functions normalize table patches, preserve imported cell styles, and build
compact edit views. They do not choose editing policy or access session state.
The caller controls whether to use the edit-specific helpers.
"""
from __future__ import annotations

import copy
import re
from typing import Any

import yaml


def _element_brief(element) -> Any:
    """Short echo of a patched element: id, type, geometry and a text/table preview."""
    brief = {k: element[k] for k in ("elementId", "elementType", "bounds", "shapeName", "src") if k in element}
    content = element.get("content")
    if isinstance(content, dict) and content.get("text"):
        text = str(content["text"])
        brief["text"] = text if len(text) <= 160 else text[:160] + f"…(+{len(text) - 160} chars)"
        if content.get("fontSize"):
            brief["fontSize"] = content["fontSize"]
    if isinstance(element.get("rows"), list):
        rows = element["rows"]
        brief["table"] = {"rows": len(rows), "cols": len(rows[0]) if rows and isinstance(rows[0], list) else 0,
                          "first_row": [c.get("text") if isinstance(c, dict) else c for c in (rows[0] if rows else [])][:8]}
        sizes = _table_cell_sizes(element)
        if sizes:
            brief["table"]["cell_font_pt"] = [min(sizes), max(sizes)]
    return brief


def _element_text(element) -> Any:
    """Visible text of a text/shape element, or a table's cells one per line."""
    content = element.get("content")
    if isinstance(content, dict) and content.get("text"):
        return str(content["text"])
    if element.get("elementType") == "table":
        return "\n".join(str(c.get("text", "")) if isinstance(c, dict) else str(c)
                         for row in element.get("rows") or [] if isinstance(row, list) for c in row)
    return ""


class _PlainDumper(yaml.SafeDumper):
    def ignore_aliases(self, data) -> bool:          # no &id/*id anchors in files the model reads
        return True


def _dump_plain(data) -> str:
    from .edit_ops import _dump_plain as dump
    return dump(data)


TABLE_KEY_ALIASES = {"colWidths": "columnWidths", "column_widths": "columnWidths", "colwidths": "columnWidths",
                     "rowHeight": "rowHeights", "row_heights": "rowHeights"}


def _table_cell_sizes(element) -> Any:
    """Effective font size of every cell as the renderer resolves it (cell > table style > 11pt default)."""
    style = element.get("style") if isinstance(element.get("style"), dict) else {}
    base = (style.get("cellStyle") or {}).get("fontSize")
    head = (style.get("firstRowStyle") or {}).get("fontSize")
    sizes = []
    for r, row in enumerate(element.get("rows") or []):
        for cell in row if isinstance(row, list) else []:
            own = cell.get("fontSize") if isinstance(cell, dict) else None
            sizes.append(float(own or (head if r == 0 and head else None) or base or 11))
    return sizes


def _normalize_table_update(update, element) -> Any:
    """Edit mode: make a table patch take effect or fail loudly. Returns (update, notes)."""
    notes = []
    update = dict(update)
    nested = update.pop("table", None)
    if isinstance(nested, dict):
        for key in ("rows", "columnWidths", "rowHeights", "style"):
            if key in nested and key not in update:
                update[key] = nested[key]
        for alias, key in TABLE_KEY_ALIASES.items():
            if alias in nested:
                update.setdefault(key, nested[alias])
        notes.append("table:{...} fields were applied to the table element itself")
    for alias, key in TABLE_KEY_ALIASES.items():
        if alias in update:
            update.setdefault(key, update.pop(alias))
            notes.append(f"{alias} applied as {key}")
    rows = update.get("rows", element.get("rows")) or []
    for key, count in (("columnWidths", len(rows[0]) if rows and isinstance(rows[0], list) else 0), ("rowHeights", len(rows))):
        values = update.get(key)
        if (isinstance(values, list) and len(values) == count and values
                and all(isinstance(v, (int, float)) and v > 0 for v in values) and 0.9 <= sum(values) <= 1.1
                and abs(sum(values) - 1) > 1e-6):
            total = sum(values)                   # ratios that are only off by rounding: rescale, do not bounce
            update[key] = [round(v / total, 4) for v in values[:-1]]
            update[key].append(round(1 - sum(update[key]), 4))
            notes.append(f"{key} rescaled to sum to 1 (was {round(total, 3)})")
    if isinstance(update.get("rows"), list):
        # 1.7 cafe: rows sent as {"0": "周次", ...} were accepted, cut the 9-row table to 2 rows x 0 columns and
        # broke every later cell patch (a shell script rebuilt the table from the original).
        bad = [n for n, row in enumerate(update["rows"]) if not isinstance(row, list)]
        if bad:
            raise ValueError(f"Table {element.get('elementId')}: rows replaces the WHOLE table and every row must be a "
                             f"list of cells; rows {bad[:6]} are not lists. Send all rows, e.g. rows: [['周次', '主题'], "
                             "['W1', '预热'], ...]; to restyle cells without retyping them use row_styles.")
    row_styles = update.pop("row_styles", None)
    update.pop("rows_note", None)
    if row_styles is not None:
        update["rows"] = copy.deepcopy(update["rows"] if isinstance(update.get("rows"), list) else element.get("rows") or [])
        notes.append(_apply_row_styles(update["rows"], row_styles, element.get("elementId")))
    content = update.get("content")
    if isinstance(content, dict) and content:
        sizes = _table_cell_sizes(element)
        current = f"{min(sizes):g}–{max(sizes):g}pt" if sizes else "unknown"
        raise ValueError(f"Table {element.get('elementId')} ignores content.*: its text and font size live in the "
                         f"cells (currently {current}). Send rows with the new size on every cell, e.g. "
                         "rows: [[{text: '项', fontSize: 14}, ...], ...]; column widths go in columnWidths.")
    if isinstance(update.get("rows"), list):
        flattened = False
        for row in update["rows"]:
            for cell in row if isinstance(row, list) else []:
                if isinstance(cell, dict) and isinstance(cell.get("style"), dict):
                    for key, value in cell.pop("style").items():
                        cell.setdefault(key, value)
                    flattened = True
        if flattened:
            notes.append("cell style:{...} flattened onto the cell (the renderer reads fontSize/color on the cell)")
        heights = element.get("rowHeights")
        if ("rowHeights" not in update and isinstance(heights, list) and heights
                and all(isinstance(v, (int, float)) and v > 0 for v in heights) and len(update["rows"]) != len(heights)):
            # Rows added/removed without rowHeights: keep the existing proportions, new rows like the last row.
            new = (heights + [heights[-1]] * len(update["rows"]))[:len(update["rows"])]
            total = sum(new)
            update["rowHeights"] = [round(v / total, 4) for v in new[:-1]]
            update["rowHeights"].append(round(1 - sum(update["rowHeights"]), 4))
            notes.append(f"rowHeights adjusted for {len(update['rows'])} rows (was {len(heights)}); grow bounds if rows get cramped")
        inherited = _inherit_cell_styles(update["rows"], element.get("rows") or [])
        if inherited:
            notes.append(f"{inherited} cell(s) kept their existing style for keys you did not send")
        for row in update["rows"]:                # the renderer needs Cell objects; text alone is format work
            row[:] = [cell if isinstance(cell, dict) else {"text": "" if cell is None else str(cell)} for cell in row]
    return update, notes


def _apply_row_styles(rows, row_styles, element_id) -> str:
    """Apply read_pptd's own row_styles format back onto the cells: [{rows: 0 | '1-8' | '1,3,5' | [1, 3],
    cells: [{fontSize: 13, ...} per column]}]. It used to be dropped silently, so restyling a table looked done
    while nothing changed (1.7 cafe: twice, then the model bumped font sizes with sed)."""
    example = "row_styles: [{rows: '1-8', cells: [{fontSize: 13}, {fontSize: 13}, ...one per column]}]"
    if not isinstance(row_styles, list):
        raise ValueError(f"Table {element_id}: row_styles must be a list, e.g. {example}")
    touched = set()
    for spec in row_styles:
        if not isinstance(spec, dict) or not isinstance(spec.get("cells"), list):
            raise ValueError(f"Table {element_id}: each row_styles item needs rows and cells, e.g. {example}")
        wanted = spec.get("rows")
        parts = wanted if isinstance(wanted, list) else [wanted] if isinstance(wanted, int) else str(wanted).split(",")
        indexes = []
        for part in parts:
            match = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+)\s*)?", str(part))
            if not match:
                raise ValueError(f"Table {element_id}: row_styles rows {wanted!r} is not a row number, range or list; "
                                 f"e.g. {example}")
            start = int(match.group(1))
            indexes += range(start, int(match.group(2) or start) + 1)
        for r in indexes:
            if not 0 <= r < len(rows) or not isinstance(rows[r], list):
                raise ValueError(f"Table {element_id}: row_styles row {r} does not exist (rows 0..{len(rows) - 1})")
            for c, style in enumerate(spec["cells"]):
                if c >= len(rows[r]) or not isinstance(style, dict):
                    continue
                cell = rows[r][c] if isinstance(rows[r][c], dict) else {"text": "" if rows[r][c] is None else str(rows[r][c])}
                cell.update({k: copy.deepcopy(v) for k, v in style.items() if k in CELL_STYLE_KEYS and k != "sourceCell"})
                rows[r][c] = cell
            touched.add(r)
    return f"row_styles applied to rows {sorted(touched)}"


CELL_STYLE_KEYS = ("sourceCell", "border", "fill", "fontSize", "bold", "italic", "color", "fontFamily", "align",
                   "lineHeight")


def _inherit_cell_styles(rows, old_rows) -> Any:
    """Edit mode: a cell written as text (or without some style keys) keeps the style of the cell it replaces; new
    rows take the style of the old last row in the same column. read_pptd shows tables as a text grid (opt28: full
    per-cell styles of an imported deck filled the context and forced 11 compactions on cafe_shrink)."""
    count = 0
    old_rows = [r for r in old_rows if isinstance(r, list)]
    for r, row in enumerate(rows):
        if not isinstance(row, list):
            continue
        model_row = old_rows[r] if r < len(old_rows) else (old_rows[-1] if len(old_rows) > 1 else None)
        for c, cell in enumerate(row):
            old = model_row[c] if model_row is not None and c < len(model_row) else None
            if not isinstance(old, dict):
                continue
            if not isinstance(cell, dict):
                cell = row[c] = {"text": "" if cell is None else str(cell)}
            added = False
            for key in CELL_STYLE_KEYS:
                if key in old and key not in cell:
                    cell[key] = copy.deepcopy(old[key])
                    added = True
            count += added
    return count


GEOMETRY_NOTE = "omitted"


def _compact_element_for_edit(item) -> Any:
    """Edit-mode read view: the same keys, minus bulk the model never edits (vector paths, per-cell style copies)."""
    geometry = item.get("customGeometry")
    if isinstance(geometry, str) and len(geometry) > 120:
        # Imported a:custGeom XML (opt26 import fidelity); kept as-is on write, scaled with bounds by the renderer.
        item["customGeometry"] = {GEOMETRY_NOTE: f"vector outline ({geometry.count('<a:path ')} path(s), "
                                                 f"{len(geometry)} chars) kept as imported; move/resize via bounds"}
    if item.get("sourceBounds") == item.get("bounds"):
        item.pop("sourceBounds", None)
    rows = item.get("rows")
    if item.get("elementType") == "table" and isinstance(rows, list):
        styles, grid = [], []
        for r, row in enumerate(rows):
            cells = row if isinstance(row, list) else []
            grid.append([c.get("text", "") if isinstance(c, dict) else c for c in cells])
            style = [{k: c[k] for k in CELL_STYLE_KEYS if k in c and k != "sourceCell"} if isinstance(c, dict) else {}
                     for c in cells]
            if styles and styles[-1]["style"] == style:
                styles[-1]["rows"][1] = r
            else:
                styles.append({"rows": [r, r], "style": style})
        item["rows"] = grid
        item["row_styles"] = [{"rows": s["rows"][0] if s["rows"][0] == s["rows"][1] else f"{s['rows'][0]}-{s['rows'][1]}",
                               "cells": s["style"]} for s in styles]
        item["rows_note"] = ("rows shown as text. patch rows with strings or {text, fontSize, ...}: keys you omit keep "
                             "the existing cell's style; added rows copy the last row's style. To restyle cells without "
                             "retyping them, patch row_styles alone in this same format (e.g. rows: '1-8', cells: "
                             "[{fontSize: 13}, ...]).")
    return item
