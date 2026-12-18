from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from .config import load_config


def main(argv=None) -> Any:
    p = argparse.ArgumentParser(description="独立离线 PPT Skill 优化器；不修改生产目录")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("plan", "run"):
        item = sub.add_parser(name, help="检查配置，不调用模型" if name=="plan" else "在独立快照中运行生成/评测和提议模型（产生真实模型调用）")
        item.add_argument("--config", type=Path, required=True)
        if name == "run":
            item.add_argument("--out", type=Path)
    for name in ("finalize", "test", "export"):
        item = sub.add_parser(name)
        item.add_argument("--run", type=Path, required=True)
        if name == "test":
            item.add_argument("--suite", type=Path, required=True)
        if name == "export":
            item.add_argument("--out", type=Path)
    sub.add_parser("demo", help="离线合成演示：零模型调用，真实独立渲染/审计，不能用于真实效果结论")
    args = p.parse_args(argv)
    try:
        if args.command in {"plan", "run"}:
            cfg = load_config(args.config)
            if args.command == "plan":
                tasks = cfg["tasks"]
                baseline = sum(len(x) for x in tasks.values()) * cfg["budget"]["repeats"]
                result = {"ready_for_search": bool(tasks["development"] and tasks["validation"]),
                          "producer": cfg["producer"], "generation_runtime": cfg.get('generation', {}).get('runtime'),
                          "selection": cfg['selection'],
                          "tasks": {s: len(items) for s, items in tasks.items()}, "baseline_trials": baseline,
                          "maximum_trials_if_all_candidates_reach_validation": baseline*(cfg["budget"]["iterations"]+1),
                          "trial_budget": cfg["budget"]["max_trials"], "allowed_documents": cfg["allowed_documents"],
                          "model_called": False, "note": "Missing validation tasks blocks run; test is supplied only after finalization."}
            else:
                from .runner import Search
                search = Search(cfg, args.out.resolve() if args.out else None)
                state = search.run()
                print(json.dumps({"run": str(search.root), "status": state["status"], "champion": state["champion"]},ensure_ascii=False,indent=2))
                return 2 if state["status"] == "error" else 0
        elif args.command == "demo":
            from .demo import demo
            result = demo()
        else:
            from .runner import export, finalize, run_holdout
            if args.command == "finalize":
                result = {"finalized": str(finalize(args.run))}
            elif args.command == "test":
                out = run_holdout(args.run, args.suite)
                result = {"report": str(out)}
                if json.loads(out.read_text())["status"] == "error":
                    print(json.dumps(result, ensure_ascii=False))
                    return 2
            else:
                result = {"export": str(export(args.run, args.out.resolve() if args.out else None)), "production_applied": False}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
        print(f"ppt-optimizer: {type(exc).__name__}: {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
