"""One bad model response must not end a task (v1.2 replay: c5 gateway stall, c6 180 KB degenerate call)."""
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from ppt_agent.agent import Agent
from ppt_agent.config import Config
from ppt_agent.provider import ProviderError


def _call(name, arguments, i) -> dict[str, Any]:
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": arguments}}]}


class ScriptedProvider:
    def __init__(self, script) -> None:
        self.script, self.requests = list(script), []
        self.tool_sets = []

    def complete(self, messages, tools, timeout, output_tokens) -> Any:
        self.requests.append(messages)
        self.tool_sets.append({s["function"]["name"] for s in tools})
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step, {"total_tokens": 10}, "tool_calls"


def _agent(tmp_path, script) -> Any:
    config = Config(base_url="http://x/v1", model="m", max_turns=10, max_seconds=600, context_chars=20000)
    provider = ScriptedProvider(script)
    return Agent(tmp_path / "ws", config, provider=provider, output=lambda _: None), provider


def test_stalled_model_request_is_retried(tmp_path) -> None:
    agent, provider = _agent(tmp_path, [
        ProviderError("Model request failed: TimeoutError"),
        _call("update_notes", json.dumps({"content": "ok"}), 1),
        ProviderError("Model HTTP 400: bad request"),
    ])
    state = agent.run("任务")
    assert len(provider.requests) == 3            # stall retried, then a non-retryable error stops
    assert state["notes"] == "ok" and state["status"] == "error" and "400" in state["error"]


def test_large_tool_result_keeps_guidance_and_complete_readable_artifact(tmp_path) -> None:
    agent, _ = _agent(tmp_path, [])
    result = {"ok": True, "pages": [{"page": n, "text": "原文内容" * 1000} for n in range(30)],
              "next": "Use record_changes with ORIGINAL source_page"}
    shown = json.loads(agent._tool_content(result, "call/unsafe-name"))
    assert shown["ok"] and shown["next"] == result["next"] and shown["output_truncated"]
    assert len(json.dumps(shown, ensure_ascii=False)) <= 9000
    assert json.loads((agent.workspace / shown["full_result_path"]).read_text()) == result
    # Full exact source spans for a focused page get a larger, still bounded observation.
    page = {"original_atoms": [{"source": "原句" * 5000}]}
    assert json.loads(agent._tool_content(page, "focused", tool="read_pptd")) == page


def test_edit_context_and_tools_activate_after_explicit_registration(tmp_path) -> None:
    from pptx import Presentation
    source = tmp_path / "ws/inputs/reference.pptx"
    source.parent.mkdir(parents=True)
    deck = Presentation(); deck.slides.add_slide(deck.slide_layouts[6]); deck.save(source)
    agent, provider = _agent(tmp_path, [
        _call("configure_edit", json.dumps({"original": "inputs/reference.pptx", "policy": "restyle", "reason": "换色"}), 1),
        _call("update_notes", json.dumps({"content": "editing registered"}), 2),
        ProviderError("Model HTTP 400: stop"),
    ])
    state = agent.run("换成蓝色商务风", inputs=["inputs/reference.pptx"])
    assert state["editing"]["policy"] == "restyle" and state["notes"] == "editing registered"
    assert "configure_edit" in provider.tool_sets[0] and "init_deck" in provider.tool_sets[0]
    assert "read_pptd" not in provider.tool_sets[0] and "record_changes" not in provider.tool_sets[0]
    assert "read_pptd" in provider.tool_sets[1] and "record_changes" in provider.tool_sets[1]
    assert "Use read_pptd(path, page)" not in provider.requests[0][0]["content"]
    assert "Use read_pptd(path, page)" in provider.requests[1][0]["content"]


def test_repeated_stalls_still_stop(tmp_path) -> None:
    agent, provider = _agent(tmp_path, [ProviderError("Model request failed: TimeoutError")] * 3)
    state = agent.run("任务")
    assert state["status"] == "error" and len(provider.requests) == 3


