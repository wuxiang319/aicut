# AICut 设计文档 v0.1（基于 Shotcut 的可定制 AI 剪辑器）

> 目标：自用的 Windows 视频剪辑器。底座是 Shotcut，在它上面加 AI 能力（调用 OpenAI 兼容 API）和给智能体用的控制接口（MCP），可以通过对话完成剪辑。

## 1. 调研结论

调研对象：Shotcut master `34dde4f`（2026-10-22），本地路径 `aicut/third_party/shotcut`。

| 项 | 结论 |
|---|---|
| 技术栈 | Qt 6.4+（官方用 6.10）、MLT++ ≥ 7.36、FFmpeg、FFTW、Frei0r、SDL2；CMake + Ninja |
| 数据流 | UI → `Actions["key"]` → `src/commands/` 里的 `QUndoCommand` → 修改 MLT → Qt 信号 → Model → QML 重绘 |
| 时间线 API | `TimelineDock` 的 public slots 已覆盖 `append/insert/overwrite/split/trimClipIn/trimClipOut/moveClip/remove/lift/fadeIn/fadeOut/addVideoTrack/addAudioTrack/...`，`insert/overwrite` 可以直接接收 MLT XML 字符串 |
| 撤销/重做 | `MainWindow::undoStack()`，所有命令都会进撤销栈 |
| 状态查询 | `MLT.XML()` 导出整个工程；`MainWindow::timelineClipUuid()` 给片段一个稳定 ID |
| 截帧 | `MLT.image(producer, frame, w, h)` 返回 QImage |
| 现有 IPC | 只有 `QLocalServer`（单实例打开文件、Glaxnimate 联动），**没有**通用控制接口 |
| 网络依赖 | `Qt6::WebSockets` 已经链接进来，加 `QWebSocketServer` 不会引入新依赖 |
| 已有 AI | 语音转字幕（whisper.cpp，Windows 上只跑 CPU）；文本转语音（Kokoro，`KokorodokiJob`，依赖 Docker） |
| 素材 | Elements 面板，约 22MB 免版税素材 |
| 测试 | 没有 C++ 单测 |

## 2. 总体架构

```
┌──────────────────── Shotcut (fork, 分支 aicut) ────────────────────┐
│  原有 UI / TimelineDock / FilterController / MLT Controller        │
│                         ▲                                         │
│  新增 src/remote/  RemoteServer (QWebSocketServer, 127.0.0.1)      │
│                    RemoteApi    (JSON-RPC 2.0 → 主线程调用现有 slots) │
└─────────────────────────▲─────────────────────────────────────────┘
                          │ ws://127.0.0.1:<port>  + token
┌─────────────────────────┴─────────────────────────────────────────┐
│  sidecar: aicut-agent (Python, uv 管理)                             │
│   ├─ shotcut_client   JSON-RPC 客户端                               │
│   ├─ mcp_server       MCP stdio 服务（给 Kiro / Claude 等用）         │
│   ├─ ai/              OpenAI 兼容：chat / vision / asr / tts / image │
│   └─ pipelines/       自动字幕、去静音、按文稿粗剪、卡点…              │
└───────────────────────────────────────────────────────────────────┘
```

设计原则：
1. **fork 改动最小**：C++ 侧只新增 `src/remote/` 目录，加一个 CMake 开关 `AICUT_REMOTE`，在 `MainWindow` 里加一行初始化。这样合并上游更新时冲突最少。
2. **复用命令层**：遥控接口只调用现有的 slots 和命令，不直接改 MLT，保证撤销/重做和界面刷新都正常。
3. **线程安全**：WebSocket 回调统一通过 `QMetaObject::invokeMethod(..., Qt::QueuedConnection)` 交给主线程执行。
4. **AI 逻辑放在 sidecar 里**：换模型、加流程都不需要重新编译 C++。

## 3. 遥控接口 v1（JSON-RPC 2.0）

时间参数可以传帧号（int）、秒（float）或 `"HH:MM:SS.mmm"`，返回值同时给出帧号和秒。片段同时支持 `uuid` 和 `(track, index)` 两种定位方式。

