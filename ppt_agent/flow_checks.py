"""Flowchart connector checks on PPTD page data (edit chain).

A flow page is only readable if every arrow starts and ends on a node and does not run through unrelated
nodes. opt26c flow_restyle kept all text but drew arrows ending 18-94 pt away from any box and lines cutting
through other steps; text and arrow counts could not see it. These checks work on the page geometry, name the
line and node elementIds, and say how far off an end is.
"""
from __future__ import annotations

from typing import Any

ATTACH_PT = 17.0         # an arrow end this close to a node edge counts as attached (templates leave 8-16 pt gaps)
INSET_PT = 3.0           # a segment must enter a node this deep to count as crossing it
CONTAINER_SHARE = 0.30   # shapes larger than this share of the page are panels/lanes, not nodes
AMBIGUOUS_ENDS_HINT = ("This may be a shared line junction, not a complete box-to-box edge. "
                       "Set connect.from/to to the real node IDs for the whole relation.")


def _box(element) -> Any:
    b = element.get("bounds")
    if isinstance(b, list) and len(b) == 4 and all(isinstance(v, (int, float)) for v in b):
        return float(b[0]), float(b[1]), float(b[0] + b[2]), float(b[1] + b[3])
    return None


def _painted(element) -> bool:
    fill = element.get("fill")
    border = element.get("border")
    return (isinstance(fill, dict) and fill.get("type", "solid") != "none") or (
        isinstance(border, dict) and border.get("style") != "none" and border.get("width", 1) != 0)


def nodes(elements, page_size=(960, 540)) -> Any:
    """Boxes a connector can attach to: painted shapes/text boxes that are not page panels or thin rules."""
    area = page_size[0] * page_size[1]
    out = []
    for e in elements:
        if not isinstance(e, dict) or e.get("elementType") not in ("shape", "text") or not _painted(e):
            continue
        box = _box(e)
        if not box:
            continue
        w, h = box[2] - box[0], box[3] - box[1]
        if min(w, h) < 12 or w * h > CONTAINER_SHARE * area:
            continue
        out.append((e["elementId"], box))
    return out


def polyline(element) -> Any:
    """Absolute points of a PPTD line element."""
    box = _box(element)
    if not box:
        return []
    x, y = box[0], box[1]
    w, h = box[2] - box[0], box[3] - box[1]
    vw, vh = (element.get("viewBox") or [1, 1])[:2]
    vw, vh = float(vw or 1), float(vh or 1)
    points = []
    for part in str(element.get("points", "0,0 1,1")).replace(";", " ").split():
        try:
            px, py = (float(v) for v in part.split(",", 1))
        except ValueError:
            continue
        points.append((x + px / vw * w, y + py / vh * h))
    return points


def _distance(point, box) -> Any:
    px, py = point
    dx = max(box[0] - px, 0, px - box[2])
    dy = max(box[1] - py, 0, py - box[3])
    return (dx * dx + dy * dy) ** 0.5


def _crosses(a, b, box) -> Any:
    """Does segment a-b (orthogonal or not) pass through the inset interior of box?"""
    x0, y0, x1, y1 = box[0] + INSET_PT, box[1] + INSET_PT, box[2] - INSET_PT, box[3] - INSET_PT
    if x0 >= x1 or y0 >= y1:
        return False
    # Liang-Barsky clip
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if p == 0:
            if q < 0:
                return False
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 > t1:
            return False
    return t1 - t0 > 1e-6


def _inside(point, box) -> bool:
    return box[0] + INSET_PT < point[0] < box[2] - INSET_PT and box[1] + INSET_PT < point[1] < box[3] - INSET_PT


