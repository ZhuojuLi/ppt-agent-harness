"""Auditable cross-page content accounting, not a semantic or factual oracle."""
from __future__ import annotations

import collections
import re
import unicodedata

from .presentation import inspect_deck, json_key


def normalized(value):
    return "".join(unicodedata.normalize("NFC", str(value)).split())


def inventory(report):
    atoms = []
    for slide in report["slides"]:
        page = slide["page"]
        for obj in slide["objects"]:
            prefix = f"p{page}.o{obj['id']}"
            for n, line in enumerate(obj.get("text", "").splitlines(), 1):
                if normalized(line):
                    atoms.append(dict(id=f"{prefix}.t{n}", page=page, kind="text", value=line))
            for kind in ("table", "chart", "image"):
                if kind in obj:
                    atoms.append(dict(id=f"{prefix}.{kind}", page=page, kind=kind, value=obj[kind]))
        for n, line in enumerate(slide["notes"].splitlines(), 1):
            if normalized(line):
                atoms.append(dict(id=f"p{page}.notes{n}", page=page, kind="notes", value=line))
    return {"original_sha256": report["sha256"], "page_count": report["page_count"], "atoms": atoms}


def validate_mapping(mapping, source_count, target_count, policy, mode=None):
    if not isinstance(mapping, dict) or set(mapping) - {"page_map", "notes_map", "changes"}:
        raise ValueError("Mapping accepts page_map, optional notes_map and changes only")
    for key in ("page_map", "notes_map"):
        values = mapping.get(key, mapping.get("page_map"))
        if not isinstance(values, dict) or set(values) != {str(n) for n in range(1, source_count + 1)}:
            raise ValueError(f"{key} must account for every original page exactly once")
        for source, targets in values.items():
            if (not isinstance(targets, list) or len(targets) != len(set(targets)) or
                any(type(n) is not int or not 1 <= n <= target_count for n in targets)):
                raise ValueError(f"Invalid target pages for {key}[{source}]")
            if key == "notes_map" and not targets:
                raise ValueError("notes_map must give every original page a destination; deleted slides still have notes")
            if policy == "expand" and not targets:
                raise ValueError("Expansion must map every source page")
    changes = mapping.get("changes", {})
    if not isinstance(changes, dict):
        raise ValueError("changes must be an object keyed by source atom ID")
    for atom_id, change in changes.items():
        if not isinstance(change, dict) or set(change) - {"action", "replacement", "reason"}:
            raise ValueError(f"Invalid change: {atom_id}")
        if change.get("action") not in {"rewrite", "omit"} or not str(change.get("reason", "")).strip():
            raise ValueError(f"Change {atom_id} needs action rewrite/omit and a reason")
        if change["action"] == "omit" and policy not in ("shrink", "rewrite", "restyle") and mode != "restructure":
            raise ValueError("Expansion cannot omit source information")
        if change["action"] == "rewrite" and not isinstance(change.get("replacement"), str):
            raise ValueError(f"Rewrite {atom_id} needs replacement text from the output")


def apply_authorized_restyle_changes(before, after, result, changes):
    """restyle: original lines the user authorized to rewrite/omit (record_changes) are not content loss.

    Exempts each registered original line (and its replacement) from compare_content's per-page character
    diff. A registered rewrite whose replacement is not actually visible on the page is flagged instead of
    exempted, so registrations cannot be used to launder dropped content."""
    atoms = {a["id"]: a for a in inventory(before)["atoms"]}
    if not changes:
        return result

    def page_text(slide):
        parts = [obj.get("text", "") for obj in slide["objects"]]
        parts += [c for obj in slide["objects"] for row in obj.get("table", []) for c in row]
        return normalized("".join(parts))

    output_text = {s["page"]: page_text(s) for s in after["slides"]}
    issues = []
    for issue in result["issues"]:
        if issue.get("code") != "visible_text_changed":
            issues.append(issue)
            continue
        page = issue.get("page")
        authorized = [(atoms[aid], change) for aid, change in changes.items()
                      if aid in atoms and atoms[aid]["page"] == page]
        if not authorized:
            issues.append(issue)
            continue
        lost = collections.Counter(issue.get("missing_characters") or {})
        added = collections.Counter(issue.get("added_characters") or {})
        missing = list(issue.get("missing_lines") or [])
        for atom, change in authorized:
            source = normalized(atom["value"])
            if not source:
                continue
            if change.get("action") == "rewrite":
                replacement = normalized(change.get("replacement", ""))
                if replacement and replacement not in output_text.get(page, ""):
                    issues.append({"page": page, "code": "replacement_not_found", "source": atom["value"],
                                   "replacement": change.get("replacement", ""),
                                   "hint": "The registered replacement is not visible on this page; make it visible "
                                           "or correct the registration."})
                    continue
                added.subtract(collections.Counter(replacement))
            lost.subtract(collections.Counter(source))
            missing = [line for line in missing if normalized(line) != source]
        lost, added = +lost, +added
        if lost or missing or (added and not result.get("allow_additions")):
            issues.append(dict(issue, missing_characters=dict(lost), added_characters=dict(added),
                               missing_lines=missing[:12]))
    result["issues"] = issues
    return result