| 方法 | 映射到 Shotcut | 说明 |
|---|---|---|
| `project.info` | `MLT.profile()`、`MAIN` | 分辨率、帧率、时长、文件名、是否有未保存修改 |
| `project.open/save/new` | `MainWindow::open/saveXML/newProject` | |
| `project.xml` | `MLT.XML()` | 完整工程（调试用） |
| `timeline.state` | `MultitrackModel` | 轨道、片段（uuid、起点、入点/出点、素材路径、滤镜） |
| `timeline.add_track` | `addVideoTrack/addAudioTrack` | |
| `timeline.insert` / `append` / `overwrite` | `insert/append/overwrite(xml)` | 由 sidecar 生成 producer XML |
| `timeline.split` | `split` | |
| `timeline.trim` | `trimClipIn/trimClipOut` | 支持 ripple |
| `timeline.move` | `moveClip` | |
| `timeline.remove` | `remove`（ripple）/ `lift` | 破坏性操作，sidecar 侧做确认 |
| `timeline.fade` | `fadeIn/fadeOut` | |
| `filter.catalog` | `FilterController` 元数据 | 可用滤镜和参数 |
| `filter.add/set/remove` | `FilterController` + `filtercommands` | 包括文字（`Text: Rich`）等 |
| `subtitles.import/list` | `SubtitlesDock` / `subtitlecommands` | 导入 SRT |
| `player.seek/play/pause/position` | `MLT` / `Player` | |
| `preview.snapshot` | `MLT.image` | 返回 PNG 路径，给智能体"看画面" |
| `export.start/status` | `EncodeDock` / Jobs | |
| `edit.undo/redo/history` | `undoStack()` | |
| 事件推送 `event.*` | Qt 信号 | 选择变化、位置变化、任务完成 |

安全：只监听 `127.0.0.1`，启动时生成随机 token 写到 `%APPDATA%\Meltytech\Shotcut\aicut-remote.json`，客户端连接时必须带上；默认关闭，在设置里开启。

## 4. Sidecar MCP 工具（面向智能体）

- 基础：直接透传第 3 节的方法，用更友好的参数（文件路径、秒）
- `auto_subtitle(track?, language?)`：ffmpeg 抽音频 → `/v1/audio/transcriptions` → SRT → `subtitles.import`
- `remove_silence(clip, threshold)`：本地静音检测 → 批量 split + remove
- `rough_cut_by_script(script)`：根据转写稿和 LLM 决策保留哪些段落
- `voiceover(text, voice)`：`/v1/audio/speech` → 插入音频轨
- `describe_timeline(samples)`：抽帧 → vision 模型 → 场景描述
- `beat_sync(music, clips)`：节拍检测 → 自动卡点（后续）

模型配置是一个 `config.toml`：每种能力单独配 `base_url / api_key / model`，可以分别指向不同服务商。

## 4.1 录音 / 录屏（recorder）

- 录制不在 Qt 界面、也不在 sidecar 里，而是 `python -m aicut_agent.record_worker <会话文件夹>`，一个独立的分离进程。AICut 或 sidecar 退出 / 崩溃都不会丢录音。
- 控制：`config.json`（开始参数）→ worker；`status.json`（状态、音量、警告、输出）← worker；`cmd-*.txt`（pause / resume / stop）→ worker。`%LOCALAPPDATA%\aicut\recordings\active.json` 指向当前会话。`status()` 以 `status.json` 的新鲜度和 worker 自报的 pid 判断是否还活着。
- 音频：PyAudioWPatch，WASAPI 回环（电脑声音）+ 麦克风，各写一份原始 WAV；设备变化时开新的一段。回环静音时不出数据，写入时按墙钟补静音；每 5 秒修正 WAV 头。
- 视频：ffmpeg gdigrab 录整块显示器到 MKV；先用一小段测试编码选 NVENC（preset fast）或 x264。
- 收尾：按会话时间线把各段放到偏移位置（`adelay`），补齐到总长，用 `aselect` 剪掉暂停的段，混成 m4a / mp4，另出两路 16 kHz 单声道 WAV 供转写，写 `meta.json`，删 `raw/`。
- 界面：`RecordBar` 每 0.5 秒轮询 `/record/status`，用 `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` 排除在录屏之外。`status.json` 是原子替换写入，Windows 上读者占着文件时 `os.replace` 会被拒绝，所以写入端有重试。

## 4.2 转写与总结（meeting）

- 麦克风 = “我”，电脑声音 = “对方”，两路分别用 faster-whisper（语言 zh，提示词里写明夹杂英文）；没有说话人分离。
- 后处理：去掉 Whisper 复述的提示语（无声时常见）、`dedupe_echo` 去掉麦克风里和对方重复的句子、同一说话人相邻句合并。
- 总结：5 个模板；转写超过一段（约 7000 字）时先逐段整理要点（map），再按模板汇总（reduce）。输出 `转写.txt/.srt/.json` 和 `<模板>.md`。

## 4.3 Muse 视频生成（muse）

- 代码放在 `sidecar/src/aicut_agent/muse/`（从 muse-video-orchestrator skill 移植），不通过子进程调用 skill 脚本。无头浏览器登录 muse.ai，登录目录 `~/.muse_ai_profile` 和 Kiro skill 共用，用文件锁避免两边同时操作。
- 任务：`muse_status`（登录状态）、`muse_generate_clip`（单个 10 秒片段）、`muse_story_plan`（把故事拆成 10 秒分镜提示词）、`muse_story_make`（逐段生成、断点续传下载、FFmpeg 拼接、烧录字幕）。短视频的 `visual=muse` 用 Muse 生成画面。
- 每次生成都先做一次 dry run，列出要生成的片段和消耗，用户确认后才真正提交（Muse 消耗 token）。
- 音色统一（voice_unify）是生成前的一个选项，默认不勾选。

