"""Slide density, diagram preservation, volume planning, and layout provenance metrics."""
from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any

import yaml

PAGE_NUMBER = re.compile(r"^\s*(\d{1,3})\s*/\s*(\d{1,3})\s*$")

SHRINK_NEXT = (
    "Group the pages (related neighbours together, the cover alone) and assemble_pages with "
    "{base: n, absorb: [m]}. A merged page file holds the header/footer, a title placeholder and, under "
    "`draft`, its original pages' content. Write each merged page so it is readable, good-looking and "
    "consistent (one size per text role, body and tables at least 12pt): dense originals need real "
    "cutting and a clear theme, sparse ones need a good layout. What to keep and how to lay it out is "
    "yours; no new facts or figures. Then render_pptd, fix what you see, deliver."
)


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _texts(element: dict[str, Any]) -> str:
    content = element.get("content") if isinstance(element.get("content"), dict) else {}
    return str(content.get("text", "") or "")


def _diagram(page) -> dict | None:
    """Flowchart on an imported page: arrow connectors, decision diamonds and the labelled nodes."""
    elements = page.get("elements") or []
    arrows = [e for e in elements if e.get("elementType") == "line" and (e.get("startArrow") or e.get("endArrow"))]
    decisions = [_texts(e) for e in elements if e.get("elementType") == "shape" and e.get("shapeName") == "diamond"]
    if len(arrows) < 2:          # a lone diamond is often just a card shape (e12 p4), not a flowchart
        return None
    nodes = [_texts(e) for e in elements if e.get("elementType") == "shape" and _texts(e).strip()]
    branches = sum(1 for e in arrows if len(str(e.get("points", "")).split()) > 2)
    return {"arrows": len(arrows), "elbow_arrows": branches, "decisions": decisions, "nodes": nodes,
            "rule": "Rebuild this as the same diagram: every node, every arrow, the decision diamond with its "
                    "是/否 (yes/no) branches and any loop back. Draw with shape + line elements (startArrow/endArrow, "
                    "multi-point points for elbows); a linear step/process pattern loses the branches."}


def diagram_signature(path: Path) -> list[dict]:
    """Per page of a PPTX: connectors with arrowheads and decision diamonds."""
    from pptx import Presentation
    out = []
    for slide in Presentation(path).slides:
        arrows = decisions = 0
        for node in slide.shapes._spTree.iter():
            tag = node.tag.rsplit("}", 1)[-1]
            if tag in ("cxnSp", "sp"):
                ends = [e for e in node.iter() if e.tag.rsplit("}", 1)[-1] in ("headEnd", "tailEnd")
                        and e.get("type", "none") != "none"]
                arrows += 1 if ends else 0
                geom = [g.get("prst") for g in node.iter() if g.tag.rsplit("}", 1)[-1] == "prstGeom"]
                decisions += 1 if any(g in ("diamond", "flowChartDecision") for g in geom) else 0
        out.append({"arrows": arrows, "decisions": decisions})
    return out


def diagram_issues(original: Path, edited: Path) -> list[dict]:
    """Rebuild must keep a flowchart's branches (badcase 10-27: a yes/no decision became a 5-step line).
    Arrow count may shrink a little (elbow drawn as 3 segments counts once per segment in output, so only
    losses are checked) but the decision diamonds must survive."""
    before, after = diagram_signature(original), diagram_signature(edited)
    issues = []
    for index, (src, out) in enumerate(zip(before, after), 1):
        if src["arrows"] < 2:
            continue                 # no connectors: diamonds there are decorative cards (e12 p4)
        if src["decisions"] and out["decisions"] < src["decisions"]:
            issues.append({"code": "flowchart_branch_lost", "page": index, "original_decisions": src["decisions"],
                           "output_decisions": out["decisions"], "original_arrows": src["arrows"],
                           "hint": "The original page is a flowchart with a decision. Keep the diamond, its 是/否 branches "
                                   "and arrows (shape + line elements with endArrow); do not turn it into a linear step list."})
        elif src["arrows"] >= 3 and out["arrows"] < src["arrows"] - 1:
            issues.append({"code": "flowchart_arrows_lost", "page": index, "original_arrows": src["arrows"],
                           "output_arrows": out["arrows"],
                           "hint": "Keep every arrow of the original diagram (line elements with endArrow)."})
    return issues


