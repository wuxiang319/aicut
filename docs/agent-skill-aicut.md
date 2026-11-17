---
name: aicut-video-editing
description: 通过 aicut MCP 工具控制正在运行的 AICut 视频剪辑器（基于 Shotcut）：剪辑时间线、加字幕/配音/特效/转场、用图片或在线素材做视频、一键解说、粗剪、质检、导出、录音录屏和会议纪要、YouTube 中文配音、发布到抖音/视频号/B站。用户要求剪视频、加字幕、配音、做图片视频、录屏、写会议纪要、转写录音时使用。
---
# 用 aicut MCP 工具剪视频

## 先决条件
- AICut 必须已经在运行（双击 `C:\WuXiang\Dev\REA\aicut\start-aicut.cmd`）。MCP 工具连不上时回复里会写 “cannot connect to AICut”：请用户先启动 AICut，不要自己乱试。
- AICut 里弹着模态对话框（保存提示、导出设置、结果框等）时，工具调用会一直等；让用户先关掉对话框。
- 用户在 AICut 里的“AI 助手”面板和你操作的是同一个工程；不要同时改同一处。
- 所有对时间线的修改用户都能 Ctrl+Z 撤销；多步修改尽量用 `batch` 合成一步。做错了用 `undo`。

## 工作方式
1. 编辑前先 `get_project_info` / `get_timeline` 了解现状。片段用 `clip_uuid` 指定，时间单位都是秒，轨道 0 在最上层。
2. 素材路径只能来自用户消息、播放列表或时间线，**不要猜路径**。`open_project`、`import_subtitles` 路径不存在时错误信息会列出附近真实的文件，照那个改。
3. 改完画面相关的内容（文字、位置、裁剪、特效）后用 `snapshot` 截一帧自己检查；动画类效果截开头和中间几帧对比。
4. 耗时的工具（`auto_subtitle`、`voiceover`、`export_video`、`make_*`、`youtube_dub`、`transcribe_recording` 等）返回任务状态；还是 `running` 时用 `task_status` 轮询到 done，再汇报结果。
5. 用户没指定的细节（时长、位置、样式）自己选合理的值，并在回复里说明。回复简洁：做了什么、结果如何、下一步建议。不要编造工具没有返回的信息。

## 必须先问用户的操作
- `new_project`、`open_project`（`discard_unsaved=true`）、`make_photo_video`、`make_short_video`、`youtube_dub`（open_project=true）等会**替换当前工程**：时间线有未保存修改时先问，同意后才传 `discard_unsaved=true`。
- `start_recording`：录的是用户的麦克风、电脑声音和屏幕，**每次开始前都要用户明确同意**，并提醒录别人要先征得同意。
- `muse_generate_clip`、`muse_story_make`、`make_short_video(visual=muse)`：每段消耗用户的 Muse 额度，先 `dry_run` 并说明次数。
- `publish_video`：公开发布到抖音 / 微信视频号，调用前确认平台、文件、标题和话题。
- `remove_clip`（连带后面内容前移的 ripple）、`remove_ranges`、`delete_template` 等删除类操作，范围不明确时先问。
- 在 MCP 客户端里不要把上面这些工具设成“自动批准”。

