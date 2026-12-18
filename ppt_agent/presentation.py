"""Deterministic PPT primitives. No model calls, routing, or repair policy."""
from __future__ import annotations

import collections
import hashlib
import math
import posixpath
import re
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from .process import run_process
from .storage import atomic_json, digest

REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
DOCREL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"


def inspect_deck(path: Path) -> dict[str, Any]:
    from pptx import Presentation

    deck = Presentation(path)
    issues, slides = [], []
    for index, slide in enumerate(deck.slides, 1):
        objects = []
        def walk(shapes) -> Any:
            for shape in shapes:
                if str(shape.shape_type).startswith("GROUP"):
                    yield from walk(shape.shapes)
                else:
                    yield shape
        for shape in walk(slide.shapes):
            obj = {"id": shape.shape_id, "name": shape.name,
                   "box_inches": [round(v / 914400, 3) for v in (shape.left, shape.top, shape.width, shape.height)]}
            if shape.shape_type == 13 and not shape.name.startswith("PPTD:background"):
                try:
                    obj["image"] = hashlib.sha256(shape.image.blob).hexdigest()[:16]
                except (AttributeError, ValueError, KeyError):
                    pass
            if shape.has_text_frame:
                obj["text"] = shape.text
            if shape.has_table:
                obj["table"] = [[cell.text for cell in row.cells] for row in shape.table.rows]
            if shape.has_chart:
                chart = shape.chart
                obj["chart"] = {"plots": [plot._element.tag.rsplit("}", 1)[-1] for plot in chart.plots],
                                "categories": [category.label for category in chart.plots[0].categories],
                                "series": [{"name": s.name, "values": list(s.values)} for s in chart.series]}
            # Geometry identity survives slide insertion and theme recoloring. Never
            # grant inheritance from bounds alone (an unrelated new object may share them).
            if not obj.get("text") and not shape.has_table and not shape.has_chart:
                try:
                    obj["decoration_key"] = json_key({"shape": int(shape.auto_shape_type),
                        "adjustments": [round(a, 5) for a in shape.adjustments],
                        "rotation": round(shape.rotation, 3), "bounds": obj["box_inches"]})
                except (AttributeError, ValueError):
                    pass
            if shape.left < -9144 or shape.top < -9144 or shape.left + shape.width > deck.slide_width + 9144 or shape.top + shape.height > deck.slide_height + 9144:
                issues.append({"page": index, "shape": shape.shape_id, "code": "out_of_bounds"})
            objects.append(obj)
        slides.append({"page": index, "objects": objects,
                       "notes": slide.notes_slide.notes_text_frame.text if slide.has_notes_slide else ""})
    with zipfile.ZipFile(path) as archive:
        bad = archive.testzip()
    if bad:
        issues.append({"code": "corrupt_zip", "part": bad})
    return {"ok": not issues, "sha256": digest(path), "page_count": len(slides),
            "size_inches": [deck.slide_width / 914400, deck.slide_height / 914400],
            "slides": slides, "issues": issues,
            "limits": "Checks ZIP, basic objects and bounds; cannot prove text fit, visual quality, or fact accuracy."}


_ACCESS_DATE = r"(20\d{2})(?:\s*[.\-/年]\s*(\d{1,2}))?(?:\s*[.\-/月]\s*(\d{1,2}))?"
_ACCESS_PREFIX = re.compile(r"(?:访问|查阅|检索|获取)(?:日期|时间)?\s*(?:为|是|于|在|:|：)?\s*" + _ACCESS_DATE)
_ACCESS_SUFFIX = re.compile(_ACCESS_DATE + r"\s*(?:访问|查阅|检索|获取)(?:日期|时间)?")
_ACCESS_IMPRECISE = re.compile(r"(?:访问|查阅|检索|获取)(?:日期|时间)\s*(?:为|是|于|在|:|：)?\s*本会话")


def _object_texts(obj) -> Any:
    if obj.get("text"):
        yield obj["text"]
    for row in obj.get("table", []):
        yield from row
    chart = obj.get("chart") or {}
    yield from chart.get("categories", [])
    for series in chart.get("series", []):
        if series.get("name"):
            yield series["name"]


