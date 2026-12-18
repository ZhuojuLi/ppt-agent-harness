from __future__ import annotations

import copy
import json
import re
import time
from pathlib import Path
from typing import Any

from . import __version__
from .cases import load_case
from .checks import chart_coverage, chart_suspects, deterministic, keep_pages_check, trace_check
from .common import DIMENSIONS, digest, reserve_output, result, text_digest, write_json
from .editing import check_edit
from .evidence import collect_evidence, discover_artifacts
from .extract import read_deck
from .health import ToolProfiler, build_health, inspect_trace, operation_status, save_health
from .judge import judge_content, judge_visual
from .model import ModelClient, load_config
from .producer import inspect_run
from .render import render_deck
from .reviewer import reconcile, run_review


def aggregate(checks: list[dict]) -> dict:
    dimensions = {}
    for dimension in ("delivery", *DIMENSIONS):
        rows = [r for r in checks if r["dimension"] == dimension]
        counts = {key: sum(r["verdict"] == key for r in rows) for key in ("pass", "fail", "unknown", "error", "not_applicable")}
        assessed = counts["pass"] + counts["fail"]
        required = len(rows) - counts["not_applicable"]
        dimensions[dimension] = {**counts, "assessed_score": round(counts["pass"] / assessed, 4) if assessed else None,
                                 "coverage": round(assessed / required, 4) if required else None,
                                 "total": len(rows)}
    unresolved = [r["id"] for r in checks if r["verdict"] in {"unknown", "error"}]
    critical_fails = [r["id"] for r in checks if r["critical"] and r["verdict"] == "fail"]
    critical_unknown = [r["id"] for r in checks if r["critical"] and r["verdict"] in {"unknown", "error"}]
    decision = ("ineligible" if critical_fails else "needs_revision" if any(r["verdict"] == "fail" for r in checks)
                else "needs_review" if unresolved else "eligible")
    return {"decision": decision, "evaluation_status": "partial" if unresolved else "complete",
            "critical_failures": critical_fails, "critical_unresolved": critical_unknown,
            "unresolved": unresolved, "dimensions": dimensions,
            "note": "eligible 仅表示本次冻结评测标准已完成且关键项通过，不等同人工最终验收；单次结果不证明统计改进。"}


def layout_signals(deck: dict) -> dict:
    width, height = deck["size_emu"]
    footers, boxes = [], []
    for slide in deck["slides"]:
        visible = []
        for shape in slide["shapes"]:
            if shape["nested"] or None in shape["bounds_emu"]:
                continue
            x, y, w, h = shape["bounds_emu"]
            text = shape["text"].strip()
            if y > height * .85 and re.fullmatch(r"\d{1,3}(\s*/\s*\d{1,3})?", text):
                padded = text.startswith("0")
                footers.append({"page": slide["page"], "text": text, "format": f"{'zero_padded' if padded else 'plain'}-{'fraction' if '/' in text else 'single'}", "bounds_emu": shape["bounds_emu"]})
            if shape["kind"] in {"text", "table", "chart", "image"} and y >= height * .18 and y < height * .9 and w > 0 and h > 0:
                visible.append(shape["bounds_emu"])
        # Geometry only: not a 55%-occupancy quality gate and not actual ink area.
        boxes.append({"page": slide["page"], "body_content_boxes": len(visible),
                      "body_bbox_bottom_fraction": max((min(1., (y + h) / height) for x, y, w, h in visible), default=None)})
    return {"footer_candidates": footers, "footer_formats": sorted({r["format"] for r in footers}),
            "content_boxes": boxes,
            "note": "footer 格式差异和内容框几何只作观察信号，需结合页型和截图判断是否不一致或空洞。"}


