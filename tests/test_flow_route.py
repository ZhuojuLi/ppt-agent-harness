"""Edit-chain flowcharts: `connect` lines are routed edge to edge around other boxes; hand-placed arrows that dangle,
cross boxes, are stubs or loop on one box are refused before export (opt26c/opt28 flow_restyle)."""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import yaml
from test_edit_routes import _deck, _runtime

from ppt_agent.flow_checks import connector_issues, node_overlap_issues, polyline
from ppt_agent.flow_route import route_page
from ppt_agent.pptd_backend.convert import convert_pptx


def _box(eid, x, y, w=160, h=60, text=None) -> dict[str, Any]:
    return {"elementId": eid, "elementType": "shape", "shapeName": "rect", "bounds": [x, y, w, h],
            "fill": {"type": "solid", "color": "#EEEEEE"}}


def _page(*elements) -> dict[str, Any]:
    return {"elements": list(elements)}


def _ends_on_edges(line, src, dst) -> bool:
    pts = polyline(line)
    def on_edge(p, b) -> bool:
        x0, y0, w, h = b["bounds"]; x1, y1 = x0 + w, y0 + h
        return (x0 - 0.5 <= p[0] <= x1 + 0.5 and y0 - 0.5 <= p[1] <= y1 + 0.5
                and min(abs(p[0] - x0), abs(p[0] - x1), abs(p[1] - y0), abs(p[1] - y1)) < 0.6)
    return on_edge(pts[0], src) and on_edge(pts[-1], dst)


def test_route_goes_around_a_box_in_the_way() -> None:
    a, blocker, b = _box("a", 60, 200), _box("blocker", 340, 190, 160, 80), _box("b", 700, 200)
    line = {"elementId": "l", "elementType": "line", "bounds": [0, 0, 1, 1], "connect": {"from": "a", "to": "b", "label": "是"}}
    page = _page(a, blocker, b, line)
    routed, problems = route_page(page)
    assert routed == ["l"] and problems == []
    assert _ends_on_edges(line, a, b)
    assert connector_issues(page, 1) == []
    label = next(e for e in page["elements"] if e["elementId"] == "l-label")
    assert label["content"]["text"] == "是"
    assert not node_overlap_issues(page, 1)


def test_parallel_join_and_loop_routes_are_clean() -> None:
    nodes = [_box("start", 60, 200), _box("p1", 320, 120), _box("p2", 320, 300), _box("join", 600, 200), _box("fix", 600, 380)]
    links = [("start", "p1"), ("start", "p2"), ("p1", "join"), ("p2", "join"), ("join", "fix"), ("fix", "p1")]
    lines = [{"elementId": f"l{i}", "elementType": "line", "bounds": [0, 0, 1, 1], "connect": {"from": f, "to": t}}
             for i, (f, t) in enumerate(links)]
    page = _page(*nodes, *lines)
    routed, problems = route_page(page)
    assert len(routed) == 6 and problems == []
    assert connector_issues(page, 1) == []


def test_hand_drawn_defects_are_named() -> None:
    a, b, c = _box("a", 60, 200), _box("b", 400, 200), _box("c", 230, 200, 100, 60)
    page = _page(a, b, c,
                 # 1pt stub: viewBox units mistaken for points (opt28 flow p10)
                 {"elementId": "stub", "elementType": "line", "bounds": [220, 230, 30, 0], "viewBox": [30, 1],
                  "points": "0,0 1,0", "endArrow": "triangle"},
                 # ends 60pt short of any box
                 {"elementId": "dangle", "elementType": "line", "bounds": [60, 300, 100, 0], "viewBox": [1, 1],
                  "points": "0,0 1,0", "endArrow": "triangle"},
                 # from a straight through c into b
                 {"elementId": "through", "elementType": "line", "bounds": [220, 230, 180, 0], "viewBox": [1, 1],
                  "points": "0,0 1,0", "endArrow": "triangle"})
    codes = {(i["code"], i["elementId"]) for i in connector_issues(page, 1)}
    assert ("arrow_too_short", "stub") in codes
    assert ("arrow_end_dangling", "dangle") in codes
    assert ("arrow_crosses_node", "through") in codes
    overlap = _page(_box("x", 100, 100), _box("y", 200, 130), {"elementId": "l", "elementType": "line", "bounds": [0, 0, 1, 1],
                                                                 "viewBox": [1, 1], "points": "0,0 1,0", "endArrow": "triangle"})
    assert [i["code"] for i in node_overlap_issues(overlap, 1)] == ["flow_nodes_overlap"]


def _edit_runtime(tmp_path) -> Any:
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx"))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle", "approach": "rebuild",
                                       "reason": "统一流程图"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    return runtime, state