def test_degenerate_tool_call_is_discarded_not_fatal(tmp_path) -> None:
    runaway = json.dumps({"path": "deck/pages/07.page", "updates": [{"elementId": "table", "x": "_" * 180000}]})
    agent, provider = _agent(tmp_path, [
        _call("patch_pptd", runaway, 1),
        _call("update_notes", json.dumps({"content": "recovered"}), 2),
        ProviderError("Model HTTP 400: stop"),
    ])
    state = agent.run("任务")
    assert state["notes"] == "recovered"            # the task continued past the runaway call
    tool = next(m for m in state["messages"] if m.get("tool_call_id") == "c1")
    assert "discarded" in tool["content"] and len(json.dumps(state["messages"])) < 30000


def test_large_images_are_downscaled_for_the_request(tmp_path) -> None:
    from PIL import Image

    from ppt_agent.provider import MAX_IMAGE_BYTES, _image_payload
    big = tmp_path / "photo.png"
    Image.new("RGB", (4000, 3000), "#336699").save(big)
    Image.effect_noise((4000, 3000), 80).convert("RGB").save(big)
    mime, data = _image_payload(big)
    assert mime == "image/jpeg" and len(data) <= MAX_IMAGE_BYTES


def test_oversized_last_tool_batch_is_shortened_not_fatal(tmp_path) -> None:
    """opt23 cafe: twelve batched patch results (~10k chars each) ended the task in compaction."""
    agent, _ = _agent(tmp_path, [])
    state = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "task"},
                          {"role": "assistant", "content": "a", "tool_calls": []},
                          {"role": "tool", "tool_call_id": "x", "content": "old"},
                          {"role": "assistant", "content": "", "tool_calls": [{"id": f"c{i}"} for i in range(12)]},
                          *[{"role": "tool", "tool_call_id": f"c{i}", "content": "结果" * 2000} for i in range(12)]],
             "notes": "", "loaded_skills": [], "recent_tools": [], "renders": {}, "reviews": {}, "turns": 3,
             "known_tokens": 0, "compactions": 0}
    agent._compact(state)
    assert len(json.dumps(state["messages"], ensure_ascii=False)) < agent.config.context_chars
    tools = [m for m in state["messages"] if m["role"] == "tool"]
    assert len(tools) == 12 and all("shortened" in m["content"] for m in tools)


def test_archiving_a_write_does_not_remove_a_recent_result_with_reused_id() -> None:
    # Release matrix flow_restyle: A model reused write_file:26 in two different turns.
    # Archiving the old write removed BOTH results by ID, leaving the recent call unanswered.
    old = _call("write_file", json.dumps({"path": "old.page", "content": "旧页" * 400}), 26)
    old_reply = {"role": "tool", "tool_call_id": "c26", "content": '{"ok":true,"path":"old.page"}'}
    recent = _call("write_file", json.dumps({"path": "recent.page", "content": "新页" * 400}), 26)
    recent_reply = {"role": "tool", "tool_call_id": "c26", "content": '{"ok":true,"path":"recent.page"}'}
    state = {"messages": [old, old_reply, _call("update_notes", '{"content":"progress"}', 27),
                          {"role": "tool", "tool_call_id": "c27", "content": '{"ok":true}'}, recent, recent_reply]}
    Agent._archive_written_content(state)
    assert "tool_calls" not in old and "old.page" in old["content"]
    assert recent in state["messages"] and recent_reply in state["messages"]
    assert old_reply not in state["messages"]
    assert Agent._unanswered_calls(state["messages"]) == []


def test_archiving_uses_each_turns_own_result_when_ids_are_reused() -> None:
    failed = _call("write_file", json.dumps({"path": "failed.page", "content": "原文" * 400}), 26)
    failed_reply = {"role": "tool", "tool_call_id": "c26", "content": '{"ok":false}'}
    recent = _call("write_file", json.dumps({"path": "recent.page", "content": "新页" * 400}), 26)
    recent_reply = {"role": "tool", "tool_call_id": "c26", "content": '{"ok":true}'}
    state = {"messages": [failed, failed_reply, _call("update_notes", '{"content":"progress"}', 27),
                          {"role": "tool", "tool_call_id": "c27", "content": '{"ok":true}'}, recent, recent_reply]}
    Agent._archive_written_content(state)
    assert "tool_calls" in failed
    assert failed_reply in state["messages"] and recent_reply in state["messages"]
