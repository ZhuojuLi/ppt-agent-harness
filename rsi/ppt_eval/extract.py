"""Extract deck structure and slide text from a .pptx file (read-only).

Limitations / heuristics:
- SmartArt diagrams (graphicFrame with DiagramML) and OLE objects are not
  parsed here; their text is not recovered, and the frame is reported as a
  best-effort shape kind ("other"). Charts ARE parsed for title, categories
  and series values.
- Geometry suspects (out_of_bounds / nonpositive_size) are coordinate
  heuristics only, not proven visual defects: off-slide shapes may be
  hidden intentionally, and only top-level shapes (including top-level group
  bounds) are compared against the slide bounds (group children carry
  inherited coordinate transforms). shape_index refers to the index within
  the emitted "shapes" list, which includes nested group children.
- Slide-number placeholders are included in slide text and the shapes list:
  page-number consistency is an audit target. Only a default slide-number
  placeholder in the notes slide, if encountered, is skipped from notes text.
- Failures extracting optional data (chart details, notes) are downgraded
  to per-slide extraction_warnings; only a structurally invalid/missing
  package raises.
"""
from __future__ import annotations

import math
import pathlib
from typing import Any

from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.exc import PackageNotFoundError
from pptx.oxml.ns import qn

_KIND_MAP = {MSO_SHAPE_TYPE.AUTO_SHAPE: "text", MSO_SHAPE_TYPE.TEXT_BOX: "text",
             MSO_SHAPE_TYPE.PLACEHOLDER: "text", MSO_SHAPE_TYPE.TABLE: "table",
             MSO_SHAPE_TYPE.CHART: "chart", MSO_SHAPE_TYPE.PICTURE: "image",
             MSO_SHAPE_TYPE.GROUP: "group"}


def _bounds(shape) -> Any:
    try:
        return [int(shape.left), int(shape.top), int(shape.width), int(shape.height)]
    except (TypeError, ValueError, NotImplementedError):
        return [None, None, None, None]


def _lines(tf) -> list[Any]:
    out = []
    for para in tf.paragraphs:
        try:
            text = para.text
        except Exception:
            text = "".join(r.text or "" for r in para.runs)
        out.append(text)
    return [ln for ln in out if ln.strip()]


def _tf_text(tf) -> Any:
    return "\n".join(_lines(tf))


def _shape_text(shape) -> Any:
    try:
        if getattr(shape, "has_table", False):
            rows = ["\t".join((c.text or "").strip() for c in row.cells)
                    for row in shape.table.rows]
            return "\n".join(r for r in rows if r.strip(" \t"))
        if shape.has_text_frame:
            return _tf_text(shape.text_frame)
    except Exception:
        return ""
    return ""


def _geom_suspects(shapes, width, height) -> Any:
    """Flag top-level shapes (including group bounds); skip nested children."""
    suspects = []
    for idx, sh in shapes:
        x, y, w, h = _bounds(sh)
        if None in (x, y, w, h):
            continue
        if w <= 0 or h <= 0:
            if sh.shape_type != MSO_SHAPE_TYPE.LINE:
                suspects.append({"kind": "nonpositive_size", "shape_index": idx,
                                 "detail": f"shape width={w}, height={h}"})
        elif x < 0 or y < 0 or x + w > width or y + h > height:
            suspects.append({"kind": "out_of_bounds", "shape_index": idx,
                             "detail": f"bounds ({x}, {y}, {w}, {h}) vs slide "
                                       f"({width}, {height})"})
    return suspects


def _chart_dict(shape, warnings) -> Any:
    """Return (title, categories, series, series_lines) or None on failure.

    series_lines holds one visible-text line per series in
    "name: category=value" form so chart numbers appear in slide text with
    their association. Native char counting is done by the caller and never
    includes chart metadata.
    """
    try:
        chart = shape.chart
    except Exception:
        warnings.append("failed to read chart")
        return None
    try:
        title = _tf_text(chart.chart_title.text_frame).strip() if chart.has_title else ""
    except Exception:
        warnings.append("failed to extract chart title")
        title = ""
    cats, series, series_lines = [], [], []
    try:
        cats = [str(p.label) for p in chart.plots[0].categories]
    except Exception:
        warnings.append("failed to extract chart categories")
    for plot in chart.plots:
        # python-pptx Plot has no chart_type property; read its actual OOXML
        # plot element so combination charts retain each series' native type.
        plot_type = plot._element.tag.rsplit("}", 1)[-1].removesuffix("Chart")
        if plot_type == "bar":
            direction = plot._element.find(qn("c:barDir"))
            plot_type = "column" if direction is not None and direction.get("val") == "col" else "bar"
        try:
            plot_categories = [str(p.label) for p in plot.categories]
        except Exception:
            plot_categories = []
        try:
            plot_series = list(plot.series)
        except Exception:
            warnings.append("failed to read chart series")
            continue
        for s in plot_series:
            vals = []
            try:
                raw = list(s.values)
            except Exception:
                warnings.append("failed to read series values")
                raw = []
            for v in raw:
                if v is None:
                    vals.append(None)
                    continue
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    warnings.append("nonnumeric chart value converted to null")
                    vals.append(None)
                    continue
                if not math.isfinite(fv):
                    warnings.append("nonfinite chart value converted to null")
                    vals.append(None)
                    continue
                vals.append(int(fv) if fv.is_integer() else fv)
            try:
                name = str(s.name) if s.name else ""
            except Exception:
                warnings.append("failed to read series name")
                name = ""
            rec = {"name": name, "values": vals, "categories": plot_categories}
            if plot_type:
                rec["plot_type"] = plot_type
            series.append(rec)
            pairs = []
            for c, v in zip(plot_categories, vals):
                pairs.append(f"{c}:{'null' if v is None else v}")
            if not pairs:
                pairs = [str(v) for v in vals]
            label = f"{name}: {' '.join(pairs)}" if name else " ".join(pairs)
            if pairs:
                series_lines.append(label)
    return title, cats, series, series_lines


