# 风格包开发方法（Style Pack Playbook）

一份风格包 = **同一条生成链路**里，按场景整体替换的一套“场景说明 + 主题 + 页面布局 + 文字预算 + 包内检查”。
第一个包 `business-stage`（商业上台演示）的完整过程见 `reports/opt40`～`opt44`；本文把它沉淀成可以多人并发复用的步骤。

---

## 1. 原理：同一条链路，换一套“风格包”

```
需求 → (研究) → 路由：命中哪个包？ ──否──> 默认流程（create.md + 默认骨架，冻结不变）
                       │是
                       ▼
           读 styles/<id>/style.md → init_deck(style=<id>, theme, pages[layout, reader_task, budget, visual])
                       ▼
           填页 / free 自由构图 → render_pptd（通用检查 + 本包 stage_* 检查）→ 看图 → deliver
```

- **流程、工具、门禁不变**，只有“写什么、怎么排、多密”随包变化。
- 路由由模型根据每个包 `pack.yaml` 的 `when` 判断；多个包同时开启时，提示词里列出全部包的 `when`。
- 开关：`PPT_STYLE_PACKS=a,b,c`（逗号分隔）；不设置时默认流程逐字节不变。
- `PPT_PACK_REASONING_EFFORT=medium`：模型读取风格包后（设计/搭建/修改阶段）提升推理档位；研究和路由阶段仍用默认档。

### 文档、主题、布局必须一起换
只换文档不换模板会互相打架（文档说“不要卡片”，模板全是卡片，模型来回改）。所以一个包里这几样是**成套**设计的：

| 文件 | 作用 | 谁读 |
|---|---|---|
| `pack.yaml` | id、名称、`when` 路由条件（含“不用于”）、主题清单、布局清单（文件/页型/预算/字数上限）、包内检查阈值、`next` 填页指引 | 运行时 + 路由提示词 |
| `style.md` | 场景说明：叙事、页数、文字预算、视觉语言、图片、证据、布局一览、自由设计、自查 | 模型（命中后读） |
| `deck-<theme>.pptd` | 主题：颜色 token、字级 textStyles、表格样式 | init_deck 写入工程 |
| `pages/*.page` | 每种布局的起始页（带【待填…≤N字】槽位） | init_deck 复制 |
| `eval-cases.json` | 评测用例：应命中 / 不应命中（`expect`） | 实跑 A/B 与报告 |

目录：`runtime/ppt_agent/skills/ppt-maker/styles/<id>/`。

---

## 2. 并发开发规则

1. **每个包只改自己的目录**：`styles/<id>/` 和 `reports/packs/<id>/`。互不冲突，可以多人/多会话同时做。
2. **不改共享代码**：`style_packs.py`、`tools.py`、`agent.py`、`pptd.py`、`pptd_backend/`、`create.md`、默认骨架。
   需要新能力（新元素类型、新检查、渲染器支持）时，单独提出，由一个人改共享代码并跑完整回归（测试 + `creation_freeze.py` + 24 次新建工具回放 665/3），再通知各包。
3. **包 id**：小写字母数字和 `-`，如 `management-report`。实跑 `--label` 用短前缀（如 `mr1`、`mr2`），避免和别人的结果目录混在一起。
4. **路由边界在 `when` 里写死**：每个包都写“不用于：……”，尤其要排除相邻包的场景。新包上线前要和已上线的包一起开启，检查互相不抢题（见 §4 第 8 步）。
5. **合入门槛**：`python3 -m pytest -q tests`（含对每个包的通用测试）+ `python3 scripts/check_style_pack.py <id>` 0 错误 + 实跑报告。

---

## 3. 场景清单（建议的并发分工）

Kimi 原版场景文档：`docs/style-guides/*.md`，总纲 `guide/slides_categories.md`（含通用规则与严禁事项）。

