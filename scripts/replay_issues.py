"""Shared issue extraction for saved tool results, including truncated container logs."""
import json
from typing import Any


def issue_signature(issue) -> Any:
    """Identify the affected object, not just its error code or changing explanation.

    Source and output page numbers belong to different namespaces. File paths locate
    findings without a page number; render hashes and human-readable hints do not.
    """
    page = issue.get("output_page", issue.get("page"))
    if page is not None:
        location = ("output", str(page))
    elif issue.get("source_page") is not None:
        location = ("source", str(issue["source_page"]))
    else:
        location = ("file", str(issue.get("file", "")))
    obj = next(((key, str(issue[key])) for key in ("elementId", "shape", "atom", "id")
                if issue.get(key) is not None), None)
    related = {key: issue[key] for key in ("container", "other_element", "row", "col") if key in issue}
    # Without an object/page, different findings sharing a code need their detail.
    fallback = issue.get("detail", "") if obj is None and location == ("file", "") else ""
    return json.dumps([issue["code"], location, obj, related, fallback], ensure_ascii=False, sort_keys=True)


def extract_issues(result) -> Any:
    """Collect known issue lists, once per code and affected object.

    Do not recurse into arbitrary payloads such as inspected slide objects, advice,
    or omitted-content notes. Truncation markers are not findings; counts here are
    the findings actually present in the saved log.
    """
    found = {}

    def add(items) -> None:
        for issue in items if isinstance(items, list) else []:
            if isinstance(issue, dict) and issue.get("code"):
                found.setdefault(issue_signature(issue), issue)

    def visit(value) -> None:
        if not isinstance(value, dict):
            return
        add(value.get("issues"))
        add(value.get("output_page_issues"))
        grouped = value.get("issues_by_source_page")
        if isinstance(grouped, dict):
            for issues in grouped.values():
                add(issues)
        attention = value.get("attention")
        if isinstance(attention, dict):
            add(attention.get("visible_text_blocking"))
        for key in ("check", "content_check", "inspect", "pptx_inspect"):
            visit(value.get(key))

    visit(result)
    return list(found.values())