def text_stats(path: Path) -> list[dict]:
    """Per page: visible characters, text runs and native-table cell font runs.

    Tables used to contribute only character counts. Keep their runs separate so a small
    footer or caption elsewhere in the source cannot make a condensed table's 10pt body
    look acceptable (opt26 cafe: 14pt tables became 10/11pt).
    """
    from pptx import Presentation
    stats = []
    for slide in Presentation(path).slides:
        chars, runs, tables = 0, [], []
        def walk(shapes) -> Any:
            for shape in shapes:
                if str(shape.shape_type).startswith("GROUP"):
                    yield from walk(shape.shapes)
                else:
                    yield shape
        for shape in walk(slide.shapes):
            if shape.has_text_frame:
                for paragraph in shape.text_frame.paragraphs:
                    for run in paragraph.runs:
                        n = len(run.text.strip())
                        chars += n
                        if n and run.font.size:
                            runs.append((run.font.size.pt, n))
            if shape.has_table:
                chars += sum(len(c.text) for r in shape.table.rows for c in r.cells)
                element = shape.name.split(":")[1] if shape.name.startswith("PPTD:") else shape.name
                cells = []
                for row_no, row in enumerate(shape.table.rows):
                    for col_no, cell in enumerate(row.cells):
                        text = cell.text.strip()
                        cell_runs = []
                        for paragraph in cell.text_frame.paragraphs:
                            for run in paragraph.runs:
                                n = len(run.text.strip())
                                if n and run.font.size:
                                    cell_runs.append((run.font.size.pt, n))
                        if text and cell_runs:
                            cells.append({"row": row_no, "col": col_no, "text": text,
                                          "runs": cell_runs})
                tables.append({"elementId": element, "cells": cells})
        stats.append({"chars": chars, "runs": runs, "tables": tables})
    return stats


def _body_size(stats) -> Any:
    sizes = sorted((size, n) for page in stats for size, n in page["runs"])
    total = sum(n for _, n in sizes)
    if not total:
        return None
    acc = 0
    for size, n in sizes:
        acc += n
        if acc >= total / 2:
            return size


READABLE_PT = 10.0          # body text below this is hard to read on a projected 16:9 slide
STRUCTURAL_PAGE_CHARS = 80      # cover / divider / end pages are left out of "how full are body pages"


def page_capacity(original: Path, stats: list[dict] | None = None) -> dict:
    """How many characters fit comfortably on one page of this deck at its own body size.

    Area estimate: ~90% x 72% of the slide is usable, a CJK character at body size b takes about b x 1.5b
    (line height), and a readable page fills about 35% of that. On 16:9 at 13-14 pt this gives ~400-460,
    which separates the airy decks (e15 median 250) from the full ones (cafe median 653)."""
    from pptx import Presentation
    deck = Presentation(original)
    width, height = deck.slide_width.pt, deck.slide_height.pt
    stats = stats if stats is not None else text_stats(original)
    body = _body_size(stats) or 14.0
    full = (width * 0.9) * (height * 0.72) / (body * body * 1.5)
    return {"body_pt": body, "comfortable_chars": int(round(full * 0.35))}


