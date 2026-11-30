# 开发地图：生成链与编辑链

核对日期：2026-11-11。本文件描述当前代码职责；版本证据和问题清单见 [本次整理](reports/code-review-20261111/REPORT.md)。运行文档中的历史规则不自动代表当前验收口径。

2026-11-16 增量：v1.13 增量：`cover_design.py` 只处理新建首张自由首页的初始化覆盖与模型自拟方向选择；`agent.py`/工具返回在开关开启时提供首页局部设计指导，字体/配色/照片边界规则只对标记的首页作隔离。编辑与参考 PPTX 路线不进入该分支。另将写入结果归档按 assistant 回合配对，避免重复调用 ID 误删其他回合的结果。完整验证与已知限制见 [1.13 发布报告](reports/release-1.13/REPORT.md)。

## 共用入口

```mermaid
flowchart TD
  HTTP[service.py HTTP / 队列 / 持久化] --> CLI[cli.py 每任务子进程]
  CLI --> AGENT[agent.py 模型与工具循环]
  AGENT --> TOOLS[tools.py 工具接口 / 会话状态]
  TOOLS --> NEW[生成：默认骨架或场景包]
  TOOLS --> EDIT[编辑：登记原稿与编辑策略]
  NEW --> PPTD[PPTD 工程 / 页面 / 素材]
  EDIT --> PPTD
  PPTD --> EXPORT[pptd.py 检查与导出]
  EXPORT --> BACKEND[pptd_backend 原生 PPTX]
  BACKEND --> VISUAL[presentation.py + render_checks.py 实际渲染检查]
  VISUAL --> DELIVERY[tools.py 看图登记 / 交付]
```

`service.py` 处理协议、队列、任务目录与结果，不设计页面。`agent.py` 处理请求、工具调用、图片上下文、压缩与恢复；它没有另建生成/编辑两个模型工作流。两条链共享 `ToolRuntime`，通过会话状态、开放的工具和提示选择路径。

## 生成链

| 职责 | 主要位置 | 边界 |
|---|---|---|
| 场景与选包提示 | `agent.system_prompt`、`style_packs.routing_text` | 只给新建任务启用的包；用户参考模板/风格优先 |
| 当前生成状态 | `generation.py`、`style_packs.pack_reasoning_effort` | manifest 决定包归属；init/check/render 更新选择，每轮请求前刷新，默认稿不继承历史包状态 |
| 默认骨架 | `deck_init.py`、`references/create.md`、`references/design.md` | 冻结项按 `tests/creation_freeze.json` 检查 |
| 场景包 | `style_packs.py`、`skills/ppt-maker/styles/<id>/` | `pack.yaml` 定可用版式与检查参数，`style.md` 教模型选择，`pages/` 是实际骨架 |
| 事实与素材 | `web_search.py`、`tools.web_search/fetch_url` | 搜索、读取、图片保存与访问记录；事实取舍由模型负责 |
| 页面初始化 | `tools.init_deck` → `style_packs.init_pack_deck` 或默认骨架 | `palette/theme/layout` 必须配合 `style`；无包时使用默认 `pattern` |
| 页面写入与修补 | `tools.write_file/edit_file/patch_pptd` | 模型选内容与构图，工具完成格式兼容、字体和部分机械几何 |
| 页面数据适配 | `page_data.py` | 表格字段规范化、行/单元格样式继承与编辑读取摘要；`tools` 保留兼容导入 |

已启用 5 包：商业上台、分析决策、管理汇报、品牌创意、学术答辩。培训和技术工程包仍在源码中，是否启用取决于运行配置，不应只看目录判断。

## 编辑链

入口为 `configure_edit` 登记原稿摘要、policy、目标页数和 approach；`import_pptx` 将原稿转换为可编辑工程。当前策略是：

`edit_policy.py` 按已登记的策略和扩页模式生成提示、工具说明与修复指导；它不定义验收阈值。实际检查仍由下列模块及交付入口执行。