def _contains(outer, inner) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def connector_issues(page, page_no, page_size=(960, 540), file=None) -> Any:
    elements = [e for e in (page.get("elements") or []) if isinstance(e, dict)]
    boxes = nodes(elements, page_size)
    if not boxes:
        return []
    issues = []
    for line in elements:
        if line.get("elementType") != "line" or not (line.get("endArrow") or line.get("startArrow")):
            continue
        points = polyline(line)
        if len(points) < 2:
            continue
        before = len(issues)
        ends = {"start": points[0], "end": points[-1]}
        attached = {}
        for which, point in ends.items():
            node, gap = min(((nid, _distance(point, box)) for nid, box in boxes), key=lambda item: item[1])
            attached[which] = node if gap <= ATTACH_PT else None
            if gap > ATTACH_PT:
                issues.append({"page": page_no, "code": "arrow_end_dangling", "elementId": line["elementId"],
                               "which": which, "point": [round(point[0], 1), round(point[1], 1)],
                               "nearest_node": node, "gap_pt": round(gap, 1),
                               **({"file": file} if file else {}),
                               "hint": f"The {which} of {line['elementId']} is {round(gap)}pt away from any box (nearest "
                                       f"{node}). Attach it with connect: {{from: <node>, to: <node>}} instead of "
                                       "hand-placed points."})
        length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(points, points[1:]))
        if length < 6:
            issue = {"page": page_no, "code": "arrow_too_short", "elementId": line["elementId"],
                     "length_pt": round(length, 1), **({"file": file} if file else {}),
                     "hint": f"{line['elementId']} renders only {round(length, 1)}pt long: points are in viewBox "
                             "units (viewBox [w, h] maps to bounds). Use connect: {from: <box>, to: <box>} and "
                             "let the runtime draw it."}
            # The intended span is usually the bounds the model gave (e.g. [250,184,30,0] between two boxes).
            guess = _guess_ends(_inference_points(line, points), boxes)
            if guess:
                issue["fix"] = {"elementId": line["elementId"], "connect": {"from": guess[0], "to": guess[1]}}
            else:
                issue["hint"] += " " + AMBIGUOUS_ENDS_HINT
            issues.append(issue)
            continue
        if attached["start"] and attached["start"] == attached["end"]:
            issues.append({"page": page_no, "code": "arrow_self_loop", "elementId": line["elementId"],
                           "node": attached["start"], **({"file": file} if file else {}),
                           "hint": f"Both ends of {line['elementId']} sit on {attached['start']}: it links the box to "
                                   "itself. Use connect: {from: <source>, to: <target>} with two different boxes."})
        # A connector drawn from a node's centre (hidden under the box) may run inside that node; one that only
        # touches a node's edge must not cut through it (opt26c p8: a line ending on a box edge ran across the box).
        # An end on another box's edge is not "centre-drawn" even if overlapping boxes put it inside this one
        # (opt28 p5: an arrow ending on '≤5万' ran through the overlapping 法务 box unreported).
        inside = {nid for nid, box in boxes for which, point in ends.items()
                  if _inside(point, box) and attached[which] in (nid, None)}
        touching = {nid for nid, box in boxes for point in ends.values() if _distance(point, box) <= ATTACH_PT}
        holders = [box for nid, box in boxes if nid in touching]
        reported = set()
        for a, b in zip(points, points[1:]):
            for nid, box in boxes:
                if nid in inside or nid in reported or any(_contains(box, ob) and box != ob for ob in holders):
                    continue        # centre-drawn end, already reported, or a lane/group box around an endpoint
                if _crosses(a, b, box):
                    reported.add(nid)
                    issues.append({"page": page_no, "code": "arrow_crosses_node", "elementId": line["elementId"],
                                   "node": nid, **({"file": file} if file else {}),
                                   "hint": f"{line['elementId']} runs through {nid}, so readers see a link that is not "
                                           "there. Route around it (connect picks a free orthogonal path) or move "
                                           "the nodes."})
        if len(issues) > before:
            guess = _guess_ends(points, boxes)
            if guess:
                fix = {"elementId": line["elementId"], "connect": {"from": guess[0], "to": guess[1]}}
                for issue in issues[before:]:
                    issue["fix"] = fix
            else:
                for issue in issues[before:]:
                    issue["hint"] += " " + AMBIGUOUS_ENDS_HINT
    return issues
def _inference_points(line, points) -> Any:
    """Use a broken 1pt arrow's declared span, otherwise keep its actual endpoints."""
    length = sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(points, points[1:]))
    box = _box(line)
    if len(points) >= 2 and length < 6 and box:
        fx, fy = points[-1][0] < points[0][0], points[-1][1] < points[0][1]
        return [(box[2] if fx else box[0], box[3] if fy else box[1]),
                (box[0] if fx else box[2], box[1] if fy else box[3])]
    return points


def _guess_ends(points, boxes, max_gap=120) -> Any:
    """Independently identify two distinct, unambiguous boxes; never force a second-nearest endpoint."""
    def nearest(p) -> Any:
        ranked = sorted((_distance(p, b), nid) for nid, b in boxes)
        if not ranked or ranked[0][0] > max_gap:
            return None
        # A competing box within one attachment tolerance makes the endpoint ambiguous. Do not use ID order
        # to decide which parallel task was meant, or exclude the other end just to manufacture a pair.
        if len(ranked) > 1 and ranked[1][0] - ranked[0][0] <= ATTACH_PT:
            return None
        return ranked[0][1]
    if len(points) < 2:
        return None
    start = nearest(points[0])
    end = nearest(points[-1])
    return (start, end) if start and end and start != end else None


def node_overlap_issues(page, page_no, page_size=(960, 540), file=None) -> Any:
    """Flow pages only (pages with arrows): two step boxes that partly overlap hide each other's text and make
    arrow ends ambiguous. Nested boxes (card inside a lane) are fine."""
    elements = [e for e in (page.get("elements") or []) if isinstance(e, dict)]
    if not any(e.get("elementType") == "line" and (e.get("endArrow") or e.get("startArrow")) for e in elements):
        return []
    boxes = [(i, b) for i, b in nodes(elements, page_size) if (b[2] - b[0]) >= 40 and (b[3] - b[1]) >= 24]
    issues = []
    for n, (a, ab) in enumerate(boxes):
        for b, bb in boxes[n + 1:]:
            if _contains(ab, bb) or _contains(bb, ab):
                continue
            w = min(ab[2], bb[2]) - max(ab[0], bb[0]); h = min(ab[3], bb[3]) - max(ab[1], bb[1])
            if w > 4 and h > 4:
                issues.append({"page": page_no, "code": "flow_nodes_overlap", "elementId": a, "node": b,
                               "overlap_pt": [round(w), round(h)], **({"file": file} if file else {}),
                               "hint": f"{a} and {b} overlap by {round(w)}x{round(h)}pt. Move one so there is a 20pt+ "
                                       "gap; connect lines then route between them."})
    return issues