def volume_plan(original: Path, policy: str, target_pages: int, pages: list[dict] | None = None) -> dict:
    """Select the current route without making text volume a shrink accounting rule:
    - shrink              -> one route: compose readable merged pages from original material;
    - expand, full pages   -> restructure (11-05, replaced "spread"): cover kept, each section of a full page gets
                              its own re-composed page in the original style, no new facts (expand_plan.py);
    - expand, airy pages   -> enrich: add explanation/example pages that do not repeat or contradict the deck."""
    stats = text_stats(original)
    chars = [p["chars"] for p in stats]
    capacity = page_capacity(original, stats)
    comfortable = capacity["comfortable_chars"]
    body_pages = [c for c in chars if c >= STRUCTURAL_PAGE_CHARS] or chars or [0]
    median = statistics.median(body_pages)
    total = sum(chars)
    plan = {"page_chars": chars, "total_chars": total, "median_body_page_chars": round(median),
            "comfortable_chars_per_page": comfortable, "body_pt": capacity["body_pt"],
            "target_pages": target_pages}
    if policy == "shrink":
        per_page = total / max(target_pages, 1)
        plan["chars_per_target_page"] = round(per_page)
        plan["mode"] = "shrink"
        plan["instruction"] = SHRINK_NEXT
    elif policy == "expand":
        crowded = sorted((n for n, c in enumerate(chars, 1) if c >= 0.8 * comfortable), key=lambda n: -chars[n - 1])
        plan["crowded_pages"] = crowded
        suggestion = None
        if pages:
            from .expand_plan import restructure_plan
            suggestion = restructure_plan(pages, target_pages)
        # Topic expansion also fits decks whose pages are not packed with text but are built from several
        # sections (cards, table + notes, KPI tiles + paragraph; 1.7 books 6->12 at 288/400 characters): each
        # section can carry a page. Only decks too thin for that (under ~60 original characters per new page, or
        # one section per page) add explanation pages instead.
        body = [r for r in (suggestion or {}).get("roles", []) if r["role"] == "body"]
        sectioned = bool(body) and sum(len(r["sections"]) for r in body) >= 1.5 * len(body)
        per_page = sum(r["chars"] for r in body) / max(target_pages - 2, 1)
        if median >= 0.8 * comfortable or (sectioned and per_page >= 60):
            plan["mode"] = "restructure"
            plan["instruction"] = (
                f"Content pages are full or built from several sections (median {round(median)} characters vs "
                f"~{comfortable} comfortable"
                + (f"; {sum(len(r['sections']) for r in body)} sections on {len(body)} body pages" if body else "")
                + "): expand BY TOPIC. Keep the "
                "cover (and contents/divider/closing pages) as they are; split every content-heavy page into its sections "
                "(cards/columns listed in sections) and give each section its own page in the original visual style, "
                "re-composed for that topic (key figures, point cards, steps, comparison) instead of one stretched card. "
                "Use suggested_plan unless the content argues otherwise: {base: n, part: [k]} = section k of page n on its "
                "own page, {contents: true} = a contents page, {base: n} = page kept whole. No new facts or numbers; "
                "every original figure stays visible.")
            if suggestion:
                plan["pages"] = suggestion["roles"]
                plan["suggested_plan"] = suggestion["suggested_plan"]
        else:
            plan["mode"] = "enrich"
            plan["instruction"] = (
                f"Pages are airy (median {round(median)} characters vs ~{comfortable} comfortable): keep every original page "
                "and add new pages ({like: n}) with explanation, examples, steps or diagrams that deepen existing points. "
                "New pages must not repeat an existing chapter or restate any number/assumption differently from the deck.")
    return plan


def split_duplicates(original: Path, edited: Path) -> list[dict]:
    """Lines shown on two or more output pages that the original showed only once: a split page whose
    copies still carry the same section (a split page moves each section to ONE page)."""
    from pptx import Presentation

    def lines_by_page(path) -> Any:
        pages = []
        for slide in Presentation(path).slides:
            found: set[str] = set()
            def walk(shapes: Any, acc: set[str] = found) -> None:
                for shape in shapes:
                    if str(shape.shape_type).startswith("GROUP"):
                        walk(shape.shapes, acc)
                    elif shape.has_text_frame:
                        acc.update(p.text.strip() for p in shape.text_frame.paragraphs if len(p.text.strip()) >= 12)
                    elif getattr(shape, "has_table", False) and shape.has_table:
                        acc.update(c.text.strip() for r in shape.table.rows for c in r.cells if len(c.text.strip()) >= 12)
            walk(slide.shapes)
            pages.append(found)
        return pages

    before, after = lines_by_page(original), lines_by_page(edited)
    repeated_in_original = {line for line in set().union(*before) if sum(line in p for p in before) > 1} if before else set()
    seen: dict[str, list[int]] = {}
    for index, lines in enumerate(after, 1):
        for line in lines - repeated_in_original:
            seen.setdefault(line, []).append(index)
    pairs: dict[tuple, list[str]] = {}
    for line, pages in seen.items():
        if len(pages) > 1:
            pairs.setdefault(tuple(pages), []).append(line)
    return [{"code": "duplicated_after_split", "output_pages": list(pages), "lines": len(lines), "example": lines[0][:60],
             "hint": "The same original text is on several pages. When splitting a page, keep each section's text on ONE "
                     "page and delete it from the other."}
            for pages, lines in sorted(pairs.items()) if len(lines) >= 3]   # a shared title+subtitle alone is fine


def _small_runs(path: Path, page: int, below: float, limit: int = 6) -> list[dict]:
    """Text runs under `below` pt on one output page, with the PPTD elementId taken from the shape name."""
    from pptx import Presentation
    found = {}
    slide = Presentation(path).slides[page - 1]

    def walk(shapes) -> Any:
        for shape in shapes:
            if str(shape.shape_type).startswith("GROUP"):
                yield from walk(shape.shapes)
            else:
                yield shape
    for shape in walk(slide.shapes):
        if not shape.has_text_frame:
            continue
        element = shape.name.split(":")[1] if shape.name.startswith("PPTD:") else shape.name
        for paragraph in shape.text_frame.paragraphs:
            for run in paragraph.runs:
                if run.font.size and run.font.size.pt < below and len(run.text.strip()) >= 2:
                    item = found.setdefault(element, {"elementId": element, "pt": run.font.size.pt, "text": ""})
                    item["pt"] = min(item["pt"], run.font.size.pt)
                    if len(item["text"]) < 40:
                        item["text"] += run.text.strip()[:40 - len(item["text"])]
    return list(found.values())[:limit]