| 包 id（建议） | 场景 | Kimi 参考 | 回归新建题命中 | 状态 |
|---|---|---|---|---|
| `business-stage` | 商业上台演示：路演、客户提案、投标述标、产品/平台发布 | business-plan + brand-creative | c6 c7 c10（c4 视情况） | 已完成（默认关闭） |
| `management-report` | 管理汇报：工作汇报、复盘、季度/年度总结、OKR | management-report | c8 k04（c1 视情况） | 待做 |
| `academic-defense` | 学术/答辩：毕业/转正答辩、开题、中期、结题 | academic-research | c5 c1 | 待做 |
| `education-training` | 培训课件：新人培训、制度/产品培训、科普 | education-training | v5 | 待做 |
| `analysis-decision` | 分析决策：行业/市场研究、咨询、方案比选、投资分析 | analysis-decision | c2 | 待做 |
| `brand-creative` | 品牌创意：品牌故事、活动策划、作品集、文化活动 | brand-creative | c3（c9 视情况） | 待做 |
| `tech-engineering` | 技术方案：架构评审、技术分享、事故复盘 | tech-engineering | — | 待做 |

回归题清单示例：`eval-cases/final-cases.json`；1.6 基线成品与渲染图：`reports/opt28/replay-full/opt28/<case>.pptx`、`<case>-render/`。

---

## 4. 开发步骤

### 第 0 步：立题（写进 `reports/packs/<id>/PLAN.md`）
- 场景的**读者任务**是什么（理解 / 相信 / 决策 / 记住 / 照做）？阅读型还是演讲型？
- 和默认流程比，**哪里不对**？拿 2–3 道命中题的 1.6 成品图，写出具体问题（太密、太均分、缺图、缺数据图、叙事不对……）。
- 读 Kimi 对应的场景文档，摘出**可执行**的规则（叙事骨架、页型、密度、配色、禁忌），不要整篇照搬（原文偏长，占上下文）。

### 第 1 步：脚手架
```bash
python3 scripts/new_style_pack.py management-report --name 管理汇报
```
从 `business-stage` 复制一份，id 已替换；`when`、`eval-cases.json`、`style.md` 顶部留了 TODO，**没清完 TODO 之前检查会失败**（防止半成品上线）。

### 第 2 步：路由条件与评测用例
- `pack.yaml` 的 `when`：一句“适用：……”列具体场合和典型说法；一句“不用于：……”列排除项，**必须包含相邻包的场景**以及“用户给了模板/品牌规范”。
- `eval-cases.json`：至少 4 条应命中（`"expect": "<id>"`，其中 2 条用代表性回归题原文）、2 条不应命中（`"expect": null`，用相邻场景的题）。可加 `"file"` 字段带输入材料。

### 第 3 步：写 `style.md`（中文、精简、与布局一一对应）
沿用 business-stage 的章节结构：
1. 适用 / 不适用（与 `when` 一致）；本文件替代 create.md 的哪些部分。
2. 一句话原则（这个场景的页面“是什么”：business-stage 是“演讲的视觉提示，不是讲稿”）。
3. 叙事与页数：段落顺序表（段落 → 常用布局 → 读者任务）、默认页数、节奏规则。
4. 每页文字预算表（**上限，不是目标**）。
5. 视觉语言：视觉重心、禁用的套路（卡片网格/均分）、字号层级、配色规则、主题怎么选。
6. 图片：什么时候必须找真图、去哪里找、规划前先备图、找不到怎么办。
7. 证据：来源、时点、目标 vs 完成量；**用户只给题目时怎么办**（自拟示例并标“示意数据”，不留填空）。
8. 布局一览表（`| layout | 类型 | 结构 | 何时用 |`，检查会核对每个布局都在表里）。
9. 自由设计页（free）：哪些页该用、构图方法、可用手段、构图参考。
10. 交付前自查清单。

