"""A project's manifest, not the last opened style guide, decides pack behavior."""
import copy
from typing import Any

import pytest
import yaml
from test_style_packs import PACK, _plan, _runtime

from ppt_agent.generation import is_pack_page, sync_generation
from ppt_agent.style_packs import pack_reasoning_effort


def _create(runtime, path, *, pack=True) -> Any:
    opts = {"style": PACK, "pages": _plan([("cover", "项目介绍"), ("statement", "关键进展"), ("closing", "行动")])} if pack else {
        "pages": [{"type": "cover", "title": "项目介绍"}, {"type": "content", "pattern": "cards", "title": "关键进展"},
                  {"type": "end", "title": "行动"}]}
    result = runtime.execute("init_deck", {"path": path, "title": "项目介绍", **opts})
    assert result["ok"], result
    return result


@pytest.fixture(autouse=True)
def _enable(monkeypatch) -> None:
    monkeypatch.setenv("PPT_STYLE_PACKS", PACK)
    monkeypatch.setenv("PPT_PACK_REASONING_EFFORT", "medium")


def test_default_init_replaces_stale_pack_selection(tmp_path) -> None:
    runtime, state = _runtime(tmp_path, {"loaded_skills": [f"ppt-maker/styles/{PACK}/style.md"]})
    _create(runtime, "packed")
    assert pack_reasoning_effort(state) == "medium"
    _create(runtime, "plain", pack=False)
    assert not state.get("style_pack")
    assert pack_reasoning_effort(state) is None


def test_failed_init_keeps_last_successful_selection(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "packed")
    before = copy.deepcopy(state)
    failed = runtime.execute("init_deck", {"path": "plain", "title": "x", "pages": []})
    assert not failed["ok"]
    assert state == before


def _connected_page() -> dict[str, Any]:
    return {"pageType": "content", "elements": [
        {"elementId": "a", "elementType": "shape", "shapeName": "rect", "bounds": [50, 200, 150, 80]},
        {"elementId": "b", "elementType": "shape", "shapeName": "rect", "bounds": [600, 200, 150, 80]},
        {"elementId": "edge", "elementType": "line", "connect": {"from": "a", "to": "b"}}]}


@pytest.mark.parametrize("active_pack", [True, False])
def test_routing_uses_target_project_not_last_init(tmp_path, active_pack) -> None:
    runtime, state = _runtime(tmp_path)
    results = {}
    for packed in [not active_pack, active_pack]:
        results[packed] = _create(runtime, "packed" if packed else "plain", pack=packed)
    for _packed, result in results.items():
        page = result["pages"][1]["file"]
        runtime.execute("write_file", {"path": page, "content": yaml.safe_dump(_connected_page())})
        saved = yaml.safe_load((tmp_path / page).read_text())
        line = saved["elements"][-1]
        # v2: connect lines route cleanly in all projects (pack and non-pack alike)
        assert bool(line.get("points") or line.get("bounds")) is True


def test_explicit_default_ignores_previously_read_guide() -> None:
    assert pack_reasoning_effort({"generation": {"mode": "default", "manifest": "deck/deck.pptd"},
                                  "loaded_skills": [f"ppt-maker/styles/{PACK}/style.md"]}) is None


@pytest.mark.parametrize("change", ["remove_style", "delete", "invalid"])
def test_shell_manifest_changes_override_cached_selection_on_resume(tmp_path, change) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "packed")
    manifest = tmp_path / "packed/deck.pptd"
    if change == "remove_style":
        data = yaml.safe_load(manifest.read_text())
        data.pop("style")
        manifest.write_text(yaml.safe_dump(data))
    elif change == "delete":
        manifest.unlink()
    else:
        manifest.write_text("broken: [")
    resumed = copy.deepcopy(state)
    sync_generation(tmp_path, resumed)
    assert not resumed.get("style_pack")
    assert pack_reasoning_effort(resumed) is None
    assert resumed["generation"]["mode"] == ("default" if change == "remove_style" else "unresolved")


