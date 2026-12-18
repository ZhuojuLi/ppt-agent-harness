import copy
from typing import Any

import pytest
from ppt_optimizer.selection import compare_trials, summarize


def trial(verdict="fail") -> dict[str, Any]:
    return {"task_id": "t", "repeat_id": 1, "logical_sha256": "case", "evaluator_sha256": "eval",
            "evaluation_config_sha256": "config", "generation_protocol_sha256": "protocol",
            "generation_status": "normal", "evaluation_status": "complete", "integrity_ok": True,
            "checks": {"required": {"verdict": verdict, "critical": True}}}


def test_verified_improvement_is_accepted_for_different_artifact_paths() -> None:
    a, b = trial(), trial("pass")
    a["directory"], b["directory"] = "baseline/location", "candidate/location"
    assert compare_trials([a], [b])["decision"] == "observed_improvement"


@pytest.mark.parametrize("field,value", [("evaluation_status", "partial"), ("integrity_ok", False),
                                       ("generation_status", "degraded"), ("evaluator_sha256", "different"),
                                       ("logical_sha256", "different"), ("generation_protocol_sha256", "different")])
def test_missing_evidence_or_changed_protocol_blocks_promotion(field, value) -> None:
    b = trial("pass")
    b[field] = value
    assert compare_trials([trial()], [b])["decision"] == "inconclusive"


def test_regression_is_not_hidden_by_more_improvements() -> None:
    a, b = trial(), trial("pass")
    a["checks"]["other"] = {"verdict": "pass", "critical": False}
    b["checks"]["other"] = {"verdict": "fail", "critical": False}
    assert compare_trials([a], [b])["decision"] == "observed_regression"


def test_partial_task_coverage_is_not_a_win() -> None:
    a = trial()
    other = copy.deepcopy(a)
    other["repeat_id"] = 2
    assert compare_trials([a, other], [trial("pass")])["decision"] == "inconclusive"


def test_degraded_baseline_can_be_improved_by_normal_candidate() -> None:
    a, b = trial("pass"), trial("pass")
    a["generation_status"] = "degraded"
    assert compare_trials([a], [b])["decision"] == "observed_improvement"


def test_failed_attempts_remain_in_success_denominator() -> None:
    a, b = trial("pass"), trial("pass")
    a["quality_decision"] = "eligible"
    b["generation_status"] = "error"
    assert summarize([a, b])["attempt_success_rate"] == .5


@pytest.mark.parametrize('field,value', [('audit_status', 'error'), ('audit_status', 'partial'),
                                       ('quality_decision', 'needs_review'), ('blocking_findings', ['F001'])])
def test_open_severe_findings_and_audit_failure_prevent_promotion(field, value) -> None:
    candidate = trial('pass')
    candidate[field] = value
    assert compare_trials([trial()], [candidate])['decision'] == 'inconclusive'


def test_partial_usage_is_not_a_complete_token_bill() -> None:
    a, b = trial('pass'), trial('pass')
    a['generation_usage'] = {'known_total_tokens': 100, 'completeness': 'complete'}
    b['generation_usage'] = {'known_total_tokens': 30, 'completeness': 'partial'}
    summary = summarize([a, b])
    assert summary['generation_known_tokens'] == 130 and summary['generation_tokens'] is None
    b['generation_usage']['completeness'] = 'complete'
    assert summarize([a, b])['generation_tokens'] == 130
