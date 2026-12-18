from __future__ import annotations

import copy
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from .candidates import export_candidate, make_candidate, verify_candidate
from .common import (
    ROOT,
    canonical,
    clean_env,
    copy_tree,
    digest,
    execution_environment,
    files,
    identifier,
    inside,
    read,
    snapshot_runtime,
    tree_hash,
    write,
)
from .config import GEN_ENV, endpoint
from .selection import compare_trials, summarize

WORKER = Path(__file__).with_name("worker.py")


class BudgetExhausted(RuntimeError):
    pass


def invoke(operation, job, folder, timeout_s, env=None) -> Any:
    folder.mkdir(parents=True, exist_ok=True)
    job = {**job, "result": str((folder/"worker-result.json").resolve())}
    write(folder/"job.json", job)
    started = time.monotonic()
    proc = subprocess.Popen([sys.executable, str(WORKER), operation, str((folder/"job.json").resolve())],
                            cwd=job["runtime"], env=clean_env(env), stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
    timed_out = False
    try:
        output, _ = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
    log = output.decode("utf-8", "replace")
    secrets = [v for k, v in (env or {}).items() if k not in GEN_ENV and v]
    for value in secrets:
        log = log.replace(value, "[REDACTED]")
    (folder/"process.log").write_text(log)
    wall = round(time.monotonic()-started, 3)
    result_path = Path(job["result"])
    raw = result_path.read_text() if result_path.exists() else '{"status":"error","message":"Worker produced no result"}'
    for value in secrets:
        raw = raw.replace(value, "[REDACTED]")
    result = json.loads(raw)
    write(result_path, result)
    if timed_out or proc.returncode:
        result = {"status": "error", "message": "Worker timed out" if timed_out else "Worker process failed", "worker_detail": result}
        if operation == "generate" and job.get("producer") == "ppt_agent":
            manifest = Path(job["output"])/"run-result.json"
            if manifest.exists():
                record = read(manifest)
                if record.get("termination_reason") == "running":
                    record.update(status="incomplete", termination_reason="worker_deadline" if timed_out else "worker_error",
                                  observer={"returncode": proc.returncode, "timed_out": timed_out, "wall_s": wall})
                    write(manifest, record)
                result.update(producer="ppt_agent", producer_result=str(manifest), producer_workspace=job["output"])
    write(folder/"process.json", {"operation": operation, "returncode": proc.returncode, "timed_out": timed_out, "wall_s": wall})
    return result, wall


def resolve_generation(cfg) -> Any:
    spec = cfg.get("generation", {})
    env = {str(k): str(v) for k, v in spec.get("env", {}).items()}
    for target, origin in spec.get("env_from", {}).items():
        if not os.environ.get(origin):
            raise ValueError(f"Missing environment variable: {origin}")
        env[target] = os.environ[origin]
    for key in ("LLM_BASE_URL", "VLM_BASE_URL"):
        if key in env:
            endpoint(env[key])
    if cfg.get("producer", "legacy_workflow") == "legacy_workflow":
        env.setdefault("LLM_HTTP_RETRIES", "0")
        env.setdefault("PPT_LLM_CONCURRENCY", "2")
        env.setdefault("LLM_PROVIDER", "vllm")
        env.setdefault("LLM_THINKING", "0")
        env.setdefault("LLM_HTTP_TIMEOUT", "180")
    else:
        env.setdefault("LLM_REASONING_EFFORT", "low")
    for role, target in (("api_key_env", "LLM_API_KEY"), ("vlm_api_key_env", "VLM_API_KEY")):
        if spec.get(role):
            if not os.environ.get(spec[role]):
                raise ValueError(f"Missing credential environment variable: {spec[role]}")
            env[target] = os.environ[spec[role]]
    return env


def public_generation(env) -> dict[str, Any]:
    return {k: v for k, v in env.items() if not k.endswith(("KEY", "TOKEN"))}


def evaluation_env(config) -> Any:
    env = {}
    for role in ("content", "visual", "director"):
        name = config.get(role, {}).get("api_key_env")
        if name:
            if not os.environ.get(name):
                raise ValueError(f"Missing evaluator credential environment variable: {name}")
            env[name] = os.environ[name]
    return env


def freeze_tasks(tasks, root) -> Any:
    frozen = []
    for task in tasks:
        item = copy.deepcopy(task)
        folder = root/item["id"]
        folder.mkdir(parents=True)
        item["assets"] = {}
        for key, source in task["assets"].items():
            target = folder/(key+Path(source).suffix)
            target.write_bytes(Path(source).read_bytes())
            if digest(target) != task["asset_hashes"][key] or digest(Path(source)) != task["asset_hashes"][key]:
                raise ValueError("Task assets changed while freezing")
            item["assets"][key] = str(target.resolve())
        write(folder/"case.json", {**item["case"], **item["assets"]})
        item["frozen_case"] = str((folder/"case.json").resolve())
        frozen.append(item)
    return frozen


class Search:
    def __init__(self, cfg, output=None) -> None:
        self.cfg = cfg
        self.root = inside(output or ROOT/"artifacts"/identifier(), ROOT/"artifacts")
        self.root.mkdir(parents=True, exist_ok=False)
        self.start = time.monotonic()
        self.trials = 0
        self.state = {"schema_version": 1, "status": "preparing", "run_id": self.root.name,
                      "backend": cfg.get("backend", "production"), "champion": "baseline", "iterations": [], "trials": [],
                      "proposer_calls": 0, "test_consumed": False, "production_applied": False}
        self.state["proposer_count_scope"] = "Proposal worker dispatch attempts; not billed requests. See per-request usage records."
        self.save()

    def save(self) -> None:
        self.state["wall_s"] = round(time.monotonic()-self.start, 3)
        self.state["trial_count"] = self.trials
        write(self.root/"state.json", self.state)

    def settle_pending(self) -> None:
        for trial in self.state["trials"]:
            if trial["generation_status"] == "running":
                trial["generation_status"] = "error"
                trial["interrupted"] = True
            write(Path(trial["directory"])/"trial.json", trial)

    def event(self, stage, **details) -> None:
        with (self.root/"events.jsonl").open("a") as f:
            f.write(json.dumps({"wall_s": round(time.monotonic()-self.start, 3), "stage": stage, **details}, ensure_ascii=False)+"\n")
        print(stage, details, flush=True)

    def remaining(self) -> Any:
        remaining = self.cfg["budget"]["wall_s"] - (time.monotonic()-self.start)
        if remaining <= 0:
            raise BudgetExhausted("Search wall-clock budget exhausted")
        return remaining

    def prepare(self) -> None:
        self.generation_env = resolve_generation(self.cfg)
        self.eval_env = evaluation_env(self.cfg["evaluation_config_data"])
        self.baseline = self.root/"candidates/baseline/runtime"
        snapshot_runtime(Path(self.cfg["generator_root"]), self.baseline, self.cfg.get("producer", "legacy_workflow"))
        self.evaluator = self.root/"frozen/evaluator"
        self.evaluator.mkdir(parents=True)
        copy_tree(Path(self.cfg["evaluator_root"])/"ppt_eval", self.evaluator/"ppt_eval")
        self.eval_config = self.root/"frozen/evaluation-config.json"
        write(self.eval_config, self.cfg["evaluation_config_data"])
        self.tasks = {s: freeze_tasks(items, self.root/"frozen/tasks"/s) for s, items in self.cfg["tasks"].items()}
        self.eval_sha = tree_hash(self.evaluator)
        self.eval_config_sha = digest(self.eval_config)
        self.environment = execution_environment()
        self.optimizer_sha = tree_hash(ROOT/'ppt_optimizer')
        self.gen_protocol = canonical({"environment": public_generation(self.generation_env), "backend": self.state["backend"],
                                       "producer": self.cfg.get("producer", "legacy_workflow"),
                                       "runtime": self.cfg.get("generation", {}).get("runtime"),
                                       "execution_environment": self.environment,
                                       "adapter_sha256": self.optimizer_sha,
                                       "generation_timeout_s": self.cfg["budget"]["generation_timeout_s"],
                                       "render": self.cfg["render"]})
        write(self.root/"frozen/protocol.json", {"config": self.cfg, "resolved_generation_environment": public_generation(self.generation_env),
                                               "execution_environment": self.environment,
                                               "optimizer_source_sha256": self.optimizer_sha,
                                               "generator_files": files(self.baseline), "evaluator_sha256": self.eval_sha,
                                               "generation_protocol_sha256": self.gen_protocol})
        self.frozen_sha = tree_hash(self.root/"frozen")
        self.baseline_sha = tree_hash(self.baseline)
        write(self.root/"frozen-manifest.json", {"frozen_sha256": self.frozen_sha, "baseline_sha256": self.baseline_sha})
        if self.cfg.get('producer') == 'ppt_agent':
            imported, _ = invoke('inspect', {'runtime': str(self.baseline), 'producer': 'ppt_agent'},
                                 self.root/'preflight/producer', min(30, self.remaining()))
            if imported.get('status') != 'imported' or not Path(imported['agent_module']).is_relative_to(self.baseline):
                raise ValueError('Frozen ppt_agent runtime could not be imported; no generation call was made')
        for split in self.tasks.values():
            for task in split:
                value, _ = invoke("validate", {"runtime": str(self.evaluator), "case": task["frozen_case"], "config": str(self.eval_config)},
                                  self.root/"preflight"/task["id"], min(30, self.remaining()), self.eval_env)
                if value["status"] != "validated":
                    raise ValueError(f"Evaluator rejected frozen case {task['id']}")
        self.event("snapshots_ready", generator_sha256=self.baseline_sha, evaluator_sha256=self.eval_sha)

    def verify_frozen(self) -> None:
        if tree_hash(self.root/"frozen") != self.frozen_sha or tree_hash(self.baseline) != self.baseline_sha:
            raise RuntimeError("Frozen protocol, inputs, evaluator or baseline changed")
        if hasattr(self, 'optimizer_sha') and tree_hash(ROOT/'ppt_optimizer') != self.optimizer_sha:
            raise RuntimeError('Optimizer adapter/controller code changed during the frozen experiment')

    def evaluate(self, candidate_id, split, candidate) -> Any:
        results = []
        for task in self.tasks[split]:
            for repeat in range(1, self.cfg["budget"]["repeats"]+1):
                if self.trials >= self.cfg["budget"]["max_trials"]:
                    raise BudgetExhausted("Trial budget exhausted")
                self.verify_frozen()
                verify_candidate(self.baseline, candidate, self.cfg["allowed_documents"])
                self.remaining()
                self.trials += 1
                directory = self.root/"trials"/candidate_id/split/f"{task['id']}-r{repeat}"
                directory.mkdir(parents=True)
                runtime = directory/"runtime"
                copy_tree(candidate, runtime)
                runtime_sha = tree_hash(runtime)
                job = {"runtime": str(runtime), "output": str(directory/"artifacts"), "query": task["case"]["query"],
                       "mode": task["mode"], "backend": self.state["backend"], **task["assets"],
                       "producer": self.cfg.get("producer", "legacy_workflow"), "task_id": task["id"],
                       "agent_runtime": self.cfg.get("generation", {}).get("runtime", {}),
                       "changed_pages": task["case"].get("constraints", {}).get("changed_pages"),
                       "editing": task["case"].get("editing")}
                trial = {"candidate": candidate_id, "split": split, "task_id": task["id"], "repeat_id": repeat,
                         "logical_sha256": task["logical_sha256"], "evaluator_sha256": self.eval_sha,
                         "evaluation_config_sha256": self.eval_config_sha, "generation_protocol_sha256": self.gen_protocol,
                         "candidate_sha256": tree_hash(candidate), "generation_status": "running", "generation_wall_s": 0,
                         "evaluation_status": "not_run", "evaluation_wall_s": 0, "quality_decision": None, "checks": {},
                         "integrity_ok": tree_hash(runtime) == runtime_sha, "directory": str(directory)}
                self.state["trials"].append(trial)
                write(directory/"trial.json", trial)
                self.save()
                self.event("generate", candidate=candidate_id, split=split, task=task["id"], repeat=repeat)
                generated, gen_s = invoke("generate", job, directory/"generation", min(self.cfg["budget"]["generation_timeout_s"], self.remaining()), self.generation_env)
                trial.update(generation_status=generated["status"], generation_wall_s=gen_s, generation=generated)
                if generated.get("usage"):
                    trial["generation_usage"] = generated["usage"]
                write(directory/"trial.json", trial)
                self.save()
                if generated["status"] in {"normal", "degraded"}:
                    case = {**task["case"], **task["assets"], "deck": generated["artifact"], "artifact_dir": str(directory/"artifacts"),
                            "repeat_id": repeat, "chain_id": "ppt_agent" if self.cfg.get("producer") == "ppt_agent" else "edit_agent" if task["mode"] == "edit" else "freeform",
                            "generator_model": public_generation(self.generation_env)}
                    for key in ("producer_result", "producer_workspace"):
                        if generated.get(key):
                            case[key] = generated[key]
                    trace = Path(generated.get("trace") or directory/"artifacts/trace.jsonl")
                    if trace.exists():
                        case["trace"] = str(trace)
                    write(directory/"case.json", case)
                    audited, eval_s = invoke("evaluate", {"runtime": str(self.evaluator), "case": str(directory/"case.json"),
                                                        "config": str(self.eval_config), "output": str(directory/"evaluation"), "render": self.cfg["render"]},
                                             directory/"auditor", min(self.cfg["budget"]["evaluation_timeout_s"], self.remaining()), self.eval_env)
                    trial["evaluation_wall_s"] = eval_s
                    if "summary" in audited:
                        trial.update(evaluation_status=audited["summary"]["evaluation_status"], quality_decision=audited["summary"]["decision"],
                                     checks={c["id"]: {"verdict": c["verdict"], "critical": c["critical"]} for c in audited["checks"]},
                                     audit_status=audited.get("audit_status", "error"),
                                     blocking_findings=audited.get("blocking_findings", []),
                                     report=str(directory/"evaluation/report.json"))
                        trial["integrity_ok"] &= audited.get("inputs_unchanged") is True
                    else:
                        trial["evaluation_status"] = "error"
                self.verify_frozen()
                trial["integrity_ok"] &= tree_hash(runtime) == runtime_sha
                write(directory/"trial.json", trial)
                results.append(trial)
                self.save()
        write(self.root/"candidates"/candidate_id/f"{split}-summary.json", summarize(results))
        return results

    def feedback(self, trials) -> Any:
        feedback = []
        for trial in trials:
            if trial["split"] != "development":
                raise ValueError("Only development feedback can reach proposer")
            record = {"task_id": trial["task_id"], "repeat_id": trial["repeat_id"], "generation_status": trial["generation_status"],
                      "evaluation_status": trial["evaluation_status"], "checks": [],
                      "generation_flags": trial.get("generation", {}).get("flags", [])}
            if trial.get("report"):
                report = read(Path(trial["report"]))
                record["query"] = report["case"]["query"]
                record["checks"] = [{"id": c["id"], "verdict": c["verdict"], "method": c["method"], "critical": c["critical"],
                                     "reason": c["reason"][:2000], "evidence": c.get("evidence", [])} for c in report["checks"] if c["verdict"] != "pass"]
                record.update(audit_status=report.get("audit_status"), quality_decision=report["summary"]["decision"],
                              findings=report.get("findings", [])[:20], director=report.get("director"),
                              producer=report.get("producer", {}))
            manifest = trial.get("generation", {}).get("producer_result")
            if manifest and Path(manifest).exists():
                value = read(Path(manifest))
                record["producer_run"] = {key: value.get(key) for key in ("status", "termination_reason", "error", "usage", "skill_reads")}
            feedback.append(record)
        return feedback

    def propose(self, iteration, parent, trials) -> Any:
        folder = self.root/"proposals"/f"iteration-{iteration}"
        if self.state["backend"] == "synthetic_demo":
            folder.mkdir(parents=True)
            value = {"hypothesis": "Synthetic fixture: retain the explicitly required section across task groups.",
                     "edits": [{"path": "guide/FOUNDATION.md", "old": "BASELINE_RULE", "new": "RETAIN_REQUIRED_SECTION"}]}
            write(folder/"proposal.json", {**value, "origin": "deterministic_synthetic_fixture", "model_called": False})
            return value
        docs = {name: (parent/name).read_text() for name in self.cfg["allowed_documents"]}
        spec = self.cfg["proposer"]
        env = {}
        if spec.get("api_key_env"):
            name = spec["api_key_env"]
            if not os.environ.get(name):
                raise ValueError("Missing proposer credential")
            env[name] = os.environ[name]
        self.state["proposer_calls"] += 1
        feedback = self.feedback(trials)
        history = [{"candidate": item["candidate"], "hypothesis": item.get("hypothesis"),
                    "development_decision": item.get("development", {}).get("decision")}
                   for item in self.state["iterations"][:-1]]
        feedback.append({"kind": "prior_development_attempts", "items": history})
        value, _ = invoke("propose", {"runtime": str(ROOT), "config": spec, "documents": docs, "feedback": feedback,
                                     "archive": str(folder/"archive"), "timeout_s": spec.get("timeout_s", 120)},
                          folder, min(spec.get("timeout_s", 120), self.remaining()), env)
        if value["status"] != "proposed":
            raise ValueError("Proposer service or response failed; see proposal process log")
        return value["proposal"]

    def run(self) -> Any:
        try:
            if not self.cfg["tasks"]["development"] or not self.cfg["tasks"]["validation"]:
                raise ValueError("Search needs independent nonempty development and validation splits")
            baseline_count = sum(len(items) for items in self.cfg["tasks"].values()) * self.cfg["budget"]["repeats"]
            if baseline_count > self.cfg["budget"]["max_trials"]:
                raise ValueError("Trial budget cannot cover the frozen baseline suite")
            self.prepare()
            self.state["status"] = "searching"
            champion = self.baseline
            development = self.evaluate("baseline", "development", champion)
            validation = self.evaluate("baseline", "validation", champion)
            if any(t["evaluation_status"] != "complete" or t.get("audit_status", "complete") != "complete" or
                   not t.get("integrity_ok") or t["generation_status"] not in {"normal", "degraded"} for t in development+validation):
                raise ValueError("Baseline execution/evaluation incomplete; resolve input, service or evidence gaps before optimizing Skill")
            for iteration in range(1, self.cfg["budget"]["iterations"]+1):
                self.remaining()
                cid = f"candidate-{iteration:03d}"
                entry = {"iteration": iteration, "candidate": cid, "parent": self.state["champion"], "accepted": False}
                self.state["iterations"].append(entry)
                try:
                    proposal = self.propose(iteration, champion, development)
                    entry["hypothesis"] = proposal.get("hypothesis")
                    candidate = self.root/"candidates"/cid/"runtime"
                    meta = make_candidate(champion, candidate, proposal, self.cfg["allowed_documents"], self.cfg["budget"], self.baseline)
                    entry["candidate_sha256"] = meta["candidate_sha256"]
                    tried = [x.get("candidate_sha256") for x in self.state["iterations"][:-1]] + [self.baseline_sha]
                    if meta["candidate_sha256"] in tried:
                        raise ValueError("Duplicate candidate; skipped repeated evaluations")
                    dev_new = self.evaluate(cid, "development", candidate)
                    entry["development"] = compare_trials(development, dev_new)
                    if entry["development"]["decision"] != "observed_improvement":
                        entry["reason"] = "development_gate_rejected"
                    else:
                        val_new = self.evaluate(cid, "validation", candidate)
                        entry["validation"] = compare_trials(validation, val_new)
                        accepted_validation = {'observed_improvement'}
                        if self.cfg.get('selection', {}).get('validation_gate') == 'non_regression':
                            accepted_validation.add('no_observed_change')
                        if entry["validation"]["decision"] in accepted_validation:
                            champion, development, validation = candidate, dev_new, val_new
                            self.state["champion"] = cid
                            entry.update(accepted=True, reason="development_improved_validation_gate_passed",
                                         validation_gate=self.cfg.get('selection', {}).get('validation_gate', 'improvement'))
                        else:
                            entry["reason"] = "validation_gate_rejected"
                except BudgetExhausted:
                    raise
                except ValueError as exc:
                    entry["reason"] = "proposal_or_candidate_error"
                    entry["error"] = str(exc)
                self.event("candidate_decision", candidate=cid, accepted=entry["accepted"], reason=entry.get("reason"))
                self.save()
            self.state["status"] = "search_complete"
        except BudgetExhausted as exc:
            self.state.update(status="budget_exhausted", reason=str(exc))
        except Exception as exc:
            self.state.update(status="error", error=f"{type(exc).__name__}: {exc}")
        self.settle_pending()
        self.save()
        self.report()
        return self.state

    def report(self) -> None:
        lines = ["PPT Skill 离线优化运行", "", f"状态：{self.state['status']}", f"后端：{self.state['backend']}",
                 f"当前版本：{self.state['champion']}", f"生成尝试：{self.trials}；提议子进程尝试：{self.state['proposer_calls']}",
                 "", "验证集仅用于固定门槛；最终测试通过独立命令运行，结果保存在 holdout/。候选未自动应用到生产。", "",
                 "| 候选 | 接受 | 原因 |", "|---|---|---|"]
        for item in self.state["iterations"]:
            lines.append(f"| {item['candidate']} | {item['accepted']} | {item.get('reason', 'interrupted')} |")
        lines += ["", "合成 demo 只验证控制流程；同题检查项提升不是统计显著性或真实泛化证明。", ""]
        if self.state.get("error"):
            lines += [self.state["error"], ""]
        (self.root/"report.md").write_text("\n".join(lines))


def checked_run(path) -> Any:
    root = inside(path, ROOT/"artifacts")
    state = read(root/"state.json")
    protocol = read(root/"frozen/protocol.json")
    manifest = read(root/"frozen-manifest.json")
    baseline = root/"candidates/baseline/runtime"
    if tree_hash(root/"frozen") != manifest["frozen_sha256"] or tree_hash(baseline) != manifest["baseline_sha256"]:
        raise ValueError("Frozen run inputs changed")
    cid = state["champion"]
    if cid != "baseline" and not any(x["candidate"] == cid and x.get("accepted") for x in state["iterations"]):
        raise ValueError("Champion is not an accepted candidate")
    candidate = root/"candidates"/cid/"runtime"
    expected_sha = manifest["baseline_sha256"] if cid == "baseline" else next(x["candidate_sha256"] for x in state["iterations"] if x["candidate"] == cid)
    if tree_hash(candidate) != expected_sha:
        raise ValueError("Selected candidate changed since evaluation")
    verify_candidate(baseline, candidate, protocol["config"]["allowed_documents"])
    return root, state, protocol, baseline, candidate


def finalize(path) -> Any:
    root, state, protocol, baseline, candidate = checked_run(path)
    if (root/"finalized.json").exists():
        raise ValueError("Selection is already finalized")
    if state["status"] not in {"search_complete", "budget_exhausted"}:
        raise ValueError("Search must finish before finalization")
    write(root/"finalized.json", {"candidate": state["champion"], "candidate_sha256": tree_hash(candidate),
                                 "frozen_sha256": tree_hash(root/"frozen"), "selection_state_sha256": digest(root/"state.json"),
                                 "backend": state["backend"], "test_run": False})
    return root/"finalized.json"


def export(path, output=None) -> Any:
    root, state, protocol, baseline, candidate = checked_run(path)
    locked = read(root/"finalized.json")
    if locked["candidate_sha256"] != tree_hash(candidate) or locked["selection_state_sha256"] != digest(root/"state.json"):
        raise ValueError("Finalized selection changed")
    target = inside(output or ROOT/"exports"/identifier(state["champion"]), ROOT/"exports")
    changes = export_candidate(baseline, candidate, target, protocol["config"]["allowed_documents"])
    write(target/"selection.json", {"run": str(root), "backend": state["backend"], "candidate": state["champion"],
                                    "test_result": str(root/"holdout/report.json") if (root/"holdout/report.json").exists() else None,
                                    "changed_document_count": len(changes), "production_applied": False})
    return target


def run_holdout(path, suite_path) -> Any:
    from .config import load_task
    root, state, protocol, baseline, candidate = checked_run(path)
    locked = read(root/"finalized.json")
    if locked["candidate_sha256"] != tree_hash(candidate) or locked["selection_state_sha256"] != digest(root/"state.json"):
        raise ValueError("Selection changed after finalization")
    if (root/"holdout").exists():
        raise ValueError("Holdout has already been consumed/attempted for this run")
    suite = read(suite_path)
    if not isinstance(suite.get("tasks"), list) or not suite["tasks"]:
        raise ValueError("Holdout suite needs nonempty tasks")
    tasks = [load_task(item, suite_path.resolve().parent, "test") for item in suite["tasks"]]
    groups = {t["group_id"] for items in protocol["config"]["tasks"].values() for t in items}
    ids = {t["id"] for items in protocol["config"]["tasks"].values() for t in items}
    hashes = {h for items in protocol["config"]["tasks"].values() for t in items for h in t["asset_hashes"].values()}
    seen = set()
    for task in tasks:
        if task["group_id"] in groups or task["id"] in ids or task["id"] in seen or hashes & set(task["asset_hashes"].values()):
            raise ValueError("Holdout overlaps search tasks/groups/source assets")
        seen.add(task["id"])
    h = Search.__new__(Search)
    h.cfg = copy.deepcopy(protocol["config"])
    h.root = root/"holdout"
    h.root.mkdir(exist_ok=False)
    h.start, h.trials = time.monotonic(), 0
    h.state = {"status": "testing", "backend": state["backend"], "candidate": locked["candidate"], "trials": [], "test_consumed": True}
    write(h.root/"consumed.json", {"candidate_sha256": locked["candidate_sha256"], "suite_sha256": digest(suite_path),
                                  "note": "This test attempt is consumed even if a service fails. It cannot select a new champion."})
    try:
        h.baseline = baseline
        if h.cfg.get('producer') == 'ppt_agent':
            h.optimizer_sha = protocol['optimizer_source_sha256']
            if tree_hash(ROOT/'ppt_optimizer') != h.optimizer_sha:
                raise ValueError('Optimizer adapter differs from the frozen search; holdout cannot run a different adapter')
        h.evaluator = h.root/"frozen/evaluator"
        copy_tree(root/"frozen/evaluator", h.evaluator)
        h.eval_sha = tree_hash(h.evaluator)
        h.eval_config = h.root/"frozen/evaluation-config.json"
        write(h.eval_config, h.cfg["evaluation_config_data"])
        h.eval_config_sha = digest(h.eval_config)
        h.eval_env = evaluation_env(h.cfg["evaluation_config_data"])
        h.generation_env = dict(protocol["resolved_generation_environment"])
        if protocol.get('execution_environment') and execution_environment() != protocol['execution_environment']:
            raise ValueError('Execution environment differs from the frozen search; cannot compare holdout runs')
        for key, target in (("api_key_env", "LLM_API_KEY"), ("vlm_api_key_env", "VLM_API_KEY")):
            name = h.cfg.get("generation", {}).get(key)
            if name:
                if not os.environ.get(name):
                    raise ValueError("Missing generation credential for holdout")
                h.generation_env[target] = os.environ[name]
        h.gen_protocol = protocol["generation_protocol_sha256"]
        h.tasks = {"test": freeze_tasks(tasks, h.root/"frozen/tasks/test")}
        h.frozen_sha, h.baseline_sha = tree_hash(h.root/"frozen"), tree_hash(baseline)
        for task in h.tasks["test"]:
            res, _ = invoke("validate", {"runtime": str(h.evaluator), "case": task["frozen_case"], "config": str(h.eval_config)},
                            h.root/"preflight"/task["id"], min(30, h.remaining()), h.eval_env)
            if res["status"] != "validated":
                raise ValueError("Invalid frozen test case")
        baseline_trials = h.evaluate('baseline', 'test', baseline) if h.cfg.get('selection', {}).get('paired_holdout') else None
        trials = h.evaluate("selected", "test", candidate)
        if tree_hash(candidate) != locked["candidate_sha256"]:
            raise ValueError("Candidate changed during holdout")
        h.state.update(status="test_complete", summary=summarize(trials))
        if baseline_trials is not None:
            h.state.update(baseline_summary=summarize(baseline_trials), paired_comparison=compare_trials(baseline_trials, trials),
                           comparison_scope='Frozen baseline versus selected on the same unseen tasks; no reselection')
    except Exception as exc:
        h.state.update(status="error", error=f"{type(exc).__name__}: {exc}")
    h.settle_pending()
    h.save()
    write(h.root/"report.json", h.state)
    (h.root/"report.md").write_text("冻结版本的最终测试\n\n```json\n"+json.dumps({k:v for k,v in h.state.items() if k!="trials"},ensure_ascii=False,indent=2)+"\n```\n\n测试只测选定版本，不进行新的优化或选版。\n")
    return h.root/"report.json"
