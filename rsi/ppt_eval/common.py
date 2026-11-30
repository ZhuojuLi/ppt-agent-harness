from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIMENSIONS = ("task_coverage", "source_fidelity", "communication", "visual_quality")
VERDICTS = {"pass", "fail", "unknown", "error", "not_applicable"}


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text))


def load_document(path: Path) -> dict:
    import yaml
    obj = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"需要对象文档：{path}")
    return obj


def new_run_id(label: str) -> str:
    slug = re.sub(r"[^\w-]", "-", label)[:45]
    return time.strftime("%Y%m%d-%H%M%S-") + slug + "-" + uuid.uuid4().hex[:6]


def result(cid: str, dimension: str, verdict: str, reason: str,
           *, critical: bool = False, evidence: list | None = None,
           method: str = "deterministic") -> dict:
    if verdict not in VERDICTS:
        raise ValueError(f"无效判定：{verdict}")
    return {"id": cid, "dimension": dimension, "method": method,
            "critical": critical, "verdict": verdict, "reason": reason,
            "evidence": evidence or []}


def reserve_output(path: Path, inputs: list[Path]) -> Path:
    """Never overwrite inputs or reuse a run folder, including through symlinks."""
    out = path.resolve()
    protected = [ROOT.parent / "ppt-agent", ROOT.parent / "ppt-skill-agent"]
    if any(out == p.resolve() or out.is_relative_to(p.resolve()) for p in protected):
        raise ValueError("生产项目只读，输出必须写在独立评测目录")
    for p in inputs:
        resolved = p.resolve()
        if resolved == out or resolved.is_relative_to(out):
            raise ValueError("输出目录不能覆盖或包含输入")
    out.mkdir(parents=True, exist_ok=False)
    return out
