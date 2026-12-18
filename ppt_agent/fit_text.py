"""Shrink, final polish: grow body text that leaves its frame half empty (user request 11-09).

Models size frames and fonts before they can see the page, and the checks only refuse text that is too BIG
(overflow, collision), so merged pages drift to small type in half-empty cards (opt54b cafe12 p2: six cards
filled to ~50% at 10-11pt vs target ~75% at 13pt). The overview thumbnail the model reviews is too small to notice.

After a render that passes every check, the tool measures on the real PDF how much of each text frame's height
its lines use and enlarges the fonts of frames under FILL_LOW toward FILL_TARGET. Frames of one family (same page,
same font size, same box size: a row of cards) get one size. The next render verifies; a family whose text now
leaves its frame steps back 1pt, then is restored. Pages the model left as in the original are not touched.
"""
from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any

import yaml

FILL_LOW = 0.60          # under this share of the frame height a frame counts as half empty
FILL_TARGET = 0.80
MAX_BODY_PT = 16.0       # body text never grows past this ...
MAX_ANY_PT = 22.0        # ... and no run (labels, figures inside the frame) past this
MAX_FACTOR = 1.45
MIN_GAIN = 1.08          # smaller changes are not worth a rewrite
MIN_HEIGHT = 36.0        # pt; single-line labels are not cards


def _runs(content: dict) -> Any:
    if isinstance(content.get("fontSize"), (int, float)):
        yield content
    for paragraph in content.get("paragraphs") or []:
        for run in paragraph.get("runs") or [] if isinstance(paragraph, dict) else []:
            if isinstance(run, dict) and isinstance(run.get("fontSize"), (int, float)):
                yield run


def _sizes(content: dict) -> list[float]:
    return [float(r["fontSize"]) for r in _runs(content)]


def _scale(content: dict, factor: float, step: float = 0.0) -> None:
    for run in _runs(content):
        run["fontSize"] = max(1.0, round((run["fontSize"] * factor - step) * 2) / 2)


def _texts(page: dict) -> list[dict]:
    return [e for e in page.get("elements") or [] if isinstance(e, dict) and e.get("elementType") in ("text", "shape")
            and isinstance(e.get("content"), dict) and str(e["content"].get("text", "")).strip()
            and isinstance(e.get("bounds"), list) and len(e["bounds"]) == 4]


def _signature(page: dict) -> frozenset:
    return frozenset((str(e["content"].get("text", "")).strip(), tuple(_sizes(e["content"]))) for e in _texts(page))


def measure(pages: list[dict], lines: list[list[dict]]) -> dict:
    """{(page_no, elementId): {fill, over_b, over_r, lines, pt, top, bounds}} from rendered PDF line boxes."""
    result = {}
    for n, page in enumerate(pages, 1):
        texts = _texts(page)
        owned = {e["elementId"]: [] for e in texts}
        for line in lines[n - 1] if n <= len(lines) else []:
            cx, cy = (line["box"][0] + line["box"][2]) / 2, (line["box"][1] + line["box"][3]) / 2
            inside = [e for e in texts if e["bounds"][0] - 2 <= cx <= e["bounds"][0] + e["bounds"][2] + 2
                      and e["bounds"][1] - 2 <= cy <= e["bounds"][1] + e["bounds"][3] + 2]
            if inside:
                owned[min(inside, key=lambda e: e["bounds"][2] * e["bounds"][3])["elementId"]].append(line["box"])
        for e in texts:
            boxes, sizes = owned[e["elementId"]], _sizes(e["content"])
            if not boxes or not sizes:
                continue
            x, y, w, h = (float(v) for v in e["bounds"])
            bottom = max(b[3] for b in boxes)
            result[(n, e["elementId"])] = {"fill": (bottom - y) / h if h else 1.0, "over_b": bottom - (y + h),
                                           "over_r": max(b[2] for b in boxes) - (x + w), "lines": len(boxes),
                                           "pt": min(sizes), "top": max(sizes), "bounds": (x, y, w, h)}
    return result


def _body_frames(measured: dict, page_no: int) -> dict:
    """Body-role text frames of one page: paragraphs (a frame of real height) at body size, not overflowing."""
    return {k: m for k, m in measured.items() if k[0] == page_no and m["pt"] <= MAX_BODY_PT
            and m["bounds"][3] >= MIN_HEIGHT and m["over_b"] <= 0}


def plan_growth(pages: list[dict], lines: list[list[dict]], original_pages: list[dict]) -> dict:
    """{(page_no, elementId): factor}. One body size per page (user 11-10: a merged page must not keep some
    blocks large and others small). Each body frame can grow to the size that fills it to FILL_TARGET (a full
    frame: its own size); the page target is the smallest of those, and only frames below it are lifted to it.
    So growth never makes body sizes on a page more uneven, and half-empty cards still fill when all can."""
    untouched = {_signature(p) for p in original_pages}
    measured = measure(pages, lines)
    plan = {}
    for n in range(2, len(pages) + 1):
        if _signature(pages[n - 1]) in untouched:
            continue
        body = _body_frames(measured, n)
        if not body or not any(m["fill"] < FILL_LOW for m in body.values()):
            continue
        reach = {}
        for key, m in body.items():
            factor = 1.0 if m["fill"] >= FILL_LOW else min(
                MAX_FACTOR, math.sqrt(FILL_TARGET / max(m["fill"], 0.2)), MAX_ANY_PT / m["top"])
            reach[key] = min(MAX_BODY_PT, m["pt"] * factor)
        target = math.floor(min(reach.values()) * 2) / 2
        for key, m in body.items():
            if target >= m["pt"] * MIN_GAIN:
                plan[key] = target / m["pt"]
    return plan


