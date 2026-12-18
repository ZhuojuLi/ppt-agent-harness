#!/usr/bin/env python3
"""Version × case matrix across many runs, plus a bar chart (outer harness).

  python3 matrix.py --run 1.4=reports/replay-A,reports/replay-B --run opt22=reports/opt22/replay-edit,reports/opt22/replay-create \
      [--metric model_calls] [--group 编辑=e* --group 新建=c*,v5,k04] [--chart out.png] [--out reports/opt22/matrix]

Each --run is LABEL=DIR[,DIR...]; every DIR holds a metrics.json (metrics.py output, or any list of rows with
"case" and the metric). When a metrics.json has several labels, pass LABEL=DIR:rowlabel to pick one.
Trials (c1#1, c1#2) are averaged per case. A run that did not complete is marked ✗ next to its number.

Why: a single A/B answers "is opt22 better than opt21"; the matrix answers "what happened to each case over
the whole series", which is where noise shows up. If a side you did not change moves as much as the side
you did (ppt-agent-harness: creation 329 → 300 → 307 across opt17–opt22 with only minor creation-side changes), that spread is the
noise band, and edit-side gains smaller than it are not evidence.
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import json
import re
import shutil
import subprocess
from pathlib import Path
from statistics import mean
from typing import Any

OK_STATUS = {None, "completed", "done", "pass", True}


def base_case(case: str) -> str:
    m = re.match(r"^(.*)#([0-9]+)$", str(case))
    return m.group(1) if m else str(case)


def value(row: dict, metric: str) -> Any:
    for key in (metric, "model_requests" if metric == "model_calls" else None, "model_calls"):
        if key and isinstance(row.get(key), (int, float)):
            return row[key]
    return None


def load_run(spec: str, metric: str) -> tuple[str, dict]:
    label, _, dirs = spec.partition("=")
    cells: dict = {}
    for d in dirs.split(","):
        d, _, pick = d.partition(":")
        rows = json.loads((Path(d) / "metrics.json").read_text(encoding="utf-8"))
        for r in rows:
            if pick and r.get("label") != pick:
                continue
            v = value(r, metric)
            if v is None:
                continue
            c = cells.setdefault(base_case(r["case"]), {"values": [], "failed": 0})
            c["values"].append(v)
            c["failed"] += r.get("status") not in OK_STATUS or r.get("pass") is False
    return label, {k: {"value": round(mean(c["values"]), 1), "trials": len(c["values"]), "failed": c["failed"]}
                   for k, c in cells.items()}


def cjk_font() -> Any:
    if shutil.which("fc-match"):
        out = subprocess.run(["fc-match", "-f", "%{file}", ":lang=zh"], capture_output=True, text=True).stdout
        if out and Path(out).exists():
            return out
    for p in [Path.home() / ".local/share/fonts/NotoSansCJKsc-Regular.otf",
              Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc")]:
        if p.exists():
            return str(p)
    return None


def chart(path: Path, labels: list, cases: list, table: dict, title: str) -> None:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        print("Pillow not installed: skipping chart")
        return
    fp = cjk_font()
    font = (lambda s: ImageFont.truetype(fp, s)) if fp else (lambda s: ImageFont.load_default())
    palette = [(150, 150, 150), (120, 170, 210), (230, 160, 60), (31, 78, 140), (90, 160, 90), (180, 80, 80)]
    bar, gap = 22, 26
    group_w = bar * len(labels) + gap
    top = max((table[l].get(c, {}).get("value") or 0) for l in labels for c in cases) or 1
    W, H = max(900, 80 + group_w * len(cases)), 520
    scale = (H - 170) / top
    im = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(im)
    d.text((24, 12), title, fill="black", font=font(24))
    for i, l in enumerate(labels):
        d.rectangle([24 + i * 140, 52, 40 + i * 140, 68], fill=palette[i % len(palette)])
        d.text((46 + i * 140, 48), l, fill="black", font=font(18))
    base = H - 50
    for j, c in enumerate(cases):
        x = 50 + j * group_w
        present = [(i, l) for i, l in enumerate(labels) if table[l].get(c)]   # no holes for versions without this case
        offset = (bar * len(labels) - bar * len(present)) / 2
        for k, (i, l) in enumerate(present):
            v = table[l][c]["value"]
            x0 = x + offset + k * bar
            d.rectangle([x0, base - v * scale, x0 + bar - 3, base], fill=palette[i % len(palette)])
            d.text((x0, base - v * scale - 16), f"{v:g}" + ("✗" if table[l][c]["failed"] else ""), fill="black", font=font(12))
        d.text((x + bar * len(labels) / 2 - 8 * len(c) / 2, base + 8), c, fill="black", font=font(16))
        if j:
            d.line([x - gap / 2, 80, x - gap / 2, base + 30], fill=(225, 225, 225), width=1)
    im.save(path)


def main(argv=None) -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--run", action="append", required=True)
    p.add_argument("--metric", default="model_calls")
    p.add_argument("--group", action="append", default=[], help="NAME=glob[,glob...] over case ids")
    p.add_argument("--chart", type=Path)
    p.add_argument("--out", type=Path, help="prefix for .md/.csv/.json")
    a = p.parse_args(argv)
    runs = [load_run(spec, a.metric) for spec in a.run]
    labels = [l for l, _ in runs]
    table = dict(runs)
    cases = sorted({c for _, cells in runs for c in cells}, key=lambda c: (re.sub(r"\d+", "", c), int(re.sub(r"\D", "", c) or 0), c))
    lines = ["| case | " + " | ".join(labels) + " |", "|---|" + "---:|" * len(labels)]
    for c in cases:
        cells = [table[l].get(c) for l in labels]
        lines.append(f"| {c} | " + " | ".join("" if x is None else f"{x['value']:g}" + (" ✗" if x["failed"] else "")
                                               + (f" (n={x['trials']})" if x["trials"] > 1 else "") for x in cells) + " |")
    groups = [(g.split("=", 1)[0], g.split("=", 1)[1].split(",")) for g in a.group] or [("合计", ["*"])]
    for name, pats in groups:
        members = [c for c in cases if any(fnmatch.fnmatch(c, pt) for pt in pats)]
        sums = []
        for l in labels:
            have = [table[l][c]["value"] for c in members if c in table[l]]
            sums.append("—" if not have else f"**{sum(have):g}**" + ("" if len(have) == len(members) else f" ({len(have)}/{len(members)} 题)"))
        lines.append(f"| {name} | " + " | ".join(sums) + " |")
        values = [sum(table[l][c]["value"] for c in members if c in table[l]) for l in labels
                  if all(c in table[l] for c in members)]
        if len(values) >= 3:
            lines.append(f"|  ↳ {name} 波动 | 最小 {min(values):g} · 最大 {max(values):g} · 极差 {max(values) - min(values):g} |"
                         + " |" * (len(labels) - 1))
    text = "\n".join(lines)
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.with_suffix(".md").write_text(text + "\n", encoding="utf-8")
        a.out.with_suffix(".json").write_text(json.dumps(table, ensure_ascii=False, indent=1), encoding="utf-8")
        with a.out.with_suffix(".csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["case", *labels])
            for c in cases:
                w.writerow([c, *[(table[l].get(c) or {}).get("value", "") for l in labels]])
    if a.chart:
        chart(a.chart, labels, cases, table, f"{a.metric}: " + " / ".join(labels))
    print(text)


if __name__ == "__main__":
    main()
