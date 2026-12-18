from __future__ import annotations

import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

from . import tools as _tools
from .edit_ops import (
    layout_provenance_issues,
)
from .pptd_backend.convert import convert_pptx
from .presentation import (
    access_date_issues,
    inspect_deck,
    layout_audit,
    render_deck,
)
from .render_checks import new_issues
from .storage import atomic_json, digest


class ToolRenderMixin:
    def _inspect(self, file) -> Any:
        report = inspect_deck(file)
        context = self.state.get("editing")
        if not context:
            # Creation: same rule as check_pptd — text-free decoration may bleed past the canvas;
            # text, tables and charts may not. Previously check passed but render failed here.
            for issue in report["issues"]:
                if issue.get("code") != "out_of_bounds":
                    continue
                obj = next((o for o in report["slides"][issue["page"] - 1]["objects"] if o["id"] == issue["shape"]), {})
                if not (obj.get("text") or "table" in obj or "chart" in obj):
                    issue.update(level="warning", reason="Decorative shape bleeds past the canvas; text-free, allowed")
            report["issues"].extend(access_date_issues(report, self.state.get("research_accesses") or []))
            report["ok"] = not any(i.get("level") != "warning" for i in report["issues"])
            return report
        original = self.path(context["original"])
        if digest(original) != context["sha256"]:
            raise ValueError("Registered original has changed")
        source = inspect_deck(original)
        policy = context.get("policy", "restyle")
        mapping = (self._mapping()["page_map"] if policy != "restyle" and self.state.get("content_mapping")
                   and report["sha256"] != source["sha256"] else None)
        allowances = {}
        # Pages built by assemble_pages also inherit their layout page's decoration (a contents page or a {like}
        # page has no mapped source but carries the same bleeding background circles).
        project = self.state.get("last_rendered_edit_project") or self.state.get("edit_project")
        layouts = (self.state.get("assembled_layouts") or {}).get(str(project)) if project else None
        for slide in report["slides"]:
            page = slide["page"]
            sources = ([int(p) for p, targets in mapping.items() if page in targets] if mapping is not None
                       else [page] if page <= source["page_count"] and
                       (policy == "restyle" or report["sha256"] == source["sha256"]) else [])
            if mapping is not None and layouts and page <= len(layouts) and layouts[page - 1] not in sources:
                sources.append(layouts[page - 1])
            allowances[page] = Counter(o["decoration_key"] for p in sources
                for o in source["slides"][p-1]["objects"] if "decoration_key" in o)
        # Match geometry and multiplicity on explicitly mapped source pages, not slide index.
        for issue in report["issues"]:
            if issue["code"] != "out_of_bounds":
                continue
            obj = next(o for o in report["slides"][issue["page"]-1]["objects"] if o["id"] == issue["shape"])
            if obj.get("text") or "table" in obj or "chart" in obj:
                continue
            key = obj.get("decoration_key")
            if key and allowances[issue["page"]][key] > 0:
                allowances[issue["page"]][key] -= 1
                issue.update(level="warning", reason="Unchanged source decoration")
        report["ok"] = not any(i.get("level") != "warning" for i in report["issues"])
        self._inspect_bounds_feedback(file, report)
        return report

    def _inspect_bounds_feedback(self, file, report) -> None:
        """Locate exported bounds failures without changing their severity or creation output.

        Tables can grow beyond their declared PPTD height. The exported shape name is the
        reliable element identity; shape IDs and the rounded inch coordinates are not.
        """
        problems = [i for i in report["issues"] if i.get("code") == "out_of_bounds"
                    and i.get("level") != "warning"]
        if not self.state.get("editing") or not problems:
            return
        from pptx import Presentation
        deck = Presentation(file)
        size = [deck.slide_width / 12700, deck.slide_height / 12700]
        shapes = {}
        def walk(items) -> Any:
            for shape in items:
                if str(shape.shape_type).startswith("GROUP"):
                    yield from walk(shape.shapes)
                else:
                    yield shape
        for number, slide in enumerate(deck.slides, 1):
            for shape in walk(slide.shapes):
                shapes[number, shape.shape_id] = shape

        exported = (self.state.get("export_revisions") or {}).get(report["sha256"], {})
        project = None
        if exported.get("project"):
            try:
                candidate = self.path(exported["project"])
                if exported.get("revision") == self._project_revision(candidate):
                    project = _tools.load_project(candidate)
            except (OSError, ValueError, yaml.YAMLError):
                pass  # A stale/missing project must not receive a patch for an older export.
        for issue in problems:
            page = issue.get("page")
            shape = shapes.get((page, issue.get("shape")))
            if shape is None:
                continue
            actual = [v / 12700 for v in (shape.left, shape.top, shape.width, shape.height)]
            x, y, w, h = actual
            issue.update(shape_name=shape.name, actual_bounds=[round(v, 3) for v in actual],
                         page_size_pt=[round(v, 3) for v in size],
                         overflow_pt={edge: round(max(0, value), 3) for edge, value in
                                      zip(("left", "top", "right", "bottom"),
                                          (-x, -y, x + w - size[0], y + h - size[1]))},
                         hint="Coordinates are points [x, y, width, height] in the exported PPTX. "
                              "Move/reflow this object inside the page, then render and check for overlaps.")
            match = re.fullmatch(r"PPTD:(.+):\d+", shape.name)
            if not project or not match or not isinstance(page, int) or not 1 <= page <= len(project.pages):
                issue["hint"] += " No current source mapping: render_pptd the current project before applying a source edit."
                continue
            _, page_file, data = project.pages[page - 1]
            elements = [e for e in data.get("elements", []) if isinstance(e, dict)
                        and str(e.get("elementId")) == match.group(1)]
            if len(elements) != 1 or len(elements[0].get("bounds", [])) != 4:
                continue
            element = elements[0]
            bounds = [float(v) for v in element["bounds"]]
            rel = str(page_file.relative_to(self.workspace))
            issue.update(file=rel, elementId=element["elementId"], bounds=bounds)
            # One element can render several native shapes (e.g. line segments). Move its
            # entire exported footprint so fixing one segment does not push another outside.
            siblings = [s for (p, _), s in shapes.items() if p == page
                        and re.fullmatch(r"PPTD:" + re.escape(match.group(1)) + r":\d+", s.name)]
            left = min(s.left / 12700 for s in siblings)
            top = min(s.top / 12700 for s in siblings)
            right = max((s.left + s.width) / 12700 for s in siblings)
            bottom = max((s.top + s.height) / 12700 for s in siblings)
            if shape.has_table and h > bounds[3] + .1:
                issue["hint"] += (" Table rows grew beyond the declared bounds height; reducing that height alone "
                                  "may not shrink the export. Move the table, widen columns or shorten/reflow its rows; "
                                  "keep the text readable.")
            if right - left <= size[0] - 2 and bottom - top <= size[1] - 2:
                dx = max(1 - left, min(0, size[0] - 1 - right))
                dy = max(1 - top, min(0, size[1] - 1 - bottom))
                shifted = [round(bounds[0] + dx, 3), round(bounds[1] + dy, 3), *bounds[2:]]
                issue["suggested_patch"] = {"path": rel, "updates": [
                    {"elementId": element["elementId"], "bounds": shifted}]}
                issue["hint"] += " suggested_patch translates the element with a 1pt page margin; check nearby objects before using it."
            else:
                issue["hint"] += " The exported object is larger than the page; reflow or split its contents before repositioning."

    def _register_render(self, result) -> Any:
        sha = result["sha256"]
        if result.get("overview"):
            result["overview_sha256"] = digest(Path(result["overview"]))
        current = self.state["reviews"].setdefault(sha, {})
        reused = []
        # Identical rendered page image => identical visual evidence, for edits and creation alike.
        # Creation previously re-reviewed every unchanged page after a one-page fix (v1.1 diagnosis P1).
        for item in result["pages"]:
            key = str(item["page"])
            if key in current:
                continue
            for previous_sha, previous in reversed(list(self.state["renders"].items())):
                match = next(((old, self.state["reviews"].get(previous_sha, {}).get(str(old["page"]), {}))
                              for old in previous["pages"] if old["sha256"] == item["sha256"] and
                              self.state["reviews"].get(previous_sha, {}).get(str(old["page"]), {}).get("verdict") == "pass" and
                              self.state["reviews"].get(previous_sha, {}).get(str(old["page"]), {}).get("page_image_sha256") == item["sha256"]), None)
                if match:
                    old, review = match
                    current[key] = {**review, "reused_from": previous_sha, "reused_from_page": old["page"]}
                    reused.append(item["page"])
                    break
        self.state["renders"][sha] = result
        result["review_status"] = {"reused_pages": reused, "pending_pages": [
            p["page"] for p in result["pages"] if current.get(str(p["page"]), {}).get("verdict") != "pass"]}
        return result

    def inspect_pptx(self, path) -> dict[str, Any]:
        file = self.path(path)
        report = self._inspect(file)
        target = self.path(f"reports/inspect-{report['sha256']}.json", write=True)
        atomic_json(target, report)
        return {"report": str(target), "page_count": report["page_count"],
                "structural_ok": report["ok"], "issues": report["issues"][:50],
                "sha256": report["sha256"]}

    def render_pptx(self, path) -> Any:
        file = self.path(path)
        result = render_deck(file, self.path("renders", write=True), timeout=min(120, max(0.01, self.deadline - time.monotonic())),
                             check_text_frames=bool(self.state.get("editing")))
        self._register_render(result)
        context = self.state.get("editing")
        if not context or digest(file) != context["sha256"]:
            layout = self._text_layout_feedback(result)
            if layout["blocking"]:
                result["attention"] = {"visible_text_blocking": layout["blocking"][:12]}
        return result

    def _original_page_images(self) -> list[Any]:
        """Page images of the ORIGINAL deck (rendered once, shared with the baseline text check)."""
        context = self.state.get("editing") or {}
        cached = self.state.get("renders", {}).get(context.get("sha256"))
        if not cached:
            cached = self._register_render(render_deck(self.path(context["original"]), self.path("renders", write=True),
                                                       timeout=min(120, max(0.01, self.deadline - time.monotonic())),
                                                       check_text_frames=True))
        return [str(Path(p["path"]).relative_to(self.workspace)) if Path(p["path"]).is_relative_to(self.workspace)
                else p["path"] for p in sorted(cached["pages"], key=lambda p: p["page"])]

    def _baseline_text_issues(self) -> Any:
        """Rendered text-layout issues of the ORIGINAL deck, so edits are not blamed for source quirks."""
        context = self.state.get("editing")
        if not context or context.get("approach") == "rebuild":
            return []
        cached = self.state.get("renders", {}).get(context["sha256"])
        if cached and "text_layout_issues" in cached and cached.get("text_frames_checked"):
            return cached["text_layout_issues"]
        rendered = render_deck(self.path(context["original"]), self.path("renders", write=True),
                               timeout=min(120, max(0.01, self.deadline - time.monotonic())), check_text_frames=True)
        self._register_render(rendered)
        return rendered.get("text_layout_issues", [])

    def _text_layout_feedback(self, rendered) -> dict[str, Any]:
        issues = [i for i in rendered.get("text_layout_issues", []) if i.get("code", "").startswith("text_outside")]
        fresh = new_issues(issues, self._baseline_text_issues())
        return {"blocking": [i for i in fresh if i.get("severity") == "block"],
                "minor": [i for i in fresh if i.get("severity") != "block"]}

    def _provenance(self, project) -> Any:
        context = self.state.get("editing")
        if not context or context.get("policy") != "expand":
            return []          # shrink pages are written freely in the deck's style (11-07)
        if len(_tools.load_project(project).pages) != context.get("target_pages"):
            return []          # e.g. rendering the plain import to look at it; only the deliverable is gated
        imported = self.path("source-import", write=True)
        if not (imported / "deck.pptd").exists():
            convert_pptx(self.path(context["original"]), imported)
        assembled = (self.state.get("assembled_layouts") or {}).get(str(Path(project).resolve())) or \
            (self.state.get("assembled_layouts") or {}).get(str(project))
        return layout_provenance_issues(project, imported, assembled)

    def _flow_issues(self, project_path) -> Any:
        """Edit mode, any approach: arrows must start and end on boxes, not run through other boxes, not be
        stubs, and step boxes must not overlap (opt26c/opt28 flow_restyle). Lines drawn with `connect` satisfy the
        arrow rules by construction."""
        if not self.state.get("editing"):
            return []
        from .flow_checks import connector_issues, node_overlap_issues
        try:
            project = _tools.load_project(project_path)
        except Exception:  # noqa: BLE001 - the PPTD check reports broken projects
            return []
        # Pages edited by shell scripts never passed through write_file/patch_pptd (opt30 flow_restyle: 42 shell
        # edits, connect lines left unrouted with hand bounds). Route them here so every path is covered.
        from .flow_route import auto_connect
        size = tuple(project.manifest.get("size") or (960, 540))
        rerouted = False
        for _, page_file, data in project.pages:
            if isinstance(data, dict):
                snapped = auto_connect(data, size)
                if snapped:
                    page_file.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000),
                                         encoding="utf-8")
                    rel = str(page_file.relative_to(self.workspace)) if page_file.is_relative_to(self.workspace) else str(page_file)
                    self.state.setdefault("auto_connected", {}).setdefault(rel, []).extend(snapped)
            if isinstance(data, dict) and any(isinstance(e, dict) and isinstance(e.get("connect"), dict)
                                              for e in data.get("elements") or []):
                try:
                    self._route_page_file(page_file)
                except ValueError as exc:
                    rel = page_file.relative_to(self.workspace) if page_file.is_relative_to(self.workspace) else page_file
                    return [{"code": "connector_error", "file": str(rel), "hint": str(exc)[:400]}]
                (self.state.get("connector_notes") or {}).pop(str(page_file), None)
                rerouted = True
        if rerouted:
            project = _tools.load_project(project_path)
        size = tuple(project.manifest.get("size") or (960, 540))
        issues = []
        for number, (_, page_file, data) in enumerate(project.pages, 1):
            if not isinstance(data, dict):
                continue
            rel = str(page_file.relative_to(self.workspace)) if page_file.is_relative_to(self.workspace) else str(page_file)
            issues += connector_issues(data, number, size, rel) + node_overlap_issues(data, number, size, rel)
        return issues

    FLOW_NEXT = ("Do not hand-fix points/bounds/viewBox. Replace each listed arrow with a connect line: patch_pptd "
                 "updates [{elementId: <line>, connect: {from: <source box id>, to: <target box id>, label: '是'}}] "
                 "(issue.fix suggests from/to from the nearest boxes; correct it if the flow says otherwise; optional "
                 "fromSide/toSide: left|right|top|bottom). The runtime draws it edge to edge around other boxes and "
                 "re-draws when boxes move. Keep 20pt+ gaps between boxes.")

    def render_pptd(self, path) -> Any:
        file = self.path(path)
        typography = self._pack_typography(file)
        tables = self._repair_project_tables(path)
        flow = self._flow_issues(_tools.load_project(file).root)
        snapped_note = self._auto_connected_note()
        context = self.state.get("editing")
        if context:
            project = _tools.load_project(file)
            if len(project.pages) == context.get("target_pages"):
                self.state["last_rendered_edit_project"] = str(project.root)
        result = _tools.render_pptd_project(file, self.path("renders/pptd", write=True), editing=self._editing_checks(),
                                     page_labels_only=True)
        if not result.get("ok"):
            if "check" in result:
                check = result["check"]
                target = self.path("reports/pptd-check.json", write=True)
                atomic_json(target, check)
                result["check"] = {**check, "report": str(target), "issues": self._with_page_files(sorted(
                    check.get("issues", []), key=lambda i: i.get("level") != "error")[:12], file)}
            if typography:
                result["typography"] = typography
            return result
        pptx = Path(result["pptx"])
        if context:
            self.state["last_edit_pptx"] = str(pptx)
            project_dir = _tools.load_project(file).root
            self.state.setdefault("export_revisions", {})[digest(pptx)] = {
                "project": str(project_dir), "revision": self._project_revision(project_dir),
                "shared_revision": self._project_revision(project_dir, include_pages=False),
                "pages": {str(p): digest(p) for _, p, _ in _tools.load_project(project_dir).pages if p.exists()}}
        inspected = self._inspect(pptx)
        if not inspected["ok"]:
            failure = {"ok": False, "stage": "pptx_inspect", "inspect": inspected}
            if context:
                issues = [i for i in inspected["issues"] if i.get("level") != "warning"]
                failure.update(issues=issues, issue_count=len(issues), deliver_blocked_by=["pptx_inspect"])
            return failure
        rendered = render_deck(pptx, self.path("renders", write=True), timeout=min(120, max(0.01, self.deadline - time.monotonic())),
                               check_text_frames=bool(self.state.get("editing")), keep_pdf=bool(self.state.get("editing")))
        self._register_render(rendered)
        layout = self._text_layout_feedback(rendered)
        self.state.setdefault("provenance_ok", []).append(rendered["sha256"])
        attention_codes = {"title_count_mismatch", "toc_position", "toc_body_mismatch"}
        attention = [{"page": i.get("page"), "code": i["code"], "detail": i.get("detail")}
                     for i in result.get("check", {}).get("issues", [])
                     if i.get("code") in attention_codes or str(i.get("code", "")).startswith("stage_")]
        if layout["blocking"] or layout["minor"] or attention or flow:
            result["attention"] = {
                **({"visible_text_hints": self._with_page_files(layout["blocking"][:12], file)} if layout["blocking"] else {}),
                **({"visible_text_minor": self._with_page_files(layout["minor"][:8], file)} if layout["minor"] else {}),
                **({"consistency": self._with_page_files(attention, file)} if attention else {}),
                **({"flow_hints": flow[:12]} if flow else {}),
                "note": "Advisory visual/consistency cues. Inspect the actual rendered PNGs with view_image and fix any real visual or factual defects.",
            }
        result["pptx_inspect"] = {"ok": inspected["ok"], "page_count": inspected["page_count"], "issues": inspected["issues"]}
        result["render"] = rendered
        rounds = self.state.get("render_rounds", 0) + 1
        self.state["render_rounds"] = rounds
        result["render_round"] = rounds
        if rounds == 2:
            result["efficiency_note"] = (
                "Render round 2: view overview.png + ONLY modified pages in ONE parallel view_image batch. "
                "If no real overlap/clipping/contrast/chart/TOC/factual defect remains, call record_review and deliver now."
            )
        elif rounds >= 3:
            result["efficiency_note"] = (
                f"Render round {rounds}: visual polish budget reached. Do NOT keep micro-tweaking minor margins/spacing. "
                "Batch-inspect modified pages, fix only glaring defects if any, then immediately call record_review and deliver."
            )
        context = self.state.get("editing")
        if context:
            if context.get("policy") == "restyle" or self.state.get("content_mapping"):
                try:
                    result["content_check"] = self._content_feedback(self._preservation(pptx), pptx)
                except Exception:  # noqa: BLE001 - a broken audit must not hide the rendered pages
                    pass
            else:
                # Free-form rebuild without destinations: say so early instead of discovering at delivery.
                result["content_check"] = {
                    "ok": False, "pending": "set_content_map",
                    "next": "Register every original page's destination with set_content_map (identity for same-page "
                            "rewrites), then re-render. Delivery refuses unmapped rebuilds: original content must have "
                            "an audited destination, and user-authorized cuts/rewrites need record_changes."}
            if context.get("policy") == "restyle":
                result["layout_audit"] = {"original": layout_audit(self.path(context["original"])), "current": layout_audit(pptx)}
        check = result.get("check", {})
        atomic_json(self.path("reports/pptd-check.json", write=True), check)
        result["check"] = {k: check.get(k) for k in ("ok", "errors", "warnings")}
        result["check"]["report"] = str(self.path("reports/pptd-check.json"))
        result.update(snapped_note)
        result.update(tables)
        if typography:
            result["typography"] = typography
        return result

    def _look_at_written_pages(self, path, result) -> None:
        """Shrink, after checks pass (11-10): facts about type on the merged pages - characters below 12pt, body
        text at several sizes on one page - with the full-size image of just those pages. Advisory: the model
        decides; the generic 'view every page' step cost 11-16 turns in opt54c, so no facts -> no prompt."""
        from . import fit_text
        acceptance, render = result.get("acceptance"), result.get("render") or {}
        source = self.state.get("assemble_source")
        if not acceptance or not source or acceptance.get("optional_rounds_after_pass", 0) > 0:
            return
        try:
            _, pages = fit_text.load_pages(_tools.load_project(self.path(path)).root)
            notes = fit_text.type_notes(pages, fit_text.load_pages(Path(source))[1])
        except Exception:  # noqa: BLE001
            return
        notes += self._fitted_table_notes(result)
        if not notes:
            return
        images = {item["page"]: item["path"] for item in render.get("pages") or []}
        merged = {}
        for note in notes:
            merged.setdefault(note["page"], {"page": note["page"]}).update(note)
        acceptance["type_notes"] = [{**n, **({"image": images[n["page"]]} if n["page"] in images else {})}
                                    for n in sorted(merged.values(), key=lambda n: n["page"])]
        acceptance["next"] = ("Checks pass. type_notes lists what was measured on some merged pages (text below 12pt, "
                              "body text at several sizes on one page, tables shrunk to fit). Look at those pages and "
                              "decide whether to cut or re-lay them out; then record the review and deliver.")

    def _fitted_table_notes(self, result) -> Any:
        """fit: auto tables that the renderer had to set below the readable body size (they fit only by shrinking)."""
        pptx = Path(result.get("pptx") or "")
        if not pptx.exists():
            return []
        try:
            from pptx import Presentation
            notes = []
            for n, slide in enumerate(Presentation(pptx).slides, 1):
                small = 0
                for shape in slide.shapes:
                    if getattr(shape, "has_table", False) and shape.has_table:
                        for row in shape.table.rows:
                            for cell in row.cells:
                                for paragraph in cell.text_frame.paragraphs:
                                    for run in paragraph.runs:
                                        if run.text.strip() and run.font.size and run.font.size.pt < 12:
                                            small += len(run.text.strip())
                if small >= 20:
                    notes.append({"page": n, "table_characters_below_12pt": small})
            return notes
        except Exception:  # noqa: BLE001
            return []

    def _fit_text(self, path, result) -> Any:
        """Shrink polish after a render that passes every check: enlarge text in half-empty frames (fit_text.py),
        verify on the next render, step back or restore families that now overflow. No model turn."""
        from . import fit_text
        from .render_checks import rendered_lines
        source = self.state.get("assemble_source")
        pdf = (result.get("render") or {}).get("pdf")
        if not source or not pdf or not Path(pdf).exists():
            return result
        try:
            files, pages = fit_text.load_pages(_tools.load_project(self.path(path)).root)
            _, originals = fit_text.load_pages(Path(source))
            lines = rendered_lines(Path(pdf))
            plan = fit_text.plan_growth(pages, lines, originals)
        except Exception:  # noqa: BLE001 - polish must never break a passing render
            return result
        if not plan:
            return result
        before = fit_text.measure(pages, lines)
        previous = fit_text.apply(files, {k: (lambda c, f=f: fit_text._scale(c, f)) for k, f in plan.items()})
        ready, accepted = self.state.get("ready_renders", 0), result["acceptance"]
        self.state["fitting_text"] = True
        try:
            current, restored = None, []
            for attempt in range(3):
                current = self.render_pptd(path)
                pdf = (current.get("render") or {}).get("pdf")
                after = fit_text.measure(fit_text.load_pages(_tools.load_project(self.path(path)).root)[1],
                                         rendered_lines(Path(pdf))) if pdf else {}
                bad = fit_text.overflowing(after, plan)
                broken = not current.get("acceptance")
                if not bad and not broken:
                    break
                if broken or attempt == 2:          # restore every enlarged frame that is still a problem
                    keys = list(plan) if broken else sorted({k for b in bad for k in fit_text.family_of(b, plan, before)})
                    fit_text.apply(files, {k: (lambda c, old=previous[k]: (c.clear(), c.update(old))) for k in keys
                                           if k in previous})
                    restored += keys
                    for k in keys:
                        plan.pop(k, None)
                    current = self.render_pptd(path)
                    break
                family = sorted({k for b in bad for k in fit_text.family_of(b, plan, before)})
                floor_restored = fit_text.backoff(files, previous, family)
                restored += floor_restored
                for key in floor_restored:
                    plan.pop(key, None)
        finally:
            self.state.pop("fitting_text", None)
            self.state["ready_renders"] = ready
        if not current or not current.get("acceptance"):
            return current or result
        pdf = (current.get("render") or {}).get("pdf")
        after = fit_text.measure(fit_text.load_pages(_tools.load_project(self.path(path)).root)[1], rendered_lines(Path(pdf)))
        current["acceptance"] = accepted
        current["text_fit"] = {
            "enlarged": fit_text.summary(before, after, plan)[:24],
            **({"restored": len(restored)} if restored else {}),
            "note": (("The listed text enlargements were verified on this render. Rejected page families were "
                      "restored to their original sizes. " if plan else
                      "The attempted enlargement did not fit; all affected text was restored to its original size. ")
                     + "The page files were rewritten, so read_file a page before edit_file on it. "
                     "Keep these sizes unless something looks wrong on the page images.")}
        return current

    def _with_page_files(self, issues, project_path) -> Any:
        """Edit mode: name the page FILE next to the page number so a finding is never applied to the wrong page
        (opt23d e14 fixed output pages 4/8 for findings on 6/14). Creation output is left unchanged."""
        if not self.state.get("editing") or not issues:
            return issues
        try:
            loaded = _tools.load_project(project_path)
            pages = {n: str(p.relative_to(self.workspace)) for n, (_, p, _) in enumerate(loaded.pages, 1)}
            bounds = {(n, str(e.get("elementId"))): e.get("bounds") for n, (_, _, data) in enumerate(loaded.pages, 1)
                      if isinstance(data, dict) for e in data.get("elements") or [] if isinstance(e, dict)}
        except Exception:  # noqa: BLE001
            return issues
        out = []
        for issue in issues:
            page = issue.get("page") if isinstance(issue, dict) else None
            item = {**issue, "file": pages[page]} if isinstance(page, int) and page in pages else issue
            if isinstance(item, dict) and item.get("code") == "text_occlusion" and isinstance(page, int):
                # opt55 cafe12: 15 fix turns were mostly shell greps for the two elements' bounds; name both.
                ids = re.findall(r"「([^」]+)」", str(item.get("detail", "")))
                found = {i: bounds.get((page, i)) for i in ids if bounds.get((page, i))}
                if found:
                    item = {**item, "bounds": found}
            out.append(item)
        return out

    def _acceptance_signal(self, result, layout) -> None:
        """Expand/shrink/rewrite: say when the checkable work is done and count rounds after that, so the model
        stops polishing without a concrete defect (opt24: extra render/look rounds). Advisory, not a gate."""
        content = result.get("content_check") or {}
        content_ok = bool(content.get("ok"))
        if not (content_ok and not layout["blocking"] and result.get("check", {}).get("errors", 0) == 0):
            self.state["ready_renders"] = 0
            # The top-level ok only means the export worked. 1.7 cafe_shrink read "ok, blocking 0" as done and
            # tried to record reviews four times while two pages were still over the density limit.
            blockers = [f"{i.get('code')} on OUTPUT page {i.get('output_page')}"
                        for i in content.get("output_page_issues") or []]
            by_source = content.get("issues_by_source_page") or {}
            if by_source:
                codes = sorted({str(i.get("code")) for i in content.get("issues") or []})
                blockers.append(f"{sum(by_source.values())} content issue(s) {codes} on ORIGINAL pages "
                                f"{sorted(by_source, key=int)}")
            if layout["blocking"]:
                blockers.append(f"{len(layout['blocking'])} rendered text line(s) off their frame/page (attention)")
            if blockers:
                result["deliver_blocked_by"] = {"issues": blockers,
                                                "next": "Fix these first: deliver refuses while they remain. Register "
                                                        "user-authorized changes with record_changes instead of dropping "
                                                        "content, then re-render before recording reviews."}
            return
        self.state["ready_renders"] = self.state.get("ready_renders", 0) + 1
        extra = self.state["ready_renders"] - 1
        status = result.get("review_status") or (result.get("render") or {}).get("review_status") or {}
        pending = status.get("pending_pages")
        result["acceptance"] = {
            "content_and_layout_checks_pass": True, "optional_rounds_after_pass": extra,
            "next": ("Checks pass. Record the overview review for pending pages"
                     + ("" if (self.state.get("editing") or {}).get("policy") == "shrink" else ", review_content")
                     + ", then deliver. "
                     "Only change pages again for a concrete visible defect."
                     if extra < 2 else
                     f"Checks have passed on {extra + 1} consecutive renders. Deliver now unless you can name a concrete "
                     "visible defect (missing text, overlap, unreadable)."),
            **({"pending_review_pages": pending} if pending else {})}