## 4.4 PPT 转解说视频（pptvideo + HyperFrames）

- 流程：读 PPT → LLM 写逐页解说（可只出稿 `script_only`，改完再用 `script_text` 生成）→ TTS → 合成视频 → 混 BGM（解说时压低）→ 烧录字幕。
- PPT 通过 PowerPoint COM 操作，由 `pptvideo_worker.ps1`（UTF-8 BOM）执行。两种引擎：`powerpoint`（默认，保留原生动画，用 CreateVideo 导出）和 `aicut`（导出逐元素累积状态 PNG，在时间线上按解说时刻出现，镜头跟随用 affineSizePosition 关键帧）。
- HyperFrames 动态图形：默认最多 6 页，封面 / 章节 / 结尾页默认使用。哪些页做动态图形由 AI 看图判断，不再按字数过滤；解说稿里的 `[动效：X]` 标记优先。
  - `hf_mode="ai"`（默认）：LLM 参照 `hf_example.html` 自由写整页 HTML，经 `hyperframes lint / validate / inspect` 检查，最多修 2 轮。
  - 失败时回退：固定模板 `hf_template.html` → PowerPoint 原页面。
  - 渲染用 `node npx-cli.js` 直接调用，避免 `cmd /c` 遇到带空格的路径出错。
- BGM：选“曲库”时可以指定曲库目录（`bgm_library`）。

## 4.5 剧集解说：无台词画面 + 按情节密度分配

- 无台词画面（`commentary/visuals.py`，`visual_gaps`）：找出 8 秒以上没有台词的段落（最多 60 段），抽帧给视觉模型描述，作为 `[画面 Vxxx]` 行插入转写，写解说时可以当锚点引用。避免动作戏、蒙太奇等没台词的情节被漏掉。
- 动作密集爆发区检测（`find_action_bursts`）：通过硬切点密度扫描短镜头簇（0.8~3.8s），把夹在台词中间的打斗、撞车、特技、枪战等短瞬动作戏自动加入视觉抽帧队列，突破原有的 8 秒静音限制。
- 状态剧变与死因反查（`verify_state_mutations`）：当解说词包含“中弹、撞飞、刺杀、倒地不起”等不可逆死伤动作且原素材未明确证实时，靶向提取倒地时刻前后的动作镜头由视觉模型核验，纠正大模型凭刻板印象脑补死因。
- 剧情因果断层反思与视觉回溯（`critic_plot_gaps` + `recall_visual_clue`）：对齐后由大模型通读解说，检查道具凭空出现、突兀知晓秘密、动作断层等信息真空；若发现断层，在对应时间窗口内筛选短特写镜头（1~5 秒），由视觉模型核验线索，命中则插入新 Unit 补全前置剧情。
- 全篇指称链与语流润色（`polish_narration_flow`）：配音前建立中文指代链，同一角色在段落内自然承前省略或改用代词“他/她”，清除机械人名重复，并在换场景或多角色时适时恢复全名；去除“随后/接着”等流水账衔接词。
- 按情节密度分配解说句数：每幕句数 75% 按事件数（乘重要度权重）、25% 按时长分配，每幕至少 8%。替代原来固定的 20/30/30/20 比例。
- 拼接时片段超出素材结尾：保留转场，把出点往前收（`_place_v1`）。

## 4.5.1 调研视频（resvideo）

- 目标：观点 + 调研方向 → 有真实 YouTube 素材画面的中等长度解说视频；素材画面要对得上解说，不能有原视频博主露脸、字幕、新闻条、水印、幻灯片。
- 核心是“先看画面再用”：`footage.py` 对每个候选视频下载 360p 预览（整段，超过 30 分钟跳过），ffmpeg 场景切分成镜头（短于 1.2 秒合并、长镜头按 8 秒切开，去掉开头 2 秒和结尾 8 秒），每 12 个镜头一张编号接触表（编号在画面外的深色条上），视觉模型返回每个镜头的问题标签、底部字幕上沿、角标位置和大小、描述、适合哪些段落。结果按视频 id 缓存。
- 判定（`crop_box`）：host / subtitles / ticker / watermark / slide / pip / screen / title / blurry 任一即弃用；`subtitles_bottom` 且上沿 ≥ 0.68 时保留上方区域；`crop_corner` 时一个角的小台标按估计大小 + 余量从对角放大裁掉；保留面积 < 45% 弃用。裁剪取框内最大 16:9 区域，再缩放到 1920×1080。
- 配画面：一次文本调用把干净镜头库（描述、时长、适合段落）分给各段（每段 1~3 个镜头、每镜头只用一次、给匹配度）；匹配度 < 5 或没配上的段落换搜索词再搜一轮；镜头不够长时最多 1.3 倍慢放，仍不够用 Pexels / Pixabay（循环补满）；下载用 `--download-sections` + `--force-keyframes-at-cuts`；成片片段每段抽 3 帧复查，不通过换下一个镜头或素材库。
- 时间线复用一键小视频的做法（配音按句电平、字幕烧录、曲库或在线配乐压在人声下），每段画面覆盖到下一段解说开始，片段略短时循环补满，避免黑场。