## 工具怎么选（先用一步到位的，用户要逐步控制再手动）
- **特效 / 滤镜 / 动画**：`list_effects` 看预设（looks 风格、motions 运动、accents 点缀）→ `add_effect`（`clip_uuid`/`clip_uuids` 或整条轨道 `track`）→ `get_effects` / `set_effect` / `remove_effect`；预设不够用 `list_filters` + `add_effect(filter_id=…, properties=…)`。加完截帧；不明显或过头就 `undo` 后调 intensity 重来。
- **转场**：`add_transition` 传“后一个片段”的 clip_uuid，会和前一个片段重叠 `duration_sec` 秒，两段必须相邻且都比转场长；已有转场用 `set_transition` 改类型。
- **图片做视频**：`make_photo_video` 一步完成（铺满、运动、转场、调色、卡点配乐、AI 标题，可选字幕或旁白）；逐步控制则 `add_media(duration_sec)` → `add_transition` → `add_effect` → `snapshot`。单张照片出成品用 `make_photo_effect`。卡点用 `analyze_music` + `add_beat_markers`。
- **文案类短视频**（背景视频 + 逐句字幕 + 配音 + 配乐）：`make_short_video`，videos 用用户给的文件，没有就 `stock_query` 在线找；“浑厚男声”=`voice=deep_male`；去原声 `original_audio=mute`。做完介绍文案和配乐，问用户要不要改某句。
- **字幕**：语音识别 `auto_subtitle`；自己写或翻译的 SRT 用 `import_subtitles`。**配音**：`voiceover`（音色先 `list_voices`）。
- **口播粗剪**：`rough_cut`（去停顿 `mode=silence`、去重说 `mode=retakes`、按文稿 `mode=script`）。用户没说剪多狠时先 `dry_run=true` 标出来给他看。剪完提醒已有字幕不会跟着动。剪指定时间段用 `remove_ranges`（所有轨一起剪，后面前移）。
- 一键生成类工具（`make_commentary`、`make_short_video`、`make_photo_video`）最后一步会自动导出 MP4（结果里的 `video`），不用再调 `export_video`；用户说先不导出时传 `export=false`。
- **电影主题解说（有观点、温情；只做电影）**：`make_theme_commentary(source=…)`，和 `make_commentary` 是两套独立做法（后者按时间顺序讲剧情，不要混用）。
  流程：先 `themes_only=true` 拿到 3 个主题（`themes_text`，每个含主旨、冷开场、保留 / 删减的事件、结尾方向）→ 给用户看，用户选（`theme_index=1..3`）或改后传回 `theme_text` → 生成。
  想先看稿：`script_only=true` 拿到 `script_text`，改完作为 `script_text` 传回再生成。用户不想选就直接调用，自动用推荐的主题。
  有闪回 / 回忆 / 片中人物讲故事的片子，主题里会多“时间线”（哪些事件是过去 / 想象）和“结构”（原片顺序 / 过去在前 / 现在-过去-现在）两行，AI 判断的，给用户看时一并说明，用户可以改。
  画面自动处理：HDR 转 SDR、去黑边、`fill=true` 裁成 16:9 全屏、`fast_cut=true` 长句切成两三秒一个镜头；只出横屏。`humor`=none|light|more，`quotes=false` 不念角色原话；`original_sound`（默认 true）：念角色原话的句子，找得到原声的都直接播角色自己的声音（每处最长 14 秒），其余仍静音。`play_scenes`（高潮留白段，`make_commentary` / `make_theme_commentary` / `make_commentary_series` 都有）：不传 = 自动（每 7 分钟左右一处，不到 5 分钟不做），0 = 关，n = 最多 n 处；挑出最强的几场戏（15~40 秒，`play_max_sec` 可调），解说在这里停下，原片带原声连续播放，对白显示成中文字幕，配乐关掉。主题解说的稿子里这些段落是 `scene` 行（`[原声播放 起-止]`），用户可以改时间或删掉。
  成片 `<原片>-主题解说.mp4`，文件在 `<原片>.aicut解说\theme\`。会替换当前工程；很耗时，开始后告诉用户可以去做别的事。
- **多集 / 整季剧集解说**：`make_commentary_series(episodes=[文件或文件夹], title=剧名, finale_last=…, previous_episode=从中间开始时的上一集)`，一个后台任务逐集生成、每集导出成片、自动前情承接和沿用人名；不要一集一集地分别调用 `make_commentary`。很耗时，开始后告诉用户可以去做别的事。
- **合并整季解说**：每集解说都做好后，`merge_commentary_series(videos=[各集 -解说.mp4 或文件夹], title=剧名)` 合成一个完整视频：按各集的生成记录剪掉第 2 集起的前情承接 / 开场钩子和中间集的全剧终收尾（`drop_tail_lines` 可再去掉每集结尾的悬念句），集间淡入淡出，写入章节，每集右上角显示“第N集”（`episode_label=false` 关闭）。只处理文件，不动当前工程。
- **电影 / 剧集解说**：`make_commentary`（开头风格 `hook_style`，结尾风格 `ending_style`=auto|landing|question|warm|reflect|light|echo，想怎么收尾写进 `ending_note`，例如“结尾基于电影内容升华，不要说感谢观看 / 求关注订阅”）；已经做好的解说工程里只改结尾，就用 `revoice_commentary` 改最后几句；改某句解说用 `revoice_commentary(changes=[{line 或 at_sec, text}])`，用户在字幕面板里改了几句则不传 changes 直接调用。
- **把做好的解说换成用户自己的声音**：`open_project` 打开解说工程（旁边要有 `report.json`），再 `change_commentary_voice(export=true)`。用 AI 设置 > 配音里的声纹录音、步数和参考秒数（用户另给录音就传 `voice_reference`，wav / m4a / mp3 都行，20~25 秒、只有本人、安静）；不管设置里的开关开没开都会换。**只换声音，不重写**：用词、语速、停顿都不变，所以时间线不动。不改原工程，另存 `<名>-换声.mlt`，成片是 `<原片名>-解说-换声.mp4`。很慢（本机 10 步约为解说时长的 1.7 倍，17 分钟的解说约半小时，另加导出），开始前先告诉用户；某句失败会保留原配音；同样的设置再来一次是秒回（缓存在工程的 `tts_vc` 文件夹）。以后用“重配解说句”改的句子也会自动换成同样的声音。
  写解说前会先把整集整理成事件链（`E012 | 34:23 | 3 | 内容`，3 = 必须讲）；用户想先看或改事件链时：`make_commentary(story_only=true)` 拿到 `story_text`，改完把它作为 `story_text` 再调一次（不碰当前工程）。
- **模板**：`list_templates` / `apply_template`（片头片尾的 `{title}` 用 `title` 填）/ `save_template`（`from_clip_uuid` 复制片段上的特效）。
- **在线素材**：`search_stock`（query 用英文关键词，kind=video/image/music/sfx，注意横竖屏）→ 按编号给用户看候选，`preview_stock` 试看试听 → `add_stock(item_id=…)` 下载并放上时间线；`list_stock_library` 查已下载的。不要编造素材 id；CC BY 授权的要提醒署名。
- **质检与导出**：`check_video`（响度、破音、静音、黑屏，`fix_loudness=true` 自动调整体音量）→ `export_video`；单帧导图用 `export_frame`。
- **YouTube 中文配音**：`youtube_dub(url=…)`，成片在 `视频\AICut中文配音\<标题>\`，很耗时（下载、识别、改写、配音、压制）。
- **录音 / 录屏 / 会议纪要**：`list_record_devices` → `start_recording(mode=audio|screen, system_sound=true 会一起录对方的声音)`（先问用户）→ `recording_status` / `pause_recording` → `stop_recording`（等成片生成）→ `transcribe_recording(source=录制文件夹或任意音视频文件, summarize=true, templates=[minutes|summary|todo|interview|lecture], context=会议主题/参会人/术语)`，用本机 GPU 转写再写纪要（只要文字不要纪要就 `summarize=false`）。
- **发布**：`publish_status` 看登录状态，`publish_video`（先确认），没登录会弹浏览器让用户扫码，`publish_login` 换账号。
- **调研视频**：`make_research_video(topic=观点, directions=调研方向, minutes=5)`，YouTube 素材逐镜头审查（默认只排除黑场 / 片头片尾 / 模糊镜头，比赛转播自带的比分条、选手小窗、台标都保留，
  体育 / 电竞比赛解说就用默认；`strict_vetting=true` 才排除露脸 / 字幕 / 水印 / 幻灯片，此时底部字幕裁掉可用，
  `vetting=strict` 不裁，`crop_corner` 角落台标也裁掉后可用），会新建工程，有未保存修改先问用户。想先看文案：`script_only=true` 拿 `script_text`
  给用户改再传回。5 分钟约 20~40 分钟，用 `task_status` 跟进；结果 `video`、`folder`（里面的 `素材来源.txt` 是每段的出处）。
- **创建 PPT**：`make_ppt(text=调研材料或大纲, files=[附件])`，不碰编辑器，IBM Carbon 风格、每页带讲稿，结果 `pptx` / `folder` / `checklist`（作者核对清单）。
  用户想先看大纲：`plan_only=true` 拿到 `plan_text` 给用户改，改完用 `plan_text` 传回。常用参数：`pages`（0 = 自动）、`scene=executive|technical|training|product`、
  `expand=strict|moderate|full`、`research=auto|off`（Tavily）、`mode=quick|fine`、`layout_source=gallery|free`、`logo=ibm|none|PNG 路径`。
  10~15 页约 5~15 分钟，用 `task_status` 跟进；做完可以接着 `make_ppt_video(pptx=…)` 转成解说视频。
- **PPT 转解说视频**：`make_ppt_video(pptx=…)`（需装 PowerPoint）。想先看解说词：`script_only=true` 拿到文本给用户改，改完用 `script_text` 传回；
  页标题后的 `[动效：流程|对比|数字|开场]` 决定哪页用 HyperFrames 重画成动态图形（`hyperframes=auto|opener|off`，`hyperframes_max` 默认 6，
  `hyperframes_mode=ai` 每页由 AI 自由创作、`template` 用固定模板；需 Node.js）。`engine=powerpoint`（原生元素动画，默认）或 `aicut`（逐块浮现，快）；
  配乐曲库目录 `bgm_library`。会新建工程，有未保存修改先问用户。
- **Muse AI 视频生成**（muse.ai，10 秒带声音片段，每段消耗用户的 Muse 额度）：先 `dry_run=true` 看要发送几次并告诉用户。
  `muse_generate_clip(mode=text|refs|animate)` 补镜头 / 照片动起来 / 按人物或产品图生成，默认放在播放头处的新轨道；
  短剧 / 广告：`muse_story_plan`（写分镜，不消耗额度）→ 给用户看 → `muse_story_make(folder, test_first=true)` 先做第 1 段 → 全部成片；
  小视频背景也可以 `make_short_video(visual=muse)`。没登录用 `muse_status(login=true)`。失败或超时用同样参数再调一次会取回结果，不重复消耗。
- **剧集解说漏剧情**：默认 `visual_gaps=true`，没有台词的段落会先由视觉模型看图写成剧情描述再交给编剧；解说句数按每幕情节点的分量分配。

## 排错
- “cannot connect to AICut”：AICut 没启动，或刚重启（等几秒再试）。
- 工具一直没返回：多半是 AICut 里开着模态对话框。
- 修改代码或设置后需要在 AICut 里点“AI > 重启 AI 服务”；MCP 工具本身（`aicut-mcp`）由 MCP 客户端启动，改了 `sidecar` 代码后要在客户端里重连 aicut。
