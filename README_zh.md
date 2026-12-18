# ppt-agent-harness（中文说明）

[![CI](https://github.com/ZhuojuLi/ppt-agent-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/ZhuojuLi/ppt-agent-harness/actions/workflows/ci.yml) [![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

面向声明式幻灯片中间表示（`PPTD v2`：`.pptd` / `.page`）到原生可编辑 PowerPoint OOXML（`.pptx`）编译、真实渲染越界门禁、受控局部编辑账本与双层证据评测（Inner/Outer Evidence Harness）的模块化 Agent 系统。

```mermaid
flowchart LR
  subgraph Outer["外层证据评测套件 (harness/iterate + rsi/)"]
    Cases["固定回归题集"] --> Replay["并发 A/B 回放"] --> Eval["指标 · 视觉并排对比 · 独立评审门禁"]
  end
  subgraph Inner["内层幻灯片 Agent 运行时 (ppt_agent/)"]
    Loop["ReAct 多工具循环"] --> IR["声明式 Slide IR (.pptd / .page)"] --> OOXML["原生可编辑 OOXML (.pptx)"] --> Gate["真实渲染越界与来源保真门禁"]
    Gate -->|元素级可定位修复反馈| Loop
  end
  Replay --> Loop
```

## 快速开始

```bash
pip install -e ".[dev]"
pytest -q
python -m harness.selftest
```

## 项目简介（What）

`ppt-agent-harness` 将长程视觉文档（PPT）生成与受控局部编辑拆解为可验证的声明式工程管线：内层运行时通过单页 `.page` YAML 描述七类原生图元（文本、形状、连线、图片、离线矢量图标、表格、原生图表），确定性编译为可编辑 `python-pptx` 对象；同时配套真实 PDF/PNG 渲染文字越界与遮挡检查、原子级原稿内容映射账本（支持 `restyle` / `expand` / `shrink` / `rewrite`），以及外层 A/B 回放与三组件优化评测基线（`harness/` + `rsi/`）。

## 设计动机（Why）

单次脚本生成在处理动态换行溢出、导入文本框自动增高遮挡页脚以及局部改稿丢数字时往往静默失效。仅观察终稿无法区分坐标幻觉、版式冲突与输入原稿自带缺陷。通过将“逐页可恢复的声明式 IR 运行时”与“基于证据的外层评测套件”解耦，每一次越界都能精确定位到 `.page` 的 `elementId`，每一项提示词或工具改动都能通过同分布并发回放量化验证。

## 模块架构（Architecture）

| 模块层 | 目录 | 核心职责 |
|---|---|---|
| **内层 Agent 与声明式渲染引擎** | `ppt_agent/` | 多轮工具循环与崩溃安全恢复（`agent.py`）；按职责拆分的工具运行时（`tools.py` 门面 + `tools_io` / `tools_edit` / `tools_patch` / `tools_render` / `tools_delivery`）；7 套场景风格包（`style_packs.py`、`style_palettes.py`、`style_checks.py`）；双向 `PPTX <-> PPTD v2` 转换与原生渲染（`pptd_backend/`）；真实渲染反馈回退与流程图布线检查（`render_checks.py`、`fit_text.py`、`flow_route.py`）；受控编辑内容保真账本（`content_map.py`、`edit_ops.py`、`edit_metrics.py`）。 |
| **双层迭代评测套件** | `harness/` | 零第三方依赖内层循环模板（`runtime/agent_loop.py`）、并发 A/B 回放（`replay.py`）、无偏 `pass@k` / `pass^k` 与单次成功成本统计（`metrics.py`）、原稿继承缺陷扣除回测（`backtest.py`）、跨版本矩阵（`matrix.py`）与离线自检（`python -m harness.selftest`）。 |
| **三组件评测与候选搜索基线** | `rsi/` | 快照隔离候选控制器（`ppt_optimizer/`）、独立确定性 + 视觉/内容评审器（`ppt_eval/`）及 JSON Schema 契约（`rsi/contracts/`），严格隔离开发集、验证集与配对盲测集。 |
| **配置模板与离线资源** | `config.example.yaml`, `scripts/` | 中性可配置运行预算、版式与质量门禁阈值模板（`Config.from_yaml`）、生成链冻结检查（`scripts/creation_freeze.py`）以及 `<150 KB` 紧凑离线 Font Awesome 图标子集与 SHA-256 校验下载脚本（`scripts/fetch_fontawesome.py`）。 |

## 离线验证结果（Verified Results）

无需配置外部大模型 API，全部核心逻辑、OOXML 往返保真、编辑链账本、双层 Harness 与三组件隔离测试均在纯 CPU 环境下离线通过：

- **全量离线测试套件（`pytest -q`）**：**`661 passed, 2 skipped`**（共收集 `663` 项测试，覆盖 `tests/`、`rsi/tests_eval/`、`rsi/tests_optimizer/`，`0` 失败）。
- **双层 Harness 离线自检（`python -m harness.selftest`）**：**`selftest: all checks passed`**。
- **生成链冻结守卫（`python scripts/creation_freeze.py`）**：**`frozen_changed: []`**（生成提示词、工具 Schema 与默认骨架零漂移）。

## 已知边界（Limitations）

- 真实页面 PDF/PNG 渲染越界检测依赖宿主安装 `libreoffice` 与 `poppler-utils`（`pdftoppm` / `pdftocairo`）；纯声明式结构与 OOXML 检查仅需 Python 依赖即可运行。
- `rsi/` 提供完整验证的三组件快照隔离与独立评测基线；运行真实多轮模型采样需通过环境变量配置兼容 OpenAI Chat Completions 协议的多模态端点。
- `docs/PPTD-RESEARCH-PROPOSAL.md` 为受控支持集与几何约束求解的研究设计文档，不包含 CP-SAT 求解器实验跑分。

## 开源许可（License）

Apache-2.0（详见 [LICENSE](LICENSE)）。