def test_write_file_routes_connect_lines_and_patch_reroutes(tmp_path) -> None:
    runtime, state = _edit_runtime(tmp_path)
    page_file = sorted((tmp_path / "deck").rglob("*.page"))[0]
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    page["elements"] += [_box("n1", 60, 300), _box("n2", 400, 300),
                         {"elementId": "l12", "elementType": "line", "connect": {"from": "n1", "to": "n2"},
                          "border": {"color": "#333333", "width": 1.5}}]
    written = runtime.execute("write_file", {"path": str(page_file.relative_to(tmp_path)),
                                             "content": yaml.safe_dump(page, allow_unicode=True)})
    assert written["ok"] and written["connectors"]["routed"] == 1, written
    saved = {e["elementId"]: e for e in yaml.safe_load(page_file.read_text(encoding="utf-8"))["elements"]}
    assert saved["l12"]["points"] and saved["l12"]["endArrow"] == "triangle"
    assert _ends_on_edges(saved["l12"], saved["n1"], saved["n2"])
    moved = runtime.execute("patch_pptd", {"path": str(page_file.relative_to(tmp_path)), "updates": [
        {"elementId": "n2", "bounds": [400, 420, 160, 60]}]})
    assert moved["ok"] and moved["connectors"]["routed"] == 1, moved
    saved = {e["elementId"]: e for e in yaml.safe_load(page_file.read_text(encoding="utf-8"))["elements"]}
    assert _ends_on_edges(saved["l12"], saved["n1"], saved["n2"])
    created = runtime.execute("patch_pptd", {"path": str(page_file.relative_to(tmp_path)), "updates": [
        {"elementId": "l21", "elementType": "line", "connect": {"from": "n2", "to": "n1", "label": "返工"}}]})
    assert created["ok"], created
    assert runtime.execute("check_pptd", {"path": "deck"}).get("flow_connectors") is None


def test_unknown_connect_target_is_an_error(tmp_path) -> None:
    runtime, state = _edit_runtime(tmp_path)
    page_file = sorted((tmp_path / "deck").rglob("*.page"))[0]
    bad = runtime.execute("patch_pptd", {"path": str(page_file.relative_to(tmp_path)), "updates": [
        {"elementId": "lx", "elementType": "line", "connect": {"from": "nope", "to": "also-nope"}}]})
    assert not bad["ok"] and "connector_unknown_node" in bad["error"]


def test_render_refuses_dangling_arrow_only_in_edit_mode(tmp_path) -> None:
    runtime, state = _edit_runtime(tmp_path)
    page_file = sorted((tmp_path / "deck").rglob("*.page"))[0]
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    page["elements"] += [_box("n1", 60, 300), {"elementId": "loose", "elementType": "line", "bounds": [230, 330, 120, 0],
                                               "viewBox": [1, 1], "points": "0,0 1,0", "endArrow": "triangle"}]
    page_file.write_text(yaml.safe_dump(page, allow_unicode=True), encoding="utf-8")
    # v2: flow_hints are advisory (never block render) while still flagging dangling arrows in check & render
    checked = runtime.execute("check_pptd", {"path": "deck"})
    assert checked["ok"] and checked["flow_hints"][0]["code"] == "arrow_end_dangling"
    assert checked["flow_hints"][0]["file"].endswith(".page")
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    assert rendered["ok"] and rendered["attention"]["flow_hints"][0]["code"] == "arrow_end_dangling"
    state.pop("editing")
    assert runtime._flow_issues(tmp_path / "deck") == []


def test_connect_lines_written_by_shell_are_routed_at_check(tmp_path) -> None:
    runtime, state = _edit_runtime(tmp_path)
    page_file = sorted((tmp_path / "deck").rglob("*.page"))[0]
    page = yaml.safe_load(page_file.read_text(encoding="utf-8"))
    # A shell script writes a connect line with stale hand-placed geometry (opt30 flow_restyle)
    page["elements"] += [_box("n1", 60, 300), _box("n2", 400, 300),
                         {"elementId": "l12", "elementType": "line", "bounds": [0, 0, 30, 1], "viewBox": [30, 1],
                          "points": "0,0 1,0", "endArrow": "triangle", "connect": {"from": "n1", "to": "n2"}}]
    page_file.write_text(yaml.safe_dump(page, allow_unicode=True), encoding="utf-8")
    checked = runtime.execute("check_pptd", {"path": "deck"})
    assert checked.get("flow_connectors") is None, checked
    saved = {e["elementId"]: e for e in yaml.safe_load(page_file.read_text(encoding="utf-8"))["elements"]}
    assert _ends_on_edges(saved["l12"], saved["n1"], saved["n2"])


def test_auto_connect_snaps_clear_hand_arrows_and_leaves_ambiguous_ones() -> None:
    from ppt_agent.flow_route import auto_connect
    a, b, c = _box("a", 60, 200), _box("b", 400, 200), _box("c", 400, 400)
    page = _page(a, b, c,
                 {"elementId": "stub", "elementType": "line", "bounds": [220, 230, 180, 0], "viewBox": [180, 1],
                  "points": "0,0 1,0", "endArrow": "triangle"},
                 {"elementId": "loop", "elementType": "line", "bounds": [100, 260, 40, 0], "viewBox": [1, 1],
                  "points": "0,0 1,0", "endArrow": "triangle"})
    snapped = auto_connect(page)
    assert snapped == [{"elementId": "stub", "from": "a", "to": "b"}]
    route_page(page)
    codes = {(i["code"], i["elementId"]) for i in connector_issues(page, 1)}
    assert ("arrow_self_loop", "loop") in codes and not any(e == "stub" for _, e in codes)
