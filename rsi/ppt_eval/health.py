"""Evidence-based tool telemetry. Counting never needs an LLM."""
from __future__ import annotations

import html
import json
import math
import time
from collections import Counter
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path

from .common import digest, write_json


def number(value):
    try:
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


def _union(intervals):
    end = total = 0.0
    for start, stop in sorted(intervals):
        total += max(0., stop - max(start, end))
        end = max(end, stop)
    return total


class ToolProfiler:
    """Instrument registered boundaries, preserving nested spans and exceptions.

    No prompts, arguments, results, credentials or exception messages are logged.
    Wall time covers this profiler's lifetime up to snapshot, excluding report writing.
    """
    def __init__(self, output: Path, *, clock=None):
        self.output = output
        self.clock = clock or time.monotonic
        self.t0 = self.clock()
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.calls = []
        self._parent = ContextVar(f"tool_parent_{id(self)}", default=None)

    def _event(self, row):
        self.output.parent.mkdir(parents=True, exist_ok=True)
        with self.output.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), **row}, ensure_ascii=False, allow_nan=False) + "\n")

    def invoke(self, name, fn, *args, kind="tool", details=None, classify=None, **kwargs):
        start = self.clock() - self.t0
        row = {"call_id": f"call-{len(self.calls) + 1:05d}", "parent_id": self._parent.get(),
               "tool": name, "kind": kind, "start_s": start, "end_s": None,
               "duration_s": None, "status": "incomplete", "details": details or {}}
        self.calls.append(row)
        self._event({"event": "tool_start", **row})
        token = self._parent.set(row["call_id"])
        try:
            value = fn(*args, **kwargs)
            row["status"] = classify(value) if classify else "completed"
            if row["status"] not in {"completed", "error", "partial", "skipped"}:
                raise ValueError("Invalid telemetry classification")
            return value
        except BaseException as exc:
            row.update(status="error", error_type=type(exc).__name__)
            raise
        finally:
            self._parent.reset(token)
            row["end_s"] = self.clock() - self.t0
            row["duration_s"] = max(0., row["end_s"] - start)
            self._event({"event": "tool_end", **row})

    def snapshot(self):
        calls = [dict(c) for c in self.calls]
        for call in calls:
            children = [(max(call["start_s"], c["start_s"]), min(call["end_s"], c["end_s"]))
                        for c in calls if c["parent_id"] == call["call_id"]
                        and c["end_s"] is not None and call["end_s"] is not None]
            call["self_s"] = max(0., call["duration_s"] - _union(children)) if call["duration_s"] is not None else None
        return summarize(calls, scope="auditor", status="measured", wall_s=self.clock() - self.t0,
                         started_at=self.started_at,
                         note="本次审计已埋点边界的实测值；含父子操作，inclusive 耗时不可相加当总耗时。self_s 扣除直接子调用时间并集。初始化、报告写出及未埋点 Python 操作不在工具清单内。")


def operation_status(value, *, model_attempted=False):
    """Bad slide verdicts are successful executions, not broken tools."""
    if isinstance(value, dict):
        status = value.get("status")
        return "error" if status == "error" else "partial" if status == "partial" else "skipped" if status in {"unknown", "not_run", "unavailable"} else "completed"
    if isinstance(value, tuple) and value and isinstance(value[0], list):
        checks = value[0]
        if any(c.get("verdict") == "error" for c in checks):
            return "partial"
        if not checks or all(c.get("verdict") in {"unknown", "not_applicable"} for c in checks):
            return "completed" if model_attempted else "skipped"
    return "completed"