def _director(client: ModelClient, report: dict) -> dict:
    if "director" not in client.config:
        return {"status": "not_run", "reason": "未启用总审模型"}
    prompt = {"query": report["case"]["query"], "summary": report["summary"],
              "findings": report["findings"], "checks": report["checks"]}
    system = ("你是 PPT 审计总监，只整理已经提供的证据，不发明新发现、不修文件。"
              "模型判断不是已验证事实，几何/重复系列疑点不直接定罪，日志不能证明未记录的根因。"
              "输出 JSON：{summary:中文简述, priorities:[{finding_id:已有发现id,action:建议}],"
              "unresolved:[待核实事项]}。优先级最多5项，引用已有finding id。")
    try:
        obj = client.call("director", system, json.dumps(prompt, ensure_ascii=False), label="director")
        ids = {f["id"] for f in report["findings"]}
        if not isinstance(obj.get("summary"), str) or not isinstance(obj.get("priorities"), list) or not isinstance(obj.get("unresolved"), list):
            raise ValueError("总审返回结构无效")
        if len(obj["priorities"]) > 5 or any(not isinstance(v, dict) or v.get("finding_id") not in ids or not isinstance(v.get("action"), str) for v in obj["priorities"]):
            raise ValueError("总审引用不存在的发现或超过预算")
        return {"status": "completed", **obj, "support": "model_synthesis"}
    except (RuntimeError, ValueError, KeyError, TypeError) as exc:
        return {"status": "error", "reason": str(exc)}


def _audit_original_deck(case: dict, path: Path, deck: dict, producer: dict | None, source: str, report: dict, context: dict, checks: list[dict], profiler: ToolProfiler, output: Path) -> str:
    if not case.get("original"):
        return source
    bounds = case["constraints"]
    try:
        original = profiler.invoke("pptx.extract", read_deck, Path(case["original"]), details={"input": "original"})
        write_json(output / "original.json", original)
        context["original_slides"] = [{"page": s["page"], "text": s["text"], "notes": s.get("notes", ""), "charts": s["charts"]} for s in original["slides"]]
        if not source:
            source = "\n\n".join(f"[原稿 P{s['page']}]\n{s['text']}\n[原稿 P{s['page']} 备注]\n{s.get('notes', '')}" for s in original["slides"])
            report["source"] = {"provided": True, "derived_from": "original_native_text"}
        if "changed_pages" in bounds:
            checks.append(profiler.invoke("ooxml.keep_pages", keep_pages_check, Path(case["original"]), path, bounds["changed_pages"]))
        edit_checks, edit_details = profiler.invoke("check.edit_preservation", check_edit, case, original, deck, producer)
        checks.extend(edit_checks)
        context["independent_edit_accounting"] = edit_details
        report["edit_accounting"] = edit_details
    except Exception as exc:  # noqa: BLE001
        checks.append(result("delivery.original_evidence", "delivery", "error", f"原稿核验失败：{type(exc).__name__}: {exc}", critical=True))
        context["original_error"] = str(exc)
    return source


def _finalize_reviews_and_findings(
    case: dict,
    deck: dict,
    source: str,
    context: dict,
    report: dict,
    bundle: dict,
    evidence: dict,
    reference_pages: list[Path],
    client: ModelClient,
    profiler: ToolProfiler,
    output: Path,
    event,
    review,
) -> None:
    checks = report["checks"]
    r = report["render"]
    rendered_pages = [Path(p) for p in r["pages"]] if r["status"] == "pass" else []
    event("content_audit")
    content_checks, content_findings = review("audit.content_review", judge_content, client, case, deck, source, context)
    checks.extend(content_checks)
    report["findings"].extend(content_findings)
    event("visual_audit")
    visual_checks, visual_findings = review("audit.visual_review", judge_visual, client, case, deck, rendered_pages, source, context, reference_pages)
    checks.extend(visual_checks)
    report["findings"].extend(visual_findings)
    for check in checks:
        if check["verdict"] == "fail":
            report["findings"].append({"title": check["id"], "severity": "P0" if check["critical"] else "P1",
                                       "support": "model_judgment" if check["method"].startswith("judge_") else "verified_check",
                                       "reason": check["reason"], "suggestion": "依据该项证据修订后复审", "evidence": check["evidence"]})
    report["findings"].sort(key=lambda f: (f["severity"], f["support"] == "suspect"))
    for i, finding in enumerate(report["findings"], 1):
        finding["id"] = f"F{i:03d}"
    report["initial_checks"] = copy.deepcopy(checks)
    report["initial_findings"] = copy.deepcopy(report["findings"])
    event("evidence_review")
    reviewed = profiler.invoke("audit.evidence_review", run_review, client, case, deck, source, report, bundle, evidence,
                               rendered_pages, kind="operation", classify=operation_status)
    reconcile(report, reviewed, evidence)
    if report.get("edit_accounting", {}).get("semantic_review_items"):
        meaning = [c for c in checks if c["method"] == "judge_content" and c["dimension"] == "source_fidelity"]
        verdict = ("fail" if any(c["verdict"] == "fail" for c in meaning) else
                   "pass" if meaning and all(c["verdict"] == "pass" for c in meaning) else "unknown")
        checks.append(result("edit.semantic_review", "source_fidelity", verdict,
                             "有改写或省略的映射需独立内容评委核对理由、语义、数字与来源；依据证据复核后的最终判定，生成端自查不能代替", critical=True))
    write_json(output / "cross-review.json", reviewed)
    if reviewed["status"] not in {"not_run"}:
        checks.append(result("delivery.evidence_review", "delivery", "pass" if reviewed["status"] == "completed" else "error",
                             f"证据复核 {reviewed['status']}；模式 {reviewed.get('mode')}，有效覆盖 {reviewed.get('covered_pages', [])}",
                             evidence=[{"unreviewed_pages": reviewed.get("unreviewed_pages", [])}]))
    report["summary"] = aggregate(checks)
    event("director")
    report["director"] = profiler.invoke("audit.director", _director, client, report, kind="operation", classify=operation_status)