def _flatten(shapes, depth=0) -> Any:
    for sh in shapes:
        yield sh, depth
        if sh.shape_type == MSO_SHAPE_TYPE.GROUP:
            try:
                yield from _flatten(sh.shapes, depth + 1)
            except Exception:
                pass


def _slide(rec, slide, page, width, height, stats) -> None:
    warnings, shapes_out, charts, native_chars = [], [], [], 0
    text_parts, table_count, image_count = [], 0, 0
    top = list(slide.shapes)
    geom_shapes = []
    for sh, depth in _flatten(top):
        if depth == 0:
            geom_shapes.append((len(shapes_out), sh))
        kind = _KIND_MAP.get(sh.shape_type, "other")
        text = _shape_text(sh)
        if kind in {"text", "table"} and text:
            native_chars += sum(len(ln) for ln in text.split("\n"))
        if text:
            text_parts.append(text)
        if kind == "table":
            table_count += 1
        elif kind == "image":
            image_count += 1
        elif kind == "chart":
            extracted = _chart_dict(sh, warnings)
            if extracted:
                ct, cats, series, series_lines = extracted
                charts.append({"title": ct, "categories": cats, "series": series})
                if ct:
                    text_parts.append(ct)
                if cats:
                    text_parts.append("\t".join(cats))
                text_parts.extend(series_lines)
        shapes_out.append({"kind": kind, "text": text, "source_shape_id": sh.shape_id,
                           "source_text": sh.text if getattr(sh, "has_text_frame", False) else text,
                           "bounds_emu": _bounds(sh),
                           "nested": depth > 0})
    notes = ""
    try:
        if slide.has_notes_slide:
            notes_tf = slide.notes_slide.notes_text_frame
            lines = []
            for para in notes_tf.paragraphs:
                try:
                    text = para.text
                except Exception:
                    text = "".join(r.text or "" for r in para.runs)
                if text.strip():
                    lines.append(text)
            notes = "\n".join(lines)
    except Exception:
        warnings.append("failed to extract notes")
    try:
        title = slide.shapes.title.text.strip() if slide.shapes.title is not None else ""
    except Exception:
        title = ""
    for _ in warnings:
        stats["warnings_total"] = stats.get("warnings_total", 0) + 1
    rec.update({
        "page": page, "title": title, "text": "\n\n".join(text_parts), "notes": notes,
        "shapes": shapes_out, "charts": charts, "table_count": table_count,
        "native_text_chars": native_chars, "image_count": image_count,
        "geometry_suspects": _geom_suspects(geom_shapes, width, height),
        "extraction_warnings": warnings,
    })
    stats["native_text_chars"] += native_chars
    stats["image_count"] += image_count
    stats["chart_count"] += len(charts)
    stats["table_count"] += table_count


def read_deck(path: str | pathlib.Path) -> dict:
    """Read a .pptx and return a JSON-serializable deck summary (read-only)."""
    try:
        prs = Presentation(path)
    except PackageNotFoundError as exc:
        raise ValueError(f"invalid or missing PPTX package: {path}") from exc
    width, height = int(prs.slide_width), int(prs.slide_height)
    slides, stats = [], {k: 0 for k in
                         ("native_text_chars", "image_count", "chart_count", "table_count")}
    for idx, slide in enumerate(prs.slides, 1):
        rec = {}
        _slide(rec, slide, idx, width, height, stats)
        slides.append(rec)
    return {"page_count": len(prs.slides), "size_emu": [width, height],
            "slides": slides, "stats": stats}