### 第 4 步：主题（`deck-<theme>.pptd`，通常 1 深 1 浅或 1–2 套）
- 保留 `title: 【待填：演示标题】` 与 `totalPages:` 行（init_deck 替换它们）。
- 颜色 token 名沿用：`primary secondary accent bg panel ink muted line overlay`，可选反色页 `alt_bg alt_panel alt_ink alt_muted alt_line alt_accent`；页面里只能用 `$token`。
- 字级 textStyles 按场景定：演讲型标题 30+、正文 15+；阅读型可以更小但正文 ≥12。
- **对比度**：小字（<18pt）对底色 ≥4.5:1，大字 ≥3:1。浅底上的强调色最容易不够（business-stage 浅色主题橙色 #D2602A 只有 3.5:1，改成 #B04D1E 才过）。
- 配色避开 AI 套路（蓝紫渐变、青紫霓虹、彩虹、玻璃拟态）；有品牌主色时把 accent 换成品牌色。
- **主题色由题材决定，不在包里写死**（opt48）：包只提供中性的浅/深两套，题材颜色由模型通过 `init_deck(palette={main, accent})` 指定（农业：绿 + 麦黄；海洋：深蓝 + 沙色）。工具会把背景、卡片、细线往 main 方向染色，并保证文字在背景和卡片上都达到对比度。新包不必为不同题材多做主题，但要用 `check_style_pack.py <id> --palette '{"main": "#3E8E2F", "accent": "#F2C230"}'` 验证换色后仍然 0 错误 0 警告。
- 浅色底上亮黄、亮绿做文字一定会被压暗。想要明亮的强调色，就只把 accent 用在色块、大数字底色上，文字另用深色 token。

### 字体与字号由包决定（opt50）
- `pack.yaml` 的 `typography` 声明整份稿的字体搭配：`heading`（title/display/statement 及 22pt 以上无样式文字）、`body`（其余）、`numbers`（$num/$chapter 及大号数字）、`label_min`。现有包：brand-creative 和 academic-defense 用"宋体标题 + 黑体正文"，其余全黑体。
- check_pptd / render_pptd 前，工具把每个文字元素（含 paragraphs 里的 run、表格、图表）的 fontFamily 改成角色字体（等宽字体保留），低于下限的字号自动抬高：正文 = `checks.min_font`，标签/来源/页码 = `label_min`（10.5），表格 = min(min_font, 12)。结果里的 `typography` 字段写明改了什么；模型放不下时应删字或给框更多空间，不要再缩小。
- 模板本身必须已经符合（测试 `test_pack_templates_already_follow_their_typography`），否则每份稿一开始就被工具改写。
- 只对风格包的稿生效（manifest 有 `style`）；默认流程和编辑链不变（新建工具回放 335/336 一致，1 条已知差异）。
- `stage_display_paragraph`（提醒，不拦交付）：28pt 以上超过 40 字的句子，提示改成短主张加正文。

### 封面二选一（opt50）
启用的 4 个包都有 `cover`（原封面）和 `cover-photo`（全幅照片 + `$photo_shade` 深色渐变 + `$photo_ink` 白字）。有清晰横图时用 cover-photo，没有就用 cover。

### 启用哪些包（11-06 决定：少而有区别）
发布镜像只开 `business-stage, analysis-decision, management-report, brand-creative`。academic-defense / education-training / tech-engineering 保留在仓库，但默认不开，对应请求走默认流程（即 1.6 的路径）。要重新开启某个包，必须先让它在字体、封面、版式里至少 2 项上和已开启的包有明显区别，再按第 8 步做 A/B。

