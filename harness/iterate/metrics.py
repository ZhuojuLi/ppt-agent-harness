#!/usr/bin/env python3
"""Per-case behaviour metrics from agent_loop events (outer harness).

  python3 metrics.py RUN_DIR [--k K]    # a replay run (K: trials per estimate, default = fewest trials): RUN_DIR/<label>/<case>/workspace/.agent/events.jsonl
  python3 metrics.py WORKSPACE          # a single session workspace (has .agent/events.jsonl)

Writes RUN_DIR/metrics.json and RUN_DIR/metrics.md for runs; prints a table either way.

The main comparable number is model_calls (successful model responses): wall time moves with the
gateway, call count moves with the harness. The behaviour columns are the ones that found the
biggest wins in ppt-agent-harness:
  max_repeat     most times one tool acted on the same target (54 rewrites of one page = harness bug)
  blind_retries  failed tool call followed by the identical call (error message not actionable)
  error_types    normalised tool error texts, so compare.py can spot NEW failure types
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from math import comb
from pathlib import Path
from typing import Any


def normalise_error(text: str) -> str:
    text = re.sub(r"'[^']*'|\"[^\"]*\"", "'…'", text or "")
    return re.sub(r"\d+", "N", text)[:90]


def case_metrics(events_path: Path) -> dict:
    m = {"status": None, "stop_reason": None, "model_requests": 0, "model_calls": 0, "model_failures": 0,
         "model_seconds": 0.0, "tool_calls": 0, "tool_errors": 0, "tool_seconds": 0.0, "prompt_tokens": 0,
         "completion_tokens": 0, "oversized_discarded": 0, "interrupted_tools": 0, "nudge_turns": 0,
         "resumes": 0, "blind_retries": 0, "max_repeat": 0, "repeat_hotspots": [], "tools": {}, "error_types": {}}
    targets, identical, errors = Counter(), Counter(), Counter()
    last_failed = None
    for line in events_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        kind = e.get("event")
        if kind == "model_request_started":
            m["model_requests"] += 1
        elif kind == "model_request_failed":
            m["model_failures"] += 1
        elif kind == "model_response":
            m["model_calls"] += 1
            m["model_seconds"] += float(e.get("seconds") or 0)
            usage = e.get("usage") or {}
            m["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            m["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            m["nudge_turns"] += not e.get("tool_calls")
        elif kind == "tool_started":
            if last_failed and last_failed == (e.get("tool"), e.get("args_hash")):
                m["blind_retries"] += 1
            last_failed = None
        elif kind == "tool_finished":
            tool = e.get("tool")
            m["tool_calls"] += 1
            m["tool_seconds"] += float(e.get("seconds") or 0)
            m["tools"][tool] = m["tools"].get(tool, 0) + 1
            identical[(tool, e.get("args_hash"))] += 1
            if e.get("target") is not None:
                targets[(tool, str(e["target"]))] += 1
            if not e.get("ok"):
                m["tool_errors"] += 1
                errors[f"{tool}: {normalise_error(e.get('error'))}"] += 1
                last_failed = (tool, e.get("args_hash"))
        elif kind == "oversized_arguments_discarded":
            m["oversized_discarded"] += 1
        elif kind == "tool_interrupted":
            m["interrupted_tools"] += 1
        elif kind == "session_resumed":
            m["resumes"] += 1
        elif kind == "session_stopped":
            m["status"], m["stop_reason"] = e.get("status"), e.get("stop_reason")
    if targets:
        m["max_repeat"] = max(targets.values())
        m["repeat_hotspots"] = [f"{t}({x})×{n}" for (t, x), n in targets.most_common(3) if n > 1]
    m["max_identical_call"] = max(identical.values()) if identical else 0
    m["error_types"] = dict(errors.most_common())
    m["tokens"] = m["prompt_tokens"] + m["completion_tokens"]
    m["model_seconds"] = round(m["model_seconds"], 1)
    m["tool_seconds"] = round(m["tool_seconds"], 1)
    return m


COLUMNS = [("label", "版本"), ("case", "case"), ("pass", "通过"), ("status", "状态"), ("check_ok", "产物检查"),
           ("model_calls", "模型调用"),
           ("model_failures", "失败请求"), ("tool_calls", "工具调用"), ("tool_errors", "工具失败"),
           ("blind_retries", "原样重试"), ("max_repeat", "同对象最多"), ("nudge_turns", "纯文本轮"),
           ("model_seconds", "模型s"), ("tool_seconds", "工具s"), ("wall_seconds", "端到端s"), ("tokens", "tokens")]


def table(rows: list) -> str:
    lines = ["| " + " | ".join(h for _, h in COLUMNS) + " | 热点 |", "|" + "---|" * (len(COLUMNS) + 1)]
    for r in rows:
        lines.append("| " + " | ".join(str(r.get(k, "")) if r.get(k) is not None else "" for k, _ in COLUMNS)
                     + " | " + "; ".join(r.get("repeat_hotspots") or []) + " |")
    return "\n".join(lines)


def base_case(case: str) -> str:
    """Collapse replay's c1#1/c1#2 names without changing ordinary case IDs."""
    match = re.match(r"^(.*)#([0-9]+)$", str(case))
    return match.group(1) if match else str(case)


