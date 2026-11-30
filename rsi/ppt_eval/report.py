from __future__ import annotations

import html
import json
from pathlib import Path

from .common import write_json


def markdown(report: dict) -> str:
    summary = report["summary"]
    lines = [f"# PPT 审计：{report['case']['id']}", "", report["case"]["query"], "",
             f"- 审计结论：**{summary['decision']}**；评测覆盖：{summary['evaluation_status']}",
             f"- 输入文件：`{report['deck_path']}`",
             f"- 输入完整性：{'未改变' if report['inputs_unchanged'] else '发生变化，结果无效'}",
             f"- 独立渲染：{report['render']['status']}",
             f"- 评委调用：{report['cost']['judge_calls']}；本次耗时：{report['cost']['eval_wall_s']}s", "",
             "模型判断、已验证检查和疑点分别标注；没有评价的维度不填分。", "",
             "## 逐项结果", "", "| 检查项 | 判定 | 关键项 | 依据 |", "|---|---|---|---|"]
    for c in report["checks"]:
        reason = c["reason"].replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {c['id']} | {c['verdict']} | {'是' if c['critical'] else '否'} | {reason} |")
    review = report.get("cross_review", {})
    reconciliation = report.get("reconciliation", {})
    lines += ["", "## 证据复核", "", f"复核状态：{review.get('status', 'not_run')}；模式：{review.get('mode', '未运行')}。",
              "", "[附件快照](artifact-evidence.json) · [已核验文本关系](verified-evidence.json) · [初审原判](initial-review.json) · [复核原始结果](cross-review.json)。" if report.get("evidence_verification") else "此报告未运行独立证据复核。", ""]
    for change in reconciliation.get("changes", []):
        lines += [f"- {change['id']}：{change['before']} → {change['after']}；{change['reason']}"]
    for note in reconciliation.get("claim_limits", []):
        lines += [f"- {note['finding_id']} 解释边界：{note['reason']}"]
    for batch in review.get("batches", []):
        lines += [f"- 批次 {batch['pages']}：{batch['status']}；{batch.get('summary', batch.get('reason', ''))}"]
    lines += ["", "## 各维度", "", "| 维度 | 已评检查项通过率 | 覆盖率 | 未评/错误 |", "|---|---|---|---|"]
    for name, dim in summary["dimensions"].items():
        score = "未评" if dim["assessed_score"] is None else f"{dim['assessed_score']:.0%}"
        coverage = "不适用" if dim["coverage"] is None else f"{dim['coverage']:.0%}"
        lines.append(f"| {name} | {score} | {coverage} | {dim['unknown']}/{dim['error']} |")
    lines += ["", "## 审计发现", ""]
    for f in report["findings"]:
        lines += [f"### {f['id']} · {f['severity']} · {f['title']}", "",
                  f"证据等级：{f['support']}", "", f["reason"], "",
                  "```json", json.dumps(f["evidence"], ensure_ascii=False, indent=2), "```", "",
                  f"建议：{f['suggestion']}", ""]
    if not report["findings"]:
        lines += ["本次已执行的检查未形成发现；缺失的检查不能据此视为通过。", ""]
    lines += ["## 总审", "", "```json", json.dumps(report["director"], ensure_ascii=False, indent=2), "```", "",
              "## Agent 体检", "", "[工具次数、耗时与逐次记录](agent-health.html)；[完整统计 JSON](agent-health.json)。" if report.get("agent_health") else "此历史报告未采集工具统计。", "",
              "## 可复核记录", "", "- `report.json`：完整检查、证据、输入及评测版本 hash",
              "- `deck.json`：按原生页序提取的文字、图表和几何信号",
              "- `judges/`：实际请求（图像载荷仅存 hash）、原始响应、usage 和耗时",
              "- `events.jsonl`：审计阶段事件；`renders/`：启用时的独立渲染", "",
              summary["note"], ""]
    return "\n".join(lines)


