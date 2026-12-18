"""Collect producer artifacts as untrusted evidence; verify claims against native PPT.

This module never imports or executes producer code. Optional quality contracts
are frozen in the case; heuristics alone emit observations, not hard failures.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from yaml import YAMLError

from .common import digest, load_document, norm, result

MAX_FILE_BYTES = 2_000_000


def discover_artifacts(deck: Path, case: dict, *, project_roots=()) -> dict:
    root = Path(case.get("artifact_dir", deck.parent)).resolve()
    bundle = {"status": "unavailable", "root": str(root), "inputs": {}, "errors": [], "pages": [], "design": None}

    def read(path) -> Any:
        resolved = path.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file() or resolved.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("附件越界、非文件或超过 2MB")
        bundle["inputs"][str(resolved)] = digest(resolved)
        return load_document(resolved)

    candidates = [(root / name, root) for name in ("design.json", "deck.pptd")]
    for folder in project_roots:
        folder = Path(folder).resolve()
        if folder.is_relative_to(root):
            candidates.extend((path, folder) for path in sorted(folder.glob('*.pptd')) if path != root / 'deck.pptd')
    for p, project in candidates:
        name = p.name
        if not p.exists():
            continue
        try:
            obj = read(p)
            bundle["status"] = "collected"
            if name == "design.json":
                pages = obj.get("pages")
                if not isinstance(pages, list) or len(pages) > 500 or any(not isinstance(s, dict) for s in pages):
                    raise ValueError("design.pages 必须为至多 500 项的对象数组")
                bundle["design"] = [{k: s.get(k) for k in ("name", "intent", "pageType") if isinstance(s.get(k), str)} for s in pages]
            else:
                pages = obj.get("pages")
                if not isinstance(pages, list) or len(pages) > 500 or any(not isinstance(s, str) for s in pages):
                    raise ValueError("deck.pptd.pages 必须为至多 500 项的路径数组")
                for index, relative in enumerate(pages, 1):
                    try:
                        path = project / relative
                        if path.suffix != ".page":
                            raise ValueError("页附件必须为 .page")
                        doc = read(path)
                        elements = doc.get("elements")
                        if not isinstance(elements, list):
                            raise ValueError("页附件缺少 elements")
                        texts = []
                        for element in elements:
                            if not isinstance(element, dict) or element.get("elementType") != "text":
                                continue
                            c = element.get("content")
                            text = c.get("text") if isinstance(c, dict) else "".join(str(v.get("text", "")) for v in c if isinstance(v, dict)) if isinstance(c, list) else None
                            if isinstance(text, str) and text.strip():
                                texts.append({"element_id": element.get("elementId") if isinstance(element.get("elementId"), str) else None, "text": text})
                        bundle["pages"].append({"page": index, "path": str(path.resolve()), "texts": texts})
                    except (ValueError, OSError, TypeError, YAMLError) as exc:
                        bundle["errors"].append({"page": index, "reason": f"{type(exc).__name__}: {str(exc)[:150]}"})
        except (ValueError, OSError, TypeError, YAMLError) as exc:
            bundle["errors"].append({"file": name, "reason": f"{type(exc).__name__}: {str(exc)[:150]}"})
    note = root / "delivery-note.md"
    if note.exists():
        try:
            resolved = note.resolve()
            if not resolved.is_relative_to(root) or note.stat().st_size > MAX_FILE_BYTES:
                raise ValueError("交付说明越界或超过 2MB")
            bundle["inputs"][str(resolved)] = digest(resolved)
            # Selected author claims, never treated as verified completion evidence.
            bundle["delivery_observations"] = [line[:800] for line in note.read_text(encoding="utf-8").splitlines()
                                                  if re.match(r"^- (?:复核|第\s*\d+\s*轮|error|warn)", line)][:50]
        except (ValueError, OSError) as exc:
            bundle["errors"].append({"file": note.name, "reason": str(exc)[:150]})
    if bundle["errors"]:
        bundle["status"] = "partial"
    return bundle


def _native_quote(slide, text) -> bool:
    return any(norm(s["text"]) == norm(text) for s in slide["shapes"] if s.get("text"))


def collect_evidence(case: dict, deck: dict, bundle: dict) -> tuple[list, dict]:
    policy = case.get("evidence_policy", {})
    facts, checks, alignment = [], [], []
    design = bundle.get("design") or []
    for page in bundle["pages"]:
        p = page["page"]
        if not 1 <= p <= deck["page_count"] or p > len(design):
            continue
        intent = design[p - 1].get("intent", "")
        alignment.append({"page": p, "texts": len(page["texts"]),
                          "matched": sum(_native_quote(deck["slides"][p - 1], e["text"]) for e in page["texts"])})
        for element in page["texts"]:
            text = element["text"]
            # Exact prefix in native text proves source truncation, not visual clipping.
            if 12 <= len(text) <= len(intent) and intent.startswith(text) and _native_quote(deck["slides"][p - 1], text):
                prefix = len(text) < len(intent)
                facts.append({"kind": "native_design_prefix" if prefix else "native_design_copy", "page": p, "quote": text,
                              "prefix_chars": len(text), "element_id": element["element_id"], "artifact": page["path"],
                              "design_intent": intent,
                              "interpretation": "这段文字已以设计说明的前缀写入原生 PPT；截短在渲染前已存在，不能据此断言渲染器裁掉完整原文。" if prefix else "原生 PPT 中出现了完整设计意图文本；文字存在不等于用途合理。"})
    markers = re.compile(r"读者任务\s*[：:]|构图与.{0,24}(?:一致|过渡页)|(?:字号|深墨绿整页|方角细线徽章)")
    leaked = [f for f in facts if markers.search(f["quote"])]
    if "deny_design_metadata" in policy:
        if not policy["deny_design_metadata"]:
            checks.append(result("evidence.design_metadata", "communication", "not_applicable", "案例未禁止在正文展示设计说明"))
        elif leaked:
            checks.append(result("evidence.design_metadata", "communication", "fail", "设计说明前缀已写入原生正文，且含内部设计术语", critical=True, evidence=leaked))
        elif bundle["status"] in {"unavailable", "partial"} or len(bundle["pages"]) != deck["page_count"] or len(design) != deck["page_count"] or any(a["matched"] != a["texts"] or not a["texts"] for a in alignment):
            checks.append(result("evidence.design_metadata", "communication", "unknown", "附件缺失、不完整或与最终原文未完全对齐，不能确认设计说明没有泄露", critical=True))
        else:
            checks.append(result("evidence.design_metadata", "communication", "pass", "本次完整页附件与原生文本比对未发现含内部术语的设计说明前缀；不覆盖其他形式的语义泄露", critical=True))

    width, height = deck["size_emu"]
    footers = []
    for slide in deck["slides"]:
        for shape in slide["shapes"]:
            x, y, w, h = shape["bounds_emu"]
            text = shape.get("text", "").strip()
            if not shape["nested"] and None not in (x, y, w, h) and x >= .55 * width and y >= .85 * height:
                m = re.fullmatch(r"(\d{1,3})(?:\s*/\s*(\d{1,3}))?", text)
                if m:
                    footers.append({"page": slide["page"], "quote": text, "value": int(m[1]), "total": int(m[2]) if m[2] else None, "bounds_emu": shape["bounds_emu"]})
    duplicate_values = {f["value"] for f in footers if sum(g["value"] == f["value"] for g in footers) > 1}
    for value in sorted(duplicate_values):
        facts.append({"kind": "repeated_footer_candidate", "value": value, "pages": [f["page"] for f in footers if f["value"] == value],
                      "interpretation": "右下角数字候选重复；是否错误由冻结的页码规则判断，不猜测分节重编号。"})
    nav = policy.get("navigation", {})
    if nav.get("page_numbers"):
        cfg = nav["page_numbers"]
        excluded = cfg.get("exclude", [])
        styles = {"two_digit": lambda n: f"{n:02d}", "integer": str,
                  "fraction": lambda n: f"{n}/{deck['page_count']}", "two_digit_fraction": lambda n: f"{n:02d}/{deck['page_count']}"}
        wrong, missing = [], []
        for p in range(1, deck["page_count"] + 1):
            if p in excluded:
                continue
            group = [f for f in footers if f["page"] == p]
            if len(group) != 1:
                missing.append(p)
            elif group[0]["quote"] != styles[cfg["format"]](p):
                wrong.append({**group[0], "expected": styles[cfg["format"]](p)})
        checks.append(result("evidence.page_numbers", "visual_quality", "fail" if wrong else "unknown" if missing else "pass",
                             f"按冻结的实际页序/{cfg['format']} 检查：不符 {len(wrong)} 页，候选缺失或多义 {missing}", evidence=wrong + [{"page": p, "observation": "缺少唯一页码候选"} for p in missing]))
    chapter_errors, chapter_missing = [], []
    chinese = {v: i for i, v in enumerate(["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十"])}
    for section in nav.get("sections", []):
        for p in section["pages"]:
            if p > deck["page_count"]:
                chapter_missing.append(p)
                continue
            for shape in deck["slides"][p - 1]["shapes"]:
                bounds = shape["bounds_emu"]
                if shape["nested"] or bounds[1] is None or not (bounds[1] < height * .15 or bounds[1] > height * .85):
                    continue
                text = shape.get("text", "")
                match = re.search(r"第([一二三四五六七八九十\d]+)章\s*" + re.escape(section["title"]), text)
                if match:
                    ordinal = int(match[1]) if match[1].isdigit() else chinese.get(match[1])
                    if ordinal is not None and ordinal != section["number"]:
                        chapter_errors.append({"page": p, "quote": text, "expected_chapter": section["number"]})
    if nav.get("sections"):
        checks.append(result("evidence.chapter_labels", "task_coverage", "fail" if chapter_errors else "unknown" if chapter_missing else "pass", f"眉标/页脚中可识别的章节文字与冻结映射核对；未要求每页必须出现章节文字；缺失页 {chapter_missing}", evidence=chapter_errors))
    system_signals = []
    systems = policy.get("systems")
    if systems:
        allowed = {norm(v) for v in systems["names"] + systems.get("generic_terms", ["办公系统"])}
        allowed.update(norm(v) for v in systems.get("aliases", {}))
        pattern = re.compile(r"(?:登录|开通|进入|使用|在|[、，：:\s]|^)([\u4e00-\u9fffA-Za-z0-9]{2,8}系统)")
        inventory_pages = systems["inventory_pages"]
        inventory_text = norm("\n".join(s["text"] for s in deck["slides"] if s["page"] in inventory_pages))
        missing_names = [n for n in systems["names"] if norm(n) not in inventory_text]
        for slide in deck["slides"]:
            if slide["page"] in inventory_pages:
                continue
            for text in slide["text"].splitlines():
                for m in pattern.finditer(text):
                    term = m[1]
                    if norm(term) not in allowed and not re.search(r"(?:[一二三四五六七八九十\d]+个|所有|各个|各类)系统$", term):
                        system_signals.append({"page": slide["page"], "quote": text, "term": term,
                                               "inventory_pages": inventory_pages, "support": "suspect"})
        # A missing alias is a question for the reviewer, not proof of a seventh system.
        facts.extend({"kind": "unmapped_system_candidate", **s} for s in system_signals)
        checks.append(result("evidence.system_names", "communication", "unknown" if system_signals or missing_names else "pass",
                             f"发现清单外系统名称候选，或指定清单页缺少登记项 {missing_names}；需核实别名/模块关系" if system_signals or missing_names else "窄格式系统名称扫描未发现清单外候选；不是完整实体识别", evidence=system_signals))
    return checks, {"status": "completed", "facts": facts, "footer_candidates": footers,
                    "artifacts_status": bundle["status"], "artifact_errors": bundle["errors"], "artifact_alignment": alignment,
                    "note": "facts 表示可重复核对的文本关系；词语候选与几何信号不自动等同于质量缺陷。"}


def qualify_claims(findings, facts) -> Any:
    notes = []
    prefixes = {f["page"]: f for f in facts if f["kind"] == "native_design_prefix"}
    for finding in findings:
        for evidence in finding.get("evidence", []):
            p = evidence.get("page")
            if p in prefixes and re.search(r"截断|裁切|溢出", finding.get("reason", "") + json.dumps(evidence, ensure_ascii=False)):
                note = {"finding_id": finding["id"], "page": p, "kind": "causal_limit",
                        "reason": prefixes[p]["interpretation"], "quote": prefixes[p]["quote"], "support": "verified_text_relation"}
                if note not in notes:
                    notes.append(note)
                    finding.setdefault("review_notes", []).append(note)
    return notes
