#!/usr/bin/env python3
"""Scaffold a new scenario style pack by copying an existing one (default: business-stage).

python3 scripts/new_style_pack.py management-report --name 管理汇报
python3 scripts/new_style_pack.py academic-defense --from business-stage --name 答辩汇报

Creates runtime/ppt_agent/skills/ppt-maker/styles/<id>/ with the source pack's files, the id replaced, and
'when' / eval cases reset to TODO. Then follow STYLE-PACKS.md: rewrite style.md, redesign layouts and
themes, run scripts/check_style_pack.py <id>, then the live A/B.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STYLES = ROOT / "ppt_agent" / "skills" / "ppt-maker" / "styles"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("id", help="new pack id: lower-case letters, digits and '-'")
    parser.add_argument("--from", dest="source", default="business-stage")
    parser.add_argument("--name", default="TODO 场景名")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]+", args.id):
        sys.exit("pack id must match [a-z0-9-]+")
    source, target = STYLES / args.source, STYLES / args.id
    if not (source / "pack.yaml").is_file():
        sys.exit(f"source pack not found: {source}")
    if target.exists():
        sys.exit(f"{target} already exists")
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
    for file in target.rglob("*"):
        if file.is_file() and file.suffix in (".yaml", ".md", ".pptd", ".page", ".json"):
            file.write_text(file.read_text(encoding="utf-8").replace(args.source, args.id), encoding="utf-8")
    pack = target / "pack.yaml"
    text = pack.read_text(encoding="utf-8")
    text = re.sub(r"^name: .*$", f"name: {args.name}", text, count=1, flags=re.M)
    text = re.sub(r"^when: >-\n(?:  .*\n)+", "when: >-\n  TODO 适用场合（例如：…）。\n  不用于：TODO 明确排除哪些请求（尤其是相邻风格包的场景）。\n",
                  text, count=1, flags=re.M)
    pack.write_text(text, encoding="utf-8")
    (target / "eval-cases.json").write_text(json.dumps({
        f"{args.id}-p1": {"query": "TODO 一条应该命中本包的真实请求", "expect": args.id},
        f"{args.id}-n1": {"query": "TODO 一条不应命中本包的相邻请求", "expect": None}}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8")
    style = target / "style.md"
    style.write_text(f"<!-- TODO: rewrite for {args.name}; copied from {args.source}. Keep the section structure. -->\n"
                     + style.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"created {target.relative_to(ROOT)}\nnext: edit pack.yaml 'when', style.md, pages/, deck-*.pptd, eval-cases.json;"
          f" then python3 scripts/check_style_pack.py {args.id}")


if __name__ == "__main__":
    main()
