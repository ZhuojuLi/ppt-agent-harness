"""Section kickers, dates and ratios must not be mistaken for slide counters."""
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))
from test_deck_init import _fill_placeholders

from ppt_agent.deck_init import init_deck
from ppt_agent.pptd import check, render_project
from ppt_agent.pptd_backend.pptd import check_project, load_project
from ppt_agent.pptd_backend.render import render


def _project(tmp_path, text) -> Any:
    folder = tmp_path / "deck"
    init_deck(folder, "测试", [{"type": "content", "title": "A"}, {"type": "content", "title": "B"}])
    _fill_placeholders(folder)
    path = sorted((folder / "pages").glob("*.page"))[1]
    page = yaml.safe_load(path.read_text(encoding="utf-8"))
    page["elements"].append({"elementId": "extra-label", "elementType": "text", "bounds": [400, 474, 500, 24],
                             "content": {"text": text, "fontSize": 14, "color": "#333333"}})
    path.write_text(yaml.safe_dump(page, allow_unicode=True), encoding="utf-8")
    return folder


def _issues(tmp_path, text, *, page_labels_only=True) -> set[Any]:
    folder = _project(tmp_path, text)
    return {i["code"] for i in check(folder, page_labels_only=page_labels_only)["issues"]
            if i["code"].startswith("page_")}


@pytest.mark.parametrize("text", ["08 / 90-DAY MODEL", "复盘日期 7/30/90 天", "参考比例 8 / 90", "2026/10/28"])
def test_inline_numbers_are_not_page_labels(tmp_path, text) -> None:
    assert not _issues(tmp_path, text)


@pytest.mark.parametrize("text", ["02 / 02", "Page 2 / 2", "第 2 / 2 页"])
def test_valid_whole_element_page_labels_pass(tmp_path, text) -> None:
    assert not _issues(tmp_path, text)


def test_wrong_total_or_current_page_still_fails(tmp_path) -> None:
    assert _issues(tmp_path, "01 / 12") == {"page_total_mismatch", "page_number_mismatch"}


def test_creation_default_keeps_historical_inline_ratio_findings(tmp_path) -> None:
    folder = _project(tmp_path, "08 / 90-DAY MODEL")
    # v2: creation default also uses page_labels_only=True so inline ratios like "08 / 90-DAY MODEL" are not false errors
    assert not [i for i in check(folder)["issues"] if i["code"].startswith("page_")]
    assert not [i for i in check(folder, editing=False, page_labels_only=True)["issues"]
                if i["code"].startswith("page_")]


def test_edit_label_semantics_propagate_through_both_render_checks(tmp_path) -> None:
    folder = _project(tmp_path, "08 / 90-DAY MODEL")
    project = load_project(folder)
    assert any(i["code"] == "page_total_mismatch" for i in check_project(project)["issues"])
    assert not [i for i in check_project(project, page_labels_only=True)["issues"]
                if i["code"].startswith("page_")]
    assert render_project(folder, tmp_path / "default")["ok"]
    assert render_project(folder, tmp_path / "editing", page_labels_only=True)["ok"]
    # Empty ignore_codes makes the backend's page-counter check blocking when page_labels_only=False.
    with pytest.raises(ValueError, match="PPTD check failed"):
        render(project, str(tmp_path / "legacy.pptx"), ignore_codes=set())
    assert render(project, str(tmp_path / "editing.pptx"), ignore_codes=set(), page_labels_only=True)["ok"]


def test_edit_tools_use_page_label_semantics_even_for_rebuild(tmp_path, monkeypatch) -> None:
    from test_edit_routes import _deck, _runtime

    import ppt_agent.tools as tool_module

    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=2))
    folder = _project(tmp_path, "08 / 90-DAY MODEL")
    creation = runtime.execute("check_pptd", {"path": str(folder)})
    assert not [i for i in creation["issues"] if i["code"].startswith("page_")]
    state["editing"] = {"policy": "restyle", "approach": "rebuild", "target_pages": 2}
    edited = runtime.execute("check_pptd", {"path": str(folder)})
    assert not [i for i in edited["issues"] if i["code"].startswith("page_")]
    seen = []
    def fake_render(*args, **kwargs) -> dict[str, Any]:
        seen.append(kwargs)
        return {"ok": False, "stage": "test"}
    monkeypatch.setattr(tool_module, "render_pptd_project", fake_render)
    runtime.execute("render_pptd", {"path": str(folder)})
    assert seen[-1]["page_labels_only"] is True and seen[-1]["editing"] is False
    state.pop("editing")
    runtime.execute("render_pptd", {"path": str(folder)})
    assert seen[-1]["page_labels_only"] is True and seen[-1]["editing"] is False


def test_import_baseline_enables_edit_page_labels_only(tmp_path, monkeypatch) -> None:
    from test_edit_routes import _deck, _runtime

    import ppt_agent.tools as tool_module

    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=2))
    calls = []
    def fake_render(*args, **kwargs) -> dict[str, Any]:
        calls.append(kwargs)
        return {"ok": False, "stage": "test"}
    monkeypatch.setattr(tool_module, "render_pptd_project", fake_render)
    assert runtime.execute("import_pptx", {"path": "inputs/reference.pptx", "output": "creation"})["ok"]
    assert calls == []
    state["editing"] = {"policy": "restyle", "approach": "rebuild"}
    assert runtime.execute("import_pptx", {"path": "inputs/reference.pptx", "output": "editing"})["ok"]
    assert calls == [{"editing": True, "page_labels_only": True}]
