"""Old exports must be rejected when shared project inputs change, including restyles."""
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime"))

from test_edit_routes import _deck, _runtime

from ppt_agent.pptd_backend.convert import convert_pptx
from ppt_agent.pptd_backend.pptd import load_project
from ppt_agent.presentation import digest


def _mapped_project(tmp_path) -> Any:
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=4))
    runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "shrink",
                                      "target_pages": 2, "reason": "4→2"})
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    assembled = runtime.execute("assemble_pages", {"source": "deck", "output": "d2",
        "plan": [{"base": 1, "absorb": [2]}, {"base": 3, "absorb": [4]}]})
    assert assembled["ok"]
    project = load_project(tmp_path / "d2")
    # Bind the source PPTX as a known export without rendering; content is irrelevant to staleness.
    pptx = tmp_path / "src.pptx"
    state["export_revisions"] = {digest(pptx): {
        "project": str(project.root), "revision": runtime._project_revision(project.root),
        "shared_revision": runtime._project_revision(project.root, include_pages=False),
        "pages": {str(p): digest(p) for _, p, _ in project.pages},
    }}
    return runtime, state, project, pptx


@pytest.mark.parametrize("shared_change", ["manifest", "media"])
@pytest.mark.parametrize("page_also_changed", [False, True])
def test_shared_changes_block_every_focused_check(tmp_path, shared_change, page_also_changed) -> None:
    runtime, _, project, pptx = _mapped_project(tmp_path)
    assert runtime._stale_pages(pptx) == []
    if page_also_changed:
        page = project.pages[1][1]
        page.write_text(page.read_text(encoding="utf-8") + "\n# page 2 edited\n", encoding="utf-8")
    if shared_change == "manifest":
        manifest = project.root / "deck.pptd"
        manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# theme changed\n", encoding="utf-8")
    else:
        (project.root / "media").mkdir(exist_ok=True)
        (project.root / "media" / "updated.png").write_bytes(b"updated shared media")
    assert runtime._stale_pages(pptx) == ["deck"]
    assert runtime._stale_answer(pptx, source_page=1)["pages_edited_after_export"] == ["deck"]


def test_page_only_change_keeps_unrelated_focused_check_valid(tmp_path) -> None:
    runtime, _, project, pptx = _mapped_project(tmp_path)
    page = project.pages[1][1]
    page.write_text(page.read_text(encoding="utf-8") + "\n# page 2 edited\n", encoding="utf-8")
    assert runtime._stale_pages(pptx) == [2]
    assert runtime._stale_answer(pptx, source_page=1) is None
    assert runtime._stale_answer(pptx, source_page=3)["pages_edited_after_export"] == [2]


def _bind_current_export(runtime, state, project, pptx) -> None:
    state["export_revisions"][digest(pptx)] = {
        "project": str(project.root), "revision": runtime._project_revision(project.root),
        "shared_revision": runtime._project_revision(project.root, include_pages=False),
        "pages": {str(p): digest(p) for _, p, _ in load_project(project.root).pages},
    }


def _add_asset_reference(project, source, location) -> None:
    if location == "manifest":
        file = project.root / "deck.pptd"
    else:
        file = project.pages[0][1]
    document = yaml.safe_load(file.read_text(encoding="utf-8"))
    if location in ("manifest", "background"):
        document["background"] = {"type": "image", "src": source}
    else:
        document["elements"].append({"elementType": "image", "elementId": "custom-photo",
                                     "bounds": [100, 100, 100, 100], "src": source})
    file.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")


@pytest.mark.parametrize("location", ["background", "image", "manifest"])
@pytest.mark.parametrize("change", ["replace", "delete"])
def test_referenced_assets_outside_media_are_shared_revisions(tmp_path, location, change) -> None:
    runtime, state, project, pptx = _mapped_project(tmp_path)
    asset = project.root / "media-blue" / "background.png"
    asset.parent.mkdir()
    asset.write_bytes(b"original asset")
    _add_asset_reference(project, "media-blue/background.png", location)
    _bind_current_export(runtime, state, project, pptx)
    assert runtime._stale_pages(pptx) == []
    if change == "replace":
        asset.write_bytes(b"recolored asset")
    else:
        asset.unlink()
    assert runtime._stale_pages(pptx) == ["deck"]
    # Source page 3 maps to output 2; a resource used on output 1 still invalidates the export.
    assert runtime._stale_answer(pptx, source_page=3)["pages_edited_after_export"] == ["deck"]


def test_asset_presence_is_hashed_even_when_reference_was_missing(tmp_path) -> None:
    runtime, state, project, pptx = _mapped_project(tmp_path)
    _add_asset_reference(project, "assets/missing.png", "background")
    _bind_current_export(runtime, state, project, pptx)
    asset = project.root / "assets" / "missing.png"
    asset.parent.mkdir()
    asset.write_bytes(b"created after export")
    assert runtime._stale_pages(pptx) == ["deck"]


