import json
import subprocess
from typing import Any

import pytest
from fastapi.testclient import TestClient
from ppt_eval.audit import run_audit
from ppt_eval.cli import main
from ppt_eval.health import ToolProfiler, build_health, inspect_trace, operation_status, save_health
from ppt_eval.web import create_app


def trace(tmp_path, rows) -> Any:
    path = tmp_path / "trace.jsonl"
    path.write_text("\n".join(json.dumps(r) if not isinstance(r, str) else r for r in rows))
    return path


def test_nested_spans_do_not_double_count_wall_time_and_roundtrip(tmp_path) -> None:
    ticks = iter([0., 1., 2., 5., 8., 10.])
    p = ToolProfiler(tmp_path / "tool-events.jsonl", clock=lambda: next(ticks))
    assert p.invoke("review", lambda: p.invoke("model", lambda: 42, kind="model"), kind="operation") == 42
    s = p.snapshot()
    parent, child = s["calls"]
    assert (parent["duration_s"], parent["self_s"], child["duration_s"]) == (7., 4., 3.)
    assert child["parent_id"] == parent["call_id"]
    assert s["wall_s"] == 10. and s["operation_spans"] == 1 and s["model_calls"] == 1
    parsed = inspect_trace(p.output)
    assert parsed["observed_calls"] == 2
    assert parsed["duplicate_events"] == 0
    assert parsed["calls"][0]["duration_s"] == 7.
    assert parsed["model_calls"] == 1 and parsed["operation_spans"] == 1
    assert all("at" in json.loads(line) for line in p.output.read_text().splitlines())


def test_exception_preserved_without_secret_and_parent_context_restored(tmp_path) -> None:
    p = ToolProfiler(tmp_path / "tools.jsonl")
    err = RuntimeError("secret-should-not-be-in-telemetry")
    with pytest.raises(RuntimeError) as seen:
        p.invoke("bad", lambda: (_ for _ in ()).throw(err))
    assert seen.value is err
    p.invoke("next", lambda: None)
    s = p.snapshot()
    assert s["failed_calls"] == 1 and s["success_rate"] == .5
    assert all(c["parent_id"] is None for c in s["calls"])
    assert "secret-should-not-be-in-telemetry" not in p.output.read_text()
    assert s["calls"][0]["error_type"] == "RuntimeError"


def test_quality_fail_is_successful_execution_and_unknown_is_not_always_skipped() -> None:
    assert operation_status(([{"verdict": "fail"}], [])) == "completed"
    assert operation_status(([{"verdict": "error"}], [])) == "partial"
    assert operation_status(([{"verdict": "unknown"}], [])) == "skipped"
    assert operation_status(([{"verdict": "unknown"}], []), model_attempted=True) == "completed"
    assert operation_status({"status": "error"}) == "error"


def test_legacy_trace_only_counts_calls_and_preserves_unknowns(tmp_path) -> None:
    path = trace(tmp_path, [
        {"kind": "start", "t": 0},
        {"kind": "llm_call", "t": 10, "latency_s": 3, "attempt": 2, "error": "", "response": "private"},
        {"kind": "vlm_call", "t": 12, "latency_s": None, "pages": 10},
        {"kind": "gate", "t": 15, "verdict": "pass"},
    ])
    s = inspect_trace(path)
    assert s["observed_calls"] == s["model_calls"] == 2
    assert s["duration_unknown_calls"] == 1
    assert s["statuses"] == {"unknown": 2} and s["success_rate"] is None
    assert s["wall_s"] is None and s["observed_until_s"] == 15
    assert s["calls"][0]["start_s"] == 7
    assert s["calls"][1]["model"] is None
    assert s["retry_evidence"] == {"calls_with_attempt_gt1": 1, "total_retries": None}
    assert "private" not in json.dumps(s)
    assert path.read_text().count("private") == 1


def test_dedup_ids_dont_merge_similar_independent_calls(tmp_path) -> None:
    s = inspect_trace(trace(tmp_path, [
        {"kind": "tool_call", "call_id": "a", "tool": "search", "status": "completed", "duration_s": 2},
        {"kind": "tool_call", "call_id": "a", "tool": "search", "status": "completed", "duration_s": 2},
        {"kind": "tool_call", "tool": "search", "duration_s": 2},
        {"kind": "tool_call", "tool": "search", "duration_s": 2},
    ]))
    assert s["observed_calls"] == 3 and s["duplicate_events"] == 1
    assert s["tools"][0]["total_s"] == 6


def test_incomplete_and_malformed_lines_are_not_success(tmp_path) -> None:
    s = inspect_trace(trace(tmp_path, [
        {"event": "tool_start", "call_id": "x", "tool": "extract", "start_s": 2},
        "broken", [], {"kind": ["bad"]},
    ]))
    assert s["malformed_lines"] == 3
    assert s["calls"][0]["status"] == "incomplete"
    assert s["calls"][0]["duration_s"] is None and s["success_rate"] is None
    assert build_health(producer=s)["observations"]


