#!/usr/bin/env python3
"""Offline acceptance for one style pack (no model calls).

1. Static validation (style_packs.pack_problems): pack.yaml keys, exclusions in 'when', page files,
   pageType/headerless agreement, tokens defined in every theme, layouts described in style.md.
2. Build a deck with EVERY layout, fill each text slot to its full budget (the '≤N字' in the slot hint),
   put a generated image into every image slot, and render it in EVERY theme through the real tools.
   The pack must render with 0 errors; warnings (overflow risk, low contrast, stage_*) are listed and
   should be fixed in the templates, because the model will hit them on every deck.

python3 scripts/check_style_pack.py business-stage            # -> reports/packs/<id>/offline/<theme>/overview.png
Exit code 1 on static problems or render errors.
"""
import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FILLER = "示范文字用于测量版面容量与换行效果确保模板在满额时也不溢出"
LIMIT = re.compile(r"≤\s*(\d+)\s*字")


def sample(hint, element_id) -> Any:
    if any(k in element_id for k in ("num", "metric", "stat")) and "label" not in element_id:
        return "60%"
    if re.search(r"(date|time|year)", element_id):
        return "2026-08"
    match = LIMIT.search(hint)
    n = int(match.group(1)) if match else 8
    return (FILLER * 4)[:n]


def fill_data(element) -> Any:
    """Replace every 【待填…】 string in a table/chart at its full budget (chart values stay numeric)."""
    def fill(value) -> Any:
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, str) and "【待填" in value:
            return sample(value, "")
        return value
    key = "rows" if element["elementType"] == "table" else "data"
    update = {"elementId": element["elementId"], key: fill(element[key])}
    if element["elementType"] == "chart":
        update["series"] = fill(element.get("series") or [])
    return update


def make_image(path, w=1600, h=1000) -> None:
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (w, h), (60, 70, 80))
    draw = ImageDraw.Draw(image)
    for i in range(0, w, 80):
        draw.line([(i, 0), (i + h, h)], fill=(90, 110, 120), width=18)
    image.save(path, "JPEG", quality=85)


def plan_for(pack) -> Any:
    layouts = pack["layouts"]
    def of(kind) -> list[Any]:
        return [k for k, v in layouts.items() if v["pageType"] == kind]
    cover = (of("cover") or of("any"))[0]
    end = (of("end") or of("any"))[0]
    middle = [k for k in layouts if k not in (cover, end)]
    pages = [{"type": "cover", "layout": cover, "title": "满额测试封面标题"}]
    for k in middle:
        kind = layouts[k]["pageType"]
        pages.append({"type": "content" if kind == "any" else kind, "layout": k,
                      "title": "章节名称测试" if kind == "divider" else "这是一个十八字左右的结论式标题测试"})
    pages.append({"type": "end", "layout": end, "title": "收尾诉求标题测试"})
    return pages


def render_theme(pack_id, pack, theme, out, image=None, palette=None) -> Any:
    import yaml

    from ppt_agent.skills import SkillRegistry
    from ppt_agent.tools import ToolRuntime
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    runtime = ToolRuntime(out, SimpleNamespace(api_key=None, vision=True),
                          {"loaded_skills": [], "renders": {}, "reviews": {}}, SkillRegistry(), None)
    built = runtime.execute("init_deck", {"path": "deck", "title": "风格包满额测试", "style": pack_id, "theme": theme,
                                          "pages": plan_for(pack), **({"palette": palette} if palette else {})})
    if not built["ok"]:
        return {"error": built["error"]}
    (out / "deck" / "media").mkdir(exist_ok=True)
    if image:   # a real photo shows whether cover fades/overlays actually blend (the striped sample cannot)
        shutil.copy(image, out / "deck" / "media" / "sample.jpg")
    else:
        make_image(out / "deck" / "media" / "sample.jpg")
    for page in built["pages"]:
        updates = []
        elements = {e["elementId"]: e for e in yaml.safe_load((out / page["file"]).read_text(encoding="utf-8"))["elements"]}
        for element_id, hint in page["slots"].items():
            if hint.startswith("image:"):
                updates.append({"elementId": element_id, "src": "media/sample.jpg"})
            elif hint.startswith(("table:", "chart:")):
                updates.append(fill_data(elements[element_id]))
            else:
                updates.append({"elementId": element_id, "content": {"text": sample(hint, element_id)}})
        if updates:
            patched = runtime.execute("patch_pptd", {"path": page["file"], "updates": updates})
            if not patched["ok"]:
                return {"error": f"patch {page['file']}: {patched['error']}"}
    rendered = runtime.execute("render_pptd", {"path": "deck"})
    report = json.loads((out / "reports" / "pptd-check.json").read_text()) if (out / "reports" / "pptd-check.json").exists() else {}
    issues = report.get("issues") or (rendered.get("check") or {}).get("issues") or []
    layout_of = {p["page"]: p["layout"] for p in built["pages"]}
    return {"ok": rendered.get("ok"), "stage": rendered.get("stage"),
            "errors": [i for i in issues if i.get("level") == "error"],
            # a blank free canvas is expected to be empty in this test
            "warnings": [dict(i, layout=layout_of.get(i.get("page"))) for i in issues if i.get("level") == "warn"
                         and not (i.get("code") == "content_underfill" and pack["layouts"].get(layout_of.get(i.get("page")), {}).get("pageType") == "any")],
            "attention": rendered.get("attention"),
            "overview": (rendered.get("render") or {}).get("overview")}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("id")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--image", type=Path, help="real JPEG for every image slot (visual review of covers)")
    parser.add_argument("--palette", help="subject palette as JSON, e.g. '{\"main\": \"#3E8E2F\", \"accent\": \"#F2C230\"}'")
    args = parser.parse_args()
    palette = json.loads(args.palette) if args.palette else None
    os.environ["PPT_STYLE_PACKS"] = args.id
    import yaml

    from ppt_agent.style_packs import STYLES, pack_problems
    problems = pack_problems(args.id)
    print(json.dumps({"static_problems": problems}, ensure_ascii=False, indent=1))
    if problems:
        sys.exit(1)
    pack = yaml.safe_load((STYLES / args.id / "pack.yaml").read_text(encoding="utf-8"))
    out = args.out or ROOT / "reports" / "packs" / args.id / "offline"
    failed = False
    for theme in pack["themes"]:
        result = render_theme(args.id, pack, theme, out / theme, args.image, palette)
        if result.get("error") or result.get("errors") or not result.get("ok"):
            failed = True
        overview = result.get("overview")
        if overview:
            shutil.copy(overview, out / f"overview-{theme}.png")
        summary = {"theme": theme, "ok": result.get("ok"), "error": result.get("error"),
                   "errors": [f"p{i.get('page')} {i.get('elementId')} {i['code']}: {i['detail'][:100]}" for i in result.get("errors", [])],
                   "warnings": [f"p{i.get('page')}({i.get('layout')}) {i.get('elementId')} {i['code']}: {i['detail'][:100]}"
                                for i in result.get("warnings", [])],
                   "overview": str(out / f"overview-{theme}.png") if overview else None}
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
