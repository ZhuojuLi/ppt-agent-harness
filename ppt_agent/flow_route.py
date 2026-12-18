"""Connector routing for edit-chain flowcharts.

A line element may say `connect: {from: <elementId>, to: <elementId>}` instead of hand-placed points. The runtime
computes an orthogonal route from the edge of one box to the edge of the other that goes around the other boxes, and
writes bounds/viewBox/points into the page. Re-running after nodes move re-routes, so arrows follow their boxes.

opt26c/opt28 flow_restyle: the model hand-placed every arrow; after nodes moved, arrows ended 18-94 pt from any box,
ran through unrelated steps or pointed from a box to itself. Text and arrow counts could not see it.

Optional keys: fromSide/toSide (left|right|top|bottom), fromAt/toAt (0..1 along that side, default 0.5),
label (text placed beside the longest segment as element '<lineId>-label').
"""
from __future__ import annotations

import heapq
from typing import Any

from .flow_checks import _box, nodes

SIDES = ("left", "right", "top", "bottom")
OUT = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}
MARGIN = 10.0          # clearance kept around boxes
BEND = 24.0            # cost of one turn, in points of length
NODE_HIT = 10000.0     # crossing a box: only if there is no other way
TEXT_HIT = 400.0       # crossing a free text element (labels, notes)


def _port(box, side, at=0.5) -> Any:
    x0, y0, x1, y1 = box
    at = min(max(float(0.5 if at is None else at), 0.1), 0.9)
    return {"left": (x0, y0 + (y1 - y0) * at), "right": (x1, y0 + (y1 - y0) * at),
            "top": (x0 + (x1 - x0) * at, y0), "bottom": (x0 + (x1 - x0) * at, y1)}[side]


def _contains(outer, inner) -> bool:
    return outer[0] <= inner[0] + 0.5 and outer[1] <= inner[1] + 0.5 and outer[2] >= inner[2] - 0.5 and outer[3] >= inner[3] - 0.5


def _side_penalty(src, dst, side, outgoing) -> Any:
    """Ports that face away from the other box cost extra, so routes leave/enter on the natural side."""
    sx, sy = (src[0] + src[2]) / 2, (src[1] + src[3]) / 2
    dx, dy = (dst[0] + dst[2]) / 2, (dst[1] + dst[3]) / 2
    vx, vy = (dx - sx, dy - sy) if outgoing else (sx - dx, sy - dy)
    ox, oy = OUT[side]
    facing = ox * vx + oy * vy
    return 0.0 if facing > 0 else 60.0 + abs(facing) * 0.2


SHARE_HIT = 300.0      # running along another connector (different start and end): readers cannot tell them apart
CROSS_HIT = 12.0       # crossing another connector


def _overlap_1d(a0, a1, b0, b1) -> Any:
    return min(max(a0, a1), max(b0, b1)) - max(min(a0, a1), min(b0, b1))


CLEAR = 6.0            # routes keep this far from boxes they do not connect


def _hits(a, b, box, pad) -> Any:
    """Does segment a-b enter box grown by pad (negative pad = inset)?"""
    x0, y0, x1, y1 = box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad
    if x0 >= x1 or y0 >= y1:
        return False
    dx, dy = b[0] - a[0], b[1] - a[1]
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, a[0] - x0), (dx, x1 - a[0]), (-dy, a[1] - y0), (dy, y1 - a[1])):
        if p == 0:
            if q <= 0:
                return False
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
        if t0 >= t1:
            return False
    return t1 - t0 > 1e-6


def _segment_cost(a, b, obstacles, used=()) -> Any:
    cost = abs(a[0] - b[0]) + abs(a[1] - b[1])
    for box, weight, pad in obstacles:
        if _hits(a, b, box, pad):
            cost += weight
    for c, d in used:
        if a[0] == b[0] and c[0] == d[0] and abs(a[0] - c[0]) < 4 and _overlap_1d(a[1], b[1], c[1], d[1]) > 2:
            cost += SHARE_HIT
        elif a[1] == b[1] and c[1] == d[1] and abs(a[1] - c[1]) < 4 and _overlap_1d(a[0], b[0], c[0], d[0]) > 2:
            cost += SHARE_HIT
        elif (a[0] == b[0]) != (c[0] == d[0]):
            v, h = ((a, b), (c, d)) if a[0] == b[0] else ((c, d), (a, b))
            if (min(h[0][0], h[1][0]) < v[0][0] < max(h[0][0], h[1][0])
                    and min(v[0][1], v[1][1]) < h[0][1] < max(v[0][1], v[1][1])):
                cost += CROSS_HIT
    return cost


