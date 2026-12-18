#!/usr/bin/env python3
"""Backtest a new check/gate on artifacts you already have BEFORE a live run (outer harness).

  python3 backtest.py --check my_checks.py:overflow_issues \
      --bad 'reports/opt19/**/e14.pptx' --good 'reports/v1.4/**/*.pptx' \
      --input 'inputs/originals/*.pptx' --stage 'reports/opt20/**/renders/*/deck.pptx' \
      [--pairs pairs.json] [--where severity=block] [--jobs 6] [--md backtest.md]

The check is any function  f(path) -> list of issues  (dicts with at least "code"; "text"/"page" help,
or plain strings). Each glob is a labelled set:
  --bad    known-bad artifacts: the gate should fire           → reported as hit rate
  --good   accepted artifacts: the gate should stay quiet       → reported as false-alarm rate
  --input  the users' ORIGINAL inputs: what fires here is inherited, not caused by the agent;
           a gate must not block on these (subtract them, see --pairs)
  --stage  intermediate artifacts from old trajectories (renders/checkpoints mid-run). Gates fire
           mid-run, so this is where their real cost shows; final deliverables are already fixed.
--pairs JSON {artifact_glob: input_path}: issues also present in that input are reported as inherited.
Matching tolerates small drift: same code and one text is a suffix/prefix of the other (a line that
re-wrapped after an edit), so "竞争壁垒。" in the input and "壁垒。" in the output count as the same.
--where k=v keeps only issues with that field value (e.g. severity=block) for the rates.

Why: in ppt-agent-harness opt20 a correct new gate still sank a live case, because issues inherited from the
input re-appeared with slightly different text and were blamed on the agent (~40 model calls). Running
the gate over inputs, good/bad outputs and mid-run artifacts first exposes such blind spots for free.
"""
from __future__ import annotations

import argparse
import fnmatch
import glob
import importlib.util
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any


def load_check(spec: str) -> Any:
    file, _, name = spec.rpartition(":")
    if not file or not name:
        raise SystemExit("--check must be path/to/module.py:function")
    module_spec = importlib.util.spec_from_file_location(Path(file).stem, file)
    module = importlib.util.module_from_spec(module_spec)
    sys.path.insert(0, str(Path(file).resolve().parent))
    module_spec.loader.exec_module(module)
    return getattr(module, name)


_CHECK = None


def _init(spec) -> None:
    global _CHECK
    _CHECK = load_check(spec)


def _run(path) -> Any:
    try:
        issues = _CHECK(Path(path)) or []
        return path, [i if isinstance(i, dict) else {"code": str(i), "text": str(i)} for i in issues], None
    except Exception as exc:  # noqa: BLE001 - a crashing check is a finding too
        return path, [], f"{type(exc).__name__}: {exc}"[:200]


def same_issue(a: dict, b: dict) -> bool:
    if a.get("code") != b.get("code"):
        return False
    x, y = str(a.get("text", "")).strip(), str(b.get("text", "")).strip()
    return x == y or (min(len(x), len(y)) >= 2 and (x.endswith(y) or y.endswith(x) or x.startswith(y) or y.startswith(x)))


def keep(issue: dict, where: list) -> bool:
    return all(str(issue.get(k)) == v for k, v in where)


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--check", required=True)
    for name in ("bad", "good", "input", "stage"):
        p.add_argument(f"--{name}", action="append", default=[])
    p.add_argument("--pairs", type=Path)
    p.add_argument("--where", action="append", default=[], help="field=value filter for rates")
    p.add_argument("--jobs", type=int, default=6)
    p.add_argument("--md", type=Path)
    p.add_argument("--json", type=Path)
    a = p.parse_args(argv)
    where = [tuple(w.split("=", 1)) for w in a.where]
    sets = {}
    for name in ("bad", "good", "input", "stage"):
        for pattern in getattr(a, name):
            for f in sorted(glob.glob(pattern, recursive=True)):
                sets.setdefault(str(Path(f).resolve()), name)
    pairs = json.loads(a.pairs.read_text()) if a.pairs else {}
    inputs_needed = {str(Path(v).resolve()) for v in pairs.values()}
    todo = sorted(set(sets) | inputs_needed)
    if not todo:
        raise SystemExit("no files matched")
    with ProcessPoolExecutor(a.jobs, initializer=_init, initargs=(a.check,)) as pool:
        results = {path: (issues, err) for path, issues, err in pool.map(_run, todo)}

    def baseline(path) -> Any:
        for pattern, inp in pairs.items():
            if fnmatch.fnmatch(path, str(Path(pattern).resolve())) or fnmatch.fnmatch(path, pattern):
                return results.get(str(Path(inp).resolve()), ([], None))[0]
        return []

    rows, summary = [], {}
    for path in sorted(sets):
        kind = sets[path]
        issues, err = results[path]
        inherited = [i for i in issues if any(same_issue(i, b) for b in baseline(path))]
        new = [i for i in issues if i not in inherited]
        counted = [i for i in new if keep(i, where)]
        rows.append({"set": kind, "file": path, "issues": len(issues), "inherited": len(inherited),
                     "counted": len(counted), "error": err,
                     "examples": [{k: i.get(k) for k in ("code", "page", "text", "severity") if k in i} for i in counted[:3]]})
        s = summary.setdefault(kind, {"files": 0, "fired": 0, "crashed": 0})
        s["files"] += 1
        s["fired"] += bool(counted)
        s["crashed"] += bool(err)
    lines = ["# 检查回测", "", f"检查：`{a.check}`；计数条件：{a.where or '全部'}", "",
             "| 集合 | 文件数 | 触发 | 崩溃 | 解读 |", "|---|---:|---:|---:|---|"]
    meaning = {"bad": "命中率：应接近全部", "good": "误报：应接近 0", "input": "原稿自带：交付闸门须扣除",
               "stage": "中途产物：实跑时会在这里触发"}
    for kind in ("bad", "good", "input", "stage"):
        if kind in summary:
            s = summary[kind]
            lines.append(f"| {kind} | {s['files']} | {s['fired']} | {s['crashed']} | {meaning[kind]} |")
    lines += ["", "| 集合 | 文件 | 问题 | 原稿已有 | 计入 | 示例 |", "|---|---|---:|---:|---:|---|"]
    for r in rows:
        name = "/".join(Path(r["file"]).parts[-3:])
        ex = r["error"] or "; ".join(f"{e.get('code')} p{e.get('page', '')} {str(e.get('text', ''))[:20]}" for e in r["examples"])
        lines.append(f"| {r['set']} | {name} | {r['issues']} | {r['inherited']} | {r['counted']} | {ex} |")
    text = "\n".join(lines)
    if a.md:
        a.md.write_text(text + "\n", encoding="utf-8")
    if a.json:
        a.json.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
