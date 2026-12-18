from __future__ import annotations

import copy
import json
import re
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from . import tools as _tools
from .content_map import (
    apply_authorized_restyle_changes,
    inventory,
    normalized,
    validate_mapping,
)
from .edit_ops import (
    assemble_pages,
    density_issues,
    diagram_issues,
    volume_plan,
)
from .edit_policy import edit_guidance
from .expand_plan import restructure_issues
from .page_data import (
    _compact_element_for_edit,
    _dump_plain,
)
from .pptd_backend.convert import convert_pptx
from .presentation import (
    compare_content,
    inspect_deck,
    layout_audit,
)
from .shrink_checks import kept_visual_issues, structure_issues
from .storage import atomic_json, digest


class ToolEditMixin:
    def configure_edit(self, original, reason, policy=None, target_pages=None, preserve_content=None, approach="keep_layout") -> Any:
        file = self.path(original)
        if not file.relative_to(self.workspace).parts[0] == "inputs":
            raise ValueError("Register the user's imported original in inputs/")
        previous = self.state.get("editing")
        original_name, sha = str(file.relative_to(self.workspace)), digest(file)
        if previous and (previous["original"] != original_name or previous["sha256"] != sha):
            raise ValueError("Registered original cannot change")
        if policy is None:
            if preserve_content is not True:
                raise ValueError("Choose an explicit policy: restyle, expand, shrink or rewrite; false is not a preservation policy")
            policy = "restyle"
        elif preserve_content is not None:
            raise ValueError("Use policy instead of combining it with legacy preserve_content")
        source = inspect_deck(file)
        count = source["page_count"]
        target_pages = target_pages if target_pages is not None else (count if policy == "restyle" else None)
        if target_pages is None:
            raise ValueError("expand/shrink/rewrite requires target_pages")
        if ((policy == "restyle" and target_pages != count) or
            (policy == "expand" and target_pages <= count) or
            (policy == "shrink" and target_pages >= count)):
            raise ValueError("target_pages conflicts with the selected policy and original page count")
        if self.state.get("edit_scope") and policy in {"expand", "shrink"}:
            raise ValueError("Page restructuring conflicts with frozen-page edit scope")
        if approach == "rebuild" and (policy != "restyle" or self.state.get("edit_scope")):
            raise ValueError("approach=rebuild is only for whole-deck restyle (统一版式/美化); expand/shrink assemble from "
                             "original pages with assemble_pages and local edits keep all other pages")
        context = {"original": original_name, "sha256": sha, "policy": policy,
                   "target_pages": target_pages, "preserve_content": policy == "restyle", "reason": reason,
                   "approach": approach if policy == "restyle" else "keep_layout"}
        if previous != context:
            self.state.setdefault("edit_policy_history", []).append({"before": previous, "after": context})
            self.state.pop("content_mapping", None)
            self.state.pop("content_review", None)
            self.state.pop("edit_project", None)
            self.state.pop("edit_new_pages", None)
            self.state.pop("last_rendered_edit_project", None)
        self.state["editing"] = context
        # A same-length rewrite or restyle starts with the original page correspondence; explicit
        # restructuring can still replace it with set_content_map. restyle also uses the map to register
        # user-authorized local rewrites/omissions via record_changes (delivery checks preservation).
        if policy in ("rewrite", "restyle") and target_pages == count and not self.state.get("content_mapping"):
            identity = {str(i): [i] for i in range(1, count + 1)}
            atomic_json(self.path("content-map.json", write=True),
                        {"page_map": identity, "notes_map": identity, "changes": {}})
            self.set_content_map("content-map.json")
        target = self.path("reports/source-inventory.json", write=True)
        atomic_json(target, inventory(source))
        audit = {"layout_audit_original": layout_audit(file)} if policy == "restyle" else {}
        if context["approach"] == "rebuild":
            audit["rebuild_next"] = ("Read references/create.md, write the design contract with update_notes, then call "
                                     f"init_deck with exactly {count} pages (page i holds original page i's content; choose "
                                     "pageType/pattern per content). init_deck copies original notes and media and returns each "
                                     "page's original texts/images. All original visible text must appear on the same page: "
                                     "delivery refuses unregistered missing lines. Register user-authorized local "
                                     "rewrites/omissions with record_changes (exact source quote + reason).")
        elif policy in ("expand", "shrink"):
            pages = None
            if policy == "expand":
                # Topic expansion needs the page structure (sections) before planning: import once into the same
                # untouched copy the layout check uses.
                imported = self.path("source-import", write=True)
                if not (imported / "deck.pptd").exists():
                    if imported.exists():
                        shutil.rmtree(imported)
                    convert_pptx(file, imported)
                manifest = yaml.safe_load((imported / "deck.pptd").read_text(encoding="utf-8"))
                pages = [yaml.safe_load((imported / p).read_text(encoding="utf-8")) for p in manifest["pages"]]
            volume = volume_plan(file, policy, target_pages, pages)
            self.state["edit_volume"] = volume
            if policy == "shrink":
                return {"editing": context, "next": "import_pptx the original, then " + volume["instruction"],
                        "guide": edit_guidance(self.state).guide,
                        "guidance": edit_guidance(self.state).accounting}
            audit["volume_plan"] = volume
            audit["assemble_next"] = ("assemble_pages is available now: import_pptx the original, then assemble_pages("
                                      f"source=<import dir>, output='deck_v2', plan=[...{target_pages} items...]) to keep "
                                      "original layouts. You may also write redesigned pages freely, but delivery requires "
                                      "set_content_map with every original page's destination and no unregistered loss of "
                                      "original content. "
                                      f"Plan by text volume, mode {volume.get('mode')}: {volume.get('instruction', '')}"
                                      + (f" suggested_plan: {json.dumps(volume['suggested_plan'], ensure_ascii=False)}"
                                         if volume.get("suggested_plan") else ""))
        return {"editing": context, **audit, "review_policy": "Current overview first; inspect full pages only for specific concerns. Reuse identical rendered pages. Content errors remain blocking.",
                "source_inventory": str(target),
                "guidance": edit_guidance(self.state).accounting}

    def set_content_map(self, path) -> dict[str, Any]:
        context = self.state.get("editing")
        if not context:
            raise ValueError("Configure an edit first")
        original = self.path(context["original"])
        if digest(original) != context["sha256"]:
            raise ValueError("Registered original has changed")
        mapping = json.loads(self.path(path).read_text(encoding="utf-8"))
        validate_mapping(mapping, inspect_deck(original)["page_count"], context["target_pages"], context["policy"],
                         self._edit_mode())
        self.state["content_mapping"] = {"path": str(self.path(path)), "sha256": digest(self.path(path)), "data": mapping}
        self.state.pop("content_review", None)
        return {"registered": True, "mapping": mapping}

    def _mapping(self) -> Any:
        registered = self.state.get("content_mapping")
        if not registered:
            raise ValueError("Register content destinations using set_content_map before export/delivery")
        if digest(Path(registered["path"])) != registered["sha256"]:
            raise ValueError("Content map changed; register it again with set_content_map")
        return registered["data"]

    def merge_source_notes(self, project) -> dict[str, Any]:
        context = self.state.get("editing")
        if not context:
            raise ValueError("configure_edit first")
        if context.get("policy") == "restyle":
            # Same page count: original page i's notes belong to page i (rebuilt pages rewritten with
            # write_file lose them; v1.3 e12 replay spent ~20 turns restoring notes by hand).
            count = inspect_deck(self.path(context["original"]))["page_count"]
            mapping = {"page_map": {str(i): [i] for i in range(1, count + 1)}}
        else:
            mapping = self._mapping()
        original = self.path(context["original"])
        if digest(original) != context["sha256"]:
            raise ValueError("Registered original has changed")
        source = inspect_deck(original)
        loaded = _tools.load_project(self.path(project))
        if len(loaded.pages) != context["target_pages"]:
            raise ValueError("PPTD page count must match target_pages before merging notes")
        by_target = {}
        for slide in source["slides"]:
            for target in mapping.get("notes_map", mapping["page_map"])[str(slide["page"])]:
                if slide["notes"].strip():
                    by_target.setdefault(target, []).append(slide["notes"])
        # Validate all destinations before writing any page.
        for target in by_target:
            self.path(str(loaded.pages[target-1][1]), write=True)
        for target, texts in by_target.items():
            _, path, page = loaded.pages[target-1]
            page["notes"] = "\n\n".join(texts)
            path.write_text(_dump_plain(page) if page.get("draft") else
                            yaml.safe_dump(page, allow_unicode=True, sort_keys=False), encoding="utf-8")
        self.state.pop("content_review", None)
        return {"updated_pages": sorted(by_target), "guidance": "Re-export to check actual PPTX notes. These are complete original notes, not an automatic semantic summary."}

    def review_content(self, pptx, verdict, preservation, notes, additions, charts) -> Any:
        context = self.state.get("editing")
        if not context or context.get("policy", "restyle") == "restyle":
            raise ValueError("Content review applies to mapped restructuring tasks")
        self._mapping()
        stale = self._stale_answer(self.path(pptx))
        if stale:
            return stale
        result = self._preservation(self.path(pptx))
        if verdict == "pass" and not result["ok"]:
            return {"ok": False, "error": "Resolve content issues before semantic review.",
                    "content_check": self._content_feedback(result, self.path(pptx))}
        record = dict(pptx_sha256=digest(self.path(pptx)), mapping_sha256=self.state["content_mapping"]["sha256"],
                      verdict=verdict, preservation=preservation, notes=notes, additions=additions, charts=charts,
                      method="Model self-review, not independent fact verification")
        self.state["content_review"] = record
        atomic_json(self.path("reports/content-review.json", write=True), record)
        return record

    def _preservation(self, file) -> Any:
        context = self.state["editing"]
        if digest(self.path(context["original"])) != context["sha256"]:
            raise ValueError("Registered original has changed")
        if context.get("policy", "restyle" if context.get("preserve_content") else "rewrite") == "restyle":
            result = self.compare_pptx_content(context["original"], str(file),
                                               allow_additions=context.get("approach") == "rebuild")
            changes = ((self.state.get("content_mapping") or {}).get("data") or {}).get("changes") or {}
            if changes:
                # User-authorized local rewrites/omissions (record_changes) are not content loss.
                apply_authorized_restyle_changes(inspect_deck(self.path(context["original"])), inspect_deck(file),
                                                 result, changes)
            if context.get("approach") == "rebuild":
                # Rebuilt pages add headers/page numbers; only missing original text is a loss.
                result["issues"] = [i for i in result["issues"] if not (
                    i.get("code") == "visible_text_changed" and not i.get("missing_characters"))]
                for issue in result["issues"]:
                    issue.pop("added_characters", None)
                result["issues"] += diagram_issues(self.path(context["original"]), file)
            result["ok"] = not result["issues"]
            # The report linked in the observation must use the same preservation policy as its verdict;
            # additions-only warnings and exempted authorized changes must not remain in it.
            atomic_json(Path(result["report"]), {**result, "policy": "restyle", "approach": context.get("approach")})
            return result
        result = _tools.compare_mapped(self.path(context["original"]), file, context["policy"], context["target_pages"],
                                self._mapping(), self._edit_mode())
        if context["policy"] == "expand" and self.state.get("edit_project"):
            project = _tools.load_project(self.path(self.state["edit_project"]))
            actual = inspect_deck(file)
            by_photo = {}
            for slide in actual["slides"]:
                for obj in slide["objects"]:
                    if "image" in obj:
                        by_photo.setdefault(obj["image"], set()).add(slide["page"])
            new_pages = self.state.get("edit_new_pages", [n for n, (_, _, data) in enumerate(project.pages, 1)
                                                          if data.get("new_page_from_layout")])
            for n in new_pages:
                if n <= actual["page_count"]:
                    for photo, pages in by_photo.items():
                        if n in pages and pages - {n}:
                            result["issues"].append({"code": "reused_photo_on_new_page", "page": n,
                                                     "other_pages": sorted(pages - {n}), "image": photo,
                                                     "hint": "Replace with an unused original photo or remove the new copy."})
        blocking, warnings = density_issues(self.path(context["original"]), file, context["policy"])
        if context["policy"] == "expand" and self._edit_mode() == "restructure":
            blocking += restructure_issues(self.path(context["original"]), file,
                                           self.state.get("restructured_pages") or [],
                                           contents=self.state.get("contents_pages") or [])
        if context["policy"] == "shrink":
            # 11-08 user decision: the model re-composes freely; what blocks is what the reader would miss on the
            # page - a picture, a chart, a table (or its figures). Node rows/cards written as text are a note only.
            omitted = {k for k, v in (self._mapping().get("changes") or {}).items() if v.get("action") == "omit"}
            visual = kept_visual_issues(self.path(context["original"]), file, omitted)
            # 11-10 user decision: shrink first, content retention later -> only a changed figure in a kept table
            # (a factual error) blocks; dropped pictures/charts/tables are listed for the delivery note.
            blocking += [i for i in visual if i["code"] == "table_number_changed"]
            result["tables_restated"] = [{k: i[k] for k in ("source_page", "header", "content_found")}
                                         for i in visual if i["code"] == "table_lost"]
            result["visuals_not_kept"] = [{k: i[k] for k in ("code", "source_page", "atom") if k in i}
                                          for i in visual if i["code"] in ("image_lost", "chart_lost")]
            result["layout_notes"] = [{k: i[k] for k in ("output_page", "source_page", "kind", "text")}
                                      for i in structure_issues(self.path(context["original"]), file)
                                      if i["kind"] != "table"][:8]
        result["issues"] += blocking
        result["density_warnings"] = warnings
        result["ok"] = not result["issues"]
        target = self.path(f"reports/mapped-content-{result['edited_sha256']}.json", write=True)
        atomic_json(target, result)
        return {k: v for k, v in {**result, "accounted_count": len(result["accounted"]), "report": str(target)}.items() if k != "accounted"}

    def _output_page_files(self) -> Any:
        owner = self.state.get("last_rendered_edit_project") or self.state.get("edit_project")
        try:
            project = _tools.load_project(self.path(owner)) if owner else None
        except Exception:  # noqa: BLE001 - a broken page file must not hide the content report
            return {}
        if not project:
            return {}
        return {n: str(p.relative_to(self.workspace)) for n, (_, p, _) in enumerate(project.pages, 1)}

    def _content_feedback(self, result, pptx, source_page=None) -> Any:
        issues = result.get("issues", [])
        guidance = edit_guidance(self.state)
        if self.state["editing"]["policy"] == "restyle":
            for issue in issues:          # restyle keeps pages 1:1, its per-page findings are original pages
                if "page" in issue and "source_page" not in issue:
                    issue["source_page"] = issue["page"]
        # Two kinds of findings: lost/changed ORIGINAL lines (keyed by source_page) and layout findings about
        # an OUTPUT page (font_shrunk, paragraph_wall, ...). Mixing them under one page number made the model
        # repair output pages 4/8 for 40 minutes while the findings were on output pages 6/14 (opt23d e14).
        source_issues = [i for i in issues if "source_page" in i]
        output_issues = [i for i in issues if "source_page" not in i]
        files = self._output_page_files() if output_issues else {}
        page_map = (self._mapping()["page_map"] if self.state["editing"]["policy"] != "restyle"
                    and self.state.get("content_mapping") else {})
        for issue in output_issues:
            if "page" in issue and "output_page" not in issue:
                issue["output_page"] = issue.pop("page")
            page = issue.get("output_page")
            if isinstance(page, int):
                if page in files:
                    issue["file"] = files[page]
                if page_map:
                    issue["original_pages_on_it"] = [int(s) for s, t in page_map.items() if page in t]
        grouped = Counter(str(i["source_page"]) for i in source_issues)
        selected = ([i for i in source_issues if i.get("source_page") == source_page]
                    if source_page is not None else source_issues[:6])
        response = {**result, "issues": selected, "issue_count": len(issues), "issues_by_source_page": dict(grouped),
                    "output_page_issues": output_issues,
                    "next": guidance.feedback}
        if source_issues and source_page is None:
            response["pending_lines"] = [
                f"orig p{i['source_page']} -> out {i.get('targets')}: {i.get('code')}: "
                + str(i.get("source", i.get("value", "")))[:48] for i in source_issues[:40]]
        if self.state["editing"]["policy"] == "shrink":
            carried = response.get("not_carried_over") or []
            if len(carried) > 20:
                response["not_carried_over"] = carried[:20]
                response["not_carried_over_count"] = len(carried)
        if self._edit_mode() == "restructure":
            reworded = response.get("reworded") or []
            if len(reworded) > 12:
                response["reworded"] = reworded[:12]
                response["reworded_count"] = len(reworded)
        if not issues:
            response["next"] = "Content check passed. " + guidance.completion
        if source_page is not None:
            original = inspect_deck(self.path(self.state["editing"]["original"]))
            if source_page > original["page_count"]:
                raise ValueError(f"source_page must be in 1..{original['page_count']}")
            targets = ([source_page] if self.state["editing"]["policy"] == "restyle" else
                       self._mapping()["page_map"][str(source_page)])
            actual = inspect_deck(pptx)
            response["source_page"] = source_page
            response["focus_ok"] = not selected
            response["output_pages"] = [{"page": n, "objects": [{k: v for k, v in o.items()
                if k in ("text", "table", "chart", "image")} for o in actual["slides"][n-1]["objects"]
                if any(k in o for k in ("text", "table", "chart", "image"))]}
                for n in targets if n <= actual["page_count"]]
        return response

    def _project_revision(self, project_dir, *, include_pages=True) -> Any:
        """Content hash of the manifest, page files and local assets explicitly referenced by src.
        Bound to each export so a check of an older PPTX is recognised as stale even when only the theme,
        page order or an image changed. Assets can live outside media/, e.g. recolored backgrounds."""
        import hashlib
        root = self.path(project_dir).resolve()
        digest_ = hashlib.sha256()
        files = [root / "deck.pptd"] if (root / "deck.pptd").exists() else sorted(root.glob("*.pptd"))
        documents = []
        try:
            # Shared revisions still need page metadata to discover images/backgrounds. Page wording
            # itself is excluded so unrelated focused checks can reuse a page-only export.
            project = _tools.load_project(root)
            documents = [project.manifest] + [page for _, _, page in project.pages]
            if include_pages:
                files += [p for _, p, _ in project.pages]
        except Exception:  # noqa: BLE001
            pages = sorted(root.glob("pages/*.page"))
            if include_pages:
                files += pages
            for file in files + pages:
                try:
                    documents.append(yaml.safe_load(file.read_text(encoding="utf-8")))
                except (OSError, yaml.YAMLError):
                    continue
        references = set()
        def collect_sources(value) -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    if key == "src" and isinstance(child, str):
                        references.add(child)
                    else:
                        collect_sources(child)
            elif isinstance(value, list):
                for child in value:
                    collect_sources(child)
        for document in documents:
            collect_sources(document)
        files += sorted(p for p in (root / "media").rglob("*") if p.is_file()) if (root / "media").exists() else []
        for source in sorted(references):
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", source) or source.startswith("//"):
                digest_.update(b"remote-src\0" + source.encode() + b"\0")
                continue                 # URL/data references are identities, never network requests
            file = root / source
            try:
                file.resolve().relative_to(root)
            except (ValueError, OSError, RuntimeError):
                digest_.update(b"invalid-src\0" + source.encode() + b"\0")
                continue                 # do not read an external path or follow an escaping symlink
            files.append(file)
        for file in sorted(set(files)):
            label = str(file.relative_to(root)).encode()
            try:
                resolved = file.resolve()
                resolved.relative_to(root)
                content = resolved.read_bytes() if resolved.is_file() else None
            except (ValueError, OSError, RuntimeError):
                digest_.update(b"invalid-file\0" + label + b"\0")
                continue
            digest_.update(label + (b"\0present\0" + content if content is not None else b"\0missing\0") + b"\0")
        return digest_.hexdigest()[:16]

    def _stale_pages(self, pptx) -> Any:
        """Pages changed since this PPTX was exported, or ['deck'] when the change is outside page files.
        Checking such a file reports the model's newest wording as missing (opt24 e14c)."""
        owner = self.state.get("last_rendered_edit_project") or self.state.get("edit_project")
        if not owner or not Path(pptx).exists() or not self.path(owner).exists():
            return []
        try:
            sha = digest(Path(pptx))
        except OSError:
            return []
        exported = (self.state.get("export_revisions") or {}).get(sha)
        if not exported or exported.get("project") != str(self.path(owner)):
            return []                     # not exported from the current edit project in this session
        if exported["revision"] == self._project_revision(owner):
            return []
        # Shared assets/theme/order affect every page. Check them before narrowing to changed page
        # files: a simultaneous page edit must not hide a theme/media change from focused checks.
        if exported.get("shared_revision") != self._project_revision(owner, include_pages=False):
            return ["deck"]
        project = _tools.load_project(self.path(owner))
        then = exported.get("pages", {})
        changed = [n for n, (_, p, _) in enumerate(project.pages, 1)
                   if not p.exists() or then.get(str(p)) != digest(p)]
        return changed or ["deck"]

    def _stale_answer(self, file, source_page=None) -> Any:
        stale = self._stale_pages(file)
        if stale and source_page is not None and stale != ["deck"] and self.state.get("content_mapping"):
            # A focused check only reads the output pages this original page maps to. When the model batches
            # "patch page 9" with checks of ten other original pages, those checks are still valid (opt24b e14c:
            # 12 rejected checks in one turn, most unrelated to page 9).
            targets = self._mapping()["page_map"].get(str(source_page), [])
            if not set(targets) & set(stale):
                return None
        if not stale:
            return None
        return {"ok": False, "stale_pptx": str(file), "pages_edited_after_export": stale,
                "next": f"This PPTX predates your edits ({'output pages ' + str(stale) if stale != ['deck'] else 'theme, page order or media'}), so a content check of it would report your "
                        "newest wording as missing. render_pptd the project first (it returns content_check), then use the new PPTX."}

    def check_edit_content(self, pptx, source_page=None) -> bool:
        file = self.path(pptx)
        return self._stale_answer(file, source_page) or self._content_feedback(self._preservation(file), file, source_page)

    def compare_pptx_content(self, original, edited, *, allow_additions=False) -> dict[str, Any]:
        result = compare_content(self.path(original), self.path(edited), allow_additions=allow_additions)
        target = self.path(f"reports/content-{result['edited_sha256']}.json", write=True)
        atomic_json(target, result)
        return {**result, "report": str(target)}

    def _edit_mode(self) -> Any:
        context = self.state.get("editing") or {}
        if context.get("policy") not in ("expand", "shrink"):
            return None
        return (self.state.get("edit_volume") or {}).get("mode")

    def _editing_checks(self) -> bool:
        context = self.state.get("editing")
        return bool(context) and context.get("approach") != "rebuild"   # rebuilds follow creation layout rules

    def assemble_pages(self, source, output, plan) -> Any:
        context = self.state.get("editing")
        if not context or context.get("policy") not in ("expand", "shrink"):
            raise ValueError("assemble_pages is for expand/shrink edits; call configure_edit first")
        if len(plan) != context["target_pages"]:
            raise ValueError(f"Plan has {len(plan)} pages but configure_edit target_pages is {context['target_pages']}; "
                             "change the plan or call configure_edit again with the new target")
        count = inspect_deck(self.path(context["original"]))["page_count"]
        volume = self.state.get("edit_volume") or {}
        result = assemble_pages(self.path(source), self.path(output, write=True), plan, context["policy"], count,
                                volume.get("mode"))
        self.state["assemble_source"] = str(self.path(source))
        if volume.get("mode"):
            result["mode"] = volume["mode"]
        mapping_file = self.path("content-map.json", write=True)
        notes_map, last = {}, 1
        for page in range(1, count + 1):          # dropped pages' notes go to the page holding their neighbour
            targets = result["page_map"][str(page)]
            last = targets[0] if targets else last
            notes_map[str(page)] = targets or [last]
        mapping = {"page_map": result["page_map"], "notes_map": notes_map, "changes": {}}
        atomic_json(mapping_file, mapping)
        self.set_content_map("content-map.json")
        self.merge_source_notes(output)
        self.state["edit_project"] = str(self.path(output))
        self.state["edit_new_pages"] = [n for n, item in enumerate(plan, 1) if "like" in item]
        self.state["assembled_layouts"] = {str(self.path(output)): [int(p["layout_from"]) for p in result["pages"]]}
        self.state["restructured_pages"] = result.get("restructured_pages") or []
        self.state["contents_pages"] = result.get("contents_pages") or []
        if context["policy"] == "shrink":
            self.state["merge_plan"] = {
                "rule": "each output page is written ONLY from the original pages listed for it; no new facts",
                "pages": [{"output_page": entry["page"], "file": entry["file"],
                           "original_pages": (entry.get("merged") or {}).get("sources") or [entry.get("layout_from")]}
                          for entry in result["pages"]]}
            images = self._original_page_images()
            source_dir = self.path(source)
            files = yaml.safe_load((source_dir / "deck.pptd").read_text(encoding="utf-8"))["pages"]
            for entry in result["pages"]:
                merged = entry.pop("merged", None)
                entry.pop("elements", None)
                entry.pop("absorb", None)
                if merged:
                    entry["source_images"] = [images[n - 1] for n in merged["sources"] if n <= len(images)]
                    entry["source_files"] = [str((source_dir / files[n - 1]).relative_to(self.workspace))
                                             for n in merged["sources"]]
            for key in ("page_map", "unused_images", "dropped_original_pages"):
                result.pop(key, None)
            result["guidance"] = edit_guidance(self.state).accounting
            return result
        result["content_map"] = {"path": "content-map.json", "registered": True,
                                 "note": "Already registered; no mapping scripts or set_content_map needed. "
                                         + edit_guidance(self.state).accounting}
        return result

    def read_pptd(self, path, page=None, source_page=None) -> Any:
        project = _tools.load_project(self.path(path))
        if page is not None and source_page is not None:
            raise ValueError("Choose a target page OR an original source_page")
        context = self.state.get("editing")
        mapping = (self._mapping()["page_map"] if context and context["policy"] != "restyle"
                   and self.state.get("content_mapping") else None)
        def sources(n) -> Any:
            return [int(p) for p, targets in mapping.items() if n in targets] if mapping is not None else [n]
        if page is None and source_page is None:
            return {"project": str(project.root), "pages": [
                {"page": n, "file": str(file.relative_to(self.workspace)), "original_pages": sources(n) if context else [],
                 "elements": len(data.get("elements") or [])} for n, (_, file, data) in enumerate(project.pages, 1)],
                "dropped_original_pages": [int(p) for p, targets in (mapping or {}).items() if not targets],
                "page_errors": project.load_errors,
                "next": "Read page=N for editable elements plus its original text; source_page=N reads an original page, including dropped pages."}
        result = {}
        if page is not None:
            if not 1 <= page <= len(project.pages):
                raise ValueError(f"page must be in 1..{len(project.pages)}")
            _, file, data = project.pages[page - 1]
            rel = str(file.relative_to(project.root))
            if rel in project.load_errors:
                raise ValueError(f"Fix this page file first: {rel}: {project.load_errors[rel]}")
            elements = []
            for element in data.get("elements") or []:
                item = {k: copy.deepcopy(v) for k, v in element.items() if k != "content"}
                content = element.get("content")
                if isinstance(content, dict):
                    item["content"] = {k: v for k, v in content.items() if k not in ("paragraphs", "frame")}
                    if content.get("paragraphs"):
                        item["rich_text"] = True
                elif content is not None:
                    item["content"] = content
                if context:
                    item = _compact_element_for_edit(item)
                elements.append(item)
            result.update(page=page, file=str(file.relative_to(self.workspace)), elements=elements, notes=data.get("notes", ""))
        if context:
            original = inspect_deck(self.path(context["original"]))
            selected = [source_page] if source_page is not None else sources(page)
            if any(p > original["page_count"] for p in selected):
                raise ValueError(f"source_page must be in 1..{original['page_count']}")
            changes = (self.state.get("content_mapping") or {}).get("data", {}).get("changes", {})
            result["original_atoms"] = [{"id": a["id"], "source_page": a["page"], "kind": a["kind"],
                                         "source": a["value"], **({"change": changes[a["id"]]} if a["id"] in changes else {})}
                                        for a in inventory(original)["atoms"] if a["page"] in selected]
            result["rule"] = ("restyle: copy every original line exactly; change only visual presentation." if context["policy"] == "restyle" else
                              "shrink: readable, good-looking, one size per text role; keep and cut as you judge. Use only what the original says: no new facts, figures, roles or steps." if context["policy"] == "shrink" else
                              "record_changes: quote source exactly (or use id); source_page is ORIGINAL, not the target page. replacement must occur verbatim in the output.")
        elif source_page is not None:
            raise ValueError("source_page requires configure_edit")
        return result

    def record_changes(self, entries) -> Any:
        """Register source edits by exact quotes; optional for shrink and ordinary topic-expansion wording."""
        context = self.state.get("editing")
        if not context or context.get("policy") not in ("shrink", "expand", "rewrite", "restyle"):
            raise ValueError("record_changes applies to shrink/expand/rewrite/restyle edits")
        mapping = copy.deepcopy(self._mapping())
        inv = inventory(inspect_deck(self.path(context["original"])))["atoms"]
        changes, resolved, problems = mapping.setdefault("changes", {}), [], []
        import hashlib
        media = {}
        for project_media in self.workspace.glob("*/media/*"):
            if project_media.is_file():
                media.setdefault(project_media.name, hashlib.sha256(project_media.read_bytes()).hexdigest()[:16])
        shrink_note = {}
        if context["policy"] == "shrink":
            # Preserve optional registrations for existing clients without teaching a mandatory repair loop.
            shrink_note = {"note": edit_guidance(self.state).accounting}
        entries = self._expand_wildcards(entries, mapping, inv, problems)
        for entry in entries:
            source_page = entry.get("source_page", entry.get("page"))
            if "source_page" in entry and "page" in entry and entry["page"] != source_page:
                problems.append({"source": entry["source"], "error": "page and source_page disagree; both refer to ORIGINAL pages"})
                continue
            source = normalized(entry["source"])
            name = Path(entry["source"]).name
            if name in media:
                source = media[name]                     # image entries may quote media/<file>
            # Tables/charts are one atom each; read_pptd lists them by id (p6.o4.table) and they can only be
            # registered by that id. opt27 cafe_b quoted 'p6.o4.table' and single cells ('2.2 万') 4 times and got
            # text-line candidates only.
            by_id = [a for a in inv if a["kind"] in ("table", "chart") and entry["source"] == a["id"]
                     and source_page in (None, a["page"])]
            matches = [a for a in inv if a["kind"] in ("text", "image") and
                       (entry["source"] == a["id"] or
                        (source in normalized(a["value"]) if a["kind"] == "text" else source == a["value"]))]
            hits = by_id or [a for a in matches if source_page in (None, a["page"])]
            exact = [a for a in hits if not by_id and source == normalized(a["value"])]
            if exact:
                hits = exact
            if not by_id and (not hits or len({(a["page"], normalized(a["value"])) for a in hits}) > 1):
                candidates = matches if not hits else hits
                cell_of = [a for a in inv if a["kind"] == "table" and source_page in (None, a["page"]) and source
                           and any(source in normalized(str(c)) for row in a["value"] or [] for c in row)]
                if not candidates:
                    candidates = [a for a in inv if a["kind"] == "text" and a["page"] == source_page]
                problem = {"source": entry["source"], "source_page": source_page,
                           "error": "No unique original line. Quote an exact source from read_pptd; source_page is ORIGINAL, not output.",
                           "candidates": [{"id": a["id"], "source_page": a["page"], "source": a["value"]} for a in candidates[:6]]}
                if cell_of and not hits:
                    problem["error"] = (f"'{entry['source']}' is a cell of original table {cell_of[0]['id']}. A table is one "
                                        f"atom: an optional shrink registration uses source: '{cell_of[0]['id']}'."
                                        if context["policy"] == "shrink" else
                                        f"'{entry['source']}' is a cell of original table {cell_of[0]['id']}. A table is one "
                                        f"atom: record it by id (source: '{cell_of[0]['id']}'), action rewrite with a "
                                        "replacement visible on the output (e.g. one row of your new table; every number "
                                        "of the old table must stay visible) or omit with a reason.")
                    problem["candidates"] = [{"id": a["id"], "source_page": a["page"], "kind": "table"} for a in cell_of[:3]]
                problems.append(problem)
                continue
            if entry["action"] == "rewrite" and (not entry.get("replacement", "").strip() or any(a["kind"] == "image" for a in hits)):
                problems.append({"source": entry["source"], "error": "Text rewrite needs the exact, nonempty replacement visible on the output; images cannot be rewritten."})
                continue
            if entry["action"] == "omit" and context["policy"] == "expand":
                problems.append({"source": entry["source"], "error": "Expansion cannot omit original information."})
                continue
            if "target_pages" in entry:
                for atom in hits:
                    mapping["page_map"][str(atom["page"])] = entry["target_pages"]
            for atom in hits:
                change = {"action": entry["action"], "reason": entry["reason"]}
                if entry["action"] == "rewrite":
                    change["replacement"] = entry.get("replacement", "")
                changes[atom["id"]] = change
                resolved.append(atom["id"])
        if not resolved:
            return {"ok": False, "registered_atoms": 0, "problems": problems,
                    "next": (edit_guidance(self.state).accounting if context["policy"] == "shrink" else
                             "Correct the quoted source/source_page from candidates, then retry record_changes; no scripts needed."),
                    **shrink_note}
        validate_mapping(mapping, inspect_deck(self.path(context["original"]))["page_count"],
                         context["target_pages"], context["policy"], self._edit_mode())
        target = self.path(self.state["content_mapping"]["path"])
        atomic_json(target, mapping)
        self.set_content_map(str(target.relative_to(self.workspace)))
        return {"registered_atoms": len(set(resolved)), "complete": not problems, "problems": problems,
                "next": ("render_pptd (or check_edit_content) reports the current content and visual findings. "
                         + edit_guidance(self.state).accounting), **shrink_note}

    WILDCARD_LABEL_CHARS = 12

    def _expand_wildcards(self, entries, mapping, inv, problems) -> Any:
        """source '*' + source_page + omit -> that page's still-unaccounted images and short labels."""
        expanded, pending = [], None
        for entry in entries:
            if entry.get("source") not in ("*", "all"):
                expanded.append(entry)
                continue
            source_page = entry.get("source_page", entry.get("page"))
            if entry.get("action") != "omit" or source_page is None:
                problems.append({"source": entry.get("source"), "error": "source '*' needs action omit and the ORIGINAL source_page"})
                continue
            if pending is None:
                last = self.state.get("last_edit_pptx")
                if not last or not Path(last).exists():
                    problems.append({"source": "*", "error": "render_pptd the edited project first; '*' only covers lines missing from that render"})
                    pending = []
                else:
                    context = self.state["editing"]
                    report = _tools.compare_mapped(self.path(context["original"]), Path(last), context["policy"],
                                            context["target_pages"], mapping, self._edit_mode())
                    pending = report["issues"] + report.get("not_carried_over", [])
            ids = {i["id"] for i in pending if i.get("source_page") == source_page and i.get("id")
                   and i.get("code") in ("unaccounted_source_content", "unaccounted_source_image")}
            picked = [a for a in inv if a["id"] in ids and (a["kind"] == "image" or (
                a["kind"] == "text" and len(normalized(a["value"])) <= self.WILDCARD_LABEL_CHARS))]
            longer = [a["value"][:40] for a in inv if a["id"] in ids and a not in picked]
            if longer:
                problems.append({"source": "*", "source_page": source_page, "not_included": longer[:10],
                                 "error": ("The wildcard did not include these longer lines. " + edit_guidance(self.state).accounting
                                           if self.state["editing"]["policy"] == "shrink" else
                                           "These longer lines carry content: quote each (rewrite or omit with its own reason).")})
            expanded += [{"source": a["id"], "source_page": source_page, "action": "omit", "reason": entry["reason"]}
                         for a in picked]
        return expanded
