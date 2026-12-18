from pathlib import Path
from typing import Any

import pytest
from ppt_optimizer.candidates import make_candidate, verify_candidate
from ppt_optimizer.common import files, write
from ppt_optimizer.config import document_path, load_config


@pytest.fixture
def runtime(tmp_path) -> Any:
    root = tmp_path/"runtime"
    for name in ("agent", "tools", "guide", "skill"):
        (root/name).mkdir(parents=True)
    (root/"agent/loop.py").write_text("# frozen executable\n")
    (root/"guide/FOUNDATION.md").write_text("Keep facts from source.\n")
    return root


@pytest.mark.parametrize("path", ["../guide/a.md", "/tmp/a.md", "agent/loop.py", "guide/a.py", "guide\\a.md", "skill/other/a.md"])
def test_candidate_cannot_escape_allowed_document_tree(path) -> None:
    with pytest.raises(ValueError):
        document_path(path)


def test_document_patch_preserves_parent_and_executables(runtime, tmp_path) -> None:
    before = files(runtime)
    budget = {"max_edit_chars": 2000, "max_document_chars": 2000, "max_growth_chars": 2000}
    proposal = {"hypothesis": "Preserve entity/value binding", "edits": [
        {"path": "guide/FOUNDATION.md", "old": "Keep facts from source.", "new": "Keep entity, unit and value bound to their source."}]}
    candidate = tmp_path/"candidate/runtime"
    make_candidate(runtime, candidate, proposal, ["guide/FOUNDATION.md"], budget, runtime)
    assert files(runtime) == before
    assert (candidate/"agent/loop.py").read_bytes() == (runtime/"agent/loop.py").read_bytes()
    (candidate/"agent/loop.py").write_text("# forbidden change")
    with pytest.raises(ValueError, match="outside"):
        verify_candidate(runtime, candidate, ["guide/FOUNDATION.md"])


def test_ambiguous_edit_rejected_before_candidate_created(runtime, tmp_path) -> None:
    (runtime/"guide/FOUNDATION.md").write_text("same same")
    with pytest.raises(ValueError, match="exactly once"):
        make_candidate(runtime, tmp_path/"candidate", {"hypothesis": "h", "edits": [
            {"path": "guide/FOUNDATION.md", "old": "same", "new": "other"}]},
            ["guide/FOUNDATION.md"], {"max_edit_chars": 100, "max_document_chars": 100, "max_growth_chars": 100}, runtime)
    assert not (tmp_path/"candidate").exists()


def test_source_symlink_is_rejected(runtime, tmp_path) -> None:
    (runtime/"guide/external.md").symlink_to(tmp_path/"elsewhere")
    with pytest.raises(ValueError, match="Symlinks"):
        files(runtime)


def config_fixture(tmp_path, runtime) -> Any:
    evaluator = tmp_path/"evaluator"
    evaluator.mkdir()
    cfg = {"schema_version": 1, "backend": "synthetic_demo", "generator_root": str(runtime), "evaluator_root": str(evaluator),
           "allowed_documents": ["guide/FOUNDATION.md"], "development": [], "validation": []}
    for split in ("development", "validation"):
        case = tmp_path/f"{split}.json"
        write(case, {"schema_version": 1, "id": split, "query": "q", "scenario": "s", "split": split,
                     "criteria": [{"id": "c", "method": "contains", "dimension": "task_coverage", "description": "d", "expected": ["x"]}]})
        cfg[split] = [{"case": str(case), "group_id": "family-"+split}]
    path = tmp_path/"config.json"
    write(path, cfg)
    return path, cfg


def test_cross_split_family_and_material_leakage_rejected(tmp_path, runtime) -> None:
    path, cfg = config_fixture(tmp_path, runtime)
    cfg["validation"][0]["group_id"] = cfg["development"][0]["group_id"]
    write(path, cfg)
    with pytest.raises(ValueError, match="group overlaps"):
        load_config(path, demo=True)
    cfg["validation"][0]["group_id"] = "different"
    source = tmp_path/"material.txt"
    source.write_text("same source material")
    for split in ("development", "validation"):
        case_path = Path(cfg[split][0]["case"])
        import json
        case = json.loads(case_path.read_text())
        case["source"] = str(source)
        write(case_path, case)
    write(path, cfg)
    with pytest.raises(ValueError, match="content overlaps"):
        load_config(path, demo=True)


def test_search_config_cannot_include_test_suite(tmp_path, runtime) -> None:
    path, cfg = config_fixture(tmp_path, runtime)
    cfg["test"] = []
    write(path, cfg)
    with pytest.raises(ValueError, match="separate test"):
        load_config(path, demo=True)
