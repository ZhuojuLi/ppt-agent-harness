# ppt-agent-harness

面向长程多工具视觉文档（PPT）生成与受控局部编辑的 **双层 Agent Harness、结构化 PPTD 渲染引擎、真实视觉越界门禁**，以及三组件 **PPT-RSI 实验基线**。

> 主页与完整演进主线：[zhuojuli.github.io](https://zhuojuli.github.io/)

---

## 核心设计理念

长程多工具文档 Agent 只看终稿无法定位根因——例如“正文压住页脚”，究竟是模型算错坐标、布局规则冲突，还是导入 PPTX 的自动增高文本框在真实渲染阶段绕过了静态检查？

本仓库用**两层架构**把“让模型干活”和“靠证据持续变好”解耦：

```mermaid
flowchart TD
  subgraph OUTER["外层 Evidence Harness (harness/iterate + rsi/)"]
    CASES[固定回归题集] --> REPLAY[并发 A/B replay.py]
    REPLAY --> METRICS[行为指标 & 逐步轨迹<br/>metrics.py / digest.py / trail.py]
    METRICS --> DIFF[视觉并排图 & 失败归因<br/>compare.py / backtest.py]
    DIFF -->|失败变新回归题| CASES
  end

  subgraph INNER["内层 PPT Agent Runtime (ppt_agent/)"]
    LOOP[agent.py 多轮工具循环<br/>恢复 · 压缩 · 可照改报错] --> TOOLS[tools.py 生成链 / 编辑链路由]
    TOOLS --> PPTD[PPTD 结构化工程<br/>deck_init / edit_ops / shrink / expand / flow_route]
    PPTD --> RENDER[pptd_backend 原生 PPTX 导出]
    RENDER --> CHECK[render_checks.py + presentation.py<br/>PDF/页面图真实越界、遮挡与容器归属校验]
    CHECK -->|反馈补丁定位| LOOP
  end

  REPLAY --> LOOP
```

### 四个核心层次

| 目录 | 内容与能力 |
|---|---|
| `ppt_agent/` | 完整生成与编辑运行时：PPTD 结构化格式与原生 `python-pptx` 双向转换、7 套场景风格包（`skills/ppt-maker/styles/`）、受控局部编辑（`edit_policy` / `edit_ops`）、自动缩页/扩页（`shrink_compose` / `expand_plan` / `table_compact`）、流程图布线校验（`flow_route` / `flow_checks`）、真实渲染反馈字号回退（`fit_text` / `render_checks`） |
| `harness/` | 可复用的双层 Agent 迭代套件：`runtime/agent_loop.py`（单循环、幂等、会话恢复）+ `iterate/`（`replay.py` 并发 A/B、`metrics.py`、`compare.py`、`digest.py`、`trail.py`、`backtest.py`、`matrix.py`）+ 离线自检 `selftest.py` |
| `rsi/` | 三组件 **PPT-RSI** 实验基线：`ppt_eval/`（独立确定性 + 视觉评审器）、`ppt_optimizer/`（快照隔离、候选变异、选择与补丁导出控制器）、JSON Schema 契约（`contracts/`）及完整离线集成测试 |
| `docs/` | [架构与生成/编辑链开发地图](docs/ARCHITECTURE.md)、[场景风格包规范](docs/STYLE-PACKS.md)、[PPTD 约束布局与授权支持集编辑科研方案](docs/PPTD-RESEARCH-PROPOSAL.md) |

---

## 离线测试验证（无需调用外部模型 API）

全部核心逻辑、PPTD 往返保真、渲染越界拦截、双层 Harness 及三组件 RSI 控制器均覆盖离线单元测试：

```bash
# 1) 核心 PPT Agent 与视觉/编辑/风格包全量测试（500 passed）
PYTHONPATH=.:scripts python3 -m pytest -q tests

# 2) 双层 Harness 离线自检（循环 / 报错恢复 / 指标 / 对比）
python3 harness/selftest.py

# 3) 三组件 PPT-RSI（独立评测器 + 优化控制器快照与边界）全量测试（158 passed）
PYTHONPATH=rsi python3 -m pytest -q rsi/tests_eval rsi/tests_optimizer

# 4) 生成链冻结守卫检查（防止编辑链改动静默漂移生成提示词与骨架）
python3 scripts/creation_freeze.py
```

---

## 诚实边界与状态说明

- **已验证产出**：`ppt_agent` 全量离线单测、创建链冻结守卫、渲染越界门禁、双层 `harness` 离线自检，以及 `rsi` 三组件隔离与补丁导出离线集成测试均已跑通。
- **尚未完成的实验边界**：`rsi/` 目前代表**三组件实验基线就绪**，尚未在独立盲测集上跑完大规模真实模型 RSI 自动搜索；[PPTD 科研方案](docs/PPTD-RESEARCH-PROPOSAL.md) 为形式化研究提案（授权支持集 $S \subseteq U$ + CP-SAT 几何求解），尚无求解器对照实验结果。
- **公开脱敏范围**：本仓库为全新初始化的脱敏开源版，不含生产 `.env`、内部网关配置、外部评测原稿与业务交付物；调用真实 LLM 或搜索工具时请通过环境变量注入自定义 OpenAI 兼容端点与密钥。

## License

Apache-2.0（见 [LICENSE](LICENSE)）。
