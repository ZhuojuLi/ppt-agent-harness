"""Read-only support for ppt_agent's host journals and adapter run-result v1."""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from .common import digest, result

NATIVE_EVENTS = {'model_request_started', 'model_response', 'model_request_failed',
                 'tool_started', 'tool_finished', 'session_stopped', 'session_resumed', 'context_compacted'}


def finite(value) -> Any:
    return float(value) if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def rows(path) -> Any:
    values = []
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.strip():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError('Journal entries must be objects')
            values.append(value)
    return values


def is_native_trace(path) -> Any:
    try:
        with Path(path).open() as stream:
            for index, line in enumerate(stream):
                if index >= 30:
                    break
                if line.strip() and json.loads(line).get('kind') in NATIVE_EVENTS:
                    return True
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return False


def trace_calls(path) -> Any:
    """Return paired observed spans, retaining starts without a terminal event."""
    events = rows(path)
    times = []
    for event in events:
        try:
            times.append(datetime.fromisoformat(event['timestamp']).timestamp())
        except (ValueError, KeyError, TypeError):
            pass
    origin = min(times) if times else None
    records, duplicates, turn = {}, 0, None
    for event in events:
        kind = event.get('kind')
        if kind not in NATIVE_EVENTS:
            continue
        if kind.startswith('model_'):
            turn = event.get('turn', turn)
            identifier = f'model-turn-{turn}'
            name, category = 'model.chat_completion', 'model'
            started = kind == 'model_request_started'
        elif kind in ('tool_started', 'tool_finished'):
            identifier = event.get('id')
            if not isinstance(identifier, str) or not identifier:
                continue
            name, category = event.get('name', 'unknown_tool'), 'tool'
            started = kind == 'tool_started'
        else:
            if kind == 'session_stopped' and event.get('status') in ('interrupted', 'error', 'budget_exhausted'):
                # A later successful resume is a valid terminal run. Keep the
                # old call incomplete/usage unknown, without calling it active.
                for call in records.values():
                    if call['status'] == 'incomplete' and not call.get('closed_by_session'):
                        call['closed_by_session'] = event['status']
                        call['details']['session_termination'] = event['status']
            continue
        try:
            end = datetime.fromisoformat(event['timestamp']).timestamp() - origin if origin is not None else None
        except (ValueError, KeyError, TypeError):
            end = None
        previous = records.get(identifier)
        if previous and previous['status'] != 'incomplete':
            duplicates += 1
            continue
        duration = finite(event.get('duration_seconds'))
        value = event.get('result')
        failed = kind == 'model_request_failed' or (isinstance(value, dict) and
                 (bool(value.get('error')) or bool(value.get('timed_out')) or value.get('returncode') not in (None, 0)))
        status = 'incomplete' if started else 'error' if failed else 'completed'
        start = end if started else previous.get('start_s') if previous else max(0, end - duration) if end is not None and duration is not None else None
        records[identifier] = {'call_id': identifier, 'parent_id': None, 'tool': name, 'kind': category,
            'status': status, 'start_s': start, 'end_s': None if started else end,
            'duration_s': None if started else duration,
            'duration_method': 'pending' if started else 'recorded' if duration is not None else 'unknown',
            'start_method': 'recorded' if started or previous else 'derived_from_completion_minus_latency',
            'model': None, 'attempt': None, 'details': {'turn': turn, 'image_count': event.get('image_count')},
            'usage': event.get('usage')}
    config = {}
    session_path = path.parent / 'session.json'
    if path.parent.name == '.ppt-agent' and session_path.exists():
        try:
            config = json.loads(session_path.read_text()).get('config', {})
        except (OSError, ValueError):
            pass
    for call in records.values():
        if call['kind'] == 'model':
            call['model'] = config.get('model')
    return list(records.values()), Counter(e.get('kind', 'unknown') for e in events), duplicates