def visible(slide):
    parts = []
    for obj in slide["objects"]:
        parts.append(obj.get("text", ""))
        parts.extend(cell for row in obj.get("table", []) for cell in row)
        if "chart" in obj:
            chart = obj["chart"]
            parts.extend(str(v) for v in chart.get("categories", []))
            for series in chart.get("series", []):
                parts.append(series["name"])
                parts.extend(str(v) for v in series["values"])
    return normalized("".join(parts))


def _number_text(text):
    """Comparable form for numbers: full-width digits folded, thousands separators dropped ("4,800" == "4800")."""
    folded = normalized(unicodedata.normalize("NFKC", str(text)))
    return re.sub(r"(?<=\d)[,，](?=\d{3})", "", folded)


ORDINAL = re.compile(r"^\s*(?:第\s*)?\d{1,2}\s*(?:[、)）]|[.:：](?!\s*\d))\s*")
SPACED_ORDINAL = re.compile(r"^\s*(?:第\s*)?\d{1,2}\s+(?=\S)")
# Whitespace is also common between a value and its unit. Such a prefix is data, even when it
# looks like the "01  客群" heading convention. Prefer keeping an ambiguous number to losing it.
DATA_UNIT = re.compile(
    r"^(?:[十百千万亿兆年月日天周季时分秒元角块人位名家个项条台套件份次倍成吨克斤米升亩度岁%‰℃°¥￥$€£]"
    r"|(?:RMB|CNY|USD|EUR|GBP|JPY|HKD|kWh|kg|km|cm|mm|ms|m|g|t|s|W|kW|MW|GB|MB|TB)(?![a-z]))",
    re.IGNORECASE,
)


def data_numbers(text):
    """Numbers that carry facts. A leading section/list ordinal ("01  客群与消费场景", "3. 渠道") is a label: a
    retitled split page drops it legitimately (opt25 cafe: 13 false rewrite_missing_numbers)."""
    text = unicodedata.normalize("NFKC", str(text))
    marker = ORDINAL.match(text)
    if marker is None:
        spaced = SPACED_ORDINAL.match(text)
        if spaced and not DATA_UNIT.match(text[spaced.end():]):
            marker = spaced
    if marker:
        text = text[marker.end():]
    return re.findall(r"\d+(?:[.,]\d+)*%?", text)


def _is_page_number(value, page):
    """A bare page number ("01", "3", "03 / 08") that equals the original page's own index."""
    match = re.fullmatch(r"\s*(\d{1,3})\s*(?:/\s*\d{1,3}\s*)?", str(value))
    return bool(match) and int(match.group(1)) == page


# Shrink: line-level findings are listed for the model and the delivery notes but do not block (11-04: chasing
# them cost 1.7 cafe_shrink ~100 turns of re-registering and re-trimming). Since 11-08 missing topics are only
# listed too; what blocks is visual (shrink_checks.kept_visual_issues: pictures, charts, tables).
SHRINK_INFO_CODES = {"replacement_not_found", "rewrite_missing_numbers", "unaccounted_source_content",
                     "unaccounted_source_image", "image_rewrite_unsupported"}
TOPIC_MIN_CHARS = 40        # cover/divider/thanks pages carry no topic of their own
TOPIC_MIN_COVERAGE = 0.3


def _contained(needle, hay):
    """Share of needle's characters found, in order, in runs of 2+ characters of hay (condensed wording counts)."""
    from difflib import SequenceMatcher
    if not needle or not hay:
        return 0.0
    blocks = SequenceMatcher(None, needle, hay, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size >= 2) / len(needle)


def topic_coverage(before, after):
    """Per original page: how much of its text is still recognisable anywhere in the output, verbatim or condensed
    (a line counts when half of it survives on one output page). Returns {page: (coverage, chars, heading)}."""
    pages_text = [visible(slide) for slide in after["slides"]]
    deck = "".join(pages_text)
    result = {}
    for slide in before["slides"]:
        lines = []
        for obj in slide["objects"]:
            lines += obj.get("text", "").splitlines()
            lines += [cell for row in obj.get("table", []) for cell in row]
        lines = [normalized(line) for line in lines
                 if len(normalized(line)) >= 2 and not _is_page_number(line, slide["page"])]
        total = sum(len(line) for line in lines)
        covered = sum(len(line) for line in lines
                      if line in deck or (len(line) >= 6 and max(_contained(line, page) for page in pages_text) >= 0.5))
        heading = max((line for line in lines[:4] if not re.fullmatch(r"[\x00-\x7f]+", line)), key=len, default="")
        result[slide["page"]] = (covered / total if total else 1.0, total, heading)
    return result


