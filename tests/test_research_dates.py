import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pptx import Presentation
from pptx.util import Inches

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent import tools as tools_module
from ppt_agent import web_search as websearch
from ppt_agent.presentation import access_date_issues
from ppt_agent.tools import ToolRuntime


class FixedDate:
    @classmethod
    def today(cls) -> Any:
        return SimpleNamespace(isoformat=lambda: "2026-11-03")


def runtime(tmp_path, state=None) -> Any:
    return ToolRuntime(tmp_path, SimpleNamespace(api_key=None), state if state is not None else {}, None, None)


def test_search_records_real_access_date_without_changing_publication_dates(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", "business-stage")
    monkeypatch.setattr(tools_module, "date", FixedDate)
    monkeypatch.setattr(websearch, "raw_search", lambda *args: [{
        "title": "报道", "url": "https://example.com/report", "date": "2026-08-25", "content": "正文"
    }])
    state = {}
    result = runtime(tmp_path, state).execute("web_search", {"query": "平台"})
    assert result["ok"] and result["accessed"] == "2026-11-03"
    assert result["results"][0]["date"] == "2026-08-25"
    assert state["research_accesses"] == [{"accessed": "2026-11-03", "kind": "search",
                                           "url": "https://example.com/report"}]
    saved = json.loads((tmp_path / result["full_results"]).read_text())
    assert saved["accessed"] == "2026-11-03"


def test_fetch_page_and_image_record_actual_call_dates(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", "business-stage")
    monkeypatch.setattr(tools_module, "date", FixedDate)
    monkeypatch.setattr(websearch, "fetch_page", lambda url: {
        "kind": "page", "url": url, "title": "官网", "description": "", "text": "正文", "links": [], "images": []
    })
    state = {}
    result = runtime(tmp_path, state).execute("fetch_url", {"url": "https://example.com"})
    assert result["accessed"] == "2026-11-03"
    assert state["research_accesses"][-1] == {"accessed": "2026-11-03", "kind": "fetch_page",
                                               "url": "https://example.com"}
    assert "accessed 2026-11-03" in (tmp_path / result["saved_text"]).read_text()

    monkeypatch.setattr(websearch, "fetch_page", lambda url: {"kind": "image", "url": url, "data": b"image"})
    def save_image(data, target, stem) -> dict[str, Any]:
        target.mkdir(parents=True, exist_ok=True)
        path = target / "photo.jpg"
        path.write_bytes(data)
        return {"path": path, "width": 100, "height": 80}
    monkeypatch.setattr(websearch, "save_image_bytes", save_image)
    image = runtime(tmp_path, state).execute("fetch_url", {"url": "https://example.com/photo.jpg", "save_dir": "deck/media"})
    assert image["ok"] and image["accessed"] == "2026-11-03"
    assert state["research_accesses"][-1] == {"accessed": "2026-11-03", "kind": "fetch_image",
                                               "url": "https://example.com/photo.jpg"}


def make_deck(path, texts, state=None) -> Any:
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    for index, text in enumerate(texts):
        shape = slide.shapes.add_textbox(Inches(0.5), Inches(0.5 + index), Inches(8), Inches(0.6))
        shape.text = text
    deck.save(path)
    return runtime(path.parent, state)._inspect(path)


def test_pptx_flags_explicit_access_date_conflicts_with_page_and_shape(tmp_path) -> None:
    report = make_deck(tmp_path / "bad.pptx", ["来源：官网，2026-12 访问", "访问日期：2025-11"],
                       {"research_accesses": [{"accessed": "2026-11-02"}]})
    assert not report["ok"]
    issues = [i for i in report["issues"] if i["code"].startswith("access_date")]
    assert [i["code"] for i in issues] == ["access_date_mismatch", "access_date_mismatch"]
    assert issues[0]["page"] == 1 and issues[0]["shape"]
    assert "2026-11-02" in issues[0]["detail"]


def test_pptx_access_date_check_respects_roles_precision_and_ledger(tmp_path) -> None:
    report = make_deck(tmp_path / "good.pptx", [
        "报道发布于 2025-11；官网 2026-11 访问",
        "HA 2026.10 版本；访问日期：2026-11-02",
        "实验周期 2025-09~11；下一步 2026-12",
        "访问时间：本会话",
    ])
    issues = access_date_issues(report, [{"accessed": "2026-11-02"}, {"accessed": "2026-11-03"}])
    assert [i["code"] for i in issues] == ["access_date_imprecise"]
    assert issues[0]["level"] == "warning"


def test_pptx_access_date_check_skips_decks_without_research_ledger(tmp_path) -> None:
    report = make_deck(tmp_path / "plain.pptx", ["来源：官网，2025-11 访问"])
    assert access_date_issues(report, []) == []


def test_default_research_results_stay_frozen_without_style_packs(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("PPT_STYLE_PACKS", raising=False)
    monkeypatch.setattr(tools_module, "date", FixedDate)
    monkeypatch.setattr(websearch, "raw_search", lambda *args: [{
        "title": "报道", "url": "https://example.com/report", "date": "2026-08-25", "content": "正文"
    }])
    state = {}
    result = runtime(tmp_path, state).execute("web_search", {"query": "平台"})
    assert result["ok"] and "accessed" not in result and "research_accesses" not in state
