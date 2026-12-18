"""Adapter for the frozen ppt_agent package. No edits to its execution code."""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .common import canonical, digest, files, write


def utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _make_recorded_provider(chat_provider_cls, config, work: Path, calls_dir: Path, run_id: str, start: float, safe, event) -> Any:
    class RecordedProvider(chat_provider_cls):
        count = 0

        def complete(self, messages, tools, timeout, output_tokens) -> Any:
            self.count += 1
            call_id = f"{run_id}-model-{self.count}"
            t0 = time.monotonic()
            images = []
            for message in messages:
                if isinstance(message.get("content"), list):
                    for block in message["content"]:
                        if block.get("type") == "local_image":
                            path = Path(block["path"]).resolve()
                            if not path.is_relative_to(work) or digest(path) != block["sha256"]:
                                raise ValueError("Model attachment is outside the workspace or changed")
                            images.append({"path": str(path.relative_to(work)), "sha256": block["sha256"]})
            request_path = calls_dir / f"{self.count:04d}.request.json"
            write(request_path, safe({"model": config.model, "messages": messages, "tools": tools,
                                      "tool_choice": "auto", "max_tokens": output_tokens, "reasoning_effort": config.reasoning_effort,
                                      "image_transport": "local_image references converted to actual image_url bytes by frozen ChatProvider"}))
            base = {"schema_version": 1, "run_id": run_id, "call_id": call_id, "model": config.model,
                    "actual_model": None, "start_s": t0 - start, "at": utc(), "images": images,
                    "request": {"path": str(request_path.relative_to(work)), "sha256": digest(request_path)}}
            event({**base, "event": "model_start"})
            try:
                message, usage, reason = super().complete(messages, tools, timeout, output_tokens)
                response_path = calls_dir / f"{self.count:04d}.response.json"
                write(response_path, safe({"message": message, "usage": usage, "finish_reason": reason,
                                           "representation": "parsed provider return; not a raw HTTP response archive"}))
                event({**base, "event": "model_end", "status": "completed", "end_s": time.monotonic() - start,
                       "duration_s": time.monotonic() - t0, "usage": usage, "finish_reason": reason,
                       "response": {"path": str(response_path.relative_to(work)), "sha256": digest(response_path)}})
                return message, usage, reason
            except Exception as exc:
                event({**base, "event": "model_end", "status": "error", "end_s": time.monotonic() - start,
                       "duration_s": time.monotonic() - t0, "error_type": type(exc).__name__,
                       "error": str(exc), "usage": None})
                raise

    return RecordedProvider(config)


def _finalize_generation_record(work: Path, record: dict, state: dict | None, start: float) -> None:
    record.update(ended_at=utc(), duration_s=round(time.monotonic() - start, 6))
    for name, relative in (("session", ".ppt-agent/session.json"), ("trace", ".ppt-agent/events.jsonl"),
                           ("model_calls", ".ppt-agent/model-calls.jsonl"), ("delivery_record", "delivery.json")):
        path = work / relative
        if path.is_file():
            record[name] = {"path": relative, "sha256": digest(path)}
    if state is not None:
        known = [u for u in state["usage"] if isinstance(u.get("total_tokens"), int) or
                 all(isinstance(u.get(k), int) for k in ("prompt_tokens", "completion_tokens"))]
        record["usage"] = {"known_total_tokens": state["known_tokens"], "model_attempts": state["turns"],
                           "known_usage_calls": len(known), "unknown_usage_calls": state["unknown_usage_calls"],
                           "total_tokens": state["known_tokens"] if state["unknown_usage_calls"] == 0 else None,
                           "completeness": "complete" if state["unknown_usage_calls"] == 0 else "partial"}
        record["editing"] = state.get("editing")
        record["loaded_skills"] = state.get("loaded_skills", [])
        reads = []
        trace_path = work / ".ppt-agent/events.jsonl"
        if trace_path.exists():
            for line in trace_path.read_text().splitlines():
                value = json.loads(line)
                res = value.get("result", {})
                if value.get("kind") == "tool_finished" and value.get("name") == "read_skill" and res.get("ok"):
                    text = res.get("content", "")
                    reads.append({"path": res.get("path"), "content_sha256": hashlib.sha256(text.encode()).hexdigest()})
        record["skill_reads"] = reads


