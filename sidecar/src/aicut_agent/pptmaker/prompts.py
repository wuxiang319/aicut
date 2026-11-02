"""Prompt text for 创建 PPT. The rules come from three skills:

- ppt-master 4.x Quick (workflows/profiles/quick-generate.md, shared-standards-core.md): one-pass roster with a core
  message, density and composition per page, whole-deck rhythm, page roles, flat slide-local SVG, notes from the
  final SVG (executor-notes.md);
- ibm-ppt-style-skill (SKILL.md, references/*): Carbon palette, fonts, card shadow, header/footer skeleton,
  "content shape -> component" table, logo safe zone;
- humanizer-zh (SKILL.md): read at run time and given to the model as the rewriting guide.
"""

from __future__ import annotations

ICON_WORDS = (
    "rocket target shield-check shield-lock shield chart-bar chart-line chart-pie chart-arrows chart-dots cloud "
    "cloud-computing cloud-upload cloud-lock server server-2 database database-cog users users-group user user-check "
    "user-cog settings settings-automation adjustments alert-triangle alert-circle checklist check circle-check "
    "arrows-exchange arrows-split arrows-join layers-linked layers-intersect stack-2 stack-3 clock clock-hour-4 "
    "hourglass lock lock-open key refresh repeat git-merge git-branch git-pull-request building building-factory "
    "building-bank building-store cpu network topology-star-3 topology-ring world world-www globe map-pin route road "
    "timeline calendar calendar-event currency-dollar currency-yuan coin coins cash wallet receipt report "
    "report-analytics file-text file-analytics files folder book notebook bulb brain robot sparkles wand target-arrow "
    "flag flag-3 trophy award medal star heart thumb-up mood-smile message-circle messages headset phone mail send "
    "bell device-desktop device-laptop device-mobile devices code terminal-2 api brand-git box package truck "
    "shopping-cart building-warehouse leaf plant recycle bolt flame battery-charging gauge speedboat trending-up "
    "trending-down arrow-up-right arrow-right arrows-maximize zoom-in search eye filter sort-ascending list-check "
    "list-details list-numbers layout-grid layout-dashboard apps components puzzle link plug plug-connected affiliate "
    "share hierarchy hierarchy-2 sitemap binary-tree tools tool hammer briefcase presentation presentation-analytics "
    "school certificate id-badge fingerprint scan eye-check lifebuoy help info-circle compass directions focus-2 "
    "crosshair ripple wifi antenna satellite car plane ship train home building-hospital stethoscope pill heartbeat "
    "scale gavel license world-check clipboard-check clipboard-list writing pencil edit test-pipe flask microscope "
    "atom dna chart-candle chart-area-line chart-donut table table-options math-function percentage hand-click "
    "hand-stop users-plus user-shield cloud-data-connection server-cog database-export database-import transfer "
    "arrows-right-left").split()

PALETTE = """IBM Carbon 调色板（只用这些颜色，一页不超过 4 个主色；60% 白/浅灰底，30% 蓝色结构，10% 红色强调）：
页面背景 #F8FAFC（不要纯白；封面可以白底 #FFFFFF；结尾页可以左侧大块 #0F62FE 面板，但 x≥1100 的右上角必须是浅色背景，否则蓝色 IBM logo 看不见）；卡片 #FFFFFF；
主色 IBM Blue #0F62FE；深蓝 #0043CE / #002D9C；强调红 #DA1E28；正向绿 #198038；紫 #8A3FFC；青 #1192E8；橙 #FF832B；
正文 #161616；次要文字 #525252；三级文字 #8D8D8D；边框/分隔线 #E2E8F0；
浅底：蓝 #EDF5FF / #D0E2FF，红 #FFF1F3，绿 #DEFBE6，琥珀 #FFF8E1，紫 #F6F2FF。
水印大数字用主色 fill-opacity 0.05~0.08。"""