## 4.6 创建 PPT（pptmaker）

- 依据三个 skill：ppt-master 4.x 的 Quick profile（不写 design_spec / spec_lock，一次规划，逐页手写 SVG，一次最终质检，`svg_to_pptx --quick-generate --with-notes`）、ibm-ppt-style-skill（Carbon 配色、字体、页眉页脚、按内容形态选组件、`add_master_logo.py`）、humanizer-zh（讲稿改写指南原文给模型）。脚本都从 skill 目录直接调用（AI 设置 > 创建 PPT 可改路径），用装了 python-pptx 的 Python 跑；开始前先跑 `attribution_guard.py`。
- 布局库：4.x 把结构类模板换成了组合语法，较弱的模型拼不稳，所以把旧版 44 个结构模板收进 `pptmaker/gallery/`，加 5 个手写的 IBM 页（封面、章节、结尾、图标卡、左右对比）。`scripts/build_ppt_gallery.py` 换色、换字体，并做 4.x 质检要求的机械修正（`svgfix.py`：阴影从 `<g>` 挪到形状上、marker 颜色跟线一致、线条渐变改纯色、给根级 `<g>` 补 `data-pptx-bounds`、补页面角色），49 页全部通过质检。选项 `layout_source=free` 时不给参考布局，按 4.x 原来的做法自由组合。
- 流程（`pptmaker/pipeline.py`）：读输入（附件用 `source_to_md.py`）→ 可选 Tavily 调研 → 规划 JSON（结论式标题、核心信息、布局、密度、图标、讲稿思路、待核实事实；可转成可编辑大纲文本再读回）→ `project_manager init --quick-generate` + `icon_sync` → 写页面：第 1 页和第一张内容页按顺序写（定风格，后面的页拿它们当一致性参考），其余并行（默认 3 路）→ 质检循环：ppt-master checker 的错误 + logo 安全区（x≥1100、y≤64，深色背景）+ 一页 3 处以上小于 12px 的文字，交给模型修，最多 2 轮（精细模式 3 轮）→ 看图检查：Chromium 截图（图标内联）给视觉模型，有问题带截图修 → 客户可见文字检查（规则 + 模型，按原文替换）→ 最终质检必须通过才导出 → 讲稿（按最终页面文字写，再 humanizer 改写）→ `total_md_split` → 导出 → `add_master_logo`（退出码 3 时修对应页再导出一次）→ `作者核对清单.md`。
- 界面：对话框收集选项（记住上次的值），“先确认大纲”时先跑 `plan_only` 再弹编辑框；任务用独立轮询在后台跑（不占用 AI 任务的单任务锁），进度在状态栏，完成后弹非模态通知（打开 PPT / 文件夹 / 核对清单 / 转成解说视频）。

## 5. 编译方案（Windows）

官方脚本 `scripts/build-shotcut-msys2.sh` 会从源码编译 MLT、FFmpeg 等全部依赖，占用空间和耗时都太大。改用 **MSYS2 UCRT64 现成的包**：

- `mingw-w64-ucrt-x86_64-mlt` 7.42.0（满足 ≥ 7.36），以及 qt6-*、fftw、SDL2、frei0r、ffmpeg、toolchain、cmake、ninja
- 只编译 Shotcut 本体，用 Release 或 RelWithDebInfo（Debug 体积大）
- 已知差异：MSYS2 的 MLT 不带 movit（GPU 特效），Shotcut 现在默认就是 CPU 模式，影响不大
- **磁盘估算**：MSYS2 加依赖约 5–7GB，编译输出约 1–2GB（估算值，未实测）。目前 C 盘只剩约 11.8GB，比较紧张

## 6. 里程碑

