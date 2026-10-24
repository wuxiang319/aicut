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
| 快速导出 MP4 | H.264 + AAC，进度在 Jobs 面板 |
| AI 设置 | 大模型、语音识别、配音、字幕样式、工具路径 |
| 测试 AI 服务连接 | 逐项检查 Shotcut 接口、ffmpeg、本地 Whisper、大模型、Azure、Edge |

所有 AI 修改都可以 Ctrl+Z 撤销。界面改中文：Settings → Language → 中文（简体），重启生效。

## 配置

- 文件：`%APPDATA%\aicut\config.toml`（带注释，可手改；也可以在 AI 设置里改）
- 密钥可改用环境变量：`AICUT_LLM_API_KEY`、`AZURE_SPEECH_KEY`、`AZURE_SPEECH_REGION`
- Azure：只需要填**区域**（如 `eastus`）和**密钥**；“自定义地址”留空。门户里的“终结点”
  （`*.api.cognitive.microsoft.com`）不是语音合成地址
- 本地 Whisper：自动找装了 faster-whisper 的 Python（当前是 miniconda base），默认 medium / CUDA

## 智能体（MCP）

Kiro 用户级 `mcp.json` 已配置 `aicut`，命令为 `sidecar\.venv\Scripts\aicut-mcp.exe`。
先启动 Shotcut，再在 Kiro 里对话。工具列表：剪辑（add_media、split_clip、trim_clip、move_clip、
add_text…）、查看（get_timeline、snapshot）、AI（auto_subtitle、voiceover、list_voices、export_video、
ai_status）、撤销（undo、batch）。

## 常见问题

| 现象 | 处理 |
|---|---|
| 启动时弹“恢复自动保存” | 选 Yes 恢复上次未保存的工程，No 丢弃 |
| AI 菜单提示服务未运行 | AI → 重启 AI 服务；仍失败看 Help → Show Log 里 `[aicut-service]` 的报错 |
| Azure 测试 404 | “自定义地址”留空或改成 `https://<区域>.tts.speech.microsoft.com` |
| Kiro 里 aicut 工具连不上 | 确认 Shotcut 已启动；在 Kiro 的 MCP 面板重连 aicut |
| 更新 sidecar 依赖时 `uv sync` 报文件被占用 | 先在 Kiro 里断开 aicut MCP（它占用 aicut-mcp.exe） |

## 开发

```powershell
.\scripts\build-shotcut.ps1          # 编译 Shotcut fork 并安装到 dist\shotcut（需先关闭 Shotcut）
cd sidecar; uv sync                  # Python 依赖
.\scripts\make-samples.ps1           # 生成测试素材
uv run pytest tests\test_units.py    # 离线单元测试
uv run python tests\smoke_remote.py  # 以下需要 Shotcut 在运行（会清空当前工程）
uv run python tests\smoke_mcp.py
uv run python tests\smoke_ai.py
uv run python tests\smoke_voices.py
uv run python tests\smoke_chat.py    # 调用配置的大模型
```

## AI 助手怎么用

- AI → AI 助手 打开右侧面板；Enter 发送，Shift+Enter 换行；下方的“加字幕 / 加标题 / 看看画面 / 导出”是常用指令模板
- 助手会先看时间线再动手，改完画面会自己截帧检查，截图显示在对话里（点击可看大图）
- 删除片段、关闭工程等操作会弹窗确认；所有修改都在撤销历史里，Ctrl+Z 可撤销
- 需要大模型支持 OpenAI 格式的工具调用（function calling）和图片输入；“新对话”清空上下文

目录：`third_party\shotcut`（Shotcut fork，分支 `aicut`，独立 git 仓库；`patches\` 有一份补丁备份）、
`sidecar\`（Python：遥控客户端、MCP、AI 服务）、`scripts\`、`docs\design.md`（设计与进度）。
