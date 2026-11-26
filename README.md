# AICut

基于 Shotcut 的个人 AI 剪辑器：可视化剪辑 + AI 字幕/配音 + 给智能体用的控制接口（MCP）。

## 启动

双击 `start-aicut.cmd`（或运行 `scripts\run-shotcut.ps1`，可带一个 .mlt 工程路径）。
不要直接运行 `dist\shotcut\shotcut.exe`，脚本会设置 MSYS2 运行库、MLT 插件、melt 和 AI 服务的路径。

启动后菜单栏有 **AI** 菜单：

| 菜单项 | 作用 |
|---|---|
| AI 助手（对话剪辑） | 右侧面板，用中文下指令，大模型调用剪辑工具直接改工程；删除/覆盖前会弹窗确认 |
| AI 字幕（语音识别） | 导出时间线音频 → 本地 GPU Whisper 或 API 识别 → 新字幕轨，可显示在画面上 |
| AI 配音（文本转语音） | 文案逐句合成（Azure / Edge / OpenAI 兼容）→ 空闲音频轨 + 配音字幕 |
| 一键生成解说（电影/剧集） | 选原片、时长、配乐、开场白/结束语基调 → 生成可编辑的解说工程并导出 MP4（原片旁边 `<文件名>-解说.mp4`）。没有台词的段落由视觉模型看图补成剧情描述（打斗、发现、离开等只靠画面交代的情节也写进解说），写解说前先把整集剧情整理成按时间顺序的事件链（对白和无台词画面一起，衔接不上的地方回原片逐镜头再看一遍；可勾选“先看事件链、确认或修改后再写解说”），解说从事件链里挑着讲、必须讲的情节一个不漏；解说句数按每幕情节点的分量分配。剧集可以一次选多集或整季文件夹，后台一集一集生成，每集导出成片、自动用上一集做前情承接 |
| 合并剧集解说 | 整季每一集的解说视频合成一个完整的剧情解说：按各集的生成记录去掉第 2 集起的前情承接 / 开场钩子和中间集的“全剧终”收尾，可选去掉每集结尾的悬念句，集间淡入淡出，写入章节和分集时间 |
| 一键生成小视频 | 风景视频（或在线搜，或 Muse AI 按文案生成画面）+ 主题 / 文案 → 一句一屏字幕 + 配音（浑厚男声等 7 种）+ 按情绪选的配乐，可去原声，竖屏 / 横屏 / 方形；最后自动导出 MP4 |
| 调研视频 | 写下观点和调研方向 → Tavily 联网调研 → 分段解说文案（每段写明要什么画面和 YouTube 搜索词，可先改文案）→ 配音 → YouTube 多候选搜索（解说 / 评测 / 访谈类降权）→ 低清预览、按镜头截图让视觉模型逐个检查：默认只排除黑场、片头片尾和模糊的镜头（比赛转播自带的比分条、选手小窗、台标都保留，做体育 / 电竞解说用这个）；可选“严格素材审查”：博主露脸、字幕、新闻滚动条、水印台标、幻灯片、画中画、录屏的镜头不用，只在底部的字幕裁掉后可用（可再选角落小台标裁掉后可用）→ 按解说配镜头，配不上的段落换词再搜、再用 Pexels / Pixabay 补 → 1080p 下载并复查 → 新建工程（画面、配音、字幕、片头标题、配乐）并导出 MP4；`素材来源.txt` 写明每段用了哪个视频的哪几秒 |
| 一键生成动画视频 | 写主题（或粘贴完整解说稿、加 Word / PDF 资料）→ 选知识科普 / 产品宣传、时长、横竖屏、12 种代码绘制的视觉风格（暗夜科技、霓虹、电路板、蓝图、瑞士网格、扁平、极光玻璃、极简、黑板、故障终端、孟菲斯、水墨）、动感和节奏 → AI 写解说和分镜（每个镜头一个动作：大标题砸入、大字快闪、数字滚动、流程点亮、中心辐射、左右对比、3D 卡片、时间轴平移、代码画的产品界面、品牌标志拼合）→ 配音 → 配乐找节拍、切点卡拍 → 重点镜头由大模型自己写动画代码（自动检查渲染、看截图审片，不合格修改，三轮不过退回模板）→ HyperFrames 渲染（逐镜头或整片）→ 新建工程（画面、解说、动作音效、配乐、字幕）并导出 MP4（`视频\AICut动画视频\`）；可先看改分镜。需 Node.js |
| 创建 PPT | 粘贴调研材料或大纲（可加 Word / PDF / PPT 附件）→ AI 扩写、规划每页（结论式标题，可选 Tavily 联网查证、可先改大纲）→ 按内容形态从布局库选组件（44 个结构模板 + IBM 封面 / 章节 / 结尾 / 图标卡 / 对比页，统一成 IBM Carbon 配色）→ 逐页写 SVG → ppt-master 4.x Quick 质检、看图检查、清掉给作者看的文字 → 每页写讲稿并用 humanizer-zh 去 AI 味 → 导出可编辑 PPTX，母版加 IBM logo；后台制作，完成后通知；另出一份作者核对清单 |
| PPT 转解说视频 | 任意 .pptx（需装 PowerPoint）→ AI 看每页写解说（或用演讲者备注）→ 配音 → 内容块随解说逐个出现（PowerPoint 原生动画或 AICut 逐块浮现）、镜头推近正在讲的内容、多样转场、调色、片头片尾、字幕、配乐（可选曲库目录）；流程 / 对比 / 数字 / 开场页用 HyperFrames 重画成动态图形（默认 AI 自由创作，最多 6 页，需 Node.js）；可先看改解说词；新建工程并导出 MP4 |
| Muse 视频生成（实验） | Meta Muse（muse.ai）10 秒带声音的片段：按描述补镜头 / 空镜 / 片头、照片动起来 / 会说话的照片、按人物照片或产品图生成、AI 短剧 / 产品广告片（分镜表 → 定妆照 → 试第 1 段 → 全部成片，台词字幕，可选统一角色音色）；每段消耗 Muse 额度，生成前先告诉你要发送几次 |
| 界面大小（字体放大） | 100%–200% 整体缩放界面（`QT_SCALE_FACTOR`），重启生效 |
| YouTube 视频中文配音 | YouTube 网址（或本地视频）→ 下载、Whisper 取原解说每句时间、AI 按时长写中文解说、云健配音单轨不重叠、配乐、压制前同步检查、烧录中文字幕的 MP4（`视频\AICut中文配音\<标题>\`），可同时生成可编辑工程 |
| 录制 → 录音 / 录屏（含声音） | 电脑上的录音机和录屏：麦克风 + 电脑播放的声音（线上会议里对方的声音）；录音存 m4a，录屏存 mp4。录制在独立后台进程里，AICut 关闭也不会断；屏幕上有个小窗口（计时、音量条、暂停、停止，不会录进画面）。默认存到 `视频\AICut录制\<时间-标题>\` |
| 录制 → 转写与总结 | 本机显卡 Whisper 转写（中文夹英文），“我”（麦克风）和“对方”（电脑声音）分开转，再用大模型写会议纪要 / 一页摘要 / 待办事项 / 访谈整理 / 课程笔记；生成 `转写.txt` `转写.srt` `会议纪要.md`；也能转写任意录音 / 视频文件 |
| 一键发布（抖音 / 微信视频号 / B站 / 小红书） | 用 Chrome（Playwright）上传并填写标题、简介、话题、自主声明（默认“内容为个人观点或见解”）后发布；首次扫码登录，登录保存在 `%LOCALAPPDATA%\aicut\publish\` |
| 重配改过的解说句 | 在字幕面板改了解说字幕 → 只重配这几句，替换配音和字幕，一步撤销 |
| 智能粗剪 | 口播素材：去停顿、去重说 / 说了一半、按文稿只留需要的话、去“嗯呃”；所有轨一起剪，可先只标记 |
| 模板 | 片头片尾、字幕样式、特效组合；选中片段可把它的滤镜原样存成模板 |
| 一键图片成片 | 照片/文件夹 → 横屏、竖屏或方形工程：EXIF 转正、模糊背景铺满、运动、转场、调色、配乐卡点、AI 标题/字幕/旁白；最后自动导出 MP4 |
| 图片特效 | 一张照片 + 特效预设（可预览，左右面板可拖动调宽）→ 原尺寸图片、GIF 或 MP4 |
| 成片质检 | 时间线或成片文件：响度（LUFS）、真峰值、突然变响、静音、黑屏、静止画面；可自动调整体音量 |
| 在线素材 | 面板（AI 菜单）和 AI 助手：Pexels / Pixabay 视频图片、Freesound / Jamendo 配乐音效；中文搜索、预览、下载高清放上时间线或拖进去，记录作者和授权 |
| 快速导出 MP4 | H.264 + AAC，进度在 Jobs 面板 |
| AI 设置 | 大模型、语音识别、配音、字幕样式、工具路径 |
| 测试 AI 服务连接 | 逐项检查 Shotcut 接口、ffmpeg、本地 Whisper、大模型、Azure、Edge |

所有 AI 修改都可以 Ctrl+Z 撤销。界面改中文：Settings → Language → 中文（简体），重启生效。

## 配置

- 文件：`%APPDATA%\aicut\config.toml`（带注释，可手改；也可以在 AI 设置里改）
- 密钥可改用环境变量：`AICUT_LLM_API_KEY`、`AZURE_SPEECH_KEY`、`AZURE_SPEECH_REGION`、`PEXELS_API_KEY`、
  `PIXABAY_API_KEY`、`FREESOUND_API_KEY`、`JAMENDO_CLIENT_ID`
- 从 OpenMontage 拷 key：`sidecar\.venv\Scripts\python.exe -m aicut_agent.import_keys [.env 路径]`（只填空着的项）
- Azure：只需要填**区域**（如 `eastus`）和**密钥**；“自定义地址”留空。门户里的“终结点”
  （`*.api.cognitive.microsoft.com`）不是语音合成地址
- 本地 Whisper：自动找装了 faster-whisper 的 Python（当前是 miniconda base），默认 medium / CUDA。
  节拍检测和片头曲检测（`sidecar\src\aicut_agent\ai\audio_worker.py`，只用 numpy）也在这个 Python 里跑

## 智能体（MCP）

Kiro 用户级 `mcp.json` 已配置 `aicut`，命令为 `sidecar\.venv\Scripts\aicut-mcp.exe`。
先启动 Shotcut，再在 Kiro 里对话。工具列表：剪辑（add_media、split_clip、trim_clip、move_clip、
add_text…）、特效与转场（list_effects、list_filters、add_effect、get_effects、set_effect、remove_effect、
add_transition、set_transition）、查看（get_timeline、snapshot、export_frame）、AI（auto_subtitle、voiceover、
list_voices、export_video、make_commentary、make_commentary_series、merge_commentary_series、make_short_video、make_animation_video、revoice_commentary、detect_intro、make_photo_video、make_photo_effect、
analyze_music、add_beat_markers、check_video、ai_status）、在线素材（search_stock、preview_stock、add_stock、
list_stock_library）、粗剪（rough_cut、remove_ranges）、模板（list_templates、save_template、apply_template、
delete_template）、发布（publish_video、publish_status、publish_login）、YouTube 中文配音（youtube_dub）、录音录屏与会议纪要（list_record_devices、start_recording、recording_status、
pause_recording、stop_recording、transcribe_recording）、撤销（undo、batch）。共 71 个。

### 在其它 AI 智能体里用（Antigravity、Claude Desktop、Cursor、Gemini CLI……）

`aicut-mcp` 是标准的 stdio MCP 服务，不依赖 Kiro；任何支持 MCP 的客户端都能用，条件只有一个：**AICut 要先启动**
（它通过 `%LOCALAPPDATA%\Meltytech\Shotcut\aicut-remote.json` 找到正在运行的 AICut）。在客户端的 MCP 配置里加：

```json
"aicut": {
  "command": "C:\\WuXiang\\Dev\\REA\\aicut\\sidecar\\.venv\\Scripts\\aicut-mcp.exe",
  "args": [],
  "env": { "PYTHONIOENCODING": "utf-8" }
}
```

- Antigravity：`C:\Users\<用户>\.gemini\config\mcp_config.json` 的 `mcpServers` 里（已配好），在 IDE 里刷新 / 重连 MCP 服务即可
- Kiro：`~\.kiro\settings\mcp.json`；Gemini CLI：`~\.gemini\settings.json` 的 `mcpServers`；Claude Desktop：`claude_desktop_config.json`
- 工具只管“怎么调用”；“怎么剪得好、什么要先问用户”写在技能文件 `docs\agent-skill-aicut.md` 里（AI 助手面板内置了同样的规则）。
  Antigravity 把它放进 `~\.gemini\config\skills\aicut-video-editing\SKILL.md`；其它客户端放进它们各自的技能 / 规则 / 项目指令文件
- 不要把 `start_recording`、`publish_video`、`new_project` 这类会录音录屏、公开发布、替换工程的工具设成自动批准
- 改了 `sidecar` 代码后，要在客户端里重连 aicut；AICut 里的 AI 助手则用“AI > 重启 AI 服务”

## 常见问题

| 现象 | 处理 |
|---|---|
| 启动时弹“恢复自动保存” | 选 Yes 恢复上次未保存的工程，No 丢弃 |
| AI 菜单提示服务未运行 | AI → 重启 AI 服务；仍失败看 Help → Show Log 里 `[aicut-service]` 的报错 |
| Azure 测试 404 | “自定义地址”留空或改成 `https://<区域>.tts.speech.microsoft.com` |
| YouTube 中文配音读取视频信息失败（Could not copy Chrome cookie database） | YouTube 登录改选“用 Chrome 登录 YouTube”：第一次弹出 AICut 专用的 Chrome 窗口，登录后关掉即可；之后自动使用 |
| 录制时对方的声音被麦克风又录了一遍（有回声） | 戴耳机开会；不戴耳机时转写会自动去掉麦克风里和对方重复的句子，但音质会差一点 |
| 录屏里没有会议软件的画面 / 是黑的 | 个别软件（受 DRM 保护的窗口、部分 Teams / Zoom 共享窗口）禁止被录屏；录整块显示器通常没问题 |
| 麦克风那条一直没有声音 | Windows 设置 → 隐私和安全性 → 麦克风，打开“允许桌面应用访问麦克风”；录制小窗口会在 10 秒后提醒 |
| 录制中想看有没有在录 | 屏幕右上角的“AICut 录制”小窗口；AICut 重启后它会自动回来；`视频\AICut录制\...\worker.log` 是录制日志 |
| 一键发布提示 Chrome 窗口已经开着 | 上次发布 / 登录的 Chrome 窗口没关，关掉再试 |
| 对话框太高、按钮看不见 | 现在所有 AI 对话框的默认大小不超过屏幕，内容多时有滚动条 |
| 一键解说做出来比选的时长短很多（选 8 分钟只有 2 分钟） | 个别句子的位置跳到了很后面的剧情，把后面所有句子都带“落后”被删光；新版会先把这种顺序错乱的句子删掉，并在完成提示里说明；成片比目标短 30% 以上也会在提示里写原因。详见用户手册常见问题 |
| AI 助手发了指令没有任何反应，只显示“完成” | 大模型接口偶尔返回空回复（日志里是 `empty answer from the model`）；新版会自动重试 2 次并在界面提示，仍然是空的会明确报错，再发一句“继续”或换个说法 |
| AI 助手要我确认 / 提示“已达到单轮最多 N 步工具调用” | AI 设置 > AI 助手：“执行前确认”默认是不确认，“单轮最多工具调用次数”默认 0（不限制）；要让它删除 / 发布前先问你，把“执行前确认”改成第二项 |
| 某个功能报错，想知道原因 | 看 `%LOCALAPPDATA%\aicut\logs\aicut-service.log`（带时间，任务失败有完整堆栈）；外部智能体的操作在同目录 `aicut-mcp.log`；录制的在 `视频\AICut录制\<会话>\worker.log`；界面的在 帮助 → 显示日志。详见用户手册 9.5 |
| AI 助手报“出错了：大模型接口长时间没有回应” | 大模型网关偶尔卡住不回；AICut 会自动重试 2 次（等待 60 / 90 / 120 秒），仍失败就稍等再发一句“继续”，它会接着做 |
| Kiro 里 aicut 工具连不上 | 确认 Shotcut 已启动；在 Kiro 的 MCP 面板重连 aicut |
| 更新 sidecar 依赖时 `uv sync` 报文件被占用 | 先在 Kiro 里断开 aicut MCP（它占用 aicut-mcp.exe） |