def route(src, dst, obstacles, page_size, from_side=None, to_side=None, from_at=None, to_at=None, used=()) -> Any:
    """Cheapest orthogonal polyline from an edge of src to an edge of dst. Returns (points, cost)."""
    width, height = page_size
    starts = [from_side] if from_side in SIDES else list(SIDES)
    ends = [to_side] if to_side in SIDES else list(SIDES)
    blocking = [(box, weight, CLEAR) for box, weight in obstacles] + [(src, NODE_HIT, -2.0), (dst, NODE_HIT, -2.0)]
    xs, ys = {MARGIN, width - MARGIN}, {MARGIN, height - MARGIN}
    for box, _, _ in blocking:
        xs.update((box[0] - MARGIN, box[2] + MARGIN)); ys.update((box[1] - MARGIN, box[3] + MARGIN))
    port_out, port_in = {}, {}
    # Facing boxes that overlap in x (or y) get ports on the middle of the shared span, so the arrow is straight.
    shared_x = (max(src[0], dst[0]), min(src[2], dst[2]))
    shared_y = (max(src[1], dst[1]), min(src[3], dst[3]))
    def at_for(box, side, given) -> Any:
        if given is not None:
            return given
        span = shared_x if side in ("top", "bottom") else shared_y
        if span[1] - span[0] >= 12:
            lo, hi = (box[0], box[2]) if side in ("top", "bottom") else (box[1], box[3])
            return ((span[0] + span[1]) / 2 - lo) / (hi - lo)
        return 0.5
    for side in starts:
        p = _port(src, side, at_for(src, side, from_at)); port_out[side] = p; xs.add(p[0]); ys.add(p[1])
    for side in ends:
        p = _port(dst, side, at_for(dst, side, to_at)); port_in[side] = p; xs.add(p[0]); ys.add(p[1])
    xs = sorted(x for x in xs if 0 <= x <= width); ys = sorted(y for y in ys if 0 <= y <= height)
    # Gap midlines between neighbouring coordinates let routes run down the middle of corridors.
    xs = sorted(set(xs) | {(a + b) / 2 for a, b in zip(xs, xs[1:]) if b - a > 2 * MARGIN})
    ys = sorted(set(ys) | {(a + b) / 2 for a, b in zip(ys, ys[1:]) if b - a > 2 * MARGIN})
    xi, yi = {x: i for i, x in enumerate(xs)}, {y: i for i, y in enumerate(ys)}
    goal = {}
    for side, p in port_in.items():
        goal[(xi[p[0]], yi[p[1]])] = side
    heap, best = [], {}
    for side, p in port_out.items():
        state = (xi[p[0]], yi[p[1]], side)
        cost = _side_penalty(src, dst, side, True)
        best[state] = cost
        heapq.heappush(heap, (cost, state, [p]))
    while heap:
        cost, (i, j, heading), path = heapq.heappop(heap)
        if best.get((i, j, heading), float("inf")) < cost:
            continue
        here = (xs[i], ys[j])
        side_in = goal.get((i, j))
        if side_in is not None and len(path) > 1:
            ox, oy = OUT[side_in]
            hx, hy = OUT[heading]
            last = path[-2]
            if (hx, hy) == (-ox, -oy) and abs(last[0] - here[0]) + abs(last[1] - here[1]) >= MARGIN - 0.5:
                return _simplify(path), cost + _side_penalty(src, dst, side_in, False)
        hx, hy = OUT[heading]
        for move, (mx, my) in OUT.items():
            if (mx, my) == (-hx, -hy):
                continue                        # no U-turn on the spot
            if len(path) == 1 and move != heading:
                continue                        # leave the source box before turning
            ni, nj = i + mx, j + my
            if not (0 <= ni < len(xs) and 0 <= nj < len(ys)):
                continue
            there = (xs[ni], ys[nj])
            step = _segment_cost(here, there, blocking, used) + (BEND if move != heading else 0.0)
            state = (ni, nj, move)
            total = cost + step
            if total < best.get(state, float("inf")):
                best[state] = total
                heapq.heappush(heap, (total, state, path + [there]))
    return None, float("inf")


def _simplify(points) -> Any:
    out = [points[0]]
    for p in points[1:]:
        if len(out) >= 2 and (out[-2][0] == out[-1][0] == p[0] or out[-2][1] == out[-1][1] == p[1]):
            out[-1] = p
        elif p != out[-1]:
            out.append(p)
    return out


