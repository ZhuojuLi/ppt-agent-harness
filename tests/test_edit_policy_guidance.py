"""The model's edit instructions follow the configured policy, including optional shrink accounting."""
import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from test_edit_routes import _deck, _runtime

from ppt_agent.agent import active_tools, system_prompt
from ppt_agent.edit_policy import edit_guidance
from ppt_agent.tools import TOOL_SCHEMAS, ToolRuntime


def _state(policy, mode=None) -> dict[str, Any]:
    return {"editing": {"policy": policy, "approach": "keep_layout"},
            "edit_volume": {"mode": mode} if mode else {}}


def test_shrink_prompt_does_not_teach_superseded_line_accounting() -> None:
    prompt = system_prompt(_state("shrink", "shrink"))
    assert "No line-by-line record_changes or review_content paperwork is required" in prompt
    assert "flowcharts" in prompt
    assert "little text merges verbatim" not in prompt
    assert "review_content is required only for expand/shrink/rewrite" not in prompt
    assert "New source associations, deletions, ambiguous spans or multi-page rewrites still require record_changes" not in prompt


@pytest.mark.parametrize("policy", ["restyle", "expand", "shrink", "rewrite"])
def test_successful_content_check_only_requires_review_for_expand_and_rewrite(tmp_path, policy) -> None:
    runtime = ToolRuntime.__new__(ToolRuntime)
    runtime.workspace, runtime.state = tmp_path, _state(policy)
    result = runtime._content_feedback({"ok": True, "issues": []}, tmp_path / "unused.pptx")
    assert "visually inspect" in result["next"]
    assert "Record review_content" not in result["next"]


def test_configure_shrink_and_prompt_share_accounting_guidance(tmp_path) -> None:
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "source.pptx"))
    result = runtime.configure_edit("inputs/reference.pptx", "压到两页", policy="shrink", target_pages=2)
    assert result["guide"] == "references/shrink.md"
    assert "volume_plan" not in result
    assert "No line-by-line record_changes" in result["guidance"]
    assert result["guidance"] in system_prompt(state)


def test_topic_expand_prompt_does_not_require_line_by_line_rewrite_registration() -> None:
    prompt = system_prompt(_state("expand", "restructure"))
    assert "No line-by-line record_changes" in prompt
    assert "assemble_pages is optional" in prompt
    assert "For shrink/" not in prompt


def test_shrink_tool_descriptions_are_optional_without_mutating_shared_schemas() -> None:
    before = json.dumps(TOOL_SCHEMAS, sort_keys=True)
    descriptions = {s["function"]["name"]: s["function"]["description"]
                    for s in active_tools(_state("shrink", "shrink"))}
    assert "optional" in descriptions["record_changes"].lower()
    assert "optional" in descriptions["review_content"].lower()
    assert json.dumps(TOOL_SCHEMAS, sort_keys=True) == before


def test_unmatched_shrink_registration_does_not_start_a_required_retry_loop(tmp_path) -> None:
    runtime, _ = _runtime(tmp_path, _deck(tmp_path / "source.pptx"))
    runtime.configure_edit("inputs/reference.pptx", "压到两页", policy="shrink", target_pages=2)
    page_map = {"1": [1], "2": [2], "3": [2], "4": [2]}
    (tmp_path / "map.json").write_text(json.dumps({"page_map": page_map, "notes_map": page_map, "changes": {}}))
    runtime.set_content_map("map.json")
    result = runtime.record_changes([{"source": "not in this source", "source_page": 2,
                                      "action": "omit", "reason": "省略细节"}])
    assert not result["ok"] and result["problems"]
    assert "No line-by-line record_changes" in result["next"] and "retry" not in result["next"]
    assert "No line-by-line record_changes" in result["note"]


def test_enrich_accounting_does_not_offer_omissions() -> None:
    state = _state("expand", "enrich")
    for text in (system_prompt(state), edit_guidance(state).accounting, edit_guidance(state).feedback):
        assert "an omission needs" not in text
    assert "No line-by-line record_changes" in edit_guidance(_state("rewrite")).accounting


@pytest.mark.parametrize("policy", ["shrink", "rewrite"])
def test_wildcard_long_lines_only_require_individual_registration_outside_shrink(tmp_path, monkeypatch, policy) -> None:
    runtime = ToolRuntime.__new__(ToolRuntime)
    runtime.workspace, runtime.state = tmp_path, _state(policy)
    rendered = tmp_path / "rendered.pptx"
    rendered.touch()
    runtime.state["last_edit_pptx"] = str(rendered)
    runtime.state["editing"].update(original="source.pptx", target_pages=2)
    atoms = [{"id": "p2.o1.text", "kind": "text", "value": "A longer source sentence that the wildcard leaves alone."},
             {"id": "p2.o2.text", "kind": "text", "value": "Section 2"}]
    monkeypatch.setattr("ppt_agent.tools.compare_mapped", lambda *args: {
        "issues": [], "not_carried_over": [
            {"id": atom["id"], "source_page": 2, "code": "unaccounted_source_content"} for atom in atoms]})
    problems = []
    expanded = runtime._expand_wildcards(
        [{"source": "*", "source_page": 2, "action": "omit", "reason": "省略重复项"}], {}, atoms, problems)
    assert [entry["source"] for entry in expanded] == ["p2.o2.text"]
    assert problems[0]["not_included"] == [atoms[0]["value"][:40]]
    if policy == "shrink":
        assert "quote each" not in problems[0]["error"]
        assert "No line-by-line record_changes" in problems[0]["error"]
    else:
        assert "quote each" in problems[0]["error"]
