# AICut 计划（2026-10-25）

AICut = Shotcut fork（`third_party\shotcut`，分支 `aicut`）+ Python sidecar（遥控客户端、MCP、AI 服务、对话智能体）。
自用，不对外分发。技术细节见 `design.md`，使用方法见 `user-guide.md`。

## 一、已完成

### 底座与接口
| 项 | 内容 | 验证 |
|---|---|---|
| M0 编译 | MSYS2 UCRT64（Qt 6.12、MLT 7.42）编译 Shotcut；`build-shotcut.ps1` / `run-shotcut.ps1` / `start-aicut.cmd` | 能打开、剪辑、导出 |
| M1 遥控接口 | `src/remote/`：WebSocket JSON-RPC，49 个方法（工程、时间线、批量放片、滤镜、转场、标记、字幕、截帧、导出、撤销/批量） | `smoke_remote.py` 46/46 |
| M2 MCP | `aicut-mcp.exe`，58 个工具，Kiro 已配置 | `smoke_mcp.py` |
| 稳定性 | 请求排队；批量操作暂停预览；**MLT 缓存 bug 补丁**（`patches\mlt-7.42-cache-item.patch`，随程序带 `libmlt-7.dll`）；客户端自动重连 | 多次解说全流程无崩溃 |

### AI 功能（AI 菜单）
| 项 | 内容 |
|---|---|
| AI 字幕 | 本地 GPU Whisper 或 OpenAI 兼容接口 → 新字幕轨，可烧录到画面 |
| AI 配音 | Azure / Edge / OpenAI 兼容，逐句合成 → 音频轨 + 配音字幕；音色、情感风格下拉框 |
| AI 助手 | 右侧对话面板，大模型调用剪辑工具（放素材、加文字、分割、裁剪、移动、淡入淡出、特效、转场、截帧自查、导出图片、字幕、配音、导出），删除前弹窗确认 |
| AI 设置 / 测试连接 / 快速导出 MP4 | 配置文件 `%APPDATA%\aicut\config.toml` |

### P0：AI 特效与转场（2026-10-25 完成）
- 遥控接口：`filter.catalog/list/add/set/remove`（可撤销，和“滤镜”面板同步，支持关键帧字符串）、
  `timeline.add_transition / set_transition`（和在时间线上拖动重叠一样，可撤销）；`preview.snapshot` 可存 JPG
- 特效预设库 `sidecar/aicut_agent/effects.py`：37 个预设（19 风格、14 运动、4 点缀）+ 溶解和 22 种擦除转场；
  参数在真实照片上逐个截帧调过
- MCP / AI 助手工具：`list_effects`、`list_filters`、`add_effect`、`get_effects`、`set_effect`、`remove_effect`、
  `add_transition`、`set_transition`、`export_frame`；系统提示写入单图特效和图片成片的做法
- 修复：frei0r 滤镜（故障、发光、RGB偏移、马赛克、饱和度等 30 多个）在 AICut 里一直没加载——Windows 版 MLT
  只在 `<exe 目录>\lib\frei0r-1` 找插件，`build-shotcut.ps1` 现在会建这个链接；截帧的空白区域改成黑底
- AI 助手里“我”的消息气泡改为白字
- 验证：`smoke_remote.py` 40/40；`smoke_chat_effects.py`（真实大模型）9/9：单图“复古胶片 + 推近 + 导出 JPG”、
  3 张照片成片（随机擦除转场 + 不同方向平移 + 开头闪白）