def _texts(elements) -> Any:
    out = []
    for e in elements:
        if e.get("elementType") == "text" and isinstance(e.get("content"), dict) and str(e["content"].get("text", "")).strip():
            box = _box(e)
            if box:
                out.append((e["elementId"], box))
    return out


def route_page(page, page_size=(960, 540)) -> Any:
    """Route every `connect` line on a page in place. Returns (routed ids, problems)."""
    elements = [e for e in (page.get("elements") or []) if isinstance(e, dict)]
    by_id = {e.get("elementId"): e for e in elements}
    lines = [e for e in elements if e.get("elementType") == "line" and isinstance(e.get("connect"), dict)]
    if not lines:
        return [], []
    labels = {f"{e['elementId']}-label" for e in lines}
    node_boxes = nodes(elements, page_size)
    text_boxes = [(i, b) for i, b in _texts(elements) if i not in labels]
    routed, problems, drawn = [], [], []      # drawn: (from, to, segments) of routes placed so far
    for line in lines:
        spec = line["connect"]
        ends = []
        for key in ("from", "to"):
            target = by_id.get(spec.get(key))
            box = _box(target) if target else None
            if box is None:
                problems.append({"elementId": line["elementId"], "code": "connector_unknown_node",
                                 "hint": f"connect.{key}={spec.get(key)!r} is not an element with bounds on this page"})
            ends.append(box)
        if None in ends:
            continue
        src, dst = ends
        if src == dst:
            problems.append({"elementId": line["elementId"], "code": "connector_self_loop",
                             "hint": "connect.from and connect.to are the same box"})
            continue
        # Boxes inside/around either end (titles, bars, lanes) are part of that end, not obstacles.
        obstacles = [(b, NODE_HIT) for i, b in node_boxes
                     if i not in (spec.get("from"), spec.get("to")) and not any(_contains(e, b) or _contains(b, e) for e in ends)]
        obstacles += [(b, TEXT_HIT) for i, b in text_boxes
                      if not any(_contains(e, b) or _contains(b, e) for e in ends)
                      and not any(_contains(nb, b) for nb, _ in obstacles)]
        used = [seg for f, t, segs in drawn if f != spec.get("from") and t != spec.get("to") for seg in segs]
        points, cost = route(src, dst, obstacles, page_size, spec.get("fromSide"), spec.get("toSide"),
                             spec.get("fromAt"), spec.get("toAt"), used)
        if not points:
            problems.append({"elementId": line["elementId"], "code": "connector_no_route",
                             "hint": "no path between the boxes inside the page; move them apart"})
            continue
        crossed = [i for i, b in node_boxes if i not in (spec.get("from"), spec.get("to"))
                   and not any(_contains(e, b) or _contains(b, e) for e in ends)
                   and any(_hits(a, c, b, -3.0) for a, c in zip(points, points[1:]))]
        if crossed:
            problems.append({"elementId": line["elementId"], "code": "connector_must_cross", "nodes": crossed,
                             "hint": f"{line['elementId']} can only reach its target through {', '.join(crossed)}; "
                                     "leave a gap of 20pt+ between boxes so the arrow can go around"})
        drawn.append((spec.get("from"), spec.get("to"), list(zip(points, points[1:]))))
        _write_points(line, points)
        line.setdefault("endArrow", "triangle")
        routed.append(line["elementId"])
    segments = [seg for _, _, segs in drawn for seg in segs]
    for line in lines:
        if line["elementId"] in routed and line["connect"].get("label"):
            from .flow_checks import polyline
            _place_label(page, line, polyline(line), str(line["connect"]["label"]), segments)
    return routed, problems


def _write_points(line, points) -> None:
    x0 = min(p[0] for p in points); y0 = min(p[1] for p in points)
    w = max(p[0] for p in points) - x0; h = max(p[1] for p in points) - y0
    line["bounds"] = [round(x0, 1), round(y0, 1), round(w, 1), round(h, 1)]
    line["viewBox"] = [max(round(w, 1), 1), max(round(h, 1), 1)]
    line["points"] = " ".join(f"{round(p[0] - x0, 1):g},{round(p[1] - y0, 1):g}" for p in points)


def _overlaps(a, b, pad=2.0) -> bool:
    return a[0] < b[2] + pad and b[0] < a[2] + pad and a[1] < b[3] + pad and b[1] < a[3] + pad