def access_date_issues(report, accesses) -> Any:
    """Flag only explicit access-date claims that conflict with actual research dates."""
    allowed = sorted({str(a.get("accessed", "")) for a in accesses if a.get("accessed")})
    if not allowed:
        return []
    issues = []
    for slide in report.get("slides", []):
        for obj in slide.get("objects", []):
            for text in _object_texts(obj):
                found = {}
                for pattern in (_ACCESS_PREFIX, _ACCESS_SUFFIX):
                    for match in pattern.finditer(str(text)):
                        found[(match.start(), match.end())] = match
                for match in found.values():
                    year, month, day = match.group(1), match.group(2), match.group(3)
                    declared = match.group(0)
                    if not month:
                        code, level = "access_date_imprecise", "warning"
                    else:
                        expected = f"{year}-{int(month):02d}" + (f"-{int(day):02d}" if day else "")
                        matched = any(value == expected if day else value.startswith(expected + "-") for value in allowed)
                        if matched:
                            continue
                        code, level = "access_date_mismatch", "error"
                    issues.append({"page": slide["page"], "shape": obj.get("id"), "code": code, "level": level,
                                   "detail": f"'{declared}' conflicts with actual research dates {allowed}; use the real access "
                                             "date (or the source page's own date), not a guessed publication/session date"})
                if not found and _ACCESS_IMPRECISE.search(str(text)):
                    issues.append({"page": slide["page"], "shape": obj.get("id"),
                                   "code": "access_date_imprecise", "level": "warning",
                                   "detail": "Use an actual access date rather than '本会话' so the source can be audited"})
    return issues


def compare_content(original: Path, edited: Path, *, allow_additions=False) -> dict[str, Any]:
    """Conservative per-page preservation check, independent of layout and run splitting.

    Character counts tolerate line wrapping/splitting but do NOT prove semantic equivalence
    or visibility. Tables and charts are also compared structurally; notes stay on their page.
    """
    before, after = inspect_deck(Path(original)), inspect_deck(Path(edited))
    def normalized(value) -> Any:
        return "".join(unicodedata.normalize("NFC", str(value)).split())
    def visible(slide) -> Any:
        texts = []
        for obj in slide["objects"]:
            texts.append(obj.get("text", ""))
            for row in obj.get("table", []):
                texts.extend(row)
        return collections.Counter(normalized("".join(texts)))
    issues = []
    if before["page_count"] != after["page_count"]:
        issues.append({"code": "page_count", "before": before["page_count"], "after": after["page_count"]})
    for a, b in zip(before["slides"], after["slides"]):
        lost, added = visible(a) - visible(b), visible(b) - visible(a)
        if lost or (added and not allow_additions):
            issue = {"page": a["page"], "code": "visible_text_changed",
                     "missing_characters": dict(lost), "added_characters": dict(added)}
            if lost:
                # Name the original lines that are no longer on the page; a bag of characters made the model
                # re-read whole pages to guess what was dropped (opt23d e12: ~15 requests).
                shown = "".join(normalized(o.get("text", "")) + "".join(normalized(c) for row in o.get("table", [])
                                for c in row) for o in b["objects"])
                missing = [line.strip() for o in a["objects"] for line in
                           [*o.get("text", "").splitlines(), *(c for row in o.get("table", []) for c in row)]
                           if len(normalized(line)) >= 2 and normalized(line) not in shown
                           # only lines whose characters are really gone (a title split over two boxes is not)
                           and sum((collections.Counter(normalized(line)) & lost).values())
                               >= max(2, 0.25 * len(normalized(line)))]
                issue["missing_lines"] = list(dict.fromkeys(missing))[:12]
                issue["hint"] = ("Copy these original lines onto this page verbatim (a header/kicker may be added, the "
                                 "wording may not change); lines merged into another sentence still count as missing.")
            issues.append(issue)
        if normalized(a["notes"]) != normalized(b["notes"]):
            issues.append({"page": a["page"], "code": "notes_changed"})
        for key in ("table", "chart"):
            old = collections.Counter(json_key(o[key]) for o in a["objects"] if key in o)
            new = collections.Counter(json_key(o[key]) for o in b["objects"] if key in o)
            if old - new or (new - old and not allow_additions):
                issues.append({"page": a["page"], "code": f"{key}_changed"})
    return {"ok": not issues, "original_sha256": before["sha256"], "edited_sha256": after["sha256"],
            "issues": issues, "allow_additions": allow_additions,
            "limits": "Per-page character counts, exact original table/chart data and normalized notes; rebuild may add representations without losing originals. Does not prove reading order, semantics or rendered visibility."}


