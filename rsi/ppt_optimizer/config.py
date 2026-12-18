from __future__ import annotations

import copy
import re
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from .common import canonical, digest, read, resolve_path

GEN_ENV = {"LLM_BASE_URL", "LLM_MODEL", "LLM_PROVIDER", "LLM_REASONING_EFFORT", "LLM_THINKING",
           "LLM_HTTP_TIMEOUT", "LLM_HTTP_RETRIES", "VLM_BASE_URL", "VLM_MODEL", "PPT_LLM_CONCURRENCY"}
PRODUCERS = {"ppt_agent", "legacy_workflow"}
AGENT_RUNTIME = {"max_turns": 240, "max_seconds": 3600, "max_tokens": 32768,
                 "token_budget": 6000000, "context_chars": 128000, "request_timeout": 600,
                 "vision": True, "shell": True}


def document_path(value: str, producer=None) -> Any:
    if not isinstance(value, str):
        raise ValueError("Document path must be a string")
    p = PurePosixPath(value)
    if not isinstance(value, str) or p.is_absolute() or ".." in p.parts or "\\" in value or p.suffix != ".md":
        raise ValueError("Candidate paths must be relative Markdown documents")
    legacy = p.parts[0] == "guide" or p.parts[:2] == ("skill", "create") or str(p) == "skill/edit/SKILL.md"
    native = len(p.parts) >= 4 and p.parts[:2] == ("ppt_agent", "skills")
    if not ((legacy and producer in (None, "legacy_workflow")) or (native and producer in (None, "ppt_agent"))):
        raise ValueError("Document must belong to the selected producer's Markdown Skill tree")
    return p.as_posix()


def endpoint(value) -> None:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Model endpoint must be http(s) without embedded credentials or query")


def _validate_generation_and_proposer(cfg: dict, budget: dict, demo: bool) -> None:
    generation = cfg.get("generation", {})
    if not isinstance(generation, dict) or set(generation) - {"env", "env_from", "api_key_env", "vlm_api_key_env", "runtime"}:
        raise ValueError("Invalid generation settings")
    if cfg["producer"] == "ppt_agent":
        if not isinstance(generation.get("runtime", {}), dict):
            raise ValueError("generation.runtime must be an object")
        runtime = {**AGENT_RUNTIME, **generation.get("runtime", {})}
        if set(runtime) != set(AGENT_RUNTIME):
            raise ValueError("Unsupported ppt_agent runtime option")
        for key, value in runtime.items():
            valid = type(value) is bool if key in ("vision", "shell") else (type(value) is int and value > 0)
            if not valid:
                raise ValueError(f"Invalid ppt_agent runtime option {key}")
        if runtime["context_chars"] < 16000:
            raise ValueError("Agent context_chars must be at least 16000")
        if budget["generation_timeout_s"] < runtime["max_seconds"] + 30:
            raise ValueError("generation_timeout_s must allow Agent max_seconds plus 30 seconds for finalization")
        generation["runtime"] = runtime
        cfg["generation"] = generation
    elif generation.get("runtime"):
        raise ValueError("generation.runtime applies only to ppt_agent")
    if set(generation.get("env", {})) - GEN_ENV or set(generation.get("env_from", {})) - GEN_ENV:
        raise ValueError("Unsupported generation environment setting or literal API key")
    if set(generation.get("env", {})) & set(generation.get("env_from", {})):
        raise ValueError("generation env and env_from overlap")
    if cfg["producer"] == "ppt_agent":
        supplied = set(generation.get("env", {})) | set(generation.get("env_from", {}))
        if supplied - {"LLM_BASE_URL", "LLM_MODEL", "LLM_REASONING_EFFORT"}:
            raise ValueError("Use generation.runtime for ppt_agent budgets; one LLM endpoint/model/reasoning setting is supported")
    if not demo:
        supplied = set(generation.get("env", {})) | set(generation.get("env_from", {}))
        required = {"LLM_BASE_URL", "LLM_MODEL"}
        if cfg["producer"] == "legacy_workflow":
            required |= {"VLM_BASE_URL", "VLM_MODEL"}
        if not required.issubset(supplied):
            raise ValueError("Explicit generation LLM/VLM models and endpoints are required")
        if cfg["producer"] == "ppt_agent" and (supplied & {"VLM_BASE_URL", "VLM_MODEL"} or generation.get("vlm_api_key_env")):
            raise ValueError("ppt_agent uses one image-capable model; remove separate VLM settings")
    proposer = cfg.get("proposer", {})
    if "api_key" in proposer:
        raise ValueError("Proposer credentials must use api_key_env")
    if not demo:
        endpoint(proposer["base_url"])
        if not proposer.get("model"):
            raise ValueError("proposer.model is required")
    for key in ("timeout_s", "max_tokens"):
        if type(proposer.get(key, 120 if key == "timeout_s" else 6000)) is not int or proposer.get(key, 1) < 1:
            raise ValueError(f"Invalid proposer {key}")