def family_of(key, plan_keys, measured_before) -> list[Any]:
    """Frames that step back together when one overflows: all lifted frames of the same page (one body size)."""
    return [k for k in plan_keys if k[0] == key[0]]


def type_notes(pages: list[dict], original_pages: list[dict], readable: float = 12.0) -> list[dict]:
    """Facts about type on merged pages, for the model to judge (advisory, 11-10): characters below the readable
    body size, and body text at more than one size on one page. No prescription of how to fix it."""
    untouched = {_signature(p) for p in original_pages}
    notes = []
    for n, page in enumerate(pages, 1):
        if n == 1 or _signature(page) in untouched:
            continue
        sizes = {}
        small = 0
        for e in page.get("elements") or []:
            if not isinstance(e, dict):
                continue
            if e.get("elementType") == "table":
                if e.get("fit") == "auto":
                    continue                       # fitted tables are measured by the renderer
                cells = [c for row in e.get("rows") or [] for c in row if isinstance(c, dict)]
                for c in cells:
                    size = c.get("fontSize")
                    if isinstance(size, (int, float)) and size < readable:
                        small += len(str(c.get("text", "")))
                continue
            content = e.get("content") if isinstance(e.get("content"), dict) else None
            if not content or e.get("elementType") not in ("text", "shape"):
                continue
            text = str(content.get("text", "")).strip()
            run_sizes = _sizes(content)
            if not text or not run_sizes:
                continue
            size = min(run_sizes)
            if size < readable:
                small += len(text)
            if len(text) >= 24 and size <= MAX_BODY_PT:          # body paragraphs, not labels or figures
                sizes.setdefault(size, 0)
                sizes[size] += len(text)
        note = {}
        if small >= 20:
            note["characters_below_readable"] = small
        body = sorted(s for s, chars in sizes.items() if chars >= 20)
        if len(body) > 1 and body[-1] - body[0] >= 2:
            note["body_sizes_pt"] = body
        if note:
            notes.append({"page": n, **note})
    return notes


def apply(page_files: list[Path], updates: dict) -> dict:
    """updates {(page_no, elementId): callable(content)}; rewrites the touched page files. Returns old contents."""
    previous = {}
    for n, path in enumerate(page_files, 1):
        keys = {eid: fn for (p, eid), fn in updates.items() if p == n}
        if not keys:
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for e in data.get("elements") or []:
            if isinstance(e, dict) and e.get("elementId") in keys:
                previous[(n, e["elementId"])] = yaml.safe_load(yaml.safe_dump(e["content"], allow_unicode=True))
                keys[e["elementId"]](e["content"])
        path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
    return previous


def backoff(page_files: list[Path], previous: dict, keys, step: float = 1.0) -> list:
    """Step back enlarged page families without shrinking any run below its original size.

    If one frame would cross that floor, restore its whole page family instead.
    Clamping individual frames would introduce a new mix of sizes on that page.
    Return restored keys so the caller no longer treats them as enlargements.
    """
    wanted = set(keys)
    proposed, restore_pages = {}, set()
    for number, path in enumerate(page_files, 1):
        if not any(page == number for page, _ in wanted):
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for element in data.get("elements") or []:
            key = (number, element.get("elementId")) if isinstance(element, dict) else None
            if key not in wanted:
                continue
            content = copy.deepcopy(element["content"])
            _scale(content, 1.0, step=step)
            before, after = _sizes(previous[key]), _sizes(content)
            if len(before) != len(after) or any(new < old for old, new in zip(before, after)):
                restore_pages.add(number)
            proposed[key] = content
    restored = sorted(key for key in wanted if key[0] in restore_pages)
    updates = {key: copy.deepcopy(previous[key]) if key[0] in restore_pages else content
               for key, content in proposed.items()}
    apply(page_files, {key: (lambda content, replacement=value: (content.clear(), content.update(replacement)))
                       for key, value in updates.items()})
    return restored


def overflowing(measured: dict, keys) -> list:
    return [k for k in keys if k in measured and (measured[k]["over_b"] > 1.5 or measured[k]["over_r"] > 2.5)]


def summary(before: dict, after: dict, keys) -> list[dict]:
    out = []
    for n, eid in sorted(keys):
        if (n, eid) in before and (n, eid) in after:
            out.append({"page": n, "elementId": eid, "pt": [before[(n, eid)]["pt"], after[(n, eid)]["pt"]],
                        "fill": [round(before[(n, eid)]["fill"], 2), round(after[(n, eid)]["fill"], 2)]})
    return out


def load_pages(project_root: Path) -> tuple[list[Path], list[dict]]:
    manifest = next(project_root.glob("*.pptd"))
    names = yaml.safe_load(manifest.read_text(encoding="utf-8"))["pages"]
    files = [project_root / name for name in names]
    return files, [yaml.safe_load(f.read_text(encoding="utf-8")) or {} for f in files]
