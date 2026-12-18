# ppt-agent-harness
[![CI](https://github.com/ZhuojuLi/ppt-agent-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/ZhuojuLi/ppt-agent-harness/actions/workflows/ci.yml) [![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
Declarative Slide IR (`.pptd`/`.page`) to native editable PowerPoint OOXML runtime with rendered visual gates, source-accounting local edits, and a dual-layer inner/outer evidence harness.

```mermaid
flowchart LR
  subgraph Outer["Outer Evidence Harness (harness/iterate + rsi/)"]
    Cases["Fixed Regression Cases"] --> Replay["Concurrent A/B Replay"] --> Eval["Metrics, Visual Diff & Evaluator Gate"]
  end
  subgraph Inner["Inner Slide Agent Runtime (ppt_agent/)"]
    Loop["ReAct Tool Loop"] --> IR["Declarative Slide IR (.pptd / .page)"] --> OOXML["Native Editable OOXML (.pptx)"] --> Gate["Rendered Visual & Source-Accounting Gates"]
    Gate -->|Element-Level Repair Feedback| Loop
  end
  Replay --> Loop
```
## Quickstart
```bash
pip install -e ".[dev]"
pytest -q
python -m harness.selftest
```

## What

`ppt-agent-harness` is a modular agent runtime and offline evaluation harness for generating and locally editing native PowerPoint (`.pptx`) decks. Instead of emitting brittle monolithic presentation scripts or flattened slide images, the inner agent authors per-slide YAML intermediate representations (`PPTD v2`: `.pptd` manifest + `.page` primitives) that compile deterministically into native editable `python-pptx` shapes, rich-text frames, tables, connectors, and charts. It pairs rendered PDF/PNG overflow gates and atom-level source-accounting edit ledgers (`restyle`, `expand`, `shrink`, `rewrite`) with a three-component outer evaluation/search harness (`harness/` + `rsi/`).

## Why

One-shot script generation for visual documents fails silently when dynamic text wrapping overflows cards, auto-fit imported frames collide with footers, or local edits drop original figures. Inspecting only the final `.pptx` cannot separate coordinate hallucination, layout rule conflicts, and inherited source defects. Decoupling a recoverable per-slide IR runtime from an evidence-driven outer harness makes every layout defect localizable to a `.page` element ID and every prompt or tool change testable via paired A/B replay.

## Architecture

| Layer | Path | Responsibilities |
|---|---|---|
| **Inner Agent & IR Compiler** | `ppt_agent/` | Crash-safe ReAct loop (`agent.py`); domain-split tool runtime (`tools.py` + `tools_{io,edit,patch,render,delivery}.py`); 7 scenario style packs (`style_packs.py`); bidirectional `PPTX <-> PPTD v2` conversion and OOXML rendering (`pptd_backend/`); rendered overflow, occlusion, and connector routing gates (`render_checks.py`, `flow_route.py`, `fit_text.py`); atom-level edit accounting (`content_map.py`, `edit_ops.py`). |
| **Dual-Layer Harness** | `harness/` | Stdlib inner loop (`runtime/agent_loop.py`), concurrent A/B runner (`replay.py`), unbiased `pass@k` / `pass^k` and cost estimators (`metrics.py`), per-case comparator (`compare.py`), inherited-defect backtester (`backtest.py`), version matrix (`matrix.py`), and self-test (`python -m harness.selftest`). |
| **Three-Component RSI Baseline** | `rsi/` | Snapshot-isolated candidate controller (`ppt_optimizer/`), independent deterministic + judge evaluator (`ppt_eval/`), and JSON Schema contracts (`rsi/contracts/`) enforcing split isolation across development, validation, and holdout sets. |
| **Config & Offline Assets** | `config.example.yaml`, `scripts/` | Illustrative thresholds (`Config.from_yaml()`), creation-chain freeze guard (`scripts/creation_freeze.py`), and `<150 KB` Font Awesome SVG subset with SHA-256-verified fetcher (`scripts/fetch_fontawesome.py`). |

## Verified Results

All deterministic gates, OOXML round-trips, source-accounting edit routes, harness estimators, and three-component optimizer isolation tests run 100% offline on CPU:

- **Offline Unit & Integration Suite (`pytest -q`)**: **`661 passed, 2 skipped`** (`663` collected across `tests/`, `rsi/tests_eval/`, and `rsi/tests_optimizer/`, `0` failures).
- **Dual-Layer Harness Self-Test (`python -m harness.selftest`)**: **`selftest: all checks passed`**.
- **Creation-Chain Freeze Guard (`python scripts/creation_freeze.py`)**: **`0` frozen prompt/schema/skeleton drift** (`frozen_changed: []`).

## Limitations

- Rendered PDF/PNG overflow gates require local `libreoffice` and `poppler-utils`; structural IR and OOXML checks run with Python dependencies alone.
- `rsi/` provides the verified three-component isolation and evaluation baseline; live multi-turn model runs require configuring an OpenAI-compatible multimodal endpoint (`PPT_AGENT_BASE_URL`, `PPT_AGENT_MODEL`, `PPT_AGENT_API_KEY`).
- `docs/PPTD-RESEARCH-PROPOSAL.md` documents a formal constraint-layout research proposal rather than a shipped CP-SAT solver benchmark.

## License

Apache-2.0 (see [LICENSE](LICENSE)).
