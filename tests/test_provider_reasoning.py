"""How reasoning effort is sent per model family through the OpenAI-compatible gateway.
claude-sonnet-5-5 rejects `reasoning_effort` (the gateway maps it to fixed-budget thinking -> 400
'requires adaptive thinking'); Claude takes thinking {type: adaptive} + output_config {effort}."""
from pathlib import Path
import io, json, sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent import provider as provider_module
from ppt_agent.config import Config
from ppt_agent.provider import ChatProvider


def _sent(monkeypatch, model, effort):
    captured = {}

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout):
        captured.update(json.loads(request.data))
        return Response(json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr(provider_module.urllib.request, "urlopen", fake_urlopen)
    ChatProvider(Config(base_url="http://x/v1", model=model)).complete(
        [{"role": "user", "content": "hi"}], [], timeout=30, output_tokens=100, reasoning_effort=effort)
    return captured


def test_claude_gets_adaptive_thinking_and_output_config_effort(monkeypatch):
    sent = _sent(monkeypatch, "claude-sonnet-5-5", "high")
    assert "reasoning_effort" not in sent
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"] == {"effort": "high"}


def test_claude_without_effort_sends_no_thinking_fields(monkeypatch):
    sent = _sent(monkeypatch, "claude-sonnet-5-5", None)
    assert not {"reasoning_effort", "thinking", "output_config"} & set(sent)


def test_other_models_keep_reasoning_effort(monkeypatch):
    for model in ("kimi-k3", "gpt-5.6-sol"):
        sent = _sent(monkeypatch, model, "medium")
        assert sent["reasoning_effort"] == "medium" and "thinking" not in sent and "output_config" not in sent
