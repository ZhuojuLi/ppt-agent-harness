"""Edit-chain operations that keep the user's original deck as the material.

- assemble_pages: shrink/expand by composing a new PPTD project out of the imported original page
  files (each target page starts as a copy of an original page, so its layout, colors, big numbers,
  icons and photos survive). Replaces "regenerate every page from a script" (v1.3 e14).
- rebuild_assets: for restyle with approach=rebuild, bring original notes, photos and backgrounds into a
  freshly initialised skeleton so content is kept while the visual system is replaced (e12-type decks).
- density_issues: guard against stuffing pages (tiny fonts, merged walls of text) and report sparse pages.
"""
from __future__ import annotations

import re
import shutil
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

from .edit_metrics import (
    _background_key,
    _body_size,
    _diagram,
    _norm_table_text,
    _signature,
    _small_runs,
    _table_font_issues,
    density_issues,
    diagram_issues,
    diagram_signature,
    layout_provenance_issues,
    page_capacity,
    split_duplicates,
    text_stats,
    volume_plan,
)

PAGE_NUMBER = re.compile(r"^\s*(\d{1,3})\s*/\s*(\d{1,3})\s*$")


def replace_rich_text(paragraphs: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """Keep formatting on unchanged spans; inserted/replaced text inherits the nearby run."""
    old: list[str] = []
    styles: list[tuple[dict[str, Any], dict[str, Any]]] = []
    fallback: tuple[dict[str, Any], dict[str, Any]] = ({k: v for k, v in paragraphs[0].items() if k != "runs"}, {})
    for n, paragraph in enumerate(paragraphs):
        para = {k: v for k, v in paragraph.items() if k != "runs"}
        if n:
            old.append("\n")
            styles.append((para, {}))
        for run in paragraph.get("runs", []):
            value = "\n" if run.get("break") else str(run.get("text", ""))
            style = {k: v for k, v in run.items() if k not in ("text", "break")}
            if value and not run.get("break"):
                fallback = (para, style)
            old.extend(value)
            styles.extend([(para, style)] * len(value))
    assigned: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for op, a, b, c, d in SequenceMatcher(None, "".join(old), text, autojunk=False).get_opcodes():
        if op == "equal":
            assigned.extend(styles[a:b])
        elif op in ("replace", "insert"):
            nearby = styles[min(a, len(styles) - 1)] if styles else fallback
            assigned.extend([nearby] * (d - c))
    result: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    para = assigned[0][0] if assigned else fallback[0]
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
    def ignore_aliases(self, data: Any) -> bool:  # no &id/*id anchors in page files the model reads
        return True


class _FlowList(list):  # type: ignore[type-arg]
    """Draft block list: every block on one line ({...}), whatever the dumper."""


def _flow_blocks(data: Any) -> Any:
    """Page dict with draft blocks marked for one-line output (they are plain dicts after a YAML round trip)."""
    draft = data.get("draft") if isinstance(data, dict) else None
    if isinstance(draft, dict):
        for source in draft.get("sources") or []:
            if isinstance(source, dict) and isinstance(source.get("blocks"), list):
                source["blocks"] = _FlowList(source["blocks"])
    return data


def _represent_flow_list(dumper: yaml.SafeDumper, data: list[Any]) -> Any:
    return dumper.represent_sequence(
        "tag:yaml.org,2002:seq",
        [_FlowDict(item) if isinstance(item, dict) else item for item in data],
    )


class _FlowDict(dict):  # type: ignore[type-arg]
    pass


def _represent_flow_dict(dumper: yaml.SafeDumper, data: dict[str, Any]) -> Any:
    return dumper.represent_mapping("tag:yaml.org,2002:map", data.items(), flow_style=True)


_PlainDumper.add_representer(_FlowList, _represent_flow_list)
_PlainDumper.add_representer(_FlowDict, _represent_flow_dict)


def _dump_plain(data: Any) -> str:
    """Page YAML for files the model reads: no &id/*id anchors; draft blocks one per line."""
    return yaml.dump(_flow_blocks(data), Dumper=_PlainDumper, allow_unicode=True, sort_keys=False, width=100000)


def _load(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _texts(element: dict[str, Any]) -> str:
    content = element.get("content") if isinstance(element.get("content"), dict) else {}
    return str(content.get("text", "") or "")


def _set_text(element: dict[str, Any], text: str) -> None:
    content = element.setdefault("content", {})
    content["text"] = text
    for paragraph in content.get("paragraphs") or []:  # imported rich text renders from paragraphs
        runs = [r for r in paragraph.get("runs", []) if not r.get("break")]
        if runs:
            runs[0]["text"] = text
            for extra in runs[1:]:
                extra["text"] = ""
            break
    if content.get("paragraphs"):
        first = content["paragraphs"][0]
        content["paragraphs"] = [first]


def _renumber(page: dict[str, Any], index: int, total: int, source_page: int | None = None) -> None:
    for element in page.get("elements") or []:
        if element.get("elementType") not in ("text", "shape"):
            continue
        text = _texts(element)
        current = PAGE_NUMBER.match(text)
        if current:
            width = len(current.group(1))
            _set_text(element, f"{index:0{width}d} / {total:0{width}d}")
        elif source_page and re.fullmatch(r"\s*\d{1,3}\s*", text) and int(text) == source_page:
            _set_text(element, f"{index:0{len(text.strip())}d}")


def _page_summary(page: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    texts = [
        {"elementId": e["elementId"], "text": _texts(e)[:400]}
        for e in page.get("elements") or []
        if _texts(e).strip()
    ]
    images = [
        {"elementId": e["elementId"], "src": e.get("src"), "bounds": e.get("bounds"), "crop": e.get("crop")}
        for e in page.get("elements") or []
        if e.get("elementType") == "image"
    ]
    return texts, images


# 11-07: the same model merged two original pages cleanly when given only the pages and one sentence
# (reports/opt52/free-merge); our merge/condense recipes, line accounting and layout gates had steered it into
# small text and 54-request runs. Shrink now gets this, references/shrink.md, and visible-defect checks only.
SHRINK_NEXT = (
    "Group the pages (related neighbours together, the cover alone) and assemble_pages with "
    "{base: n, absorb: [m]}. A merged page file holds the header/footer, a title placeholder and, under "
    "`draft`, its original pages' content. Write each merged page so it is readable, good-looking and "
    "consistent (one size per text role, body and tables at least 12pt): dense originals need real "
    "cutting and a clear theme, sparse ones need a good layout. What to keep and how to lay it out is "
    "yours; no new facts or figures. Then render_pptd, fix what you see, deliver."
)

NEXT_BY_MODE = {
    "restructure": (
        "TOPIC MODE (full pages): each topic page (kind topic_page) carries one section of an original page "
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
        "chapter tag ('01 · 市场与用户') and page number on each topic page help navigation."
    ),
    "enrich": (
        "ENRICH MODE (airy pages): for new pages (like), replace all 【待填…】 with substantive new material that "
        "deepens an existing point (explanation, example, steps, diagram). Do not repeat an existing chapter or "
        "restate any number/assumption differently from the deck."
    ),
}

RESTRUCTURE_ACCOUNTING = (
    "Topic pages are checked by facts, not by line: rewording needs no record_changes; every "
    "figure of the original must stay visible (number_lost blocks). If the original contradicts "
    "itself (two prices for one thing), keep one value and record_changes the other line "
    "(action omit, reason). "
)


def _validate_assembly_plan(
    plan: list[dict[str, Any]],
    source_data: list[dict[str, Any]],
    source_count: int,
    policy: str,
    restructure: bool,
) -> tuple[dict[int, list[int]], list[int]]:
    used: dict[int, list[int]] = {}
    sections_of: dict[int, set[int]] = {}
    for index, item in enumerate(plan, 1):
        keys = set(item) - {"base", "absorb", "like", "note", "part", "contents"}
        kinds = sum(k in item for k in ("base", "like", "contents"))
        if keys or kinds != 1:
            raise ValueError(
                f"plan item {index} needs exactly one of base, like or contents (optional absorb/note"
                + ("/part" if restructure else "")
                + ")"
            )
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
        refs = [item.get("base") or item.get("like"), *list(item.get("absorb", []))]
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
                raise ValueError(
                    f"Original page {n} has sections 1..{count}; sections {lost} are on no page. "
                    "Give each section a page or combine it with another: part: [k, m]"
                )
    missing = [p for p in range(1, source_count + 1) if p not in used]
    if policy == "expand" and missing:
        raise ValueError(f"Expansion keeps every original page: original pages {missing} are not used as base or absorb")
    return used, missing


def _apply_restructure_slice(
    page: dict[str, Any],
    item: dict[str, Any],
    index: int,
    ref: int,
    plan: list[dict[str, Any]],
    logo_shown: set[tuple[int, Any]],
    chapters: list[dict[str, Any]],
) -> str:
    from .expand_plan import page_blocks

    info = page_blocks(page)
    keep = set(info["chrome"])
    parts = (item["part"] if isinstance(item.get("part"), list) else [item["part"]]) if "part" in item else []
    for k in parts:
        keep.update(info["blocks"][k - 1]["ids"])
    for element in page.get("elements") or []:
        if element.get("elementId") in info["chrome"] and element.get("elementType") == "image":
            if (ref, element.get("src")) in logo_shown or "contents" in item:
                keep.discard(element["elementId"])  # one copy of a corner logo per original page
            else:
                logo_shown.add((ref, element.get("src")))
    page["elements"] = [e for e in page.get("elements") or [] if e.get("elementId") in keep]
    if "contents" in item:
        page.pop("notes", None)
        title = info["title"]
        for element in page["elements"]:
            text = _texts(element)
            if text.strip() and not PAGE_NUMBER.match(text):
                _set_text(
                    element,
                    "目录" if text.strip() == title else f"【待填：目录页文字，原位置为“{text[:16]}”，可删除】",
                )
        page["contents_page"] = True
        return "contents"
    headings = [info["blocks"][k - 1]["heading"] for k in parts]
    page["topic_of"] = {"page": ref, "parts": parts, "sections": headings}
    chapters.append({"page": index, "from_original_page": ref, "sections": headings})
    same = [n for n, other in enumerate(plan, 1) if other.get("base") == ref and other.get("part") == item["part"]]
    return "topic_page" + (f" share {same.index(index) + 1}/{len(same)}" if len(same) > 1 else "")


def _assembly_next_hint(policy: str, mode: str | None, restructure: bool) -> str:
    if policy == "shrink":
        return SHRINK_NEXT
    return (
        "Use read_pptd(path=<project>, page=N) for actual elementIds and ALL exact original lines "
        "on that target page, including absorbed originals. Batch several page reads/patches. "
        + (
            "Kept pages (kept_page) stay as they are; topic pages keep the original style, not its card layout. "
            if restructure
            else "Each page keeps its original layout. "
        )
        + (
            NEXT_BY_MODE[mode] + " "
            if mode in NEXT_BY_MODE
            else "For kept pages with absorb, merge the absorbed content into this page's existing elements with "
            "patch_pptd (content.text is enough; {elementId: 'new-id', copy_of: 'e7'} clones a card). "
        )
        + (
            RESTRUCTURE_ACCOUNTING
            if restructure
            else "Lines you reword inside an element are registered automatically by patch_pptd; when an element now "
            "carries text from ANOTHER original element, add from: ['p<original page>:<elementId>'] to that patch "
            "update so the source is recorded exactly. Lines you drop "
            "or move go into ONE record_changes call (quote it; source_page is the ORIGINAL page number, "
            "replacement is EXACT visible output text, or action omit with a reason; {source: '*', source_page: n, "
            "action: omit} covers a merged page's leftover images and short labels). "
        )
        + "Dropped originals can be read with "
        "read_pptd(source_page=N). Do not invent source quotes or write atom-ID mapping scripts. "
        "For new pages (like), replace all 【待填…】 and use photos not shown "
        "elsewhere (unused originals are listed in unused_images). New abstract decoration is allowed on "
        "added pages; prefer editable shapes/icons. Never replace factual source imagery with decoration "
        "or present invented photos as real. Describe added decoration in review_content.additions. "
        "If removing a repeated photo, REPLACE "
        "ITS LAYOUT ROLE: move/resize text panels or add a useful example/steps in the vacated area. "
        "Do not leave a half-page hole above cards or below the title. New pages should have a content "
        "area comparable to original body pages, while preserving the original visual language. Then render_pptd."
    )


def _assemble_single_page(
    index: int,
    item: dict[str, Any],
    plan: list[dict[str, Any]],
    source_pages: list[Path],
    source_data: list[dict[str, Any]],
    manifest: dict[str, Any],
    output: Path,
    policy: str,
    total: int,
    first_body: int,
    shown: set[Any],
    logo_shown: set[tuple[int, Any]],
    restructured: list[int],
    chapters: list[dict[str, Any]],
) -> tuple[str, dict[str, Any]]:
    ref = item.get("base") or item.get("like") or first_body
    page = _load(source_pages[ref - 1])
    page["layoutFrom"] = ref
    topic_kind = None
    if "contents" in item or "part" in item:
        topic_kind = _apply_restructure_slice(page, item, index, ref, plan, logo_shown, chapters)
        restructured.append(index)
    if "base" in item:
        for element in page.get("elements") or []:
            if isinstance(element, dict) and _texts(element).strip():
                element["sourceRefs"] = [f"p{ref}:{element['elementId']}"]
    merged = None
    if policy == "shrink" and "base" in item and item.get("absorb"):
        from .shrink_compose import compose_merged_page

        composed = compose_merged_page(
            page,
            [(m, source_data[m - 1]) for m in item["absorb"]],
            ref,
            tuple(manifest.get("size") or (960.0, 540.0)),
        )
        page, merged = composed["page"], composed["summary"]
    if "like" in item:
        page["new_page_from_layout"] = ref
        page.pop("notes", None)
        for element in page.get("elements") or []:
            if element.get("elementType") == "image" and element.get("src") in shown:
                element["placeholder_image"] = True
            text = _texts(element)
            if text.strip() and not PAGE_NUMBER.match(text) and not (
                re.fullmatch(r"\s*\d{1,3}\s*", text) and int(text) == ref
            ):
                _set_text(element, f"【待填：新内容，原位置文字为“{text[:24]}”】")
    _renumber(page, index, total, ref)
    name = f"pages/{index:02d}.page"
    (output / name).write_text(_dump_plain(page), encoding="utf-8")
    texts, images = _page_summary(page)
    copies = [n for n, other in enumerate(plan, 1) if other.get("base") == ref] if "base" in item else []
    kind = (
        topic_kind
        if topic_kind
        else "merged_page"
        if merged and len(merged["sources"]) > 1
        else "new_page_from_layout"
        if "like" in item
        else f"split_part {copies.index(index) + 1}/{len(copies)} of original page {ref}"
        if len(copies) > 1
        else "kept_page"
    )
    return name, {
        "page": index,
        "file": f"{output.name}/{name}",
        "layout_from": ref,
        "kind": kind,
        "elements": [t["elementId"] for t in texts],
        "images": images,
        "absorb": [{"original_page": other} for other in item.get("absorb", [])],
        **({"merged": merged} if merged and len(merged["sources"]) > 1 else {}),
    }


def assemble_pages(
    source: Path,
    output: Path,
    plan: list[dict[str, Any]],
    policy: str,
    source_count: int,
    mode: str | None = None,
) -> dict[str, Any]:
    """Build `output` from imported original pages."""
    manifest = _load(source / "deck.pptd")
    source_pages = [source / p for p in manifest["pages"]]
    if len(source_pages) != source_count:
        raise ValueError(
            f"{source} has {len(source_pages)} pages but the original has {source_count}; "
            "assemble from the untouched import_pptx output"
        )
    if output.exists() and any(output.iterdir()):
        raise ValueError("assemble_pages output must be a new or empty directory")
    restructure = mode == "restructure"
    source_data = [_load(p) for p in source_pages]
    used, missing = _validate_assembly_plan(plan, source_data, source_count, policy, restructure)
    (output / "pages").mkdir(parents=True)
    if (source / "media").exists():
        shutil.copytree(source / "media", output / "media")
    total, files, pages_out = len(plan), [], []
    shown = {
        e.get("src")
        for item in plan
        if "base" in item
        for e in _load(source_pages[item["base"] - 1]).get("elements") or []
        if e.get("elementType") == "image"
    }
    first_body = next((item["base"] for item in plan if item.get("base", 1) != 1 and "base" in item), 1)
    logo_shown: set[tuple[int, Any]] = set()
    restructured: list[int] = []
    chapters: list[dict[str, Any]] = []
    for index, item in enumerate(plan, 1):
        name, page_info = _assemble_single_page(
            index, item, plan, source_pages, source_data, manifest, output,
            policy, total, first_body, shown, logo_shown, restructured, chapters,
        )
        files.append(name)
        pages_out.append(page_info)
    manifest["pages"], manifest["totalPages"] = files, total
    manifest.pop("pageNumbers", None)
    (output / "deck.pptd").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False, width=1000),
        encoding="utf-8",
    )
    page_map = {str(p): used.get(p, []) for p in range(1, source_count + 1)}
    all_images = sorted(
        {
            e.get("src")
            for p in source_pages
            for e in _load(p).get("elements") or []
            if e.get("elementType") == "image" and e.get("src")
        }
    )
    extra = (
        {
            "restructured_pages": restructured,
            "topic_pages": chapters,
            "contents_pages": [p["page"] for p in pages_out if p["kind"] == "contents"],
        }
        if restructure
        else {}
    )
    return {
        "project": str(output),
        "pages": pages_out,
        "page_map": page_map,
        "dropped_original_pages": missing,
        "unused_images": [src for src in all_images if src not in shown],
        **extra,
        "next": _assembly_next_hint(policy, mode, restructure),
    }


def rebuild_assets(original_import: Path, project: Path, page_files: list[str]) -> list[dict[str, Any]]:
    """Copy original notes into the rebuilt skeleton pages and expose original photos/backgrounds."""
    manifest = _load(original_import / "deck.pptd")
    if len(manifest["pages"]) != len(page_files):
        raise ValueError("Rebuild keeps the original page count")
    if (original_import / "media").exists():
        shutil.copytree(original_import / "media", project / "media", dirs_exist_ok=True)
    summary: list[dict[str, Any]] = []
    for index, (src, dst) in enumerate(zip(manifest["pages"], page_files), 1):
        page = _load(original_import / src)
        target = project / dst
        built = _load(target)
        if page.get("notes"):
            built["notes"] = page["notes"]
            target.write_text(
                yaml.safe_dump(built, allow_unicode=True, sort_keys=False, width=1000),
                encoding="utf-8",
            )
        texts, images = _page_summary(page)
        background = page.get("background") if isinstance(page.get("background"), dict) else None
        item: dict[str, Any] = {
            "page": index,
            "original_texts": texts,
            "original_images": images,
            "original_background": background if background and background.get("type") == "image" else None,
        }
        diagram = _diagram(page)
        if diagram:
            item["original_diagram"] = diagram
        summary.append(item)
    return summary


__all__ = [
    "NEXT_BY_MODE",
    "PAGE_NUMBER",
    "RESTRUCTURE_ACCOUNTING",
    "SHRINK_NEXT",
    "_background_key",
    "_body_size",
    "_diagram",
    "_dump_plain",
    "_norm_table_text",
    "_signature",
    "_small_runs",
    "_table_font_issues",
    "assemble_pages",
    "density_issues",
    "diagram_issues",
    "diagram_signature",
    "layout_provenance_issues",
    "page_capacity",
    "rebuild_assets",
    "replace_rich_text",
    "split_duplicates",
    "text_stats",
    "volume_plan",
]