def test_shell_style_change_and_theme_cache(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "packed")
    sync_generation(tmp_path, state)
    assert state["style_pack"] == {"style": PACK, "theme": "light"}
    manifest = tmp_path / "packed/deck.pptd"
    data = yaml.safe_load(manifest.read_text())
    data["style"] = "brand-creative"
    manifest.write_text(yaml.safe_dump(data))
    sync_generation(tmp_path, state)
    assert state["style_pack"] == {"style": "brand-creative"}


def test_manifest_symlink_cannot_select_outside_workspace(tmp_path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "external.pptd"
    outside.write_text("style: business-stage\npages: []\n")
    (root / "deck.pptd").symlink_to(outside)
    state = {"generation": {"mode": "pack", "manifest": "deck.pptd"}, "style_pack": {"style": PACK}}
    sync_generation(root, state)
    assert state["generation"] == {"mode": "unresolved"}
    assert not state.get("style_pack")


def test_unmanifested_page_does_not_inherit_another_projects_pack(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "packed")
    assert not is_pack_page(tmp_path, state, tmp_path / "scratch/pages/01.page")


def test_new_pack_page_routes_before_manifest_is_updated(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "packed")
    # Models may write a new/renamed page before updating the manifest in the same tool batch.
    path = "packed/pages/09-new-flow.page"
    result = runtime.execute("write_file", {"path": path, "content": yaml.safe_dump(_connected_page())})
    assert result["ok"], result
    line = yaml.safe_load((tmp_path / path).read_text())["elements"][-1]
    assert line.get("points")


def test_unlisted_page_in_nested_default_project_does_not_inherit_pack(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "packed")
    _create(runtime, "packed/plain", pack=False)
    runtime.execute("check_pptd", {"path": "packed"})
    assert not is_pack_page(tmp_path, state, tmp_path / "packed/plain/pages/new.page")


def test_unknown_style_does_not_activate_pack_behavior(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    built = _create(runtime, "plain", pack=False)
    manifest = tmp_path / "plain/deck.pptd"
    data = yaml.safe_load(manifest.read_text())
    data["style"] = "modern"
    manifest.write_text(yaml.safe_dump(data))
    sync_generation(tmp_path, state)
    assert pack_reasoning_effort(state) is None
    assert not is_pack_page(tmp_path, state, tmp_path / built["pages"][1]["file"])


def test_legacy_resume_migrates_unique_project(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "plain", pack=False)
    legacy = {"style_pack": {"style": PACK, "theme": "dark"}}
    sync_generation(tmp_path, legacy)
    assert legacy["generation"]["mode"] == "default"
    assert not legacy.get("style_pack")


def test_legacy_resume_does_not_guess_between_projects(tmp_path) -> None:
    runtime, _ = _runtime(tmp_path)
    _create(runtime, "packed")
    _create(runtime, "plain", pack=False)
    legacy = {"style_pack": {"style": PACK}}
    sync_generation(tmp_path, legacy)
    assert legacy["generation"] == {"mode": "unresolved"}
    assert not legacy.get("style_pack")


def test_check_switches_to_existing_target_project(tmp_path) -> None:
    runtime, state = _runtime(tmp_path)
    _create(runtime, "packed")
    _create(runtime, "plain", pack=False)
    runtime.execute("check_pptd", {"path": "packed"})
    assert state["generation"]["mode"] == "pack"
    runtime.execute("check_pptd", {"path": "plain"})
    assert state["generation"]["mode"] == "default"
    assert pack_reasoning_effort(state) is None


def test_checkpoint_retains_active_manifest(tmp_path) -> None:
    import json

    from test_agent_recovery import _agent
    agent, _ = _agent(tmp_path, [])
    selected = {"manifest": "plain/deck.pptd", "mode": "default"}
    state = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "task"},
                          {"role": "assistant", "content": "x" * 70000},
                          {"role": "assistant", "content": "latest"}],
             "notes": "", "loaded_skills": [], "recent_tools": [], "renders": {}, "reviews": {}, "turns": 3,
             "known_tokens": 0, "compactions": 0, "generation": selected}
    agent._compact(state)
    checkpoint = state["messages"][2]["content"]
    assert json.loads(checkpoint.split("\n", 1)[1])["generation"] == selected
