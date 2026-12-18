import json
from pathlib import Path

import pytest
from ppt_optimizer.common import ROOT, files, snapshot_runtime
from ppt_optimizer.demo import demo
from ppt_optimizer.runner import checked_run, invoke, run_holdout


def test_real_production_runtime_imports_from_readonly_snapshot(tmp_path) -> None:
    source = ROOT.parent/"ppt-skill-agent"
    if not source.exists():
        pytest.skip("Sibling production repository is not installed")
    frozen = tmp_path/"runtime"
    before = {d: files(source/d) for d in ("agent", "tools", "guide", "skill")}
    snapshot_runtime(source, frozen)
    result, _ = invoke("inspect", {"runtime": str(frozen)}, tmp_path/"import", 30)
    assert result["status"] == "imported"
    assert Path(result["freeform_module"]).is_relative_to(frozen)
    assert Path(result["edit_module"]).is_relative_to(frozen)
    assert before == {d: files(source/d) for d in before}


def test_full_offline_loop_selects_tests_and_exports_without_model_calls() -> None:
    result = demo()
    root = Path(result["run"])
    state = json.loads((root/"state.json").read_text())
    assert state["backend"] == "synthetic_demo" and state["proposer_calls"] == 0
    assert state["champion"] == "candidate-001"
    assert len(state["trials"]) == 4
    assert all(t["integrity_ok"] and t["evaluation_status"] == "complete" for t in state["trials"])
    held = json.loads(Path(result["holdout"]).read_text())
    assert held["status"] == "test_complete"
    assert held["summary"]["task_successes"] == 1
    assert (Path(result["export"])/"changes.patch").is_file()
    with pytest.raises(ValueError, match="consumed"):
        run_holdout(root, root/"not-read-because-already-consumed.json")
    candidate = root/"candidates/candidate-001/runtime/guide/FOUNDATION.md"
    original = candidate.read_text()
    candidate.write_text(original+"\nchanged after evaluation")
    try:
        with pytest.raises(ValueError, match="changed since"):
            checked_run(root)
    finally:
        candidate.write_text(original)


def test_proposer_bridge_retains_actual_request_response_usage_without_key(tmp_path, monkeypatch) -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from ppt_optimizer.proposer import propose
    captured = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:
            captured["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            captured["auth"] = self.headers.get("Authorization")
            body = {"model": "local-test-model", "usage": {"prompt_tokens": 10, "completion_tokens": 20}, "choices": [
                {"finish_reason": "stop", "message": {"content": json.dumps({"hypothesis": "h", "edits": []})}}]}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("OPTIMIZER_TEST_CREDENTIAL", "only-a-local-test-key")
    try:
        propose({"model": "test", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key_env": "OPTIMIZER_TEST_CREDENTIAL"},
                {"guide/FOUNDATION.md": "rule"}, [{"task_id": "development-only"}], tmp_path/"request", 5)
        assert captured["auth"] == "Bearer only-a-local-test-key"
        assert "development-only" in captured["body"]["messages"][1]["content"]
        assert "only-a-local-test-key" not in "".join(p.read_text() for p in (tmp_path/"request").glob("*.json"))
        assert json.loads((tmp_path/"request/usage.json").read_text())["usage"]["completion_tokens"] == 20
    finally:
        server.shutdown()
        server.server_close()
