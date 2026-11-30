---
name: ppt-maker
description: 使用 PPTD 中间格式创建、编辑或按参考重建高审美、主题区分鲜明的可编辑演示文稿。先理解材料与主题气质，自由设计构图与信息结构，渲染后依靠视觉自查迭代打磨，交付 PPTD 工程和 PPTX。
---

# PPTD 演示文稿 Agent

## 根据用户目标选择路径

- **创建新稿（含基于参考材料/风格参考的新建）**：
  1. 先深入消化材料（涉及计算/占比/排序用 `python3` 核算，确认真实逻辑层级与准确条目数——**材料几条就排几个，绝不为排版对称硬凑编号**）。
  2. 读取 [references/aesthetics.md](references/aesthetics.md) 确立审美与差异化方向；若命中具体主题，读取对应主题 Skill `styles/<id>/style.md`（商业路演、学术报告、技术架构、分析决策、管理汇报、品牌创意、教育培训），做出**一眼能分辨题材气质**的专属设计；否则读 [references/create.md](references/create.md)。
  3. 用 `update_notes` 写清任务级设计系统（受众与阅读场合、主题配色与明暗节奏、字体搭配、目录与正文结构、每页不重复的构图安排），调用 `init_deck` 起工程（默认自由画布 `layout: free`，摆脱老旧固定模板槽位），再逐页用 `write_file` 自由精雕 `.page`（元素语法见 [references/pptd.md](references/pptd.md)）。
- **编辑已有 PPTX（扩页 / 缩页 / 改写精简 / 换风美化 / 局部修改）**：
  - 调用 `configure_edit` 并用 `import_pptx` 读入原稿、看原稿渲染总览。
  - 缩页读 [references/shrink.md](references/shrink.md)，其余编辑读 [references/editing.md](references/editing.md)。
  - **扩页、缩页和改写的具体方法由你自主决定**：不必拘泥于原 PPT 的笨重表格或松散版式，可以把大段文字或密集表格重组为流程图（用 `connect` 自动连线）、时间轴、核心指标卡、对比结构或精炼口语要点；`assemble_pages` 和 `init_deck` 都是可选工具，核心是信息准确、结构更清晰、画面更好看。
  - **内容保真是交付硬门槛**：重建版式可以，丢内容不行。交付前用 `set_content_map` 登记每页原稿的去向（restyle/同页数 rewrite 自动按页对应），用户授权的局部改写/删除用 `record_changes` 登记；未登记的原稿内容丢失会被 `deliver` 拒绝。

## 四条全链路必守准则

1. **信息准确与真实条目数**：不篡改/错算材料数据，不错排逻辑层级；有 2 条要点就做 2 栏/上下双块，绝不硬凑 03。
2. **目录与正文严格对应**：若包含目录，**目录固定在第 2 页（紧跟封面后）**，目录前绝无正文；目录章节数与每个章节标题必须与正文过渡页/章节标题**逐字一致**。
3. **图表清晰带图例**：多系列/饼图/分类图保持清晰图例与可读中文系列名；确保图表文字、数据标签、坐标轴与背景/卡片颜色对比鲜明。
4. **视觉自查为核心优化环**：用 `render_pptd` 导出真实 PPTX 与页面图，用 `view_image` 看总览和逐页大图（详细标准见 [references/review.md](references/review.md)），用眼睛判断文字溢出/遮挡、配色对比、版式雷同、图表清晰度和信息重组效果，自己迭代修好后再 `record_review` 并 `deliver`。
