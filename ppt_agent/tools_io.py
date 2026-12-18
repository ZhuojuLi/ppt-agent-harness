from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml
from jsonschema import ValidationError, validate

from . import tools as _tools
from . import web_search as websearch
from .cover_design import GUIDANCE as COVER_GUIDANCE
from .cover_design import choose_direction
from .cover_design import enabled as free_cover_enabled
from .image_ops import recolor_image as recolor_image_file
from .page_data import (
    TABLE_KEY_ALIASES,
    _apply_row_styles,
    _dump_plain,
)
from .process import run_process
from .storage import atomic_json, digest
from .style_packs import enabled_packs
from .tool_schemas import MAX_PAGE_FETCHES, PACK_RESEARCH_NOTE, RESEARCH_PLANNING, TOOL_SCHEMAS


class ToolIOMixin:
    _HEX_DIR = re.compile(r"[0-9a-f]{16,}")
    _PAGE_IMAGE = re.compile(r"page-0*(\d+)\.png")

    def _repair_read_path(self, path) -> Any:
        """Recover read paths the model mis-copied; returns an existing file inside the workspace or None.

        opt50 live logs (34 runs): 64-hex render/workspace ids copied with a dropped, repeated or extra
        character, '/agent/' prefixed by a garbled workspace id, page-001 for page-0001. Each cost a turn.
        """
        parts = path.parts
        marker = self.workspace.name
        if marker in parts:
            # .../<garbled id>/agent/renders/... -> renders/... inside this workspace
            index = len(parts) - 1 - parts[::-1].index(marker)
            if index + 1 < len(parts):
                candidate = (self.workspace / Path(*parts[index + 1:])).resolve()
                if candidate.is_relative_to(self.workspace) and candidate.exists():
                    return candidate
        renders = self.workspace / "renders"
        name_match = self._PAGE_IMAGE.fullmatch(path.name)
        hex_parts = [p for p in parts[:-1] if self._HEX_DIR.fullmatch(p)]
        if not renders.is_dir() or not hex_parts or path.suffix.lower() != ".png":
            return None
        wanted = hex_parts[-1]
        dirs = [d for d in renders.iterdir() if d.is_dir() and self._HEX_DIR.fullmatch(d.name)]
        matches = [d for d in dirs if d.name[:8] == wanted[:8]] or [d for d in dirs if d.name[-8:] == wanted[-8:]]
        if len(matches) != 1:
            return None
        names = [path.name] + ([f"page-{int(name_match.group(1)):04d}.png"] if name_match else [])
        return next((matches[0] / n for n in names if (matches[0] / n).is_file()), None)

    def path(self, text, *, write=False) -> Any:
        parts = Path(text).parts
        if (not Path(text).is_absolute() and len(parts) > 1 and parts[0] == self.workspace.name
                and not (self.workspace / parts[0]).exists()):
            # Models often prefix paths with the workspace's own name ('agent/renders/...'), which
            # resolved to 'agent/agent/...' and failed (v1.1 contest log and v1.2 replays).
            text = str(Path(*parts[1:]))
        path = (self.workspace / text).resolve()
        if not write and (not path.is_relative_to(self.workspace) or not path.exists()):
            repaired = self._repair_read_path(path)
            if repaired is not None:
                self._path_notes.append(f"{text} -> {repaired.relative_to(self.workspace)}")
                path = repaired
        if not path.is_relative_to(self.workspace):
            hint = f" ({path.name} is next to the workspace, not in it)" if path.is_relative_to(self.workspace.parent) else ""
            raise ValueError(f"Path must remain inside the task workspace {self.workspace}{hint}. Use paths relative "
                             "to it, e.g. renders/pptd/deck.pptx; shell commands run in the same directory.")
        relative = path.relative_to(self.workspace)
        if relative.parts and relative.parts[0] == ".ppt-agent":
            raise ValueError("Internal session files are managed by the runtime; use update_notes")
        if write and relative.parts and relative.parts[0] == "inputs":
            raise ValueError("Imported inputs are read-only; write an edited copy")
        return path

    def redact(self, value) -> Any:
        encoded = json.dumps(value, ensure_ascii=False)
        for secret in (self.config.api_key, websearch.search_settings()["api_key"]):
            if secret:
                encoded = encoded.replace(secret, "[REDACTED]")
        return json.loads(encoded)

    _EARLY_CLOSE = re.compile(r'[}\]](?=\s*,\s*"[A-Za-z_][\w-]*"\s*:)')

    @classmethod
    def _repair_early_close(cls, value, expected) -> Any:
        """Model JSON-in-a-string updates often close an object or array one token early:
        '{"bounds": [1, 2, 3, 4]}, "elementId": "x"}' (opt51 live: 6 of 8 invalid strings). A '}' or ']' directly
        followed by ', "key":' can only be such a slip, so drop it, at most three times, and accept the result only
        if it is a list of objects that all carry an elementId (or an object, for object parameters)."""
        text = value
        for _ in range(3):
            try:
                parsed = json.loads(text)
            except ValueError as exc:
                # The parser fails at the slip itself ('}]' then ', "style":') or at the ':' after the stray key.
                slips = [m for m in cls._EARLY_CLOSE.finditer(text) if exc.pos - 80 <= m.start() <= exc.pos]
                if not slips:
                    return None
                cut = slips[-1].start()
                text = text[:cut] + text[cut + 1:]
                continue
            if expected == "array" and isinstance(parsed, list) and parsed and all(
                    isinstance(item, dict) and "elementId" in item for item in parsed):
                return parsed
            if expected == "object" and isinstance(parsed, dict):
                return parsed
            return None
        return None

    @classmethod
    def _coerce_json_strings(cls, arguments, schema) -> Any:
        """Top-level array/object parameters sent as JSON text (models sometimes emit this for long patch updates)."""
        if not isinstance(arguments, dict):
            return arguments, [], []
        coerced, problems, notes = dict(arguments), [], []
        for key, value in arguments.items():
            expected = (schema.get("properties") or {}).get(key, {}).get("type")
            kinds = {"array": list, "object": dict}
            if not isinstance(value, str) or expected not in kinds:
                continue
            try:
                parsed = json.loads(value)
            except ValueError as exc:
                repaired = cls._repair_early_close(value, expected)
                if repaired is not None:
                    coerced[key] = repaired
                    notes.append(f"'{key}' arrived as JSON text with an early '}}' or ']'; repaired and applied - "
                                 f"next time send '{key}' as a real {expected}")
                    continue
                start = max(0, getattr(exc, "pos", 0) - 60)
                problems.append(f"'{key}' must be a JSON {expected}, but it was sent as a string that is not valid JSON "
                                f"({exc.msg} at character {getattr(exc, 'pos', '?')}, near: "
                                f"{value[start:start + 120]!r}). Send '{key}' as a real {expected}, not quoted text; "
                                "split a long update list into two calls if needed.")
                continue
            if isinstance(parsed, kinds[expected]):
                coerced[key] = parsed
        return coerced, problems, notes

    @staticmethod
    def _schema_error_text(name, error) -> str:
        where = ".".join(str(p) for p in error.absolute_path) or "arguments"
        if error.validator == "type":
            got = type(error.instance).__name__
            detail = f"expected {error.validator_value}, got {got}"
        elif error.validator in ("required", "additionalProperties", "enum"):
            detail = error.message[:240]
        else:
            detail = f"{error.validator} {json.dumps(error.validator_value, ensure_ascii=False)[:160]} failed"
        sample = json.dumps(error.instance, ensure_ascii=False)
        sample = sample if len(sample) <= 160 else sample[:160] + "…"
        return f"ValidationError: {name} {where}: {detail}. Value: {sample}"

    def execute(self, name, arguments) -> Any:
        self._path_notes = []
        try:
            spec = next(t["function"] for t in TOOL_SCHEMAS if t["function"]["name"] == name)
            arguments, problems, notes = self._coerce_json_strings(arguments, spec["parameters"])
            if problems:
                return self.redact({"ok": False, "error": "ValidationError: " + " ".join(problems)})
            try:
                validate(arguments, spec["parameters"])
            except ValidationError as exc:
                return self.redact({"ok": False, "error": self._schema_error_text(name, exc)})
            value = getattr(self, name)(**arguments)
            result = {"ok": True, **value}
            if notes:
                result["arguments_repaired"] = notes
            if self._path_notes:
                result["path_corrected"] = self._path_notes
            return self.redact(result)
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if self._path_notes:
                error += f" (path corrected: {self._path_notes})"
            return self.redact({"ok": False, "error": error})

    def list_files(self, path=".") -> dict[str, Any]:
        root = self.path(path)
        files = []
        for file in sorted(root.rglob("*")):
            if ".ppt-agent" in file.parts or "__pycache__" in file.parts:
                continue
            if file.is_file() and file.resolve().is_relative_to(self.workspace):
                files.append(str(file.relative_to(self.workspace)))
            if len(files) >= 400:
                break
        return {"files": files, "limit": 400}

    def read_file(self, path, start_line=1, lines=250) -> dict[str, Any]:
        file = self.path(path)
        if file.stat().st_size > 2_000_000:
            raise ValueError("Text file exceeds 2 MB; read a focused extract using shell")
        text = file.read_text(encoding="utf-8").splitlines()
        selected = text[start_line - 1:start_line - 1 + lines]
        content = "\n".join(f"{i}: {line}" for i, line in enumerate(selected, start_line))
        return {"content": content[:30000], "total_lines": len(text), "truncated": len(content) > 30000}

    def write_file(self, path, content) -> Any:
        file = self.path(path, write=True)
        if str(content).lstrip().startswith("[write_file succeeded:"):
            # agent._archive_written_content replaces old write contents with this note. opt53/opt54 models re-sent
            # such an archived call 19 times in 12 shrink runs; writing it destroyed a finished page each time.
            size = file.stat().st_size if file.exists() else 0
            raise ValueError(f"Nothing was written: this text is the archive note of an earlier write, not file content. "
                             f"{path} on disk is unchanged ({size} bytes). To change it, read_file it and send the full new "
                             "content (or patch_pptd / edit_file for small changes); otherwise continue with the next step.")
        file.parent.mkdir(parents=True, exist_ok=True)
        lineage = self._page_lineage(file)
        file.write_text(content, encoding="utf-8")
        tables = self._validate_pptd_file(file)
        result = {"path": str(file), "bytes": file.stat().st_size, **self._connector_feedback(file)}
        if tables:
            result["tables_completed"] = tables + ["file re-saved in canonical YAML: read it again before edit_file"]
        if lineage and self._restore_lineage(file, lineage):
            result["layoutFrom"] = f"kept layoutFrom: {lineage[1]} from the assembled page"
        context = self.state.get("editing")
        if (file.suffix == ".page" and not lineage and context and context.get("policy") == "expand"
                and not self._page_lineage(file)):
            result["warning"] = ("This expand/shrink page was written from scratch; render_pptd will refuse pages that do "
                                 "not come from an original layout. Use assemble_pages ({base: n} / {like: n}) and edit "
                                 "those pages instead.")
        return result

    @staticmethod
    def _page_lineage(file) -> Any:
        """Rewriting an assembled page with write_file must not lose which original page it came from
        (opt20 e14: six whole-page rewrites dropped it and cost ~20 turns at the original-layout gate)."""
        if file.suffix != ".page" or not file.exists():
            return None
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            return None
        for key in ("layoutFrom", "new_page_from_layout"):
            if isinstance(data, dict) and isinstance(data.get(key), int):
                return key, data[key]
        return None

    @staticmethod
    def _restore_lineage(file, lineage) -> Any:
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            return False
        if not isinstance(data, dict) or any(isinstance(data.get(k), int) for k in ("layoutFrom", "new_page_from_layout")):
            return False
        text = file.read_text(encoding="utf-8")
        file.write_text(text.rstrip("\n") + f"\n{lineage[0]}: {lineage[1]}\n", encoding="utf-8")
        return True

    def edit_file(self, path, old, new) -> dict[str, Any]:
        file = self.path(path, write=True)
        content = file.read_text(encoding="utf-8")
        if content.count(old) != 1:
            raise ValueError("old must occur exactly once")
        lineage = self._page_lineage(file)
        file.write_text(content.replace(old, new, 1), encoding="utf-8")
        tables = self._validate_pptd_file(file)
        if lineage:
            self._restore_lineage(file, lineage)
        return {"path": str(file), **self._connector_feedback(file), **({"tables_completed": tables} if tables else {})}

    PAGE_EXAMPLE = ("pageType: content\nbackground: {type: solid, color: '$bg'}\nelements:\n"
                    "- {elementId: title, elementType: text, bounds: [60, 58, 840, 40], content: {text: '标题', style: '$title'}}\n"
                    "- {elementId: card-1, elementType: shape, shapeName: rect, bounds: [60, 140, 400, 200], fill: {type: solid, color: '$panel'}}")

    @staticmethod
    def _page_size(file) -> Any:
        for parent in (file.parent, file.parent.parent):
            for manifest in parent.glob("*.pptd"):
                try:
                    size = (yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}).get("size")
                except yaml.YAMLError:
                    continue
                if isinstance(size, list) and len(size) == 2:
                    return tuple(float(v) for v in size)
        return (960.0, 540.0)

    def _route_connectors(self, page, file) -> Any:
        """Edit mode: draw every `connect` line from box edge to box edge around other boxes (flow_route)."""
        from .flow_route import route_page
        routed, problems = route_page(page, self._page_size(file))
        self.state.setdefault("connector_notes", {})[str(file)] = {"routed": len(routed), "problems": problems}
        return routed, problems

    def _route_page_file(self, file) -> None:
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            return
        if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
            return
        if not any(isinstance(e, dict) and isinstance(e.get("connect"), dict) for e in data["elements"]):
            return
        for element in data["elements"]:          # a connect line needs no hand-written geometry
            if isinstance(element, dict) and isinstance(element.get("connect"), dict):
                element.setdefault("bounds", [0, 0, 1, 1])
        routed, problems = self._route_connectors(data, file)
        file.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=1000), encoding="utf-8")
        hard = [p for p in problems if p["code"] in ("connector_unknown_node", "connector_self_loop", "connector_no_route")]
        if hard:
            raise ValueError(f"Saved {file.name}; {len(routed)} connector(s) drawn, but: {hard[:6]}")

    @staticmethod
    def _repair_table_geometry(file, shrink=False) -> Any:
        """Edit mode: format the tool can complete itself. opt53 cafe8 was refused 15 times for table widths written
        as [2, 3, 3] or a row height short; opt54 lost renders to shapes without shapeName and merges over filled
        cells. Scale/pad ratios, default shapeName to rect, drop such merges. Cell text is never touched."""
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except (yaml.YAMLError, OSError):
            return []
        if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
            return []
        notes = []
        for element in data["elements"]:
            content = element.get("content") if isinstance(element, dict) else None
            if isinstance(content, dict) and not str(content.get("text", "")).strip() and content.get("paragraphs"):
                # opt55 cafe12: text written only as paragraphs/runs failed text_content_missing four times.
                text = "\n".join("".join(str(r.get("text", "")) for r in (p.get("runs") or []) if isinstance(r, dict))
                                 for p in content["paragraphs"] if isinstance(p, dict))
                if text.strip():
                    content["text"] = text
                    notes.append(f"{file.name} {element.get('elementId')}: content.text filled from its paragraphs")
            if isinstance(element, dict) and element.get("elementType") == "shape" and not element.get("shapeName"):
                element["shapeName"] = element.pop("shape", None) if isinstance(element.get("shape"), str) else "rect"
                notes.append(f"{file.name} {element.get('elementId')}: shapeName set to {element['shapeName']}")
            if not isinstance(element, dict) or element.get("elementType") != "table":
                continue
            rows = element.get("rows")
            if not isinstance(rows, list) or not rows or not all(isinstance(r, list) for r in rows):
                continue
            fixed = []
            if shrink and element.get("fit") not in ("auto", "fixed"):
                # 11-09: shrink tables size their font and rows from bounds (fit: auto). Models wrote 10.5pt cells
                # (opt54c cafe8: 59% of table text under 11pt); fit: fixed keeps hand-set sizes.
                element["fit"] = "auto"
                element.pop("rowHeights", None)
                for row in rows:
                    for cell in row:
                        if isinstance(cell, dict):
                            cell.pop("fontSize", None)
                fixed.append("fit: auto (font size and row heights from bounds)")
            style = element.get("style") if isinstance(element.get("style"), dict) else {}
            for key in ("columnWidths", "rowHeights"):
                if key not in element and key in style:
                    element[key] = style.pop(key)
            for alias, key in TABLE_KEY_ALIASES.items():
                if alias in element:
                    element.setdefault(key, element.pop(alias))
            cols = max(len(r) for r in rows)
            for row in rows:
                if len(row) < cols:
                    row.extend({"text": ""} for _ in range(cols - len(row)))
                    fixed.append("short rows padded with empty cells")
                if any(not isinstance(c, dict) for c in row):
                    # opt55 cafe12: plain-text cells were converted in memory only and the file kept failing
                    # table_cells; record the change so the file is saved.
                    row[:] = [c if isinstance(c, dict) else {"text": "" if c is None else str(c)} for c in row]
                    fixed.append("plain cells written as {text} cells")
            if "row_styles" in element:
                # read_pptd's own view format, written into a page file: apply it to the cells (patch_pptd does).
                try:
                    _apply_row_styles(rows, element.pop("row_styles"), element.get("elementId"))
                    fixed.append("row_styles applied to the cells")
                except ValueError:
                    pass
            for r, row in enumerate(rows):          # a merge over cells that hold text: keep the text, drop the merge
                for c, cell in enumerate(row):
                    height, width = cell.get("rowSpan", 1), cell.get("colSpan", 1)
                    if not (isinstance(height, int) and isinstance(width, int)) or height * width <= 1:
                        continue
                    covered = [rows[rr][cc] for rr in range(r, min(r + height, len(rows)))
                               for cc in range(c, min(c + width, cols)) if (rr, cc) != (r, c)]
                    if any(str(x.get("text", "")).strip() for x in covered):
                        cell.pop("rowSpan", None)
                        cell.pop("colSpan", None)
                        fixed.append(f"merge at ({r}, {c}) removed because the covered cells hold text")
            for key, count in (("columnWidths", cols), ("rowHeights", len(rows))):
                if key == "rowHeights" and element.get("fit") == "auto":
                    element.pop("rowHeights", None)
                    continue
                values = element.get(key)
                usable = (isinstance(values, list) and bool(values)
                          and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 for v in values))
                if usable and len(values) == count and abs(sum(values) - 1) <= 1e-6:
                    continue
                new = (list(values) + [values[-1]] * count)[:count] if usable else [1.0] * count
                total = sum(new)
                element[key] = [round(v / total, 4) for v in new[:-1]]
                element[key].append(round(1 - sum(element[key]), 4))
                fixed.append(f"{key} {'scaled to' if usable else 'set to even'} {count} proportions")
            if fixed:
                notes.append(f"{file.name} {element.get('elementId')}: {', '.join(dict.fromkeys(fixed))}")
        if notes:
            file.write_text(_dump_plain(data), encoding="utf-8")
        return notes

    def _repair_project_tables(self, path) -> Any:
        """Edit mode, at check/render: pages written by shell scripts never pass write_file."""
        if not self.state.get("editing"):
            return {}
        try:
            pages = [p for _, p, _ in _tools.load_project(self.path(path)).pages]
        except Exception:  # noqa: BLE001 - a broken project is reported by the check itself
            return {}
        shrink = (self.state.get("editing") or {}).get("policy") == "shrink"
        notes = [n for p in pages if p.exists() for n in self._repair_table_geometry(p, shrink)]
        return {"tables_completed": notes[:12]} if notes else {}

    def _connector_feedback(self, file) -> Any:
        note = (self.state.get("connector_notes") or {}).pop(str(file), None)
        if not note or not (note["routed"] or note["problems"]):
            return {}
        return {"connectors": {"routed": note["routed"], **({"problems": note["problems"][:6]} if note["problems"] else {})}}

    def _validate_pptd_file(self, file) -> Any:
        """Fail fast on a malformed .page: opt19 e12 wrote eight pages in an invented 'shapes:/text:' shorthand
        and only discovered it ~30 turns later. The file is saved; the error tells the model to fix it now."""
        if file.suffix not in (".page", ".pptd"):
            return
        if file.suffix == ".page":
            self._route_page_file(file)
        tables = (self._repair_table_geometry(file, (self.state.get("editing") or {}).get("policy") == "shrink")
                  if file.suffix == ".page" and self.state.get("editing") else [])
        from .pptd_backend.pptd import ELEMENT_TYPES
        try:
            data = yaml.safe_load(file.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise ValueError(f"Saved {file.name}, but it is not valid YAML ({str(exc)[:160]}). Fix it before writing "
                             f"other pages. A .page looks like:\n{self.PAGE_EXAMPLE}") from None
        if file.suffix == ".pptd":
            if not isinstance(data, dict) or not isinstance(data.get("pages"), list):
                raise ValueError(f"Saved {file.name}, but a .pptd manifest needs version, size, theme and a pages list")
            return
        problems = []
        if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
            if isinstance(data, dict):
                found = f" (found keys {sorted(data)[:6]})"
            else:
                # opt51 c2: four writes of 145-241 characters in a row; show what arrived so a truncated or
                # mis-encoded write is recognisable instead of resent unchanged.
                text = file.read_text(encoding="utf-8")
                found = (f" (received {len(text)} characters that parse as {type(data).__name__}, starting "
                         f"{text[:120]!r}; write the complete page YAML in one call)")
            problems.append("top level must be a mapping with an 'elements' list" + found)
        else:
            for index, element in enumerate(data["elements"]):
                if not isinstance(element, dict):
                    problems.append(f"element {index} is not a mapping"); continue
                missing = [k for k in ("elementId", "elementType", "bounds") if k not in element]
                if missing:
                    problems.append(f"element {element.get('elementId', index)} lacks {missing}")
                elif element["elementType"] not in ELEMENT_TYPES:
                    problems.append(f"element {element['elementId']}: elementType must be one of {sorted(ELEMENT_TYPES)}")
                elif element["elementType"] == "text" and not isinstance(element.get("content"), dict):
                    problems.append(f"text element {element['elementId']} needs content: {{text: ...}}")
                if len(problems) >= 5:
                    break
        if problems:
            raise ValueError(f"Saved {file.name}, but it is not a valid PPTD page: {problems}. Fix this page before "
                             f"writing others (references/pptd.md). A .page looks like:\n{self.PAGE_EXAMPLE}")
        return tables

    def shell(self, command, timeout=60) -> Any:
        if not self.config.shell:
            raise ValueError("Shell is disabled for this run")
        return run_process(command, self.workspace, min(timeout, max(0.01, self.deadline - time.monotonic())), shell=True)

    def _record_research_access(self, kind, url) -> Any:
        accessed = _tools.date.today().isoformat()
        self.state.setdefault("research_accesses", []).append({"accessed": accessed, "kind": kind, "url": url})
        return accessed

    def _research_guidance(self, result) -> Any:
        if not self.state.get("editing") and not self.state.get("research_planning_sent"):
            self.state["research_planning_sent"] = True
            result["deck_planning"] = RESEARCH_PLANNING + (PACK_RESEARCH_NOTE if enabled_packs() else "")
        return result

    def web_search(self, query, search_type="web", top_k=5, time_range=None, download=False, save_dir="web-images") -> Any:
        if download and search_type != "image":
            raise ValueError("download applies to search_type='image' only")
        used = self.state.get("web_search_calls", 0)
        if used >= _tools.MAX_WEB_SEARCHES:
            raise ValueError(f"web search budget reached ({_tools.MAX_WEB_SEARCHES} calls); build the deck from what you already found")
        target = self.path(save_dir, write=True) if download else None
        self.state["web_search_calls"] = used + 1
        items = websearch.raw_search(query, search_type, top_k, time_range)
        unfiltered = False
        if not items and time_range:
            # The backend's time filter is unreliable (week/month often return nothing for queries that
            # have recent hits); retry once unfiltered and say so, since every result carries its date.
            items, unfiltered = websearch.raw_search(query, search_type, top_k, None), True
        results = [websearch.compact(item, search_type) for item in items[:top_k]]
        accessed = self._record_research_access("search", results[0]["url"] if results else query) if enabled_packs() else None
        log = self.workspace / "research" / "web-search" / f"{used + 1:02d}-{search_type}.json"
        atomic_json(log, {"query": query, "search_type": search_type, "time_range": time_range,
                          **({"accessed": accessed} if accessed else {}), "results": items})
        saved = 0
        if target is not None:
            for index, entry in enumerate(results, 1):
                if not entry.get("image_url"):
                    continue
                if self.deadline - time.monotonic() < 60:
                    entry["download_error"] = "skipped: task deadline near"
                    continue
                try:
                    info = websearch.download_image(entry["image_url"], target,
                                                    websearch.stem_for(query, index, entry["image_url"]))
                    entry["saved"] = str(info["path"].relative_to(self.workspace))
                    self._remember_saved_image(entry["saved"])
                    entry["size"] = f"{info['width']}x{info['height']}"
                    if enabled_packs():
                        entry["accessed"] = self._record_research_access("download_image", entry["image_url"])
                    saved += 1
                except Exception as exc:
                    entry["download_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        if search_type == "image":
            # Baidu image hits carry the title of the page that hosts the picture (often an unrelated news
            # headline). some models discarded on-topic photos on non-ASCII titles without inspecting them.
            for entry in results:
                if "title" in entry:
                    entry["page_title"] = entry.pop("title")
        result = {"query": query, "search_type": search_type, "count": len(results), "results": results,
                  "full_results": str(log.relative_to(self.workspace)),
                  "searches_left": _tools.MAX_WEB_SEARCHES - used - 1}
        sheet_note = ""
        saved_files = [(str(i), self.workspace / e["saved"]) for i, e in enumerate(results, 1) if e.get("saved")]
        if saved_files and getattr(self.config, "vision", False):
            queue = self.state.setdefault("queued_images", [])
            if len(queue) < 8:
                sheet = websearch.contact_sheet(saved_files, log.with_name(log.stem + "-contact.png"))
                queue.append({"type": "local_image", "path": str(sheet), "sha256": digest(sheet)})
                result["contact_sheet"] = str(sheet.relative_to(self.workspace))
                result["contact_sheet_labels"] = {label: str(path.relative_to(self.workspace)) for label, path in saved_files}
                sheet_note = (" A numbered contact sheet of them is attached to your next call (labels map to "
                              "contact_sheet_labels): judge each by what the picture shows. page_title is the title of "
                              "the page hosting the image and often says nothing about it.")
        if accessed:
            result.update(accessed=accessed, accessed_note="本次检索日期，不是结果发布日期；搜索不等于读过正文")
        if unfiltered:
            result["time_range_note"] = f"no results with time_range={time_range}; these are unfiltered, check each date"
        if not results:
            result["next"] = "No results; try a shorter or differently worded query, or continue without it."
        elif target is not None:
            result["next"] = (f"{saved} image(s) saved.{sheet_note} view_image a candidate before placing it; use only images "
                              "that show the actual subject. PPTD image src is relative to the project and must stay inside it.")
        return self._research_guidance(result)

    def fetch_url(self, url, max_chars=8000, save_dir="web-images") -> Any:
        used = self.state.get("page_fetch_calls", 0)
        if used >= MAX_PAGE_FETCHES:
            raise ValueError(f"page fetch budget reached ({MAX_PAGE_FETCHES}); build the deck from what you already read")
        target = self.path(save_dir, write=True)
        self.state["page_fetch_calls"] = used + 1
        try:
            page = websearch.fetch_page(url)
        except websearch.SearchError as exc:
            # gs-v2c: every run tried the GitHub README; the network timed out each time (dev containers cannot
            # reach github.com) and the deck then fell back to marketing claims without saying so.
            if enabled_packs() and (urlsplit(url).hostname or "").lower().endswith(websearch.REPO_HOSTS + ("githubusercontent.com",)):
                raise ValueError(f"{exc}. The repository is unreachable from here; do not retry it. Present capabilities "
                                 "taken only from the product site as 官网介绍 (not verified against code), and do not "
                                 "describe multi-device, roadmap or beta features as working today.") from None
            raise
        if page["kind"] == "image":
            info = websearch.save_image_bytes(page["data"], target, websearch.stem_for("page", used + 1, page["url"]))
            self._remember_saved_image(str(info["path"].relative_to(self.workspace)))
            result = {"url": page["url"], "saved": str(info["path"].relative_to(self.workspace)),
                      "size": f"{info['width']}x{info['height']}", "fetches_left": MAX_PAGE_FETCHES - used - 1,
                      "next": "view_image it before placing it; PPTD image src is relative to the project."}
            if enabled_packs():
                result["accessed"] = self._record_research_access("fetch_image", page["url"])
                result["accessed_note"] = "本次图片抓取日期，不是图片发布日期"
            return result
        text = page["text"]
        log = self.workspace / "research" / "web-pages" / f"{used + 1:02d}.md"
        log.parent.mkdir(parents=True, exist_ok=True)
        # Packs only (default creation returns stay frozen): gs-v2 decks wrote 2025-11 / 2026-12 as access dates.
        accessed = self._record_research_access("fetch_page", page["url"]) if enabled_packs() else None
        stamp = f"accessed {accessed}\n" if accessed else ""
        log.write_text(f"# {page['title']}\n{page['url']}\n{stamp}\n{text}\n", encoding="utf-8")
        result = {"url": page["url"], "title": page["title"], "accessed": accessed, "description": page["description"],
                  "chars": len(text), "text": text[:max_chars],
                  "links": page["links"][:40], "images": page["images"][:15],
                  "saved_text": str(log.relative_to(self.workspace)), "fetches_left": MAX_PAGE_FETCHES - used - 1}
        if accessed:
            result["accessed_note"] = "本次页面读取日期，不是内容发布日期"
        if len(text) > max_chars:
            result["truncated"] = f"showing {max_chars} of {len(text)} chars; read_file {result['saved_text']} for the rest"
        if websearch.reliability(page["url"]):
            result["reliability"] = websearch.reliability(page["url"])
        if len(text) < 200:
            result["note"] = "little static text (page may be rendered by JavaScript); try its links, a sub-page or web_search snippets"
        if enabled_packs():
            result.update(websearch.status_hints(page["url"], text, page["links"]))
        return self._research_guidance({k: v for k, v in result.items() if v not in ("", None, [])})

    def read_skill(self, name, resource="SKILL.md") -> Any:
        result = self.skills.read(name, resource)
        if (name == "ppt-maker" and free_cover_enabled(self.state)
                and (resource.endswith("create.md") or resource.endswith("style.md"))):
            result["cover_design"] = COVER_GUIDANCE
        if resource.endswith("create.md") and not self.state.get("editing") and enabled_packs():
            # opt40 round 2: after research the model read create.md first and never looked at the pack.
            result["style_pack_check"] = ("Before planning with this file, check the scenario style packs in your "
                                          "instructions. If one clearly matches this request, read its style.md and use "
                                          "init_deck(style=...) instead; this file then only supplies evidence and review rules.")
        if (resource.endswith("create.md") and not self.state.get("editing")
                and (self.state.get("web_search_calls") or self.state.get("page_fetch_calls"))):
            # Models read create.md after researching and then followed its 8-10 page default (opt38 b).
            self.state["research_planning_sent"] = True
            result["research_deck_override"] = ("You researched this deck, so these rules replace the page-count "
                                                "default and extend the planning rules in this file: " + RESEARCH_PLANNING
                                                + (PACK_RESEARCH_NOTE if enabled_packs() else ""))
        marker = f"{name}/{resource}"
        if marker not in self.state["loaded_skills"]:
            self.state["loaded_skills"].append(marker)
        return result

    def update_notes(self, content) -> dict[str, Any]:
        self.state["notes"] = content[:18000]
        return {"saved": True, "characters": len(self.state["notes"])}

    def choose_cover_direction(self, path, directions, selected=None) -> Any:
        file = self.path(path)
        relative = file.relative_to(self.workspace).as_posix()
        return choose_direction(self.state, relative, directions, selected=selected)

    def recolor_image(self, path, output, source_color, target_color, hue_tolerance=35) -> dict[str, Any]:
        context = self.state.get("editing") or {}
        if context.get("policy") != "restyle":
            raise ValueError("recolor_image is for configured restyle edits of decorative backgrounds/illustrations; call configure_edit first")
        result = recolor_image_file(self.path(path), self.path(output, write=True),
                                    source_color, target_color, hue_tolerance)
        return {**result,
                "next": "Point the decorative image src (patch_pptd) or page background.src (edit_file) to the new PNG, relative to the PPTD project. Keep the existing crop, bounds and opacity. Reuse this file wherever that same decoration appears; render and review the changed pages."}