def _norm_table_text(text: str) -> str:
    return "".join(str(text).split())


def _table_font_issues(original_stats, edited_stats, edited_page: int, floor: float) -> list[dict]:
    """Compare each output table with the most similar original table.

    The baseline is table-local and character-weighted. We therefore preserve an originally
    small table while catching a table whose whole body was shrunk to fit a merge.
    """
    source_tables = [table for page in original_stats for table in page.get("tables", [])
                     if table.get("cells")]
    output_tables = (edited_stats[edited_page - 1].get("tables", [])
                     if 0 < edited_page <= len(edited_stats) else [])
    findings = []
    for output in output_tables:
        out_cells = output.get("cells", [])
        if not out_cells:
            continue
        out_text = {_norm_table_text(c["text"]) for c in out_cells if _norm_table_text(c["text"])}
        if not out_text:
            continue
        best, best_score, best_hits = None, 0.0, 0
        for source in source_tables:
            source_text = {_norm_table_text(c["text"]) for c in source.get("cells", []) if _norm_table_text(c["text"])}
            if not source_text:
                continue
            exact = len(out_text & source_text)
            # Condensation can alter a cell slightly; a substantial shared cell still identifies
            # the original table, while a lone common header is not enough.
            score = exact / max(1, len(out_text | source_text))
            if score > best_score or (score == best_score and exact > best_hits):
                best, best_score, best_hits = source, score, exact
        if best is None or best_score < 0.20 or best_hits < 2:
            continue
        source_runs = [run for cell in best.get("cells", []) for run in cell.get("runs", [])]
        total = sum(n for _, n in source_runs)
        if not total:
            continue
        ordered = sorted(source_runs)
        acc = 0
        baseline = ordered[-1][0]
        for size, n in ordered:
            acc += n
            if acc >= total / 2:
                baseline = size
                break
        # A source can already use smaller numerals/captions in particular cells. Preserve those
        # exact cells at their original size rather than forcing every cell to the table median.
        source_cell_sizes = {}
        for cell in best.get("cells", []):
            size = _body_size([{"runs": cell.get("runs", [])}])
            if size:
                key = _norm_table_text(cell["text"])
                source_cell_sizes[key] = min(source_cell_sizes.get(key, size), size)
        cells = []
        for cell in out_cells:
            runs = cell.get("runs", [])
            chars = sum(n for _, n in runs)
            if not chars or not runs:
                continue
            minimum = _body_size([{"runs": runs}])
            # Readability, not fidelity: a cell may get smaller than in the original, only not below the floor
            # (or below its own original size when that was already smaller).
            expected = min(floor, source_cell_sizes.get(_norm_table_text(cell["text"]), floor))
            if minimum < expected - 0.25:
                cells.append({"row": cell["row"], "col": cell["col"], "pt": round(minimum, 1),
                              "cell": f"rows[{cell['row']}][{cell['col']}]",
                              "source_pt": round(expected, 1), "text": cell["text"][:40]})
        if cells:
            findings.append({"code": "font_shrunk", "output_page": edited_page,
                             "elementId": output.get("elementId"), "kind": "table",
                             "original_body_pt": round(baseline, 1), "table_cell_count": len(cells),
                             "small_text": [{"elementId": output.get("elementId"), **cell} for cell in cells[:8]],
                             "min_readable_pt": round(floor, 1),
                             "hint": f"OUTPUT page {edited_page} table {output.get('elementId')} has cells below the "
                                     f"readable minimum {round(floor, 1)}pt (cell positions index rows from zero); set "
                                     "them to at least that size and shorten or drop cell text where it no longer fits."})
    return findings