def test_page_wording_changes_do_not_hash_unrelated_project_outputs(tmp_path) -> None:
    runtime, state, project, pptx = _mapped_project(tmp_path)
    asset = project.root / "media-blue" / "background.png"
    asset.parent.mkdir()
    asset.write_bytes(b"original asset")
    _add_asset_reference(project, "media-blue/background.png", "background")
    _bind_current_export(runtime, state, project, pptx)
    page = project.pages[1][1]
    document = yaml.safe_load(page.read_text(encoding="utf-8"))
    element = next(e for e in document["elements"] if isinstance(e.get("content"), dict))
    element["content"]["text"] = "只修改输出第二页的文字"
    page.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")
    (project.root / "renders").mkdir()
    (project.root / "renders" / "overview.png").write_bytes(b"render output changes")
    (project.root / "reports").mkdir()
    (project.root / "reports" / "check.json").write_text("{}", encoding="utf-8")
    assert runtime._stale_pages(pptx) == [2]
    assert runtime._stale_answer(pptx, source_page=1) is None
    assert runtime._stale_answer(pptx, source_page=3)["pages_edited_after_export"] == [2]


@pytest.mark.parametrize("source_kind", ["relative_escape", "absolute_escape", "symlink_escape", "https", "data"])
def test_external_resource_references_are_stable_and_never_read(tmp_path, monkeypatch, source_kind) -> None:
    runtime, _, project, _ = _mapped_project(tmp_path)
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"private bytes")
    if source_kind == "relative_escape":
        source = "../outside.png"
    elif source_kind == "absolute_escape":
        source = str(outside)
    elif source_kind == "symlink_escape":
        (project.root / "escaping.png").symlink_to(outside)
        source = "escaping.png"
    else:
        source = "https://example.invalid/background.png" if source_kind == "https" else "data:image/png;base64,AAAA"
    _add_asset_reference(project, source, "background")
    original_read = Path.read_bytes
    def guarded_read(file) -> Any:
        assert file.resolve() != outside.resolve(), "Fingerprint must not read a resource outside the project"
        return original_read(file)
    monkeypatch.setattr(Path, "read_bytes", guarded_read)
    before = runtime._project_revision(project.root, include_pages=False)
    outside.write_bytes(b"private bytes changed")
    assert runtime._project_revision(project.root, include_pages=False) == before


def _stub_export(runtime, tmp_path, monkeypatch) -> Any:
    """Exercise export registration and stop before PDF rendering, which is unrelated to versioning."""
    import ppt_agent.tools as tool_module
    pptx = tmp_path / "src.pptx"
    monkeypatch.setattr(tool_module, "render_pptd_project", lambda *a, **kw: {"ok": True, "pptx": str(pptx)})
    monkeypatch.setattr(runtime, "_inspect", lambda *a: {"ok": False, "issues": []})
    return pptx


def test_restyle_export_registers_revision_and_blocks_changed_theme(tmp_path, monkeypatch) -> None:
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=1))
    configured = runtime.execute("configure_edit", {"original": "inputs/reference.pptx", "policy": "restyle",
                                                    "reason": "换蓝色"})
    assert configured["ok"]
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    pptx = _stub_export(runtime, tmp_path, monkeypatch)
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    assert rendered["stage"] == "pptx_inspect", rendered
    exported = state["export_revisions"][digest(pptx)]
    assert exported["shared_revision"] == runtime._project_revision(tmp_path / "deck", include_pages=False)
    assert "stale_pptx" not in runtime.execute("check_edit_content", {"pptx": str(pptx)})
    manifest = tmp_path / "deck" / "deck.pptd"
    manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# changed theme\n", encoding="utf-8")
    stale = runtime.execute("check_edit_content", {"pptx": str(pptx)})
    assert not stale["ok"] and stale["pages_edited_after_export"] == ["deck"]


def test_creation_render_does_not_record_edit_revisions(tmp_path, monkeypatch) -> None:
    runtime, state = _runtime(tmp_path, _deck(tmp_path / "src.pptx", pages=1))
    convert_pptx(tmp_path / "inputs" / "reference.pptx", tmp_path / "deck")
    def unexpected_revision(*args, **kwargs) -> None:
        raise AssertionError("Creation must not compute edit revisions")
    monkeypatch.setattr(runtime, "_project_revision", unexpected_revision)
    _stub_export(runtime, tmp_path, monkeypatch)
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    assert rendered["stage"] == "pptx_inspect", rendered
    assert "export_revisions" not in state and "last_rendered_edit_project" not in state
