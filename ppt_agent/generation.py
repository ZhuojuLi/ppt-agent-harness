"""Resolve new-deck context from the project on disk; session fields are caches only."""
from __future__ import annotations

from pathlib import Path

import yaml

from .style_packs import all_packs


def _inside(workspace: Path, path: Path) -> bool:
    return path.is_relative_to(workspace) and ".ppt-agent" not in path.relative_to(workspace).parts


def _read(manifest: Path) -> dict | None:
    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("pages"), list) else None


def project_manifest(workspace: Path, path: Path) -> Path | None:
    """Find the manifest owning a page, without treating unrelated nearby projects as its owner."""
    workspace, path = workspace.resolve(), path.resolve()
    if not _inside(workspace, path):
        return None
    if path.suffix == ".pptd":
        return path
    if path.is_dir():
        files = sorted(path.glob("*.pptd"))
        return files[0].resolve() if len(files) == 1 and _inside(workspace, files[0].resolve()) else None
    if path.suffix != ".page":
        return None
    for parent in path.parents:
        if not _inside(workspace, parent):
            break
        for manifest in sorted(parent.glob("*.pptd")):
            manifest = manifest.resolve()
            if not _inside(workspace, manifest):
                continue
            data = _read(manifest)
            if data and any(isinstance(p, str) and (manifest.parent / p).resolve() == path for p in data["pages"]):
                return manifest
    return None


def _context(workspace: Path, manifest: Path) -> dict:
    data = _read(manifest)
    result = {"manifest": manifest.relative_to(workspace).as_posix(), "mode": "unresolved"}
    if data is not None:
        style = data.get("style")
        result["mode"] = "pack" if style in all_packs() else "unresolved" if style else "default"
        if result["mode"] == "pack":
            result["style"] = style
    return result


def select_generation(workspace: Path, state: dict, path: Path, *, theme=None) -> None:
    """Record a successful init or an existing project's selection. No tool result/schema changes."""
    if state.get("editing"):
        return
    workspace = workspace.resolve()
    manifest = project_manifest(workspace, path)
    if manifest is None:
        return
    previous = state.get("generation") or {}
    context = _context(workspace, manifest)
    if context["mode"] == "pack":
        if theme is None and previous.get("manifest") == context["manifest"] and previous.get("style") == context["style"]:
            theme = previous.get("theme")
        if theme is not None:
            context["theme"] = theme
        state["style_pack"] = {k: context[k] for k in ("style", "theme") if k in context}
    else:
        state.pop("style_pack", None)
    state["generation"] = context


def sync_generation(workspace: Path, state: dict) -> None:
    """Refresh before a model turn, including resumes and direct shell edits to the active manifest."""
    if state.get("editing"):
        return
    context = state.get("generation") or {}
    if context.get("manifest"):
        path = (workspace / context["manifest"]).resolve()
        if _inside(workspace.resolve(), path) and path.suffix == ".pptd":
            select_generation(workspace, state, path)
        else:
            state["generation"] = {"mode": "unresolved"}
            state.pop("style_pack", None)
    elif state.get("style_pack"):
        # Older sessions did not save the pack project path. Only migrate an unambiguous project.
        manifests = [p for p in workspace.rglob("*.pptd") if _inside(workspace.resolve(), p.resolve())]
        if len(manifests) == 1:
            select_generation(workspace, state, manifests[0], theme=state["style_pack"].get("theme"))
        elif manifests:
            state["generation"] = {"mode": "unresolved"}
            state.pop("style_pack", None)


def is_pack_page(workspace: Path, state: dict, page: Path) -> bool:
    workspace, page = workspace.resolve(), page.resolve()
    if not _inside(workspace, page) or page.suffix != ".page":
        return False
    manifest = project_manifest(workspace, page)
    if manifest is not None:
        return _context(workspace, manifest)["mode"] == "pack"
    # A page may be written before its manifest entry (or renamed in the same tool batch).
    # Use its nearest containing project, so a nested default deck cannot inherit an outer pack.
    for parent in page.parents:
        if not _inside(workspace, parent):
            break
        manifests = sorted(parent.glob("*.pptd"))
        if manifests:
            return (len(manifests) == 1 and _inside(workspace, manifests[0].resolve())
                    and _context(workspace, manifests[0].resolve())["mode"] == "pack")
    # Compatibility for a legacy, not-yet-manifested page. Explicit selection never leaks to another page.
    return bool(state.get("style_pack")) and not state.get("generation")