## 开发

新机器上先恢复 Shotcut fork（`third_party\` 不进仓库，fork 的改动在 `patches\shotcut-aicut.patch`）：

```powershell
git clone https://github.com/mltframework/shotcut.git third_party\shotcut
git -C third_party\shotcut checkout -b aicut 34dde4f
git -C third_party\shotcut am ..\..\patches\shotcut-aicut.patch
```

```powershell
.\scripts\build-shotcut.ps1          # 编译 Shotcut fork 并安装到 dist\shotcut（需先关闭 Shotcut）
cd sidecar; uv sync                  # Python 依赖
.\scripts\make-samples.ps1           # 生成测试素材
uv run pytest (Get-ChildItem tests\test_*.py)   # 离线单元测试（288 个）
uv run python tests\smoke_remote.py  # 以下需要 Shotcut 在运行（会清空当前工程），46 项
uv run python tests\smoke_mcp.py
uv run python tests\smoke_ai.py
uv run python tests\smoke_voices.py
uv run python tests\smoke_chat.py    # 调用配置的大模型
uv run python tests\smoke_chat_effects.py <图1> <图2> <图3>   # AI 助手做单图特效 + 图片成片（调用大模型）
python tests\try_effects.py <图片>   # 每个特效预设截帧拼成对照图（需要装了 Pillow 的 Python）
uv run python tests\smoke_commentary.py <原片> recap 3   # 一键解说全流程（替换当前工程）
tests\stress_commentary.cmd <原片> 10 2                   # 搭时间线的稳定性压测
tests\run_e2e.cmd 1        # 遥控冒烟 + 排除区间 / 前情承接 / 额外 1 次解说，日志在 %TEMP%\aicut-e2e.log
uv run python tests\smoke_revoice.py <解说工程.mlt>          # 重配第 3 句 → 检查配音和字幕 → 撤销
uv run python tests\smoke_photovideo.py <输出目录> <图片或文件夹>... [--portrait] [--captions] [--narration]
uv run python tests\smoke_photo_effect.py <图片> <输出目录>  # 图片特效：预览、图片、GIF
uv run python tests\smoke_stock.py         # 在线素材：真实 API 搜索、拼图、下载（不需要 AICut）
uv run python tests\smoke_stock_mcp.py     # 在线素材 MCP 工具（替换当前工程）
uv run python tests\smoke_stock_service.py # 素材面板用的 AI 服务接口（替换当前工程）
uv run python tests\make_retake_sample.py  # 生成 samples\retakes_zh.mp4（带停顿、重说的口播样例）
uv run python tests\smoke_roughcut.py      # 剪时间段、智能粗剪三种方式、模板（替换当前工程，用本地 Whisper）
uv run python tests\smoke_chat_stream.py   # AI 助手流式输出 + 执行中改指令（调用大模型）
uv run python tests\smoke_record.py [audio|screen|both]   # 录音 / 录屏：真实麦克风、喇叭回环、屏幕（不需要 AICut，会放几秒声音）
uv run python tests\smoke_meeting.py [--no-llm]   # 放一段中英文会议语音 → 录下来 → GPU 转写 → 大模型总结（不需要 AICut）
uv run python tests\smoke_ytdub.py <YouTube 网址或本地视频>   # YouTube 中文配音全流程（不需要 AICut）
uv run python tests\smoke_shortvideo.py <视频> | --stock 海边日落 [--landscape] [--no-voice]   # 一键小视频（替换当前工程）
```

便携版：`.\scripts\package-portable.ps1 [-Zip]` → `package\AICut\`（双击 `AICut.cmd`）；`.\scripts\check-portable.ps1`
用不含 MSYS2 的环境启动它，列出从包外加载的库。中文翻译修正：`scripts\fix_zh_translations.py`（编译时生成 .qm）。

```powershell
uv run python tests\smoke_chat_stock.py    # AI 助手挑素材（调用大模型）
```

首次编译前先运行一次 `scripts\build-mlt-debug.ps1`：它编出打了缓存补丁（`patches\mlt-7.42-cache-item.patch`）的
MLT，`build-shotcut.ps1` 会把其中的 `libmlt-7.dll` 放到 `dist\shotcut\`。MSYS2 原版 MLT 7.42 在一次放很多片段后会崩溃。

排查崩溃：`scripts\debug-shotcut.ps1`（在 gdb 下运行，崩溃时把所有线程的调用栈写到
`%TEMP%\aicut-gdb.txt`）；加 `-MltDebug` 使用 `scripts\build-mlt-debug.ps1` 编出的带符号 MLT。

## 一键生成解说

按 OpenMontage 的电影深度解说 / 剧集解说 SOP 自动做，结果是普通工程：“画面”（静音）、“解说”、
“原声”、“配乐”四条轨 + “解说字幕”，存在原片旁边的 `<片名>.aicut解说\` 目录（还有转写、场景、大纲、
`report.json` 审查报告）。流程里的自动检查：

- 每句解说绑定一句真实台词（Scene-First），落后画面 3 秒以上的句子重新对齐或删掉
- 原声插句：切出来的片段用 Whisper 重新识别，话没说完就延长到说完（最多 1.5 秒），否则不用
- 镜头切点检测：画面片段首尾 0.25 秒内有硬切就整体挪开（≤0.6 秒），避免闪一两帧别的镜头
- AI 看图审查：每句看首/中/尾三帧，“X 说”的句子核对说话人，对不上的改写后重审，最多 3 轮
- 动作密集爆发区自动强检：利用硬切点检测连续短镜头（0.8~3.8 秒），对撞车、枪战、突袭、特技等瞬时动作戏强制捕获抽帧，即使夹在两句紧挨着的台词中间也不会被漏掉
- 状态剧变与死因真实性反查：解说词若出现“中弹、撞飞、刺杀、倒地不起”等极端动作且原素材未明确证实，靶向核对发生瞬间动作镜头，纠正“把车撞脑补成中枪”等主观臆测
- 剧情因果断层反思与视觉回溯：初稿完成后通读解说，若察觉关键前置事实未交代（道具凭空出现/秘密突兀知晓/动作断层），自动定位原片短镜头抽帧核查，命中后补足文案与时间线锚点
- 全篇指称链与语感润色：配音前优化指代消解，同一角色在段落内承前省略主语或自然代词替代，消除机械人名重复，并在换场景或多角色时适时恢复全名，提升句间连贯性
- 原片自带字幕：自动检测位置，用“画面”轨上的“裁切: 矩形”滤镜遮住，解说字幕放在原字幕的位置

- 对白写法：“谁说/谁问”的句子不超过 18%，不连着用，不以“他说……”开头，超了自动改写
- 配音回听：合成后用 Whisper 把每句配音再听一遍，数字、人名、多音字读错的句子由大模型确认后改写重配
- 实测混音：配乐先整平电平，再按 2 秒窗口实测人声和配乐的差，每幕定增益（目标低 17 dB），原声段再压低到原声下 18 dB
- 剧集：填“上一集”就用上一集结尾的画面写 2~5 句“前情承接”+ 1 句桥句开场；和上一集比对音频，自动找出片头曲和本集自带的前情提要并排除，
  再加上手填的“排除区间”
- 看图审查对不上的句子，先在原位置前后 2.5~8 秒找候选画面让大模型挑，换得上就换画面，换不上再改写

没有通过的项目写在完成提示和 `report.json` 里，并在时间线上打了标记（文字以“AI审查”开头，在“标记”面板里点击可跳转），
可以直接在时间线上改。

## AI 助手怎么用

- AI → AI 助手 打开右侧面板；Enter 发送，Shift+Enter 换行；下方的“加字幕 / 加标题 / 看看画面 / 导出”是常用指令模板
- 助手会先看时间线再动手，改完画面会自己截帧检查，截图显示在对话里（点击可看大图）
- 删除片段、关闭工程等操作会弹窗确认；所有修改都在撤销历史里，Ctrl+Z 可撤销
- 需要大模型支持 OpenAI 格式的工具调用（function calling）和图片输入；“新对话”清空上下文
- A- / A+（或 Ctrl+滚轮）调字号；“放大窗口”变成占屏幕大半的独立窗口；“历史”列出保存的对话（`%APPDATA%\aicut\chats\`），可打开继续或删除

文档：`docs\user-guide.md`（用户手册：单图特效、图片成片、一键解说）、`docs\plan.md`（已完成和计划）、
`docs\design.md`（设计与实现细节）。

目录：`third_party\shotcut`（Shotcut fork，分支 `aicut`，独立 git 仓库；`patches\` 有一份补丁备份）、
`sidecar\`（Python：遥控客户端、MCP、AI 服务）、`scripts\`、`docs\design.md`（设计与进度）。