def pass_at_k(n: int, c: int, k: int) -> Any:
    """Unbiased P(at least one of k fresh trials passes), from n observed trials with c passes."""
    if not 0 < k <= n:
        return None
    return 1.0 - comb(n - c, k) / comb(n, k)


def pass_pow_k(n: int, c: int, k: int) -> Any:
    """Unbiased P(all k fresh trials pass) (pass^k), from n observed trials with c passes."""
    if not 0 < k <= n:
        return None
    return comb(c, k) / comb(n, k)


def reliability_summary(rows: list, k: int | None = None) -> dict:
    """Per-case reliability over repeated trials, at ONE k shared by every case and label.

    pass@k grows and pass^k shrinks with k, so values are only comparable at the same k. The default
    k is the smallest trial count among cases with recorded verdicts. Cost per success divides ALL spent calls/tokens (failed
    trials included) by the number of passes; averaging only successful runs would hide that cost.
    Pooled means over cases are descriptive only: cases are not exchangeable samples.
    """
    groups = defaultdict(list)
    for row in rows:
        if row.get("label") is not None and row.get("case") is not None:
            groups[(row["label"], base_case(row["case"]))].append(row)
    if not groups:
        return {"k": None, "cases": [], "labels": {}}
    known = [len(v) for v in groups.values() if all(r.get("pass") is not None for r in v)]
    k = k or (min(known) if known else 1)
    cases, labels = [], defaultdict(lambda: {"cases": 0, "pass1": 0.0, "passk": 0.0, "powk": 0.0,
                                              "calls": 0, "tokens": 0, "passes": 0, "trials": 0})
    for (label, case), trials in sorted(groups.items()):
        n, c = len(trials), sum(bool(r.get("pass")) for r in trials)
        if any(r.get("pass") is None for r in trials):     # no verdict recorded: report unknown, not failure
            cases.append({"label": label, "case": case, "trials": n, "passes": None, "k": k, "pass_at_1": None,
                          "pass_at_k": None, "pass_pow_k": None, "mean_model_calls": None,
                          "calls_per_success": None, "tokens_per_success": None})
            continue
        calls = sum(r.get("model_calls") or 0 for r in trials)
        tokens = sum(r.get("tokens") or 0 for r in trials)
        row = {"label": label, "case": case, "trials": n, "passes": c, "k": k,
               "pass_at_1": round(c / n, 3), "pass_at_k": _r(pass_at_k(n, c, k)), "pass_pow_k": _r(pass_pow_k(n, c, k)),
               "mean_model_calls": round(calls / n, 1),
               "calls_per_success": round(calls / c, 1) if c else None,
               "tokens_per_success": round(tokens / c) if c else None}
        cases.append(row)
        agg = labels[label]
        agg["cases"] += 1
        agg["pass1"] += row["pass_at_1"]
        agg["passk"] += row["pass_at_k"] or 0
        agg["powk"] += row["pass_pow_k"] or 0
        agg["calls"] += calls
        agg["tokens"] += tokens
        agg["passes"] += c
        agg["trials"] += n
    totals = {label: {"cases": a["cases"], "trials": a["trials"], "passes": a["passes"],
                      "mean_pass_at_1": round(a["pass1"] / a["cases"], 3),
                      "mean_pass_at_k": round(a["passk"] / a["cases"], 3),
                      "mean_pass_pow_k": round(a["powk"] / a["cases"], 3),
                      "calls_per_success": round(a["calls"] / a["passes"], 1) if a["passes"] else None,
                      "tokens_per_success": round(a["tokens"] / a["passes"]) if a["passes"] else None}
              for label, a in labels.items() if a["cases"]}
    return {"k": k, "cases": cases, "labels": totals}


