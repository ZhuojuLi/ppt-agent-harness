from __future__ import annotations

from pathlib import Path

from .common import DIMENSIONS, load_document

METHODS = {"contains", "absent", "fact_binding", "judge_content", "judge_visual"}


def load_case(path: Path) -> dict:
    case = load_document(path)
    if case.get("schema_version") != 1:
        raise ValueError("案例 schema_version 必须为 1")
    for key in ("id", "query", "scenario", "split"):
        if not isinstance(case.get(key), str) or not case[key].strip():
            raise ValueError(f"案例缺少 {key}")
    if case["split"] not in {"development", "validation", "test", "calibration"}:
        raise ValueError("split 无效")
    criteria = case.get("criteria")
    if not isinstance(criteria, list) or not criteria:
        raise ValueError("案例必须有冻结的 criteria")
    ids = set()
    for item in criteria:
        if not isinstance(item, dict):
            raise ValueError("检查项必须是对象")
        cid = item.get("id")
        if not isinstance(cid, str) or not cid or cid in ids or cid.startswith(("delivery.", "chart.", "evidence.", "edit.")):
            raise ValueError("检查项 id 为空、重复或占用保留命名空间")
        ids.add(cid)
        if item.get("method") not in METHODS or item.get("dimension") not in DIMENSIONS:
            raise ValueError(f"检查项 {cid} 的 method/dimension 无效")
        if not isinstance(item.get("description"), str) or not item["description"].strip():
            raise ValueError(f"检查项 {cid} 缺少 description")
        if not isinstance(item.get("critical", False), bool):
            raise ValueError(f"检查项 {cid} critical 必须是布尔值")
        if "pages" in item and (not isinstance(item["pages"], list) or not item["pages"] or any(type(v) is not int or not 1 <= v <= 500 for v in item["pages"])):
            raise ValueError(f"检查项 {cid} pages 必须为非空正整数数组")
        if item["method"] in {"contains", "absent"}:
            expected = item.get("expected")
            if not isinstance(expected, list) or not expected or any(not isinstance(v, str) or not v for v in expected):
                raise ValueError(f"检查项 {cid} expected 必须为非空字符串数组")
        if item["method"] == "fact_binding":
            expected = item.get("expected")
            if not isinstance(expected, list) or not expected or any(
                not isinstance(v, dict) or not all(isinstance(v.get(k), str) and v[k] for k in ("label", "value"))
                for v in expected
            ):
                raise ValueError(f"检查项 {cid} expected 需要 label/value 对象数组")
    constraints = case.get("constraints", {})
    if not isinstance(constraints, dict):
        raise ValueError("constraints 必须为对象")
    low, high = constraints.get("min_pages", 1), constraints.get("max_pages", 500)
    if type(low) is not int or type(high) is not int or not (1 <= low <= high <= 500):
        raise ValueError("页数上下限无效")
    changed = constraints.get("changed_pages", [])
    if not isinstance(changed, list) or any(type(v) is not int or v < 1 for v in changed) or len(changed) != len(set(changed)):
        raise ValueError("changed_pages 必须为正整数数组且不重复")
    if "changed_pages" in constraints and not case.get("original"):
        raise ValueError("changed_pages 需要 original 原稿")
    if not isinstance(constraints.get("require_visual_review", False), bool):
        raise ValueError("require_visual_review 必须为布尔值")
    if "producer_review_policy" in constraints:
        if constraints["producer_review_policy"] not in {"full_page", "overview_first"}:
            raise ValueError("producer_review_policy 必须为full_page或overview_first")
        if constraints.get("require_visual_review") is False:
            raise ValueError("producer_review_policy不能与require_visual_review:false同时使用")
        constraints["require_visual_review"] = True
        if constraints["producer_review_policy"] == "overview_first" and not case.get("original"):
            raise ValueError("overview_first需要原稿编辑任务")
    editing = case.get("editing")
    if editing is not None:
        if not isinstance(editing, dict) or set(editing) - {"policy", "target_pages", "notes_policy"} or not case.get("original"):
            raise ValueError("editing需要original及明确的policy/target_pages/notes_policy")
        if editing.get("policy") not in {"restyle", "expand", "shrink", "rewrite"}:
            raise ValueError("editing.policy无效")
        if type(editing.get("target_pages")) is not int or not 1 <= editing["target_pages"] <= 500:
            raise ValueError("editing.target_pages需要1–500内的页数")
        if editing.get("notes_policy", "preserve") not in {"preserve", "not_required"}:
            raise ValueError("editing.notes_policy无效")
        editing.setdefault("notes_policy", "preserve")
    requirements = constraints.get("chart_requirements", [])
    if not isinstance(requirements, list):
        raise ValueError("chart_requirements 必须为数组")
    import math
    for req in requirements:
        if not isinstance(req, dict) or type(req.get("page")) is not int or not 1 <= req["page"] <= 500 or not isinstance(req.get("series"), list) or not req["series"]:
            raise ValueError("chart_requirements 需要 page 和非空 series")
        if "exhaustive" in req and not isinstance(req["exhaustive"], bool):
            raise ValueError("exhaustive 必须是布尔值")
        for series in req["series"]:
            if not isinstance(series, dict) or not isinstance(series.get("name"), str) or not series["name"] or not isinstance(series.get("values"), list) or not series["values"]:
                raise ValueError("预期系列需要 name 和非空 values")
            if any(type(v) not in {int, float} or not math.isfinite(v) for v in series["values"]):
                raise ValueError("预期系列 values 必须为有限数值")
            if "names" in series and (not isinstance(series["names"], list) or not series["names"] or any(not isinstance(n, str) or not n for n in series["names"])):
                raise ValueError("系列别名 names 无效")
            if "categories" in series and (not isinstance(series["categories"], list) or len(series["categories"]) != len(series["values"]) or any(not isinstance(v, str) for v in series["categories"])):
                raise ValueError("系列 categories 必须与 values 一一对应")
            if "plot_type" in series and (not isinstance(series["plot_type"], str) or not series["plot_type"]):
                raise ValueError("plot_type 无效")
    case["constraints"] = {**constraints, "min_pages": low, "max_pages": high}
    _validate_evidence_policy(case.get("evidence_policy", {}))
    for key in ("artifact_dir", "producer_workspace"):
        if not case.get(key):
            continue
        if not isinstance(case[key], str):
            raise ValueError(key + "必须为目录路径")
        folder = Path(case[key]).expanduser()
        folder = (path.parent / folder).resolve() if not folder.is_absolute() else folder.resolve()
        if not folder.is_dir():
            raise ValueError("artifact_dir 不存在")
        case[key] = str(folder)
    for key in ("deck", "source", "original", "trace", "reference", "producer_result"):
        if case.get(key):
            if not isinstance(case[key], str):
                raise ValueError(f"{key} 必须为文件路径")
            p = Path(case[key]).expanduser()
            case[key] = str((path.parent / p).resolve() if not p.is_absolute() else p.resolve())
            if not Path(case[key]).is_file():
                raise ValueError(f"{key} 文件不存在：{case[key]}")
    return case


