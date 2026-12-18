"""Subprocess bridge: import frozen producer/evaluator only after sys.path setup."""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any


def main() -> Any:
    operation, job_path = sys.argv[1:]
    job = json.loads(Path(job_path).read_text())
    sys.path.insert(0, job["runtime"])
    sys.path.append(str(Path(__file__).resolve().parents[1]))
    output = Path(job["result"])
    try:
        if operation == "inspect":
            if job.get("producer") == "ppt_agent":
                import ppt_agent.agent
                result = {"status": "imported", "producer": "ppt_agent", "agent_module": ppt_agent.agent.__file__}
            else:
                import agent.edit_agent
                import agent.freeform
                result = {"status": "imported", "freeform_module": agent.freeform.__file__, "edit_module": agent.edit_agent.__file__}
        elif operation == "propose":
            from ppt_optimizer.proposer import propose
            value = propose(job["config"], job["documents"], job["feedback"], Path(job["archive"]), job["timeout_s"])
            result = {"status": "proposed", "proposal": value}
        elif operation == "validate":
            from ppt_eval.cases import load_case
            from ppt_eval.model import load_config
            load_case(Path(job["case"]))
            load_config(Path(job["config"]))
            result = {"status": "validated"}
        elif operation == "evaluate":
            from ppt_eval.audit import run_audit
            result = run_audit(Path(job["case"]), Path(job["output"]), config_path=Path(job["config"]), render=job["render"])
        elif operation == "generate":
            work = Path(job["output"])
            if job.get("producer") == "ppt_agent":
                from ppt_optimizer.native_agent import generate
                result = generate(job)
                output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False))
                return 0
            elif job.get("backend") == "synthetic_demo":
                from pptx import Presentation
                from pptx.util import Inches
                work.mkdir(parents=True)
                ppt = Presentation()
                slide = ppt.slides.add_slide(ppt.slide_layouts[6])
                text = "Synthetic control-flow fixture."
                rules = (Path(job["runtime"])/"guide/FOUNDATION.md").read_text()
                if "RETAIN_REQUIRED_SECTION" in rules:
                    text += "\n" + job["query"]
                slide.shapes.add_textbox(Inches(1), Inches(1), Inches(7), Inches(3)).text = text
                ppt.save(str(work/"deck.pptx"))
                raw = {"pptx": str(work/"deck.pptx"), "converged": True}
            elif job["mode"] == "edit":
                from agent.edit_agent import run_edit_agent
                raw = run_edit_agent(job["query"], job["original"], work)
            else:
                from agent.freeform import run_freeform
                material = Path(job["source"]).read_text() if job.get("source") else ""
                raw = run_freeform(job["query"], material, work)
            artifact = Path(raw.get("final_pptx") or raw.get("pptx") or "")
            if not artifact.is_file() or not artifact.resolve().is_relative_to(work.resolve()):
                raise ValueError("Generator returned an artifact outside its trial output")
            flags = []
            if raw.get("rolled_back"):
                flags.append("rolled_back")
            if raw.get("converged") is False:
                flags.append("review_not_converged")
            if raw.get("check_open") or raw.get("unfixed_issues"):
                flags.append("unresolved_generation_issues")
            result = {"status": "degraded" if flags else "normal", "artifact": str(artifact.resolve()), "flags": flags,
                      "backend": job.get("backend", "production"), "quality_passed": None}
        else:
            raise ValueError("Unknown worker operation")
        output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except Exception as exc:
        output.write_text(json.dumps({"status": "error", "error_type": type(exc).__name__, "message": str(exc)}, ensure_ascii=False))
        traceback.print_exc()
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