def summarize(calls, *, scope, status, wall_s=None, note="", **extra):
    groups = {}
    for c in calls:
        key = c["tool"]
        g = groups.setdefault(key, {"tool": key, "count": 0, "statuses": Counter(), "durations": []})
        g["count"] += 1
        g["statuses"][c["status"]] += 1
        if number(c.get("duration_s")) is not None:
            g["durations"].append(c["duration_s"])
    tools = []
    for g in groups.values():
        ds = g.pop("durations")
        tools.append({**g, "statuses": dict(g["statuses"]), "timed_count": len(ds),
                      "total_s": number(sum(ds)) if ds else None,
                      "avg_s": math.fsum(v / len(ds) for v in ds) if ds else None, "max_s": max(ds) if ds else None})
    statuses = Counter(c["status"] for c in calls)
    return {"scope": scope, "status": status, "wall_s": wall_s, "observed_calls": len(calls),
            "model_calls": sum(c["kind"] == "model" for c in calls),
            "tool_calls": sum(c["kind"] == "tool" for c in calls),
            "operation_spans": sum(c["kind"] == "operation" for c in calls),
            "statuses": dict(statuses), "failed_calls": statuses["error"],
            "duration_unknown_calls": sum(number(c.get("duration_s")) is None for c in calls),
            "success_rate": statuses["completed"] / (statuses["completed"] + statuses["error"])
            if statuses["completed"] + statuses["error"] else None,
            "tools": sorted(tools, key=lambda x: (-(x["total_s"] or 0), x["tool"])),
            "calls": calls, "note": note, **extra}


def inspect_trace(path: Path | None):
    """Read old producer traces and our paired-span format, without replaying tools.

    Legacy model events are observations, not proof of all network attempts.
    Explicit IDs allow start/end pairing and deduplication. No fuzzy deduplication.
    """
    note = ("仅统计 trace 可见调用；gate/start/pattern 等事件不计作工具。缺失耗时、状态、模型及 token 均未知。"
            "旧日志不能还原未记录的工具或完整重试次数；attempt>1 仅为重试线索。最大 t 是观测终点，不是完整生成耗时。")
    if path is None:
        return summarize([], scope="producer", status="unavailable", note="未提供生成 agent trace。")
    path = path.resolve()
    from .producer import is_native_trace, trace_calls
    if is_native_trace(path):
        try:
            before = digest(path)
            calls, events, duplicates = trace_calls(path)
            unchanged = digest(path) == before
            return summarize(calls, scope="producer", status="partial" if unchanged else "error",
                note="读取ppt_agent宿主事件；模型请求与工具起止配对。工具返回质量检查失败不等于执行器失败。未知用量和未结束调用保留。",
                path=str(path), trace_sha256=before, input_unchanged=unchanged, event_counts=dict(events),
                observed_until_s=max((c['end_s'] for c in calls if c.get('end_s') is not None), default=None),
                malformed_lines=0, duplicate_events=duplicates, warnings=[],
                retry_evidence={"calls_with_attempt_gt1": 0, "total_retries": None})
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return summarize([], scope="producer", status="error", note="ppt_agent日志无法解析：" + str(exc), path=str(path))
    try:
        before = digest(path)
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return summarize([], scope="producer", status="error", note="trace 无法读取。", path=str(path))
    records, observed, warnings = {}, Counter(), []
    malformed = 0
    observed_until = None
    duplicates = 0
    for line_num, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError()
        except (ValueError, TypeError):
            malformed += 1
            continue
        kind = row.get("event", row.get("kind", "unknown"))
        if not isinstance(kind, str):
            malformed += 1
            continue
        observed[kind] += 1
        t = number(row.get("t", row.get("end_s")))
        if t is not None:
            observed_until = max(observed_until or 0., t)
        if kind not in {"llm_call", "vlm_call", "tool_call", "tool_start", "tool_end"}:
            continue
        explicit_id = row.get("call_id")
        key = f"id:{explicit_id}" if isinstance(explicit_id, str) and explicit_id else f"line:{line_num}"
        name = row.get("tool", row.get("name", kind))
        name = name[:200] if isinstance(name, str) else kind
        existing = records.get(key)
        if existing:
            # End replaces start; a repeated final event is counted once and flagged.
            if kind == "tool_end" and existing.pop("_pending", False):
                pass
            else:
                duplicates += 1
                continue
        state = row.get("status")
        state = state if isinstance(state, str) else None
        if kind == "tool_start":
            state = "incomplete"
        elif row.get("error") or state in {"error", "failed", "timeout"} or row.get("ok") is False:
            state = "error"
        elif state in {"completed", "success", "pass", "ok"} or row.get("ok") is True:
            state = "completed"
        elif state not in {"skipped", "incomplete", "partial"}:
            state = "unknown"
        duration = number(row.get("duration_s", row.get("latency_s", row.get("wall_s"))))
        start = number(row.get("start_s"))
        end = number(row.get("end_s"))
        method = "recorded" if duration is not None else "unknown"
        if existing:
            start = start if start is not None else existing.get("start_s")
        if start is not None and end is not None:
            if end >= start:
                duration, method = end - start, "paired_timestamps"
            else:
                duration, method = None, "invalid_timestamps"
        if kind == "tool_start":
            duration, method = None, "pending"
        if end is None and t is not None and kind in {"llm_call", "vlm_call"}:
            end = t
            if duration is not None and t >= duration:
                start = t - duration
        details = row.get("details") if isinstance(row.get("details"), dict) else {}
        safe_details = {}
        for field in ("role", "label", "purpose", "mode", "input"):
            value = row.get(field, details.get(field))
            if isinstance(value, str):
                safe_details[field] = value[:200]
        model = row.get("model", details.get("model"))
        attempt = row.get("attempt")
        records[key] = {"call_id": explicit_id if isinstance(explicit_id, str) else key,
                        "parent_id": row.get("parent_id") if isinstance(row.get("parent_id"), str) else None,
                        "tool": existing["tool"] if existing else name,
                        "kind": "model" if kind in {"llm_call", "vlm_call"} or row.get("kind") == "model" else "operation" if row.get("kind") == "operation" else "tool",
                        "status": state, "start_s": start, "end_s": end, "duration_s": duration,
                        "duration_method": method, "model": model[:200] if isinstance(model, str) else None,
                        "details": safe_details,
                        "start_method": "derived_from_completion_minus_latency" if kind in {"llm_call", "vlm_call"} and start is not None and row.get("start_s") is None else "recorded" if start is not None else "unknown",
                        "attempt": attempt if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt >= 1 else None,
                        "_pending": kind == "tool_start"}
    calls = list(records.values())
    for c in calls:
        c.pop("_pending", None)
    if malformed:
        warnings.append(f"{malformed} 行无法解析")
    if duplicates:
        warnings.append(f"{duplicates} 条重复 call_id 事件只计一次")
    try:
        unchanged = digest(path) == before
    except OSError:
        unchanged = False
    if not unchanged:
        warnings.append("读取期间 trace 变化，本次统计不稳定")
    hints = sum(c["attempt"] is not None and c["attempt"] > 1 for c in calls)
    return summarize(calls, scope="producer", status="error" if not unchanged else "partial" if calls or malformed else "unavailable", note=note,
                     path=str(path), trace_sha256=before, input_unchanged=unchanged,
                     observed_until_s=observed_until, event_counts=dict(observed), malformed_lines=malformed,
                     duplicate_events=duplicates, warnings=warnings,
                     retry_evidence={"calls_with_attempt_gt1": hints, "total_retries": None})


