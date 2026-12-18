"""How reasoning effort is sent per model family through an OpenAI-compatible endpoint.
claude-sonnet-4-5 rejects `reasoning_effort` when mapped to fixed-budget thinking (HTTP 400
'requires adaptive thinking'); Claude takes thinking {type: adaptive} + output_config {effort}."""
import io
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent import provider as provider_module
from ppt_agent.config import Config
from ppt_agent.provider import ChatProvider


def _sent(monkeypatch, model, effort) -> Any:
    captured = {}

    class Response(io.BytesIO):
        def __enter__(self) -> Any:
            return self

        def __exit__(self, *exc) -> bool:
            return False

    def fake_urlopen(request, timeout) -> Any:
        captured.update(json.loads(request.data))
        return Response(json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr(provider_module.urllib.request, "urlopen", fake_urlopen)
    ChatProvider(Config(base_url="http://x/v1", model=model)).complete(
        [{"role": "user", "content": "hi"}], [], timeout=30, output_tokens=100, reasoning_effort=effort)
    return captured


def test_claude_gets_adaptive_thinking_and_output_config_effort(monkeypatch) -> None:
    sent = _sent(monkeypatch, "claude-sonnet-4-5", "high")
    assert "reasoning_effort" not in sent
    assert sent["thinking"] == {"type": "adaptive"}
    assert sent["output_config"] == {"effort": "high"}


def test_claude_without_effort_sends_no_thinking_fields(monkeypatch) -> None:
    sent = _sent(monkeypatch, "claude-sonnet-4-5", None)
    assert not {"reasoning_effort", "thinking", "output_config"} & set(sent)


def test_other_models_keep_reasoning_effort(monkeypatch) -> None:
    for model in ("gpt-4.1", "deepseek-chat"):
        sent = _sent(monkeypatch, model, "medium")
        assert sent["reasoning_effort"] == "medium" and "thinking" not in sent and "output_config" not in sent
