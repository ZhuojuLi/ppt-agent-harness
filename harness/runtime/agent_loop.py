#!/usr/bin/env python3
"""agent_loop.py: a minimal tool-using agent runtime (the inner harness).

Copy this file into a project, keep the loop, and replace build_demo_tools() and SYSTEM_PROMPT
with the project's real tools and prompt. Every rule below has a reason recorded in
../../references/principles.md (P-numbers in comments).

Stdlib only. Talks to any OpenAI-compatible Chat Completions endpoint with native tool calls.

  python3 agent_loop.py --workspace runs/demo --task "..."           # new session
  python3 agent_loop.py --workspace runs/demo --task-file task.txt
  python3 agent_loop.py --workspace runs/demo --resume                # continue an unfinished one
  python3 agent_loop.py ... --env-file ../.env --model gpt-4.1-mini

Session files (all under <workspace>/.agent/):
  session.json   full state incl. messages; rewritten atomically after every step
  events.jsonl   append-only trace consumed by iterate/metrics.py and iterate/digest.py
  result.json    final status, stop reason, summary and artifacts (written on every exit)
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- config


@dataclass
class Config:
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4.1-mini"           # OpenAI-compatible model identifier
    api_key: str = field(default="", repr=False)
    reasoning_effort: str = ""            # e.g. "low" for reasoning models (bounds thinking token usage)
    request_timeout: float = 300.0        # P10: set from measured latency (ppt-agent-harness p99.9 = 152 s)
    max_steps: int = 40                   # model requests per session, failed ones included
    max_output_tokens: int = 8192
    max_tool_arg_chars: int = 40000       # P10: discard runaway arguments instead of dying on them
    tool_result_chars: int = 9000         # larger results are saved to a file and previewed
    max_model_retries: int = 2            # P10: consecutive retryable failures tolerated
    require_finish: bool = True           # P9: only the finish tool ends a task successfully
    keep_reasoning: bool = True           # echo provider reasoning_content back (needed by some providers)
    no_proxy: bool = True                 # bypass ambient HTTPS proxy by default for direct endpoints

    @classmethod
    def from_env(cls, **overrides) -> Any:
        env = os.environ
        cfg = cls(
            base_url=env.get("LLM_BASE_URL") or cls.base_url,
            model=env.get("LLM_MODEL") or cls.model,
            api_key=env.get("LLM_API_KEY", ""),
            reasoning_effort=env.get("LLM_REASONING_EFFORT", ""),
            request_timeout=float(env.get("LLM_HTTP_TIMEOUT") or cls.request_timeout),
            max_steps=int(env.get("AGENT_MAX_STEPS") or cls.max_steps),
            no_proxy=env.get("LLM_NO_PROXY", "1") != "0",
        )
        for key, value in overrides.items():
            if value is not None:
                setattr(cfg, key, value)
        return cfg


def load_env_file(path: str | Path) -> None:
    """KEY=VALUE lines into os.environ without overriding variables that are already set."""
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if value.strip():
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# --------------------------------------------------------------------------- model transport


class ProviderError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class ChatProvider:
    """One request, no hidden retries: retry policy lives in exactly one place, the Agent loop (P4)."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.opener = urllib.request.build_opener(*([urllib.request.ProxyHandler({})] if cfg.no_proxy else []))

    def _redact(self, text: str) -> str:
        return text.replace(self.cfg.api_key, "[REDACTED]") if self.cfg.api_key else text

    def complete(self, messages: list, tools: list) -> Any:
        payload = {"model": self.cfg.model, "messages": messages, "max_tokens": self.cfg.max_output_tokens}
        if tools:
            payload.update(tools=tools, tool_choice="auto")
        if self.cfg.reasoning_effort:
            payload["reasoning_effort"] = self.cfg.reasoning_effort
        headers = {"Content-Type": "application/json"}
        if self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        request = urllib.request.Request(self.cfg.base_url.rstrip("/") + "/chat/completions",
                                         json.dumps(payload, ensure_ascii=False).encode(), headers, method="POST")
        try:
            with self.opener.open(request, timeout=self.cfg.request_timeout) as response:
                data = json.load(response)
        except urllib.error.HTTPError as exc:
            body = self._redact(exc.read(2000).decode("utf-8", errors="replace"))
            raise ProviderError(f"HTTP {exc.code}: {body}", retryable=exc.code in (408, 429, 500, 502, 503, 504)) from None
        except TimeoutError:
            raise ProviderError(f"timeout after {self.cfg.request_timeout:.0f}s", retryable=True) from None
        except (urllib.error.URLError, ConnectionError, OSError) as exc:
            raise ProviderError(f"connection failed: {type(exc).__name__}: {self._redact(str(exc))[:200]}", retryable=True) from None
        except ValueError as exc:
            raise ProviderError(f"response is not JSON: {exc}", retryable=True) from None
        try:
            choice = data["choices"][0]
            raw = choice["message"]
            message = {"role": "assistant", "content": raw.get("content") or ""}
            if self.cfg.keep_reasoning and raw.get("reasoning_content"):
                message["reasoning_content"] = raw["reasoning_content"]
            calls = []
            for index, call in enumerate(raw.get("tool_calls") or []):
                fn = call["function"]
                arguments = fn.get("arguments")
                if not isinstance(arguments, str):          # some gateways return a dict
                    arguments = json.dumps(arguments or {}, ensure_ascii=False)
                calls.append({"id": call.get("id") or f"call_{int(time.time() * 1000)}_{index}",
                              "type": "function", "function": {"name": fn["name"], "arguments": arguments}})
            if calls:
                message["tool_calls"] = calls
            return message, data.get("usage") or {}, choice.get("finish_reason")
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"unexpected response shape: {type(exc).__name__}: {str(data)[:300]}", retryable=True) from None


