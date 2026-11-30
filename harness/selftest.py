#!/usr/bin/env python3
"""Offline regression test of the template harness with a scripted fake model.

  python3 selftest.py

Covers: invalid arguments → actionable error, several tool calls in one response, text-only turn →
nudge, retryable model failure → bounded retry, oversized arguments discarded, finish with a missing
artifact rejected, resume after a crash mid-tool (no blind replay), metrics on the trace, enum
checks, the single workspace-path rule (.agent and outside paths), credential-free subprocess env,
unbiased pass@k / pass^k with a shared k, cost per success, per-case (not per-trial) compare, and the
trail.py / backtest.py / matrix.py analysis tools on a synthetic service log.
A fake model is only for regression; real acceptance runs the real model through replay.py.
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path[:0] = [str(here / "runtime"), str(here / "iterate")]
import agent_loop as al  # noqa: E402
import metrics  # noqa: E402


def call(name, args, n=[0]):
    n[0] += 1
    return {"id": f"c{n[0]}", "type": "function",
            "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)}}


class Scripted:
    def __init__(self, script):
        self.script, self.requests = list(script), []

    def complete(self, messages, tools):
        self.requests.append(messages)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"role": "assistant", "content": item.get("text", ""), **({"tool_calls": item["calls"]} if item.get("calls") else {})}, \
            {"prompt_tokens": 100, "completion_tokens": 10}, "stop"


def tool_results(state):
    return [json.loads(m["content"]) for m in state["messages"] if m["role"] == "tool"]


def main():
    root = Path(tempfile.mkdtemp(prefix="harness-selftest-"))
    try:
        ws = root / "ws"
        al.time.sleep = lambda s: None                         # no real backoff in tests
        cfg = al.Config(api_key="", max_steps=12, max_tool_arg_chars=500)
        script = Scripted([
            {"calls": [call("write_file", {"path": "a.md"})]},                         # missing content
            al.ProviderError("HTTP 503: busy", retryable=True),                        # one gateway hiccup
            {"calls": [call("write_file", {"path": "a.md", "content": "hello"}),        # two calls, one turn
                       call("read_file", {"path": "a.md"})]},
            {"calls": [call("write_file", "{\"path\": \"b.md\", \"content\": \"" + "_" * 600 + "\"}")]},  # runaway
            {"text": "I think it is done."},                                           # text only → nudge
            {"calls": [call("finish", {"status": "done", "summary": "x", "artifacts": ["missing.md"]})]},
            {"calls": [call("finish", {"status": "done", "summary": "wrote a.md", "artifacts": ["a.md"]}),
                       call("write_file", {"path": "c.md", "content": "late"})]},       # after finish → skipped
        ])
        agent = al.Agent(ws, al.build_demo_tools(ws), al.SYSTEM_PROMPT, cfg, provider=script, output=lambda s: None)
        state = agent.start("write a.md")
        results = tool_results(state)
        assert state["status"] == "completed", state["status"]
        assert results[0]["ok"] is False and "missing ['content']" in results[0]["error"] and "fix" in results[0]
        assert results[1]["ok"] and results[2]["text"] == "hello" and results[2]["ends_with_newline"] is False
        assert "runaway" in results[3]["error"] and not (ws / "b.md").exists()
        assert "does not exist" in results[4]["error"]
        assert results[5]["ok"] and "Skipped" in results[6]["error"] and not (ws / "c.md").exists()
        assert any("still open" in str(m.get("content")) for m in state["messages"] if m["role"] == "user")
        result = json.loads((ws / ".agent" / "result.json").read_text())
        assert result["artifacts"] == ["a.md"] and result["status"] == "completed"

        m = metrics.case_metrics(ws / ".agent" / "events.jsonl")
        assert m["model_failures"] == 1 and m["model_calls"] == 6 and m["oversized_discarded"] == 1
        assert m["tool_errors"] == 3 and m["nudge_turns"] == 1 and m["status"] == "completed"
        assert m["max_repeat"] == 2 and any("write_file(a.md)×2" in h for h in m["repeat_hotspots"])

        # Crash while a tool runs: resume must answer it as interrupted, not execute it again.
        ws2 = root / "ws2"
        a2 = al.Agent(ws2, al.build_demo_tools(ws2), al.SYSTEM_PROMPT, cfg,
                      provider=Scripted([{"calls": [call("write_file", {"path": "x.md", "content": "1"})]}]), output=lambda s: None)
        original = a2.toolbox.tools["write_file"].fn
        def crash(**kwargs):
            raise KeyboardInterrupt
        a2.toolbox.tools["write_file"].fn = crash
        state = a2.start("write x.md")
        assert state["status"] == "interrupted" and state["pending_call"] is not None
        a2.toolbox.tools["write_file"].fn = original
        a2.provider = Scripted([{"calls": [call("finish", {"status": "blocked", "summary": "stopped"})]}])
        state = a2.resume()
        assert state["status"] == "blocked"
        assert "Interrupted" in tool_results(state)[0]["error"] and not (ws2 / "x.md").exists()
        m2 = metrics.case_metrics(ws2 / ".agent" / "events.jsonl")
        assert m2["interrupted_tools"] == 1 and m2["resumes"] == 1

        # JSON Schema enums are enforced before the tool function runs, and the
        # runtime-owned .agent directory is not exposed through demo file tools.
        enum_box = al.ToolBox()
        @enum_box.add("pick", "Pick one", {"properties": {"value": {"type": "string", "enum": ["a", "b"]}}, "required": ["value"]})
        def pick(value):
            return {"value": value}
        assert enum_box.execute("pick", {"value": "c"})["ok"] is False
        assert "one of" in enum_box.execute("pick", {"value": "c"})["error"]
        assert al.build_demo_tools(ws).execute("read_file", {"path": ".agent/session.json"})["ok"] is False
        assert al.build_demo_tools(ws).execute("write_file", {"path": ".agent/evil", "content": "x"})["ok"] is False
        finish_box = al.ToolBox()
        finish_agent = al.Agent(root / "ws-artifacts", finish_box, "", cfg, provider=Scripted([]), output=lambda s: None)
        finish_agent.state = {"status": "running", "result": None}
        assert finish_box.execute("finish", {"status": "done", "summary": "x", "artifacts": ["../etc/passwd"]})["ok"] is False
        (root / "ws-artifacts" / ".agent").mkdir(parents=True, exist_ok=True)
        (root / "ws-artifacts" / ".agent" / "result.json").write_text("{}")
        rejected = finish_box.execute("finish", {"status": "done", "summary": "x", "artifacts": [".agent/result.json"]})
        assert rejected["ok"] is False and "reserved" in rejected["error"]
        (root / "ws-artifacts" / "out.md").write_text("ok")
        assert finish_box.execute("finish", {"status": "done", "summary": "x",
                                             "artifacts": [str(root / "ws-artifacts" / "out.md")]})["ok"]
        assert finish_agent.state["result"]["artifacts"] == ["out.md"]      # stored workspace-relative

        # Subprocess environments the model can influence carry no credentials.
        al.os.environ.setdefault("LLM_API_KEY", "sk-test")
        env = al.clean_env({"EXTRA": "1"})
        assert "LLM_API_KEY" not in env and env["EXTRA"] == "1" and "PATH" in env

        # Bounded: a model that never calls tools stops after two nudges.
        ws3 = root / "ws3"
        a3 = al.Agent(ws3, al.build_demo_tools(ws3), al.SYSTEM_PROMPT, cfg,
                      provider=Scripted([{"text": "hi"}] * 3), output=lambda s: None)
        assert a3.start("chat").get("status") == "no_finish"

        # Large tool results stay valid JSON, keep ok/next, and point to the saved full result.
        big = al.Agent(root / "ws4", al.ToolBox(), "", al.Config(tool_result_chars=400), provider=Scripted([]))
        content = json.loads(big._tool_content("id1", {"ok": True, "next": "do x", "rows": ["y" * 200] * 50}))
        assert content["truncated"] and content["next"] == "do x" and (root / "ws4" / content["full_result_path"]).exists()

        # Reliability: unbiased estimators, one shared k, cost per success counts failed trials,
        # unknown verdicts are not failures, and compare works per case (never per trial number).
        assert abs(metrics.pass_at_k(4, 2, 2) - 5 / 6) < 1e-9 and abs(metrics.pass_pow_k(4, 2, 2) - 1 / 6) < 1e-9
        assert metrics.pass_pow_k(4, 3, 4) == 0 and metrics.pass_at_k(3, 0, 2) == 0 and metrics.pass_at_k(2, 1, 3) is None
        rows = [{"label": "A", "case": f"c#{i}", "pass": p, "model_calls": 10, "tokens": 100}
                for i, p in enumerate([True, True, False, False], 1)]
        rows += [{"label": "B", "case": f"c#{i}", "pass": p, "model_calls": 5, "tokens": 50}
                 for i, p in enumerate([True, False], 1)]
        rows += [{"label": "B", "case": "old", "pass": None, "model_calls": 3}]
        rel = metrics.reliability_summary(rows)
        a_c = next(r for r in rel["cases"] if r["label"] == "A")
        assert rel["k"] == 2 and a_c["pass_pow_k"] == 0.167 and a_c["calls_per_success"] == 20.0 and a_c["pass_at_1"] == 0.5
        assert next(r for r in rel["cases"] if r["case"] == "old")["pass_at_1"] is None
        run = root / "run"
        run.mkdir()
        (run / "metrics.json").write_text(json.dumps(rows))
        import compare  # noqa: E402
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            compare.main([str(run), "A", "B"])
        report = (run / "compare-A-vs-B.md").read_text()
        assert "| c | ~ 2/4" in report and "~ 1/2" in report and "退步（B 的单次通过率低于 A）：无" in report
        assert "? 未知/1" in report and "k = 2" in report
        iterate_tools(root)
        print("selftest: all checks passed")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def iterate_tools(root: Path) -> None:
    """trail.py / backtest.py / matrix.py on a synthetic service log (cases share one JSONL stream)."""
    import contextlib
    import io
    import trail
    import backtest
    import matrix
    log = root / "svc" / "opt9" / "stdout.log"
    log.parent.mkdir(parents=True)
    ev = [{"event": "task_queued", "case_id": "opt9-e1"}]
    for turn in range(1, 6):
        ev.append({"event": "model_request_started", "case_id": "opt9-e1", "turn": turn})
    ev += [
        {"event": "tool_started", "case_id": "opt9-e1", "turn": 1, "call_id": "a", "tool": "update_notes",
         "arguments": {"note": "assemble_pages 工具不可用，改用手写页面"}},
        {"event": "tool_finished", "case_id": "opt9-e1", "turn": 1, "call_id": "a", "tool": "update_notes", "result": {"ok": True}},
        {"event": "tool_finished", "case_id": "opt9-e1", "turn": 2, "tool": "render", "result": {"ok": True, "attention": {"blocking": [1]}}},
        {"event": "tool_finished", "case_id": "opt9-e1", "turn": 3, "tool": "check", "result": {"ok": False, "issues": [{"code": "x_missing"}]}},
        {"event": "tool_finished", "case_id": "opt9-e1", "turn": 3, "tool": "check", "result": {"ok": False, "issues": [{"code": "x_missing"}]}},
        {"event": "tool_finished", "case_id": "opt9-e1", "turn": 5, "tool": "render", "result": {"ok": True, "attention": {"blocking": [2]}}},
        {"event": "task_completed", "case_id": "opt9-e1"}]
    log.write_text("not json\n" + "\n".join(json.dumps(e, ensure_ascii=False) for e in ev) + "\n")
    with contextlib.redirect_stdout(io.StringIO()):
        trail.main([str(log), "--signal", "attention.blocking", "--json", str(root / "trail.json")])
    a = json.loads((root / "trail.json").read_text())["opt9/e1"]
    assert a["model_calls"] == 5 and a["status"] == "completed" and "check!×2" in a["trajectory"], a
    gate = next(g for g in a["gates"] if "attention.blocking" in g["type"])
    assert gate["count"] == 2 and gate["model_calls_spanned"] == 4          # turn 2 → turn 5
    assert a["longest_failure_streak"]["length"] == 2 and "不可用" in a["beliefs"][0]["quote"]

    # backtest: inherited issues (same code, re-wrapped text) are subtracted; rates per labelled set
    data = root / "bt"
    data.mkdir()
    for name, body in {"in.txt": "OVER:竞争壁垒。", "bad.txt": "OVER:壁垒。\nOVER:新问题", "good.txt": "fine"}.items():
        (data / name).write_text(body)
    (data / "chk.py").write_text("def issues(p):\n    return [{'code': l.split(':')[0], 'text': l.split(':')[1]}"
                                 " for l in p.read_text().splitlines() if l.startswith('OVER')]\n")
    (data / "pairs.json").write_text(json.dumps({str(data / "bad.txt"): str(data / "in.txt")}))
    with contextlib.redirect_stdout(io.StringIO()):
        backtest.main(["--check", f"{data / 'chk.py'}:issues", "--bad", str(data / "bad.txt"), "--good",
                       str(data / "good.txt"), "--pairs", str(data / "pairs.json"), "--jobs", "1",
                       "--json", str(data / "out.json")])
    out = json.loads((data / "out.json").read_text())
    bad = next(r for r in out["rows"] if r["set"] == "bad")
    assert bad["inherited"] == 1 and bad["counted"] == 1 and out["summary"]["good"]["fired"] == 0

    # matrix: trials averaged per case, failures flagged, group sums
    for lab, rows in {"A": [{"case": "c1#1", "model_calls": 10}, {"case": "c1#2", "model_calls": 20},
                            {"case": "e1", "model_calls": 5, "status": "failed"}],
                      "B": [{"case": "c1", "model_calls": 12}, {"case": "e1", "model_calls": 4}]}.items():
        (root / f"m{lab}").mkdir()
        (root / f"m{lab}" / "metrics.json").write_text(json.dumps(rows))
    with contextlib.redirect_stdout(io.StringIO()):
        matrix.main(["--run", f"A={root / 'mA'}", "--run", f"B={root / 'mB'}", "--out", str(root / "mx")])
    md = (root / "mx.md").read_text()
    assert "| c1 | 15 (n=2) | 12 |" in md and "5 ✗" in md and "**20**" in md, md


if __name__ == "__main__":
    main()
