from typing import Any

import pytest
from ppt_eval.judge import validate_response, validated_bundle

CRITERIA = [{"id": "grounded", "dimension": "source_fidelity", "method": "judge_content", "critical": True}]
SLIDES = [{"page": 1, "text": "华东：4.21亿元"}]
SOURCE = "华东销售额4.21亿元。"


def valid_response() -> dict[str, Any]:
    return {"verdicts": [{"id": "grounded", "verdict": "pass", "page": 1, "evidence": "华东：4.21亿元", "source_evidence": "华东销售额4.21亿元", "reason": "地区和指标一致"}], "findings": []}


def test_anchored_quote_and_source_line() -> None:
    checks, _ = validate_response(valid_response(), CRITERIA, SLIDES, SOURCE)
    assert checks[0]["evidence"][0]["source_line"] == 1


@pytest.mark.parametrize("field,value", [
    ("id", "invented"), ("page", 2), ("page", True),
    ("evidence", "虚构引文"), ("source_evidence", "虚构来源"),
    ("source_evidence", ""), ("verdict", "approved"), ("reason", ""),
])
def test_rejects_fabricated_or_invalid_evidence(field, value) -> None:
    obj = valid_response()
    obj["verdicts"][0][field] = value
    with pytest.raises(ValueError):
        validate_response(obj, CRITERIA, SLIDES, SOURCE)


def test_duplicate_and_missing_criteria_rejected() -> None:
    for rows in ([], valid_response()["verdicts"] * 2):
        with pytest.raises(ValueError):
            validate_response({"verdicts": rows}, CRITERIA, SLIDES, SOURCE)


def test_judge_cannot_opt_out_of_criterion() -> None:
    obj = valid_response()
    obj["verdicts"][0].update(verdict="not_applicable", page=None, evidence="", source_evidence="")
    checks, _ = validate_response(obj, CRITERIA, SLIDES, SOURCE)
    assert checks[0]["verdict"] == "unknown"


def test_visual_evidence_requires_actually_submitted_page() -> None:
    with pytest.raises(ValueError):
        validate_response(valid_response(), CRITERIA, SLIDES, SOURCE, visual=True, images={})


def test_open_discovery_requires_existing_location() -> None:
    obj = valid_response()
    obj["findings"] = [{"severity": "P0", "title": "错误", "page": 100, "evidence": "数据", "reason": "错误", "suggestion": "检查"}]
    checks, findings = validate_response(obj, CRITERIA, SLIDES, SOURCE)
    assert checks[0]["verdict"] == "pass"
    assert findings[0]["support"] == "rejected_model_output"


def test_keyed_verdicts_cannot_omit_expected_criterion() -> None:
    obj = valid_response()
    row = obj["verdicts"][0];row.pop("id")
    obj["verdicts"] = {"grounded": row}
    checks, _ = validate_response(obj, CRITERIA, SLIDES, SOURCE)
    assert checks[0]["id"] == "grounded"


def test_wrong_reference_cannot_be_rescued_by_plausible_quote() -> None:
    obj = valid_response()
    obj["verdicts"][0]["source_ref"] = "S999"
    with pytest.raises(ValueError):
        validate_response(obj, CRITERIA, SLIDES, SOURCE)


def test_bad_item_does_not_destroy_independent_valid_evidence() -> None:
    obj = valid_response()
    good = obj["verdicts"][0]
    bad = {**good, "id": "other", "source_ref": "S999"}
    obj["verdicts"] = [good, bad]
    criteria = [CRITERIA[0], {**CRITERIA[0], "id": "other"}]
    checks, _ = validated_bundle(obj, criteria, SLIDES, SOURCE)
    assert [r["verdict"] for r in checks] == ["pass", "error"]
