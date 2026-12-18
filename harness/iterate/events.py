#!/usr/bin/env python3
"""Load agent traces from different log shapes into one normalised event list (outer harness).

Used by trail.py; import it from your own scripts too:

    from events import load
    traces = load(["reports/replay-XXXX"])            # {(label, case): [event, ...]}

Accepted inputs (mix freely):
  * a replay run dir           RUN/<label>/<case>/workspace/.agent/events.jsonl   (templates/runtime + replay.py)
  * a session workspace        WS/.agent/events.jsonl (+ session.json for the model's own words)
  * any JSONL stream / log     one JSON object per line with a case field (e.g. a service's docker stdout,
                               where many cases share one file). Non-JSON lines are ignored.

Normalised event: {"label", "case", "kind", "step", "tool", "ok", "error", "result", "args", "seconds", "text"}
  kind: model_request | model_failed | model_response | tool | text | stop | other
Field names differ between harnesses (step/turn, seconds/duration_seconds, arguments/args, case_id/case);
both spellings are read. Tool arguments are joined from tool_started onto the finished event by call id.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CASE_FIELDS = ("case_id", "case", "task_id", "session_id")


def _num(*values) -> Any:
    for v in values:
        if isinstance(v, (int, float)):
            return v
    return None


def normalise(raw: dict, label: str, case: str) -> dict:
    kind = raw.get("event") or raw.get("type") or ""
    result = raw.get("result") if isinstance(raw.get("result"), dict) else None
    e = {"label": label, "case": case, "step": _num(raw.get("step"), raw.get("turn")),
         "seconds": _num(raw.get("seconds"), raw.get("duration_seconds")), "tool": raw.get("tool"),
         "result": result, "args": raw.get("arguments") if raw.get("arguments") is not None else raw.get("args"),
         "id": raw.get("id") or raw.get("call_id"), "ts": raw.get("ts") or raw.get("timestamp"), "raw_kind": kind}
    if kind == "model_request_started":
        e["kind"] = "model_request"
    elif kind == "model_request_failed":
        e["kind"], e["error"] = "model_failed", raw.get("error")
    elif kind == "model_response":
        e["kind"], e["text"] = "model_response", raw.get("content") or raw.get("text") or ""
    elif kind == "tool_started":
        e["kind"] = "tool_started"
    elif kind == "tool_finished":
        ok = raw.get("ok")
        if ok is None:
            ok = bool(result.get("ok", True)) if result else True
        error = raw.get("error") or (result.get("error") if result else None)
        e.update(kind="tool", ok=bool(ok), error=error)
    elif kind in ("session_stopped", "task_completed", "task_failed"):
        e.update(kind="stop", status=raw.get("status") or kind.removeprefix("task_"), error=raw.get("error"))
    else:
        e["kind"] = "other"
    return e


def _join_args(events: list) -> list:
    started = {}
    out = []
    for e in events:
        if e["kind"] == "tool_started":
            if e.get("id"):
                started[e["id"]] = e.get("args")
            continue
        if e["kind"] == "tool" and e.get("args") is None and e.get("id") in started:
            e["args"] = started[e["id"]]
        out.append(e)
    return out


def _session_texts(workspace: Path, label: str, case: str) -> list:
    """The model's own words from session.json (the template logs only text length in events)."""
    path = workspace / ".agent" / "session.json"
    if not path.exists():
        return []
    try:
        messages = json.loads(path.read_text(encoding="utf-8")).get("messages") or []
    except (OSError, ValueError):
        return []
    step, out = 0, []
    for m in messages:
        if m.get("role") == "assistant":
            step += 1
            if m.get("content"):
                out.append({"label": label, "case": case, "kind": "text", "step": step, "text": str(m["content"])})
    return out


def _read_jsonl(path: Path) -> Any:
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            yield json.loads(line)
        except ValueError:
            continue


def load(paths, label: str | None = None, strip_label_prefix: bool = True) -> dict:
    """Return {(label, case): [normalised events in order]}."""
    traces: dict = {}

    def add(key, events) -> None:
        traces.setdefault(key, []).extend(events)

    for p in map(Path, paths):
        if p.is_dir():
            files = sorted(p.glob("*/*/workspace/.agent/events.jsonl")) or sorted(p.glob("*/.agent/events.jsonl"))
            if (p / ".agent" / "events.jsonl").exists():
                files = [p / ".agent" / "events.jsonl"]
            if not files:                        # a directory of service logs
                for f in sorted(p.rglob("*.log")) + sorted(p.rglob("*.jsonl")):
                    traces_from = load([f], label, strip_label_prefix)
                    for k, v in traces_from.items():
                        add(k, v)
                continue
            for f in files:
                ws = f.parent.parent
                if ws.name == "workspace":       # replay layout RUN/<label>/<case>/workspace
                    lab, case = ws.parent.parent.name, ws.parent.name
                else:
                    lab, case = label or "-", ws.name
                events = [normalise(r, lab, case) for r in _read_jsonl(f)]
                events = _join_args(events) + _session_texts(ws, lab, case)
                add((lab, case), sorted(events, key=lambda e: (e.get("step") or 0, e["kind"] != "text")))
        elif p.is_file():
            per_case: dict = {}
            for r in _read_jsonl(p):
                case = next((str(r[k]) for k in CASE_FIELDS if r.get(k)), None)
                if case is None:
                    continue
                lab = label or p.parent.name
                if strip_label_prefix and case.startswith(f"{lab}-"):
                    case = case[len(lab) + 1:]
                per_case.setdefault((lab, case), []).append(normalise(r, lab, case))
            for k, v in per_case.items():
                add(k, _join_args(v))
    return traces


def model_calls(events: list) -> int:
    return sum(e["kind"] == "model_request" for e in events) or sum(e["kind"] == "model_response" for e in events)