def save_reports(report: dict, output: Path) -> None:
    write_json(output / "report.json", report)
    if "initial_checks" in report:
        write_json(output / "initial-review.json", {"checks": report["initial_checks"], "findings": report["initial_findings"]})
    text = markdown(report)
    (output / "report.md").write_text(text)
    escaped = html.escape
    rows = "".join(f"<tr><td>{escaped(c['id'])}</td><td class='{c['verdict']}'>{c['verdict']}</td><td>{escaped(c['reason'])}</td></tr>" for c in report["checks"])
    findings = ""
    for f in report["findings"]:
        notes = "".join(f"<p><b>复核解释边界（{escaped(n.get('support', 'observation'))}）：</b>{escaped(n['reason'])}</p>" for n in f.get("review_notes", []))
        findings += f"<article><h3>{f['id']} · {f['severity']} · {escaped(f['title'])}</h3><small>{escaped(f['support'])}</small><p>{escaped(f['reason'])}</p>{notes}<pre>{escaped(json.dumps(f['evidence'], ensure_ascii=False, indent=2))}</pre><p>{escaped(f['suggestion'])}</p></article>"
    review = report.get("cross_review", {})
    reconciliation = report.get("reconciliation", {})
    changes = "".join(f"<li>{escaped(c['id'])}：{c['before']} → {c['after']}；{escaped(c['reason'])}</li>" for c in reconciliation.get("changes", []))
    limits = "".join(f"<li>{escaped(n['finding_id'])}：{escaped(n['reason'])}</li>" for n in reconciliation.get("claim_limits", []))
    batches = "".join(f"<li>页 {b['pages']} · {b['status']}：{escaped(b.get('summary', b.get('reason', '')))}</li>" for b in review.get("batches", []))
    review_section = (f"<h2 id='evidence-review'>证据复核</h2><p>状态：{escaped(review.get('status', 'not_run'))} · 模式：{escaped(review.get('mode', '未运行'))} · 有效覆盖：{review.get('covered_pages', [])}</p>"
                      "<p><a href='artifact-evidence.json'>附件快照</a> · <a href='verified-evidence.json'>已核验文本关系</a> · <a href='initial-review.json'>初审原判</a> · <a href='cross-review.json'>复核原始结果</a></p>"
                      f"<ul>{changes}{limits}{batches}</ul><p>这是自动复核，可能复用同一模型；可定位的模型意见仍不等同于事实。确定性规则与原判分别保留。</p>"
                      if report.get("evidence_verification") else "<h2>证据复核</h2><p>此历史报告未运行独立证据复核。</p>")
    images = ""
    health = report.get("agent_health", {}).get("auditor")
    health_section = (f"<h2>Agent 体检</h2><p>{health['tool_calls']} 次工具调用 · {health['model_calls']} 次模型调用 · {health['operation_spans']} 项父级操作 · {health['failed_calls']} 项明确执行失败。<a href='agent-health.html'>查看统计与逐次记录</a></p>"
                      if health else "<h2>Agent 体检</h2><p>此历史报告未采集工具统计。</p>")
    for i, path in enumerate(report["render"].get("pages", []), 1):
        rel = Path(path).relative_to(output).as_posix()
        images += f"<figure><figcaption>P{i}</figcaption><a href='{escaped(rel, quote=True)}'><img loading='lazy' src='{escaped(rel, quote=True)}' alt='P{i}'></a></figure>"
    content = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PPT 审计 · {escaped(report['case']['id'])}</title><style>
body{{font:15px/1.7 system-ui,sans-serif;color:#18262b;background:#f4f5f3;max-width:1180px;margin:40px auto;padding:0 24px}}h1{{font-size:30px}}small{{color:#657278}}table{{width:100%;border-collapse:collapse;background:white}}td,th{{text-align:left;padding:12px;border-bottom:1px solid #dce2df}}.pass{{color:#18734c}}.fail,.error{{color:#ae382b}}.unknown{{color:#836215}}article{{background:white;padding:20px;margin:18px 0;border-left:3px solid #9ab0a7}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f6f5;padding:12px;font-size:12px}}.pages{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:16px}}figure{{margin:0}}img{{width:100%}}a{{color:#28644f}}@media(max-width:600px){{body{{padding:0 12px}}td{{padding:6px;font-size:12px}}}}
</style><h1>PPT 审计 · {escaped(report['case']['id'])}</h1><p>{escaped(report['case']['query'])}</p>
<p><strong>{report['summary']['decision']}</strong> · 覆盖 {report['summary']['evaluation_status']} · {report['cost']['judge_calls']} 次评委调用 · {report['cost']['eval_wall_s']}s</p>
<p><a href="report.json">完整 JSON</a> · <a href="report.md">Markdown 报告</a></p>
<p>未评测项不算通过；模型判断与已验证检查分开显示。生成器代码未修改。</p>
{health_section}
<h2>逐项结果</h2><table><tr><th>检查项</th><th>判定</th><th>依据</th></tr>{rows}</table>
{review_section}
<h2>审计发现</h2>{findings or '<p>已执行检查未形成发现。请同时查看未评项。</p>'}
<h2>总审</h2><pre>{escaped(json.dumps(report['director'], ensure_ascii=False, indent=2))}</pre>
<h2>独立渲染</h2><div class="pages">{images}</div><p>{escaped(report['summary']['note'])}</p></html>"""
    (output / "report.html").write_text(content)


def compare_reports(a: dict, b: dict) -> dict:
    reasons = []
    for key in ("case_sha256", "config_sha256", "evaluator_sha256"):
        if a["provenance"].get(key) != b["provenance"].get(key):
            reasons.append(f"{key} 不同")
    if a.get("source", {}).get("text_sha256") != b.get("source", {}).get("text_sha256"):
        reasons.append("源材料不同")
    if not a.get("inputs_unchanged") or not b.get("inputs_unchanged"):
        reasons.append("输入在运行期间变化")
    if a["summary"]["evaluation_status"] != "complete" or b["summary"]["evaluation_status"] != "complete":
        reasons.append("有未完成评测，不能宣布质量提升")
    ca = {r["id"]: r for r in a["checks"]}
    cb = {r["id"]: r for r in b["checks"]}
    if set(ca) != set(cb):
        reasons.append("检查项集合不同")
    improvements = [key for key in ca.keys() & cb.keys() if ca[key]["verdict"] == "fail" and cb[key]["verdict"] == "pass"]
    regressions = [key for key in ca.keys() & cb.keys() if ca[key]["verdict"] == "pass" and cb[key]["verdict"] == "fail"]
    verdict = "inconclusive"
    if not reasons:
        if b["summary"]["critical_failures"]:
            verdict = "candidate_ineligible"
        elif improvements and not regressions:
            verdict = "observed_improvement"
        elif regressions:
            verdict = "mixed" if improvements else "observed_regression"
        else:
            verdict = "no_observed_change"
    return {"verdict": verdict, "baseline": a["run_id"], "candidate": b["run_id"],
            "improvements": sorted(improvements), "regressions": sorted(regressions), "limitations": reasons,
            "note": "单次同题检查项变化，不是统计显著性结论，也不代表未计分的审美偏好。"}