def _r(value) -> Any:
    return None if value is None else round(value, 3)


def reliability_table(rel: dict) -> list:
    k = rel["k"]
    lines = ["", f"## 重复试验可靠性（k = {k}）", "",
             f"pass@1 = 单次通过率；pass@{k} = 再跑 {k} 次至少一次通过；pass^{k} = 再跑 {k} 次全部通过（无偏估计）。"
             "每次成功的成本 = 全部调用（含失败 trial）÷ 通过次数。trial 少时小幅差异多半是噪声。", "",
             f"| 版本 | case | trials | 通过 | pass@1 | pass@{k} | pass^{k} | 平均调用 | 调用/成功 | tokens/成功 |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    def dash(v: Any) -> Any:
        return "-" if v is None else v
    for r in rel["cases"]:
        lines.append(f"| {r['label']} | {r['case']} | {r['trials']} | {dash(r['passes'])} | {dash(r['pass_at_1'])} | "
                     f"{dash(r['pass_at_k'])} | {dash(r['pass_pow_k'])} | {dash(r['mean_model_calls'])} | "
                     f"{dash(r['calls_per_success'])} | {dash(r['tokens_per_success'])} |")
    for label, t in sorted(rel["labels"].items()):
        lines.append(f"| **{label} 合计** | {t['cases']} 题 | {t['trials']} | {t['passes']} | {t['mean_pass_at_1']} | "
                     f"{t['mean_pass_at_k']} | {t['mean_pass_pow_k']} | | {dash(t['calls_per_success'])} | "
                     f"{dash(t['tokens_per_success'])} |")
    return lines


def collect(run_dir: Path) -> list:
    if (run_dir / ".agent" / "events.jsonl").exists():
        return [{"label": "-", "case": run_dir.name, **case_metrics(run_dir / ".agent" / "events.jsonl")}]
    summary = json.loads((run_dir / "summary.json").read_text()) if (run_dir / "summary.json").exists() else {}
    wall = {(r["label"], r["case"]): r for r in summary.get("results", [])}
    rows = []
    for events in sorted(run_dir.glob("*/*/**/.agent/events.jsonl")):
        rel = events.relative_to(run_dir).parts
        label, case = rel[0], rel[1]
        r = wall.get((label, case), {})
        rows.append({"label": label, "case": case, "wall_seconds": r.get("seconds"), "exit_code": r.get("exit_code"),
                     **case_metrics(events), "expected": r.get("expected"), "check_ok": r.get("check_ok"),
                     "pass": r.get("pass")})
    for (label, case), r in wall.items():   # cases that never produced events still count as failures
        if not any(x["label"] == label and x["case"] == case for x in rows):
            rows.append({"label": label, "case": case, "status": r.get("status") or "no_events",
                         "wall_seconds": r.get("seconds"), "pass": False})
    return sorted(rows, key=lambda r: (r["case"], r["label"]))


def main(path: Path, k: int | None = None) -> list:
    rows = collect(path)
    text = table(rows)
    if not (path / ".agent").exists():
        (path / "metrics.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        reliability = reliability_summary(rows, k)
        (path / "reliability.json").write_text(json.dumps(reliability, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (path / "metrics.md").write_text(text + "\n" + "\n".join(reliability_table(reliability)) + "\n", encoding="utf-8")
    print(text)
    return rows


if __name__ == "__main__":
    args = sys.argv[1:]
    k_arg = None
    if "--k" in args:
        i = args.index("--k")
        k_arg = int(args[i + 1])
        del args[i:i + 2]
    if len(args) != 1:
        sys.exit(__doc__)
    main(Path(args[0]), k_arg)