| 意图 | 主要机制 | 核心模块 |
|---|---|---|
| 保持原版式换色、局部改字 | 原稿导入后定点修改，必要时回并目标页 | `tools.py`、`image_ops.py`、`edit_ops.py` |
| 笼统美化/统一版式 | `restyle + approach=rebuild`，保内容重建 | `deck_init.py`、`content_map.py`、`edit_ops.py` |
| 扩页 | 识别原稿页角色/小节，按主题组装和重排 | `expand_plan.py`、`edit_ops.assemble_pages` |
| 缩页 | 原页分组合并，保原稿风格，模型取舍并重写合并页 | `shrink_compose.py`、`table_compact.py`、`shrink_checks.py` |
| 文字适配 | 依据真实渲染测量，尝试放大，失败恢复 | `fit_text.py`、`tools._fit_text` |
| 流程图 | 模型表达业务关系，工具布线和检查几何 | `flow_route.py`、`flow_checks.py` |

缩页当前硬拦越框、遮挡、出页、低于可读下限的文字和表格新增数字；12pt 与同级字号一致是设计目标。内容取舍由模型决定，图表未保留等作为提示。详见 [shrink.md](runtime/ppt_agent/skills/ppt-maker/references/shrink.md)。历史的逐句登记和主题硬门槛不可直接恢复；opt58 已清理 SYSTEM 和工具反馈中的旧引导。

## 检查与交付

| 层 | 检查什么 | 不能证明什么 |
|---|---|---|
| PPTD 结构检查 | 字段、几何、模板占位、包规则 | 导出后的真实文字高度 |
| 原生 PPTX 检查 | 实际形状尺寸、出页、来源装饰继承 | 模型是否讲对业务关系 |
| 渲染检查 | PDF/页面图中的文字越界、遮挡、容器归属 | 信息取舍是否恰当、整套叙事是否完整 |
| 内容策略检查 | 对应编辑 policy 的保留、数字等要求；交付硬阻断：restyle 未授权丢字拒绝，expand/shrink/rewrite 须先 set_content_map（2026-11-26 恢复，restyle 授权变更走 record_changes） | 单凭计数不能证明语义或设计质量 |
| 看图登记与交付 | 对准确导出版本登记已看图片，满足交付条件 | “completed”不等于全部质量问题已关闭 |

同一导出通过 `sha256` 和 `export_revisions` 关联工程版本。出页反馈只在能确认当前源码映射时提供 `.page/elementId` 与补丁建议，避免拿旧导出修改新页面。

## 整理代码的顺序

`tools.py` 原约 2960 行；opt58 先等价移出页面数据 helper（该迁移独立减少 220 行），并收敛编辑提示与生成状态。它仍承担工具定义、状态更新、原稿保留、渲染和交付；后续逐项迁移有意义，直接拆成两个独立 Agent 会复制公共逻辑。

1. 已集中生成状态与编辑提示；下一步再统一验收策略入口，保留原有状态序列化、阈值与工具接口。不能把提示集中误称为检查引擎已重构。
2. 页面数据适配已迁移；下一步可拆渲染反馈，`ToolRuntime` 保留薄适配层。一次只迁移一个职责，用保存轨迹验证返回。
3. 包文档、预算表与模板清单建立单一来源；视觉原则保留人工说明，机器可读字段不重复维护。
4. 最后清理历史文档与目录。不要在大量未提交成果混杂时整体移动文件或重置仓库。

## 验证入口

```bash
python3 -m pytest -q tests
python3 scripts/creation_freeze.py
python3 scripts/check_style_pack.py brand-creative --out reports/<iteration>/packs/brand-creative
python3 scripts/case_trail.py <docker-stdout.log> <case_id>
python3 scripts/replay_metrics.py <run-dir> --output-dir reports/<iteration>/analysis
```

`tool_parity.py` 不调用模型，但会执行录制工具，可能包含 shell/联网；先检查轨迹。`replay_live.py` 会产生真实模型用量。风格比较和可读性验收应使用生产镜像字体环境。

参考案例对比入口为本地评估集。比较使用原始需求、输入材料、成品和报告；建立任务分类与固定页级验收，不能只比较总字数、请求数或成功率。