def run_audit(case_path: Path, output: Path, *, deck_path: Path | None = None,
              config_path: Path | None = None, render: bool = False,
              render_reference: bool = False) -> dict:
    t0 = time.monotonic()
    case_path = case_path.resolve()
    case = load_case(case_path)
    path = (deck_path or Path(case.get("deck", ""))).resolve()
    if not path.is_file():
        raise ValueError("需要指定存在的 PPTX")
    config = load_config(config_path)
    producer = inspect_run(case, path)
    bundle = discover_artifacts(path, {**case, **({"artifact_dir": producer["workspace"]} if producer else {})},
                                project_roots=producer["project_roots"] if producer else ())
    producer_inputs = producer["inputs"] if producer else {}
    inputs = [case_path, path] + [Path(case[k]) for k in ("source", "original", "trace", "reference", "producer_result") if case.get(k)]
    if config_path:
        inputs.append(config_path)
    output = reserve_output(output, inputs + [Path(p) for p in {**bundle["inputs"], **producer_inputs}])
    (output / "judges").mkdir()

    def event(stage: str, **kw) -> None:
        with (output / "events.jsonl").open("a") as f:
            f.write(json.dumps({"t": round(time.monotonic() - t0, 3), "stage": stage, **kw}, ensure_ascii=False) + "\n")

    event("collect", path=str(path))
    source = Path(case["source"]).read_text(encoding="utf-8") if case.get("source") else ""
    provenance = {"eval_version": __version__, "case_path": str(case_path), "case_sha256": digest(case_path),
                  "inputs": {**{str(p): digest(p) for p in inputs}, **bundle["inputs"], **producer_inputs},
                  "config_sha256": digest(config_path) if config_path else None,
                  "evaluator_sha256": text_digest("".join(p.read_text() for p in sorted(Path(__file__).parent.glob("*.py")))),
                  "generator_model": case.get("generator_model"), "repeat_id": case.get("repeat_id"),
                  "seed": case.get("seed"), "chain_id": case.get("chain_id", "existing_artifact")}
    report = {"schema_version": 1, "run_id": output.name, "case": case, "deck_path": str(path),
              "provenance": provenance, "checks": [], "findings": [], "source": {"provided": bool(source)},
              "cost": {"generation_tokens": None, "generation_wall_s": None},
              "render": {"status": "unknown", "reason": "未启用独立渲染", "pages": []}}
    if producer:
        report["producer"] = {key: value for key, value in producer.items() if key not in ("inputs", "checks")}
        report["checks"].extend(producer["checks"])
        if producer.get("usage"):
            report["cost"].update(generation_tokens=producer["usage"]["total_tokens"], generation_usage=producer["usage"])
        report["cost"]["generation_wall_s"] = producer.get("duration_s")
    profiler = ToolProfiler(output / "tool-events.jsonl")
    client = ModelClient(config, output / "judges", profiler=profiler)
    write_json(output / "artifact-evidence.json", bundle)

    def review(name: str, fn, *args) -> Any:
        calls_before = len(client.calls)
        return profiler.invoke(name, fn, *args, kind="operation",
                               classify=lambda value: operation_status(value, model_attempted=len(client.calls) > calls_before))

    try:
        deck = profiler.invoke("pptx.extract", read_deck, path, details={"input": "final"})
        write_json(output / "deck.json", deck)
        report["deck_stats"] = {"page_count": deck["page_count"], **deck["stats"]}
        report["checks"].append(result("delivery.parse", "delivery", "pass", "PPTX 可被 python-pptx 解析（不代表可完整渲染）", critical=True))
    except Exception as exc:  # noqa: BLE001
        report["checks"].append(result("delivery.parse", "delivery", "fail", f"{type(exc).__name__}: {exc}", critical=True))
        for item in case["criteria"]:
            report["checks"].append(result(item["id"], item["dimension"], "unknown", "PPTX 无法解析，未评测", critical=item.get("critical", False), method=item["method"]))
        report["director"] = {"status": "not_run"}
        return _finish(report, output, client, t0, event)
    checks = report["checks"]
    event("evidence_verification")
    evidence_checks, evidence = profiler.invoke("evidence.verify", collect_evidence, case, deck, bundle)
    checks.extend(evidence_checks)
    report["evidence_verification"] = evidence
    write_json(output / "verified-evidence.json", evidence)
    bounds = case["constraints"]
    count_ok = bounds["min_pages"] <= deck["page_count"] <= bounds["max_pages"]
    checks.append(result("delivery.page_count", "delivery", "pass" if count_ok else "fail", f"实际 {deck['page_count']} 页，要求 {bounds['min_pages']}–{bounds['max_pages']} 页", critical=True))
    markers = [s for s in deck["slides"] if "本页内容生成失败" in s["text"] or "请按标题补充" in s["text"]]
    checks.append(result("delivery.failure_pages", "delivery", "fail" if markers else "pass", f"检测到 {len(markers)} 个明确生成失败占位页", critical=True,
                         evidence=[{"page": s["page"], "quote": s["text"][:500]} for s in markers]))
    event("deterministic")
    checks.extend(profiler.invoke("check.requirements", deterministic, case, deck))
    checks.extend(profiler.invoke("check.chart_coverage", chart_coverage, case, deck))
    trace_results, trace_summary = profiler.invoke("trace.inspect", trace_check, Path(case["trace"]) if case.get("trace") else None,
                                                  False if producer else bounds.get("require_visual_review", False), deck["page_count"], digest(path))
    if producer:
        trace_results = []
        trace_summary = {"available": True, "protocol": "ppt_agent", "review": producer.get("review"),
                         "usage": producer.get("usage"), "generation_wall_s_observed": producer.get("duration_s")}
    checks.extend(trace_results)
    report["trace"] = trace_summary
    report["cost"]["generation_wall_s"] = trace_summary.get("generation_wall_s_observed")
    signals = {"charts": profiler.invoke("chart.suspects", chart_suspects, deck), "layout": profiler.invoke("layout.signals", layout_signals, deck),
               "geometry": [{"page": s["page"], **g} for s in deck["slides"] for g in s["geometry_suspects"]],
               "extraction_warnings": [{"page": s["page"], "warning": w} for s in deck["slides"] for w in s["extraction_warnings"]]}
    report["signals"] = signals
    context: dict = {"signals": signals, "trace_summary": trace_summary, "verified_evidence": evidence}
    if producer:
        context["producer_evidence"] = report["producer"]
    source = _audit_original_deck(case, path, deck, producer, source, report, context, checks, profiler, output)
    report["source"]["text_sha256"] = text_digest(source) if source else None
    for sig in signals["charts"]:
        report["findings"].append({"title": f"P{sig['page']} 存在相同数值向量的图表系列", "severity": "P1", "support": "suspect", "reason": sig["reason"], "suggestion": "核对原稿每个指标的系列映射与类型", "evidence": [sig]})
    if render:
        event("render")
        report["render"] = profiler.invoke("pptx.render", render_deck, path, output / "renders", profiler=profiler,
                                            kind="operation", details={"input": "final"}, classify=operation_status)
    r = report["render"]
    if r["status"] == "pass" and r["page_count"] != deck["page_count"]:
        r["status"], r["reason"] = "error", "渲染页数与原生页数不一致"
    checks.append(result("delivery.render", "delivery", r["status"], r["reason"], critical=True))
    reference_pages: list[Path] = []
    if render_reference and case.get("reference"):
        ref_render = profiler.invoke("pptx.render", render_deck, Path(case["reference"]), output / "reference-renders", profiler=profiler,
                                     kind="operation", details={"input": "reference"}, classify=operation_status)
        report["reference_render"] = ref_render
        reference_pages = [Path(p) for p in ref_render["pages"]]
    _finalize_reviews_and_findings(case, deck, source, context, report, bundle, evidence, reference_pages, client, profiler, output, event, review)
    return _finish(report, output, client, t0, event)


