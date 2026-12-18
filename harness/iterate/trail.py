#!/usr/bin/env python3
"""Where did the turns go? One screen per case for error analysis (outer harness).

  python3 trail.py RUN_OR_LOG [...] [--case 'e1*'] [--signal attention.visible_text_blocking] [--md out.md]

For every case it prints:
  trajectory  the whole run as one line of tool names, failures marked '!', repeats folded (patch×11),
              result stages in [..] — the fastest way to see the shape of a run and compare two versions
  streaks     the longest run of consecutive failures of one tool (a model stuck on one error)
  gate cost   per error type / signal: first and last occurrence, how many times, and how many MODEL CALLS
              were spent between them. A check that costs 40 calls to clear is itself a bug: either the
              issue is inherited from the input, the hint is not actionable, or the model's normal workflow
              keeps undoing the fix (ppt-agent-harness opt20: an inherited text overflow cost e14 ~40 calls).
  beliefs     the model's own statements that something is unavailable / impossible / being worked around,
              from its notes, tool arguments and messages. False beliefs explain detours better than any
              metric (opt21: notes said "assemble_pages 工具不可用" → it copied page files by hand).
And a cross-case table of the costliest gates.

--signal PATH  treat a non-empty value at this dotted path of a tool RESULT as an issue even when ok=true
               (advisory channels such as attention.visible_text_blocking). Repeatable.
Inputs: anything events.py accepts (replay run dirs, workspaces, JSONL service logs).
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from events import load  # noqa: E402

BELIEF = re.compile(
    r"(不可用|无法使用|用不了|不存在|没有(?:这个|该|此)?(?:工具|接口|权限)|不支持|绕过|改用|"
    r"unavailable|not available|isn't available|does not exist|doesn't exist|no such tool|not supported|"
    r"cannot use|can't use|workaround|work around|instead of using)", re.I)


def normalise_error(text: str) -> str:
    text = re.sub(r"'[^']*'|\"[^\"]*\"", "'…'", str(text or ""))
    text = re.sub(r"/[\w./-]+", "<path>", text)
    return re.sub(r"\d+", "N", " ".join(text.split()))[:90]


def dig(obj, path: str) -> Any:
    for part in path.split("."):
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def issue_types(e: dict, signals: list) -> list:
    """Error types of one finished tool event (empty when it succeeded and no signal fired)."""
    out = []
    r = e.get("result") or {}
    if not e.get("ok", True):
        if e.get("error"):
            out.append(f"{e['tool']}: {normalise_error(e['error'])}")
        else:
            codes = sorted({i.get("code") for i in (r.get("issues") or (r.get("check") or {}).get("issues") or [])
                            if isinstance(i, dict) and i.get("code")})
            stage = f"[{r['stage']}]" if r.get("stage") else ""
            out.append(f"{e['tool']}{stage}: " + (",".join(codes[:4]) or "failed"))
    for s in signals:
        if dig(r, s):
            out.append(f"{e['tool']} ⚑ {s}")
    return out


def token(e: dict, signals: list) -> str:
    r = e.get("result") or {}
    t = e["tool"] + ("" if e.get("ok", True) else "!")
    if r.get("stage"):
        t += f"[{r['stage']}]"
    if any(dig(r, s) for s in signals):
        t += "⚑"
    return t


def fold(tokens: list) -> str:
    out, i = [], 0
    while i < len(tokens):
        j = i
        while j + 1 < len(tokens) and tokens[j + 1] == tokens[i]:
            j += 1
        out.append(tokens[i] + (f"×{j - i + 1}" if j > i else ""))
        i = j + 1
    return " ".join(out)


def strings(obj) -> Any:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)


def analyse(events: list, signals: list) -> dict:
    tools = [e for e in events if e["kind"] == "tool"]
    calls_before, n = [], 0                      # model calls made before each event index
    for e in events:
        n += e["kind"] in ("model_request",)
        calls_before.append(n)
    if not any(e["kind"] == "model_request" for e in events):     # template events: count responses
        n, calls_before = 0, []
        for e in events:
            n += e["kind"] == "model_response"
            calls_before.append(n)
    gates: dict = {}
    for idx, e in enumerate(events):
        if e["kind"] != "tool":
            continue
        for kind in issue_types(e, signals):
            g = gates.setdefault(kind, {"type": kind, "count": 0, "first_idx": idx, "first_step": e.get("step")})
            g["count"] += 1
            g["last_idx"], g["last_step"] = idx, e.get("step")
    request_kind = "model_request" if any(e["kind"] == "model_request" for e in events) else "model_response"
    request_steps = [e.get("step") for e in events if e["kind"] == request_kind]
    for g in gates.values():
        if g["first_step"] is not None and g["last_step"] is not None and all(s is not None for s in request_steps):
            # by step range: robust to logs where events of one step are written out of order
            g["model_calls_spanned"] = sum(g["first_step"] <= s <= g["last_step"] for s in request_steps)
        else:
            g["model_calls_spanned"] = calls_before[g["last_idx"]] - calls_before[g["first_idx"]] + 1
    streak, best = (None, 0, None), (None, 0, None)
    for e in tools:
        if not e.get("ok", True):
            streak = (e["tool"], streak[1] + 1 if streak[0] == e["tool"] else 1,
                      streak[2] if streak[0] == e["tool"] else e.get("step"))
            if streak[1] > best[1]:
                best = (streak[0], streak[1], (streak[2], e.get("step")))
        else:
            streak = (None, 0, None)
    beliefs = []
    for e in events:
        texts = list(strings(e.get("args"))) if e["kind"] == "tool" else ([e.get("text")] if e.get("text") else [])
        for text in texts:
            for m in BELIEF.finditer(text):
                lo, hi = max(0, m.start() - 70), min(len(text), m.end() + 50)
                beliefs.append({"step": e.get("step"), "source": e.get("tool") or "message",
                                "quote": " ".join(text[lo:hi].split())})
                break
    stop = next((e for e in reversed(events) if e["kind"] == "stop"), None)
    return {"model_calls": calls_before[-1] if calls_before else 0, "tool_calls": len(tools),
            "tool_failures": sum(not e.get("ok", True) for e in tools),
            "status": (stop or {}).get("status"), "trajectory": fold([token(e, signals) for e in tools]),
            "longest_failure_streak": {"tool": best[0], "length": best[1], "steps": best[2]} if best[1] > 1 else None,
            "gates": sorted(gates.values(), key=lambda g: -g["model_calls_spanned"]), "beliefs": beliefs}


def render(traces: dict, signals: list, top: int, width: int) -> tuple[str, dict]:
    lines, data, costly = [], {}, []
    for (label, case), events in sorted(traces.items()):
        a = analyse(events, signals)
        data[f"{label}/{case}"] = a
        lines.append(f"## {label} / {case} — {a['status'] or '?'} · 模型调用 {a['model_calls']} · "
                     f"工具 {a['tool_calls']}（失败 {a['tool_failures']}）")
        traj = a["trajectory"]
        lines.append("轨迹：" + (traj if len(traj) <= width else traj[:width] + f" …(+{len(traj) - width})"))
        if a["longest_failure_streak"]:
            s = a["longest_failure_streak"]
            lines.append(f"连续失败：{s['tool']} 连续 {s['length']} 次（步 {s['steps'][0]}–{s['steps'][1]}）")
        if a["gates"]:
            lines += ["", "| 问题类型 | 次数 | 首次步 | 末次步 | 期间模型调用 |", "|---|---:|---:|---:|---:|"]
            for g in a["gates"][:top]:
                lines.append(f"| {g['type'][:80]} | {g['count']} | {g['first_step']} | {g['last_step']} | "
                             f"{g['model_calls_spanned']} |")
                costly.append((g["model_calls_spanned"], label, case, g))
        if a["beliefs"]:
            lines.append("\n模型的自我陈述（检查是否为错误认知）：")
            for b in a["beliefs"][:6]:
                lines.append(f"- 步 {b['step']} · {b['source']}：{b['quote']}")
        lines.append("")
    head = ["# 轨迹与关卡成本", "", "## 最贵的关卡（跨题）", "", "| 期间模型调用 | 版本/题 | 问题类型 | 次数 |",
            "|---:|---|---|---:|"]
    for spent, label, case, g in sorted(costly, key=lambda x: -x[0])[:top]:
        head.append(f"| {spent} | {label}/{case} | {g['type'][:80]} | {g['count']} |")
    return "\n".join(head + [""] + lines), data


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("paths", nargs="+")
    p.add_argument("--case", default="*", help="glob over case ids")
    p.add_argument("--label", help="label for logs whose directory name is not the version")
    p.add_argument("--signal", action="append", default=[])
    p.add_argument("--top", type=int, default=8)
    p.add_argument("--width", type=int, default=1500)
    p.add_argument("--md", type=Path)
    p.add_argument("--json", type=Path)
    a = p.parse_args(argv)
    traces = {k: v for k, v in load(a.paths, a.label).items() if fnmatch.fnmatch(k[1], a.case)}
    text, data = render(traces, a.signal, a.top, a.width)
    if a.md:
        a.md.write_text(text + "\n", encoding="utf-8")
    if a.json:
        a.json.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