def _validate_evidence_policy(policy) -> None:
    if not isinstance(policy, dict) or set(policy) - {"deny_design_metadata", "navigation", "systems"}:
        raise ValueError("evidence_policy 字段无效")
    if "deny_design_metadata" in policy and type(policy["deny_design_metadata"]) is not bool:
        raise ValueError("deny_design_metadata 必须为布尔值")
    nav = policy.get("navigation", {})
    if not isinstance(nav, dict) or set(nav) - {"page_numbers", "sections"}:
        raise ValueError("navigation 字段无效")
    numbering = nav.get("page_numbers")
    if numbering is not None:
        if not isinstance(numbering, dict) or numbering.get("mode") != "physical" or numbering.get("format") not in {"two_digit", "integer", "fraction", "two_digit_fraction"}:
            raise ValueError("page_numbers 需要 mode:physical 和有效 format；分节重编号暂用人工核验")
        if not isinstance(numbering.get("exclude", []), list) or any(type(p) is not int or not 1 <= p <= 500 for p in numbering.get("exclude", [])):
            raise ValueError("page_numbers.exclude 必须为页号数组")
    sections = nav.get("sections", [])
    if not isinstance(sections, list):
        raise ValueError("navigation.sections 必须为数组")
    seen = set()
    for s in sections:
        if not isinstance(s, dict) or type(s.get("number")) is not int or not 1 <= s["number"] <= 500 or not isinstance(s.get("title"), str) or not s["title"].strip() or not isinstance(s.get("pages"), list) or not s["pages"]:
            raise ValueError("section 需要 number/title/非空 pages")
        for p in s["pages"]:
            if type(p) is not int or not 1 <= p <= 500 or p in seen:
                raise ValueError("section 页号无效或重复")
            seen.add(p)
    systems = policy.get("systems")
    if systems is not None:
        if not isinstance(systems, dict) or not isinstance(systems.get("names"), list) or not systems["names"] or any(not isinstance(n, str) or not n.strip() for n in systems["names"]):
            raise ValueError("systems.names 需要非空名称数组")
        if not isinstance(systems.get("inventory_pages"), list) or not systems["inventory_pages"] or any(type(p) is not int or not 1 <= p <= 500 for p in systems["inventory_pages"]):
            raise ValueError("systems.inventory_pages 需要非空页号数组")
        aliases = systems.get("aliases", {})
        if not isinstance(aliases, dict) or any(not isinstance(k, str) or not k or v not in systems["names"] for k, v in aliases.items()):
            raise ValueError("systems.aliases 必须映射到已登记的名称")
        if not isinstance(systems.get("generic_terms", []), list) or any(not isinstance(n, str) for n in systems.get("generic_terms", [])):
            raise ValueError("generic_terms 必须为字符串数组")