# --------------------------------------------------------------------------- tools


class ToolError(Exception):
    """Raise inside a tool for an expected, fixable failure.

    P6: `fix` must tell the model what to do instead, ideally with a correct example.
    `extra` fields (e.g. candidates=[...]) are returned to the model as-is."""

    def __init__(self, error: str, fix: str | None = None, **extra) -> None:
        super().__init__(error)
        self.error, self.fix, self.extra = error, fix, extra


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    fn: Callable
    target: str | None = None   # argument naming the object acted on (path, shot_id...): powers repeat metrics


_JSON_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def _type_ok(value, kind: str) -> bool:
    if kind in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _JSON_TYPES[kind])


class ToolBox:
    def __init__(self) -> None:
        self.tools: dict[str, Tool] = {}

    def add(self, name: str, description: str, parameters: dict, target: str | None = None) -> Any:
        """Decorator. `parameters` is a JSON Schema object; descriptions are prompts, write them carefully (P5)."""
        def register(fn) -> Any:
            self.tools[name] = Tool(name, description, {"type": "object", **parameters}, fn, target)
            return fn
        return register

    def schemas(self) -> list:
        return [{"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in self.tools.values()]

    @staticmethod
    def example(tool: Tool) -> str:
        props = tool.parameters.get("properties", {})
        return json.dumps({k: f"<{v.get('type', 'value')}>" for k, v in props.items()
                           if k in tool.parameters.get("required", [])} or {k: "..." for k in list(props)[:2]},
                          ensure_ascii=False)

    def execute(self, name: str, args) -> dict:
        tool = self.tools.get(name)
        if tool is None:
            return {"ok": False, "error": f"Unknown tool '{name}'.", "fix": f"Use one of: {', '.join(self.tools)}."}
        if not isinstance(args, dict):
            return {"ok": False, "error": "Arguments must be a JSON object.", "fix": f"Call {name} with {self.example(tool)}."}
        props = tool.parameters.get("properties", {})
        missing = [k for k in tool.parameters.get("required", []) if k not in args]
        unknown = [k for k in args if k not in props]
        wrong = [f"{k} must be {props[k]['type']}" for k, v in args.items()
                 if k in props and props[k].get("type") in _JSON_TYPES and not _type_ok(v, props[k]["type"])]
        invalid_enum = [f"{k} must be one of {props[k]['enum']}" for k, v in args.items()
                        if k in props and props[k].get("enum") is not None and v not in props[k]["enum"]]
        if missing or unknown or wrong or invalid_enum:
            problems = ([f"missing {missing}"] if missing else []) + ([f"unknown {unknown}"] if unknown else []) + wrong + invalid_enum
            return {"ok": False, "error": f"Invalid arguments for {name}: " + "; ".join(problems) + ". Nothing was changed.",
                    "fix": f"Call {name} with {self.example(tool)}. Allowed fields: {', '.join(props)}."}
        try:
            result = tool.fn(**args)
        except ToolError as exc:
            return {"ok": False, "error": exc.error, **({"fix": exc.fix} if exc.fix else {}), **exc.extra}
        except Exception as exc:  # unexpected bug in the tool, not the model's fault
            return {"ok": False, "error": f"{name} crashed: {type(exc).__name__}: {str(exc)[:300]}",
                    "fix": "This looks like a tool failure, not an argument problem. Check current state before "
                           "retrying, or reach the goal another way. If it blocks the task, call finish(status='blocked')."}
        result = result if isinstance(result, dict) else {"result": result}
        result.setdefault("ok", True)
        return result


# --------------------------------------------------------------------------- boundaries (keep when replacing demo tools)

RUNTIME_DIR = ".agent"
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|COOKIE|AUTH", re.I)


def safe_path(root: Path, path: str, *, allow_runtime: bool = False) -> Path:
    """The single workspace-path rule (P4), used by every file tool and by finish().

    Inside the workspace (symlinks resolved) and outside the runtime-owned .agent directory, which
    holds the session, trace and result files the model must not rewrite or read as hidden data."""
    root = root.resolve()
    target = (root / path).resolve()
    if target != root and root not in target.parents:
        raise ToolError(f"Path '{path}' is outside the workspace.", fix="Use a workspace-relative path such as 'notes/plan.md'.")
    if not allow_runtime and RUNTIME_DIR in target.relative_to(root).parts:
        raise ToolError(f"The {RUNTIME_DIR} directory is reserved for the runtime.",
                        fix="Use an ordinary workspace path such as 'notes/plan.md'.")
    return target


def clean_env(extra: dict | None = None) -> dict:
    """Environment for any subprocess the model can influence (shell tools, generated code).

    load_env_file() puts LLM_API_KEY into this process; a shell tool would otherwise inherit it.
    Drops variables whose names look like credentials. This is hygiene, not a sandbox."""
    env = {k: v for k, v in os.environ.items() if not _SECRET_NAME.search(k)}
    env.update(extra or {})
    return env


# --------------------------------------------------------------------------- session storage


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)


def args_hash(arguments: str) -> str:
    try:
        canonical = json.dumps(json.loads(arguments), sort_keys=True, ensure_ascii=False)
    except (ValueError, TypeError):
        canonical = str(arguments)
    return hashlib.sha1(canonical.encode()).hexdigest()[:12]


class Session:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace.resolve()
        self.dir = self.workspace / ".agent"
        self.path = self.dir / "session.json"

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, state: dict) -> None:
        atomic_json(self.path, state)

    def event(self, kind: str, **fields) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "events.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"event": kind, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                                     **fields}, ensure_ascii=False) + "\n")