def _verify_producer_manifest(manifest: dict, case: dict, workspace: Path, local) -> None:
    if manifest.get("schema_version") != 1 or manifest.get("producer") != "ppt_agent":
        raise ValueError("Unsupported producer run-result protocol")
    if manifest.get("task_id") != case["id"] or manifest.get("workspace") != str(workspace):
        raise ValueError("Producer run-result task or workspace does not match the case")
    if manifest.get("quality_status") != "not_evaluated":
        raise ValueError("Producer manifest must not claim independent quality acceptance")
    query = manifest.get("query", {})
    if (query.get("original_query_sha256") != hashlib.sha256(case["query"].encode()).hexdigest() or
            digest(local(query["path"])) != query["sha256"]):
        raise ValueError("Producer query differs from the frozen case")
    for key in ("source", "original", "reference"):
        if case.get(key):
            ref = next((value for value in manifest.get("inputs", []) if value.get("role") == key), None)
            if not ref or digest(local(ref["path"])) != ref["sha256"] or ref["sha256"] != digest(Path(case[key])):
                raise ValueError("Producer input differs from the frozen " + key)
    for key in ("session", "trace", "model_calls", "delivery_record"):
        ref = manifest.get(key)
        if not isinstance(ref, dict):
            raise ValueError("Producer manifest is missing " + key)
        local_path = local(ref["path"])
        if digest(local_path) != ref["sha256"]:
            raise ValueError("Producer " + key + " changed since finalization")


def _verify_model_journal_and_reviews(
    workspace: Path,
    case: dict,
    state: dict,
    manifest: dict | None,
    calls: list[dict],
    final_sha: str,
    page_count: int,
    info: dict,
    local,
    document,
    check,
) -> None:
    evidence_images = None
    journal = workspace / ".ppt-agent/model-calls.jsonl"
    if journal.exists():
        local(journal)
        evidence_images = set()
        journal_events = rows(journal)
        starts = [call.get("call_id") for call in journal_events if call.get("event") == "model_start"]
        ends = [call.get("call_id") for call in journal_events if call.get("event") == "model_end"]
        if len(set(starts)) != len(starts) or len(set(ends)) != len(ends) or set(starts) != set(ends):
            raise ValueError("Recorded model calls are duplicated or unfinished")
        if manifest and len(ends) != sum(c["kind"] == "model" for c in calls):
            raise ValueError("Model call journal and Agent trace disagree")
        for call in journal_events:
            if call.get("event") != "model_end" or call.get("status") != "completed":
                continue
            request = None
            for role in ("request", "response"):
                ref = call[role]
                parsed = document(ref["path"], ref["sha256"])
                if role == "request":
                    request = parsed
            attached = {(str(local(part["path"]).relative_to(workspace)), part["sha256"])
                        for message in request.get("messages", []) if isinstance(message.get("content"), list)
                        for part in message["content"] if part.get("type") == "local_image"}
            claimed = {(item["path"], item["sha256"]) for item in call.get("images", [])}
            if attached != claimed:
                raise ValueError("Image call index differs from the archived request")
            for item in call.get("images", []):
                image = local(item["path"])
                if digest(image) != item["sha256"]:
                    raise ValueError("A submitted model image changed")
                evidence_images.add((str(image), item["sha256"]))
    bounds = case.get("constraints", {})
    if not bounds.get("require_visual_review"):
        return
    policy = bounds.get("producer_review_policy", "full_page")
    required = bounds.get("changed_pages") or list(range(1, page_count + 1))
    render = state.get("renders", {}).get(final_sha)
    if not render:
        check("delivery.review_evidence", "unknown", "缺少最终版本渲染记录")
        return
    editing = state.get("editing")
    seen = state.get("seen_images", {})

    def submitted(path_val, sha) -> bool:
        resolved = local(path_val)
        if digest(resolved) != sha:
            raise ValueError("Reviewed image bytes changed")
        if evidence_images is not None:
            return (str(resolved), sha) in evidence_images
        return seen.get(str(resolved)) == sha

    def reviewed(sha, page, visited) -> bool:
        key = (sha, page)
        if key in visited:
            return False
        visited = {*visited, key}
        version = state.get("renders", {}).get(sha, {})
        item = next((p for p in version.get("pages", []) if p.get("page") == page), None)
        rev = state.get("reviews", {}).get(sha, {}).get(str(page), {})
        if not item or rev.get("verdict") != "pass" or rev.get("page_image_sha256") != item["sha256"]:
            return False
        if digest(local(item["path"])) != item["sha256"]:
            raise ValueError("Current page image changed after review")
        if rev.get("reused_from"):
            old_sha, old_page = rev["reused_from"], rev.get("reused_from_page")
            old = next((p for p in state.get("renders", {}).get(old_sha, {}).get("pages", []) if p.get("page") == old_page), None)
            return bool(old and old["sha256"] == item["sha256"] and reviewed(old_sha, old_page, visited))
        if rev.get("mode", "full_page") == "full_page":
            return submitted(item["path"], item["sha256"])
        if rev.get("mode") == "overview" and policy == "overview_first" and case.get("original") and editing:
            return submitted(version["overview"], version["overview_sha256"])
        return False

    covered = [page for page in required if reviewed(final_sha, page, set())]
    info["review"] = {"policy": policy, "required_pages": required, "covered_pages": covered,
                      "basis": "recorded model requests and file hashes" if evidence_images is not None else "producer host seen_images journal and file hashes",
                      "quality_status": "model self-review; not independent quality acceptance"}
    check("delivery.review_evidence", "pass" if covered == required else "unknown",
          f"按{policy}核对最终页图、自查模式和实际图片证据：覆盖{covered}，要求{required}")


