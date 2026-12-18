"""A failed text enlargement must never make an existing font smaller.

opt56 w1-weekend20 t23 reported a 14pt paragraph as "enlarged" to 13.5pt:
two whole-page 1pt backoffs crossed its original size while a 13pt neighbour
remained larger. The fitting pass must restore the whole affected family.
"""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent import fit_text, render_checks, tools


def test_failed_enlargement_restores_family_without_shrinking_other_runs(tmp_path, monkeypatch) -> None:
    project = tmp_path / "deck"
    project.mkdir()
    names = ["01.page", "02.page", "03.page"]
    (project / "deck.pptd").write_text(yaml.safe_dump({"pages": names}))
    pages = [
        {"elements": []},
        {"elements": [
            {"elementId": "a", "elementType": "text", "bounds": [40, 100, 400, 200],
             "content": {"text": "larger paragraph", "fontSize": 14}},
            {"elementId": "b", "elementType": "text", "bounds": [500, 100, 400, 200],
             "content": {"text": "smaller paragraph", "fontSize": 13}}]},
        {"elements": [
            {"elementId": "c", "elementType": "text", "bounds": [40, 100, 400, 200],
             "content": {"text": "an independent page", "fontSize": 12}}]},
    ]
    for name, page in zip(names, pages):
        (project / name).write_text(yaml.safe_dump(page))
    source = tmp_path / "original"
    source.mkdir()
    (source / "deck.pptd").write_text("pages: []\n")
    pdf = tmp_path / "render.pdf"
    pdf.touch()
    monkeypatch.setattr(tools, "load_project", lambda path: SimpleNamespace(root=path))

    def lines(_) -> list[Any]:
        current = fit_text.load_pages(project)[1]
        a, b = current[1]["elements"]
        # The real viewer may add a wrapped line when enlarged; the bottom line
        # remains owned by this frame but exceeds its lower edge by 2pt.
        bottom = 302 if a["content"]["fontSize"] > 14 else 216
        return [[], [{"box": (40, bottom - 20, 440, bottom)},
                     {"box": (500, 190, 900, 208)}],
                [{"box": (40, 140, 440, 160)}]]

    monkeypatch.setattr(render_checks, "rendered_lines", lines)
    state = {"assemble_source": str(source), "ready_renders": 2}
    accepted = {"content_and_layout_checks_pass": True}
    result = {"ok": True, "acceptance": accepted, "render": {"pdf": str(pdf)}}
    rendered_sizes = []

    def render(_) -> Any:
        rendered_sizes.append([[fit_text._sizes(e["content"]) for e in page["elements"]]
                               for page in fit_text.load_pages(project)[1]])
        return json.loads(json.dumps(result))

    runtime = SimpleNamespace(state=state, path=lambda name: tmp_path / name, render_pptd=render)
    out = tools.ToolRuntime._fit_text(runtime, "deck", result)
    final = fit_text.load_pages(project)[1]
    assert [e["content"]["fontSize"] for e in final[1]["elements"]] == [14, 13]
    assert final[2]["elements"][0]["content"]["fontSize"] == 16
    assert all(sizes[1][0][0] >= 14 and sizes[1][1][0] >= 13 for sizes in rendered_sizes)
    assert out["text_fit"]["restored"] == 2
    assert {item["elementId"] for item in out["text_fit"]["enlarged"]} == {"c"}
    assert state == {"assemble_source": str(source), "ready_renders": 2}


def test_backoff_checks_every_run_and_restores_exact_content(tmp_path) -> None:
    """A smaller emphasis run is also protected, not only the body size."""
    page = tmp_path / "01.page"
    original = {"text": "body and emphasis", "fontSize": 14,
                "paragraphs": [{"runs": [{"text": "body", "fontSize": 14},
                                          {"text": "emphasis", "fontSize": 10.2}]}]}
    enlarged = json.loads(json.dumps(original))
    fit_text._scale(enlarged, 1.08)
    page.write_text(yaml.safe_dump({"elements": [{"elementId": "a", "content": enlarged}]}))
    restored = fit_text.backoff([page], {(1, "a"): original}, [(1, "a")])
    assert restored == [(1, "a")]
    assert yaml.safe_load(page.read_text())["elements"][0]["content"] == original