def load_config(path: Path, *, demo: bool = False) -> dict:
    cfg = copy.deepcopy(read(path))
    if cfg.get("schema_version") != 1:
        raise ValueError("schema_version must be 1")
    if cfg.get("backend", "production") not in ({"synthetic_demo"} if demo else {"production"}):
        raise ValueError("Synthetic backend can only run through the demo command")
    cfg.setdefault("producer", "legacy_workflow")
    if cfg["producer"] not in PRODUCERS:
        raise ValueError("producer must be ppt_agent or legacy_workflow")
    if "test" in cfg or "holdout" in cfg:
        raise ValueError("Test suites belong to the separate test command, outside search configuration")
    base = path.resolve().parent
    for key in ("generator_root", "evaluator_root"):
        cfg[key] = str(resolve_path(cfg[key], base))
        if not Path(cfg[key]).is_dir():
            raise ValueError(f"Missing {key}")
    docs = cfg.get("allowed_documents")
    if not isinstance(docs, list) or not docs or len(docs) != len(set(docs)):
        raise ValueError("allowed_documents must be a nonempty unique list")
    for value in docs:
        name = document_path(value, cfg["producer"])
        file = Path(cfg["generator_root"]) / name
        if not file.is_file() or file.is_symlink():
            raise ValueError(f"Allowed document does not exist or is a symlink: {name}")
    budget = {"iterations": 3, "repeats": 1, "max_trials": 50, "wall_s": 14400,
              "generation_timeout_s": 3780 if cfg["producer"] == "ppt_agent" else 900, "evaluation_timeout_s": 600,
              "max_edit_chars": 4000, "max_document_chars": 60000, "max_growth_chars": 12000}
    budget.update(cfg.get("budget", {}))
    for key, value in budget.items():
        if type(value) is not int or value < (0 if key == "iterations" else 1):
            raise ValueError(f"Invalid integer budget {key}")
    cfg["budget"] = budget
    selection = cfg.setdefault("selection", {"validation_gate": "non_regression" if cfg["producer"] == "ppt_agent" else "improvement",
                                             "paired_holdout": cfg["producer"] == "ppt_agent"})
    if (not isinstance(selection, dict) or set(selection) != {"validation_gate", "paired_holdout"} or
            selection["validation_gate"] not in {"non_regression", "improvement"} or type(selection["paired_holdout"]) is not bool):
        raise ValueError("selection requires validation_gate:non_regression|improvement and paired_holdout:boolean")
    cfg.setdefault("render", True)
    if type(cfg["render"]) is not bool:
        raise ValueError("render must be boolean")
    if cfg.get("evaluation_config"):
        p = resolve_path(cfg["evaluation_config"], base)
        obj = read(p)
        for role in ("content", "visual", "director"):
            if role in obj:
                endpoint(obj[role]["base_url"])
                if "api_key" in obj[role]:
                    raise ValueError("Evaluator credentials must use env/file references")
                if obj[role].get("api_key_file"):
                    obj[role]["api_key_file"] = str(resolve_path(obj[role]["api_key_file"], p.parent))
        cfg["evaluation_config_data"] = obj
    else:
        cfg["evaluation_config_data"] = {}
    _validate_generation_and_proposer(cfg, budget, demo)
    tasks, seen_ids, split_groups, asset_splits = {}, set(), {}, {}
    for split in ("development", "validation"):
        items = cfg.get(split)
        if not isinstance(items, list):
            raise ValueError(f"{split} must be a task list")
        tasks[split] = []
        for item in items:
            task = load_task(item, base, split)
            if task["id"] in seen_ids:
                raise ValueError("Task IDs must be unique across splits")
            seen_ids.add(task["id"])
            if task["group_id"] in split_groups and split_groups[task["group_id"]] != split:
                raise ValueError("Task family/group overlaps development and validation")
            split_groups[task["group_id"]] = split
            for sha in task["asset_hashes"].values():
                if sha in asset_splits and asset_splits[sha] != split:
                    raise ValueError("Source/original/reference content overlaps data splits")
                asset_splits[sha] = split
            tasks[split].append(task)
    cfg["tasks"] = tasks
    cfg["config_path"] = str(path.resolve())
    return cfg


def load_task(item, base: Path, split: str) -> dict[str, Any]:
    if not isinstance(item, dict) or not isinstance(item.get("group_id"), str) or not item["group_id"].strip():
        raise ValueError("Each task requires a case path and explicit group_id")
    case_path = resolve_path(item["case"], base)
    case = read(case_path)
    if case.get("split") != split:
        raise ValueError(f"Case split must be {split}: {case_path}")
    cid = case.get("id", "")
    if not isinstance(cid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", cid):
        raise ValueError("Task ID must be a safe filename identifier")
    if not case.get("query") or not isinstance(case.get("criteria"), list) or not case["criteria"]:
        raise ValueError("Case needs query and frozen criteria")
    mode = item.get("mode", "create")
    if mode not in {"create", "edit"}:
        raise ValueError("Task mode must be create or edit")
    # Existing produced files and process claims must never define a new trial.
    for key in ("deck", "trace", "artifact_dir", "chain_id", "generator_model", "repeat_id", "seed",
                "producer_result", "producer_workspace"):
        case.pop(key, None)
    assets, hashes = {}, {}
    for key in ("source", "original", "reference"):
        if case.get(key):
            p = resolve_path(case[key], case_path.parent)
            if not p.is_file() or p.is_symlink():
                raise ValueError(f"Missing/linked task input {p}")
            assets[key] = str(p)
            hashes[key] = digest(p)
            case.pop(key)
    if mode == "edit" and "original" not in assets:
        raise ValueError("Editing needs an original PPTX")
    if mode == "create" and "original" in assets:
        raise ValueError("Creation cases must not include an original PPTX")
    logical = {"case": case, "assets": hashes, "group_id": item["group_id"], "mode": mode}
    return {"id": cid, "group_id": item["group_id"], "mode": mode, "case": case,
            "case_path": str(case_path), "assets": assets, "asset_hashes": hashes,
            "logical_sha256": canonical(logical)}
