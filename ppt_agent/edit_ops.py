"""Edit-chain operations that keep the user's original deck as the material.

- assemble_pages: shrink/expand by composing a new PPTD project out of the imported original page
  files (each target page starts as a copy of an original page, so its layout, colors, big numbers,
  icons and photos survive). Replaces "regenerate every page from a script" (v1.3 e14).
- rebuild_assets: for restyle with approach=rebuild, bring original notes, photos and backgrounds into a
  freshly initialised skeleton so content is kept while the visual system is replaced (e12-type decks).
- density_issues: guard against stuffing pages (tiny fonts, merged walls of text) and report sparse pages.
"""
from __future__ import annotations

import json
import re
import shutil
import statistics
from difflib import SequenceMatcher
from pathlib import Path

import yaml

PAGE_NUMBER = re.compile(r"^\s*(\d{1,3})\s*/\s*(\d{1,3})\s*$")


def replace_rich_text(paragraphs, text):
    """Keep formatting on unchanged spans; inserted/replaced text inherits the nearby run."""
    old, styles = [], []
    fallback = ({k: v for k, v in paragraphs[0].items() if k != "runs"}, {})
    for n, paragraph in enumerate(paragraphs):
        para = {k: v for k, v in paragraph.items() if k != "runs"}
        if n:
            old.append("\n"); styles.append((para, {}))
        for run in paragraph.get("runs", []):
            value = "\n" if run.get("break") else str(run.get("text", ""))
            style = {k: v for k, v in run.items() if k not in ("text", "break")}
            if value and not run.get("break"):
                fallback = (para, style)
            old.extend(value); styles.extend([(para, style)] * len(value))
    assigned = []
    for op, a, b, c, d in SequenceMatcher(None, "".join(old), text, autojunk=False).get_opcodes():
        if op == "equal":
            assigned.extend(styles[a:b])
        elif op in ("replace", "insert"):
            nearby = styles[min(a, len(styles) - 1)] if styles else fallback
            assigned.extend([nearby] * (d - c))
    result, runs, para = [], [], assigned[0][0] if assigned else fallback[0]
    for char, (pstyle, rstyle) in zip(text, assigned):
        if char == "\n":
            result.append({**para, "runs": runs})
            runs, para = [], pstyle
        else:
            if not runs:
                para = pstyle
            if runs and {k: v for k, v in runs[-1].items() if k != "text"} == rstyle:
                runs[-1]["text"] += char
            else:
                runs.append({**rstyle, "text": char})
    result.append({**para, "runs": runs or [{**fallback[1], "text": ""}]})
    return result


class _PlainDumper(yaml.SafeDumper):
    def ignore_aliases(self, data):          # no &id/*id anchors in page files the model reads (11-09)
        return True


class _FlowList(list):
    """Draft block list: every block on one line ({...}), whatever the dumper."""


def _flow_blocks(data):
    """Page dict with draft blocks marked for one-line output (they are plain dicts after a YAML round trip)."""
    draft = data.get("draft") if isinstance(data, dict) else None
    if isinstance(draft, dict):
        for source in draft.get("sources") or []:
            if isinstance(source, dict) and isinstance(source.get("blocks"), list):
                source["blocks"] = _FlowList(source["blocks"])
    return data


def _represent_flow_list(dumper, data):
    return dumper.represent_sequence("tag:yaml.org,2002:seq",
                                     [_FlowDict(item) if isinstance(item, dict) else item for item in data])


class _FlowDict(dict):
    pass


def _represent_flow_dict(dumper, data):
    return dumper.represent_mapping("tag:yaml.org,2002:map", data.items(), flow_style=True)


_PlainDumper.add_representer(_FlowList, _represent_flow_list)
_PlainDumper.add_representer(_FlowDict, _represent_flow_dict)


def _dump_plain(data) -> str:
    """Page YAML for files the model reads: no &id/*id anchors; draft blocks one per line."""
    return yaml.dump(_flow_blocks(data), Dumper=_PlainDumper, allow_unicode=True, sort_keys=False, width=100000)


def _load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _texts(element):
    content = element.get("content") if isinstance(element.get("content"), dict) else {}
    return str(content.get("text", "") or "")


