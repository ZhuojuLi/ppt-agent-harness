from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from .agent import Agent
from .config import Config
from .merge import merge_pages
from .pptd import check as check_pptd
from .pptd import render_project as export_pptd
from .pptd_backend.convert import convert_pptx
from .presentation import inspect_deck, render_deck
from .provider import ChatProvider
from .skills import SkillRegistry
from .storage import Session, digest


def add_runtime_options(parser) -> None:
    parser.add_argument("--env-file", type=Path, help="Explicit local model configuration file; never copied into task workspaces")
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--max-turns", type=int)
    parser.add_argument("--max-seconds", type=float)
    parser.add_argument("--max-tokens", type=int)
    parser.add_argument("--token-budget", type=int)
    parser.add_argument("--context-chars", type=int)
    parser.add_argument("--request-timeout", type=float)
    parser.add_argument("--skip-visual-qa", dest="vision", action="store_false", default=None)
    parser.add_argument("--disable-shell", dest="shell", action="store_false", default=None)
    parser.add_argument("--skill-dir", action="append", default=[], help="Folder containing additional skill directories; same-name skills override bundled ones")


def config_for(args, stored=None) -> Any:
    fields = ("model", "base_url", "max_turns", "max_seconds", "max_tokens", "token_budget", "context_chars", "request_timeout", "vision", "shell")
    values = dict(stored or {})
    if args.env_file:
        mapping = {"PPT_AGENT_BASE_URL": "base_url", "PPT_AGENT_MODEL": "model",
                   "PPT_AGENT_API_KEY": "api_key", "PPT_AGENT_REASONING_EFFORT": "reasoning_effort"}
        for line in args.env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:]
            key, separator, value = line.partition("=")
            if not separator or key.strip() not in mapping:
                raise ValueError("env-file accepts only PPT_AGENT_BASE_URL/MODEL/API_KEY/REASONING_EFFORT assignments")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            values[mapping[key.strip()]] = value
    values.update({key: getattr(args, key) for key in fields if getattr(args, key) is not None})
    return Config.from_env(**values)


def parse_pages(text) -> Any:
    try:
        pages = sorted({int(n.strip()) for n in text.split(",")})
        if not pages or min(pages) < 1:
            raise ValueError
        return pages
    except ValueError:
        raise ValueError("--edit-pages must be comma-separated positive page numbers, for example 4,7") from None


def import_inputs(workspace, paths) -> Any:
    imported, mapping = [], {}
    for text in paths:
        source = Path(text).resolve()
        if source in mapping:
            continue
        if not source.is_file():
            raise ValueError(f"Input file not found: {source}")
        target = workspace / "inputs" / source.name
        if target.exists() and source != target:
            target = workspace / "inputs" / f"{len(imported) + 1}-{source.name}"
        target.parent.mkdir(parents=True, exist_ok=True)
        if source != target.resolve():
            shutil.copy2(source, target)
        relative = str(target.relative_to(workspace))
        imported.append(relative)
        mapping[source] = relative
    return imported, mapping


