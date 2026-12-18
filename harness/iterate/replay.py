#!/usr/bin/env python3
"""Run a fixed case set against one or more agent variants concurrently (outer harness).

  python3 replay.py --cases cases.json \
      --variant base="python3 /path/old/agent_loop.py --workspace {workspace} --task-file {task_file}" \
      --variant opt1="python3 /path/new/agent_loop.py --workspace {workspace} --task-file {task_file}" \
      [--only c1,c3] [--trials 2] [--concurrency 6] [--timeout 1800] [--run-dir reports/replay-xxx]

cases.json: {"c1": {"task": "...", "files": ["inputs/a.pdf"], "note": "why this case exists",
                    "expect": "completed" | "blocked",          # default completed; include should-refuse cases
                    "check": "shell command run inside the workspace, exit 0 = pass"}, ...}
            or a list of {"id": ..., "task": ...}. Relative file paths are resolved from cases.json's folder.
A case passes when status == expect and its check (if any) exits 0.

Each (variant, case, trial) gets a clean workspace: RUN/<label>/<case>[#t]/workspace, with input files
copied into workspace/inputs/. Placeholders in the command: {workspace} {task_file} {case} {label}.
Writes RUN/summary.json, then metrics.json/metrics.md via metrics.py. Real model usage is incurred.

Same model, same cases, same time window for every variant: gateway speed drifts during the day, so
only variants run side by side are comparable (ppt-agent-harness lesson).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import metrics  # noqa: E402


def load_cases(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = {c["id"]: c for c in data} if isinstance(data, list) else data
    for case in cases.values():
        case["files"] = [str((path.parent / f).resolve()) for f in case.get("files", [])]
    return cases


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def contract(args, variants: dict) -> dict:
    """What this run can support a claim about, recorded by code rather than by memory (P3).

    For each variant: the exact command and a hash of every existing file it names (agent code,
    prompts, configs). Env files are listed by name only. Model, step budget and retry settings live
    in each session's events (session_started) and in the command flags."""
    out = {"cases_file": str(args.cases.resolve()), "cases_sha256": sha256(args.cases), "trials": args.trials,
           "timeout_seconds": args.timeout, "concurrency": args.concurrency, "python": sys.version.split()[0],
           "variants": {}}
    for label, command in variants.items():
        files = {}
        for token in shlex.split(command):
            path = Path(token)
            if "{" not in token and path.is_file():
                files[str(path.resolve())] = "env file (not hashed)" if ".env" in path.name else sha256(path)
        out["variants"][label] = {"command": command, "files": files}
    return out


def run_one(label: str, command: str, case_id: str, case: dict, case_dir: Path, timeout: int) -> dict:
    workspace = case_dir / "workspace"
    (workspace / "inputs").mkdir(parents=True)
    for source in case["files"]:
        src = Path(source)
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, workspace / "inputs" / src.name)
    task_file = case_dir / "task.txt"
    task_file.write_text(case["task"], encoding="utf-8")
    argv = shlex.split(command.format(workspace=shlex.quote(str(workspace)), task_file=shlex.quote(str(task_file)),
                                      case=shlex.quote(case_id), label=shlex.quote(label)))
    started = time.monotonic()
    record = {"label": label, "case": case_dir.name}
    with (case_dir / "stdout.log").open("w", encoding="utf-8") as log:
        try:
            proc = subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
            record["exit_code"] = proc.returncode
        except subprocess.TimeoutExpired:
            record["exit_code"] = None
            record["status"] = "timeout"
    record["seconds"] = round(time.monotonic() - started, 1)
    result = workspace / ".agent" / "result.json"
    if result.exists():
        record.update({k: v for k, v in json.loads(result.read_text()).items() if k in ("status", "stop_reason", "steps")})
    record["expected"] = case.get("expect", "completed")
    if case.get("check"):
        # Outcome grader: judge the files the agent produced, not the path it took or what it claims.
        try:
            check = subprocess.run(case["check"], shell=True, cwd=workspace, capture_output=True, text=True, timeout=120)
            record["check_ok"] = check.returncode == 0
            (case_dir / "check.log").write_text(check.stdout + check.stderr, encoding="utf-8")
        except subprocess.TimeoutExpired:
            record["check_ok"] = False
    record["pass"] = record.get("status") == record["expected"] and record.get("check_ok", True)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    return record


def main(argv=None) -> Any:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--variant", action="append", required=True, help="LABEL=COMMAND (repeatable)")
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--trials", type=int, default=1, help="runs per case; >1 shows run-to-run variance")
    parser.add_argument("--concurrency", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=1800, help="seconds per case run")
    parser.add_argument("--run-dir", type=Path)
    args = parser.parse_args(argv)
    variants = dict(v.split("=", 1) for v in args.variant)
    if len(variants) != len(args.variant):
        parser.error("variant labels must be unique")
    cases = load_cases(args.cases)
    selected = args.only.split(",") if args.only else list(cases)
    unknown = [c for c in selected if c not in cases]
    if unknown:
        parser.error(f"unknown case ids {unknown}; known: {list(cases)}")
    run_dir = args.run_dir or Path("reports") / ("replay-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    run_dir.mkdir(parents=True)
    jobs = []
    # Interleave variants so that each pair of runs sees the same gateway conditions.
    for case_id in selected:
        for trial in range(args.trials):
            for label, command in variants.items():
                name = case_id if args.trials == 1 else f"{case_id}#{trial + 1}"
                jobs.append((label, command, case_id, cases[case_id], run_dir / label / name, args.timeout))
    recorded = contract(args, variants)          # hash code BEFORE running, so edits during a run show up
    with ThreadPoolExecutor(args.concurrency) as pool:
        results = list(pool.map(lambda job: run_one(*job), jobs))
    summary = {"run": str(run_dir), "started": run_dir.name, "variants": variants, "cases": selected,
               "trials": args.trials, "contract": recorded, "results": results}
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    metrics.main(run_dir)
    print(f"\nrun dir: {run_dir}")
    return 0 if all(r.get("pass") for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