def _set_text(element, text):
    content = element.setdefault("content", {})
    content["text"] = text
    for paragraph in content.get("paragraphs") or []:   # imported rich text renders from paragraphs
        runs = [r for r in paragraph.get("runs", []) if not r.get("break")]
        if runs:
            runs[0]["text"] = text
            for extra in runs[1:]:
                extra["text"] = ""
            break
    if content.get("paragraphs"):
        first = content["paragraphs"][0]
        content["paragraphs"] = [first]


def _renumber(page, index, total, source_page=None):
    for element in page.get("elements") or []:
        if element.get("elementType") not in ("text", "shape"):
            continue
        text = _texts(element)
        if PAGE_NUMBER.match(text):
            current = PAGE_NUMBER.match(text)
            width = len(current.group(1))
            _set_text(element, f"{index:0{width}d} / {total:0{width}d}")
        elif source_page and re.fullmatch(r"\s*\d{1,3}\s*", text) and int(text) == source_page:
            # bare page number ("04") of the source page; a split copy must not show the old number
            _set_text(element, f"{index:0{len(text.strip())}d}")


def _page_summary(page):
    texts = [{"elementId": e["elementId"], "text": _texts(e)[:400]} for e in page.get("elements") or []
             if _texts(e).strip()]
    images = [{"elementId": e["elementId"], "src": e.get("src"), "bounds": e.get("bounds"), "crop": e.get("crop")}
              for e in page.get("elements") or [] if e.get("elementType") == "image"]
    return texts, images


# 11-07: the same model merged two original pages close to Kimi when given only the pages and one sentence
# (reports/opt52/free-merge); our merge/condense recipes, line accounting and layout gates had steered it into
# small text and 54-request runs. Shrink now gets this, references/shrink.md, and visible-defect checks only.
SHRINK_NEXT = ("Group the pages (related neighbours together, the cover alone) and assemble_pages with "
               "{base: n, absorb: [m]}. A merged page file holds the header/footer, a title placeholder and, under "
               "`draft`, its original pages' content. Write each merged page so it is readable, good-looking and "
               "consistent (one size per text role, body and tables at least 12pt): dense originals need real "
               "cutting and a clear theme, sparse ones need a good layout. What to keep and how to lay it out is "
               "yours; no new facts or figures. Then render_pptd, fix what you see, deliver.")

NEXT_BY_MODE = {
    "restructure": ("TOPIC MODE (full pages): each topic page (kind topic_page) carries one section of an original page "
                    "with the original background, title style, cards and icons. Re-compose its content area for that "
                    "topic, like a designer would: retitle it '主题｜结论' from the section, then turn the paragraph into "
                    "structure - a key-figure tile with its label, 2-4 short point cards, steps/timeline, a comparison or a "
                    "simple bar list - built from the page's own card/text elements (move, resize, copy_of to add more of "
                    "the same style). Every line under ~40 characters, page evenly filled, no stretched single card, card "
                    "height follows its text (no tall cards with two lines), vary the layout with the content, never pad a "
                    "card by restating the same sentence. Keep "
                    "every fact and number (the check lists any figure that disappears); wording may change; framework "
                    "labels and figures derived from the deck (shares of a total) are fine, new facts are not. The cover "
                    "stays as it is. The contents page (kind contents) lists the chapters with their page ranges. A "
                    "chapter tag ('01 · 市场与用户') and page number on each topic page help navigation."),
    "enrich": ("ENRICH MODE (airy pages): for new pages (like), replace all 【待填…】 with substantive new material that "
               "deepens an existing point (explanation, example, steps, diagram). Do not repeat an existing chapter or "
               "restate any number/assumption differently from the deck."),
}


RESTRUCTURE_ACCOUNTING = ("Topic pages are checked by facts, not by line: rewording needs no record_changes; every "
                          "figure of the original must stay visible (number_lost blocks). If the original contradicts "
                          "itself (two prices for one thing), keep one value and record_changes the other line "
                          "(action omit, reason). ")

