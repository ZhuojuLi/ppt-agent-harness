"""An exported table can grow beyond its PPTD bounds: feedback must identify the source."""
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pptx import Presentation
from pptx.util import Pt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from test_edit_routes import _runtime

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.presentation import inspect_deck
from ppt_agent.storage import digest


def _grown_table(tmp_path, *, name="PPTD:t3:0") -> Any:
    """opt56 w2-cafe8: t3 declares 150pt, but six rows export at 184.8pt tall."""
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(960), Pt(540)
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Pt(18), Pt(30), Pt(400), Pt(40)).text = "原稿"
    original = tmp_path / "original.pptx"
    prs.save(original)
    runtime, state = _runtime(tmp_path, original)
    assert runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle",
                                             "reason": "保留原稿内容调整排版"})["ok"]
    convert_pptx(original, tmp_path / "deck")
    page = tmp_path / "deck/pages/01.page"
    page.write_text(yaml.safe_dump({"elements": [{"elementId": "t3", "elementType": "table",
        "bounds": [18, 356, 460, 150], "columnWidths": [.25] * 4, "rowHeights": [1 / 6] * 6,
        "rows": [[{"text": "客群", "fontSize": 12}] * 4 for _ in range(6)]}]}, allow_unicode=True))
    table = slide.shapes.add_table(6, 4, Pt(18), Pt(356), Pt(460), Pt(150))
    table.name = name
    for row in table.table.rows:
        row.height = Pt(30.8)
        for cell in row.cells:
            cell.text = "客群"
    exported = tmp_path / "export.pptx"
    prs.save(exported)
    project = load_project(tmp_path / "deck")
    state["export_revisions"] = {digest(exported): {
        "project": str(project.root), "revision": runtime._project_revision(project.root),
        "shared_revision": runtime._project_revision(project.root, include_pages=False),
        "pages": {str(p): digest(p) for _, p, _ in project.pages}}}
    return runtime, state, exported, page


def test_grown_table_feedback_names_file_actual_bounds_and_applicable_fix(tmp_path) -> None:
    runtime, _, exported, _ = _grown_table(tmp_path)
    report = runtime._inspect(exported)
    assert not report["ok"]
    issue, = report["issues"]
    assert issue["file"] == "deck/pages/01.page"
    assert issue["elementId"] == "t3"
    assert issue["bounds"] == [18, 356, 460, 150]
    assert issue["actual_bounds"] == pytest.approx([18, 356, 460, 184.8], abs=.001)
    assert issue["overflow_pt"] == {"left": 0, "top": 0, "right": 0, "bottom": .8}
    assert "row" in issue["hint"].lower()
    fix = issue["suggested_patch"]
    assert fix["path"] == "deck/pages/01.page"
    update, = fix["updates"]
    assert update["elementId"] == "t3"
    assert update["bounds"][1] + issue["actual_bounds"][3] <= 539
    assert update["bounds"][2:] == [460, 150]  # Translation, no font or content changes.
    assert runtime.execute("patch_pptd", fix)["ok"]


def test_render_and_deliver_both_expose_the_blocking_element(tmp_path, monkeypatch) -> None:
    import ppt_agent.tools as module
    runtime, _, exported, _ = _grown_table(tmp_path)
    monkeypatch.setattr(module, "render_pptd_project", lambda *args, **kwargs: {"ok": True, "pptx": str(exported)})
    result = runtime.render_pptd("deck")
    assert not result["ok"] and result["stage"] == "pptx_inspect"
    assert result["issues"][0]["elementId"] == "t3"
    assert result["issue_count"] == 1
    assert result["deliver_blocked_by"]
    with pytest.raises(ValueError, match=r"deck/pages/01.page") as error:
        runtime.deliver("export.pptx", [], "", [])
    assert "actual_bounds" in str(error.value) and "t3" in str(error.value)


@pytest.mark.parametrize("case", ["stale_project", "unregistered_export", "untagged_shape"])
def test_unreliable_source_never_gets_an_executable_patch(tmp_path, case) -> None:
    runtime, state, exported, page = _grown_table(tmp_path, name="Table 2" if case == "untagged_shape" else "PPTD:t3:0")
    if case == "stale_project":
        page.write_text(page.read_text() + "\n# edited after export\n")
    elif case == "unregistered_export":
        state.pop("export_revisions")
    issue, = runtime._inspect(exported)["issues"]
    assert "suggested_patch" not in issue
    assert issue["actual_bounds"] == pytest.approx([18, 356, 460, 184.8], abs=.001)


def test_creation_inspect_feedback_is_unchanged(tmp_path) -> None:
    runtime, state, exported, _ = _grown_table(tmp_path)
    state.pop("editing")
    assert runtime._inspect(exported) == inspect_deck(exported)