def _finish(report, output, client, t0, event) -> Any:
    from .report import save_reports
    expected = {c["id"]: c["dimension"] for c in report["case"]["criteria"]}
    bounds = report["case"]["constraints"]
    for i, req in enumerate(bounds.get("chart_requirements", [])):
        expected.update({f"chart.{i}.{n}": "source_fidelity" for n in range(len(req["series"]))})
        if req.get("exhaustive"):
            expected[f"chart.{i}.extra"] = "source_fidelity"
    if "changed_pages" in bounds:
        expected["delivery.keep_pages"] = "delivery"
    if bounds.get("require_visual_review"):
        expected["delivery.review_evidence"] = "delivery"
    if report['case'].get('editing'):
        expected.update({cid: 'source_fidelity' for cid in ('edit.policy', 'edit.mapping', 'edit.text_coverage')})
        if report['case']['editing']['notes_policy'] == 'preserve':
            expected['edit.notes'] = 'source_fidelity'
    policy = report["case"].get("evidence_policy", {})
    if "deny_design_metadata" in policy:
        expected["evidence.design_metadata"] = "communication"
    if policy.get("navigation", {}).get("page_numbers"):
        expected["evidence.page_numbers"] = "visual_quality"
    if policy.get("navigation", {}).get("sections"):
        expected["evidence.chapter_labels"] = "task_coverage"
    if policy.get("systems"):
        expected["evidence.system_names"] = "communication"
    seen = {c["id"] for c in report["checks"]}
    for cid in sorted(set(expected) - seen):
        report["checks"].append(result(cid, expected[cid], "error", "冻结检查项未产生结果，不能静默消失", critical=True))
    if len(seen) != len(report["checks"]) - len(set(expected) - seen):
        report["checks"].append(result("delivery.result_integrity", "delivery", "error", "结果存在重复检查项 id", critical=True))
    code_hash = text_digest("".join(p.read_text() for p in sorted(Path(__file__).parent.glob("*.py"))))
    if code_hash != report["provenance"]["evaluator_sha256"]:
        report["checks"].append(result("delivery.evaluator_stability", "delivery", "error", "审计期间评测代码发生变化，请在冻结版本重跑", critical=True))
    report["summary"] = aggregate(report["checks"])
    report["blocking_findings"] = [f["id"] for f in report["findings"]
                                   if f["severity"] == "P0" and f["support"] == "model_judgment"]
    if any(f["severity"] == "P0" and f["support"] == "model_judgment" for f in report["findings"]) and report["summary"]["decision"] == "eligible":
        report["summary"]["decision"] = "needs_review"
        report["summary"]["note"] += " 存在检查项之外的模型 P0 判断，需复核，不能宣称合格。"
    if any(f["support"] == "suspect" for f in report["findings"]) and report["summary"]["decision"] == "eligible":
        report["summary"]["decision"] = "needs_review"
        report["summary"]["note"] += " 仍有未核实的图表疑点，需要复核。"
    mutated = [name for name, before in report["provenance"]["inputs"].items() if not Path(name).is_file() or digest(Path(name)) != before]
    report["inputs_unchanged"] = not mutated
    if mutated:
        report["checks"].append(result("delivery.input_stability", "delivery", "error", f"评测期间输入发生变化：{mutated}", critical=True))
        report["summary"] = aggregate(report["checks"])
    report["cost"].update(eval_wall_s=round(time.monotonic() - t0, 3), judge_calls=len(client.calls))
    report["model_calls"] = client.calls
    report["audit_status"] = "error" if report["director"].get("status") == "error" else report["summary"]["evaluation_status"]
    producer = client.profiler.invoke("trace.health", inspect_trace, Path(report["case"]["trace"]) if report["case"].get("trace") else None, classify=operation_status)
    report["agent_health"] = build_health(client.profiler.snapshot(), producer)
    save_health(report["agent_health"], output)
    event("complete", decision=report["summary"]["decision"])
    save_reports(report, output)
    return report
