"""Conservative task-paired selection; no statistics or human-equivalence claims."""
from __future__ import annotations

from typing import Any


def compare_trials(baseline: list, candidate: list) -> dict[str, Any]:
    a = {(t["task_id"], t["repeat_id"]): t for t in baseline}
    b = {(t["task_id"], t["repeat_id"]): t for t in candidate}
    reasons, improvements, regressions = [], [], []
    if not a or set(a) != set(b):
        reasons.append("Missing or different task/repeat coverage")
    for key in sorted(a.keys() & b.keys()):
        left, right = a[key], b[key]
        for field in ("logical_sha256", "evaluator_sha256", "evaluation_config_sha256", "generation_protocol_sha256"):
            if not left.get(field) or left.get(field) != right.get(field):
                reasons.append(f"{key}: incomparable {field}")
        for item in (left, right):
            if not item.get("integrity_ok"):
                reasons.append(f"{key}: input/runtime integrity failure")
            if item.get("evaluation_status") != "complete":
                reasons.append(f"{key}: incomplete evaluation")
            if item.get("audit_status", "complete") != "complete":
                reasons.append(f"{key}: audit execution failed or incomplete")
        if right.get("quality_decision") == "needs_review" or right.get("blocking_findings"):
            reasons.append(f"{key}: candidate has unresolved blocking findings")
        if right.get("generation_status") != "normal" or left.get("generation_status") not in {"normal", "degraded"}:
            reasons.append(f"{key}: candidate is non-normal or baseline execution failed")
        ca, cb = left.get("checks", {}), right.get("checks", {})
        if not ca or set(ca) != set(cb):
            reasons.append(f"{key}: check set differs or is empty")
        for cid in ca.keys() & cb.keys():
            if ca[cid]["critical"] != cb[cid]["critical"]:
                reasons.append(f"{key}: criticality changed")
            lv, rv = ca[cid]["verdict"], cb[cid]["verdict"]
            if lv not in {"pass", "fail", "not_applicable"} or rv not in {"pass", "fail", "not_applicable"}:
                reasons.append(f"{key}: unknown/error check {cid}")
            if (lv == "not_applicable") != (rv == "not_applicable"):
                reasons.append(f"{key}: applicability changed")
            if lv == "fail" and rv == "pass":
                improvements.append([*key, cid])
            if lv == "pass" and rv == "fail":
                regressions.append([*key, cid])
            if cb[cid]["critical"] and rv == "fail":
                reasons.append(f"{key}: candidate critical failure {cid}")
        if left.get("generation_status") == "degraded" and right.get("generation_status") == "normal":
            improvements.append([*key, "optimizer.generation_normal"])
    decision = "inconclusive" if reasons else "observed_regression" if regressions else "observed_improvement" if improvements else "no_observed_change"
    return {"decision": decision, "improvements": improvements, "regressions": regressions, "limitations": reasons,
            "note": "Paired frozen checks only; this is not statistical significance or a generalization claim."}


def summarize(trials: list) -> dict[str, Any]:
    n = len(trials)
    success = sum(t.get("generation_status") == "normal" and t.get("evaluation_status") == "complete" and
                  t.get('audit_status', 'complete') == 'complete' and not t.get('blocking_findings') and
                  t.get("quality_decision") == "eligible" and t.get("integrity_ok") for t in trials)
    usages = [t.get("generation_usage") for t in trials]
    known = [u for u in usages if u and isinstance(u.get("known_total_tokens"), int)]
    complete = len(known) == n and n > 0 and all(u.get("completeness") == "complete" for u in known)
    known_tokens = sum(u["known_total_tokens"] for u in known)
    return {"attempts": n, "task_successes": success, "attempt_success_rate": success/n if n else None,
            "normal_generation": sum(t.get("generation_status") == "normal" for t in trials),
            "complete_evaluations": sum(t.get("evaluation_status") == "complete" for t in trials),
            "generation_wall_s": sum(t.get("generation_wall_s", 0) for t in trials),
            "evaluation_wall_s": sum(t.get("evaluation_wall_s", 0) for t in trials),
            "generation_tokens": known_tokens if complete else None,
            "generation_known_tokens": known_tokens if known else None,
            "generation_usage_trials": len(known), "generation_usage_complete": complete,
            "note": "Failures, degraded outputs and unknown evaluations remain in denominator; partial usage is not a complete bill."}
