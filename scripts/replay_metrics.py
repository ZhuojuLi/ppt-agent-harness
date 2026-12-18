#!/usr/bin/env python3
"""Per-case review metrics from a replay directory's container logs.

  python3 scripts/replay_metrics.py reports/replay-YYYYMMDD-HHMMSS

Writes metrics.json and metrics.md next to summary.json (model calls, model/tool time,
agent and wall time, tokens, tool errors, renders, reviews, deliver attempts).
Use --output-dir to preserve historical reports when reanalysing saved logs.
"""
import argparse
import json
from pathlib import Path

if __package__:
    from .replay_issues import extract_issues, issue_signature
else:
    from replay_issues import extract_issues, issue_signature


def case_metrics(log: Path, label: str) -> dict:
    metrics = {}
    for line in log.read_text(errors="replace").splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        case = str(event.get("case_id", ""))
        if not case:
            continue
        case = case.removeprefix(f"{label}-")
        m = metrics.setdefault(case, {"model_calls": 0, "model_seconds": 0.0, "tool_calls": 0,
                                      "model_requests": 0, "model_failures": 0,
                                      "tool_seconds": 0.0, "tool_errors": 0, "tokens": 0,
                                      "prompt_tokens": 0, "completion_tokens": 0, "renders": 0,
                                      "record_review": 0, "deliver_attempts": 0, "tools": {},
                                      # trajectory health (opt25): how much the model wandered, not just how much it cost
                                      "view_image": 0, "stale_checks": 0, "scripts": 0, "same_issue_repeats": 0,
                                      "renders_after_pass": 0, "_last_issues": {}, "_passed": False})
        kind = event.get("event")
        if kind == "model_request_started":
            m["model_requests"] += 1
        elif kind == "model_request_failed":
            m["model_failures"] += 1
        elif kind == "model_response":
            m["model_calls"] += 1
            m["model_seconds"] += float(event.get("duration_seconds") or 0)
            usage = event.get("usage") or {}
            for key in ("prompt_tokens", "completion_tokens"):
                m[key] += int(usage.get(key) or 0)
            m["tokens"] += int(usage.get("total_tokens") or (usage.get("prompt_tokens") or 0) + (usage.get("completion_tokens") or 0))
        elif kind == "tool_finished":
            tool = event.get("tool")
            m["tool_calls"] += 1
            m["tool_seconds"] += float(event.get("duration_seconds") or 0)
            m["tools"][tool] = m["tools"].get(tool, 0) + 1
            if not (event.get("result") or {}).get("ok", True):
                m["tool_errors"] += 1
            m["renders"] += tool in ("render_pptd", "render_pptx")
            m["record_review"] += tool == "record_review"
            m["deliver_attempts"] += tool == "deliver"
            result = event.get("result") if isinstance(event.get("result"), dict) else {}
            m["view_image"] += tool == "view_image"
            m["scripts"] += tool == "shell"
            m["stale_checks"] += bool(result.get("stale_pptx"))
            focused = "source_page" in json.dumps((event.get("arguments") or {}), ensure_ascii=False) or "source_page" in result
            if tool in ("render_pptd", "render_pptx") or (tool == "check_edit_content" and not focused):
                # Compare adjacent results from the same tool. Content checks and
                # render_pptx (also used to view originals) do not repeat the export
                # checks performed by render_pptd, so they cannot clear its findings.
                family = tool
                # Advisory/waived findings remain visible in the trail, but do not
                # represent blocked repair work (e.g. unchanged source decoration).
                signatures = tuple(sorted(issue_signature(i) for i in extract_issues(result)
                                          if str(i.get("level", "")).lower() not in ("warning", "warn")))
                if signatures and signatures == m["_last_issues"].get(family):
                    m["same_issue_repeats"] += 1        # the same findings came back unchanged
                m["_last_issues"][family] = signatures
            if tool == "render_pptd":
                if m["_passed"]:
                    m["renders_after_pass"] += 1
                if result.get("acceptance") or (result.get("content_check") or {}).get("ok"):
                    m["_passed"] = True
        elif kind == "task_queued":
            m["queued_at"] = event.get("timestamp")
        elif kind == "task_completed":
            m["agent_seconds"] = event.get("elapsed_seconds")
            m["pages"] = event.get("page_count") or m.get("pages")
        elif kind == "task_failed":
            m["failed"] = event.get("error") or True
    for m in metrics.values():
        m.pop("_last_issues", None); m.pop("_passed", None)
        m["model_seconds"] = round(m["model_seconds"], 1)
        m["tool_seconds"] = round(m["tool_seconds"], 1)
    return metrics


def main(run_dir: Path, output_dir: Path | None = None) -> None:
    summary = json.loads((run_dir / "summary.json").read_text()) if (run_dir / "summary.json").exists() else {"results": []}
    wall = {(r["label"], r["case"]): r for r in summary.get("results", [])}
    rows = []
    for label_dir in sorted(p for p in run_dir.iterdir() if (p / "docker-stdout.log").exists()):
        label = label_dir.name
        for case, m in sorted(case_metrics(label_dir / "docker-stdout.log", label).items()):
            r = wall.get((label, case), {})
            rows.append({"label": label, "case": case, "status": r.get("status"), "wall_seconds": r.get("seconds"),
                         "pages_rendered": r.get("pages"), **m})
    output_dir = output_dir or run_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / "metrics.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    head = "| 版本 | case | 状态 | 页数 | 模型请求 | 成功响应 | 失败请求 | 模型耗时s | 工具调用 | 工具耗时s | 工具失败 | 渲染 | 看图登记 | deliver | Agent耗时s | 端到端s | tokens |"
    lines = [head, "|" + "---|" * 17]
    for r in rows:
        lines.append(f"| {r['label']} | {r['case']} | {r['status']} | {r.get('pages_rendered') or r.get('pages') or ''} | "
                     f"{r['model_requests']} | {r['model_calls']} | {r['model_failures']} | {r['model_seconds']} | {r['tool_calls']} | {r['tool_seconds']} | {r['tool_errors']} | "
                     f"{r['renders']} | {r['record_review']} | {r['deliver_attempts']} | {r.get('agent_seconds') or ''} | "
                     f"{r.get('wall_seconds') or ''} | {r['tokens']} |")
    lines += ["", "| 版本 | case | 看图次数 | 写脚本次数 | 拿旧文件检查 | 同样问题连续重报 | 检查通过后又导出 |", "|" + "---|" * 7]
    for r in rows:
        lines.append(f"| {r['label']} | {r['case']} | {r['view_image']} | {r['scripts']} | {r['stale_checks']} | "
                     f"{r['same_issue_repeats']} | {r['renders_after_pass']} |")
    (output_dir / "metrics.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    main(args.run_dir, args.output_dir)
