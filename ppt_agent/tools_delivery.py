from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

import yaml
from PIL import Image

from . import tools as _tools
from .cover_design import enabled as free_cover_enabled
from .cover_design import prepare_cover
from .deck_init import init_deck
from .edit_ops import (
    rebuild_assets,
)
from .generation import select_generation
from .merge import merge_pages
from .page_data import (
    _dump_plain,
)
from .pptd_backend.convert import convert_pptx
from .presentation import (
    compare_untouched,
    inspect_deck,
    render_deck,
)
from .storage import atomic_json, digest
from .style_packs import enabled_packs, init_pack_deck, load_pack


class ToolDeliveryMixin:
    def init_deck(self, path, title, pages, pptx_is_reference_only=False, style=None, theme=None, palette=None) -> Any:
        target = self.path(path, write=True)
        parked = None
        if target.is_dir() and {p.name for p in target.iterdir()} == {"media"}:
            # Research saves images into <deck>/media before planning (opt40: every research run hit
            # "target must be a new or empty directory"). Build the deck, then put the images back.
            parked = target.parent / f".{target.name}-media-{time.time_ns()}"
            (target / "media").rename(parked)
        try:
            result = self._init_deck(path, title, pages, pptx_is_reference_only, style, theme, palette)
        finally:
            if parked is not None:
                target.mkdir(parents=True, exist_ok=True)
                if (target / "media").exists():
                    for item in parked.iterdir():
                        if not (target / "media" / item.name).exists():
                            item.rename(target / "media" / item.name)
                    shutil.rmtree(parked, ignore_errors=True)
                else:
                    parked.rename(target / "media")
        if free_cover_enabled(self.state):
            prepare_cover(target, result)
            if result.get("cover_design"):
                relative = self.path(result["cover_design"]["file"]).relative_to(self.workspace).as_posix()
                files = self.state.setdefault("cover_design_files", [])
                if relative not in files:
                    files.append(relative)
        if style and not self.state.get("editing"):           # after media is back in place
            unassigned = self._unassigned_images(result, style)
            if unassigned:
                result["images_unassigned"] = unassigned
        return result

    def _remember_saved_image(self, relative) -> None:
        saved = self.state.setdefault("saved_images", [])
        if relative not in saved:
            saved.append(relative)

    def _unassigned_images(self, result, style) -> Any:
        """Reminder only: images were downloaded for this deck but the chosen layouts hold no picture
        (opt61 c3: plan named candidates 1/2/4/6, then ten text-only layouts; the deck shipped without images)."""
        saved = [p for p in self.state.get("saved_images", []) if (self.workspace / p).is_file()]
        if not saved:
            return None
        if any(str(v).startswith("image:") for page in result.get("pages", []) for v in (page.get("slots") or {}).values()):
            return None
        pack = load_pack(style)
        picture_layouts = [name for name, spec in pack["layouts"].items()
                           if "elementType: image" in (pack["root"] / "pages" / spec["file"]).read_text(encoding="utf-8")]
        return {"saved": saved[:12], "picture_layouts": picture_layouts,
                "note": (f"{len(saved)} image(s) were saved for this deck, but none of the planned layouts has a picture "
                         f"slot, so as planned the deck will have no pictures. If some of them fit (see your notes), put "
                         f"them on a page: re-run init_deck with a picture layout ({', '.join(picture_layouts)}) for those "
                         f"pages, or add an image element (src: {saved[0]}) to a free page. Label scene photos as "
                         f"illustrative. If none fits, keep the plan.")}

    def _init_deck(self, path, title, pages, pptx_is_reference_only=False, style=None, theme=None, palette=None) -> Any:
        context = self.state.get("editing")
        if context and pptx_is_reference_only:
            raise ValueError("Editing is already configured for this uploaded PPTX; omit pptx_is_reference_only.")
        if context and context.get("policy") == "restyle" and context.get("approach") == "keep_layout":
            raise ValueError("keep_layout restyle edits original pages in place; work from import_pptx or switch approach='rebuild'.")
        if style:
            if not context and self.state.get("inputs") and any(str(i).lower().endswith(".pptx") for i in self.state["inputs"]) \
                    and not pptx_is_reference_only:
                raise ValueError("An uploaded PPTX is the deck to edit unless you set pptx_is_reference_only; "
                                 "call configure_edit first if modifying the uploaded deck.")
            result = init_pack_deck(self.path(path, write=True), title, pages, style, theme, display_path=path,
                                    palette=palette)
            if not context:
                select_generation(self.workspace, self.state, self.path(path), theme=result["theme"])
            self.state["deck_plan"] = {
                "path": path, "title": title, "style": style, "theme": result.get("theme"),
                "has_dividers": any(p.get("type") == "divider" for p in pages),
                "pages": [{"page": i, "type": p.get("type"), "title": p.get("title"),
                           **({"visual": p["visual"]} if p.get("visual") else {})}
                          for i, p in enumerate(pages, 1)],
            }
            return result
        if theme or palette or any(p.get(k) for p in pages for k in ("layout",)):
            raise ValueError("palette, theme and pages[].layout require style='<enabled theme id>'. "
                             "Choose a matching enabled theme skill, call read_skill('ppt-maker', 'styles/<id>/style.md') "
                             "and references/aesthetics.md, then retry with style.")
        if context and context.get("policy") == "restyle" and context.get("approach") == "rebuild":
            original = self.path(context["original"])
            count = inspect_deck(original)["page_count"]
            if len(pages) != count:
                raise ValueError(f"Rebuild keeps the page count: plan exactly {count} pages, page i = original page i")
            imported = self.path("source-import", write=True)
            if not (imported / "deck.pptd").exists():
                convert_pptx(original, imported)
            result = init_deck(self.path(path, write=True), title, pages, display_path=path, require_bookends=False)
            built = yaml.safe_load((self.path(path) / "deck.pptd").read_text(encoding="utf-8"))
            for plan, relative in zip(pages, built["pages"]):
                if plan.get("type") != "toc":
                    continue
                page_file = self.path(path) / relative
                page_data = yaml.safe_load(page_file.read_text(encoding="utf-8"))
                page_data["elements"] = [element for element in page_data.get("elements", [])
                                         if not re.fullmatch(r"badge-\d+(?:-num)?", str(element.get("elementId", "")))]
                page_file.write_text(yaml.safe_dump(page_data, allow_unicode=True, sort_keys=False, width=1000),
                                     encoding="utf-8")
            result["original_pages"] = rebuild_assets(imported, self.path(path), built["pages"])
            result["rebuild_rules"] = ("Preserve original visible facts, figures, tables, charts, photos (media/) and notes. "
                                       "Design clean layouts freely; use connect lines for flowcharts (never flatten branches). "
                                       "Use read_pptd(path, page) to inspect exact source text, then render and inspect visually.")
            result["original_pages"] = [{"page": p["page"],
                                          "text_characters": sum(len(t["text"]) for t in p["original_texts"]),
                                          "images": len(p["original_images"]),
                                          **({"original_diagram": p["original_diagram"]} if p.get("original_diagram") else {})}
                                         for p in result["original_pages"]]
            result["pages"] = [{**{k: v for k, v in p.items() if k != "slots"},
                                "slot_ids": list(p["slots"])} for p in result["pages"]]
            self.state["deck_plan"] = {"path": path, "title": title, "pages": pages, "rebuild": True}
            return result
        if context:
            # Expand / shrink / rewrite / restyle may freely initialize a fresh PPTD project if preferred.
            result = init_deck(self.path(path, write=True), title, pages, display_path=path, require_bookends=False)
            self.state["deck_plan"] = {"path": path, "title": title, "pages": pages}
            return result
        uploaded = [p for p in self.state.get("inputs", []) if str(p).lower().endswith(".pptx")]
        if uploaded and not pptx_is_reference_only:
            raise ValueError(
                f"The user uploaded {uploaded}. If they want that deck changed (restyle, expand, shrink, rewrite, "
                "edit pages), call configure_edit and import_pptx first so original content and visuals are accessible. "
                "Only if the PPTX is merely a style/template reference for a brand-new deck, call init_deck again with "
                "pptx_is_reference_only=true.")
        result = init_deck(self.path(path, write=True), title, pages, display_path=path)
        self.state["deck_plan"] = {
            "path": path, "title": title,
            "has_dividers": any(p.get("type") == "divider" for p in pages),
            "pages": [{"page": i, "type": p.get("type"), "title": p.get("title")} for i, p in enumerate(pages, 1)],
        }
        self.state["deck_plan"] = {"path": path, "title": title, "pages": pages}
        if enabled_packs() or self.state.get("generation") or self.state.get("style_pack"):
            select_generation(self.workspace, self.state, self.path(path))
        return result

    def import_pptx(self, path, output) -> Any:
        target = self.path(output, write=True)
        if target.exists() and any(target.iterdir()):
            raise ValueError("Import output directory must be new or empty")
        result = convert_pptx(self.path(path), target)
        if (self.state.get("editing") or {}).get("policy") == "shrink":
            # 11-09: tables become one table style + a text grid with fit: auto (table_compact): 397 -> 37 lines
            # for a 5x3 table, font sized to the frame by the renderer. Shrink only for now.
            from .table_compact import compact_page
            compacted = 0
            for page_file in sorted((target / "pages").glob("*.page")):
                data = yaml.safe_load(page_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and any(isinstance(e, dict) and e.get("elementType") == "table"
                                                  for e in data.get("elements") or []):
                    page_file.write_text(_dump_plain(compact_page(data)), encoding="utf-8")
                    compacted += 1
            if compacted:
                result["tables"] = ("Tables are stored compact: rows of {text} cells, one table style "
                                    "(cellStyle / firstRowStyle / bodyStyles) and fit: auto - the renderer picks one "
                                    "font size and the row heights from the table's bounds. Do not add fontSize or "
                                    "rowHeights; to change size, change bounds or cut rows.")
        if self.state.get("editing"):
            # Export before any agent modifications: detect importer/renderer mismatch early.
            baseline = _tools.render_pptd_project(target, target / "baseline", editing=True, page_labels_only=True)
            result["baseline_export"] = {k: baseline.get(k) for k in ("ok", "pptx", "stage")}
            if not baseline.get("ok"):
                atomic_json(target / "baseline-check.json", baseline)
                result["baseline_export"]["report"] = str(target / "baseline-check.json")
            if baseline.get("ok"):
                result["baseline_content_check"] = self.compare_pptx_content(path, baseline["pptx"])
                if self.config.vision:
                    visuals = {}
                    for label, pptx in (("original", self.path(path)), ("converted", Path(baseline["pptx"]))):
                        rendered = self._register_render(render_deck(pptx, self.path("renders", write=True),
                            timeout=min(120, max(.01, self.deadline - time.monotonic())), check_text_frames=True))
                        visuals[label] = {"overview": rendered["overview"], "manifest": str(Path(rendered["overview"]).parent / "manifest.json")}
                    result["baseline_visuals"] = visuals
                    if len(self.state["queued_images"]) <= 6:
                        for visual in visuals.values():
                            self.view_image(visual["overview"])
                        result["baseline_overviews_attached_for_next_call"] = True
            result["baseline_instruction"] = "Inspect source and converted overview before editing; repair conversion loss from source. Do not redesign to hide it."
        return result

    def merge_pptx_pages(self, original, replacement, pages, output) -> Any:
        return merge_pages(self.path(original), self.path(replacement), pages, self.path(output, write=True))

    def view_image(self, path) -> dict[str, Any]:
        if not self.config.vision:
            raise ValueError("Image input disabled (--skip-visual-qa)")
        file = self.path(path)
        if file.stat().st_size > 12_000_000:
            raise ValueError("Image exceeds 12 MB; resize it for inspection")
        with Image.open(file) as image:
            if image.format not in {"PNG", "JPEG", "WEBP"}:
                raise ValueError("Supported image formats: PNG, JPEG, WebP")
            dimensions = list(image.size)
        attachment = {"type": "local_image", "path": str(file), "sha256": digest(file)}
        if attachment not in self.state["queued_images"]:
            if len(self.state["queued_images"]) >= 8:
                raise ValueError("Up to eight images per model turn; review this batch before loading more")
            self.state["queued_images"].append(attachment)
        return {"path": str(file), "dimensions": dimensions, "attached_for_next_call": True}

    def record_review(self, pptx, pages, verdict, findings, mode="full_page") -> dict[str, Any]:
        file = self.path(pptx)
        sha = digest(file)
        render = self.state["renders"].get(sha)
        if not render:
            raise ValueError("Render this exact PPTX version first")
        mapping = {item["page"]: item for item in render["pages"]}
        if mode == "overview":
            if not self.state.get("editing"):
                raise ValueError("Overview review is enabled only for configured edits; creation requires full-page review")
            overview = render.get("overview")
            expected = render.get("overview_sha256")
            if not overview or not expected or self.state["seen_images"].get(overview) != expected or digest(Path(overview)) != expected:
                raise ValueError("View this render's current overview in a model response before recording overview review")
        for page in pages:
            item = mapping.get(page)
            if not item or digest(Path(item["path"])) != item["sha256"]:
                raise ValueError(f"Invalid page image: {page}")
        # A page image whose exact bytes the model already saw (in any render version) is seen: re-viewing
        # identical pixels adds nothing (opt50 k04: three refusals after a re-render left most pages unchanged).
        seen_bytes = set(self.state["seen_images"].values())
        unseen = [p for p in pages if mode == "full_page"
                  and self.state["seen_images"].get(mapping[p]["path"]) != mapping[p]["sha256"]
                  and mapping[p]["sha256"] not in seen_bytes]
        if unseen and self.state.get("editing"):
            # Name every unseen page and its image at once (1.7 cafe_shrink: five refusals, one page at a time).
            raise ValueError(f"Pages {unseen} of this version have not been viewed. view_image these in one turn, then "
                             f"record_review again: {[mapping[p]['path'] for p in unseen]}. Or record mode=overview "
                             f"after viewing the current overview: {render.get('overview')}")
        if unseen:
            raise ValueError(f"Pages {unseen} of this version have not been sent as full-page images. view_image these "
                             f"(up to eight per turn), then record_review again: {[mapping[p]['path'] for p in unseen]}")
        reviews = self.state["reviews"].setdefault(sha, {})
        for page in pages:
            reviews[str(page)] = {"verdict": verdict, "findings": findings, "mode": mode,
                                   "page_image_sha256": mapping[page]["sha256"]}
        return {"sha256": sha, "pages": pages, "verdict": verdict, "mode": mode}

    def deliver(self, pptx, sources, summary, limitations) -> Any:
        file = self.path(pptx)
        if not file.is_file():
            latest = self.workspace / "renders" / "pptd" / "deck.pptx"
            hint = (f" The latest render_pptd output is {latest.relative_to(self.workspace)}; deliver that path directly "
                    "(no copy needed).") if latest.is_file() else ""
            raise ValueError(f"No such file in the workspace: {pptx}.{hint}")
        if file.suffix.lower() != ".pptx":
            raise ValueError("pptx must name a .pptx file")
        report = self._inspect(file)
        if not report["page_count"] or not report["ok"]:
            raise ValueError(f"Structural checks failed: {report['issues']}")
        scope = self.state.get("edit_scope")
        comparison = None
        if scope:
            original = self.workspace / scope["original"]
            if digest(original) != scope["sha256"]:
                raise ValueError("Original input changed; scope verification cannot proceed")
            if any(p > report["page_count"] for p in scope["pages"]):
                raise ValueError("Edit page outside deck")
            comparison = compare_untouched(original, file, scope["pages"])
            if not comparison["ok"]:
                raise ValueError(f"Edit scope violated: {comparison}")
        required = scope["pages"] if scope else list(range(1, report["page_count"] + 1))
        context = self.state.get("editing")
        preservation = None
        if context:
            # 2026-11-26: preservation is a delivery GATE again (1.13 behavior), not an advisory note.
            # restyle keeps every original line unless the user authorized a change (record_changes);
            # expand/shrink/rewrite need registered page destinations (set_content_map), including
            # free-form rebuilds, so original content always has an audited destination.
            preservation = self._preservation(file)
            if not preservation["ok"]:
                raise ValueError(
                    f"Content preservation failed: {json.dumps((preservation.get('issues') or [])[:6], ensure_ascii=False)}; "
                    f"report={preservation.get('report')}. Restore the missing original content, or register "
                    "user-authorized rewrites/omissions with record_changes (exact source quote + reason). "
                    "Free-form rebuilds must register page destinations with set_content_map first.")
        if self.config.vision:
            reviews = self.state["reviews"].get(report["sha256"], {})
            missing = [p for p in required if reviews.get(str(p), {}).get("verdict") != "pass"]
            if missing:
                raise ValueError(f"Missing current pass reviews: {missing}. Visually inspect the rendered slides with view_image and call record_review before deliver.")
        else:
            limitations = [*limitations, "Image-based visual QA was explicitly skipped."]
        source_paths = [str(self.path(p)) for p in sources]
        ignored = [p for p in source_paths if not Path(p).exists()]
        source_paths = [p for p in source_paths if Path(p).exists()]
        if not any(Path(p).is_dir() and any(Path(p).glob("*.pptd")) for p in source_paths):
            # The deliverable's own project is the useful source; find it instead of failing on a path typo
            # (v1.3 edit replays: several deliver attempts lost to source path errors).
            projects = sorted((p.parent for p in self.workspace.rglob("*.pptd") if ".ppt-agent" not in p.parts
                               and "source-import" not in p.parts), key=lambda d: max(f.stat().st_mtime for f in d.rglob("*")))
            if projects:
                source_paths.append(str(projects[-1]))
        if not source_paths:
            raise ValueError("No existing source path; include the PPTD project directory")
        if ignored:
            limitations = [*limitations, f"Ignored non-existent source paths: {ignored}"]
        delivery = {"status": "completed" if self.config.vision else "completed_without_visual_qa",
                    "pptx": str(file), "sha256": report["sha256"], "page_count": report["page_count"],
                    "overview": self.state["renders"].get(report["sha256"], {}).get("overview"),
                    "sources": source_paths, "summary": summary, "limitations": limitations,
                    "visual_qa": "model self-review" if self.config.vision else "skipped",
                    "edit_scope_check": comparison, "content_preservation": preservation,
                    "content_review": self.state.get("content_review"),
                    "review_policy": "overview-first with unchanged-page evidence reuse" if context else "full-page"}
        atomic_json(self.path("delivery.json", write=True), delivery)
        self.state["delivery"] = delivery
        self.state["status"] = delivery["status"]
        return delivery
