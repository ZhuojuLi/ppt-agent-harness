import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from ppt_eval.health import ToolProfiler
from ppt_eval.model import ModelClient


@pytest.mark.parametrize("response,raises", [
    ({"id": "test", "usage": {"completion_tokens": 12}, "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}]}, False),
    ({"choices": [{"finish_reason": "length", "message": {"content": '{}'}}]}, True),
    ({"choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true,"ok":false}'}}]}, True),
    ({"choices": [{"finish_reason": "stop", "message": {"content": None}}]}, True),
    ([], True),
])
def test_http_model_results_fail_explicitly_and_preserve_evidence(tmp_path, monkeypatch, response, raises) -> None:
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:
            seen.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
    monkeypatch.setenv("PPT_EVAL_TEST_KEY", "not-for-logs")
    cfg = {"content": {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "model": "test-model", "api_key_env": "PPT_EVAL_TEST_KEY", "structured_output": True}}
    profiler = ToolProfiler(tmp_path / "tool-events.jsonl")
    client = ModelClient(cfg, tmp_path, profiler=profiler)
    try:
        if raises:
            with pytest.raises(RuntimeError):
                client.call("content", "system", "user", label="test")
            assert client.calls[0]["status"] == "error"
        else:
            assert client.call("content", "system", "user", label="test", schema={"type": "object"}) == {"ok": True}
            assert "response_format" in seen[0]
            assert client.calls[0]["usage"] == {"completion_tokens": 12}
        assert (tmp_path / "001-test.response.json").exists()
        assert (tmp_path / "001-test.meta.json").exists()
        assert "not-for-logs" not in "".join(p.read_text() for p in tmp_path.glob("*.json"))
        health = profiler.snapshot()
        assert health["model_calls"] == len(seen) == 1
        assert health["failed_calls"] == int(raises)
        assert health["calls"][0]["details"]["model"] == "test-model"
        assert "not-for-logs" not in profiler.output.read_text()
    finally:
        server.shutdown();server.server_close();thread.join()
