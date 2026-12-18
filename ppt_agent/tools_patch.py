from __future__ import annotations

import copy
import json
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import yaml

from . import tools as _tools
from .content_map import _is_page_number as is_page_number
from .content_map import _number_text as number_text
from .content_map import (
    data_numbers,
    inventory,
    normalized,
)
from .edit_ops import replace_rich_text
from .generation import is_pack_page, select_generation
from .page_data import GEOMETRY_NOTE, TABLE_KEY_ALIASES, _element_brief, _element_text, _normalize_table_update
from .pptd import check as check_pptd_project
from .presentation import inspect_deck
from .storage import atomic_json
from .style_packs import enabled_packs, normalize_project_typography


def _deep_merge_dict(target: dict[str, Any], values: dict[str, Any]) -> None:
    for key, value in values.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge_dict(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def _containment_ratio(needle: str, hay: str) -> float:
    if not needle or not hay:
        return 0.0
    blocks = SequenceMatcher(None, needle, hay, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size >= 2) / len(needle)


class ToolPatchMixin:
    AUTO_REWRITE = "auto: reworded in place,"
    AUTO_CONTAINMENT = 0.45
    AUTO_CONTAINMENT_SHORT = 0.6

    def _pack_typography(self, file: Path) -> Any:
        """Pack decks (creation only): one font pairing and minimum sizes, applied to the files before check/render."""
        if self.state.get("editing"):  # type: ignore[attr-defined]
            return None
        try:
            if enabled_packs() or self.state.get("generation") or self.state.get("style_pack"):  # type: ignore[attr-defined]
                select_generation(self.workspace, self.state, file)  # type: ignore[attr-defined]
            return normalize_project_typography(file)
        except Exception:  # noqa: BLE001
            return None

    def check_pptd(self, path: str) -> dict[str, Any]:
        file = self.path(path)  # type: ignore[attr-defined]
        typography = self._pack_typography(file)
        tables = self._repair_project_tables(path)  # type: ignore[attr-defined]
        result = check_pptd_project(file, editing=self._editing_checks(), page_labels_only=True)  # type: ignore[attr-defined]
        target = self.path("reports/pptd-check.json", write=True)  # type: ignore[attr-defined]
        atomic_json(target, result)
        issues = sorted(result.get("issues", []), key=lambda i: i.get("level") != "error")
        answer: dict[str, Any] = {
            "report": str(target),
            "ok": result.get("ok", False),
            "errors": result.get("errors", 0),
            "warnings": result.get("warnings", 0),
            "issues": self._with_page_files(issues[:80], file),  # type: ignore[attr-defined]
        }
        flow = self._flow_issues(_tools.load_project(file).root) if self.state.get("editing") else []  # type: ignore[attr-defined]
        if flow:
            answer["flow_hints"] = flow[:12]
        answer.update(self._auto_connected_note())
        answer.update(tables)
        if typography:
            answer["typography"] = typography
        return answer

    def _auto_connected_note(self) -> dict[str, Any]:
        snapped = self.state.pop("auto_connected", None)  # type: ignore[attr-defined]
        if not snapped:
            return {}
        return {
            "auto_connected": {
                "lines": {f: items[:12] for f, items in snapped.items()},
                "note": (
                    "These hand-drawn arrows had clear end boxes; they are now connect lines "
                    "routed box to box. Check the render: if a from/to is not what the flow "
                    "means, patch that line's connect."
                ),
            }
        }

    def _updated_text_mapping(
        self, file: Path, before_text: dict[str, str], page: dict[str, Any]
    ) -> tuple[dict[str, Any], list[str]] | None:
        """Retarget already-registered rewrites after a unique, local text repair."""
        context = self.state.get("editing")  # type: ignore[attr-defined]
        owner = self.state.get("last_rendered_edit_project") or self.state.get("edit_project")  # type: ignore[attr-defined]
        if not context or context["policy"] == "restyle" or not owner or not self.state.get("content_mapping"):  # type: ignore[attr-defined]
            return None
        project_path = self.path(owner)  # type: ignore[attr-defined]
        if not project_path.exists():
            return None
        project = _tools.load_project(project_path)
        targets = [n for n, (_, p, _) in enumerate(project.pages, 1) if p == file]
        if len(targets) != 1 or len(project.pages) != context["target_pages"]:
            return None
        data = copy.deepcopy(self._mapping())  # type: ignore[attr-defined]
        updated: list[str] = []
        after = {e["elementId"]: e for e in page["elements"]}
        for atom_id, change in data.get("changes", {}).items():
            source = atom_id.split(".", 1)[0].removeprefix("p")
            if change["action"] != "rewrite" or data["page_map"].get(source) != targets:
                continue
            needle = normalized(change["replacement"])
            hits = [(key, normalized(text)) for key, text in before_text.items() if needle and needle in normalized(text)]
            if len(hits) != 1 or hits[0][1].count(needle) != 1:
                continue
            key, old = hits[0]
            if key not in after:
                continue
            content = after[key].get("content")
            if not isinstance(content, dict) or not isinstance(content.get("text"), str):
                continue
            new_text = unicodedata.normalize("NFC", content["text"])
            new = normalized(new_text)
            if old == new:
                continue
            start = old.index(needle)
            prefix, suffix = old[:start], old[start + len(needle) :]
            if not new.startswith(prefix) or not new.endswith(suffix) or len(new) <= len(prefix) + len(suffix):
                continue
            positions = [n for n, char in enumerate(new_text) if not char.isspace()]
            stop = len(new) - len(suffix)
            change["replacement"] = new_text[positions[len(prefix)] : positions[stop - 1] + 1]
            updated.append(atom_id)
        return (data, updated) if updated else None

    def _original_element(self, source_page: int, element_id: str, new_id: str) -> dict[str, Any]:
        """Copy of an element on an imported ORIGINAL page."""
        source = self.state.get("assemble_source")  # type: ignore[attr-defined]
        if not source or not (Path(source) / "deck.pptd").exists():
            raise ValueError(
                "copy_of 'p<n>:<elementId>' copies from the import used by assemble_pages; call assemble_pages first"
            )
        project = _tools.load_project(Path(source))
        if not 1 <= source_page <= len(project.pages):
            raise ValueError(f"copy_of p<n>: n must be an original page in 1..{len(project.pages)}")
        elements = {e["elementId"]: e for e in (project.pages[source_page - 1][2].get("elements") or [])}
        if element_id not in elements:
            raise ValueError(f"Original page {source_page} has no {element_id}; its elements: {sorted(elements)}")
        clone = copy.deepcopy(elements[element_id])
        clone["elementId"] = new_id
        return clone

    def _prepare_patch_elements(
        self,
        page_doc: dict[str, Any],
        updates: list[dict[str, Any]],
        mapping: dict[str, dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[str]]:
        lineage_updates: dict[str, list[str]] = {}
        for update in updates:
            refs = update.get("from")
            if refs is not None:
                ref_list = [refs] if isinstance(refs, str) else list(refs)
                bad = [r for r in ref_list if not re.fullmatch(r"p\s*\d+\s*[:/]\s*\S+", str(r))]
                if bad:
                    raise ValueError(
                        f"from lists ORIGINAL elements as 'p<page>:<elementId>' (e.g. 'p15:e11'); got {bad}"
                    )
                lineage_updates.setdefault(update["elementId"], []).extend(
                    re.sub(r"\s+", "", str(r)).replace("/", ":") for r in ref_list
                )
        for update in updates:
            source = update.get("copy_of")
            foreign = re.fullmatch(r"p\s*(\d+)\s*[:/]\s*(\S+)", str(source)) if source is not None else None
            if foreign and source not in mapping:
                if update["elementId"] in mapping:
                    raise ValueError(f"{update['elementId']} already exists; choose a new elementId for the copy")
                clone = self._original_element(int(foreign.group(1)), foreign.group(2), update["elementId"])
                clone["sourceRefs"] = [f"p{int(foreign.group(1))}:{foreign.group(2)}"]
                page_doc["elements"].append(clone)
                mapping[update["elementId"]] = clone
            elif source is not None:
                if source not in mapping:
                    raise ValueError(f"copy_of {source} is not an elementId on this page: {sorted(mapping)}")
                if update["elementId"] in mapping:
                    raise ValueError(f"{update['elementId']} already exists; choose a new elementId for the copy")
                clone = copy.deepcopy(mapping[source])
                clone["elementId"] = update["elementId"]
                page_doc["elements"].insert(page_doc["elements"].index(mapping[source]) + 1, clone)
                mapping[update["elementId"]] = clone
            elif (
                update["elementId"] not in mapping
                and not update.get("delete")
                and (
                    {"elementType", "bounds"} <= update.keys()
                    or (
                        self.state.get("editing")  # type: ignore[attr-defined]
                        and update.get("elementType") == "line"
                        and isinstance(update.get("connect"), dict)
                    )
                )
            ):
                element = copy.deepcopy({k: v for k, v in update.items() if k not in ("from", "row_styles", "rows_note")})
                if isinstance(element.get("customGeometry"), dict) and GEOMETRY_NOTE in element["customGeometry"]:
                    element.pop("customGeometry")
                page_doc["elements"].append(element)
                mapping[update["elementId"]] = element
        missing = [u["elementId"] for u in updates if u["elementId"] not in mapping]
        if missing:
            raise ValueError(f"Unknown elementId {missing}; this page has: {sorted(mapping)}")
        cleaned = [{k: v for k, v in u.items() if k not in ("copy_of", "from")} for u in updates]
        table_notes: list[str] = []
        if self.state.get("editing"):  # type: ignore[attr-defined]
            normalized_updates: list[dict[str, Any]] = []
            for update in cleaned:
                target = mapping[update["elementId"]]
                if isinstance(update.get("customGeometry"), dict) and GEOMETRY_NOTE in update["customGeometry"]:
                    update = {k: v for k, v in update.items() if k != "customGeometry"}
                if target.get("elementType") != "table" or update.get("delete"):
                    update = {k: v for k, v in update.items() if k not in ("row_styles", "rows_note")}
                if target.get("elementType") == "table" and not update.get("delete"):
                    update, notes = _normalize_table_update(update, target)
                    table_notes += [f"{update['elementId']}: {n}" for n in notes]
                normalized_updates.append(update)
            cleaned = normalized_updates
        for key, refs in lineage_updates.items():
            element = mapping[key]
            element["sourceRefs"] = list(dict.fromkeys((element.get("sourceRefs") or []) + refs))
        return cleaned, table_notes

    def _apply_patch_merges(
        self,
        page_doc: dict[str, Any],
        updates: list[dict[str, Any]],
        mapping: dict[str, dict[str, Any]],
        deleted: set[str],
    ) -> None:
        for update in updates:
            if update["elementId"] not in deleted:
                element = mapping[update["elementId"]]
                new_text = (update.get("content") or {}).get("text") if isinstance(update.get("content"), dict) else None
                _deep_merge_dict(element, update)
                if "src" in update:
                    element.pop("placeholder_image", None)
                content = element.get("content") if isinstance(element.get("content"), dict) else {}
                supplied = update.get("content") if isinstance(update.get("content"), dict) else {}
                if content.get("paragraphs") and "paragraphs" not in supplied:
                    if new_text is not None:
                        content["paragraphs"] = replace_rich_text(content["paragraphs"], str(new_text))
                    for paragraph in content["paragraphs"]:
                        for run in paragraph.get("runs", []):
                            for key in ("fontSize", "fontFamily", "color", "bold", "italic", "underline"):
                                if key in supplied:
                                    run[key] = copy.deepcopy(supplied[key])
        if self.state.get("editing"):  # type: ignore[attr-defined]
            for element in page_doc["elements"]:
                if element.get("elementType") == "table":
                    for key in ("table", *TABLE_KEY_ALIASES):
                        element.pop(key, None)
        page_doc["elements"] = [e for e in page_doc["elements"] if e["elementId"] not in deleted]

    def _persist_patch_mapping(
        self,
        file: Path,
        before_bytes: bytes,
        mapping_update: tuple[dict[str, Any], list[str]] | None,
    ) -> None:
        if not mapping_update:
            return
        data, _ = mapping_update
        registered = copy.deepcopy(self.state["content_mapping"])  # type: ignore[attr-defined]
        review = self.state.get("content_review")  # type: ignore[attr-defined]
        target = self.path(registered["path"], write=True)  # type: ignore[attr-defined]
        old_mapping = target.read_bytes()
        try:
            atomic_json(target, data)
            self.set_content_map(str(target.relative_to(self.workspace)))  # type: ignore[attr-defined]
        except Exception:
            file.write_bytes(before_bytes)
            target.write_bytes(old_mapping)
            self.state["content_mapping"] = registered  # type: ignore[attr-defined]
            if review is not None:
                self.state["content_review"] = review  # type: ignore[attr-defined]
            raise

    def patch_pptd(self, path: str, updates: list[dict[str, Any]], page: int | None = None) -> dict[str, Any]:
        file = self.path(path, write=True)  # type: ignore[attr-defined]
        if page is not None:
            project = _tools.load_project(file)
            if page > len(project.pages):
                raise ValueError(f"page must be in 1..{len(project.pages)}")
            file = self.path(str(project.pages[page - 1][1]), write=True)  # type: ignore[attr-defined]
        if file.suffix != ".page":
            raise ValueError(
                "patch_pptd needs the exact .page file (e.g. deck/pages/01-cover.page), "
                "or path=<project> with page=N. Use the file path returned by read_pptd/init_deck."
            )
        page_doc = yaml.safe_load(file.read_text(encoding="utf-8"))
        before_bytes = file.read_bytes()
        before_text = {
            e["elementId"]: e["content"].get("text", "")
            for e in page_doc["elements"]
            if isinstance(e.get("content"), dict)
        }
        before_text.update(
            {e["elementId"]: _element_text(e) for e in page_doc["elements"] if e.get("elementType") == "table"}
        )
        mapping = {e["elementId"]: e for e in page_doc["elements"]}
        cleaned_updates, table_notes = self._prepare_patch_elements(page_doc, updates, mapping)
        deleted = {u["elementId"] for u in cleaned_updates if u.get("delete") is True}
        vacated = [
            {"elementId": key, "bounds": mapping[key].get("bounds")}
            for key in sorted(deleted)
            if mapping[key].get("elementType") == "image"
        ]
        self._apply_patch_merges(page_doc, cleaned_updates, mapping, deleted)
        connector_result: dict[str, Any] = {}
        if (
            self.state.get("editing") or is_pack_page(self.workspace, self.state, file)  # type: ignore[attr-defined]
        ) and any(isinstance(e.get("connect"), dict) for e in page_doc["elements"]):
            for element in page_doc["elements"]:
                if isinstance(element.get("connect"), dict):
                    element.setdefault("bounds", [0, 0, 1, 1])
            _, problems = self._route_connectors(page_doc, file)  # type: ignore[attr-defined]
            hard = [
                p
                for p in problems
                if p["code"] in ("connector_unknown_node", "connector_self_loop", "connector_no_route")
            ]
            if hard:
                raise ValueError(f"Patch not applied: {hard[:6]}")
            connector_result = self._connector_feedback(file)  # type: ignore[attr-defined]
        mapping_update = self._updated_text_mapping(file, before_text, page_doc)
        auto = self._auto_rewrites(file, before_text, page_doc, deleted, mapping_update[0] if mapping_update else None)
        if auto and auto["data"].get("changes") != (mapping_update[0] if mapping_update else self._mapping()).get("changes"):  # type: ignore[attr-defined]
            mapping_update = (auto["data"], (mapping_update[1] if mapping_update else []) + auto["refreshed"])
        file.write_text(yaml.safe_dump(page_doc, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
        self._persist_patch_mapping(file, before_bytes, mapping_update)
        remaining = [
            e["elementId"]
            for e in page_doc["elements"]
            if "【待填" in json.dumps(e.get("content", {}), ensure_ascii=False)
        ]
        changed: list[Any] = [mapping[u["elementId"]] for u in cleaned_updates if u["elementId"] not in deleted]
        if self.state.get("editing"):  # type: ignore[attr-defined]
            changed = [_element_brief(e) for e in changed]
        result: dict[str, Any] = {
            "path": str(file),
            "elements": changed,
            "deleted": sorted(deleted),
            "placeholders_remaining": remaining,
        }
        if table_notes:
            result["normalized"] = table_notes
        result.update(connector_result)
        if vacated and page_doc.get("new_page_from_layout"):
            result["vacated_image_regions"] = vacated
            result["next"] = (
                "These new-page image regions are now empty. Reflow the text/cards into those regions or "
                "add useful examples/steps there before rendering. Keep the original header/style, but "
                "do not leave a half-empty layout or just enlarge the font to fill space."
            )
        if mapping_update:
            result["updated_rewrite_atoms"] = mapping_update[1]
            result["content_map_registered"] = True
        if auto:
            self._attach_auto_rewrite_notes(result, auto)
        return result

    def _attach_auto_rewrite_notes(self, result: dict[str, Any], auto: dict[str, Any]) -> None:
        policy = self.state["editing"]["policy"]  # type: ignore[attr-defined]
        if auto["registered"]:
            result["auto_registered_rewrites"] = len(auto["registered"])
        if auto["numbers_dropped"]:
            result["numbers_dropped"] = auto["numbers_dropped"]
            result["numbers_hint"] = (
                "These original figures are no longer visible on this output page. Keep the ones a conclusion rests "
                "on; dropping secondary figures is fine and does not block delivery."
                if policy == "shrink"
                else "These original figures are no longer visible on this output page. Put them back "
                "in the text (preferred) or, if truly redundant, record_changes omit with a reason."
            )
        if auto["removed_lines"]:
            result["removed_original_lines"] = auto["removed_lines"]
            result["removed_hint"] = "Deleted elements held these original lines and they are no longer on this page. " + (
                "Fine if detail; keep the page's topic somewhere."
                if policy == "shrink"
                else "Move them elsewhere or record_changes action omit with a reason."
            )

    def _source_atoms(self) -> list[dict[str, Any]]:
        context = self.state["editing"]  # type: ignore[attr-defined]
        cache = getattr(self, "_atom_cache", None)
        if not cache or cache[0] != context["sha256"]:
            self._atom_cache = (
                context["sha256"],
                inventory(inspect_deck(self.path(context["original"])))["atoms"],  # type: ignore[attr-defined]
            )
        return self._atom_cache[1]

    def _auto_threshold(self, value: str) -> float:
        return self.AUTO_CONTAINMENT if len(value) >= 20 else self.AUTO_CONTAINMENT_SHORT

    def _local_replacement(self, value: str, text: str) -> str:
        segments = [seg.strip() for seg in text.splitlines() if seg.strip()]
        scored = sorted(((_containment_ratio(value, normalized(seg)), seg) for seg in segments), reverse=True)
        if scored and scored[0][0] >= self._auto_threshold(value):
            return scored[0][1]
        return text.strip()

    def _refresh_existing_rewrites(
        self,
        changes: dict[str, Any],
        data: dict[str, Any],
        atoms: dict[str, dict[str, Any]],
        before_text: dict[str, str],
        after_text: dict[str, str],
        visible: str,
        changed: list[str],
        deleted: set[str],
        out_page: int,
    ) -> tuple[list[str], list[dict[str, Any]]]:
        refreshed: list[str] = []
        removed: list[dict[str, Any]] = []
        for atom_id, change in list(changes.items()):
            if change.get("action") != "rewrite" or not str(change.get("reason", "")).startswith(self.AUTO_REWRITE):
                continue
            atom = atoms.get(atom_id)
            home = next(
                (
                    k
                    for k in list(changed) + sorted(deleted)
                    if change["reason"] == f"{self.AUTO_REWRITE} element {k} on output page {out_page}"
                ),
                None,
            )
            if atom is None or home is None:
                continue
            value = normalized(atom["value"])
            if home in deleted or value in visible:
                del changes[atom_id]
                if home in deleted and value not in visible:
                    removed.append({"source": atom["value"][:80], "source_page": atom["page"]})
                continue
            change["replacement"] = self._local_replacement(value, after_text[home])
            refreshed.append(atom_id)
        before_norm = {k: normalized(v) for k, v in before_text.items()}
        for atom_id, change in list(changes.items()):
            if change.get("action") != "rewrite" or str(change.get("reason", "")).startswith(self.AUTO_REWRITE):
                continue
            atom = atoms.get(atom_id)
            old = normalized(str(change.get("replacement", "")))
            if atom is None or not old or old in visible or data["page_map"].get(str(atom["page"])) != [out_page]:
                continue
            homes = [k for k, text in before_norm.items() if old in text]
            if len(homes) != 1 or (homes[0] not in changed and homes[0] not in deleted):
                continue
            home = homes[0]
            value = normalized(atom["value"]) if isinstance(atom["value"], str) else ""
            if home in deleted:
                del changes[atom_id]
                if not (value and value in visible):
                    removed.append({"source": str(atom["value"])[:80], "source_page": atom["page"]})
                continue
            if atom["kind"] == "text" and value and value in visible:
                del changes[atom_id]
                continue
            change["replacement"] = self._local_replacement(old, after_text[home])
            refreshed.append(atom_id)
        return refreshed, removed

    def _auto_rewrites(
        self,
        file: Path,
        before_text: dict[str, str],
        page: dict[str, Any],
        deleted: set[str],
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Register original lines the model reworded in place, so it does not have to quote them back."""
        context = self.state.get("editing")  # type: ignore[attr-defined]
        owner = self.state.get("last_rendered_edit_project") or self.state.get("edit_project")  # type: ignore[attr-defined]
        if (
            not context
            or context["policy"] not in ("shrink", "rewrite", "expand")
            or not owner
            or not self.state.get("content_mapping")  # type: ignore[attr-defined]
        ):
            return None
        project_path = self.path(owner)  # type: ignore[attr-defined]
        if not project_path.exists():
            return None
        project = _tools.load_project(project_path)
        targets = [n for n, (_, p, _) in enumerate(project.pages, 1) if p == file]
        if len(targets) != 1 or len(project.pages) != context["target_pages"]:
            return None
        out_page = targets[0]
        data = copy.deepcopy(data or self._mapping())  # type: ignore[attr-defined]
        changes = data.setdefault("changes", {})
        sources = {int(s) for s, t in data["page_map"].items() if out_page in t}
        after_text = {
            e["elementId"]: unicodedata.normalize("NFC", _element_text(e))
            for e in page["elements"]
            if _element_text(e)
        }
        visible = normalized("".join(after_text.values()))
        changed = [k for k, v in after_text.items() if before_text.get(k) != v and v.strip()]
        atoms = {a["id"]: a for a in self._source_atoms()}
        refreshed, removed = self._refresh_existing_rewrites(
            changes, data, atoms, before_text, after_text, visible, changed, deleted, out_page
        )
        if not changed and not deleted:
            return {
                "data": data,
                "registered": [],
                "refreshed": refreshed,
                "numbers_dropped": [],
                "removed_lines": removed,
            }
        owned: dict[str, str] = {}
        for key in changed:
            for ref in next((e.get("sourceRefs") or [] for e in page["elements"] if e["elementId"] == key), []):
                for atom_id in self._atoms_of_original_element(ref):
                    owned.setdefault(atom_id, key)
        registered: list[str] = []
        numbers_dropped: list[dict[str, Any]] = []
        lineage_hits = 0
        released = {item["source"] for item in removed}
        for atom in atoms.values():
            if atom["kind"] != "text" or atom["page"] not in sources or atom["id"] in changes:
                continue
            value = normalized(atom["value"])
            if len(value) < 4 or value in visible or is_page_number(atom["value"], atom["page"]):
                continue
            home = owned.get(atom["id"])
            if home is not None:
                lineage_hits += 1
            if home is None:
                home = next((k for k in changed if value in normalized(before_text.get(k, ""))), None)
            if home is None:
                score, best = max(
                    ((_containment_ratio(value, normalized(after_text[k])), k) for k in changed),
                    default=(0.0, None),
                )
                home = best if score >= self._auto_threshold(value) else None
            if home is not None:
                changes[atom["id"]] = {
                    "action": "rewrite",
                    "replacement": self._local_replacement(value, after_text[home]),
                    "reason": f"{self.AUTO_REWRITE} element {home} on output page {out_page}",
                }
                registered.append(atom["id"])
                removed = [r for r in removed if r["source"] != atom["value"][:80]]
                lost = [n for n in data_numbers(atom["value"]) if number_text(n) not in number_text(visible)]
                if lost:
                    numbers_dropped.append(
                        {"source": atom["value"][:80], "source_page": atom["page"], "elementId": home, "numbers": lost}
                    )
            elif atom["value"][:80] not in released and any(
                value in normalized(before_text.get(k, "")) for k in deleted
            ):
                removed.append({"source": atom["value"][:80], "source_page": atom["page"]})
        return {
            "data": data,
            "registered": registered,
            "refreshed": refreshed + registered,
            "numbers_dropped": numbers_dropped[:8],
            "removed_lines": removed[:12],
            "by_lineage": lineage_hits,
        }

    def _atoms_of_original_element(self, ref: str) -> list[str]:
        """Source atoms (original lines) held by one imported original element 'p<page>:<elementId>'."""
        match = re.fullmatch(r"p(\d+):(\S+)", str(ref))
        source = self.state.get("assemble_source")  # type: ignore[attr-defined]
        if not match or not source or not (Path(source) / "deck.pptd").exists():
            return []
        cache: dict[str, list[str]] = self.__dict__.setdefault("_element_atom_cache", {})
        if ref in cache:
            return cache[ref]
        page_no, element_id = int(match.group(1)), match.group(2)
        project = _tools.load_project(Path(source))
        if not 1 <= page_no <= len(project.pages):
            return []
        element = next(
            (
                e
                for e in project.pages[page_no - 1][2].get("elements") or []
                if isinstance(e, dict) and e.get("elementId") == element_id
            ),
            None,
        )
        text = normalized(str((element or {}).get("content", {}).get("text", ""))) if element else ""
        cache[ref] = [
            a["id"]
            for a in self._source_atoms()
            if a["kind"] == "text"
            and a["page"] == page_no
            and text
            and len(normalized(a["value"])) >= 2
            and normalized(a["value"]) in text
        ]
        return cache[ref]
