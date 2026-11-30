from __future__ import annotations

import hashlib
import json
import math
import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from pptx import Presentation

from .common import norm, result


def deterministic(case: dict, deck: dict) -> list[dict]:
    out = []
    for item in case["criteria"]:
        method = item["method"]
        if method.startswith("judge_"):
            continue
        expected = item["expected"]
        slides = [s for s in deck["slides"] if not item.get("pages") or s["page"] in item["pages"]]
        missing_pages = set(item.get("pages", [])) - {s["page"] for s in slides}
        if missing_pages:
            out.append(result(item["id"], item["dimension"], "fail", f"指定页面不存在：{sorted(missing_pages)}",
                              critical=item.get("critical", False), method=method))
            continue
        evidence = []
        matched = []
        for exp in expected:
            if method == "fact_binding":
                # Deliberately narrow: the label and expected value must bind on
                # the same text line; never claim arbitrary semantic equivalence.
                pattern = re.escape(norm(exp["label"])) + r"[:：=]?" + re.escape(exp["value"]) + r"(?![\d.])" + re.escape(norm(exp.get("unit", "")))
                for slide in slides:
                    for line in slide["text"].splitlines():
                        if re.search(pattern, norm(line)):
                            evidence.append({"page": slide["page"], "quote": line})
                            matched.append(exp)
                            break
                    else:
                        continue
                    break
            else:
                pages = [s for s in slides if norm(exp) in norm(s["text"])]
                if pages:
                    matched.append(exp)
                    for page in pages:
                        evidence.append({"page": page["page"], "quote": exp})
        passed = not matched if method == "absent" else len(matched) == len(expected)
        reason = f"检查 {len(expected)} 项，命中 {len(matched)} 项"
        if method == "fact_binding":
            reason += "（仅标签与原值同一行的窄绑定校验）"
        if not passed and method != "absent":
            reason += f"；未满足：{[x for x in expected if x not in matched]}"
        out.append(result(item["id"], item["dimension"], "pass" if passed else "fail", reason,
                          critical=item.get("critical", False), evidence=evidence, method=method))
    return out


def chart_suspects(deck: dict) -> list[dict]:
    out = []
    for slide in deck["slides"]:
        for ci, chart in enumerate(slide["charts"]):
            series = chart["series"]
            for i, first in enumerate(series):
                vals = first["values"]
                for j in range(i + 1, len(series)):
                    if vals and any(v is not None for v in vals) and vals == series[j]["values"]:
                        out.append({"kind": "duplicate_series", "page": slide["page"], "chart": ci,
                                    "series": [first["name"], series[j]["name"]], "values": vals,
                                    "certainty": "suspect", "severity": "P1",
                                    "reason": "两个系列数值向量相同；可能合法相等，需对照源表，不能仅凭此定数据 P0"})
    return out


def chart_coverage(case: dict, deck: dict) -> list[dict]:
    out = []
    for idx, requirement in enumerate(case["constraints"].get("chart_requirements", [])):
        page = requirement["page"]
        actual = [{"categories": chart["categories"], **s} for chart in deck["slides"][page - 1]["charts"] for s in chart["series"]] if page <= deck["page_count"] else []
        for n, expected in enumerate(requirement["series"]):
            if not actual and page <= deck["page_count"]:
                out.append(result(f"chart.{idx}.{n}", "source_fidelity", "unknown", "未提取到原生图表，可能是形状手绘；需要视觉核对，不能判定系列已丢失", critical=True))
                continue
            found = [s for s in actual if norm(s["name"]) in {norm(v) for v in expected.get("names", [expected["name"]])}]
            same = [s for s in found if (not expected.get("categories") or s["categories"] == expected["categories"])
                    and (not expected.get("plot_type") or expected["plot_type"].lower() in s.get("plot_type", "").lower())
                    and len(s["values"]) == len(expected["values"]) and all(
                a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
                for a, b in zip(s["values"], expected["values"]))]
            unique = len(found) == 1 and bool(same)
            out.append(result(f"chart.{idx}.{n}", "source_fidelity", "pass" if unique else "fail",
                              f"源数据要求系列「{expected['name']}」：{'名称与数值均唯一匹配' if unique else '未找到唯一完整映射，或存在同名冲突'}",
                              critical=True, evidence=[{"page": page, "expected": expected, "actual": actual}]))
        if requirement.get("exhaustive") and actual:
            allowed = {norm(name) for e in requirement["series"] for name in e.get("names", [e["name"]])}
            extra = [s for s in actual if norm(s["name"]) not in allowed]
            out.append(result(f"chart.{idx}.extra", "source_fidelity", "fail" if extra else "pass", "按案例明确的封闭系列要求检查额外系列", critical=True,
                              evidence=[{"page": page, "extra_series": extra}] if extra else []))
    return out


