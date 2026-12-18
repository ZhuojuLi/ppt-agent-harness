"""opt32 b p5: a shared fork segment must not be silently changed into a business edge."""
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.flow_checks import connector_issues
from ppt_agent.flow_route import auto_connect, route_page


def _box(eid, bounds) -> dict[str, Any]:
    return {"elementId": eid, "elementType": "shape", "shapeName": "roundRect", "bounds": bounds,
            "fill": {"type": "solid", "color": "#EEEEEE"}}


def _line(eid, bounds, *, points="0,0 1,0", arrow=True, view_box=(1, 1)) -> dict[str, Any]:
    return {"elementId": eid, "elementType": "line", "bounds": bounds, "points": points,
            "viewBox": list(view_box), **({"endArrow": "triangle"} if arrow else {})}


def _fork_page(branch="link-1-2") -> dict[str, Any]:
    # Reduced verbatim geometry from opt32 b t15 write_file, full events.jsonl line 67.
    # The arrow is only the last 35pt of a common fork; its start is not a process box.
    branches = {
        "link-1-2": ([295, 169, 35, 0], "0,0 1,0"),
        "link-1-3": ([295, 261, 35, 0], "0,0 1,0"),
        "link-y-4": ([602, 215, 18, 0], "0,0 1,0"),
        "link-4-5": ([580, 302, 0, 38], "0,0 0,1"),
        "link-4-6": ([800, 302, 0, 38], "0,0 0,1"),
    }
    bounds, points = branches[branch]
    return {"elements": [
        _box("node-1", [60, 176, 190, 58]),
        _box("node-2", [330, 140, 210, 58]),
        _box("node-3", [330, 232, 210, 58]),
        _box("node-4", [620, 186, 240, 58]),
        _box("node-5", [480, 340, 200, 58]),
        _box("node-6", [700, 340, 200, 58]),
        _line("link-1-x", [250, 205, 45, 0], arrow=False),
        _line("link-x-v", [295, 169, 0, 92], points="0,0 0,1", arrow=False),
        _line(branch, bounds, points=points),
    ]}


@pytest.mark.parametrize("arrow_at_start", [False, True])
@pytest.mark.parametrize("branch", ["link-1-2", "link-1-3", "link-y-4", "link-4-5", "link-4-6"])
def test_common_fork_segment_is_not_changed_into_a_link_between_parallel_tasks(branch, arrow_at_start) -> None:
    page = _fork_page(branch)
    if arrow_at_start:
        line = page["elements"][-1]
        line["startArrow"] = line.pop("endArrow")
    original = deepcopy(page)
    assert auto_connect(page) == []
    assert page == original


def test_fork_feedback_does_not_suggest_the_second_nearest_task_as_its_destination() -> None:
    issues = [i for i in connector_issues(_fork_page(), 5, file="deck/pages/05-process.page")
              if i["elementId"] == "link-1-2"]
    assert issues
    assert all("fix" not in issue for issue in issues)
    assert any("junction" in issue["hint"] and "connect" in issue["hint"] for issue in issues)
    assert all(issue["file"] == "deck/pages/05-process.page" for issue in issues)


def test_equally_near_source_candidates_are_not_chosen_by_element_id_order() -> None:
    page = {"elements": [
        _box("a", [60, 120, 160, 60]), _box("b", [60, 220, 160, 60]),
        _box("target", [400, 170, 160, 60]),
        _line("ambiguous", [220, 200, 180, 0]),
    ]}
    before = deepcopy(page)
    assert auto_connect(page) == []
    assert page == before


@pytest.mark.parametrize("case", ["stub", "crossing", "near-end"])
@pytest.mark.parametrize("arrow_at_start", [False, True])
@pytest.mark.parametrize("vertical", [False, True])
def test_two_distinct_clear_end_boxes_still_get_automatic_repair(case, arrow_at_start, vertical) -> None:
    a, b = (_box("a", [200, 40, 160, 60]), _box("b", [200, 360, 160, 60])) if vertical else (
        _box("a", [60, 200, 160, 60]), _box("b", [400, 200, 160, 60]))
    line = _line("repair", [280, 100, 0, 260], points="0,0 0,1") if vertical else (
        _line("repair", [220, 230, 180, 0]))
    extras = []
    if case == "stub":
        line["viewBox"] = [1, 260] if vertical else [180, 1]
    elif case == "crossing":
        extras = [_box("obstacle", [200, 200, 160, 60] if vertical else [280, 200, 60, 60])]
    else:
        # Stops 30pt before b, with no competing end box.
        line["bounds"][3 if vertical else 2] -= 30
    if arrow_at_start:
        line["startArrow"] = line.pop("endArrow")
    page = {"elements": [a, b, *extras, line]}
    source, target = ("b", "a") if arrow_at_start else ("a", "b")
    assert auto_connect(page) == [{"elementId": "repair", "from": source, "to": target}]
    routed, problems = route_page(page)
    assert routed == ["repair"] and problems == []
    assert not connector_issues(page, 1)


def test_suggested_far_end_is_not_automatically_confirmed_by_a_stub_near_its_source() -> None:
    # Actual 1pt points sit beside a, but the intended bounds stop 90pt before b.
    # A suggestion within the 120pt diagnostic range is not a <=40pt automatic snap.
    page = {"elements": [
        _box("a", [60, 200, 160, 60]), _box("b", [400, 200, 160, 60]),
        _line("far-stub", [220, 230, 90, 0], view_box=(90, 1)),
    ]}
    before = deepcopy(page)
    assert auto_connect(page) == []
    assert page == before