| 阶段 | 内容 | 验收 |
|---|---|---|
| M0 | 装 MSYS2，编译原版 Shotcut 并跑起来 | 编出来的 shotcut.exe 能打开、剪辑、导出 |
| M1 | `src/remote/` 遥控接口和核心方法；Python 测试脚本 | 脚本能导入素材、分割、截帧、撤销，界面实时同步 |
| M2 | sidecar MCP Server，接到 Kiro | 在 Kiro 里用对话完成一次完整剪辑 |
| M3 | AI 字幕（API 版）+ 字幕样式预设 | 一句话生成带样式的字幕 |
| M4 | 配音、画面理解、去静音、按文稿粗剪 | |
| M5 | 内置对话面板（QML Dock）、素材面板、模板系统 | |

## 6.1 进度（2026-10-24）

- M0 完成：MSYS2 UCRT64（Qt 6.12、MLT 7.42）编译 Shotcut，`scripts/build-shotcut.ps1` / `scripts/run-shotcut.ps1`
  - fork 改动 1：`mltcontroller.cpp` 支持 `MLT_REPOSITORY` 环境变量（Windows 版 MLT 只按 exe 位置找插件）
- M1 完成：`src/remote/`（RemoteServer + RemoteApi，25 个方法），`main.cpp` 一处初始化
  - `ws://127.0.0.1:47821/?token=…`，连接信息在 `%LOCALAPPDATA%\Meltytech\Shotcut\aicut-remote.json`
  - 拒绝错误 token 和带浏览器 Origin 的连接；`AICUT_REMOTE=0` 关闭
  - 每次编辑都走 Shotcut 的 QUndoCommand，界面实时刷新，可撤销；`edit.batch` 把多步合成一个撤销步骤，出错整体回滚
  - 时间参数：帧数、`"2.5s"`、`"00:01:02.5"` 或 `*_sec`；`out` 为开区间
- M2 完成：`sidecar/` MCP Server（22 个工具，`aicut-mcp.exe`），`snapshot` 直接返回图片给模型
- 测试：`sidecar/tests/smoke_remote.py`（23 项）、`sidecar/tests/smoke_mcp.py`，均通过

- M3 完成（AI 集成）：
  - Shotcut 菜单栏新增“AI”：AI 字幕、AI 配音、快速导出 MP4、AI 设置（按配置结构自动生成的设置对话框）、测试连接、打开配置文件、重启 AI 服务
  - Shotcut 启动时自动拉起 sidecar `aicut-service`（127.0.0.1 随机端口 + 随机 token，拒绝浏览器 Origin；Shotcut 退出后 sidecar 自动退出）
  - 配置文件 `%APPDATA%\aicut\config.toml`（带中文注释，可手改）；密钥留空时读环境变量 `AICUT_LLM_API_KEY` / `AZURE_SPEECH_KEY` / `AZURE_SPEECH_REGION`
  - 语音识别：本地 faster-whisper 子进程（用用户自己的 Python + CUDA，默认 medium / int8_float16）或 OpenAI 兼容 `/audio/transcriptions`（超过 10 分钟自动分段上传）
  - 配音：Azure 语音 REST（SSML、语速、情感风格、支持中国区自定义地址）、OpenAI 兼容 `/audio/speech`、Edge 在线语音（免费、非官方）；逐句合成，自动放到空闲音频轨，同步生成配音字幕
  - 遥控接口新增 `subtitles.list/import/burn_in/remove_track`、`export.start/status/cancel`（走 Shotcut 的 Jobs 面板）
  - MCP 新增工具：auto_subtitle、voiceover、export_video、import_subtitles、list_subtitles、task_status、cancel_task、ai_status（共 30 个）
  - fork 改动：`meltjob.cpp` 支持 `AICUT_MELT`（原版导出和语音转字幕需要 melt.exe 在 Shotcut 旁边）；遥控接口和 AI 服务改为在初始 open() 之前启动；编译脚本安装中文翻译
- 测试：`smoke_remote.py` 23/23、`smoke_mcp.py` 通过、`test_units.py` 8 项、`smoke_ai.py` 9/9（本地 GPU Whisper 识别 17 秒中文旁白约 4 秒 + 模型加载 13 秒；Edge 配音；导出 MP4）

- M3.1：Azure TTS 修复（门户“终结点”不是 TTS 地址，改用 `<区域>.tts.speech.microsoft.com`）；音色/风格下拉框（`/voices`，Azure 287 个、Edge 41 个，按方言·性别分组，可筛选）
- M5（提前做）：AI 助手面板 `src/remote/aichatdock.*` + `sidecar/agent.py`
  - 大模型（OpenAI 兼容 + tool calling）调用与 MCP 相同的工具；每轮最多 30 步；snapshot 的截帧作为图片回传给模型（只保留最近 2 张）
  - 破坏性操作（删除片段、丢弃工程、打开工程、含删除的批量）需要用户在弹窗里确认
  - 服务接口：`/chat/sessions`、`/chat/{sid}/messages|events|confirm|cancel`，面板 400ms 轮询事件
  - 测试：`smoke_chat.py`（gemini-3.7-flash：加素材+标题+截帧；拒绝删除后片段保留）；面板内实测“放素材+加标题+截帧”成功