def density_issues(original: Path, edited: Path, policy: str) -> tuple[list[dict], list[dict]]:
    """(blocking issues, warnings). Blocking: body text below a readable size.

    There is no character ceiling any more (11-04): crowding shows up as rendered overflow/overlap, which the
    render checks block, and a fixed count made condensing models trim a few characters per render for dozens
    of turns (1.7 cafe_shrink). Font size is judged for readability, not against the original's exact size."""
    before, after = text_stats(original), text_stats(edited)
    body = _body_size(before)
    total = sum(n for page in before for _, n in page["runs"])
    common = [size for size, _ in {(s, 0) for page in before for s, _ in page["runs"]}
              if sum(n for page in before for s2, n in page["runs"] if s2 == size) >= 0.02 * max(total, 1)]
    floor = min([READABLE_PT, body * 0.85] + common) if body else None
    median_chars = statistics.median([p["chars"] for p in before if p["chars"]] or [0])
    issues, warnings = [], []
    # Density findings are about OUTPUT pages. They used to be keyed "page" and were grouped with
    # ORIGINAL source pages, so the model fixed the wrong pages for 40 minutes (opt23d e14).
    for index, page in enumerate(after, 1):
        # Tables use the plain readable floor: a small source footnote must not license small table text.
        issues.extend(_table_font_issues(before, after, index, READABLE_PT))
        small = sum(n for size, n in page["runs"] if floor and n >= 8 and size < floor - 0.25)
        if small >= 20:
            issues.append({"code": "font_shrunk", "output_page": index, "characters": small,
                           "min_readable_pt": round(floor, 1), "original_body_pt": body,
                           "small_text": _small_runs(edited, index, floor - 0.25),
                           "hint": f"OUTPUT page {index}: these elements are below the readable minimum "
                                   f"{round(floor, 1)}pt. Set them to at least that size (patch_pptd content.fontSize) "
                                   "and shorten or drop detail so they fit"})
        if policy == "expand" and 1 < index < len(after) and median_chars and page["chars"] < median_chars * 0.4:
            warnings.append({"code": "sparse_page", "output_page": index, "characters": page["chars"],
                             "original_median_page_characters": round(median_chars),
                             "hint": "Add explanation, examples or a diagram at the original pages' density"})
    if policy == "expand":
        issues.extend(split_duplicates(original, edited))
    return issues, warnings


def _signature(page) -> Any:
    """Visual vocabulary of a page: which kinds of non-text elements in which colours/assets. Positions are
    left out on purpose: condensing or merging content legitimately moves and resizes cards."""
    sig = set()
    for e in page.get("elements") or []:
        if not isinstance(e, dict) or e.get("elementType") not in ("shape", "image", "line", "icon"):
            continue
        fill = e.get("fill") if isinstance(e.get("fill"), dict) else {}
        border = e.get("border") if isinstance(e.get("border"), dict) else {}
        sig.add((e["elementType"], e.get("shapeName"), str(fill.get("color", "")).upper(),
                 str(border.get("color", "")).upper(), e.get("src") if e["elementType"] == "image" else None))
    return sig


def _background_key(page) -> Any:
    bg = page.get("background") if isinstance(page.get("background"), dict) else {}
    return (bg.get("type"), bg.get("src") or str(bg.get("color", "")).upper())


def layout_provenance_issues(project: Path, original_import: Path, assembled: list[int] | None = None) -> list[dict]:
    """Expand/shrink must keep the original deck's look: each output page descends from an original page
    (layoutFrom) and still shares its background and a good part of its non-text structure.
    opt19 e15 wrote five plain white pages with write_file and never used assemble_pages."""
    from .pptd_backend.pptd import load_project
    built = load_project(project)
    source = [_load(original_import / p) for p in _load(original_import / "deck.pptd")["pages"]]
    issues = []
    for index, (_, _, page) in enumerate(built.pages, 1):
        if not isinstance(page, dict):
            continue
        ref = page.get("layoutFrom", page.get("new_page_from_layout"))
        if not isinstance(ref, int) and assembled and index <= len(assembled):
            ref = assembled[index - 1]          # the key was lost in a rewrite; assemble_pages recorded the base
        if not isinstance(ref, int) or not 1 <= ref <= len(source):
            issues.append({"page": index, "code": "page_without_original_layout",
                           "hint": "Expand/shrink pages start from an original page: use assemble_pages "
                                   "({base: n} / {like: n}) instead of writing new pages from scratch"})
            continue
        original = source[ref - 1]
        wanted, have = _signature(original), _signature(page)
        shared = len(wanted & have) / len(wanted) if wanted else 1.0
        if _background_key(original) != _background_key(page) and shared < 0.5:
            issues.append({"page": index, "code": "original_layout_not_kept", "layout_from": ref,
                           "shared_structure": round(shared, 2),
                           "hint": f"This page no longer looks like original page {ref}: keep its background and most "
                                   "of its cards/images/lines (move or resize them as needed) instead of replacing the layout"})
    return issues