# --------------------------------------------------------------------------- agent loop

TERMINAL = ("completed", "blocked", "max_steps", "model_error", "no_finish", "interrupted")


class Agent:
    def __init__(self, workspace: str | Path, toolbox: ToolBox, system_prompt: str, cfg: Config | None = None,
                 provider=None, output: Callable[[str], None] | None = None) -> None:
        self.cfg = cfg or Config.from_env()
        self.session = Session(Path(workspace))
        self.session.workspace.mkdir(parents=True, exist_ok=True)
        self.toolbox = toolbox
        self.system_prompt = system_prompt
        self.provider = provider or ChatProvider(self.cfg)
        self.output = output or (lambda text: print(text, flush=True))
        self.state: dict = {}
        if "finish" not in toolbox.tools:
            self._add_finish_tool()

    # -- public API ---------------------------------------------------------
    def start(self, task: str) -> dict:
        if self.session.exists():
            raise ValueError(f"{self.session.path} exists: use resume() or a new workspace")
        self.state = {"version": 1, "task": task, "status": "running", "stop_reason": None, "steps": 0,
                      "model_failures_in_a_row": 0, "nudges_in_a_row": 0, "pending_call": None,
                      "usage": {"prompt_tokens": 0, "completion_tokens": 0}, "result": None,
                      "config": {"model": self.cfg.model, "base_url": self.cfg.base_url, "max_steps": self.cfg.max_steps},
                      "messages": [{"role": "system", "content": self.system_prompt},
                                   {"role": "user", "content": task}]}
        self.session.event("session_started", model=self.cfg.model, max_steps=self.cfg.max_steps,
                           tools=list(self.toolbox.tools))
        return self._run()

    def resume(self) -> dict:
        self.state = self.session.load()
        if self.state["status"] in ("completed", "blocked"):
            return self.state
        self.session.event("session_resumed", previous_status=self.state["status"], previous_reason=self.state.get("stop_reason"))
        self.state.update(status="running", stop_reason=None, model_failures_in_a_row=0)
        self.state["messages"][0] = {"role": "system", "content": self.system_prompt}
        return self._run()

    # -- loop -------------------------------------------------------------------
    def _run(self) -> dict:
        self.session.dir.mkdir(parents=True, exist_ok=True)
        with (self.session.dir / "run.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("another process is running this session") from None
            started = time.monotonic()
            try:
                self._recover_interrupted_call()
                while self.state["status"] == "running":
                    calls = self._unanswered_calls()
                    if calls:
                        self._run_tools(calls)
                    else:
                        self._model_step()
                    self._save()
            except KeyboardInterrupt:
                self._stop("interrupted", "keyboard interrupt")
            finally:
                self._write_result(time.monotonic() - started)
        return self.state

    def _model_step(self) -> None:
        st, cfg = self.state, self.cfg
        if st["steps"] >= cfg.max_steps:
            return self._stop("max_steps", f"reached {cfg.max_steps} model requests without finish")
        st["steps"] += 1
        self._save()
        left = cfg.max_steps - st["steps"]
        # Ephemeral note, appended after the stable prefix so prompt caching still works (Manus, KV-cache).
        note = {"role": "user", "content": f"[runtime] {left} model requests left after this one. "
                                           "End with finish(...) when the deliverable is verified."}
        self.session.event("model_request_started", step=st["steps"])
        t0 = time.monotonic()
        try:
            message, usage, reason = self.provider.complete(st["messages"] + [note], self.toolbox.schemas())
        except ProviderError as exc:
            st["model_failures_in_a_row"] += 1
            self.session.event("model_request_failed", step=st["steps"], seconds=round(time.monotonic() - t0, 2),
                               retryable=exc.retryable, error=str(exc)[:300])
            if exc.retryable and st["model_failures_in_a_row"] <= cfg.max_model_retries:
                time.sleep(min(30, 5 * st["model_failures_in_a_row"]))
                return None
            return self._stop("model_error", str(exc)[:300])
        st["model_failures_in_a_row"] = 0
        for call in message.get("tool_calls", []):
            size = len(call["function"]["arguments"])
            if size > cfg.max_tool_arg_chars:   # P10: runaway output (ppt-agent-harness: 180 KB of '____')
                call["function"]["arguments"] = json.dumps({"__discarded__": size})
                self.session.event("oversized_arguments_discarded", step=st["steps"], tool=call["function"]["name"], chars=size)
        st["messages"].append(message)
        for key in ("prompt_tokens", "completion_tokens"):
            st["usage"][key] += int(usage.get(key) or 0)
        self.session.event("model_response", step=st["steps"], seconds=round(time.monotonic() - t0, 2),
                           finish_reason=reason, usage=usage, text_chars=len(message.get("content") or ""),
                           tool_calls=[c["function"]["name"] for c in message.get("tool_calls", [])])
        if message.get("content"):
            self.output(f"[model] {message['content'][:2000]}")
        if message.get("tool_calls"):
            st["nudges_in_a_row"] = 0
        elif not cfg.require_finish:
            self._stop("completed", "model replied without tool calls")
        elif st["nudges_in_a_row"] < 2:
            # P9: text alone does not finish a task, but don't loop forever on a model that only talks.
            st["nudges_in_a_row"] += 1
            st["messages"].append({"role": "user", "content": "[runtime] The task is still open. Continue with tools, "
                                   "or call finish(status='done', ...) when verified, or finish(status='blocked', ...) "
                                   "with the exact blocker."})
        else:
            self._stop("no_finish", "model stopped calling tools without finish")

    def _run_tools(self, calls: list) -> None:
        st = self.state
        for call in calls:
            name = call["function"]["name"]
            if st["status"] != "running":          # finish was called earlier in this batch
                self._answer(call, {"ok": False, "error": "Skipped: the task was already finished."})
                continue
            st["pending_call"] = call
            self._save()
            raw = call["function"]["arguments"]
            tool = self.toolbox.tools.get(name)
            try:
                args = json.loads(raw) if raw.strip() else {}
            except ValueError as exc:
                args, result = None, {"ok": False, "error": f"Arguments are not valid JSON ({exc}). Nothing was changed.",
                                      "fix": "Send one JSON object with the documented fields."}
            target = args.get(tool.target) if (tool and tool.target and isinstance(args, dict)) else None
            self.session.event("tool_started", step=st["steps"], id=call["id"], tool=name,
                               args_hash=args_hash(raw), target=target)
            t0 = time.monotonic()
            if isinstance(args, dict) and "__discarded__" in args:
                result = {"ok": False, "error": f"Your {name} arguments were {args['__discarded__']} characters "
                          "(runaway repetition) and were discarded. Nothing was changed.",
                          "fix": "Retry with compact arguments; split large content across several calls."}
            elif args is not None:
                self.output(f"[tool] {name}")
                result = self.toolbox.execute(name, args)
            self._answer(call, result)
            st["pending_call"] = None
            self.session.event("tool_finished", step=st["steps"], id=call["id"], tool=name, args_hash=args_hash(raw),
                               target=target, ok=bool(result.get("ok")), seconds=round(time.monotonic() - t0, 3),
                               error=(str(result.get("error"))[:300] if not result.get("ok") else None))
            self._save()

    # -- helpers ------------------------------------------------------------------
    def _answer(self, call: dict, result: dict) -> None:
        self.state["messages"].append({"role": "tool", "tool_call_id": call["id"], "content": self._tool_content(call["id"], result)})

    def _tool_content(self, call_id: str, result: dict) -> str:
        """Bounded tool output that stays valid JSON and keeps ok/error/fix/next (P7, Anthropic tool guide)."""
        content = json.dumps(result, ensure_ascii=False)
        if len(content) <= self.cfg.tool_result_chars:
            return content
        path = self.session.dir / "tool-results" / f"{hashlib.sha1(call_id.encode()).hexdigest()[:16]}.json"
        atomic_json(path, result)
        meta = {"truncated": True, "full_result_path": str(path.relative_to(self.session.workspace)),
                "read_more": "The full result is saved at full_result_path; read only the part you need."}
        for count, width in ((8, 1200), (4, 600), (2, 300), (1, 120)):
            def brief(value: Any, _c: int = count, _w: int = width) -> Any:
                if isinstance(value, str):
                    return value if len(value) <= _w else value[:_w] + " …[cut]"
                if isinstance(value, list):
                    return [brief(v, _c, _w) for v in value[:_c]] + ([f"…{len(value) - _c} more"] if len(value) > _c else [])
                if isinstance(value, dict):
                    return {k: brief(v, _c, _w) for k, v in value.items()}
                return value
            content = json.dumps({**brief(result), **meta}, ensure_ascii=False)
            if len(content) <= self.cfg.tool_result_chars:
                return content
        return json.dumps({**{k: result[k] for k in ("ok", "error", "fix", "next") if k in result}, **meta}, ensure_ascii=False)

    def _unanswered_calls(self) -> list:
        messages = self.state["messages"]
        for index in range(len(messages) - 1, -1, -1):
            if messages[index]["role"] == "assistant":
                answered = {m.get("tool_call_id") for m in messages[index + 1:] if m["role"] == "tool"}
                return [c for c in messages[index].get("tool_calls", []) if c["id"] not in answered]
        return []

    def _recover_interrupted_call(self) -> None:
        """A process died while a tool ran: its side effects are unknown, so never replay it blindly.
        Tools with external side effects (video jobs, payments) must also be idempotent themselves
        (e.g. persist the remote task id before waiting) so that a deliberate retry is safe."""
        call = self.state.get("pending_call")
        if call:
            self._answer(call, {"ok": False, "error": "Interrupted while this tool was running; side effects unknown.",
                                "fix": "Inspect the current state before deciding whether to call it again."})
            self.session.event("tool_interrupted", id=call["id"], tool=call["function"]["name"])
            self.state["pending_call"] = None

    def _add_finish_tool(self) -> None:
        @self.toolbox.add("finish", "End the task. Call only after the deliverable exists and you checked it, or when "
                          "you are blocked. Text replies alone do not end the task.",
                          {"properties": {"status": {"type": "string", "enum": ["done", "blocked"]},
                                          "summary": {"type": "string", "description": "What was done, what was checked, known limits."},
                                          "artifacts": {"type": "array", "items": {"type": "string"},
                                                        "description": "Workspace-relative paths of deliverables."}},
                           "required": ["status", "summary"]})
        def finish(status, summary, artifacts=()) -> dict[str, Any]:
            root, kept, problems = self.session.workspace, [], []
            for artifact in artifacts:
                try:
                    target = safe_path(root, artifact)          # same rule as every file tool (P4)
                except ToolError as exc:
                    problems.append(f"{artifact}: {exc.error}")
                    continue
                if not target.exists():
                    problems.append(f"{artifact}: does not exist")
                    continue
                kept.append(str(target.relative_to(root)))
            if status == "done" and problems:
                raise ToolError("Not finished; these artifacts are not deliverable: " + "; ".join(problems),
                                fix="Create them first, or list only existing ordinary workspace-relative paths.")
            self.state["result"] = {"status": status, "summary": summary, "artifacts": kept}
            self._stop("completed" if status == "done" else "blocked", "finish called")
            return {"ok": True, "message": "Task closed."}

    def _stop(self, status: str, reason: str) -> None:
        self.state["status"], self.state["stop_reason"] = status, reason

    def _save(self) -> None:
        self.session.save(self.state)

    def _write_result(self, seconds: float) -> None:
        st = self.state
        self._save()
        finished = st.get("result") or {}
        result = {"status": st["status"], "stop_reason": st.get("stop_reason"), "steps": st["steps"],
                  "usage": st["usage"], "session_seconds": round(seconds, 1),
                  "summary": finished.get("summary"), "artifacts": finished.get("artifacts", [])}
        atomic_json(self.session.dir / "result.json", result)
        self.session.event("session_stopped", **{k: result[k] for k in ("status", "stop_reason", "steps", "session_seconds")})


# --------------------------------------------------------------------------- demo tools (replace in a real project)

SYSTEM_PROMPT = """You are a file-working agent. Finish the user's task by choosing your own sequence of tools.
Work inside the workspace; paths are workspace-relative. Check your deliverable (read it back) before
calling finish. If a tool returns ok=false, read its error and fix fields and adapt; do not repeat the
same call unchanged. Several independent small tool calls may be sent in one response."""


def build_demo_tools(workspace: Path) -> ToolBox:
    box, root = ToolBox(), workspace.resolve()

    def resolve(path: str) -> Path:
        return safe_path(root, path)

    @box.add("list_files", "List files under a workspace directory (recursive, max 200 entries).",
             {"properties": {"path": {"type": "string", "description": "Directory, default '.'"}}})
    def list_files(path=".") -> dict[str, Any]:
        base = resolve(path)
        files = sorted(str(p.relative_to(root)) for p in base.rglob("*") if p.is_file() and ".agent" not in p.parts)
        return {"files": files[:200], "total": len(files)}

    @box.add("read_file", "Read a UTF-8 text file. Long files: use offset/limit (lines).",
             {"properties": {"path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
              "required": ["path"]}, target="path")
    def read_file(path, offset=0, limit=400) -> dict[str, Any]:
        target = resolve(path)
        if not target.is_file():
            near = sorted(str(p.relative_to(root)) for p in target.parent.glob("*"))[:20] if target.parent.exists() else []
            raise ToolError(f"No file '{path}'.", fix="Pick an existing path (see candidates) or create it with write_file.",
                            candidates=near)
        # Show the file exactly as stored. An earlier version joined lines and hid the trailing
        # newline; DeepSeek then wrote probe files to find out what write_file really saves
        # (one replay: 7 model calls vs 4 on the same edit). Tool output must not misreport state.
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        text = "".join(lines[offset:offset + limit])
        return {"path": path, "lines": len(lines), "offset": offset, "text": text,
                "ends_with_newline": bool(lines) and lines[-1].endswith("\n"),
                **({"more": f"{len(lines) - offset - limit} more lines; call again with offset={offset + limit}"}
                   if len(lines) > offset + limit else {})}

    @box.add("write_file", "Create or overwrite a UTF-8 text file with the complete content.",
             {"properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]},
             target="path")
    def write_file(path, content) -> dict[str, Any]:
        target = resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"path": path, "chars": len(content), "ends_with_newline": content.endswith("\n"),
                "next": "Saved completely. Do not rewrite it unless you intend to change it; read_file to verify."}

    return box


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--task")
    parser.add_argument("--task-file")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--env-file", help="KEY=VALUE file with LLM_BASE_URL / LLM_MODEL / LLM_API_KEY ...")
    parser.add_argument("--model")
    parser.add_argument("--max-steps", type=int)
    parser.add_argument("--reasoning-effort")
    args = parser.parse_args(argv)
    if args.env_file:
        load_env_file(args.env_file)
    cfg = Config.from_env(model=args.model, max_steps=args.max_steps, reasoning_effort=args.reasoning_effort)
    workspace = Path(args.workspace)
    agent = Agent(workspace, build_demo_tools(workspace), SYSTEM_PROMPT, cfg)
    if args.resume:
        state = agent.resume()
    else:
        task = args.task or (Path(args.task_file).read_text(encoding="utf-8") if args.task_file else None)
        if not task:
            parser.error("--task, --task-file or --resume is required")
        state = agent.start(task)
    print(json.dumps({"status": state["status"], "stop_reason": state.get("stop_reason"), "steps": state["steps"]},
                     ensure_ascii=False))
    return 0 if state["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