def topic_issues(before, after):
    issues = []
    for page, (coverage, chars, heading) in topic_coverage(before, after).items():
        if chars >= TOPIC_MIN_CHARS and coverage < TOPIC_MIN_COVERAGE:
            issues.append(dict(code="topic_lost", source_page=page, coverage=round(coverage, 2), heading=heading[:40],
                               hint=f"Original page {page} ({heading[:24]}) is almost absent from the deck: only "
                                    f"{round(coverage * 100)}% of its text is recognisable. Keep this topic in at "
                                    "least a condensed form (its heading plus the key points and figures)."))
    return issues


def number_issues(before, after, changes, source):
    """Restructured expansion (11-05): every figure of the original stays visible somewhere in the deck, unless a
    record_changes entry explains it (e.g. two conflicting prices unified). Wording is free."""
    shown = _number_text("".join(visible(s) for s in after["slides"]))
    issues = []
    for atom in source["atoms"]:
        if atom["kind"] != "text" or (changes.get(atom["id"]) or {}).get("action") == "omit":
            continue
        missing = [n for n in data_numbers(atom["value"]) if _number_text(n) not in shown
                   and not _is_page_number(n, atom["page"])]
        if missing:
            issues.append(dict(code="number_lost", id=atom["id"], source_page=atom["page"], numbers=missing,
                               source=atom["value"][:80],
                               hint="This figure from the original is shown nowhere in the deck. Put it on the page that "
                                    "carries this topic (a key-figure tile, a point card or a label). If the original "
                                    "contradicts itself, keep one value and record_changes the other line with the reason."))
    return issues


RESTRUCTURE_INFO_CODES = SHRINK_INFO_CODES