### P1：新的一键功能（2026-10-25 完成）
| 项 | 内容 | 验证 |
|---|---|---|
| 1 一键图片成片 | AI 菜单“一键图片成片…”/ 工具 `make_photo_video`：照片按 EXIF 摆正、按画面预渲染（模糊背景 / 裁满 / 留黑边）、大模型看图排序和写标题/字幕/旁白、运动 + 转场 + 调色、自动配乐并卡点；新建横屏或竖屏工程（`project.new` 的 `profile`，不改设置里的视频模式） | 8 张横屏纯配乐：24 秒、100 BPM 卡点、成片 −13.3 LUFS / −1.5 dBTP；竖屏 + 旁白 + AI 排序跑通；逐帧截图看过 |
| 2 单图特效 | AI 菜单“图片特效…”/ 工具 `make_photo_effect`：选预设（带缩略图）→ 预览、原尺寸图片、GIF（540 px、12 fps）或 MP4 | 预览、1706×1278 图片（EXIF 旋转正确）、GIF 都跑通 |
| 3 配乐卡点 | `beats.py` + `ai/audio_worker.py`（numpy，在本地 Whisper 的 Python 里跑）：起音包络 → 速度 → 动态规划跟拍；图片成片按强拍切换；工具 `analyze_music`、`add_beat_markers` | 点击音轨校准；真实配乐 79–100 BPM |
| 4 自动检测片头曲 / 前情提要 | `commentary/intro.py`：和上一集比色度 + 频带能量，找重复段；解说给了上一集时自动并入排除区间（`auto_exclude`），结果缓存在 `repeats.json`；工具 `detect_intro` | 合成剧集：片头 12–37 秒、前情 0–12 秒检出；样例剧集没有误报 |
| 5 解说剩余问题 | 对不上的句子先在附近（±2.5/5/8 秒）找画面让大模型挑，最多 12 句；AI 菜单“重配改过的解说句”/ 工具 `revoice_commentary`：在“字幕”面板改字或直接给新句子 → 重新合成、太长就加快语速（最多 +40%）、替换音频和字幕，一步撤销 | ep02（上一集 ep01）全流程：换了附近画面 1 句、最终对不上 0 句；重配 e2e（`smoke_revoice.py`）通过，含撤销 |
| 6 成片质检 | AI 菜单“成片质检…”/ 工具 `check_video`：ffmpeg 一遍测响度、真峰值、黑帧、静音、定格，问题标在时间线上（“AI质检”）；可自动加增益调到目标响度 | 测出 −16.1 LUFS / −0.4 dBTP，自动调整加了增益滤镜 |

顺带修的问题：
- **字幕没存进工程**：Shotcut 改字幕后 0.5 秒才写进 MLT，解说流程紧接着保存，`.mlt` 里只剩空字幕轨
  （再打开工程字幕就没了）。遥控接口每次调用前后都会把待写的字幕写进去。此前生成的解说工程需要重新导入
  `commentary.srt`
- 遥控 `project.open` 在有未保存修改时会弹“是否保存”对话框卡住；现在和 `project.new` 一样直接报错，
  传 `force` 才丢弃
- 新接口 `subtitles.set_item`、`subtitles.replace_range`（一句解说常分成几条字幕，重配时整段替换）

### 在线素材（第 1 步：后台 + AI 助手，2026-10-25）
- 来源：Pexels、Pixabay（视频、图片），Freesound（配乐、音效）。key 在 AI 设置 > 在线素材；
  `python -m aicut_agent.import_keys` 从 OpenMontage 的 `.env` 拷 Pexels / Pixabay key（只填空着的项，不打印值）
