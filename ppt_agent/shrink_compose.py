"""Shrink: a merged page starts with its original pages' content in the page file (user decision 11-09).

History:
- 1.8 kept the base page and left the absorbed page to the model, which pasted it as text into leftover space.
- opt52 v1 placed every source page as a scaled-down miniature (fonts shrunk too): 85-121 requests of
  coordinate fixing, text stayed small. Don't shrink fonts.
- opt53/54 gave an EMPTY content area plus screenshots and files; the model authored the whole page. High visual quality
  visually, but in one run (opt54c cafe8 p4) it wrote its own emergency plan instead of the originals' content.
- 11-09 trial: originals' content placed in bands at original font size -> every single-line label overflowed
  once heights were compressed (hundreds of hard_text_overflow errors), the draft could not even render.

Now: the rendered part of the merged page is the base page's chrome (background, header, footer, page number) and
a title placeholder; the page's `draft` key carries every original page's content blocks in compact form
(text with its main style, compact tables with fit: auto, charts, pictures), each with the bounds it had on its
original page and its sourceRefs. The model edits that material into the page: picks, shortens, lays out. The
renderer ignores `draft`; a write of the whole page drops it.
"""
from __future__ import annotations

import copy
from typing import Any

from .expand_plan import page_blocks
from .table_compact import compact_table

PLACEHOLDER = "【待填"


def _bounds(e) -> Any:
    b = e.get("bounds")
    return [float(v) for v in b] if isinstance(b, list) and len(b) == 4 else None


def _content(page: dict, size) -> list[dict]:
    info = page_blocks(page, size)
    chrome = set(info["chrome"])
    return [e for e in page.get("elements") or [] if isinstance(e, dict) and e.get("elementId") not in chrome
            and _bounds(e)]


def _content_area(chrome: list[dict], size) -> tuple[float, float]:
    width, height = size
    tops = [b[1] + b[3] for e in chrome if (b := _bounds(e)) and b[1] < 0.25 * height
            and b[2] * b[3] < 0.5 * width * height]
    bottoms = [b[1] for e in chrome if (b := _bounds(e)) and b[1] > 0.75 * height
               and b[2] * b[3] < 0.5 * width * height]
    return (max(tops) + 12 if tops else 0.18 * height), (min(bottoms) - 8 if bottoms else 0.92 * height)


# Draft blocks are written one per line (edit_ops._dump_plain). opt55: the vertical form made a merged page file
# 600-775 lines for ~1200 characters of text; the model read each page in 3 parts or grepped it.
FlowMap = dict


def _key(run: dict) -> str:
    return repr(sorted((k, v) for k, v in run.items() if k != "text"))


def _hex(value) -> Any:
    return value.get("color") if isinstance(value, dict) else value


def _block(e: dict, ref: int) -> FlowMap:
    """One original content element, reduced to what the model needs to rebuild it: id (p<page>_<element>, also
    its source), type, old bounds, text with its main size/colour/weight, a card's fill, a table's rows, a chart's
    data, an image's file. Full styles stay on the original page files (source_files) if needed."""
    eid, kind = str(e["elementId"]), e.get("elementType")
    out = FlowMap(id=f"p{ref}_{eid}", type=kind, was=[round(v) for v in _bounds(e)])
    content = e.get("content") if isinstance(e.get("content"), dict) else {}
    text = str(content.get("text", "")).strip()
    if text:
        out["text"] = text
        for key in ("fontSize", "bold", "color"):
            if content.get(key) not in (None, False):
                out[key] = content[key]
    if kind == "shape":
        if e.get("shapeName"):
            out["shape"] = e["shapeName"]
        if _hex(e.get("fill")):
            out["fill"] = _hex(e.get("fill"))
    if kind == "table":
        table = compact_table(e) if e.get("fit") != "auto" else e
        out["rows"] = [" | ".join(str(c.get("text", "") if isinstance(c, dict) else c) for c in row)
                       for row in table.get("rows") or []]
        style = table.get("style") if isinstance(table.get("style"), dict) else {}
        head = style.get("firstRowStyle") or {}
        if _hex(head.get("fill")):
            out["header_fill"] = _hex(head.get("fill"))
        bands = [_hex(b.get("fill")) for b in style.get("bodyStyles") or [] if _hex(b.get("fill"))]
        if bands:
            out["row_fills"] = bands
    if kind == "chart":
        for key in ("chartType", "data", "series"):
            if key in e:
                out[key] = e[key]
    if kind in ("image", "icon"):
        for key in ("src", "iconName", "crop"):
            if key in e:
                out[key] = e[key]
    return out


def compose_merged_page(base: dict, absorbed: list[tuple[int, dict]], base_ref: int, size=(960.0, 540.0)) -> dict:
    """Return the merged page: base chrome + title placeholder, and the originals' content under `draft`."""
    page = copy.deepcopy(base)
    base_info = page_blocks(page, size)
    chrome = [e for e in page.get("elements") or [] if e.get("elementId") in base_info["chrome"]]
    # e14 (opt53): a page without a recognisable title matched an element with no text at all -> KeyError
    title_id = next((e["elementId"] for e in chrome if base_info["title"] and isinstance(e.get("content"), dict)
                     and str(e["content"].get("text", "")).strip() == base_info["title"]), None)
    for e in chrome:
        if e.get("elementId") == title_id:
            text = f"{PLACEHOLDER}：一个标题概括合并的内容】"
            e["content"]["text"] = text
            for paragraph in e["content"].get("paragraphs") or []:
                for i, run in enumerate(paragraph.get("runs") or []):
                    run["text"] = text if i == 0 else ""
    sources = [(base_ref, base)] + list(absorbed)
    top, bottom = _content_area(chrome, size)
    draft = []
    for ref, source in sources:
        content = sorted(_content(source, size), key=lambda e: (round(_bounds(e)[1] / 20), _bounds(e)[0]))
        draft.append({"original_page": ref, "blocks": [_block(e, ref) for e in content]})
    for e in chrome:
        # The chrome is short header/footer text with one style: drop the importer's per-run copy (paragraphs)
        # and frame so the model reads a few lines per element (rendered the same from text + fontSize/colour).
        content = e.get("content")
        if isinstance(content, dict) and content.get("paragraphs") and len(content["paragraphs"]) == 1 \
                and len({_key(r) for r in content["paragraphs"][0].get("runs") or []}) <= 1:
            content.pop("paragraphs", None)
            content.pop("frame", None)
    page["elements"] = chrome
    page["draft"] = {
        "how": ("Source material of the original pages merged here (id p<page>_<element>; rows = original table rows). "
                "Reorganize freely for clarity and aesthetics inside content_area: extract key points, turn sequential "
                "or process tables/lists into flowcharts (use connect lines) or timelines, turn key numbers into "
                "visual callouts, and keep a compact table (fit: auto) ONLY where multi-column lookup is genuinely "
                "the clearest format. Keep all facts and numbers faithful to the original — no invented figures. "
                "Write the complete redesigned page with write_file (without this draft key)."),
        "content_area": [0, round(top), size[0], round(bottom - top)],
        "sources": draft}
    page["merged_from"] = [ref for ref, _ in sources]
    return {"page": page, "summary": {"sources": page["merged_from"],
                                      "draft_blocks": sum(len(d["blocks"]) for d in draft)}}
