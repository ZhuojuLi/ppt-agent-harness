#!/usr/bin/env python3
"""One line per tool call for one case of a replay docker log: time, turn, tool, args gist, result gist.

python3 scripts/case_trail.py reports/opt49/live-c/o49c/docker-stdout.log o49c-books
"""
import json
import sys
from datetime import datetime
from typing import Any

if __package__:
    from .replay_issues import extract_issues
else:
    from replay_issues import extract_issues


def gist_args(tool, args) -> Any:
    if not isinstance(args, dict):
        return ""
    if tool == "patch_pptd":
        ups = args.get("updates") or []
        keys = sorted({k for u in ups if isinstance(u, dict) for k in u if k != "elementId"})
        return f"{args.get('path')} p{args.get('page', '')} n={len(ups)} {','.join(keys)}"
    if tool in ("check_edit_content", "read_pptd"):
        return " ".join(f"{k}={v}" for k, v in args.items() if k in ("path", "page", "source_page"))
    if tool == "record_changes":
        entries = args.get("entries") or []
        acts = {}
        for e in entries if isinstance(entries, list) else []:
            if isinstance(e, dict):
                acts[e.get("action", "?")] = acts.get(e.get("action", "?"), 0) + 1
        return f"n={len(entries) if isinstance(entries, list) else '?'} {acts}"
    if tool == "shell":
        return str(args.get("command", ""))[:110].replace("\n", " ")
    if tool in ("write_file", "edit_file"):
        return str(args.get("path"))
    return json.dumps(args, ensure_ascii=False)[:110]


def gist_result(tool, result) -> Any:
    if not isinstance(result, dict):
        return str(result)[:120]
    issues = extract_issues(result)
    if result.get("ok", True) and not issues and tool not in ("check_edit_content", "render_pptd", "record_changes"):
        return "ok"
    if result.get("error"):
        return "ERR " + str(result["error"])[:150]
    codes = {}
    for issue in issues:
        codes[issue["code"]] = codes.get(issue["code"], 0) + 1
    extra = ""
    if tool == "render_pptd":
        cc = result.get("content_check") or {}
        att = result.get("attention") or {}
        extra = f" content_issues={cc.get('issue_count')} blocking={len(extract_issues({'attention': att}))}"
    if tool == "record_changes":
        extra = f" registered={result.get('registered_atoms')} problems={len(result.get('problems') or [])}"
    return f"ok={result.get('ok')} n={len(issues)} {codes}{extra}"


def main(path, case) -> None:
    start, pending = None, {}
    for line in open(path, encoding="utf-8"):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if e.get("case_id") != case:
            continue
        ts = datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00"))
        start = start or ts
        t = (ts - start).total_seconds()
        ev = e.get("event")
        if ev == "tool_started":
            pending[e.get("call_id")] = gist_args(e["tool"], e.get("arguments"))
        elif ev == "tool_finished":
            print(f"{t:7.0f}s t{e.get('turn', ''):>3} {e['tool']:<19} {pending.pop(e.get('call_id'), ''):<70} -> "
                  f"{gist_result(e['tool'], e.get('result'))}")
        elif ev in ("context_compacted", "session_stopped", "task_failed", "model_request_failed"):
            print(f"{t:7.0f}s ---- {ev} {e.get('error', '')}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
