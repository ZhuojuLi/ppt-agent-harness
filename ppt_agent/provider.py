"""Minimal Chat Completions transport; provider choice stays in configuration."""
from __future__ import annotations

import base64
import copy
import io
import json
import mimetypes
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import Config
from .storage import digest


class ProviderError(RuntimeError):
    pass


MAX_IMAGE_BYTES = 1_200_000
MAX_IMAGE_SIDE = 1800


def _image_payload(path: Path) -> Any:
    """Send images at review resolution. Original photos (several MB each) made one request exceed the
    gateway body limit (HTTP 413, v1.3 edit replay e15) and ended the task."""
    data = path.read_bytes()
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    from PIL import Image
    with Image.open(path) as image:
        if len(data) <= MAX_IMAGE_BYTES and max(image.size) <= MAX_IMAGE_SIDE:
            return mime, data
        image = image.convert("RGB")
        image.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
        buffer = io.BytesIO()
        quality = 88
        while True:
            buffer.seek(0); buffer.truncate()
            image.save(buffer, "JPEG", quality=quality, optimize=True)
            if buffer.tell() <= MAX_IMAGE_BYTES or quality <= 50:
                return "image/jpeg", buffer.getvalue()
            quality -= 12


class ChatProvider:
    def __init__(self, config: Config) -> None:
        self.config = config

    def list_models(self) -> Any:
        headers = {"Authorization": f"Bearer {self.config.api_key}"} if self.config.api_key else {}
        request = urllib.request.Request(self.config.base_url.rstrip("/") + "/models", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.config.request_timeout) as response:
                data = json.load(response)
            return [entry["id"] for entry in data["data"]]
        except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as exc:
            raise ProviderError(f"Could not list models: {type(exc).__name__}") from None

    def complete(self, messages, tools, timeout: float, output_tokens: int, reasoning_effort: str | None = None) -> Any:
        wire = copy.deepcopy(messages)
        for message in wire:
            if isinstance(message.get("content"), list):
                for part in message["content"]:
                    if part.get("type") == "local_image":
                        path = Path(part["path"])
                        if digest(path) != part["sha256"]:
                            raise ProviderError(f"Image changed since attachment: {path}")
                        mime, data = _image_payload(path)
                        encoded = base64.b64encode(data).decode("ascii")
                        part.clear()
                        part.update(type="image_url", image_url={"url": f"data:{mime};base64,{encoded}", "detail": "high"})
        payload = {"model": self.config.model, "messages": wire, "tools": tools,
                   "tool_choice": "auto", "max_tokens": output_tokens}
        effort = reasoning_effort or self.config.reasoning_effort
        if effort and self.config.model.lower().startswith("claude-"):
            # Current Claude models take adaptive thinking + output_config.effort; some gateways turn
            # reasoning_effort into fixed-budget thinking, which claude-sonnet-4-5 rejects with a 400.
            payload["thinking"] = {"type": "adaptive"}
            payload["output_config"] = {"effort": effort}
        elif effort:
            payload["reasoning_effort"] = effort
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        request = urllib.request.Request(
            self.config.base_url.rstrip("/") + "/chat/completions",
            json.dumps(payload, ensure_ascii=False).encode(), headers, method="POST")
        # A single transient gateway error (429/5xx, dropped connection) would otherwise fail the whole
        # task. Retry at most twice with short backoff, never beyond this request's time budget.
        # Timeouts are not retried: the budget is already spent.
        deadline = time.monotonic() + timeout
        for attempt in range(3):
            remaining = deadline - time.monotonic()
            try:
                with urllib.request.urlopen(request, timeout=max(0.01, remaining)) as response:
                    data = json.load(response)
                break
            except urllib.error.HTTPError as exc:
                body = exc.read(4096).decode("utf-8", errors="replace")
                if self.config.api_key:
                    body = body.replace(self.config.api_key, "[REDACTED]")
                error = ProviderError(f"Model HTTP {exc.code}: {body}")
                transient = exc.code in (429, 500, 502, 503, 504)
            except TimeoutError:
                raise ProviderError("Model request failed: TimeoutError") from None
            except (urllib.error.URLError, OSError, ValueError) as exc:
                error = ProviderError(f"Model request failed: {type(exc).__name__}")
                transient = isinstance(exc, (urllib.error.URLError, ConnectionError)) and \
                    not isinstance(getattr(exc, "reason", None), TimeoutError)
            backoff = 3 * (attempt + 1)
            if not transient or attempt == 2 or deadline - time.monotonic() < backoff + 30:
                raise error from None
            time.sleep(backoff)
        try:
            choice = data["choices"][0]
            raw = choice["message"]
            message = {"role": "assistant", "content": raw.get("content")}
            if raw.get("reasoning_content") is not None:
                message["reasoning_content"] = raw["reasoning_content"]
            calls = raw.get("tool_calls")
            if calls:
                if not isinstance(calls, list):
                    raise ValueError("tool_calls must be a list")
                ids = set()
                for call in calls:
                    if call["type"] != "function" or not call["id"] or call["id"] in ids:
                        raise ValueError("Invalid or duplicate tool call id")
                    ids.add(call["id"])
                    if not isinstance(call["function"]["name"], str) or not isinstance(call["function"]["arguments"], str):
                        raise ValueError("Invalid tool call")
                message["tool_calls"] = calls
            return message, data.get("usage") or {}, choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ProviderError(f"Invalid model response: {type(exc).__name__}") from None