def assemble_pages(source: Path, output: Path, plan: list[dict], policy: str, source_count: int,
                   mode: str | None = None) -> dict:
    """Build `output` from imported original pages.

    plan item: {"base": n, "absorb": [m, ...]} keeps original page n as the layout and lists original pages
    whose content must be merged into it; {"like": n} starts a NEW page from page n's layout with its texts
    replaced by placeholders (expansion). Every original page must appear as base/absorb for expansion."""
    manifest = _load(source / "deck.pptd")
    source_pages = [source / p for p in manifest["pages"]]
    if len(source_pages) != source_count:
        raise ValueError(f"{source} has {len(source_pages)} pages but the original has {source_count}; "
                         "assemble from the untouched import_pptx output")
    if output.exists() and any(output.iterdir()):
        raise ValueError("assemble_pages output must be a new or empty directory")
    used = {}
    restructure = mode == "restructure"
    source_data = [_load(p) for p in source_pages]
    sections_of = {}
    for index, item in enumerate(plan, 1):
        keys = set(item) - {"base", "absorb", "like", "note", "part", "contents"}
        kinds = sum(k in item for k in ("base", "like", "contents"))
        if keys or kinds != 1:
            raise ValueError(f"plan item {index} needs exactly one of base, like or contents (optional absorb/note"
                             + ("/part" if restructure else "") + ")")
        if "contents" in item:
            if not restructure:
                raise ValueError("contents pages belong to topic expansion (volume_plan mode restructure)")
            continue
        if "part" in item:
            if not restructure or "base" not in item:
                raise ValueError(f"plan item {index}: part selects sections of a base page in topic expansion only")
            from .expand_plan import page_blocks
            n = item["base"]
            if not isinstance(n, int) or not 1 <= n <= source_count:
                raise ValueError(f"plan item {index}: page {n} is not in 1..{source_count}")
            if n == 1:
                raise ValueError("The cover (page 1) stays whole: use {base: 1} as the first plan item")
            parts = item["part"] if isinstance(item["part"], list) else [item["part"]]
            count = len(page_blocks(source_data[n - 1])["blocks"])
            bad = [k for k in parts if not isinstance(k, int) or not 1 <= k <= count]
            if bad:
                raise ValueError(f"plan item {index}: page {n} has sections 1..{count}; part {bad} does not exist")
            sections_of.setdefault(n, set()).update(parts)
        refs = [item.get("base") or item.get("like")] + list(item.get("absorb", []))
        for ref in refs:
            if not isinstance(ref, int) or not 1 <= ref <= source_count:
                raise ValueError(f"plan item {index}: page {ref} is not in 1..{source_count}")
        for ref in ([item["base"]] if "base" in item else []) + list(item.get("absorb", [])):
            used.setdefault(ref, []).append(index)
    if restructure:
        from .expand_plan import page_blocks
        if not plan or plan[0] != {"base": 1}:
            raise ValueError("Topic expansion keeps the cover first and whole: start the plan with {base: 1}")
        whole = {item["base"] for item in plan if "base" in item and "part" not in item}
        for n, parts in sections_of.items():
            count = len(page_blocks(source_data[n - 1])["blocks"])
            lost = sorted(set(range(1, count + 1)) - parts)
            if lost and n not in whole:
                raise ValueError(f"Original page {n} has sections 1..{count}; sections {lost} are on no page. "
                                 "Give each section a page or combine it with another: part: [k, m]")
    missing = [p for p in range(1, source_count + 1) if p not in used]
    if policy == "expand" and missing:
        raise ValueError(f"Expansion keeps every original page: original pages {missing} are not used as base or absorb")
    (output / "pages").mkdir(parents=True)
    if (source / "media").exists():
        shutil.copytree(source / "media", output / "media")
    total, files, pages_out = len(plan), [], []
    shown = {e.get("src") for item in plan if "base" in item
             for e in _load(source_pages[item["base"] - 1]).get("elements") or [] if e.get("elementType") == "image"}
    first_body = next((item["base"] for item in plan if item.get("base", 1) != 1 and "base" in item), 1)
    logo_shown, restructured, chapters = set(), [], []
    for index, item in enumerate(plan, 1):
        ref = item.get("base") or item.get("like") or first_body
        page = _load(source_pages[ref - 1])
        page["layoutFrom"] = ref        # expand/shrink pages must descend from an original page layout
        topic_kind = None
        if "contents" in item or "part" in item:
            from .expand_plan import page_blocks
            info = page_blocks(page)
            keep = set(info["chrome"])
            parts = (item["part"] if isinstance(item.get("part"), list) else [item["part"]]) if "part" in item else []
            for k in parts:
                keep.update(info["blocks"][k - 1]["ids"])
            for element in page.get("elements") or []:
                if element.get("elementId") in info["chrome"] and element.get("elementType") == "image":
                    if (ref, element.get("src")) in logo_shown or "contents" in item:
                        keep.discard(element["elementId"])      # one copy of a corner logo per original page
                    else:
                        logo_shown.add((ref, element.get("src")))
            page["elements"] = [e for e in page.get("elements") or [] if e.get("elementId") in keep]
            if "contents" in item:
                page.pop("notes", None)
                title = info["title"]
                for element in page["elements"]:
                    text = _texts(element)
                    if text.strip() and not PAGE_NUMBER.match(text):
                        _set_text(element, "目录" if text.strip() == title else f"【待填：目录页文字，原位置为“{text[:16]}”，可删除】")
                page["contents_page"] = True
                topic_kind = "contents"
            else:
                headings = [info["blocks"][k - 1]["heading"] for k in parts]
                page["topic_of"] = {"page": ref, "parts": parts, "sections": headings}
                chapters.append({"page": index, "from_original_page": ref, "sections": headings})
                same = [n for n, other in enumerate(plan, 1) if other.get("base") == ref and other.get("part") == item["part"]]
                topic_kind = ("topic_page" + (f" share {same.index(index) + 1}/{len(same)}" if len(same) > 1 else ""))
            restructured.append(index)
        if "base" in item:
            # Element-level lineage: a kept element carries the original page/element it came from, so later
            # rewording is attributed by fact rather than by text similarity (kimi-slides review, opt25).
            for element in page.get("elements") or []:
                if isinstance(element, dict) and _texts(element).strip():
                    element["sourceRefs"] = [f"p{ref}:{element['elementId']}"]
        merged = None
        if policy == "shrink" and "base" in item and item.get("absorb"):
            # Merged page = base chrome + every source page's content blocks in its own band (11-07, Kimi case18):
            # the absorbed page arrives as structure, not as text for the model to paste into leftover space.
            from .shrink_compose import compose_merged_page
            composed = compose_merged_page(page, [(m, source_data[m - 1]) for m in item["absorb"]], ref,
                                           tuple(manifest.get("size") or (960.0, 540.0)))
            page, merged = composed["page"], composed["summary"]
        if "like" in item:
            page["new_page_from_layout"] = ref
            page.pop("notes", None)
            for element in page.get("elements") or []:
                if element.get("elementType") == "image" and element.get("src") in shown:
                    element["placeholder_image"] = True   # same photo already on another page; swap or delete
            for element in page.get("elements") or []:
                text = _texts(element)
                if text.strip() and not PAGE_NUMBER.match(text) and not (
                        re.fullmatch(r"\s*\d{1,3}\s*", text) and int(text) == ref):
                    _set_text(element, f"【待填：新内容，原位置文字为“{text[:24]}”】")
        _renumber(page, index, total, ref)
        name = f"pages/{index:02d}.page"
        (output / name).write_text(_dump_plain(page), encoding="utf-8")
        files.append(name)
        absorbed = []
        for other in item.get("absorb", []):
            absorbed.append({"original_page": other})
        texts, images = _page_summary(page)
        copies = [n for n, other in enumerate(plan, 1) if other.get("base") == ref] if "base" in item else []
        kind = (topic_kind if topic_kind else "merged_page" if merged and len(merged["sources"]) > 1 else
                "new_page_from_layout" if "like" in item else
                f"split_part {copies.index(index) + 1}/{len(copies)} of original page {ref}" if len(copies) > 1 else "kept_page")
        pages_out.append({"page": index, "file": f"{output.name}/{name}",
                          "layout_from": ref, "kind": kind,
                          "elements": [t["elementId"] for t in texts], "images": images,
                          "absorb": absorbed, **({"merged": merged} if merged and len(merged["sources"]) > 1 else {})})
    manifest["pages"], manifest["totalPages"] = files, total
    manifest.pop("pageNumbers", None)
    (output / "deck.pptd").write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    page_map = {str(p): used.get(p, []) for p in range(1, source_count + 1)}
    all_images = sorted({e.get("src") for p in source_pages for e in _load(p).get("elements") or []
                         if e.get("elementType") == "image" and e.get("src")})
    unused = [src for src in all_images if src not in shown]
    extra = {}
    if restructure:
        extra = {"restructured_pages": restructured, "topic_pages": chapters,
                 "contents_pages": [p["page"] for p in pages_out if p["kind"] == "contents"]}
    return {"project": str(output), "pages": pages_out, "page_map": page_map, "dropped_original_pages": missing,
            "unused_images": unused, **extra,
            "next": SHRINK_NEXT if policy == "shrink" else ("Use read_pptd(path=<project>, page=N) for actual elementIds and ALL exact original lines "
                     "on that target page, including absorbed originals. Batch several page reads/patches. "
                     + ("Kept pages (kept_page) stay as they are; topic pages keep the original style, not its card "
                        "layout. " if restructure else "Each page keeps its original layout. ")
                     + (NEXT_BY_MODE[mode] + " " if mode in NEXT_BY_MODE else
                        "For kept pages with absorb, merge the absorbed content into this page's existing elements with "
                        "patch_pptd (content.text is enough; {elementId: 'new-id', copy_of: 'e7'} clones a card). ")
                     + (RESTRUCTURE_ACCOUNTING if restructure else
                        "Lines you reword inside an element are registered automatically by patch_pptd; when an element now "
                        "carries text from ANOTHER original element, add from: ['p<original page>:<elementId>'] to that patch "
                        "update so the source is recorded exactly. Lines you drop "
                        "or move go into ONE record_changes call (quote it; source_page is the ORIGINAL page number, "
                        "replacement is EXACT visible output text, or action omit with a reason; {source: '*', source_page: n, "
                        "action: omit} covers a merged page's leftover images and short labels). ")
                     + "Dropped originals can be read with "
                     "read_pptd(source_page=N). Do not invent source quotes or write atom-ID mapping scripts. "
                     "For new pages (like), replace all 【待填…】 and use photos not shown "
                     "elsewhere (unused originals are listed in unused_images). New abstract decoration is allowed on "
                     "added pages; prefer editable shapes/icons. Never replace factual source imagery with decoration "
                     "or present invented photos as real. Describe added decoration in review_content.additions. "
                     "If removing a repeated photo, REPLACE "
                     "ITS LAYOUT ROLE: move/resize text panels or add a useful example/steps in the vacated area. "
                     "Do not leave a half-page hole above cards or below the title. New pages should have a content "
                     "area comparable to original body pages, while preserving the original visual language. Then render_pptd.")}


