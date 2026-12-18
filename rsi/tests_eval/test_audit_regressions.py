import copy
import json
import zipfile

from ppt_eval.audit import run_audit
from ppt_eval.cases import load_case
from ppt_eval.checks import chart_coverage, keep_pages_check, trace_check
from ppt_eval.extract import read_deck
from ppt_eval.judge import validate_response


def test_any_vlm_event_is_not_proof_of_final_review(tmp_path) -> None:
    p = tmp_path / "trace.jsonl"
    p.write_text('{"kind":"vlm_call"}\n')
    checks, _ = trace_check(p, True, 3, "final-sha")
    assert checks[0]["verdict"] == "unknown"
    p.write_text(json.dumps({"kind": "vlm_call", "status": "completed", "deck_sha256": "other", "pages": [1, 2, 3]}) + "\n")
    assert trace_check(p, True, 3, "final-sha")[0][0]["verdict"] == "unknown"
    p.write_text(json.dumps({"kind": "vlm_call", "status": "completed", "deck_sha256": "final-sha", "pages": [1, 2, 3]}) + "\n")
    assert trace_check(p, True, 3, "final-sha")[0][0]["verdict"] == "pass"


def test_same_name_conflicting_series_cannot_hide_behind_valid_one(fixtures) -> None:
    case = load_case(fixtures["baseline"])
    d = read_deck(fixtures["baseline"].with_suffix(".pptx"))
    c = d["slides"][1]["charts"][0]
    s = copy.deepcopy(c["series"][0]);s["values"] = [999, 999]
    c["series"].append(s)
    assert chart_coverage(case, d)[0]["verdict"] == "fail"


def test_explicit_closed_series_contract_catches_extra_series(fixtures) -> None:
    case = load_case(fixtures["baseline"])
    case["constraints"]["chart_requirements"][0]["exhaustive"] = True
    d = read_deck(fixtures["baseline"].with_suffix(".pptx"))
    c = d["slides"][1]["charts"][0]
    s = copy.deepcopy(c["series"][0]);s["name"] = "unapproved"
    c["series"].append(s)
    assert chart_coverage(case, d)[-1]["verdict"] == "fail"


def test_keep_pages_detects_presentation_size_change(fixtures, tmp_path) -> None:
    original = fixtures["baseline"].with_suffix(".pptx")
    modified = tmp_path / "resized.pptx"
    with zipfile.ZipFile(original) as src, zipfile.ZipFile(modified, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "ppt/presentation.xml":
                from xml.etree import ElementTree as ET
                el = ET.fromstring(data)
                size = next(c for c in el if c.tag.endswith("}sldSz"))
                size.set("cx", str(int(size.get("cx")) // 2))
                data = ET.tostring(el)
            dst.writestr(info, data)
    r = keep_pages_check(original, modified, [2])
    assert r["verdict"] == "fail"
    assert all("__presentation_settings__" in e["changed_parts"] for e in r["evidence"])


def test_unparseable_original_produces_report_and_missing_check_error(fixtures, tmp_path) -> None:
    case = load_case(fixtures["baseline"])
    bad = tmp_path / "invalid.pptx";bad.write_text("bad")
    case["original"] = str(bad)
    case["constraints"]["changed_pages"] = [2]
    p = tmp_path / "case.json";p.write_text(json.dumps(case))
    r = run_audit(p, tmp_path / "out")
    assert (tmp_path / "out/report.json").exists()
    assert next(c for c in r["checks"] if c["id"] == "delivery.keep_pages")["verdict"] == "error"


def test_reference_ids_are_resolved_to_actual_source_lines() -> None:
    criteria = [{"id": "x", "dimension": "source_fidelity", "method": "judge_content"}]
    slides = [{"page": 1, "text": "华东4.21\n华南2.83"}]
    obj = {"verdicts": [{"id": "x", "verdict": "pass", "page": 1, "evidence_ref": "P1-L1~P1-L2", "source_ref": "S1~S2", "reason": "对应正确"}], "findings": []}
    checks, _ = validate_response(obj, criteria, slides, "华东4.21\n华南2.83")
    assert checks[0]["evidence"][0]["quote"] == "华东4.21\n华南2.83"