- 代码已提交：aicut 仓库（main）+ Shotcut fork（aicut 分支），`patches/shotcut-aicut.patch` 为 fork 补丁备份

- 一键解说（`sidecar/aicut_agent/commentary/`，AI 菜单“一键生成解说”对话框）：转写 → 场景 → 大纲/四幕 →
  Scene-First 写稿 → 台词对齐 → 原声复核 → 配音 → 看图审查 → 时间线（`timeline.place_clips` 批量放片）
  - 质量检查（对照两个 SOP 补上的）：原片自带字幕检测并遮挡（`hardsub.py`，速度约 8 秒）；三帧看图审查 +
    说话人核对，最多 3 轮；落后画面 3 秒以上的句子重新对齐；镜头切点检测防闪帧（ffmpeg scene，15 分钟片约 26 秒，
    有缓存）；原声片段 Whisper 复听 + 句子补全（`checks.py`）
  - 遥控接口新增 `timeline.add_filter / remove_filter`（轨道或片段滤镜，不进撤销）
  - 原声复核用一次 Whisper 批量识别（几段拼成一个文件，`vad_filter=False`：Silero VAD 会把拼接文件整段判成无人声）；
    Whisper 把“﹔”等标点当成单独的、时长被拉长的词，合并到前一个词上，分段结尾也算句末
  - `dialogue.py`、`mix.py`、`episode.py`、`checks.narration_asr`：对白规则写进代码并自动改写；
    配音 Whisper 回听（一次批量识别，大模型判断是真读错还是识别误差）；配乐整平 + 2 秒窗口实测人声/配乐差定增益、
    10 秒滚动中位数判越界；前情承接（只转写上一集最后 8 分钟并缓存）和排除区间；审查标记
    （遥控接口新增 `markers.list / add / remove`，可撤销）
  - 已知：Whisper 识别 TTS 短句常输出繁体，回听初筛会多报，靠大模型判断过滤；混音没有渲染成片测峰值
- P0 特效与转场（详见 `docs/plan.md`）：`filter.catalog/list/add/set/remove` 用自己的 QUndoCommand
  （按 producer 的 shotcut:uuid 查找目标，增删走 `AttachedFiltersModel::doAddService/doRemoveService`，滤镜面板同步；
  改参数后调 `FilterController::onUndoOrRedo` 刷新界面）；新加的滤镜不设 `kNewFilterProperty`，否则面板打开时会用
  默认值覆盖；`timeline.add_transition` 用 `Timeline::AddTransitionCommand`，擦除类型改 luma 转场的 `resource`
  （`%lumaNN.pgm`）。预设在 `sidecar/aicut_agent/effects.py`（frei0r.rgbsplit0r 的 0.5 表示不偏移）。
  Windows 版 MLT 不认 `FREI0R_PATH`，只找 `<MLT_APPDIR>\lib\frei0r-1`，`build-shotcut.ps1` 建目录链接
- P1 新的一键功能（详见 `docs/plan.md`）：
  - 数值分析放在 `ai/audio_worker.py`，用本地 Whisper 的 Python（`asr.local_python`）跑，只依赖 numpy
    （librosa 的 numba 不支持 NumPy 2.4）。`beats`：频谱通量起音 → 自相关估速度（偏向 120 BPM）→
    Ellis 动态规划跟拍 → 对齐到起音峰；时间 = `(帧*hop + 0.8*n_fft)/sr`，用点击音轨校准。`match`：两集每 0.5 秒
    的色度 + 频带能量，沿对角线找相似段（静音帧屏蔽），`commentary/intro.py` 分类成片头曲 / 前情提要
  - 图片：ffmpeg 不处理 EXIF 方向，`photos.read_exif` 自己解析 JPEG/TIFF 头再加 transpose；照片先用 ffmpeg 按画面
    尺寸预渲染（模糊背景 / 裁满 / 留黑边），运动预设就不会露边。切换时间来自 `beats.plan_cuts`（在节拍上做动态
    规划，偏好强拍），转场居中在切点上
  - `project.new {profile: {width, height, fps}}`：写一个临时 MLT profile 文件再 `MAIN.setProfile`，不改用户设置
  - `subtitles.set_item` 用 `Subtitles::SetTextCommand/SetEndCommand`；`subtitles.replace_range` 是
    `RemoveSubtitlesCommand` + `OverwriteSubtitlesCommand` 的宏（后者在删除执行后才构造，撤销时只恢复剩下的）
  - `SubtitlesModel` 改完字幕 500 ms 后才把 SRT 写进 `subtitle_feed` 滤镜的 `text`；紧接着保存会丢字幕。
    加了 `flushPendingCommit()`，`RemoteApi::call` 在每个方法前后调用
  - `project.open` 在有未保存修改时报错（`force` 丢弃），不再弹 `continueModified` 的模态框
  - 在线素材 `stock.py`：每个来源一个适配器，结果统一成 `{id: <来源>-<类型>-<原 id>, title, author, license, thumb,
    preview, duration, width, height, files[]}`，id 足够重新取回（本地索引 `work\stock\index.json`，没有就按 id 调接口）。
    缩略图拼图用 ffmpeg `xstack` + `drawtext`（`textfile` 放在临时目录、以它为 cwd，避开 Windows 路径里的冒号转义；
    字体路径写成 `C\:/Windows/Fonts/msyh.ttc`）。Freesound 原文件要 OAuth2，下载的是 HQ MP3 预览。
    素材面板 `src/remote/stockdock.*` 只做界面：搜索、预览、下载都走 AI 服务（`/stock/search` 带本地缩略图路径和
    标签，`/stock/preview`，`/stock/download {to_timeline, at}` 由服务再调遥控接口 `timeline.insert`，和 AI 工具同一条路径）；
    列表重写 `mimeData`，已下载的条目拖出去是文件 URL，时间线和播放列表都认。同一文件的并发下载用按路径的 asyncio 锁合并。
    `prepareTimelineFor` 原来在设置为“自动”时总是先用 `MAIN.open` 打开第一个文件让视频模式跟随它，
    这会覆盖 `project.new {profile}` 设的模式；现在记下那次设的尺寸和帧率，还一致时就不跟随