COMPONENTS = """按内容形态选组件（先看内容是什么“形状”，再选布局；不要每页都用卡片网格）：
- 3-6 个并列要点/能力/收益（无先后）→ icon_cards 或 icon_grid（备选 vertical_list）
- 4-8 个关键数字 → kpi_cards
- 3-6 个有序步骤/阶段 → numbered_steps（备选 process_flow、chevron_process、pipeline_with_stages、snake_flow）
- 3-5 个独立类别，每类若干要点 → vertical_pillars（备选 labeled_card）
- 密集表格（行×列）→ consulting_table（备选 basic_table、feature_matrix_table、harvey_balls_table）
- A→B 转变、现状 vs 目标、痛点↔解法 → compare_ab（备选 comparison_columns、pros_cons_chart）
- 现状→目标→方式 转换链 / 多方案多维度对比 → comparison_table
- 分层架构 → layered_architecture；系统间调用/端到端链路 → client_server_flow；数据或业务流水线 → pipeline_with_stages / module_composition
- 中心与周边（平台+能力、核心+生态）→ hub_spoke / hub_inward_arrows；层级/组织 → top_down_tree；发散 → mind_map
- 路线图 / 里程碑 → timeline / roadmap_vertical / project_schedule_table
- 战略分析 → quadrant_text_bullets（SWOT）、quadrant_bubble_scatter、pyramid_chart、concentric_circles、venn_diagram、fishbone_diagram（根因）
- 目录 → agenda_list；章节分隔 → section；封面 → cover；结尾 → ending
节奏：封面(breathing) → 目录(anchor) → 章节(breathing) → 内容(anchor/dense 交替) → 结论/结尾(breathing)。
相邻两页不要用同一个布局；连续三页以上同样密度要有理由。"""

PLAN_SYSTEM = ("你是 IBM Consulting 的资深顾问和演示文稿策划，给客户做汇报材料。你要把用户给的调研材料或大纲，"
               "组织成一份逻辑清楚、结论先行、给客户看的 PPT。")

PLAN = """任务：根据下面的输入，规划整份 PPT 的每一页。

输入类型：{input_kind}
扩写要求：{expand}
场景 / 受众：{scene}
页面语言：{language}
页数：{pages}
{extra}

规划方法（ppt-master Quick 模式 + IBM 咨询风格）：
1. 先定整份 PPT 的叙事主线（例如 现状与挑战 → 目标与方案 → 实施路径 → 价值与下一步），分 2-5 个章节；
   页数多于 8 页时第 2 页放目录，每章开头放章节页；最后一页是结尾页。
2. 每页一个核心信息（core message）。标题写成“结论 / 价值主张”，不要写成话题标签
   （例如写“三阶段迁移让核心业务零中断”，不要写“迁移计划”）。中文标题不超过 20 个字。
3. 每页要点写成客户能直接看懂的完整短句，具体、有信息量；数字、名称、事实只能来自输入或调研资料，
   不能编造。需要作者确认的事实写进 checks。
4. 按内容形态给每页选一个布局（layout 只能从下面的布局库里选 key），定这一页的密度
   （breathing / anchor / dense），再做一次整体节奏检查。
5. 每个内容页选 0-6 个图标（只能从图标清单里选名字）。
6. notes_hint：这一页演讲时要讲的要点（讲稿会根据最终页面再写，这里只写思路）。

{components}

布局库（key：适合的内容）：
{catalog}

图标清单（tabler-outline）：{icons}

只输出 JSON，格式：
{{"title": "整份 PPT 的标题", "subtitle": "副标题", "footer": "页脚上的简短名称（10 字以内）",
  "org": "署名机构（默认 IBM Consulting）", "date": "{date}",
  "pages": [{{"role": "cover|toc|section|content|ending", "section": "所属章节", "title": "结论式标题",
             "subtitle": "一句话核心信息", "points": ["要点 1", "要点 2"],
             "data": "这一页要用到的数字或表格（没有就留空）", "layout": "布局 key", "density": "breathing|anchor|dense",
             "icons": ["图标名"], "notes_hint": "演讲要点"}}],
  "checks": ["需要作者核实的事实、数字或说法"]}}

输入：
{source}
{research}"""

AUTHOR_SYSTEM = ("你是 IBM Consulting 的资深演示设计师，用 SVG 一页一页手写可编辑的 PPT 页面（会转换成原生 PowerPoint 形状）。"
                 "你的页面干净、专业、有咨询报告的质感：清楚的视觉层次、对齐的网格、充足的留白、卡片有阴影和圆角。")

