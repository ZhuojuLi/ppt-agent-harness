from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .common import load_document, text_digest, write_json


def _unique_keys(pairs) -> Any:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"模型 JSON 重复字段：{key}")
        obj[key] = value
    return obj


def load_config(path: Path | None) -> dict:
    if path is None:
        return {}
    config = load_document(path)
    review = config.get("evidence_review", {})
    if not isinstance(review, dict) or type(review.get("enabled", True)) is not bool or type(review.get("max_calls", 4)) is not int or not 1 <= review.get("max_calls", 4) <= 8:
        raise ValueError("evidence_review 需要 enabled 布尔值和 1–8 内的 max_calls")
    for role in ("content", "visual", "director"):
        if role not in config:
            continue
        m = config[role]
        if not isinstance(m, dict) or not m.get("model") or not m.get("base_url"):
            raise ValueError(f"{role} 需要 model/base_url")
        url = urllib.parse.urlsplit(m["base_url"])
        if url.scheme not in {"http", "https"} or not url.netloc or url.username or url.password or url.query or url.fragment:
            raise ValueError(f"{role} base_url 无效，不能嵌入凭证或 query")
        if not (1 <= m.get("max_tokens", 6000) <= 32768 and 1 <= m.get("timeout_s", 120) <= 600):
            raise ValueError("模型预算无效")
        if "api_key" in m:
            raise ValueError("配置不能内嵌 API key，请使用 api_key_env 或 api_key_file")
    return config


class ModelClient:
    def __init__(self, config: dict, output: Path, *, profiler=None) -> None:
        self.config = config
        self.output = output
        self.calls: list[dict] = []
        self.profiler = profiler

    def call(self, role: str, system: str, user, *, label: str, schema: dict | None = None) -> dict:
        if self.profiler is not None:
            return self.profiler.invoke("model.chat_completion", self._call, role, system, user,
                                        label=label, schema=schema, kind="model",
                                        details={"role": role, "model": self.config.get(role, {}).get("model"), "label": label})
        return self._call(role, system, user, label=label, schema=schema)

    def _call(self, role: str, system: str, user, *, label: str, schema: dict | None = None) -> dict:
        cfg = self.config.get(role)
        if not cfg:
            raise ValueError(f"未配置 {role} 模型")
        n = len(self.calls) + 1
        stem = f"{n:03d}-{label}"
        record = {"role": role, "model": cfg["model"], "base_url": cfg["base_url"],
                  "prompt_sha256": text_digest(system + json.dumps(user, ensure_ascii=False)),
                  "label": label, "status": "error", "usage": None}
        self.calls.append(record)
        body = {"model": cfg["model"], "temperature": 0,
                "max_tokens": cfg.get("max_tokens", 6000),
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if cfg.get("enable_thinking") is not None:
            body["chat_template_kwargs"] = {"enable_thinking": cfg["enable_thinking"]}
        if cfg.get("reasoning_effort"):
            body["reasoning_effort"] = cfg["reasoning_effort"]
        if schema and cfg.get("structured_output"):
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "audit", "strict": True, "schema": schema}}
        # Preserve the actual prompt without duplicating huge base64 image payloads.
        archived = json.loads(json.dumps(body))
        if isinstance(archived["messages"][1]["content"], list):
            for block in archived["messages"][1]["content"]:
                if block.get("type") == "image_url":
                    block["image_url"] = {"data_sha256": text_digest(block["image_url"]["url"])}
        write_json(self.output / f"{stem}.request.json", archived)
        key = os.environ.get(cfg.get("api_key_env", "PPT_EVAL_API_KEY"), "")
        if cfg.get("api_key_file"):
            try:
                key = Path(cfg["api_key_file"]).expanduser().read_text().strip()
            except OSError as exc:
                record.update(error=f"读取鉴权文件失败：{type(exc).__name__}", wall_s=0.0)
                write_json(self.output / f"{stem}.meta.json", record)
                raise RuntimeError(record["error"]) from None
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(cfg["base_url"].rstrip("/") + "/chat/completions",
                                         data=json.dumps(body).encode(), headers=headers)
        t0 = time.monotonic()
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if urllib.parse.urlsplit(cfg["base_url"]).hostname in {"127.0.0.1", "localhost", "::1"} else urllib.request.build_opener()
            with opener.open(request, timeout=cfg.get("timeout_s", 120)) as resp:
                raw = json.load(resp)
            write_json(self.output / f"{stem}.response.json", raw)
            if not isinstance(raw, dict):
                raise ValueError("模型 HTTP 响应不是对象")
            record["usage"] = raw.get("usage")
            record["response_id"] = raw.get("id")
            choice = raw["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise ValueError(f"评委未正常结束：{choice.get('finish_reason')}")
            message = choice["message"]
            if not isinstance(message, dict) or not isinstance(message.get("content"), str):
                raise ValueError("模型没有返回文字 content")
            text = message["content"].strip()
            if text.startswith("```") and text.endswith("```"):
                text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            obj = json.loads(text, object_pairs_hook=_unique_keys)
            if not isinstance(obj, dict):
                raise ValueError("评委返回值不是对象")
            record["status"] = "completed"
            return obj
        except urllib.error.HTTPError as exc:
            record["error"] = f"HTTP {exc.code}"
            raise RuntimeError(record["error"]) from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError) as exc:
            record["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            raise RuntimeError(record["error"]) from None
        finally:
            record["wall_s"] = round(time.monotonic() - t0, 3)
            write_json(self.output / f"{stem}.meta.json", record)
