import json
from pathlib import Path
import time

import pytest

from ppt_optimizer.common import ROOT, identifier, snapshot_runtime, tree_hash
from ppt_optimizer.config import load_config
from ppt_optimizer.runner import BudgetExhausted, Search, invoke


def test_validation_feedback_is_never_passed_to_proposer():
    search = Search.__new__(Search)
    with pytest.raises(ValueError, match="Only development"):
        search.feedback([{"split": "validation", "task_id": "private"}])


def test_development_feedback_includes_open_findings_and_audit_status(tmp_path):
    report = tmp_path/'report.json'
    report.write_text(json.dumps({'case': {'query': 'Development task'}, 'checks': [],
        'findings': [{'id': 'F001', 'severity': 'P0', 'support': 'model_judgment', 'reason': 'Needs verification'}],
        'summary': {'decision': 'needs_review'}, 'audit_status': 'error',
        'director': {'status': 'error', 'reason': 'Synthetic outage'}}))
    search = Search.__new__(Search)
    value = search.feedback([{'split': 'development', 'task_id': 'd', 'repeat_id': 1,
        'generation_status': 'normal', 'evaluation_status': 'complete', 'report': str(report)}])[0]
    assert value['checks'] == [] and value['findings'][0]['id'] == 'F001'
    assert value['audit_status'] == 'error' and value['quality_decision'] == 'needs_review'


def test_generation_timeout_terminates_worker_process_group(tmp_path):
    runtime = tmp_path/"runtime"
    (runtime/"agent").mkdir(parents=True)
    (runtime/"agent/__init__.py").write_text("")
    marker = tmp_path/"orphan-marker"
    # A generated subprocess would create the marker later if the process group survived.
    code = "import time\nfrom pathlib import Path\ntime.sleep(1.0)\nPath("+repr(str(marker))+").write_text('orphan')"
    (runtime/"agent/freeform.py").write_text(
        "import subprocess,sys,time\n"
        "def run_freeform(*args, **kwargs):\n"
        f"    subprocess.Popen([sys.executable, '-c', {code!r}])\n"
        "    time.sleep(30)\n")
    value, wall = invoke("generate", {"runtime": str(runtime), "output": str(tmp_path/"out"), "query": "q", "mode": "create"},
                         tmp_path/"process", .3)
    assert value["status"] == "error" and wall < 5
    time.sleep(1.1)
    assert not marker.exists()
    assert json.loads((tmp_path/"process/process.json").read_text())["timed_out"]


def test_budget_interrupt_after_generation_preserves_attempt_in_ledger(monkeypatch):
    # Use a minimal in-project run; no producer or model call is needed for this interruption.
    root = ROOT/"artifacts"/identifier("budget-test")
    runtime = root/"candidates/baseline/runtime"
    for name in ("agent", "tools", "guide", "skill"):
        (runtime/name).mkdir(parents=True)
    (runtime/"guide/FOUNDATION.md").write_text("rule")
    search = Search.__new__(Search)
    search.root, search.baseline = root, runtime
    search.start, search.trials = time.monotonic(), 0
    search.cfg = {"allowed_documents": ["guide/FOUNDATION.md"], "render": True, "budget": {
        "repeats": 1, "max_trials": 2, "generation_timeout_s": 10, "evaluation_timeout_s": 10, "wall_s": 100}}
    search.state = {"backend": "synthetic_demo", "trials": []}
    search.tasks = {"development": [{"id": "interrupted", "case": {"query": "q"}, "logical_sha256": "logical", "mode": "create", "assets": {}}]}
    search.eval_sha, search.eval_config_sha, search.gen_protocol = "e", "c", "g"
    search.eval_config, search.evaluator = root/"config.json", root/"eval"
    search.generation_env, search.eval_env = {}, {}
    monkeypatch.setattr(search, "verify_frozen", lambda: None)
    monkeypatch.setattr(search, "event", lambda *args, **kw: None)
    calls = 0

    def remaining():
        nonlocal calls
        calls += 1
        if calls >= 3:
            raise BudgetExhausted("interrupted after generation")
        return 10

    def generated(*args, **kwargs):
        return {"status": "normal", "artifact": str(root/"synthetic.pptx")}, .1

    monkeypatch.setattr(search, "remaining", remaining)
    monkeypatch.setattr("ppt_optimizer.runner.invoke", generated)
    with pytest.raises(BudgetExhausted):
        search.evaluate("baseline", "development", runtime)
    search.settle_pending()
    search.save()
    state = json.loads((root/"state.json").read_text())
    assert state["trial_count"] == 1 and len(state["trials"]) == 1
    assert state["trials"][0]["generation_status"] == "normal"
    assert state["trials"][0]["evaluation_status"] == "not_run"