def _place_label(page, line, points, text, segments=()) -> None:
    """Put the condition label beside the route where it covers no box, text or other label."""
    label_id = f"{line['elementId']}-label"
    width = max(28.0, 11.0 * len(text) + 6)
    taken = [b for e in page["elements"] if isinstance(e, dict) and e.get("elementId") not in (label_id, line["elementId"])
             and e.get("elementType") != "line" for b in [_box(e)] if b and (b[2] - b[0]) * (b[3] - b[1]) < 0.3 * 960 * 540]
    taken += [(min(a[0], b[0]) - 1, min(a[1], b[1]) - 1, max(a[0], b[0]) + 1, max(a[1], b[1]) + 1) for a, b in segments]
    segments = sorted(zip(points, points[1:]), key=lambda s: -(abs(s[0][0] - s[1][0]) + abs(s[0][1] - s[1][1])))
    choice = None
    options = []
    for gap in (3, 12):
        for t in (0.5, 0.3, 0.7, 0.15, 0.85):
            for a, b in segments:
                mx, my = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
                if a[1] == b[1]:
                    options += [(mx - width / 2, my - 16 - gap), (mx - width / 2, my + gap)]
                else:
                    options += [(mx + gap + 2, my - 8), (mx - gap - 2 - width, my - 8)]
    if True:
        for x, y in options:
            box = (x, y, x + width, y + 16)
            if x >= 0 and y >= 0 and x + width <= 960 and y + 16 <= 540 and not any(_overlaps(box, t) for t in taken):
                choice = box
                break
    if choice is None:
        a, b = segments[0]
        choice = ((a[0] + b[0]) / 2 + 5, (a[1] + b[1]) / 2 - 8, (a[0] + b[0]) / 2 + 5 + width, (a[1] + b[1]) / 2 + 8)
    existing = next((e for e in page["elements"] if isinstance(e, dict) and e.get("elementId") == label_id), None)
    color = (line.get("border") or {}).get("color", "$secondary")
    if existing is None:
        existing = {"elementId": label_id, "elementType": "text",
                    "content": {"text": text, "fontSize": 11, "color": color, "align": ["center", "middle"]}}
        page["elements"].append(existing)
    existing["bounds"] = [round(choice[0], 1), round(choice[1], 1), round(width, 1), 16]
    if isinstance(existing.get("content"), dict):
        existing["content"]["text"] = text


SNAP_GAP = 40.0      # a dangling end this close to a box is taken as meant for it


def auto_connect(page, page_size=(960, 540)) -> Any:
    """Turn hand-drawn arrows whose two boxes are clear into `connect` lines (then route_page draws them).

    Clear means: the arrow crosses a box but both ends sit on distinct unambiguous boxes; it is a stub whose
    declared span runs between such boxes; or one end stops short of one by <= SNAP_GAP. Shared junction
    segments, self-loops and far-off ends stay with the model,
    because which box was meant is a judgement about the process. opt30: models hand-fixed 86 of 90 arrows
    against the gate (120 requests, one 1-hour timeout) instead of switching to connect.
    """
    from .flow_checks import _guess_ends, _inference_points, connector_issues, polyline
    issues = connector_issues(page, 0, page_size)
    by_id = {e.get("elementId"): e for e in page.get("elements") or [] if isinstance(e, dict)}
    boxes = nodes(list(by_id.values()), page_size)
    from .flow_checks import node_overlap_issues
    overlapping = {n for i in node_overlap_issues(page, 0, page_size) for n in (i["elementId"], i["node"])}
    blocked = {i["elementId"] for i in issues if i["code"] == "arrow_self_loop"
               or (i["code"] == "arrow_end_dangling" and i.get("gap_pt", 0) > SNAP_GAP)
               or overlapping & set(((i.get("fix") or {}).get("connect") or {}).values())}
    converted = []
    for issue in issues:
        line = by_id.get(issue["elementId"])
        fix = (issue.get("fix") or {}).get("connect")
        if not line or not fix or issue["elementId"] in blocked or isinstance(line.get("connect"), dict):
            continue
        # Diagnostic suggestions may reach 120pt. Automatic edits require the intended endpoints themselves
        # to meet SNAP_GAP, including a stub's declared span (not its broken 1pt path beside the source box).
        inferred = _guess_ends(_inference_points(line, polyline(line)), boxes, max_gap=SNAP_GAP)
        if not inferred or inferred != (fix["from"], fix["to"]):
            continue
        spec = dict(fix)
        if line.get("startArrow") and not line.get("endArrow"):      # head drawn at the start: keep its direction
            spec = {"from": fix["to"], "to": fix["from"]}
            line["endArrow"] = line.pop("startArrow")
        line["connect"] = spec
        converted.append({"elementId": issue["elementId"], **spec})
    return converted