@pytest.mark.parametrize("duration", [-1, float("nan"), float("inf"), "2", True, 10 ** 400])
def test_invalid_durations_are_unknown_not_zero(tmp_path, duration) -> None:
    s = inspect_trace(trace(tmp_path, [{"kind": "llm_call", "latency_s": duration, "t": duration}]))
    assert s["duration_unknown_calls"] == 1 and s["tools"][0]["total_s"] is None
    assert s["observed_until_s"] is None
    json.dumps(s, allow_nan=False)


def test_aggregate_overflow_does_not_break_json_report(tmp_path) -> None:
    s = inspect_trace(trace(tmp_path, [{"kind": "llm_call", "latency_s": 1e308}] * 2))
    assert s["tools"][0]["total_s"] is None
    assert s["tools"][0]["avg_s"] == 1e308
    json.dumps(s, allow_nan=False)


def test_invalid_end_before_start_not_valid_duration(tmp_path) -> None:
    s = inspect_trace(trace(tmp_path, [{"kind": "tool_call", "start_s": 10, "end_s": 1, "duration_s": 0}]))
    assert s["calls"][0]["duration_s"] is None


def test_unavailable_inputs_are_distinct_from_measured_zero(tmp_path) -> None:
    assert inspect_trace(None)["status"] == "unavailable"
    assert inspect_trace(tmp_path / "missing")["status"] == "error"
    assert inspect_trace(trace(tmp_path, []))["status"] == "unavailable"
    p = ToolProfiler(tmp_path / "tools.jsonl")
    assert p.snapshot()["status"] == "measured"


def test_render_subprocess_failure_is_captured(tmp_path, monkeypatch) -> None:
    from ppt_eval.render import render_deck
    deck = tmp_path / "in.pptx"
    deck.write_bytes(b"placeholder")
    monkeypatch.setattr("ppt_eval.render.shutil.which", lambda _: "/fake")
    monkeypatch.setattr("ppt_eval.render.subprocess.run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "failed"))
    p = ToolProfiler(tmp_path / "tools.jsonl")
    result = p.invoke("pptx.render", render_deck, deck, tmp_path / "renders", profiler=p,
                      kind="operation", classify=operation_status)
    assert result["status"] == "error"
    s = p.snapshot()
    assert s["failed_calls"] == 2  # Parent and child; not two independent root causes.
    assert s["tool_calls"] == 1
    assert s["calls"][1]["tool"] == "process.soffice"


def test_audit_exports_health_no_models_and_web_links(fixtures, tmp_path) -> None:
    output = tmp_path / "runs" / "one"
    r = run_audit(fixtures["baseline"], output)
    s = r["agent_health"]["auditor"]
    assert s["model_calls"] == r["cost"]["judge_calls"] == 0
    assert s["tool_calls"] > 0
    assert any(c["tool"] == "audit.director" and c["status"] == "skipped" for c in s["calls"])
    assert all((output / f"agent-health.{ext}").exists() for ext in ("json", "md", "html"))
    assert "agent-health.html" in (output / "report.html").read_text()
    client = TestClient(create_app(output.parent))
    assert client.get("/api/runs").json()[0]["tool_calls"] == s["tool_calls"]
    assert client.get("/api/health").json()[0]["has_audit"] is True
    assert client.get("/runs/one/agent-health.html").status_code == 200


def test_cli_health_does_not_run_tools_and_preserves_trace(tmp_path, monkeypatch) -> None:
    import ppt_eval.cli
    monkeypatch.setattr(ppt_eval.cli, "ROOT", tmp_path)
    path = trace(tmp_path, [{"kind": "llm_call", "latency_s": 1}])
    original = path.read_bytes()
    out = tmp_path / "runs" / "health"
    assert main(["health", "--trace", str(path), "--out", str(out)]) == 0
    assert (out / "agent-health.html").exists() and not (out / "report.json").exists()
    assert not (out / "tool-events.jsonl").exists()
    assert path.read_bytes() == original
    client = TestClient(create_app(out.parent))
    assert client.get("/api/runs").json() == []
    assert client.get("/api/health").json()[0]["has_audit"] is False
    assert "独立 Agent 体检" in client.get("/").text
    assert main(["health", "--trace", str(path), "--out", str(out)]) == 2


def test_health_escapes_trace_content(tmp_path) -> None:
    path = trace(tmp_path, [{"kind": "tool_call", "tool": "<script>alert(1)</script>"}])
    save_health(build_health(producer=inspect_trace(path)), tmp_path)
    page = (tmp_path / "agent-health.html").read_text()
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_old_reports_show_uncollected_not_zero(fixtures, tmp_path) -> None:
    output = tmp_path / "one"
    r = run_audit(fixtures["baseline"], output)
    r.pop("agent_health")
    (output / "report.json").write_text(json.dumps(r))
    client = TestClient(create_app(tmp_path))
    record = client.get("/api/runs").json()[0]
    assert record["tool_calls"] is None and record["has_health"] is False