def build_health(auditor=None, producer=None):
    scopes = [s for s in (auditor, producer) if s is not None]
    observations = []
    for s in scopes:
        label = "审计 agent" if s["scope"] == "auditor" else "生成 agent"
        if s["failed_calls"]:
            observations.append(f"{label}：记录到 {s['failed_calls']} 次执行失败；父子操作可能对应同一根因。")
        if s["duration_unknown_calls"]:
            observations.append(f"{label}：{s['duration_unknown_calls']} 次调用缺少耗时。")
        if s["statuses"].get("incomplete"):
            observations.append(f"{label}：有开始但没有结束记录，不能断言已完成。")
        timed = [c for c in s["calls"] if number(c.get("duration_s")) is not None]
        if timed:
            slow = max(timed, key=lambda c: c["duration_s"])
            observations.append(f"{label}：最长已知调用 {slow['tool']}，{slow['duration_s']:.3f}s。")
    return {"schema_version": 1, "auditor": auditor, "producer": producer,
            "observations": observations,
            "note": "工具运行统计与 PPT 质量结论独立；不根据调用多或少直接打健康分。success_rate 只使用明确 completed/error 的调用，不把未知算成功。"}


def health_markdown(health):
    def fmt(value):
        return "未知" if value is None else f"{value:.3f}"

    lines = ["# Agent 体检", "", health["note"], ""]
    for scope, label in (("auditor", "审计 agent · 本次实测"), ("producer", "生成 agent · trace 证据")):
        s = health.get(scope)
        lines += [f"## {label}", ""]
        if s is None:
            lines += ["未运行／未提供。", ""]
            continue
        lines += [f"状态：{s['status']}；记录 {s['observed_calls']} 项（工具 {s['tool_calls']}、模型 {s['model_calls']}、父级操作 {s['operation_spans']}）；明确失败 {s['failed_calls']}；耗时缺失 {s['duration_unknown_calls']}。",
                  "", f"实测运行时间：{fmt(s['wall_s'])}s。", "", s["note"], ""]
        if s.get("started_at"):
            lines += [f"运行开始（UTC）：{s['started_at']}。", ""]
        if s.get("retry_evidence"):
            lines += [f"重试线索：{s['retry_evidence']['calls_with_attempt_gt1']} 条记录标注 attempt>1；完整重试次数未知。", ""]
        lines += ["| 工具 / 操作 | 次数 | 状态分布 | 已知耗时次数 | 累计 inclusive 秒 | 平均秒 | 最长秒 |",
                  "|---|---:|---|---:|---:|---:|---:|"]
        for g in s["tools"]:
            name = g["tool"].replace("|", "\\|").replace("\n", " ")
            states = "; ".join(f"{k}: {v}" for k, v in g["statuses"].items())
            lines.append(f"| {name} | {g['count']} | {states} | {g['timed_count']} | {fmt(g['total_s'])} | {fmt(g['avg_s'])} | {fmt(g['max_s'])} |")
        lines += ["", "逐次调用（起止秒数相对于各自运行；缺失为未知）：", "",
                  "| ID | 工具 / 操作 | 角色 / 用途 | 状态 | 开始秒 | 结束秒 | 耗时秒 | 父调用 |", "|---|---|---|---|---:|---:|---:|---|"]
        for c in s["calls"]:
            clean = lambda v: str(v or "—").replace("|", "\\|").replace("\n", " ")
            detail = " / ".join(v for v in c.get("details", {}).values() if isinstance(v, str))
            lines.append(f"| {clean(c['call_id'])} | {clean(c['tool'])} | {clean(detail)} | {c['status']} | {fmt(c.get('start_s'))} | {fmt(c.get('end_s'))} | {fmt(c.get('duration_s'))} | {clean(c.get('parent_id'))} |")
        lines += [""]
        for warning in s.get("warnings", []):
            lines.append(f"- {warning}")
    lines += ["## 观察", "", *[f"- {v}" for v in health["observations"]], "",
              "原始调用和统计口径见 agent-health.json；审计 agent 的开始/结束事件见 tool-events.jsonl。", ""]
    return "\n".join(lines)