def trace_check(path: Path | None, required: bool, expected_pages: int | None = None,
                deck_sha256: str | None = None) -> tuple[list[dict], dict]:
    if path is None:
        return ([result("delivery.review_evidence", "delivery", "unknown", "未提供 trace，无法核验复核执行", critical=True)] if required else []), {"available": False}
    events = []
    try:
        for line in path.read_text().splitlines():
            if line.strip():
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    raise ValueError("trace 事件不是对象")
                events.append(obj)
    except (ValueError, OSError) as exc:
        return [result("delivery.review_evidence", "delivery", "error", str(exc), critical=required)], {"available": True, "parse_error": str(exc)}
    calls = [e for e in events if e.get("kind") == "llm_call"]
    zero = [e for e in events if e.get("kind") == "gate" and re.search(r"复核(?:轮数)?\s*[:：=]?\s*0\s*(?:轮)?", str(e.get("verdict", "")))]
    positive = [e for e in events if e.get("kind") == "vlm_call" and not e.get("error")]
    summary = {"available": True, "events": len(events), "recorded_llm_events": len(calls),
               "recorded_vlm_events": len(positive), "explicit_zero_review": zero,
               "generation_wall_s_observed": max((e["t"] for e in events if type(e.get("t")) in {int, float} and math.isfinite(e["t"])), default=None),
               "generation_token_usage": None,
               "note": "事件计数不等于完整 HTTP 调用数；缺少事件不能证明从未调用。"}
    if zero:
        check = result("delivery.review_evidence", "delivery", "fail", "交付事件明确自报复核 0 轮；旁路、服务失败或其他根因需另查", critical=required,
                       evidence=[{"artifact": str(path), "event": e} for e in zero])
        return [check], summary
    if required:
        covered = set()
        for ev in positive:
            if not deck_sha256 or ev.get("deck_sha256") != deck_sha256 or not (ev.get("status") in {"completed", "pass"} or ev.get("ok") is True):
                continue
            nums = ev.get("pages", [ev["page"]] if "page" in ev else [])
            if isinstance(nums, list):
                covered.update(n for n in nums if type(n) is int and n > 0)
        complete = bool(expected_pages and set(range(1, expected_pages + 1)).issubset(covered))
        return [result("delivery.review_evidence", "delivery", "pass" if complete else "unknown",
                       "已观察到绑定同一最终文件 hash 的全页成功复核事件" if complete else "缺少绑定最终文件 hash 的全页成功复核证据，不能仅凭 VLM 事件判通过", critical=True,
                       evidence=[{"artifact": str(path), "event": e} for e in positive])], summary
    return [], summary


def _page_parts(path: Path) -> list[dict]:
    names = [str(s.part.partname).lstrip("/") for s in Presentation(path).slides]
    packages = []
    with zipfile.ZipFile(path) as z:
        members = set(z.namelist())
        pres = ET.fromstring(z.read("ppt/presentation.xml"))
        settings = [ET.tostring(c) for c in pres if c.tag.rsplit("}", 1)[-1] in {"sldSz", "notesSz", "defaultTextStyle", "embeddedFontLst"}]
        shared = {"__presentation_settings__": hashlib.sha256(repr(sorted(pres.attrib.items())).encode() + b"".join(settings)).hexdigest()}
        for part in members:
            if part == "ppt/tableStyles.xml" or part.startswith("ppt/fonts/"):
                shared[part] = hashlib.sha256(z.read(part)).hexdigest()
        for page in names:
            signatures, pending = dict(shared), [page]
            while pending:
                part = pending.pop()
                if part in signatures:
                    continue
                if part not in members:
                    raise ValueError(f"OOXML 缺少被引用部件：{part}")
                content = z.read(part)
                signatures[part] = hashlib.sha256(content).hexdigest()
                rels = posixpath.join(posixpath.dirname(part), "_rels", posixpath.basename(part) + ".rels")
                if rels in members:
                    rcontent = z.read(rels)
                    signatures[rels] = hashlib.sha256(rcontent).hexdigest()
                    for rel in ET.fromstring(rcontent):
                        if rel.get("TargetMode") == "External":
                            continue
                        target = unquote(rel.get("Target", ""))
                        pending.append(posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join(posixpath.dirname(part), target)))
            packages.append(signatures)
    return packages


def keep_pages_check(original: Path, final: Path, changed_pages: list[int]) -> dict:
    """Compare slide XML AND dependency closures, including charts/media/theme."""
    before, after = _page_parts(original), _page_parts(final)
    if len(before) != len(after):
        return result("delivery.keep_pages", "delivery", "unknown", "页数变化，缺少显式页映射，不能进行按页号保留判定", critical=True)
    if any(p > len(before) for p in changed_pages):
        raise ValueError("changed_pages 超出原稿页数")
    diffs, checked = [], []
    for page, (a, b) in enumerate(zip(before, after), 1):
        if page in changed_pages:
            continue
        checked.append(page)
        parts = [key for key in sorted(set(a) | set(b)) if a.get(key) != b.get(key)]
        if parts:
            diffs.append({"page": page, "changed_parts": parts})
    return result("delivery.keep_pages", "delivery", "fail" if diffs else "pass",
                  f"按用户冻结范围检查 {len(checked)} 个 keep 页及其 OOXML 依赖，变化 {len(diffs)} 页",
                  critical=True, evidence=diffs)