def generate(job: dict) -> dict:
    from ppt_agent.agent import Agent
    from ppt_agent.cli import import_inputs
    from ppt_agent.config import Config
    from ppt_agent.provider import ChatProvider

    work = Path(job["output"]).resolve()
    runtime = Path(job["runtime"]).resolve()
    import ppt_agent
    if not Path(ppt_agent.__file__).resolve().is_relative_to(runtime):
        raise ValueError("ppt_agent was not imported from the frozen candidate")
    work.mkdir(parents=True, exist_ok=False)
    launchers = runtime / "_optimizer-bin"
    if launchers.is_dir():
        for name in ("python3", "python"):
            (launchers / name).chmod(0o755)
        os.environ["PATH"] = str(launchers) + os.pathsep + os.environ.get("PATH", "")
    started, start = utc(), time.monotonic()
    run_id = uuid.uuid4().hex
    record: dict = {"schema_version": 1, "producer": "ppt_agent", "run_id": run_id,
                    "task_id": job["task_id"], "status": "incomplete", "termination_reason": "running",
                    "started_at": started, "ended_at": None, "duration_s": None,
                    "workspace": str(work), "final_artifact": None, "quality_status": "not_evaluated"}
    result_file = work / "run-result.json"
    write(result_file, record)
    config = None

    def safe(value) -> Any:
        raw = json.dumps(value, ensure_ascii=False)
        if config is not None and config.api_key:
            raw = raw.replace(config.api_key, "[REDACTED]")
        return json.loads(raw)

    state = None
    error = None
    try:
        config = Config.from_env(**job["agent_runtime"], reasoning_effort=os.getenv("LLM_REASONING_EFFORT", "low"))
        effective = {key: value for key, value in asdict(config).items() if key != "api_key"}
        record["provenance"] = {"candidate_sha256": canonical(files(runtime)), "effective_config": effective,
                                "requested_model": config.model, "actual_model": None}
        inputs = [Path(job[key]).resolve() for key in ("source", "original", "reference") if job.get(key)]
        imported, mapping = import_inputs(work, inputs)
        record["inputs"] = [{"role": key, "path": mapping[Path(job[key]).resolve()],
                             "sha256": digest(work / mapping[Path(job[key]).resolve()])}
                            for key in ("source", "original", "reference") if job.get(key)]
        task = job["query"]
        if job.get("editing"):
            task += "\nFrozen editing requirements: " + json.dumps(job["editing"], ensure_ascii=False)
        (work / "task.txt").write_text(task)
        record["query"] = {"path": "task.txt", "sha256": digest(work / "task.txt"),
                           "original_query_sha256": hashlib.sha256(job["query"].encode()).hexdigest()}
        scope = None
        if job.get("changed_pages"):
            from ppt_agent.presentation import inspect_deck
            original = mapping[Path(job["original"]).resolve()]
            pages = job["changed_pages"]
            if max(pages) > inspect_deck(work / original)["page_count"]:
                raise ValueError("changed_pages exceeds the original page count")
            scope = {"original": original, "pages": pages, "sha256": digest(work / original)}
        journal = work / ".ppt-agent/model-calls.jsonl"
        journal.parent.mkdir(parents=True, exist_ok=True)
        calls_dir = work / ".ppt-agent/calls"
        calls_dir.mkdir()

        def event(value) -> None:
            with journal.open("a") as stream:
                stream.write(json.dumps(safe(value), ensure_ascii=False) + "\n")

        recorded_provider = _make_recorded_provider(ChatProvider, config, work, calls_dir, run_id, start, safe, event)
        agent = Agent(work, config, provider=recorded_provider)
        state = agent.run(task, inputs=imported, edit_scope=scope)
        delivery = state.get("delivery")
        if delivery:
            artifact = Path(delivery["pptx"]).resolve()
            if (not artifact.is_relative_to(work) or not artifact.is_file() or
                    artifact.suffix != ".pptx" or digest(artifact) != delivery["sha256"]):
                raise ValueError("Delivered artifact identity is invalid")
            record["final_artifact"] = {"path": str(artifact.relative_to(work)), "sha256": digest(artifact),
                                        "bytes": artifact.stat().st_size, "page_count": delivery["page_count"]}
            record["delivery"] = {"mode": "normal" if delivery["status"] == "completed" else "degraded",
                                  "summary": delivery.get("summary"), "limitations": delivery.get("limitations", [])}
        status = state["status"]
        record.update(status="completed" if status == "completed" else "degraded" if delivery else
                      "cancelled" if status == "interrupted" else "failed",
                      termination_reason=state.get("stop_reason") or status, error=state.get("error"))
    except Exception as exc:  # noqa: BLE001
        error = exc
        record.update(status="failed", termination_reason=type(exc).__name__, error=str(exc))
    finally:
        _finalize_generation_record(work, record, state, start)
        write(result_file, safe(record))
    if error:
        raise error
    artifact = record["final_artifact"]
    return {"status": "normal" if record["status"] == "completed" else "degraded" if artifact else "error",
            "artifact": str(work / artifact["path"]) if artifact else None, "producer": "ppt_agent",
            "backend": job.get("backend", "production"), "producer_result": str(result_file),
            "producer_workspace": str(work), "trace": str(work / ".ppt-agent/events.jsonl"),
            "usage": record.get("usage"), "flags": [] if record["status"] == "completed" else [record["termination_reason"]],
            "quality_passed": None}