- P2 / P3（详见 `docs/plan.md`）：
  - `timeline.remove_ranges`：`MultitrackModel::removeTimeRange` 在每条未锁定的轨道上调用原有的 `removeRegion`
    （会处理空白和跨片段，和“所有轨道波纹删除”同一套逻辑），从后往前剪；包在 `RemoveRangesCommand` 里，
    `UndoHelper::RestoreTracks` 整轨快照撤销，标记点一起平移 / 删除。剪、撤销、重做都用 `ConsumerPause`
    （之后紧接导出时出现过堆损坏崩溃）
  - `roughcut.py`：停顿来自 ffmpeg `silencedetect`；重说 / 按文稿基于 Whisper 段落 + 逐字时间（段落起止收紧到首尾字），
    相似度用 `difflib`，归一化去掉所有 `\W`（Whisper 会输出 `﹔` 这类全角标点）；按文稿是“每段归到覆盖最多的文稿句，
    同一句取最后一串段落”，再去一遍“说了一半”
  - `templates.py`：模板是 JSON；“从片段保存”用 `filter.list` 的属性，去掉 in/out、`mlt_service`、`shotcut:filter` 等
    片段相关的键，再用 `filter.add` 原样加回
  - AI 助手流式：`stream=true` 的 SSE 由 `StreamAccumulator` 拼回完整消息（文字增量追加，tool_calls 按 index 合并
    参数字符串），增量作为 `delta` 事件给面板；面板先显示纯文本，`assistant` 事件到了再换成渲染后的 Markdown。
    执行中发来的消息进 `_pending`，在下一次调用大模型前作为用户消息插入
  - 便携版：objdump 递归解析导入表，从 `ucrt64\bin` 复制；AI 服务找不到 `.venv` 时用 `sidecar\python\python.exe -m`
    （uv 的 console-script 启动器里写死了绝对路径，搬家会坏）
  - 成片质检：ffmpeg 一遍 `ebur128=peak=true:framelog=verbose`、`silencedetect`、`blackdetect`、`freezedetect`；
    调响度在有声轨道上加 `volume` 滤镜，增量 = `min(目标 − I, −1 − TP)`
- 用户建议一轮（详见 `docs/plan.md`）：
  - 界面缩放用 `QT_SCALE_FACTOR`（QML 时间线也跟着变），必须在 `QApplication` 创建前设；环境变量
    `AICUT_SCALE_FROM_SETTINGS` 标记“来自设置”，重启时重新读设置而不是继承旧值
  - 对话历史：`ChatSession` 每轮结束（`_turn` 的 finally）写 JSON；消息里的图片换成“[截帧已省略]”，
    回放事件只保留 user / assistant / tool_result（截 300 字）/ error
  - 一键小视频：素材用 `affineSizePosition` 的 cover 矩形铺满；字幕模板只取颜色字体，位置固定（竖屏 `8%/64%:84%x11%`）；
    非横屏不加暗角（圆形暗角在竖屏上是一圈黑环）