def inspect_run(case: dict, deck_path: Path) -> dict | None:
    """Validate identities and host evidence; never execute or trust author text as a score."""
    trace = Path(case["trace"]) if case.get("trace") else None
    explicit = bool(case.get("producer_workspace") or case.get("producer_result"))
    if not explicit and not (trace and trace.parent.name == ".ppt-agent" and is_native_trace(trace)):
        return None
    root = case.get("producer_workspace")
    if not root:
        root = Path(case["producer_result"]).parent if case.get("producer_result") else trace.parent.parent  # type: ignore[union-attr]
    workspace = Path(root).resolve()
    inputs: dict[str, str] = {}
    checks: list[dict] = []
    info: dict = {"producer": "ppt_agent", "workspace": str(workspace), "status": "unavailable", "inputs": inputs,
                  "project_roots": [], "checks": checks, "review": {}, "usage": None, "mapping": None}

    def local(value) -> Path:
        path = Path(value)
        path = (workspace / path).resolve() if not path.is_absolute() else path.resolve()
        if not path.is_relative_to(workspace) or not path.is_file():
            raise ValueError("Producer evidence is missing or outside its workspace: " + str(path))
        inputs[str(path)] = digest(path)
        return path

    def document(value, expected=None) -> dict:
        path = local(value)
        if expected and inputs[str(path)] != expected:
            raise ValueError("Producer evidence hash mismatch: " + str(path))
        parsed = json.loads(path.read_text())
        if not isinstance(parsed, dict):
            raise ValueError("Producer evidence must be an object: " + str(path))
        return parsed

    def check(cid: str, verdict: str, reason: str, evidence=None) -> None:
        checks.append(result(cid, "delivery", verdict, reason, critical=True, evidence=evidence))

    try:
        state = document(".ppt-agent/session.json")
        if state.get("version") != 1:
            raise ValueError("Unsupported ppt_agent session version")
        delivery = document("delivery.json")
        manifest = document(case["producer_result"]) if case.get("producer_result") else None
        if manifest:
            _verify_producer_manifest(manifest, case, workspace, local)
        final_sha = digest(deck_path)
        final = local(delivery["pptx"])
        if digest(final) != final_sha or delivery["sha256"] != final_sha:
            raise ValueError("Actual audited PPTX differs from the delivered artifact")
        if state.get("delivery", {}).get("sha256") != final_sha or state.get("status") != delivery["status"]:
            raise ValueError("Session and final delivery disagree")
        if manifest:
            artifact = manifest.get("final_artifact") or {}
            if (artifact.get("sha256") != final_sha or digest(local(artifact["path"])) != final_sha or
                    artifact.get("bytes") != deck_path.stat().st_size or artifact.get("page_count") != delivery["page_count"]):
                raise ValueError("Run-result final artifact identity is invalid")
            if manifest.get("status") not in ("completed", "degraded"):
                raise ValueError("Run-result has no completed delivery")
            expected_status = "completed" if state["status"] == "completed" else "degraded"
            if manifest["status"] != expected_status:
                raise ValueError("Run-result delivery status disagrees with the Agent session")
        from .extract import read_deck
        page_count = read_deck(deck_path)["page_count"]
        if type(delivery["page_count"]) is not int or page_count != delivery["page_count"]:
            raise ValueError("Declared and actual page counts differ")
        check("delivery.producer_identity", "pass", "交付记录、会话与实际PPTX字节和页数一致")
        info.update(status="collected", session_status=state["status"], delivery_summary=delivery.get("summary"),
                    limitations=delivery.get("limitations", []))
        for source in delivery.get("sources", []):
            path = Path(source).resolve()
            if not path.is_relative_to(workspace):
                raise ValueError("Delivered source path escapes the workspace")
            if path.is_dir() and any(path.glob("*.pptd")):
                info["project_roots"].append(str(path))
            elif path.suffix == ".pptd":
                local(path)
                info["project_roots"].append(str(path.parent))
        info["project_roots"] = sorted(set(info["project_roots"]))
        trace_path = local(".ppt-agent/events.jsonl")
        if case.get("trace") and Path(case["trace"]).resolve() != trace_path:
            raise ValueError("Case trace does not refer to this producer workspace")
        calls, _, _ = trace_calls(trace_path)
        if state.get("pending_call") or any(c["status"] == "incomplete" and not c.get("closed_by_session") for c in calls):
            check("delivery.producer_termination", "unknown", "生成记录仍有未结束调用")
        elif state["status"] not in ("completed", "completed_without_visual_qa"):
            check("delivery.producer_termination", "fail", "生成端未完成正式交付：" + str(state["status"]))
        else:
            check("delivery.producer_termination", "pass", "已观察到生成会话结束和正式交付")
        known = []
        for usage in state.get("usage", []):
            total = usage.get("total_tokens")
            if type(total) is int and total >= 0:
                known.append(total)
            elif all(type(usage.get(k)) is int and usage[k] >= 0 for k in ("prompt_tokens", "completion_tokens")):
                known.append(usage["prompt_tokens"] + usage["completion_tokens"])
        attempts = state["turns"]
        unknown = max(0, attempts - len(known))
        info["usage"] = {"known_total_tokens": sum(known), "model_attempts": attempts, "known_usage_calls": len(known),
                         "unknown_usage_calls": unknown, "total_tokens": sum(known) if not unknown else None,
                         "completeness": "complete" if not unknown else "partial"}
        info["duration_s"] = state.get("elapsed_seconds")
        _verify_model_journal_and_reviews(workspace, case, state, manifest, calls, final_sha, page_count, info, local, document, check)
        mapping = state.get("content_mapping")
        if mapping:
            parsed = document(mapping["path"], mapping["sha256"])
            if parsed != mapping.get("data"):
                raise ValueError("Registered content mapping differs from its actual file")
            info["mapping"] = parsed
            info["mapping_sha256"] = mapping["sha256"]
        info["editing"] = state.get("editing")
        info["content_review"] = state.get("content_review")
        if info["editing"] and case.get("original"):
            context = info["editing"]
            original = local(context["original"])
            if digest(original) != context["sha256"] or digest(original) != digest(Path(case["original"])):
                raise ValueError("Registered editing original differs from the frozen case")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, StopIteration) as exc:
        info.update(status="error", error=str(exc))
        check("delivery.producer_integrity", "error", f"生成端证据无法核验：{type(exc).__name__}: {exc}")
    return info