- `sidecar/aicut_agent/stock.py`：统一的结果格式、多来源轮流排、横竖屏 / 时长过滤、可去掉不可商用（CC BY-NC）的；
  搜索结果缓存一天；带编号的缩略图拼图（音频用波形）；下载到 `%LOCALAPPDATA%\aicut\stock\<video|image|music|sfx>\`，
  每个文件旁边一份 `.json`（作者、来源页、授权、署名行）；下载的配乐自动并入自动选曲
- MCP / AI 助手工具：`search_stock`（缩略图显示在对话里）、`preview_stock`（在“源”播放器打开低清预览）、
  `add_stock`（下载高清并放上时间线）、`list_stock_library`；AI 服务 `GET /stock/search`、`POST /stock/download`
  给以后的素材面板用
- 顺带修的问题：`project.new` 指定了视频模式后，第一个放上时间线的视频会把它改成视频自己的尺寸（设置里是“自动”时）；
  `project.open` 打开普通媒体文件（进“源”播放器）不再被“未保存修改”拦住
- 验证：`smoke_stock.py`（4 类各搜一次、拼图、下载、复用）通过；`smoke_stock_mcp.py` 通过；`smoke_chat_stock.py`
  （真实大模型：先给缩略图让用户挑 → “用第 2 个”放对了 → 要能商用的钢琴配乐 → 放到音频轨并按视频长度裁好、淡出）10/10；
  单元测试 164 个通过
- 没做：Pixabay 配乐（官方 API 没有音乐，网页被拦 403）

### 在线素材（第 2 步：Jamendo + 素材面板，2026-10-25）
- Jamendo 整首配乐（只用 Client ID；和 Freesound 一起轮流排），封面做缩略图
- 中文关键词由大模型翻成英文再搜（结果缓存），面板和 AI 助手都受益
- fork 新面板 `src/remote/stockdock.*`（AI > 在线素材，和 AI 助手同一处停靠）：类型 / 关键词 / 横竖屏 / 只要可商用 /
  翻页，缩略图网格；单击在“源”播放器预览（时间线空着时直接下载高清版，因为第一个打开的文件决定视频模式），
  双击或“添加到时间线”（末尾 / 播放头处）下载高清并放上去，“高清到源播放器”可设入出点后拖；已下载的打 ✓，
  可以直接拖到时间线；下方显示作者、授权和原页面链接
- 修复：单击预览和双击添加同时下载同一个文件时冲突（加了按文件的锁）
- 验证：`smoke_stock_service.py`（面板用的接口）9/9；用 UI 自动化在真实界面上点过视频流程：中文搜索 → 预览 → 双击放上时间线 → 把已下载的拖到时间线
  都成功；单元测试 167 个

### P2：编辑体验（2026-10-25 完成）
| 项 | 内容 | 验证 |
|---|---|---|
| 1 智能粗剪 | AI 菜单“智能粗剪…”/ 工具 `rough_cut`：去停顿（ffmpeg silencedetect）、去重说和说了一半（Whisper 逐字时间，同一句只留最后一遍）、按文稿（每句文稿留最后一遍，文稿外的话剪掉）、去“嗯 / 呃”；可只预览（红色标记）；可选人声轨（配乐不挡停顿）。新遥控接口 `timeline.remove_ranges`：所有轨同时剪掉时间段、后面前移、标记跟着移，一步撤销；工具 `remove_ranges` | `smoke_roughcut.py` 15/15（连跑两遍）：去停顿 33.3→14.5 秒、重说和说了一半都去掉、按文稿剪掉文稿外的一句、撤销还原 |
| 2 模板 | AI 菜单“模板…”/ 工具 `list/save/apply/delete_template`：特效组合（预设或从片段原样复制滤镜）、片头片尾（文字 + 样式 + 动画，`{title}` 占位）、字幕样式；8 个内置，用户模板存在 `%APPDATA%\aicut\templates\` | 同上脚本：套用、从片段存再套用得到同样 7 个滤镜、片头、字幕样式都通过；对话框截图确认 |
| 3 AI 助手流式 + 中途修改 | 回复边写边显示（SSE；接口不支持时自动改回一次性）；AI 执行时可以继续发消息（按钮变“补充”），它在下一步收到 | `smoke_chat_stream.py`（真实大模型）5/5：9 段增量拼起来就是完整回复；“加标题 AAA”执行中改成“BBB”，时间线上只有 BBB |
| 4 中文翻译 | “Slow Zoom In/Out”→缓慢放大 / 缓慢缩小，“Dissolve”→溶解，“Trails”→拖影，一处“向上移动”→向左上移动；`scripts\fix_zh_translations.py`（可重复运行），zh_CN 和 zh-Hans 都改 | 编出的 .qm 里有新词，没有旧词 |

### P3：便携打包（2026-10-25 完成）
- `scripts\package-portable.ps1 [-Zip]` → `package\AICut\`（约 530 MB）：shotcut + 用 objdump 递归找出的 223 个运行库、MLT 模块和数据、
  frei0r、Qt 插件和 QML、melt / ffmpeg / ffprobe、带 sidecar 的 Python；`AICut.cmd` 按自身位置设好路径
- AI 服务：没有 `.venv` 时用包里的 `sidecar\python\python.exe -m aicut_agent.service`
- 不含本地 Whisper（GPU、几个 GB）和配置（仍在 `%APPDATA%\aicut`）
- 验证：`scripts\check-portable.ps1` 用不含 MSYS2 / conda 的 PATH 启动：399 个模块里除 OneDrive 的外壳扩展外都来自包内或 Windows；
  AI 服务由包里的 Python 启动；`smoke_remote.py` 46/46；导出用的是包里的 melt。没有在另一台电脑上试过

### 用户建议：放大字体、AI 助手、一键小视频（2026-10-25 完成）
| 项 | 内容 | 验证 |
|---|---|---|
| 界面大小 | AI / 查看 > 界面大小：100–200%，存在 QSettings `aicut/uiScale`，`main.cpp` 启动时设 `QT_SCALE_FACTOR`，选完自动重启（`MainWindow::requestRestart`） | 125% 重启后截图：字、图标、QML 面板都放大 |
| AI 助手面板 | A- / A+ / Ctrl+滚轮调字号（存 `aicut/chatFontPt`）；“放大窗口”浮动到屏幕 3/4 × 7/8 | UI 自动化截图 |
| 对话历史 | 每轮结束存 `%APPDATA%\aicut\chats\<id>.json`（截图换成占位文字）；`GET /chat/history`、`POST /chat/sessions {resume}`、`POST /chat/history/delete`；打开时回放消息，工程不同会问是否打开 | `test_chat_history.py`；UI 上历史列表 → 打开并继续，回放完整 |
| 一键小视频 | `shortvideo.py` / 工具 `make_short_video` / 对话框：素材或在线搜 → 裁切铺满；AI 看画面按主题写 N 句（或用户文案）；7 种配音预设，配音整平到 -15 LUFS；配乐按情绪自动选，低于人声 16 dB；原声去掉 / 压低 / 保留；一句一屏字幕；调色、标题 | `test_shortvideo.py`；`smoke_shortvideo.py` 本地竖屏 7/7、在线搜“海边日落”通过，截帧确认 |

### YouTube 视频中文配音（2026-10-25 完成）
- `ytdub.py` + 任务 `youtube_dub` + MCP `youtube_dub` + AI 菜单对话框，按 youtube-video-chinese-dub SOP（下载 → Whisper 锚点 → 按时长控字的 AI 中文解说 → 单轨零重叠配音 → 配乐 → 压制前门禁 → ffmpeg 压制 → 质检）；不含 SOP 的海报步骤
- 和 SOP 不同的地方：TTS 片段去掉首尾静音；实测云健 +22% 约 4.2 字/秒（SOP 按 5.0），字数上限按实测；1~2 秒的碎句并到下一句；念不完的句子自动精简重配（最多两轮）
- 验证：`test_ytdub.py` 17 个；`smoke_ytdub.py` 真实 YouTube 3 分钟解说（Parasite）：51 句，平均晚 0.00 秒、最多晚 0.1 秒，字幕都在 2 行内，成片质检无问题，抽帧看过字幕；从 AICut 对话框跑通（NVENC 压制）；“打开成工程”生成 720p30 工程（原片静音、配音、配乐、中文字幕）

### 一键发布：抖音 / 微信视频号（2026-10-25 完成，视频号和真正点“发布”待验证）
- `publish.py` + 任务 `publish` / `publish_login` + MCP `publish_video` / `publish_status` / `publish_login` + AI 菜单对话框（快速导出完成后也能直接点）
- Playwright 驱动系统 Chrome，每个平台一个独立配置目录保存登录；首次弹窗口扫码；自主声明默认“内容为个人观点或见解”
- 已验证：两平台未登录检测和扫码等待；抖音扫码登录后能保存（账号 lmimi319）；抖音发布页自动填标题、简介、话题、自主声明（截图确认）
- 没验证：视频号登录后的发布页；真正点“发布”（没有在用户账号上发过）；公司网络下抖音上传只有约 10 KB/s，测试时出现过“上传失败”

### 界面和登录修复（2026-10-25）
- YouTube 中文配音的 Chrome 登录：yt-dlp 读不了正在运行的 Chrome 的 cookie（数据库被锁，Chrome 127 起加密），改成 AICut 专用 Chrome 配置：第一次弹普通 Chrome 窗口让用户登录（不是自动化窗口，Google 允许），之后用 Playwright 导出 cookie 给 yt-dlp；读不到浏览器登录时自动退到“不登录”再退到 AICut 的 Chrome；Edge 当作 Chrome 处理
- 对话框默认大小：新增 `fitToScreen`（高 ≤ 屏幕 88%、宽 ≤ 92%），表单只在底部留白、不再把行拉开；用了滚动区的对话框按钮始终可见
- 图片特效对话框：预览一直失败的原因是 AICut 在模态对话框开着时压住所有遥控请求（预览走遥控接口）；该对话框设置属性 `aicutRemoteOk`，`RemoteServer` 对它放行（其他模态框和弹出菜单照旧压住）；左右两块改成 `QSplitter`（默认 36% / 64%，可拖动），预览图随面板缩放，渲染宽度 720 → 1280
- 验证：`test_ytdub.py` 32 个（含 cookie 导出、读不到登录时的回退）；UI 上看过对话框截图，图片特效预览（黑白）能出图

### 录音 / 录屏 / 转写与总结（2026-10-26 完成）
- 录制：`recorder.py`（控制端）+ `record_worker.py`（独立后台进程，文件通信：`config.json` 进、`status.json` 出、`cmd-*.txt` 暂停 / 继续 / 停止）。系统声音用 WASAPI 回环、麦克风用 WASAPI 输入（PyAudioWPatch），屏幕用 ffmpeg gdigrab（有 NVENC 就用，否则 x264）；回环在静音时不出数据，写入时按墙钟补静音；每 5 秒修正 WAV 头；暂停的段落在成品里剪掉
- 转写与总结：`meeting.py`，两路声音分别转写（“我” / “对方”），去掉麦克风里和对方重复的句子，去掉 Whisper 复述的提示语，合并成行；总结模板 5 种，长稿 map-reduce；管道 `meeting_notes`
- 接口：`/record/devices|start|status|pause|resume|stop`；MCP 6 个工具（共 69 个）；AI 助手发起录制要确认
- 界面：AI > 录制 子菜单（录音、录屏、转写与总结、打开录制文件夹）；`RecordBar` 小窗口（`SetWindowDisplayAffinity` 排除在录屏之外，AICut 重启后自动找回）；结果框、转写结果页签（可复制）
- 修过的问题：状态文件被小窗口轮询读取时 `os.replace` 被拒绝（Windows）导致录制进程退出，现在写状态带重试；Whisper 在无声时复述初始提示，现在剥掉
- 验证：单元测试 240 个（新增 recorder 9、meeting 13；后来加上助手重试，共 246）；`smoke_record.py` 录音 / 录屏全部通过（回环收到 440 Hz 测试音、暂停被剪掉、mp4 带音频和 1920×1080 画面）；`smoke_meeting.py`：中英文会议语音 → 回环录下 → GPU 转写（Kubernetes / staging 等英文词识别正确）→ 大模型会议纪要和待办；在界面上点过录音、录屏（最小化 / 自动恢复）、暂停 / 继续 / 停止、结果框、转写与总结

### AI 助手：大模型无响应的自动重试（2026-10-26）
- 现象：让 AI 助手改解说结尾，连续两次“出错了：”（后面是空的）后中断。日志是 `httpx.ReadTimeout`：网关（`gemini-3.7-flash`）对请求 120 秒没有任何响应；同一份对话历史重放时 1.5 秒就回了，是网关偶发卡住，不是对话太长
- 修复：`ChatSession._llm` 对超时 / 网络错误自动重试（首字节等待 60 → 90 秒 → 配置的超时），界面显示重试状态；文字已经开始显示后不重试，免得重复；错误提示改成能看懂的话（原来很多 httpx 异常的文字是空的）
- `open_project` / `import_subtitles` 路径不存在时，直接告诉模型附近有哪些真实文件（`check_file`），减少它猜路径；同一轮里它还对已有工程调了 `new_project` 另起新工程，是否该更谨慎（确认框）待观察
- 验证：单元测试 246 个（新增 6）；用真实网关重放出事时的对话历史确认能正常回复；没有在界面上复现卡住

### 一键生成解说（电影 / 剧集）
- 主流程：转写 → 场景 → 四幕大纲 → 每句解说绑定一句真实台词 → 1.22 倍配音 → 原声插句 → 分幕配乐 → 看图审查 → 可编辑工程
- 第 1 批（1–5）：原片硬字幕检测并遮挡；首/中/尾三帧看图审查 + 说话人核对（最多 3 轮）；落后画面 3 秒以上的句子重新对齐；镜头切点防闪帧；原声插句复听并补全句子
- 第 2 批（6–10）：配音回听（Whisper + 大模型判断读错）；实测混音（配乐整平、按窗口测人声/配乐差定增益）；对白规则（“X说”≤18%）；审查标记（标记点面板可跳转）；剧集前情承接 + 排除区间
- 实测（15 分钟中文片 → 3.5 分钟解说）：用时 9–12 分钟，大模型调用约 20 次；原声复核 4/4、5 条中 4 条通过；每幕配乐中位差 17 dB；标记 4–6 处

## 二、已知问题（已有功能里没做完的）

| 问题 | 影响 | 计划 |
|---|---|---|
| 片头曲 / 前情提要检测只在合成剧集上检出过 | 真实剧集的片头可能带画面变化或不同长度 | 用真实剧集测，必要时调 `MIN_SCORE` |
| 质检“自动调整整体音量”受真峰值限制 | 峰值已接近 −1 dBTP 时只能少调一点（实测只调了 0.6 dB） | 以后加限幅器 |
| 图片成片的标题是细白字、无描边 | 亮背景上不太醒目 | 加描边或阴影 |
| Whisper 回听常输出繁体 | 初筛误报多，靠大模型过滤，多花调用 | 加繁→简映射表 |
| 前情承接只用切分的单个视频测过 | 真实剧集上的效果未知 | 用真实剧集测 |
| AI 菜单里的对话框没用鼠标逐个点过 | 解说的“上一集”“排除区间”，以及图片成片、图片特效、成片质检、重配解说句只走过后台接口 | 手动点一遍 |
| 智能粗剪只在合成的口播（TTS 拼接）上测过 | 真人录音的停顿、口头禅、重说更杂 | 用真实口播测，调阈值和重说判断 |
| 粗剪后已有字幕不跟着移动 | 先加字幕再粗剪会对不上 | 剪完再加字幕（提示里已写）；以后可把字幕一起移 |
| 撤销大范围的时间线修改后紧接着导出，AICut 崩过两次（堆损坏 / libwinpthread） | 遥控的撤销 / 重做 / 剪时间段现在都暂停预览，之后连跑两遍 15 项没再崩；在界面上手动 Ctrl+Z 没加这个保护 | 继续观察；再崩就用 `debug-shotcut.ps1` 抓栈 |
| 推近/平移动画不裁满画面 | 手动加在原始照片上时竖拍照片两侧留黑边（一键图片成片已预渲染铺满） | 手动用法也先铺满 |
| “投影”只对带透明的叠加层有效 | 用在整幅照片上看不出效果 | 预设说明里已写明 |
| 一键发布：视频号登录后的发布页没测过；没在真实账号上点过“发布”；抖音上传在公司网络只有约 10 KB/s | 视频号和抖音的页面改版后选择器可能失效（自动填写失败时窗口会留着，可手动完成） | 用户扫码视频号后测；换网络测上传 |
| YouTube 中文配音：开头超过 8 秒没解说（加开场白）、需要登录验证、长片都没测过 | 开场白的时长拟合、登录弹窗流程、长片耗时未知 | 找对应的视频测 |
| AI 助手的白字气泡没在界面上截图确认 | 改动很小（HTML 颜色） | 打开面板看一眼 |
| 录音 / 录屏：线上会议软件（Teams / Zoom）里真实开一次会没测过；对方多人时只有“对方”一路，没有说话人分离 | 不同软件的共享窗口可能被禁止录屏；总结里分不清是谁说的 | 用真实会议测；以后可加说话人分离 |
| 转写：真人夹杂英文的长会议、1 小时以上的录音没测过 | 速度和术语识别未知 | 用真实会议测，必要时加术语表 |

## 三、未来计划

P0、P1、P2、P3 都已完成。之后按上面的已知问题和实际使用再定。