def rebuild_assets(original_import: Path, project: Path, page_files: list[str]) -> list[dict]:
    """Copy original notes into the rebuilt skeleton pages and expose original photos/backgrounds."""
    manifest = _load(original_import / "deck.pptd")
    if len(manifest["pages"]) != len(page_files):
        raise ValueError("Rebuild keeps the original page count")
    if (original_import / "media").exists():
        shutil.copytree(original_import / "media", project / "media", dirs_exist_ok=True)
    summary = []
    for index, (src, dst) in enumerate(zip(manifest["pages"], page_files), 1):
        page = _load(original_import / src)
        target = project / dst
        built = _load(target)
        if page.get("notes"):
            built["notes"] = page["notes"]
            target.write_text(yaml.safe_dump(built, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
        texts, images = _page_summary(page)
        background = page.get("background") if isinstance(page.get("background"), dict) else None
        item = {"page": index, "original_texts": texts, "original_images": images,
                "original_background": background if background and background.get("type") == "image" else None}
        diagram = _diagram(page)
        if diagram:
            item["original_diagram"] = diagram
        summary.append(item)
    return summary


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
        def walk(shapes):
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


def _body_size(stats):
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

    def lines_by_page(path):
        pages = []
        for slide in Presentation(path).slides:
            found = set()
            def walk(shapes):
                for shape in shapes:
                    if str(shape.shape_type).startswith("GROUP"):
                        walk(shape.shapes)
                    elif shape.has_text_frame:
                        found.update(p.text.strip() for p in shape.text_frame.paragraphs if len(p.text.strip()) >= 12)
                    elif getattr(shape, "has_table", False) and shape.has_table:
                        found.update(c.text.strip() for r in shape.table.rows for c in r.cells if len(c.text.strip()) >= 12)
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

    def walk(shapes):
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


def _signature(page):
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


def _background_key(page):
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