def json_key(value) -> Any:
    import json
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def render_deck(path: Path, output: Path, timeout=120, *, check_text_frames=False, keep_pdf=False) -> Any:
    from PIL import Image, ImageDraw

    start = time.monotonic()
    sha = digest(path)
    count = inspect_deck(path)["page_count"]
    if not count:
        raise ValueError("Cannot render a presentation with no slides")
    output.mkdir(parents=True, exist_ok=True)
    # Immutable version directory prevents stale aliases and review/image mismatches.
    version = output / sha
    version.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ppt-render-") as temporary:
        temporary = Path(temporary)
        result = run_process(["libreoffice", f"-env:UserInstallation={(temporary / 'profile').as_uri()}",
                              "--headless", "--convert-to", "pdf", "--outdir", str(temporary), str(path)],
                             path.parent, timeout,
                             environment={"XDG_CACHE_HOME": str(temporary / "cache"),
                                          "XDG_CONFIG_HOME": str(temporary / "config"),
                                          "GSETTINGS_BACKEND": "memory"})
        pdf = temporary / (path.stem + ".pdf")
        if not result["ok"] or not pdf.is_file():
            raise RuntimeError(f"LibreOffice conversion failed: {result}")
        remaining = timeout - (time.monotonic() - start)
        if remaining <= 0:
            raise TimeoutError("Render time budget exhausted")
        try:
            from .render_checks import text_container_issues
            text_layout = text_container_issues(path, pdf, frame_ownership=check_text_frames)
        except Exception as exc:  # noqa: BLE001 - the check must never break rendering
            text_layout = [{"code": "text_layout_check_unavailable", "error": f"{type(exc).__name__}: {exc}"[:200]}]
        if check_text_frames:
            try:
                from .render_checks import text_frame_issues
                text_layout.extend(text_frame_issues(path, pdf))
            except Exception as exc:  # noqa: BLE001
                text_layout.append({"code": "text_frame_check_unavailable", "error": f"{type(exc).__name__}: {exc}"[:200]})
        result = run_process(["pdftoppm", "-png", "-scale-to", "1600", str(pdf), str(temporary / "page")],
                             path.parent, remaining)
        if not result["ok"]:
            raise RuntimeError(f"PDF rasterization failed: {result}")
        if keep_pdf:                       # edit chain: the shrink text fit measures frames on the real PDF
            (version / "render.pdf").write_bytes(pdf.read_bytes())
        images = sorted(temporary.glob("page-*.png"), key=lambda p: int(p.stem.split("-")[-1]))
        if len(images) != count:
            raise ValueError(f"Expected {count} rendered pages, got {len(images)}")
        pages = []
        for page, source in enumerate(images, 1):
            target = version / f"page-{page:04d}.png"
            target.write_bytes(source.read_bytes())
            pages.append({"page": page, "path": str(target), "sha256": digest(target)})
    columns = min(3, count)
    thumb_w, thumb_h = 480, 300
    overview = Image.new("RGB", (columns * thumb_w, math.ceil(count / columns) * thumb_h), "#ededed")
    draw = ImageDraw.Draw(overview)
    for item in pages:
        with Image.open(item["path"]) as image:
            image.thumbnail((thumb_w - 16, thumb_h - 32))
            x, y = ((item["page"] - 1) % columns) * thumb_w, ((item["page"] - 1) // columns) * thumb_h
            overview.paste(image, (x + 8, y + 24))
            draw.text((x + 8, y + 4), f"P{item['page']}", fill="black")
    overview_path = version / "overview.png"
    overview.save(overview_path)
    if digest(path) != sha:
        raise ValueError("PPTX changed during rendering; discard this render and retry")
    manifest = {"pptx": str(path), "sha256": sha, "pages": pages, "overview": str(overview_path),
                "text_layout_issues": text_layout}
    if check_text_frames:
        manifest["text_frames_checked"] = True
    if keep_pdf:
        manifest["pdf"] = str(version / "render.pdf")
    atomic_json(version / "manifest.json", manifest)
    return manifest


def _ordered_slides(archive) -> list[Any]:
    document = ET.fromstring(archive.read("ppt/presentation.xml"))
    rels = ET.fromstring(archive.read("ppt/_rels/presentation.xml.rels"))
    mapping = {r.attrib["Id"]: (r.attrib["Target"].lstrip("/") if r.attrib["Target"].startswith("/")
                                else posixpath.normpath(posixpath.join("ppt", r.attrib["Target"]))) for r in rels}
    return [mapping[s.attrib[DOCREL + "id"]] for s in document.find(P + "sldIdLst")]


def _closure(archive, root) -> Any:
    seen, queue = {}, [root]
    names = set(archive.namelist())
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        data = archive.read(name)
        seen[name] = hashlib.sha256(data).hexdigest()
        relpath = posixpath.join(posixpath.dirname(name), "_rels", posixpath.basename(name) + ".rels")
        if relpath in names:
            relbytes = archive.read(relpath)
            seen[relpath] = hashlib.sha256(relbytes).hexdigest()
            for rel in ET.fromstring(relbytes):
                if rel.attrib.get("TargetMode") != "External":
                    target = rel.attrib["Target"]
                    target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                    queue.append(target)
    return seen


def compare_untouched(original: Path, edited: Path, edit_pages: list[int]) -> Any:
    with zipfile.ZipFile(original) as before, zipfile.ZipFile(edited) as after:
        old, new = _ordered_slides(before), _ordered_slides(after)
        if len(old) != len(new):
            return {"ok": False, "error": "Page count changed", "before": len(old), "after": len(new)}
        old_size = ET.fromstring(before.read("ppt/presentation.xml")).find(P + "sldSz").attrib
        new_size = ET.fromstring(after.read("ppt/presentation.xml")).find(P + "sldSz").attrib
        changed = [i for i, (a, b) in enumerate(zip(old, new), 1)
                   if i not in edit_pages and _closure(before, a) != _closure(after, b)]
    return {"ok": not changed and old_size == new_size, "changed_untouched_pages": changed,
            "slide_size_unchanged": old_size == new_size,
            "method": "Exact per-slide OOXML dependency closure (including shared media/theme/layout)"}


def layout_audit(path: Path) -> dict[str, Any]:
    """Layout consistency signals for restyle edits: tilted text/tables, title position/size spread, colors.

    Numbers for the model to act on, not a pass/fail judgment; intentional decoration may stay tilted."""
    import re as _re

    from pptx import Presentation
    deck = Presentation(path)
    tilted, titles, sizes, colors = 0, set(), set(), set()
    for slide in deck.slides:
        best = None
        for shape in slide.shapes:
            text = shape.text_frame.text.strip() if shape.has_text_frame else ""
            if (text or shape.has_table) and abs(float(getattr(shape, "rotation", 0) or 0)) % 360 > 0.5:
                tilted += 1
            if text and shape.top is not None:
                size = max((r.font.size.pt for p in shape.text_frame.paragraphs for r in p.runs if r.font.size), default=0)
                if size and (best is None or size > best[0]):
                    best = (size, round(shape.left / 12700 / 10) * 10, round(shape.top / 12700 / 10) * 10)
        if best:
            sizes.add(round(best[0])); titles.add(best[1:])
        colors.update(_re.findall(r'srgbClr val="([0-9A-Fa-f]{6})"', slide._element.xml))
    return {"tilted_text_or_table_elements": tilted, "distinct_title_positions": len(titles),
            "distinct_title_sizes": len(sizes), "distinct_colors": len(colors),
            "reading": "For 统一版式/美化 aim for 0 tilted text/tables, 1-2 title positions and sizes "
                       "(cover/divider may differ) and a small palette; recolor-only tasks may keep geometry."}
