from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .audit import run_audit
from .common import ROOT, load_document, new_run_id, write_json


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="PPT Eval：独立、只读、有证据的 PPT 审计 agent")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("audit", "evaluate"):
        p = sub.add_parser(name, help="审计已有 PPTX，不执行生成或修复")
        p.add_argument("--case", type=Path, required=True)
        p.add_argument("--deck", type=Path)
        p.add_argument("--out", type=Path)
        p.add_argument("--config", type=Path)
        p.add_argument("--render", action="store_true")
        p.add_argument("--render-reference", action="store_true")
    p = sub.add_parser("batch", help="顺序审计冻结 suite；保留失败与不完整结果")
    p.add_argument("suite", type=Path)
    p.add_argument("--config", type=Path)
    p.add_argument("--render", action="store_true")
    p = sub.add_parser("compare", help="比较同题同评测口径的两份报告")
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p = sub.add_parser("calibrate", help="生成受控故障对照，不调用生产生成器")
    p.add_argument("--config", type=Path)
    p.add_argument("--render", action="store_true")
    p = sub.add_parser("health", help="仅从已有 trace 生成 Agent 体检，不调用模型或生产工具")
    p.add_argument("--trace", type=Path, required=True)
    p.add_argument("--out", type=Path)
    p = sub.add_parser("serve", help="只读报告工作台")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8310)
    args = parser.parse_args(argv)
    try:
        if args.command in {"audit", "evaluate"}:
            out = (args.out or ROOT / "artifacts" / "runs" / new_run_id(args.case.stem)).resolve()
            if not out.is_relative_to(ROOT):
                raise ValueError("CLI 输出目录必须位于 ppt-eval 内")
            report = run_audit(args.case, out, deck_path=args.deck, config_path=args.config,
                               render=args.render, render_reference=args.render_reference)
            print(json.dumps({"report": str(out / "report.html"), **report["summary"]}, ensure_ascii=False, indent=2))
            return _exit(report)
        if args.command == "batch":
            suite = load_document(args.suite)
            cases = suite.get("cases")
            if not isinstance(cases, list) or not cases:
                raise ValueError("suite 需要非空 cases 路径数组")
            outcomes = []
            for case in cases:
                case_path = (args.suite.resolve().parent / case).resolve()
                out = ROOT / "artifacts" / "runs" / new_run_id(case_path.stem)
                try:
                    report = run_audit(case_path, out, config_path=args.config, render=args.render)
                    outcomes.append({"case": str(case_path), "report": str(out / "report.json"), "summary": report["summary"], "exit": _exit(report)})
                except Exception as exc:
                    outcomes.append({"case": str(case_path), "error": f"{type(exc).__name__}: {exc}", "exit": 2})
            target = ROOT / "artifacts" / (new_run_id("batch") + ".json")
            write_json(target, {"results": outcomes, "total": len(outcomes), "note": "包含所有失败和未完整评测样本；未只选成功结果"})
            print(target)
            return max(o["exit"] for o in outcomes)
        if args.command == "compare":
            from .report import compare_reports
            print(json.dumps(compare_reports(json.loads(args.baseline.read_text()), json.loads(args.candidate.read_text())), ensure_ascii=False, indent=2))
            return 0
        if args.command == "calibrate":
            from .calibration import calibrate
            report = calibrate(config_path=args.config, render=args.render)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["deterministic_sensitivity_passed"] else 1
        if args.command == "health":
            from .common import reserve_output
            from .health import build_health, inspect_trace, save_health
            out = (args.out or ROOT / "artifacts" / "runs" / new_run_id("health")).resolve()
            if not out.is_relative_to(ROOT):
                raise ValueError("CLI 输出目录必须位于 ppt-eval 内")
            out = reserve_output(out, [args.trace.resolve()])
            health = build_health(producer=inspect_trace(args.trace))
            save_health(health, out)
            print(json.dumps({"report": str(out / "agent-health.html"),
                              "status": health["producer"]["status"],
                              "observed_calls": health["producer"]["observed_calls"]}, ensure_ascii=False, indent=2))
            return 2 if health["producer"]["status"] in {"error", "unavailable"} or health["producer"].get("malformed_lines") else 0
        if args.command == "serve":
            import uvicorn
            uvicorn.run("ppt_eval.web:app", host=args.host, port=args.port)
            return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"ppt-eval: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


def _exit(report) -> Any:
    if report["audit_status"] == "error" or any(c["verdict"] == "error" for c in report["checks"]):
        return 2
    if report["summary"]["critical_failures"] or report["summary"]["decision"] == "needs_revision":
        return 1
    if report["summary"]["evaluation_status"] != "complete" or report["summary"]["decision"] == "needs_review":
        return 2
    return 0