### 第 5 步：布局（`pages/*.page`）
- 每个布局一个文件；`pack.yaml` 登记 `file / pageType / budget / max_chars / headerless`。
- 必须有 `title` 和 `page-no` 元素；内容页的页首（`kicker / title / head-rule`）和页脚（`foot-note / foot-dash / page-no`）**全包统一坐标**；不需要页首的（整页主张、全幅图）设 `headerless: true`。
- 槽位写成 `【待填：说明，≤N字】`：模型照着写，离线检查也按 N 字填满来测容量。**每个文字槽都必须有 ≤N字**（静态检查会提示按框大小约能放多少字），且 N 不能超过本包 `checks` 的单块/单页上限。
- **所有占位都以 `【待填` 开头**，包括表格单元格、图表类别和系列名（不要写 `【组别A】`、`【数值+单位】`）；表格/图表里的示例数字只是占位，模型必须替换，没替换会被拦下。
- 图片位写 `src: '【待填：说明】'`（未替换会被检查拦下）。
- 坐标对齐 8 的倍数，左右边距 48–64，960×540 画布内。
- 要一个 `pageType: any` 的 `free` 布局（空白画布，只有 title 和 page-no）给自由构图。
- 布局数 8–12 个够用：覆盖该场景的主要“关系类型”（顺序、层级、对比、占比、时间、空间、整页主张、真图）。不要做“三列卡片 + 结论”这种通用模板。

### 第 6 步：包内检查阈值（`pack.yaml` 的 `checks`）
| 键 | 含义 | business-stage |
|---|---|---|
| `max_page_chars` | 内容页可见字数上限（页脚/kicker 不算）；布局可用 `max_chars` 覆盖 | 180 |
| `max_block_chars` | 单个文本元素上限（防段落） | 48 |
| `min_font` | 正文最小字号 | 13 |
| `label_styles` | 可以更小的标签样式 | kicker, tag, foot |
| `repeat_ok` | 允许相邻重复的布局 | free |
| `grid_ok` | 不算卡片网格的布局（如流程图节点） | diagram |

阅读型场景（管理汇报、分析决策）字数阈值应明显高于演讲型；阈值用 1.6 成品和 Kimi 样稿各量一遍再定。检查都是 warning，引导模型而不阻断交付。

### 第 7 步：离线验收（不调模型）
```bash
python3 scripts/check_style_pack.py <id>
```
- 静态：pack.yaml 字段、`when` 有排除、页型/headerless 一致、token 在每个主题都有定义、布局都在 style.md 里。
- 满额渲染：用**全部布局**建一份稿，每个文字槽、表格单元格、图表类别按 `≤N字` 填满，图片位放生成图，**每个主题**各渲染一次；模板自带的最多条目数在满额时也必须不超本包字数上限。
- 要求：0 错误；warning（溢出风险、低对比度、stage_*）全部修掉——模板的问题模型每次都会撞上。
- 打开 `reports/packs/<id>/offline/overview-<theme>.png` 看图：满额时是否仍然好看、留白是否合理。

### 第 8 步：实跑 A/B
```bash
docker build -q -f scripts/Dockerfile.pack-dev -t ppt-agent-submit:pack-<id> .
python3 scripts/replay_live.py --label <p>1 --image ppt-agent-submit:pack-<id> --label <p>2 --image ppt-agent-submit:pack-<id> \
  --env PPT_STYLE_PACKS=<id> --env PPT_PACK_REASONING_EFFORT=medium --env LLM_HTTP_TIMEOUT=900 \
  --cases <全部用例 id，逗号分隔> --cases-file runtime/ppt_agent/skills/ppt-maker/styles/<id>/eval-cases.json \
  --concurrency 6 --max-seconds 7200 --run-dir reports/packs/<id>/ab1 --detach
python3 scripts/pack_report.py --pack <id> --run reports/packs/<id>/ab1 --run reports/opt28/replay-full \
  --cases runtime/ppt_agent/skills/ppt-maker/styles/<id>/eval-cases.json
```
- 每题至少 2 次（kimi 单题波动 ±30%，medium 思考量时有时无）。
- `pack_report.py` 输出 `reports/packs/<id>/report.md`（路由是否正确、页数、free 页、真图、字/页、请求、分钟、tokens、包内警告）和每题对比图 `compare-<case>.png`（含 1.6 基线）。
- **路由冲突检查**：和已上线的包一起开启再跑一遍（`--env PPT_STYLE_PACKS=business-stage,<id>`），用例里加上对方包的命中题，确认互不抢题。
- 看图：每题至少打开 3–4 页大图（封面、最复杂的一页、数字页、收尾），不只看总览。

