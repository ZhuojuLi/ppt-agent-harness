import copy
import json

from fastapi.testclient import TestClient

from ppt_eval.audit import run_audit
from ppt_eval.report import compare_reports
from ppt_eval.web import create_app


def test_comparison_refuses_incomplete_or_different_versions(fixtures, tmp_path):
    a = run_audit(fixtures["baseline"], tmp_path / "runs/a")
    b = copy.deepcopy(a)
    assert compare_reports(a, b)["verdict"] == "inconclusive"
    a["summary"]["evaluation_status"] = b["summary"]["evaluation_status"] = "complete"
    b["provenance"]["evaluator_sha256"] = "different"
    assert compare_reports(a, b)["verdict"] == "inconclusive"


def test_readonly_browser_and_path_escape(fixtures, tmp_path):
    runs = tmp_path / "runs"
    report = run_audit(fixtures["baseline"], runs / "one")
    secret = tmp_path / "private.txt"
    secret.write_text("private")
    (runs / "one/escape.json").symlink_to(secret)
    client = TestClient(create_app(runs))
    assert client.get("/").status_code == 200
    assert len(client.get("/api/runs").json()) == 1
    assert client.get("/runs/one/report.html").status_code == 200
    assert client.get("/runs/one/escape.json").status_code == 404
    assert client.post("/api/runs", json={}).status_code == 405