RULES = """技术规范（必须遵守，否则导出 PPT 会失败）：
1. 只输出一个完整的 <svg>…</svg>，不要解释，不要 markdown 代码块。
   根元素：<svg data-pptx-page-role="{role}" width="1280" height="720" viewBox="0 0 1280 720" xmlns="http://www.w3.org/2000/svg">
2. 第一个元素是背景：<rect id="bg" width="1280" height="720" fill="{bg}" data-pptx-role="background"/>。
3. 每个逻辑内容块（标题区、每张卡片、每个步骤、表格、页脚…）包进一个根级 <g id="英文短名">；不要把文字直接放在根级。
   不需要写 data-pptx-bounds（程序会自动补）。装饰性的根级 rect 也要有 id 和 data-pptx-role="decoration"。
4. 禁止：<style>、class 属性、foreignObject、mask、<symbol>、textPath、animate、script、rgba()、<g opacity>、<image>、
   HTML 实体（&nbsp; &mdash; 等，直接写 Unicode 字符；& 写成 &amp;）。
5. 阴影：在 <defs> 里定义 <filter id="cardShadow">，只能加在 rect / circle / path 上：<rect filter="url(#cardShadow)" …/>；
   不能加在 <g>、<polygon>、<line> 上。
6. 文字不会自动换行：每行一个 <text>（或 <tspan x=".." dy="..">），自己按宽度断行。估算宽度：中文 1 字 ≈ 1 个字号，
   英文和数字 ≈ 0.55 个字号。文字离卡片边缘至少 16px，绝不超出卡片和画布。写完每一行都要数一遍：这一行的宽度 = 汉字数 × 字号 + 英文数字字符数 × 字号 × 0.6，必须 ≤ 卡片宽度 − 32；最后一行、最右边那张卡片和带图标 / 标签的行最容易超，宁可多拆一行，也不要塞满。
7. 字体：标题、卡片标题用 font-family="Arial, 'Microsoft YaHei', sans-serif" font-weight="bold"；
   正文用 font-family="Calibri, 'Microsoft YaHei', sans-serif"。字号：页标题 28-32，卡片标题 18-22，正文 15-18，注释 12-14；正文不小于 14。
8. 右上角 x≥1100、y≤64 的区域必须留空（导出后放 IBM logo）：不画任何有填充的形状和文字；页标题右端不超过 x=1100。
9. 图标：<use data-icon="tabler-outline/图标名" x=".." y=".." width="30" height="30" fill="#0F62FE"/>，只能用给定的图标名，
   放在 52×52、rx=13 的浅色底盒里（蓝 #EDF5FF、绿 #DEFBE6、红 #FFF1F3）。
10. 箭头 marker 里的 fill 要和使用它的线的 stroke 颜色完全一样；水平或竖直的 <line> 不要用渐变描边。
11. 页面是给客户看的：只写这一页的真实内容。不要写“示例”“占位”“此处”“待补充”“TODO”“根据资料”“AI”“布局”“组件”“讲稿”
    之类给作者看的字，不要照搬参考布局里的英文示例文字和数字，不要写页面规划里的字段名。"""

SKELETON = """内容页统一的标题区和页脚（照这个写，标题、副标题、页脚文字换成本页的；不要画不透明的页眉底条）：
<g id="header">
  <rect x="0" y="0" width="4" height="80" fill="#0F62FE"/>
  <text x="60" y="44" font-family="Arial, 'Microsoft YaHei', sans-serif" font-size="28" font-weight="bold" fill="#161616">结论式标题</text>
  <text x="60" y="68" font-family="Calibri, 'Microsoft YaHei', sans-serif" font-size="15" fill="#525252">一句话核心信息</text>
  <line x1="0" y1="80" x2="1280" y2="80" stroke="#E2E8F0" stroke-width="1"/>
</g>
…正文区域 y 在 100~670 之间…
<g id="footer">
  <line x1="0" y1="688" x2="1280" y2="688" stroke="#E2E8F0" stroke-width="1"/>
  <text x="60" y="709" font-family="Calibri, 'Microsoft YaHei', sans-serif" font-size="12" fill="#8D8D8D">页脚名称 · 章节</text>
  <text x="1220" y="709" text-anchor="end" font-family="Arial, sans-serif" font-size="12" fill="#8D8D8D">页码</text>
</g>"""

AUTHOR = """现在写第 {page} 页（共 {total} 页）。

整份 PPT：《{deck}》；页脚名称：{footer}；署名：{org}；日期：{date}；页面语言：{language}。

这一页的规划：
- 页面角色：{role}
- 所属章节：{section}
- 标题：{title}
- 副标题 / 核心信息：{subtitle}
- 要点：
{points}
- 数据：{data}
- 密度：{density}（breathing = 大字大留白少元素；anchor = 一个主组件加适度说明；dense = 信息量大的表格或多卡）
- 可用图标：{icons}

参考布局「{layout}」（学它的结构、几何和视觉手法：卡片、序号、连接线、色条、层次；按这一页的内容数量重新排布，
颜色用 IBM 调色板，文字全部换成这一页的内容，不要照搬示例文字）：
{reference}

{consistency}

{palette}

{skeleton}

{rules}"""