### 第 9 步：验收标准
| 项 | 要求 |
|---|---|
| 路由 | 应命中用例全部命中；不应命中用例全部走默认/其他包；与已上线包同开不冲突 |
| 交付 | 全部完成，check 0 error，无模板残留（xx/20XX/“≤N字”） |
| 质量 | 与 1.6 并排，用户确认“明显更符合场景”；内容事实无新增编造（示意数据有标注） |
| 成本 | 请求数、用时记录在报告里；比 1.6 高时写明原因（medium 推理、取图、自由页） |
| 默认不变 | 共享代码没动；若动了，跑 24 次新建工具回放 665/3 |

### 第 10 步：上线
1. 合入 ppt-agent-harness（测试全过）。
2. 同步到 mcp-ppt：复制 `styles/<id>/` 目录（**纯数据，不涉及代码**），更新 `source-manifest.json` 的文件哈希、README 场景列表、`VALIDATION.md`，跑测试和 `verify_snapshot.py`，提交推送。
3. 部署时把 id 加进 `PPT_STYLE_PACKS`（逗号分隔）。

---

## 5. 经验（business-stage 踩过的坑）

1. **只换文档没用，要成套换**：文档、主题、布局冲突时，模型会来回改。
2. **密度在规划时定**：每页 `budget` 写进 init_deck 计划；写满再删、或缩小字号，都会失败。
3. **用户只给题目时会做成“填空模板”**（xx%、20XX、“（≤24字）”）：style.md 要写明“自拟示例项目、标注示意数据”，并有残留检查。
4. **研究后先读 create.md 会绕过风格包**：运行时已在 create.md 返回里加了路由提醒（共享代码已处理，包里不用管）。
5. **图片要在规划前备好**：先取官网图/搜场景图、拼图挑选、在笔记里分配到页面；规划后再找图通常就不找了。
6. **模板决定上限**：模板版再提高推理档位也跳不出模板；`free` 自由构图页 + medium 推理才出现错配网、分层架构、环形图、照片渐变封面这类构图。
7. **推理档位**：kimi-k3 low ≈ 不思考；medium/high 在整份任务里都有波动，medium 更快、自由页更多，默认用 medium。
8. **对比度**：浅色主题的强调色最容易不够，用离线检查量出来再改。
9. **页首一致性**：整页主张、全幅图、free 页要 `headerless`（free 页自动豁免），否则会被报 header_drift。
10. **评测**：每题 2 次以上；结论回到图上看；“运行完成/检查通过/请求少”都不等于好看。
11. **模板装饰会被照抄**：布局里不要放没有信息的装饰占位（空心圆环 + ＊、圆圈里的箭头）。模型会原样保留，或者往里塞一个字，成品里就出现意义不明的大圈（1.7 比赛反馈，brand-creative 的 manifesto/closing 页）。装饰要么来自主体（真实图片局部、主体的图形/字形），要么不放。
12. **配色同质会被看出来**：7 个包 14 套主题都是“中性底 + 橙红强调”，农业题被做成黑 + 橙，竞品是绿 + 黄。新包的默认 accent 不要再用橙红，题材色交给 palette。
13. **示例会被照抄**：style.md 和工具说明里的示例色值、示例文案，模型常常原样使用。示例要中性，或者确实就是希望的默认值。

---

## 6. 工具速查
| 命令 | 用途 |
|---|---|
| `scripts/new_style_pack.py <id> --name 名称` | 从 business-stage 复制脚手架 |
| `scripts/check_style_pack.py <id>` | 静态校验 + 每个主题满额渲染，输出总览图 |
| `scripts/replay_live.py ... --env PPT_STYLE_PACKS=<id>` | 实跑（真模型） |
| `scripts/pack_report.py --pack <id> --run ...` | 实跑汇总表 + 与基线的对比图 |
| `python3 -m pytest -q tests/test_style_packs.py` | 对每个包的通用测试（结构、全部布局可建、评测用例齐全） |