def save_health(health, output):
    write_json(output / "agent-health.json", health)
    md = health_markdown(health)
    (output / "agent-health.md").write_text(md, encoding="utf-8")
    # Render deterministic Markdown subset; escape all untrusted strings first.
    rendered, table = [], False
    for line in md.splitlines():
        if line.startswith("|"):
            if not table:
                rendered.append("<div class='table'><table>")
                table = True
            if line.startswith("|---"):
                continue
            cells = line.strip("|").split(" | ")
            rendered.append("<tr>" + "".join(f"<td>{html.escape(c.strip())}</td>" for c in cells) + "</tr>")
        else:
            if table:
                rendered.append("</table></div>")
                table = False
            level = len(line) - len(line.lstrip("#"))
            tag = f"h{level}" if level in {1, 2} else "p"
            content = line[level:].strip() if level in {1, 2} else line
            if content:
                rendered.append(f"<{tag}>{html.escape(content)}</{tag}>")
    if table:
        rendered.append("</table></div>")
    (output / "agent-health.html").write_text("<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'><title>Agent 体检</title>"
        "<style>body{font:15px/1.7 system-ui;background:#f4f5f3;color:#18262b;max-width:1200px;margin:40px auto;padding:0 24px}"
        "table{border-collapse:collapse;background:white;width:100%}td{padding:9px;border-bottom:1px solid #dce2df;white-space:nowrap}"
        ".table{overflow-x:auto}a{color:#28644f}p{overflow-wrap:anywhere}</style>"
        "<p><a href='agent-health.json'>完整 JSON</a> · <a href='agent-health.md'>Markdown</a></p>"
        + "\n".join(rendered) + "</html>", encoding="utf-8")
