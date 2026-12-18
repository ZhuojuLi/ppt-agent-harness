#!/usr/bin/env python3
"""Compare two variants case by case (outer harness).

  python3 compare.py RUN_DIR base opt1                 # both labels in one run (preferred: same time window)
  python3 compare.py RUN_A:base RUN_B:opt1             # labels from two runs (only if a fresh A/B is impossible)
  python3 compare.py RUN_DIR base opt1 --images 'output/*.png'   # also build side-by-side images

Writes compare-<A>-vs-<B>.md (and compare-images-*/ with --images) in the first run directory.
Flags what a reviewer must look at first: regressions and NEW error types.

With repeated trials (replay --trials N) everything is compared per CASE, never per trial number:
trial #2 of A and trial #2 of B are independent runs, so pairing them only measures noise.
Behaviour columns are means over trials; a regression is a lower pass@1 (or a lost pass^k).
Fewer model calls is not proof of quality: open the side-by-side artifacts before accepting a variant.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from metrics import base_case, reliability_summary  # noqa: E402

KEYS = [("model_calls", "模型调用"), ("tool_errors", "工具失败"), ("blind_retries", "原样重试"),
        ("max_repeat", "同对象最多"), ("tokens", "tokens"), ("wall_seconds", "端到端s")]


def load_rows(run: Path, label: str) -> list:
    rows = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
    return [r for r in rows if r["label"] == label]


def per_case(rows: list) -> dict:
    """Collapse trials of one case: mean behaviour numbers, pass count, summed error types."""
    groups = defaultdict(list)
    for r in rows:
        groups[base_case(r["case"])].append(r)
    out = {}
    for case, trials in groups.items():
        unknown = any(r.get("pass") is None for r in trials)        # e.g. a run made before pass existed
        agg = {"trials": len(trials), "passes": None if unknown else sum(bool(r["pass"]) for r in trials),
               "statuses": Counter(r.get("status") or "-" for r in trials), "error_types": Counter()}
        for r in trials:
            agg["error_types"].update(r.get("error_types") or {})
        for k, _ in KEYS:
            values = [r[k] for r in trials if isinstance(r.get(k), (int, float))]
            agg[k] = round(sum(values) / len(values), 1) if values else None
        out[case] = agg
    return out


def cell(a, b) -> Any:
    if a is None or b is None:
        return f"{'-' if a is None else a} → {'-' if b is None else b}"
    delta = f" ({(b - a) / a * 100:+.0f}%)" if a else ""
    return f"{a} → {b}{delta}"


def verdict(agg) -> Any:
    if not agg:
        return "-"
    if agg["passes"] is None:
        return f"? 未知/{agg['trials']}"
    status = "/".join(f"{s}" if n == agg["trials"] else f"{s}×{n}" for s, n in agg["statuses"].most_common())
    mark = "✓" if agg["passes"] == agg["trials"] else ("✗" if agg["passes"] == 0 else "~")
    return f"{mark} {agg['passes']}/{agg['trials']} {status}"


def side_by_side(run_a, label_a, run_b, label_b, case, pattern, out_dir) -> Any:
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    tiles = []
    for run, label in ((run_a, label_a), (run_b, label_b)):
        dirs = sorted(p for p in (run / label).glob(f"{case}*") if base_case(p.name) == case)
        found = sorted(f for d in dirs for f in (d / "workspace").glob(pattern))
        img = Image.open(found[-1]).convert("RGB") if found else Image.new("RGB", (960, 540), "#DDDDDD")
        img = img.resize((960, max(1, int(img.height * 960 / img.width))))
        tile = Image.new("RGB", (960, img.height + 40), "white")
        tile.paste(img, (0, 40))
        caption = f"{label} · {case}" + (f" · {found[-1].relative_to(run / label)}" if found else " · (no image)")
        ImageDraw.Draw(tile).text((10, 10), caption, fill="black")
        tiles.append(tile)
    sheet = Image.new("RGB", (1940, max(t.height for t in tiles)), "white")
    sheet.paste(tiles[0], (0, 0))
    sheet.paste(tiles[1], (980, 0))
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"{case}.png"
    sheet.save(path)
    return path


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("specs", nargs="+")
    parser.add_argument("--images", help="glob inside each case workspace, e.g. 'output/*.png'")
    parser.add_argument("--k", type=int, help="k for pass@k / pass^k (default: fewest trials among cases both sides ran)")
    args = parser.parse_args(argv)
    if len(args.specs) == 3:
        run_a = run_b = Path(args.specs[0])
        label_a, label_b = args.specs[1:]
    elif len(args.specs) == 2 and all(":" in s for s in args.specs):
        (ra, label_a), (rb, label_b) = (s.rsplit(":", 1) for s in args.specs)
        run_a, run_b = Path(ra), Path(rb)
    else:
        parser.error("use RUN A B or RUN_A:A RUN_B:B")
    rows_a, rows_b = load_rows(run_a, label_a), load_rows(run_b, label_b)
    a, b = per_case(rows_a), per_case(rows_b)
    cases = sorted(set(a) | set(b))
    multi = any(x["trials"] > 1 for x in (*a.values(), *b.values()))
    lines = [f"# {label_a} vs {label_b}", "", f"A = {run_a}/{label_a}, B = {run_b}/{label_b}"
             + ("" if run_a == run_b else "  ⚠ different runs: gateway conditions differ, trust call counts more than time"),
             "", "状态列：✓ 全部通过 / ~ 部分通过 / ✗ 全部失败，后跟 通过/trials。"
             + ("数值列为各 trial 的平均值。" if multi else ""), "",
             "| case | 通过 A → B | " + " | ".join(h for _, h in KEYS) + " |", "|" + "---|" * (len(KEYS) + 2)]
    totals = {k: [0.0, 0.0] for k, _ in KEYS}
    regressions, missing, new_errors = [], [], {}
    for case in cases:
        xa, xb = a.get(case), b.get(case)
        known = xa and xb and xa["passes"] is not None and xb["passes"] is not None
        if known and xb["passes"] / xb["trials"] < xa["passes"] / xa["trials"]:
            regressions.append(f"{case}（{xa['passes']}/{xa['trials']} → {xb['passes']}/{xb['trials']}）")
        elif xa and not xb:
            missing.append(case)
        for err, n in ((xb or {}).get("error_types") or {}).items():
            if err not in ((xa or {}).get("error_types") or {}):
                new_errors.setdefault(err, []).append(f"{case}×{n}")
        for k, _ in KEYS:
            for i, x in enumerate((xa, xb)):
                totals[k][i] += (x or {}).get(k) or 0
        lines.append(f"| {case} | {verdict(xa)} → {verdict(xb)} | "
                     + " | ".join(cell((xa or {}).get(k), (xb or {}).get(k)) for k, _ in KEYS) + " |")
    def count(side: dict[str, Any]) -> str:
        return (f"{sum(x['passes'] for x in side.values())}/{sum(x['trials'] for x in side.values())}"
                if all(x["passes"] is not None for x in side.values()) else "?")
    lines.append(f"| **合计** | {count(a)} → {count(b)} | "
                 + " | ".join(cell(round(x, 1), round(y, 1)) for x, y in totals.values()) + " |")
    lines += ["", "## 先看这些", "",
              f"- 退步（B 的单次通过率低于 A）：{'; '.join(regressions) or '无'}",
              *([f"- ⚠ B 没有跑这些题，不能算通过：{', '.join(missing)}"] if missing else []),
              "- B 新出现的工具错误类型：" + ("无" if not new_errors else "")]
    lines += [f"  - `{err}` — {', '.join(where)}" for err, where in new_errors.items()]
    if multi:
        lines.append("- trial 少时，1 次之差多半是噪声：看下面的 pass^k 和轨迹，再决定是否算退步。")
    lines.append("- 调用次数下降不等于质量通过：接受 B 之前打开并排产物逐题看。")

    if multi:
        shared = [c for c in cases if c in a and c in b and a[c]["passes"] is not None and b[c]["passes"] is not None]
        n_min = min((min(a[c]["trials"], b[c]["trials"]) for c in shared), default=1)
        k = min(args.k or n_min, n_min)
        if args.k and args.k > n_min:
            lines.append(f"- ⚠ 要求 k={args.k}，但最少只有 {n_min} 次 trial，已改用 k={k}。")
        ra, rb = reliability_summary(rows_a, k), reliability_summary(rows_b, k)
        ca = {r["case"]: r for r in ra["cases"]}
        cb = {r["case"]: r for r in rb["cases"]}
        def dash(v: Any) -> Any:
            return "-" if v is None else v
        lines += ["", f"## 重复试验可靠性（两边同一 k = {k}，无偏估计）", "",
                  f"| case | trials A → B | pass@1 A → B | pass^{k} A → B | 调用/成功 A → B |", "|---|---|---|---|---|"]
        for case in cases:
            x, y = ca.get(case, {}), cb.get(case, {})
            lines.append(f"| {case} | {dash(x.get('trials'))} → {dash(y.get('trials'))} | "
                         f"{cell(x.get('pass_at_1'), y.get('pass_at_1'))} | {cell(x.get('pass_pow_k'), y.get('pass_pow_k'))} | "
                         f"{cell(x.get('calls_per_success'), y.get('calls_per_success'))} |")
        ta, tb = ra["labels"].get(label_a, {}), rb["labels"].get(label_b, {})
        lines.append(f"| **合计（题目平均）** | | {cell(ta.get('mean_pass_at_1'), tb.get('mean_pass_at_1'))} | "
                     f"{cell(ta.get('mean_pass_pow_k'), tb.get('mean_pass_pow_k'))} | "
                     f"{cell(ta.get('calls_per_success'), tb.get('calls_per_success'))} |")
    if args.images:
        out = run_a / f"compare-images-{label_a}-vs-{label_b}"
        made = [side_by_side(run_a, label_a, run_b, label_b, c, args.images, out) for c in cases]
        lines.append(f"- 并排图：{out}" if any(made) else "- 并排图：未生成（缺 PIL 或无匹配文件）")
    text = "\n".join(lines) + "\n"
    (run_a / f"compare-{label_a}-vs-{label_b}.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    sys.exit(main())
