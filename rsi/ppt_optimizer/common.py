from __future__ import annotations

import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from importlib import metadata
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
RUNTIME_DIRS = ("agent", "tools", "guide", "skill")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


def read(path: Path) -> Any:
    import yaml
    obj = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(obj, dict):
        raise ValueError(f"Expected an object: {path}")
    return obj


def write(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def identifier(label="run") -> Any:
    return time.strftime("%Y%m%d-%H%M%S-") + label + "-" + uuid.uuid4().hex[:8]


def inside(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()) or resolved == root.resolve():
        raise ValueError(f"Output must be below {root}")
    return resolved


def files(root: Path) -> dict[str, str]:
    if root.is_symlink():
        raise ValueError(f"Symlinks are not accepted in frozen inputs: {root}")
    found = {}
    for p in sorted(root.rglob("*")):
        if "__pycache__" in p.parts or p.suffix == ".pyc":
            continue
        if p.is_symlink():
            raise ValueError(f"Symlinks are not accepted in frozen inputs: {p}")
        if p.is_file():
            found[p.relative_to(root).as_posix()] = digest(p)
    return found


def tree_hash(root: Path) -> str:
    return canonical(files(root))


def copy_tree(source: Path, destination: Path) -> None:
    before = files(source)
    destination.mkdir(parents=True, exist_ok=False)
    for name in before:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
    if files(destination) != before or files(source) != before:
        raise ValueError("Input changed while creating snapshot")


def snapshot_runtime(source: Path, destination: Path, producer="legacy_workflow") -> Any:
    destination.mkdir(parents=True, exist_ok=False)
    if producer not in {"legacy_workflow", "ppt_agent"}:
        raise ValueError("Unknown producer")
    for name in (("ppt_agent",) if producer == "ppt_agent" else RUNTIME_DIRS):
        if not (source / name).is_dir():
            raise ValueError(f"Missing generator runtime directory: {name}")
        copy_tree(source / name, destination / name)
    if producer == "ppt_agent":
        metadata = source / "pyproject.toml"
        if metadata.is_file():
            if metadata.is_symlink():
                raise ValueError("Linked project metadata is not accepted")
            before = digest(metadata)
            shutil.copyfile(metadata, destination / metadata.name)
            if before != digest(metadata) or before != digest(destination / metadata.name):
                raise ValueError("Project metadata changed while freezing")
        # Tool subprocesses intentionally strip PYTHONPATH. Keep Python imports
        # bound to this snapshot via PATH, instead of the host's editable install.
        launchers = destination / '_optimizer-bin'
        launchers.mkdir()
        launcher = ('#!/bin/sh\nset -eu\n'
                    'producer_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)\n'
                    'PYTHONPATH="$producer_root" exec ' + shlex.quote(sys.executable) + ' "$@"\n')
        for name in ('python3', 'python'):
            (launchers / name).write_text(launcher)
            (launchers / name).chmod(0o755)
    return files(destination)


def clean_env(extra=None) -> Any:
    keys = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
            "http_proxy", "https_proxy", "all_proxy", "no_proxy", "FONTCONFIG_PATH", "FONTCONFIG_FILE")
    env = {k: os.environ[k] for k in keys if k in os.environ}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"})
    env.update(extra or {})
    return env


def resolve_path(value, base) -> Any:
    p = Path(value).expanduser()
    return (base / p).resolve() if not p.is_absolute() else p.resolve()


def execution_environment() -> dict[str, Any]:
    """Record installed runtime identity; no model or network calls."""
    packages = {}
    for name in ('python-pptx', 'Pillow', 'PyYAML', 'jsonschema', 'reportlab', 'lxml'):
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    tools = {}
    for name, command in [('libreoffice', ['libreoffice', '--version']),
                          ('poppler', ['pdftoppm', '-v']), ('font_catalog', ['fc-list'])]:
        try:
            value = subprocess.run(command, capture_output=True, timeout=5, env=clean_env())
            text = (value.stdout + value.stderr).decode('utf-8', 'replace')
            tools[name] = {'returncode': value.returncode,
                           'identity': canonical(sorted(text.splitlines())) if name == 'font_catalog' else text.strip()[:300]}
        except (OSError, subprocess.TimeoutExpired) as exc:
            tools[name] = {'error': type(exc).__name__}
    return {'python': platform.python_version(), 'python_executable': sys.executable,
            'platform': platform.platform(), 'packages': packages, 'tools': tools}
