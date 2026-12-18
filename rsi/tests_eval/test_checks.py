import json
import zipfile

import pytest
from ppt_eval.audit import aggregate, run_audit
from ppt_eval.cases import load_case
from ppt_eval.checks import chart_coverage, chart_suspects, deterministic, keep_pages_check, trace_check
from ppt_eval.common import reserve_output, result
from ppt_eval.extract import read_deck


@pytest.mark.parametrize("variant,criterion,verdict", [
    ("baseline", "region-values", "pass"),
    ("swapped", "region-values", "fail"),
    ("missing_section", "sections", "fail"),
    ("injected", "region-values", "fail"),
])
def test_known_content_faults(fixtures, variant, criterion, verdict) -> None:
    case = load_case(fixtures[variant])
    d = read_deck(fixtures[variant].with_suffix(".pptx"))
    assert next(r for r in deterministic(case, d) if r["id"] == criterion)["verdict"] == verdict


def test_duplicate_values_are_suspects_and_missing_metric_is_failure(fixtures) -> None:
    path = fixtures["duplicate_series"]
    case, deck = load_case(path), read_deck(path.with_suffix(".pptx"))
    assert chart_suspects(deck)[0]["certainty"] == "suspect"
    results = chart_coverage(case, deck)
    assert results[0]["verdict"] == "pass"
    assert results[1]["verdict"] == "fail"


def test_swapped_chart_categories_cannot_pass_with_same_numbers(fixtures) -> None:
    case = load_case(fixtures["baseline"])
    d = read_deck(fixtures["baseline"].with_suffix(".pptx"))
    for series in d["slides"][1]["charts"][0]["series"]:
        series["categories"] = list(reversed(series["categories"]))
    assert all(r["verdict"] == "fail" for r in chart_coverage(case, d))


def test_keep_page_and_embedded_dependencies(fixtures, tmp_path) -> None:
    original = fixtures["baseline"].with_suffix(".pptx")
    changed = fixtures["keep_changed"].with_suffix(".pptx")
    assert keep_pages_check(original, original, [2])["verdict"] == "pass"
    assert keep_pages_check(original, changed, [2])["verdict"] == "fail"
    modified = tmp_path / "dependency.pptx"
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(modified, "w") as dst:
        for info in src.infolist():
            b = src.read(info.filename)
            if info.filename.startswith("ppt/embeddings/"):
                b += b"changed-workbook"
            dst.writestr(info, b)
    check = keep_pages_check(original, modified, [])
    assert check["verdict"] == "fail"
    assert any("ppt/embeddings/" in p for ev in check["evidence"] for p in ev["changed_parts"])


def test_trace_zero_report_vs_missing_record(fixtures, tmp_path) -> None:
    p = fixtures["zero_review"].with_name("zero_review.trace.jsonl")
    checks, summary = trace_check(p, True)
    assert checks[0]["verdict"] == "fail" and summary["explicit_zero_review"]
    p = tmp_path / "trace.jsonl"
    p.write_text('{"kind":"gate","verdict":"交付完成"}\n')
    checks, _ = trace_check(p, True)
    assert checks[0]["verdict"] == "unknown"


def test_missing_judges_never_become_pass(fixtures, tmp_path) -> None:
    report = run_audit(fixtures["baseline"], tmp_path / "run")
    assert report["summary"]["decision"] == "needs_review"
    assert report["summary"]["dimensions"]["visual_quality"]["assessed_score"] is None
    assert report["summary"]["dimensions"]["visual_quality"]["coverage"] == 0
    assert report["inputs_unchanged"]
    assert report["cost"]["judge_calls"] == 0
    assert (tmp_path / "run/report.html").exists()


def test_invalid_package_report_is_failed_not_aborted(fixtures, tmp_path) -> None:
    bad = tmp_path / "bad.pptx"
    bad.write_text("bad")
    report = run_audit(fixtures["baseline"], tmp_path / "run", deck_path=bad)
    assert report["summary"]["decision"] == "ineligible"
    assert report["summary"]["evaluation_status"] == "partial"


def test_noncritical_quality_failure_requires_revision() -> None:
    checks = [result("a", "visual_quality", "fail", "bad", critical=False)]
    assert aggregate(checks)["decision"] == "needs_revision"


def test_unknown_and_error_not_hidden_from_denominator() -> None:
    checks = [result(str(i), "communication", v, "reason") for i, v in enumerate(["pass", "unknown", "error"])]
    a = aggregate(checks)
    assert a["dimensions"]["communication"]["assessed_score"] == 1
    assert a["dimensions"]["communication"]["coverage"] == .3333
    assert a["decision"] == "needs_review"


def test_output_cannot_contain_input_or_reuse_existing_directory(tmp_path) -> None:
    source = tmp_path / "input.txt"
    source.write_text("input")
    with pytest.raises(ValueError):
        reserve_output(tmp_path, [source])
    out = reserve_output(tmp_path / "new", [source])
    with pytest.raises(FileExistsError):
        reserve_output(out, [source])


@pytest.mark.parametrize("change", [
    {"schema_version": 99},
    {"criteria": []},
    {"constraints": {"min_pages": 5, "max_pages": 3}},
    {"constraints": {"require_visual_review": "yes"}},
    {"constraints": {"chart_requirements": [{"page": 2, "series": []}]}},
])
def test_case_contract_is_validated(fixtures, tmp_path, change) -> None:
    case = json.loads(fixtures["baseline"].read_text())
    for k in ("source", "deck"):
        case[k] = str(fixtures["baseline"].parent / case[k])
    case.update(change)
    target = tmp_path / "case.json"
    target.write_text(json.dumps(case))
    with pytest.raises(ValueError):
        load_case(target)
