"""Read-only report browser. No production generation or editing endpoints."""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from .common import ROOT


def create_app(runs: Path | None = None) -> FastAPI:
    directory = (runs or ROOT / "artifacts" / "runs").resolve()
    app = FastAPI(title="PPT Eval · 审计工作台")

    @app.get("/api/runs")
    def list_runs() -> Any:
        results = []
        for p in sorted(directory.glob("*/report.json"), reverse=True):
            if not p.resolve().is_relative_to(directory):
                continue
            try:
                r = json.loads(p.read_text())
                health = r.get("agent_health", {}).get("auditor")
                results.append({"id": p.parent.name, "case": r["case"]["id"], "query": r["case"]["query"],
                                "decision": r["summary"]["decision"], "coverage": r["summary"]["evaluation_status"],
                                "findings": len(r["findings"]), "judge_calls": r["cost"]["judge_calls"],
                                "tool_calls": health["tool_calls"] if health else None,
                                "tool_failures": health["failed_calls"] if health else None,
                                "eval_wall_s": r["cost"]["eval_wall_s"], "has_health": bool(health),
                                "cross_review_status": r.get("cross_review", {}).get("status")})
            except (ValueError, KeyError, OSError):
                continue
        return results

    @app.get("/api/health")
    def list_health() -> Any:
        results = []
        for p in sorted(directory.glob("*/agent-health.json"), reverse=True):
            if not p.resolve().is_relative_to(directory):
                continue
            try:
                h = json.loads(p.read_text())
                scope = h.get("auditor") or h.get("producer")
                results.append({"id": p.parent.name, "has_audit": (p.parent / "report.json").is_file(),
                                "scope": scope["scope"], "status": scope["status"],
                                "observed_calls": scope["observed_calls"], "failed_calls": scope["failed_calls"]})
            except (ValueError, KeyError, TypeError, OSError):
                continue
        return results

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        rows = ""
        for r in list_runs():
            run_id = html.escape(r["id"], quote=True)
            health = f"<a href='/runs/{run_id}/agent-health.html'>体检</a><br><small>{r['tool_calls']} 次工具 · {r['eval_wall_s']}s</small>" if r["has_health"] else "<small>未采集</small>"
            rows += f"<tr><td><a href='/runs/{run_id}/report.html'>{html.escape(r['case'])}</a><br><small>{run_id}</small></td><td>{html.escape(r['query'])}</td><td>{r['decision']}<br><small>{r['coverage']}</small></td><td>{r['findings']}</td><td>{health}</td></tr>"
        standalone = "".join(f"<tr><td><a href='/runs/{html.escape(r['id'], quote=True)}/agent-health.html'>{html.escape(r['id'])}</a></td><td>{r['status']}</td><td>{r['observed_calls']}</td><td>{r['failed_calls']}</td></tr>" for r in list_health() if not r["has_audit"])
        return f"""<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'><title>PPT Eval</title><style>body{{max-width:1200px;margin:60px auto;padding:0 24px;font:15px/1.7 system-ui;background:#f4f5f3;color:#18262b}}h1{{font-size:36px}}table{{width:100%;border-collapse:collapse;background:white}}td,th{{padding:15px;text-align:left;border-bottom:1px solid #dce2df}}small{{color:#657278}}a{{color:#28644f}}@media(max-width:650px){{td,th{{padding:6px;font-size:12px}}}}</style><h1>PPT Eval <small>审计工作台</small></h1><p>需求、原稿、最终产物与过程证据一起审核。只读报告，不修改生成器。</p><table><tr><th>案例 / 实验</th><th>原始需求</th><th>结论 / 覆盖</th><th>发现</th><th>Agent 体检</th></tr>{rows or '<tr><td colspan=5>尚无审计报告。使用 CLI audit 后刷新。</td></tr>'}</table><h2>独立 Agent 体检</h2><p>仅分析已有 trace；不是新的 PPT 质量评测。</p><table><tr><th>体检记录</th><th>观测状态</th><th>可见调用</th><th>明确失败</th></tr>{standalone or '<tr><td colspan=4>暂无独立体检记录。</td></tr>'}</table></html>"""

    @app.get("/runs/{run_id}/{relative:path}")
    def artifact(run_id: str, relative: str) -> Any:
        if not run_id or Path(run_id).name != run_id:
            raise HTTPException(404)
        base = (directory / run_id).resolve()
        path = (base / relative).resolve()
        if not base.is_relative_to(directory) or not path.is_relative_to(base) or not path.is_file():
            raise HTTPException(404)
        if path.suffix.lower() not in {".json", ".jsonl", ".md", ".html", ".png", ".pdf"}:
            raise HTTPException(404)
        return FileResponse(path)

    return app


app = create_app()
