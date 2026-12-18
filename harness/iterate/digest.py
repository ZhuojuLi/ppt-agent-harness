#!/usr/bin/env python3
"""Readable step-by-step timeline of one session, for error analysis (outer harness).

  python3 digest.py WORKSPACE [--width 300] > trace.md

Reads WORKSPACE/.agent/session.json. One block per model step: what the model said, which tools it
called with which arguments (shortened), and what came back. Read the first failure first: later
mistakes are often consequences of it. Hand several digests to a reviewer model (Opus) for
failure clustering only after you have read some yourself.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def short(text, width) -> Any:
    text = " ".join(str(text).split())
    return text if len(text) <= width else text[:width] + f" …(+{len(text) - width})"


def main(argv=None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--width", type=int, default=300)
    args = parser.parse_args(argv)
    state = json.loads((args.workspace / ".agent" / "session.json").read_text(encoding="utf-8"))
    w = args.width
    out = [f"# {args.workspace}", "", f"status: {state['status']} ({state.get('stop_reason')}), steps: {state['steps']}", "",
           "## task", "", short(state["task"], 2000), ""]
    results = {m["tool_call_id"]: m["content"] for m in state["messages"] if m["role"] == "tool"}
    step = 0
    for m in state["messages"][2:]:
        if m["role"] == "assistant":
            step += 1
            out.append(f"### step {step}")
            if m.get("content"):
                out.append(f"- 模型: {short(m['content'], w)}")
            for call in m.get("tool_calls", []):
                res = results.get(call["id"], "(no result)")
                try:
                    ok = json.loads(res).get("ok")
                except (ValueError, AttributeError):
                    ok = None
                mark = "✗" if ok is False else "✓"
                out.append(f"- {mark} `{call['function']['name']}` {short(call['function']['arguments'], w // 2)}")
                out.append(f"    → {short(res, w)}")
        elif m["role"] == "user":
            out.append(f"- [user/runtime] {short(m['content'] if isinstance(m['content'], str) else m['content'], w)}")
    print("\n".join(out))


if __name__ == "__main__":
    sys.exit(main())