def compare_mapped(original, edited, policy, target_count, mapping, mode=None):
    before, after = inspect_deck(original), inspect_deck(edited)
    source = inventory(before)
    validate_mapping(mapping, before["page_count"], target_count, policy, mode)
    issues, accounted = [], []
    if after["page_count"] != target_count:
        issues.append(dict(code="target_page_count", expected=target_count, actual=after["page_count"]))
    ids = {a["id"] for a in source["atoms"]}
    unknown = set(mapping.get("changes", {})) - ids
    if unknown:
        raise ValueError(f"Unknown source atom IDs: {sorted(unknown)}")
    if policy == "expand":
        # Final-output invariant, independent of assemble_pages or mutable page
        # metadata: expansion must not introduce extra copies of original photos.
        original_photos = collections.Counter(o["image"] for s in before["slides"] for o in s["objects"] if "image" in o)
        current_photos = collections.defaultdict(list)
        for slide in after["slides"]:
            for obj in slide["objects"]:
                if "image" in obj:
                    current_photos[obj["image"]].append(slide["page"])
        for photo, count in original_photos.items():
            pages = current_photos[photo]
            if len(pages) > count:
                issues.append(dict(code="extra_source_photo_copies", image=photo, original_count=count,
                                   actual_count=len(pages), pages=pages,
                                   hint="Expansion introduced extra copies of an original image. Remove the new copies "
                                        "or use a genuinely unused image; the original copies must still be preserved."))
    # Consume exact occurrences per destination group to prevent duplicated source text
    # being certified by a single surviving occurrence. Separate groups may share a
    # merged equivalent; semantic review must judge intentional deduplication.
    consumed = collections.Counter()
    for atom in source["atoms"]:
        kind, value = atom["kind"], atom["value"]
        targets = mapping.get("notes_map", mapping["page_map"]) if kind == "notes" else mapping["page_map"]
        pages = targets[str(atom["page"])]
        slides = [after["slides"][p-1] for p in pages if p <= after["page_count"]]
        change = mapping.get("changes", {}).get(atom["id"])
        record = dict(id=atom["id"], source_page=atom["page"], kind=kind, targets=pages)
        if change:
            if kind == "notes":
                issues.append(dict(code="notes_must_be_preserved", **record))
                continue
            if change["action"] == "omit":
                accounted.append(dict(**record, status="omitted_for_semantic_review", reason=change["reason"]))
                continue
            if kind == "image":
                issues.append(dict(code="image_rewrite_unsupported", **record))
                continue
            replacement = normalized(change["replacement"])
            shown = "".join(visible(s) for s in slides)
            if kind == "text" and normalized(value) and normalized(value) in shown and replacement not in shown:
                # The original line is back verbatim on its mapped pages: that is direct evidence of retention and
                # beats a stale rewrite record (opt26b cafe_shrink: restored lines still blocked by old records).
                accounted.append(dict(**record, status="retained_verbatim_over_stale_rewrite"))
                continue
            if not replacement or replacement not in shown:
                issues.append(dict(code="replacement_not_found", source=value,
                                   replacement=change["replacement"], **record))
                continue
            # A rewrite is not permission to silently drop a number. A number still visible elsewhere on
            # the destination page (e.g. "2026" in the page title) is not lost (opt23 e14 churn).
            # Unit/qualifier equivalence and explicitly omitted facts still need semantic review.
            old_text = value if isinstance(value, str) else json_key(value)
            numbers = data_numbers(old_text)
            digits_shown = _number_text(shown)
            missing_numbers = [n for n in numbers if _number_text(n) not in digits_shown]
            if missing_numbers:
                issues.append(dict(code="rewrite_missing_numbers", numbers=missing_numbers, source=value,
                                   replacement=change["replacement"], **record))
                continue
            accounted.append(dict(**record, status="rewritten_for_semantic_review", **change))
            continue
        if kind in {"text", "notes"}:
            haystack = "".join(normalized(s["notes"]) if kind == "notes" else visible(s) for s in slides)
            needle = normalized(value)
            key = (tuple(pages), kind, needle)
            found = haystack.count(needle) > consumed[key]
            if found:
                consumed[key] += 1
            elif kind == "text" and _is_page_number(value, atom["page"]):
                # Restructuring renumbers pages; the old number is not content (opt23 cafe printed "04（原04）"
                # footers to satisfy this check).
                accounted.append(dict(**record, status="page_number_renumbered"))
                continue
        elif kind == "table":
            found = any(json_key(o.get(kind)) == json_key(value) for s in slides for o in s["objects"])
            if not found and len(pages) > 1:
                # A long table split by rows over the mapped pages (header may repeat) keeps every row.
                rows = {json_key(row) for s in slides for o in s["objects"] for row in (o.get("table") or [])}
                found = bool(value) and all(json_key(row) in rows for row in value)
                if found:
                    accounted.append(dict(**record, status="retained_split_table"))
                    continue
        else:
            found = any(json_key(o.get(kind)) == json_key(value) for s in slides for o in s["objects"])
        if found:
            accounted.append(dict(**record, status="retained"))
        elif kind == "image":
            issues.append(dict(code="unaccounted_source_image", value=value, **record,
                               hint="Reuse the imported media file (same bytes) on a mapped page; shrink/rewrite may "
                                    "omit it via changes with a reason. Expansion keeps every source image."))
        else:
            issues.append(dict(code="unaccounted_source_content", value=value, **record))
    result = dict(policy=policy, original_sha256=before["sha256"], edited_sha256=after["sha256"])
    if policy == "expand" and mode == "restructure":
        # Topic pages re-compose the original sentences into figures, points and steps (like Kimi): line-level
        # differences are information for the delivery note; lost figures block.
        info = [i for i in issues if i["code"] in RESTRUCTURE_INFO_CODES]
        issues = [i for i in issues if i["code"] not in RESTRUCTURE_INFO_CODES] + number_issues(
            before, after, mapping.get("changes", {}), source)
        result["reworded"] = [
            {"id": i.get("id"), "source_page": i.get("source_page"), "source": str(i.get("source", i.get("value", "")))[:60]}
            for i in info if i["code"] == "unaccounted_source_content"]
    if policy == "shrink":
        # 11-08 user decision: topics are the model's call too. A topic not found goes to the delivery note and
        # does not block: the literal-overlap test read condensed rewording as lost (opt53 e14: 18 refusals).
        info = [i for i in issues if i["code"] in SHRINK_INFO_CODES]
        issues = [i for i in issues if i["code"] not in SHRINK_INFO_CODES]
        result["topics_not_found"] = [{"source_page": i["source_page"], "heading": i["heading"]}
                                      for i in topic_issues(before, after)]
        result["not_carried_over"] = [
            {"id": i.get("id"), "source_page": i.get("source_page"), "code": i["code"],
             "source": str(i.get("source", i.get("value", "")))[:60],
             **({"numbers": i["numbers"]} if i.get("numbers") else {})} for i in info]
    return dict(ok=not issues, **result, issues=issues, accounted=accounted,
                limits="Exact normalized source spans and structured data checked at mapped destinations. Rewrites/omissions require model semantic review; additions, units, truth and visual chart scale are not proved by this check.")
