from __future__ import annotations

from typing import Any

from .common import ROOT, identifier, write
from .config import load_config
from .runner import Search, export, finalize, run_holdout


def demo() -> dict[str, Any]:
    assets = ROOT/"artifacts"/identifier("demo-inputs")
    generator = assets/"generator"
    for name in ("agent", "tools", "guide", "skill"):
        (generator/name).mkdir(parents=True)
    (generator/"guide/FOUNDATION.md").write_text("BASELINE_RULE\n")
    tasks = {}
    for split, keyword in (("development", "Alpha"), ("validation", "Beta"), ("test", "Gamma")):
        path = assets/f"{split}.json"
        write(path, {"schema_version": 1, "id": f"synthetic-{split}", "query": keyword, "scenario": "synthetic-control-flow",
                     "split": split, "constraints": {"min_pages": 1, "max_pages": 1}, "criteria": [
                         {"id": "required-section", "dimension": "task_coverage", "method": "contains", "critical": True,
                          "description": "Synthetic required section is present", "expected": [keyword]}]})
        tasks[split] = {"case": str(path), "group_id": f"synthetic-{split}", "mode": "create"}
    config = assets/"config.json"
    write(config, {"schema_version": 1, "backend": "synthetic_demo", "generator_root": str(generator),
                   "evaluator_root": str(ROOT), "allowed_documents": ["guide/FOUNDATION.md"],
                   "development": [tasks["development"]], "validation": [tasks["validation"]], "render": True,
                   "budget": {"iterations": 1, "repeats": 1, "max_trials": 8, "wall_s": 300,
                              "generation_timeout_s": 30, "evaluation_timeout_s": 90}})
    search = Search(load_config(config, demo=True), ROOT/"artifacts"/identifier("synthetic-demo"))
    state = search.run()
    if state["status"] != "search_complete" or state["champion"] == "baseline":
        raise RuntimeError(f"Demo failed: {search.root}")
    finalize(search.root)
    suite = assets/"holdout.json"
    write(suite, {"tasks": [tasks["test"]]})
    report = run_holdout(search.root, suite)
    package = export(search.root)
    return {"run": str(search.root), "report": str(search.root/"report.md"), "holdout": str(report), "export": str(package),
            "model_calls": 0, "backend": "synthetic_demo", "note": "Deterministic fixture and real frozen ppt-eval rendering; no production model or optimization result."}