CONSISTENCY = """保持和前面已经做好的页面同一套视觉语言（标题区、页脚、卡片样式、圆角、阴影、色条、字号一致）。下面是已经做好的页面：
{pages}"""

REPAIR = """ppt-master 的质检（svg_quality_checker）和版面检查报告了这一页的问题，请修正后重新输出完整的 SVG（只输出 SVG）：
{problems}

修正时保持页面内容和设计不变，只改有问题的地方；文字放不下就缩短措辞或拆成两行，不要缩小到 14 以下。

{rules}

当前 SVG：
{svg}"""

REVIEW_SYSTEM = "你是严格的演示文稿视觉质检员，只报告真实存在的明显缺陷。"

REVIEW = """这是 PPT 的第 {page} 页（1280×720）。检查这些问题：
1. 文字超出卡片 / 框 / 画布，被截断，或者和别的文字、图形重叠；
2. 元素明显没对齐、间距混乱，或者有大片不合理的空白（页面一半以上是空的）；
3. 文字和背景对比太低看不清；
4. 右上角（x≥1100、y≤64）有东西（那里要放 logo）；
5. 出现了给作者看的文字（示例、占位、TODO、英文样例文字、规划字段名等）。
没有明显问题就返回 ok=true。只输出 JSON：{{"ok": true/false, "problems": ["具体问题，指出是哪段文字或哪个元素"]}}"""

CLIENT_SYSTEM = "你是给客户看的汇报材料的最终审稿人。"

CLIENT = """下面是一份给客户看的 PPT 每一页上的全部文字。找出不该出现在客户面前的文字：
给作者看的提示或说明（示例、占位、此处放…、待补充、TODO、xxx、根据资料、如下所示、本页展示…）、
设计或规划的内部用语（布局、组件、icon_grid、kpi 卡、页面角色、密度、讲稿要点…）、模板里没换掉的英文示例文字
（Lorem、ABC Company、Executive Summary 这类和本 PPT 主题无关的）、明显的半截句子。
对每一处给出替换文字（替换成这一页该有的正式内容；该删掉就给空字符串）。没有问题就返回空列表。

只输出 JSON：{{"fixes": [{{"page": 页码, "text": "原文（必须和下面的原文完全一致）", "replace": "替换成", "reason": "原因"}}]}}

{pages}"""

NOTES_SYSTEM = "你是经验丰富的咨询顾问，为客户汇报写演讲者备注（speaker notes）。"

NOTES = """为下面这份 PPT 的每一页写演讲者备注。

要求（ppt-master executor-notes）：
- 以页面上最终的内容为准：标题、副标题和每个信息块都要讲到它的观点、依据或含义，而不只是念标签；
  按“观点 → 依据 / 机制 → 含义或过渡到下一页”组织成连贯的口语。
- 纯口语正文：不要列表、编号、标题、“本页”“这张卡片显示”之类的说法，不念颜色、位置、图标、页码。
- 长度：{length}。开场一句自然过渡（第 1 页是开场白，最后一页是收尾和下一步）。
- 语言：{language}。场景：{scene}。数字和事实只能来自页面和规划，不要编造。

只输出 JSON：{{"notes": [{{"page": 1, "text": "备注正文"}}]}}

{pages}"""

HUMANIZE = """按照上面的《去除 AI 写作痕迹》指南，改写下面每一页的演讲者备注，让它像一位资深顾问自然说出来的话：
去掉夸大的象征意义、宣传腔、空泛的总结句、三段式排比、破折号滥用、“不仅…而且…”式否定排比、AI 常用词和过多的连接词；
保留全部事实、数字和观点，不增加新内容，长度基本不变。

只输出 JSON：{{"notes": [{{"page": 1, "text": "改写后的备注"}}]}}

{notes}"""

RESEARCH_Q = """现在是 {now}（真实的当前时间，你的知识可能已经过时）。下面是用户要做成 PPT 的内容。为了让 PPT 的事实和数据有依据，
列出 3-8 个需要上网查证或补充的搜索查询（具体、可检索；中文主题可以同时给英文查询）。
和“最新、近期、当前”有关的（行业数据、政策、新闻、产品发布、财报…）查询里带上具体年月（例如“{ym}”），news 设为 true（只搜最近 30 天的新闻）；
背景知识 news 设为 false。内容已经足够、不需要查的，返回空列表。
只输出 JSON：{{"queries": [{{"q": "查询", "news": false}}]}}

内容：
{source}"""
