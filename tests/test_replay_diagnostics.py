"""Replay diagnostics must expose nested renderer failures without inventing repeats."""
import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from case_trail import gist_result
from replay_metrics import case_metrics, main

ISSUE = {"code": "out_of_bounds", "page": 1, "shape": 12}


def _log(path, results) -> Any:
    path.write_text("\n".join(json.dumps({"event": "tool_finished", "case_id": "w2-cafe8",
                                         "tool": tool, "result": result}) for tool, result in results))
    return path


@pytest.mark.parametrize("container", ["check", "content_check", "inspect", "pptx_inspect"])
def test_trail_reports_nested_check_failures(container) -> None:
    text = gist_result("render_pptd", {"ok": False, container: {"issues": [ISSUE]}})
    assert "'out_of_bounds': 1" in text and "n=1 " in text


def test_trail_reports_visible_text_blocking_and_deduplicates_copies() -> None:
    overflow = {"code": "text_overflow", "page": 2, "elementId": "body"}
    result = {"ok": False, "check": {"issues": [overflow]},
              "content_check": {"output_page_issues": [{**overflow, "hint": "Move this text."}]},
              "attention": {"visible_text_blocking": [overflow, ISSUE, "[4 more items]"]}}
    text = gist_result("render_pptd", result)
    assert "'out_of_bounds': 1" in text and "'text_overflow': 1" in text and "n=2 " in text


def test_same_render_failure_survives_intervening_content_checks(tmp_path) -> None:
    failed = {"ok": False, "stage": "pptx_inspect", "inspect": {"issues": [ISSUE]}}
    log = _log(tmp_path / "events.log", [
        ("render_pptd", failed), ("check_edit_content", {"ok": True, "issues": []}),
        ("render_pptx", {"ok": True}),  # Looking at a PPTX does not run the PPTD export checks.
        ("render_pptd", failed), ("render_pptd", failed),
    ])
    assert case_metrics(log, "w2")["cafe8"]["same_issue_repeats"] == 2


@pytest.mark.parametrize("other", [{**ISSUE, "page": 2}, {**ISSUE, "shape": 13}])
def test_same_code_on_different_objects_is_not_a_repeat(tmp_path, other) -> None:
    log = _log(tmp_path / "events.log", [
        ("render_pptd", {"ok": False, "issues": [ISSUE]}),
        ("render_pptd", {"ok": False, "issues": [other]}),
    ])
    assert case_metrics(log, "w2")["cafe8"]["same_issue_repeats"] == 0


def test_successful_render_breaks_the_repeat_sequence(tmp_path) -> None:
    failed = {"ok": False, "inspect": {"issues": [ISSUE]}}
    log = _log(tmp_path / "events.log", [
        ("render_pptd", failed), ("render_pptd", {"ok": True}), ("render_pptd", failed),
    ])
    assert case_metrics(log, "w2")["cafe8"]["same_issue_repeats"] == 0


@pytest.mark.parametrize("level", ["warning", "warn"])
def test_repeated_warning_is_visible_but_not_counted_as_rework(tmp_path, level) -> None:
    warning = {**ISSUE, "level": level, "reason": "Unchanged source decoration"}
    passed = {"ok": True, "acceptance": {"passed": True}, "pptx_inspect": {"issues": [warning]}}
    log = _log(tmp_path / "events.log", [("render_pptd", passed), ("render_pptd", passed)])
    assert "'out_of_bounds': 1" in gist_result("render_pptd", passed)
    assert case_metrics(log, "w2")["cafe8"]["same_issue_repeats"] == 0


def test_changing_warnings_do_not_hide_repeated_blocking_issue(tmp_path) -> None:
    failed = {"ok": False, "inspect": {"issues": [ISSUE]}}
    with_warning = {"ok": False, "inspect": {"issues": [ISSUE,
        {"code": "out_of_bounds", "page": 3, "shape": 5, "level": "warning"}]}}
    log = _log(tmp_path / "events.log", [("render_pptd", failed), ("render_pptd", with_warning)])
    assert case_metrics(log, "w2")["cafe8"]["same_issue_repeats"] == 1


def test_separate_report_destination_preserves_historical_metrics(tmp_path) -> None:
    run = tmp_path / "old-run"
    (run / "w2").mkdir(parents=True)
    _log(run / "w2/docker-stdout.log", [("render_pptd", {"ok": False, "inspect": {"issues": [ISSUE]}})])
    (run / "metrics.json").write_text("historical metrics")
    output = tmp_path / "analysis"
    main(run, output)
    assert (run / "metrics.json").read_text() == "historical metrics"
    assert json.loads((output / "metrics.json").read_text())[0]["tool_errors"] == 1
    assert (output / "metrics.md").exists()