def main(argv=None) -> Any:
    parser = argparse.ArgumentParser(prog="ppt-agent", description="Model-directed presentation coding agent")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Create a new task session")
    run.add_argument("task", nargs="?")
    run.add_argument("--task-file", type=Path)
    run.add_argument("--workspace", type=Path, default=None)
    run.add_argument("--input", action="append", default=[])
    run.add_argument("--original", help="Original PPTX for an explicitly scoped edit; imported automatically")
    run.add_argument("--edit-pages", help="Only these 1-based pages may change, e.g. 4,7")
    add_runtime_options(run)
    resume = commands.add_parser("resume", help="Resume an interrupted/incomplete task")
    resume.add_argument("workspace", type=Path)
    add_runtime_options(resume)
    commands.add_parser("doctor", help="Check local dependencies without model calls")
    commands.add_parser("skills", help="List bundled skills")
    models = commands.add_parser("models", help="List exact model IDs offered by the configured gateway")
    add_runtime_options(models)
    inspect = commands.add_parser("inspect", help="Inspect actual PPTX structure")
    inspect.add_argument("pptx", type=Path)
    render = commands.add_parser("render", help="Render actual PPTX to numbered page images")
    render.add_argument("pptx", type=Path)
    render.add_argument("--output", type=Path, required=True)
    check = commands.add_parser("check-pptd", help="Validate a PPTD project")
    check.add_argument("project", type=Path)
    check.add_argument("--editing", action="store_true", help="Treat heuristic text-size overflow as a warning for an existing-deck edit")
    export = commands.add_parser("export-pptd", help="Validate and export PPTD to native PPTX")
    export.add_argument("project", type=Path)
    export.add_argument("--output", type=Path, required=True)
    export.add_argument("--editing", action="store_true", help="Use the existing-deck edit check policy; creation remains strict by default")
    importer = commands.add_parser("import-pptx", help="Convert common PPTX objects to PPTD with a loss report")
    importer.add_argument("pptx", type=Path)
    importer.add_argument("--output", type=Path, required=True)
    merge = commands.add_parser("merge-pages", help="Replace target pages while preserving all other slide dependencies")
    merge.add_argument("original", type=Path)
    merge.add_argument("replacement", type=Path)
    merge.add_argument("--pages", required=True)
    merge.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "doctor":
            modules = {name: importlib.util.find_spec(name) is not None for name in ("pptx", "PIL", "yaml", "jsonschema")}
            programs = {name: shutil.which(name) for name in ("libreoffice", "pdftoppm", "python3", "bash")}
            result = {"ok": all(modules.values()) and all(programs.values()), "python": sys.version.split()[0], "modules": modules, "programs": programs}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 1
        if args.command == "skills":
            print(json.dumps(SkillRegistry().catalog(), ensure_ascii=False, indent=2))
            return 0
        if args.command == "models":
            print(json.dumps({"models": ChatProvider(config_for(args)).list_models()}, ensure_ascii=False, indent=2))
            return 0
        if args.command in {"inspect", "render"}:
            file = args.pptx.resolve()
            result = inspect_deck(file) if args.command == "inspect" else render_deck(file, args.output.resolve())
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok", True) else 1
        if args.command in {"check-pptd", "export-pptd"}:
            result = check_pptd(args.project.resolve(), editing=args.editing) if args.command == "check-pptd" else export_pptd(args.project.resolve(), args.output.resolve(), editing=args.editing)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result.get("ok") else 1
        if args.command == "import-pptx":
            if args.output.exists() and any(args.output.iterdir()):
                raise ValueError("Import output must be new or empty")
            print(json.dumps(convert_pptx(args.pptx.resolve(), args.output.resolve()), ensure_ascii=False, indent=2))
            return 0
        if args.command == "merge-pages":
            print(json.dumps(merge_pages(args.original.resolve(), args.replacement.resolve(), parse_pages(args.pages), args.output.resolve()), ensure_ascii=False, indent=2))
            return 0
        if args.command == "resume":
            workspace = args.workspace.resolve()
            state = Session(workspace).load()
            config = config_for(args, state["config"])
            agent = Agent(workspace, config, skill_dirs=args.skill_dir or state.get("skill_dirs", []))
            state = agent.run()
        else:
            if bool(args.task) == bool(args.task_file):
                raise ValueError("Provide either a task string or --task-file")
            task = args.task if args.task is not None else args.task_file.read_text(encoding="utf-8")
            if not task.strip():
                raise ValueError("Task cannot be empty")
            config = config_for(args)
            workspace = (args.workspace or Path("runs") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")).resolve()
            if (workspace / ".ppt-agent" / "session.json").exists():
                raise ValueError("Workspace has an existing session; use resume or a new workspace")
            if bool(args.original) != bool(args.edit_pages):
                raise ValueError("Use --original and --edit-pages together for scope enforcement")
            pages = parse_pages(args.edit_pages) if args.edit_pages else None
            files = [*args.input, *([args.original] if args.original else [])]
            imported, mapping = import_inputs(workspace, files)
            scope = None
            if args.original:
                original = mapping[Path(args.original).resolve()]
                if max(pages) > inspect_deck(workspace / original)["page_count"]:
                    raise ValueError("Edit scope includes a page outside the original deck")
                scope = {"original": original, "pages": pages, "sha256": digest(workspace / original)}
            agent = Agent(workspace, config, skill_dirs=args.skill_dir)
            state = agent.run(task, inputs=imported, edit_scope=scope)
        print(json.dumps({"status": state["status"], "workspace": str(workspace),
                          "turns": state["turns"], "elapsed_seconds": round(state["elapsed_seconds"], 2),
                          "known_tokens": state["known_tokens"], "unknown_usage_calls": state["unknown_usage_calls"],
                          "delivery": state.get("delivery"), "stop_reason": state.get("stop_reason"),
                          "error": state.get("error")}, ensure_ascii=False, indent=2))
        return 0 if state["status"].startswith("completed") else 2
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"ppt-agent: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