- YouTube 中文配音（`ytdub.py`）：下载 → Whisper 词级时间 → 句子锚点（`merge_short` 合并短于 2.2 秒的碎句）→ 字数预算 `budget = int((gap-0.2)*cps)`（cps 按实测 4.2，地板 10 字，短槽 5 字）→ LLM 批量改写（前后文衔接、译名表、超预算精简）→ Azure / Edge 合成并 `trim_silence` → `assemble`：`start = max(anchor, 上一句结束+0.18)`，念不完的句子精简重配 → `gate` 压制前检查 → ffmpeg 滤镜图（`apad` 补齐 + `amix` 后乘 N，兼容没有 `normalize` 的旧 ffmpeg）→ 质检。工程模式先按原片分辨率 / 帧率建工程再插入素材：YouTube 视频多是可变帧率，“自动”视频模式会让 `MAIN.open` 弹模态的转换对话框。YouTube 登录用 AICut 专用 Chrome 配置导出 cookie（`youtube_cookie_file`），不直接读运行中的 Chrome
- 一键发布（`publish.py`）：Playwright 驱动系统 Chrome，每个平台一个持久化配置目录（登录就是 cookie，由 Chrome 自己加密）；`open_browser` 在浏览器已开着时报明确的错；填表失败时窗口留着等用户手动完成；`DEFAULT_DECLARATION` 是自主声明默认值
- 模态对话框与遥控接口：`RemoteServer::processQueue` 在有模态框 / 弹出菜单时压住请求（避免在对话框的嵌套事件循环里重入）；对话框设置属性 `aicutRemoteOk` 可以放行（图片特效的预览需要）；其余对话框需要的数据要在打开前取好（如发布对话框的字幕文本由对话框读出再传给服务）
- 稳定性修复：
  - 批量放片后 Shotcut 崩溃（avcodec / libwinpthread 访问冲突、FFmpeg `Assertion fctx->async_lock failed`）。
    用带符号的 MLT（`scripts/build-mlt-debug.ps1` + `debug-shotcut.ps1 -MltDebug`）定位：每个 avformat producer
    创建时都会放进全局 LRU 缓存 “producer_avformat”（Shotcut 设为线程数 + 2×轨道数，约 20）。一次放几十个片段会把
    正在显示的 producer 挤出缓存；之后消费者再取它时缓存未命中，MLT 7.42 会复用旧缓存项装新数据，视频窗口/示波器
    手里的旧帧释放时减错引用，把仍在使用的解码器提前释放。处理：遥控接口的批量操作期间暂停预览，并把缓存临时调到
    上限 200，结束后恢复（`remoteapi.cpp` 的 `ConsumerPause`）。只这样还会崩（批量操作结束后音量表的取帧仍会挤出缓存），
    根因在 `mlt_cache.c`：`mlt_cache_put` 替换一个还有人持有的缓存项时，把结构体的副本放进 garbage，原结构体却被
    覆盖成新数据，持有者释放时减的是新数据的引用。补丁 `patches/mlt-7.42-cache-item.patch` 把原结构体移进 garbage、
    给新数据用新的缓存项。`scripts/build-mlt-debug.ps1` 编出打了补丁的 MLT 7.42.0（必须带
    `CFLAGS=-DIN_WINPTHREAD`，与 MSYS2 的 PKGBUILD 一致，否则 `nanosleep` 不导出，所有模块都加载失败），
    `build-shotcut.ps1` 把 `libmlt-7.dll` 复制到 `dist\shotcut\`（exe 目录优先，MSYS2 的模块也用它）。
    `ConsumerPause` 保留作为双保险
  - 遥控请求改为排队、一次一个、只在顶层事件循环执行；有模态对话框时等待（之前在“恢复自动保存”对话框里
    重入执行 `project.new` 会死锁）
  - 客户端连接时重读连接文件并用 `system.ping` 验证，刚启动时偶发的拒绝连接/旧 token 会自动重试

已知限制：
- AI 助手的回复不是流式输出（整段返回）；长任务（字幕、导出）期间只显示状态
- AI 菜单里的对话框已编译、菜单已出现在菜单栏，但没有用鼠标逐个点过；后台 HTTP 路径已由 `smoke_ai.py` 验证
- 大模型 API、Azure 语音、OpenAI 兼容的识别/配音接口没有密钥，未实测
- 本地 Whisper 偶有错字（如“语音”识别成“与音”），可在 AI 设置的提示词里写入专有名词，或换 large-v3-turbo
- `preview.snapshot` 会克隆整个时间线来渲染，工程很大时会慢


## 7. 目录结构

```
aicut/
├─ docs/design.md
├─ scripts/                  # build-shotcut.ps1 / run-shotcut.ps1 / 诊断脚本
├─ third_party/shotcut/      # 上游 clone，aicut 分支（新增 src/remote/）
├─ sidecar/                  # Python 包 aicut_agent：client.py、mcp_server.py、tests/
├─ samples/                  # ffmpeg 生成的测试素材
├─ build/ dist/              # 编译输出（dist/shotcut/shotcut.exe）
```
