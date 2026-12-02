"""AICut configuration: %APPDATA%\\aicut\\config.toml.

The schema below drives three things: the commented TOML file the user can edit
by hand, the settings dialog in Shotcut (AI > AI 设置), and value lookup.

Secrets may also come from environment variables (see ``env`` on each field);
a non-empty value in the file wins over the environment.
"""

from __future__ import annotations

import json
import os
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    default: Any = ""
    # string | secret | choice | number | bool | path | voice:<engine> | style:<voice field key>
    type: str = "string"
    help: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    env: tuple[str, ...] = ()
    placeholder: str = ""


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    fields: tuple[Field, ...]
    help: str = ""


def _detect_whisper_python() -> str:
    """Finds a Python that already has faster-whisper installed (e.g. the conda base env)."""
    home = Path.home()
    roots = [home / "miniconda3", home / "anaconda3", home / "miniforge3",
             Path("C:/ProgramData/miniconda3"), Path("C:/ProgramData/anaconda3")]
    candidates: list[Path] = []
    for root in roots:
        candidates.append(root / "python.exe")
        envs = root / "envs"
        if envs.is_dir():
            candidates.extend(sorted(envs.glob("*/python.exe")))
    for py in candidates:
        if (py.parent / "Lib" / "site-packages" / "faster_whisper").is_dir():
            return str(py)
    return ""


def _detect_bgm_library() -> str:
    for p in (Path(r"C:\WuXiang\Dev\OpenMontage\music_library"), Path.home() / "Music"):
        if p.is_dir():
            return str(p)
    return ""


PROFILES = ("llm", "llm2", "llm3")   # the 大模型方案: sections with the same fields; llm.profile says which one is in use


def _llm_fields(n: int) -> tuple[Field, ...]:
    """The fields of one 大模型方案. The plans (llm, llm2, llm3) have the same fields; the one chosen in 当前使用的大模型方案
    (llm.profile) is what Config.get("llm", ...) reads, so no caller has to know about the plans."""
    env = (f"AICUT_LLM{n}_API_KEY",) if n > 1 else ("AICUT_LLM_API_KEY", "OPENAI_API_KEY")
    vision_env = (f"AICUT_VISION{n}_API_KEY",) if n > 1 else ("AICUT_VISION_API_KEY",)
    head: tuple[Field, ...] = (
        Field("name", "方案名称", f"方案 {n}",
              help="只用来在“当前使用的大模型方案”里认出这个方案，随便写，例如 GLM + Muse、GPT-6 Luna"),
    )
    if n == 1:
        head += (Field("profile", "当前使用的大模型方案", "llm", type="choice",
                       choices=(("llm", "方案 1"), ("llm2", "方案 2"), ("llm3", "方案 3")),
                       help="几个方案的设置都保留着，在这里选用哪一个：保存后下一次调用就换过去，不用重启 AICut（正在跑的任务里已发出的请求不变，"
                            "任务里之后的调用会用新方案，所以最好不要在生成解说的途中切换）。方案 1 的设置在本页下面，方案 2、3 在“大模型·方案 2 / 方案 3”页"),)
    return head + (
        Field("base_url", "Base URL", "https://api.openai.com/v1",
              help="服务商的 OpenAI 兼容地址，通常以 /v1 结尾；Responses 接口填到 /v1 为止（程序会补上 /responses）"),
        Field("api_style", "接口类型", "chat", type="choice",
              choices=(("chat", "Chat Completions：POST {Base URL}/chat/completions（多数 OpenAI 兼容服务，GLM / Muse / Gemini 网关）"),
                       ("responses", "Responses：POST {Base URL}/responses（Azure OpenAI v1、OpenAI 新接口，如 gpt-6-luna）")),
              help="服务商只给了 /responses 地址、没有 chat completions 地址时选 Responses。两种接口下文案、看图、AI 助手的工具调用都能用；"
                   "Responses 不接受 temperature，程序会自动不发；思考档位 最少 会按 低 发送"),
        Field("api_key", "API Key", type="secret", env=env),
        Field("chat_model", "对话模型", "gpt-4o-mini"),
        Field("chat_vision", "对话模型能看图", "auto", type="choice",
              choices=(("auto", "自动：先发给对话模型，它拒收图片时改用看图模型（之后一直用看图模型）"),
                       ("yes", "能：带图的请求也发给对话模型"),
                       ("no", "不能：带图的请求一律发给看图模型（如 GLM 这类纯文本模型）")),
              help="对话模型是纯文本模型时选“不能”，并在下面填一个多模态的看图模型：写文案、规划、核对仍由对话模型做，"
                   "看截帧、读字幕、看图审查、AI 助手的截图都交给看图模型。AI 助手里截图会先由看图模型写成文字描述再给对话模型"),
        Field("chat_thinking_style", "对话模型的思考参数", "auto", type="choice",
              choices=(("auto", "自动：GLM 用“只有开关”，其它用“分档”"),
                       ("effort", "分档：把思考模式作为 reasoning_effort 原样发送（Gemini / GPT / Muse）"),
                       ("switch", "只有开关：高、中 = 不发参数让模型充分思考（很慢）；低、最少、关闭 = 发 reasoning_effort 关掉思考"),
                       ("never", "从不发送思考参数")),
              help="只有“思考”和“不思考”两种状态的模型（经网关的 GLM：收到任何 reasoning_effort 都几乎不思考，不发才会充分思考）选“只有开关”，"
                   "自动 = 模型名里有 glm 就是它。一键解说各步骤的思考强度、以及下面的思考模式，对它的含义是：高 / 中 = 充分思考，"
                   "低 / 最少 / 关闭 = 不思考；思考比不思考慢 10 到 50 倍，所以默认只有写故事线、写作和规划这类“高”的步骤会思考。"
                   "Gemini、Muse、GPT 这类有分档的模型选“分档”（自动 = 默认），按原来的方式把档位原样发给它，这一项对它们没有影响"),
        Field("think_budget", "思考最长等待（分钟）", 30, type="number",
              help="只对“只有开关”的模型（GLM）：一次思考超过这个时间还没有答案，就停下来改成不思考重问一次（它有时会想 50 分钟以上"
                   "也不出结果）。故事线一般要 20 分钟左右，所以默认 30。0 = 不限制"),
        Field("vision_model", "看图模型", "", placeholder="留空 = 同对话模型",
              help="用于看截帧的多模态模型。对话模型不能看图时必须填，例如 rits/meta-models/Muse-Spark-Open-816B-A42B-NVFP4"),
        Field("vision_base_url", "看图模型 Base URL", "", placeholder="留空 = 同上面的 Base URL",
              help="看图模型在另一个服务商时才填"),
        Field("vision_api_style", "看图模型的接口类型", "chat", type="choice",
              choices=(("chat", "Chat Completions"), ("responses", "Responses")),
              help="只在看图模型有自己的 Base URL 时用；和对话模型在同一个地址时，用上面的接口类型"),
        Field("vision_api_key", "看图模型 API Key", type="secret", placeholder="留空 = 同上面的 API Key",
              env=vision_env),
        Field("vision_thinking_style", "看图模型的思考参数", "auto", type="choice",
              choices=(("auto", "自动：GLM 用“只有开关”，其它用“分档”"),
                       ("effort", "分档：reasoning_effort 原样发送"),
                       ("switch", "只有开关：高、中 = 不发参数让模型充分思考（很慢）；低、最少、关闭 = 发 reasoning_effort 关掉思考"),
                       ("never", "从不发送思考参数"))),
        Field("timeout", "超时（秒）", 120, type="number"),
        Field("stream", "AI 助手流式输出", True, type="bool",
              help="回复边写边显示；接口不支持时会自动改回一次性返回"),
        Field("thinking", "思考模式（thinking）", "high", type="choice",
              choices=(("high", "高 high：想得最仔细，质量最好，回复更慢、更费 token"),
                       ("medium", "中 medium：速度和质量折中"),
                       ("low", "低 low：想得少，回复快"),
                       ("minimal", "最少 minimal：几乎不思考，最快"),
                       ("none", "关闭 none：不思考（部分模型不支持完全关闭）"),
                       ("default", "不指定：用模型 / 接口自己的默认值")),
              help="所有用到大模型的功能（AI 助手、一键解说、调研视频、创建 PPT、PPT 转视频、会议纪要……）共用这一个设置，"
                   "作为 reasoning_effort 发给大模型。保存后下一次调用就生效，不用重启 AICut（正在跑的任务里已发出的请求不变）；"
                   "模型或接口不支持这个参数时会自动忽略。连接测试、素材搜索词翻译这类很小的调用不带它"),
        Field("chat_max_tokens", "AI 助手单次回复上限（token）", 16000, type="number",
              help="很多接口不传这个值时默认只给几百到几千 token，长回复会被截断。回复仍被截断时 AI 会自动接着写；"
                   "接口不接受这个值时会自动改成不传。0 = 不传，用接口默认值"),
        Field("max_parallel", "同时发出的请求数上限（0 = 不限）", 0, type="number",
              help="接口按每分钟 token 数限流时（Azure 的 gpt-6-luna 是 125000 token / 分钟）填一个小数字，例如 3 或 4。"
                   "即使填 0，遇到限流（rate limit）程序也会自动减半同时发出的请求数、等一会儿再重试，正常后再慢慢加回来"),
        Field("price_in", "输入单价（美元 / 100 万 token）", 0, type="number",
              help="填了单价，每集 / 每部电影解说做完会统计用了多少 token、花了多少钱（写在摘要和 report.json 的 llm_usage 里，剧集解说还会合计）。"
                   "只统计对话模型；0 = 不填，只统计 token。例：gpt-6-luna 输入 0.10"),
        Field("price_cached", "缓存输入单价（美元 / 100 万 token）", 0, type="number",
              help="命中缓存的那部分输入的单价。例：gpt-6-luna 0.01"),
        Field("price_out", "输出单价（美元 / 100 万 token）", 0, type="number",
              help="输出（含思考）的单价。例：gpt-6-luna 0.50"),
        Field("long_ctx_tokens", "长请求门槛（输入 token 数）", 0, type="number",
              help="一次请求的输入超过这个数，这一次请求整单（不只是超出的部分）按下面两个倍数计费。0 = 没有加价。例：gpt-6-luna 272000"),
        Field("long_in_mult", "长请求：输入和缓存单价的倍数", 2, type="number",
              help="例：gpt-6-luna 输入 0.10 → 0.20，缓存 0.01 → 0.02，所以是 2"),
        Field("long_out_mult", "长请求：输出单价的倍数", 1.5, type="number",
              help="例：gpt-6-luna 输出 0.50 → 0.75，所以是 1.5"),
    )


def _llm_section(sid: str) -> Section:
    n = PROFILES.index(sid) + 1
    return Section(sid, f"大模型·方案{n}",
                   help=(f"第 {n} 套大模型设置（接口、模型、思考方式都和别的方案分开）。在“大模型·方案1”页最上面的“当前使用的大模型方案”选用它。"
                         if n > 1 else
                         "OpenAI 兼容接口（/chat/completions 或 /responses），用于文案、粗剪决策和画面理解。可以存几套方案，本页最上面一项选用哪一套。"),
                   fields=_llm_fields(n))


SCHEMA: tuple[Section, ...] = (
    _llm_section("llm"),
    _llm_section("llm2"),
    _llm_section("llm3"),
    Section("chat", "AI 助手", help="AICut 里的“AI 助手”面板。", fields=(
        Field("confirm", "执行前确认", "never", type="choice",
              choices=(("never", "不确认，AI 直接做（删除、替换工程、录制、发布也一样；可 Ctrl+Z 撤销的都能撤销）"),
                       ("risky", "删除、替换工程、录制、公开发布前先问我")),
              help="选“不确认”时，要替换当前工程而有未保存修改，会先自动备份到 %LOCALAPPDATA%\\aicut\\backups"),
        Field("max_steps", "单轮最多工具调用次数", 0, type="number",
              help="0 = 不限制。AI 一轮里可以连续调用很多工具，想让它停就点“停止”"),
    )),
    Section("asr", "语音识别", help="生成字幕用。本地 Whisper 使用你已有的 Python 环境和显卡。", fields=(
        Field("engine", "默认引擎", "local", type="choice",
              choices=(("local", "本地 Whisper（GPU）"), ("openai", "OpenAI 兼容 API"))),
        Field("language", "默认语言", "zh", type="choice",
              choices=(("zh", "中文"), ("yue", "粤语"), ("en", "英语"), ("ja", "日语"),
                       ("ko", "韩语"), ("auto", "自动检测"))),
        Field("local_python", "Whisper 的 Python", _detect_whisper_python(), type="path",
              help="装有 faster-whisper 的 python.exe（例如 miniconda3\\python.exe）"),
        Field("local_model", "本地模型", "medium",
              help="tiny / base / small / medium / large-v3 / large-v3-turbo，或模型目录路径。"
                   "4GB 显存建议 medium 或 large-v3-turbo"),
        Field("local_device", "设备", "cuda", type="choice",
              choices=(("cuda", "GPU（CUDA）"), ("cpu", "CPU"))),
        Field("local_compute_type", "计算精度", "int8_float16", type="choice",
              choices=(("int8_float16", "int8_float16（省显存）"), ("float16", "float16"),
                       ("int8", "int8（CPU 推荐）"), ("float32", "float32"))),
        Field("initial_prompt", "提示词", "以下是普通话的句子，使用简体中文和标点。",
              help="引导输出简体中文和标点；可写入专有名词提高准确率"),
        Field("vad_filter", "过滤静音（VAD）", True, type="bool"),
        Field("max_line_chars", "每条字幕最多字数", 18, type="number"),
        Field("openai_base_url", "API Base URL", "", placeholder="留空 = 同大模型"),
        Field("openai_api_key", "API Key", type="secret", placeholder="留空 = 同大模型",
              env=("AICUT_ASR_API_KEY",)),
        Field("openai_model", "API 模型", "whisper-1"),
    )),
    Section("tts", "配音", help="Azure 语音需要在 Azure 门户创建“语音服务”资源，复制密钥和区域。", fields=(
        Field("engine", "默认引擎", "azure", type="choice",
              choices=(("azure", "Azure 语音"), ("openai", "OpenAI 兼容 API"),
                       ("edge", "Edge 在线语音（免费，非官方接口）"))),
        Field("azure_region", "Azure 区域", "", placeholder="例如 eastasia / chinaeast2",
              env=("AZURE_SPEECH_REGION",)),
        Field("azure_key", "Azure 密钥", type="secret", env=("AZURE_SPEECH_KEY",)),
        Field("azure_endpoint", "Azure 自定义地址", "",
              placeholder="通常留空（自动用 https://<区域>.tts.speech.microsoft.com）",
              help="只有 *.tts.speech.* 地址有效；门户里的“终结点”（*.api.cognitive.microsoft.com）不是语音合成地址，会被忽略。中国区区域填 chinaeast2 等即可"),
        Field("azure_voice", "Azure 音色", "zh-CN-XiaoxiaoNeural", type="voice:azure"),
        Field("azure_style", "Azure 情感风格", "", type="style:azure_voice",
              help="只有部分音色支持，选音色后列表会更新"),
        Field("openai_base_url", "API Base URL", "", placeholder="留空 = 同大模型"),
        Field("openai_api_key", "API Key", type="secret", placeholder="留空 = 同大模型",
              env=("AICUT_TTS_API_KEY",)),
        Field("openai_model", "API 模型", "tts-1"),
        Field("openai_voice", "API 音色", "alloy", type="voice:openai"),
        Field("edge_voice", "Edge 音色", "zh-CN-XiaoxiaoNeural", type="voice:edge"),
        Field("rate", "默认语速调整（%）", 0, type="number"),
        Field("sentence_gap_ms", "句间停顿（毫秒）", 200, type="number"),
        Field("voice_convert", "配音后用本地声纹换声（Seed-VC）", False, type="bool",
              help="一键解说 / 主题解说 / 重配解说句：Azure、Edge 等配音生成后，用下面的声纹录音在本机把音色换成你的声音，"
                   "语速和停顿不变。换声在后台和审查、搭时间线并行，但这台电脑上仍会让整个流程多花一些时间（显卡越慢越久）。"
                   "关闭 = 和以前完全一样。需要装好 Seed-VC 的 voicevc 环境（AI 设置 > Muse 视频生成 > 音色统一的 Python）"),
        Field("vc_reference", "声纹录音", "", type="path", placeholder="你自己的一段朗读，20~25 秒；WAV / M4A / MP3 都可以",
              help="只有你一个人的声音、安静无背景音乐和回声、语气平稳的连续朗读（首尾静音会自动去掉，最多用前 25 秒）。"
                   "单声道 WAV，44.1 / 48 kHz 最好。音色以这段为准，语气也会跟着走，所以别选情绪起伏大的片段。"
                   "Azure 音色请选和你同性别的"),
        Field("vc_ref_sec", "参考录音取多长（秒）", 8, type="number",
              help="从声纹录音里挑出说话最满的这么多秒来用。越长越像你，但换声会慢得多（25 秒比 10 秒慢约 3 倍），"
                   "所以默认 8 秒；录了 25 秒也只会用其中最好的 8 秒"),
        Field("vc_steps", "换声步数", 10, type="number",
              help="扩散步数，越大越像越自然、也越慢：8 最快，10 默认，15 更好，30 最细（慢约 3 倍）"),
        Field("vc_max_shift", "换声最多调整音高（半音）", 4, type="number",
              help="把配音的平均音高向你的声音靠拢，最多移动这么多半音。男声配音 + 男声声纹用 4 就够；"
                   "音色性别和你不同时要调大（如 8~12），但音质会变差，建议直接换同性别的 Azure 音色"),
    )),
    Section("subtitle_style", "字幕样式", help="AI 字幕和配音字幕显示在画面上时的样式。颜色格式 #AARRGGBB。", fields=(
        Field("font", "字体", "Microsoft YaHei"),
        Field("size", "字号（像素，0 = 自动）", 0, type="number"),
        Field("color", "文字颜色", "#ffffffff"),
        Field("outline_color", "描边颜色", "#ff000000"),
        Field("outline", "描边粗细", 3, type="number"),
        Field("bg_color", "背景颜色", "#00000000"),
        Field("geometry", "位置区域", "5%/78%:90%x18%", help="x/y:宽x高，按画面百分比"),
    )),
    Section("commentary", "一键解说", help="AI > 一键生成解说 的默认值，每次生成时还可以在对话框里改。", fields=(
        Field("bgm_library", "BGM 曲库目录", _detect_bgm_library(), type="path",
              help="自动选配乐时从这里挑（支持 OpenMontage 的 catalog.json，或任意含音频文件的文件夹）"),
        Field("voice", "默认解说音色（Azure）", "zh-CN-YunxiNeural", type="voice:azure"),
        Field("rate", "解说语速（%）", 22, type="number", help="SOP 基准为 +22%（1.22 倍）"),
        Field("whisper_model", "全片转写模型", "", placeholder="留空 = 同语音识别设置",
              help="整部电影转写较慢：medium 更准，small 更快"),
        Field("bgm_gap_db", "BGM 低于人声（dB）", 17, type="number", help="SOP 目标 14~20 dB"),
        Field("visual_review", "AI 看图审查", True, type="bool",
              help="用视觉模型逐镜核对画面与解说（首/中/尾三帧 + 说话人），对不上的句子自动改写，最多 3 轮"),
        Field("soft_subs", "优先用原片自带的文字字幕当台词", True, type="bool",
              help="mkv / mp4 里如果自带和声音同一种语言的文字字幕（SubRip、ASS 等，不是画在画面上的硬字幕），直接把它当台词：人名和用词准确、有时间，几乎不花时间，也不会像 Whisper 那样在长片后半段整段漏掉；带 SDH 的字幕轨还标出了说话人（如“[莉娜]”）。没有可用的字幕轨、字幕太少、或语言和声音对不上时，仍用 Whisper。不勾选时一律用 Whisper"),
        Field("proofread", "写完后通读校对", True, type="bool",
              help="解说写好、配音之前，让大模型把全篇解说和全片素材（台词、画面描述、故事线）对着通读一遍，找出被后面剧情推翻的结论"
                   "（比如说某人窒息而亡，其实她几秒后又露出头来）、人物对错人、素材里没有的结果，有依据的直接改写，"
                   "原句和新句都标在时间线上。多 1~3 次大模型调用（每次读整部片的素材，思考强度同“写作和规划”）；不勾选时完全按原来的方式"),
        Field("export_gpu", "用 GPU 导出成片", True, type="bool",
              help="电脑上有 NVIDIA 显卡时，导出 MP4 优先用显卡的 NVENC 编码（纯编码速度约是 CPU x264 medium 的 8 倍；"
                   "解码和合成仍用 CPU，整体导出时间实测约缩短一半）；显卡编码打不开或失败时自动改用 CPU。"
                   "没有 NVIDIA 显卡时不受影响。同样码率下 NVENC 的画质略逊于 x264 medium；不勾选时一律用 CPU 的 x264"),
        Field("clarity", "深度解说 / 剧集解说：让没看过的人看懂", True, type="bool",
              help="电影深度解说和剧集解说（不含主题解说）。写完后再做几件事：回忆和现在交错、或几条故事线交叉进行的片子，换线处补一句过渡；"
                   "让大模型当没看过片的观众通读，把看不懂的地方（人物是谁、设定是什么、为什么这么做、时间线跳了）用讲解句补上"
                   "（最多几句，从总句数里扣，时长基本不变）；剧集解说还会记住前几集已经讲清楚的规则、身份、真相和动机"
                   "（存在剧集旁边的 aicut-facts.json），这一集不再重复解释；"
                   "把“旁白道出”“画面显示”这类把素材来源写进解说的句子改成直接讲事。多几次大模型调用；不勾选时完全按原来的方式"),
        Field("subtitle_ocr", "读原片自带字幕（OCR）", False, type="bool",
              help="原片画面上有硬字幕时，把字幕当文字读出来，和语音识别的台词放在一起给大模型看：人名和含义以字幕为准，"
                   "语音识别漏掉的对白也能补回来。用现有的大模型读字幕（整部片约几分钟，可并发），"
                   "没有检测到硬字幕的片子不受影响；不勾选时完全按原来的方式"),
        Field("theme_overview", "主题解说：先做整体介绍", True, type="bool",
              help="主题解说在冷开场之后先用一小段（约占全片句数的 12%）按真实顺序把全片讲什么、人物是谁、结局怎样交代清楚，"
                   "再进入围绕主题角度的细讲和点评，观众不会因为主线之外的剧情被略过而看不懂。核心揭示只点到，留给后面的段落；"
                   "不勾选时按原来的结构（冷开场 → 主线 → 终章）"),
        Field("play_scenes", "高潮留白段", "auto", type="choice",
              choices=(("auto", "自动（按解说实际有多长算，约每 7 分钟一处）"), ("off", "关闭"), ("1", "1 处"), ("2", "2 处"), ("3", "3 处"),
                       ("4", "4 处")),
              help="挑出全片情绪最满的几场戏，解说在这里停下，让原片带着角色自己的声音连续播放（15~40 秒，对白显示成中文字幕，"
                   "配乐关掉）；它前面的最后一句解说负责铺垫，后面的第一句承接。电影解说、剧集解说、主题解说都适用。"
                   "每次生成时也可以用参数 play_scenes 单独指定"),
        Field("quote_per_min", "原声插句：每分钟解说最多几条", 2, type="number",
              help="一集 / 一部电影最多放几条角色自己的声音（原声插句）= 解说实际有多长（分钟）× 这个数，不是你要求的目标时长："
                   "要求 8 分钟、实际写成 15 分钟，就按 15 分钟算。默认 2（约 30 秒一条），范围 0.5~6；"
                   "最终有几条还要看写稿时挑出多少条、哪些听得清、原片里相隔够不够远"),
        Field("play_max_sec", "留白段最长（秒）", 40, type="number", help="一处留白段最长播多少秒（10~90），默认 40"),
        Field("play_min_sec", "留白段最短（秒）", 15, type="number", help="一处留白段至少播多少秒，默认 15"),
        Field("play_gap_sec", "两处留白段至少相隔（秒）", 150, type="number", help="原片里两处留白段之间至少相隔多少秒，默认 150"),
        Field("video_model", "用视频模型看画面（Nemotron）", False, type="bool",
              help="勾选后，没有台词的长段动作戏（打斗、自缢、追逐）、突发事件和致死情节改用视频模型连续观看，比只看截图更不容易漏掉过程；"
                   "不勾选或视频模型不可用时，完全按原来的截图方式。视频模型要和大模型用同一个 Base URL 和密钥，"
                   "每次调用约 10~25 秒（可并发），失败的地方会自动退回截图方式"),
        Field("video_model_name", "视频模型", "nvidia/nemotron-3.5-super-vl-120b-a12b",
              help="接受视频输入的模型 ID（只在勾选上一项时使用）"),
        Field("video_concurrency", "视频模型并发数", 6, type="number", help="同时发给视频模型的请求数，网关限流时调小"),
        Field("face_id", "人脸识别认人", True, type="bool",
              help="电影深度解说和剧集解说：在本地把全片每 2 秒一帧里的人脸找出来、按长相分组（OpenCV，用“Whisper 的 Python”，需装有 "
                   "opencv-python；第一次会下载约 40 MB 的人脸模型），看没有台词的画面时告诉看图模型这一段里是谁，"
                   "解说里就少出现“黑衣男子”“长发女子”。剧集解说会把认出的人脸存在剧集旁边的 aicut-faces.json，下一集直接认得。"
                   "一集约多 2~3 分钟；本地 Python 没有 OpenCV 或下载失败时自动跳过，和不勾选一样"),
        Field("cast_photos", "下载演员照辅助认人（IMDb）", True, type="bool",
              help="从 IMDb 找到这部片 / 这部剧的演员表和演员照（存在视频旁边的 aicut-演员照 文件夹），和片中的人脸比对、给看图模型当参考照。"
                   "片名是中文、IMDb 搜不到时，可以在生成时用参数 imdb_id（如 tt1234567）指定；找不到时自动跳过"),
        Field("think_write", "思考强度：写作和规划", "high", type="choice",
              choices=(("high", "高 high：想得最仔细，质量最好，较慢"), ("medium", "中 medium"), ("low", "低 low：快"),
                       ("minimal", "最少 minimal"), ("default", "跟随 AI 设置 > 大模型 的思考模式")),
              help="全片故事线、大纲和结构规划、整体介绍、各幕 / 各段的解说正文：解说的质量主要在这里定下，建议保持“高”。"
                   "这一项只管解说功能，优先于 AI 设置 > 大模型 里的全局思考模式（全局设成“关闭”时不覆盖）"),
        Field("think_events", "思考强度：事件链提取", "low", type="choice",
              choices=(("high", "高 high"), ("medium", "中 medium"), ("low", "低 low：快"),
                       ("minimal", "最少 minimal"), ("default", "跟随 AI 设置 > 大模型 的思考模式")),
              help="把全片按顺序一块一块读成事件链。只能一块接一块地读（后一块要接上一块的结尾），是最耗时的一步，默认“低”；"
                   "如果发现漏掉重要情节、事件数量明显变少，改回“高”"),
        Field("think_other", "思考强度：核对和润色", "low", type="choice",
              choices=(("high", "高 high"), ("medium", "中 medium"), ("low", "低 low：快"),
                       ("minimal", "最少 minimal"), ("default", "跟随 AI 设置 > 大模型 的思考模式")),
              help="事实核对、死伤情节核实、全篇润色、补衔接事件这类检查型调用：思考得再多也很难多找出问题，默认“低”。"
                   "没有单独设置的调用（看图、读字幕、看图审查等）仍然跟随 AI 设置 > 大模型 的思考模式"),
        Field("gaps_concurrency", "并发：看没有台词的画面", 6, type="number", help="同时发给大模型的请求数（1~16），遇到接口限流就调小"),
        Field("bridge_concurrency", "并发：补事件链的衔接", 2, type="number", help="同时发给大模型的请求数（1~16）"),
        Field("ocr_concurrency", "并发：读原片字幕", 6, type="number", help="同时发给大模型的请求数（1~16）"),
        Field("check_concurrency", "并发：主题解说的事实核对", 4, type="number",
              help="各段互不依赖，可以同时核对（1~16）"),
        Field("tts_concurrency", "并发：合成配音", 4, type="number",
              help="同时合成的句数（1~16）。Azure 在并发过高时可能限流，出现失败就调小"),
        Field("review_rounds", "看图审查轮数", 3, type="number",
              help="每一轮先看图；前面的轮次里发现对不上的句子会改写或换画面并重新配音，最后一轮只复查、不再修改"
                   "（所以 3 轮 = 两次修正机会，2 轮 = 一次）。默认 3；改成 2 更快，但遗留的对不上的句子会多（1~3）"),
        Field("asr_check", "配音回听", True, type="bool",
              help="合成后用本地 Whisper 把每句配音再听一遍，数字、人名、多音字读错的句子自动改写重配"),
        Field("hardsub", "原片自带字幕", "auto", type="choice",
              choices=(("auto", "自动检测并遮挡，解说字幕放在原字幕位置"), ("off", "不处理"))),
    )),
    Section("anim", "一键动画视频", help="AI > 小视频 > 一键生成动画视频 的设置。", fields=(
        Field("think", "思考强度（大模型）", "high", type="choice",
              choices=(("high", "高 high：想得最仔细，分镜和镜头设计质量最好，较慢"), ("medium", "中 medium"),
                       ("low", "低 low：快"), ("minimal", "最少 minimal"),
                       ("default", "跟随 AI 设置 > 大模型 的思考模式")),
              help="写解说词和分镜、AI 设计镜头、看截图审片都用这个强度：动画的好坏主要看大模型想得多仔细，建议保持“高”。"
                   "这一项只管动画视频，优先于 AI 设置 > 大模型 里的全局思考模式（全局设成“关闭”时不覆盖）"),
        Field("plan_jobs", "并发：长片同时写几段分镜", 3, type="number",
              help="时长选“不限制”时资料会分成很多段，同时发给大模型的请求数（1~8），遇到接口限流就调小"),
        Field("tts_jobs", "并发：同时合成几句配音", 4, type="number", help="长片有成百上千句，同时合成的句数（1~8）"),
        Field("render_jobs", "并发：同时渲染几个镜头", 2, type="number",
              help="逐镜头渲染时同时开几个 HyperFrames（1~6）。每个会占满一部分 CPU，电脑配置好可以调大"),
        Field("output_dir", "输出文件夹", "", type="path", placeholder="留空 = 视频\\AICut动画视频",
              help="每个动画视频在这里建一个文件夹，放工程、成片、分镜和每个镜头的 HyperFrames 工程"),
    )),
    Section("resvideo", "调研视频", help="AI > 调研视频 的速度和素材覆盖。并发数越大越快，但大模型接口、YouTube 都可能限流"
            "（出现 429 或下载失败变多就调小）。", fields=(
        Field("rv_max_videos", "最多分析几个 YouTube 视频", 40, type="number",
              help="整个任务里最多逐镜头检查多少个视频（6~80）。有段落配不上合适的画面时，会继续换搜索词、再挑视频检查，"
                   "直到配上或用完这个数量。越大找到对应画面的机会越多，也越耗时"),
        Field("rv_rounds", "补找素材最多几轮", 3, type="number",
              help="第 1 轮按文案挑视频；之后每一轮只针对还配不上的段落换搜索词、从没挑过的候选里再挑（1~5）"),
        Field("rv_search_concurrency", "并发：搜索", 6, type="number", help="同时进行的 YouTube 搜索数（1~16）"),
        Field("rv_download_concurrency", "并发：下载", 4, type="number", help="同时下载的视频数（1~16），包括预览和正式素材"),
        Field("rv_vision_concurrency", "并发：看镜头", 6, type="number", help="同时发给视觉模型的请求数（1~16）"),
        Field("rv_build_concurrency", "并发：处理每段素材", 6, type="number",
              help="同时处理的段落数（1~16）：下载、剪辑、素材库补镜头"),
        Field("rv_tts_concurrency", "并发：配音", 4, type="number", help="同时合成的段落数（1~16）"),
    )),
    Section("stock", "在线素材", help="在线搜索免费视频、图片、配乐和音效（AI 助手的 search_stock / add_stock）。"
            "key 都是免费申请的：Pexels https://www.pexels.com/api/ 、Pixabay https://pixabay.com/api/docs/ 、"
            "Freesound https://freesound.org/apiv2/apply/ 、Jamendo https://devportal.jamendo.com 。", fields=(
        Field("pexels_key", "Pexels API Key", type="secret", env=("PEXELS_API_KEY",),
              help="视频、图片"),
        Field("pixabay_key", "Pixabay API Key", type="secret", env=("PIXABAY_API_KEY",),
              help="视频、图片"),
        Field("freesound_key", "Freesound API Key", type="secret", env=("FREESOUND_API_KEY",),
              help="音效、短音乐（下载的是 Freesound 提供的高品质 MP3 预览版）"),
        Field("jamendo_client_id", "Jamendo Client ID", type="secret", env=("JAMENDO_CLIENT_ID",),
              help="整首配乐（https://devportal.jamendo.com 建 app 得到；只需要 Client ID）"),
        Field("library", "素材库目录", "", type="path",
              placeholder="留空 = %LOCALAPPDATA%\\aicut\\stock",
              help="下载的素材放在这里（按 视频 / 图片 / 配乐 / 音效 分文件夹，每个文件旁边有来源和授权说明）"),
    )),
    Section("recorder", "录音录屏", help="AI > 录制：录音、录屏（含麦克风和电脑播放的声音），再用本地 GPU 转写、AI 总结。", fields=(
        Field("output_dir", "保存位置", "", type="path", placeholder="留空 = 视频\\AICut录制",
              help="每次录制一个子文件夹：成片、转写、纪要都在里面"),
        Field("fps", "录屏帧率", 15, type="number", help="会议 / 操作演示 15 帧够用，文件小；动画演示可以调到 30"),
        Field("max_width", "录屏最大宽度", 1920, type="number",
              help="屏幕比这个宽就缩小（2K / 4K 屏建议 1920）；0 = 不缩小"),
        Field("audio_format", "录音格式", "m4a", type="choice",
              choices=(("m4a", "m4a（AAC，小）"), ("mp3", "mp3"), ("wav", "wav（无损，大）"))),
        Field("meeting_prompt", "转写提示词",
              "以下是普通话的会议录音，中间夹杂少量英文单词和术语，英文保持原文，使用简体中文。", type="string",
              help="给 Whisper 的提示：写上常出现的人名、项目名、英文术语能提高识别率"),
    )),
    Section("muse", "Muse 视频生成", help="AI > Muse 视频生成：通过 muse.ai 网页（Meta Muse）生成 10 秒带声音的视频片段。"
            "每发一条提示词消耗一次生成额度；Muse 只对美国和加拿大开放，需要先用“登录 Muse”登录。", fields=(
        Field("profile_dir", "浏览器登录资料", "", type="path", placeholder="留空 = %USERPROFILE%\\.muse_ai_profile",
              help="和 Kiro 的 muse-video-orchestrator skill 共用；同一时间只能有一个程序在用"),
        Field("timeout", "每段最长等待（秒）", 900, type="number", help="Muse 一般 1 到 3 分钟出一段"),
        Field("output_dir", "短剧 / 广告保存位置", "", type="path", placeholder="留空 = 视频\\AICut短剧"),
        Field("max_clips", "一次最多生成几段", 12, type="number", help="防止一次用掉太多额度"),
        Field("voicevc_python", "音色统一的 Python", "", type="path",
              placeholder="留空 = %USERPROFILE%\\miniconda3\\envs\\voicevc\\python.exe",
              help="可选：Seed-VC 换声用的环境（torch + seed-vc，约 2 GB）；没有就不能用“统一角色音色”"),
    )),
    Section("ppt", "创建 PPT", help="AI > 创建 PPT：输入调研材料或大纲，AI 扩写、规划、逐页设计 IBM 风格的可编辑 PPT（带讲稿）。"
            "用 ppt-master 的 Quick 流程质检和导出，用 ibm-ppt-style-skill 的配色和 logo。", fields=(
        Field("model", "写 PPT 的模型", "", placeholder="留空 = 大模型里的对话模型",
              help="每页的 SVG 由它来写，PPT 好不好看主要看它；有更强的模型（Claude / GPT / Gemini Pro）就填在这里"),
        Field("vision_model", "看图检查的模型", "", placeholder="留空 = 大模型里的视觉模型或对话模型"),
        Field("python", "运行 ppt-master 的 Python", "", type="path",
              placeholder="留空 = 自动找装了 python-pptx 的 Python（如 miniconda）"),
        Field("ppt_master_dir", "ppt-master 目录", "", type="path",
              placeholder="留空 = %USERPROFILE%\\.kiro\\skills\\ppt-master-new",
              help="要用 4.x 新版（有 Quick 模式）"),
        Field("ibm_style_dir", "ibm-ppt-style-skill 目录", "", type="path",
              placeholder="留空 = %USERPROFILE%\\.kiro\\skills\\ibm-ppt-style-skill"),
        Field("humanizer_dir", "humanizer-zh 目录", "", type="path",
              placeholder="留空 = %USERPROFILE%\\.kiro\\skills\\humanizer-zh"),
        Field("tavily_key", "Tavily API Key", type="secret", env=("TAVILY_API_KEY",),
              help="联网调研用（https://tavily.com）；不填就只用模型自己的知识，事实写进核对清单"),
        Field("output_dir", "保存位置", "", type="path", placeholder="留空 = 文档\\AICut PPT"),
        Field("parallel", "同时写几页", 3, type="number", help="前两页按顺序写（定风格），其余并行"),
    )),
    Section("tools", "工具", fields=(
        Field("ffmpeg", "ffmpeg 路径", "", type="path", placeholder="留空 = 自动查找"),
        Field("work_dir", "临时文件目录", "", type="path",
              placeholder="留空 = %LOCALAPPDATA%\\aicut\\work"),
    )),
)

_SECTIONS = {s.id: s for s in SCHEMA}
_PLAN_ONLY = ("profile", "name")    # keys of the llm section that belong to the section itself, not to the plan in use


def _field_default(section: str, key: str) -> Any:
    return next((f.default for f in _SECTIONS[section].fields if f.key == key), "")


def config_dir() -> Path:
    override = os.environ.get("AICUT_CONFIG_DIR")
    if override:
        return Path(override)
    return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "aicut"


def config_path() -> Path:
    return config_dir() / "config.toml"


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(int(value)) if float(value).is_integer() else repr(float(value))
    # JSON string escapes are valid TOML basic-string escapes.
    return json.dumps(str(value), ensure_ascii=False)


class Config:
    """Thread-safe view of config.toml with schema defaults and env fallbacks."""

    def __init__(self, path: Path | None = None):
        self.path = path or config_path()
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        with self._lock:
            if self.path.exists():
                self._data = tomllib.loads(self.path.read_text(encoding="utf-8"))
            else:
                self._data = {}
        if not self.path.exists():
            self.save()

    def active_llm(self) -> str:
        """The section of the 大模型方案 in use (the file only: a plan is chosen on purpose, not through an environment variable)."""
        v = self._data.get("llm", {}).get("profile")
        return v if v in PROFILES else "llm"

    def get(self, section: str, key: str) -> Any:
        if section == "llm" and key not in _PLAN_ONLY:
            section = self.active_llm()      # every caller reads ("llm", ...): the plan in use answers
        fld = next(f for f in _SECTIONS[section].fields if f.key == key)
        value = self._data.get(section, {}).get(key)
        if value not in (None, ""):
            return value
        for name in fld.env:
            if os.environ.get(name):
                return os.environ[name]
        return fld.default if value is None else value

    def has_value(self, section: str, key: str) -> bool:
        return bool(self.get(section, key))

    def update(self, changes: dict[str, dict[str, Any]]) -> None:
        with self._lock:
            for sid, values in changes.items():
                if sid not in _SECTIONS:
                    raise KeyError(f"unknown config section '{sid}'")
                known = {f.key: f for f in _SECTIONS[sid].fields}
                for key, value in values.items():
                    if key not in known:
                        raise KeyError(f"unknown config key '{sid}.{key}'")
                    if known[key].type == "number" and value not in ("", None):
                        value = float(value)
                        value = int(value) if value.is_integer() else value
                    self._data.setdefault(sid, {})[key] = value
        self.save()

    def save(self) -> None:
        lines = ["# AICut 配置文件。也可以在 Shotcut 菜单 AI > AI 设置 中修改。",
                 "# 密钥留空时会读取对应的环境变量（见各项注释）。", ""]
        with self._lock:
            for section in SCHEMA:
                lines.append(f"# ---- {section.title} ----")
                if section.help:
                    lines.append(f"# {section.help}")
                lines.append(f"[{section.id}]")
                for f in section.fields:
                    comment = f.label
                    if f.help:
                        comment += f"：{f.help}"
                    if f.choices:
                        comment += "（可选：" + " / ".join(v for v, _ in f.choices) + "）"
                    if f.env:
                        comment += "（环境变量：" + " / ".join(f.env) + "）"
                    lines.append(f"# {comment}")
                    value = self._data.get(section.id, {}).get(f.key)
                    if value is None:
                        value = "" if f.type == "secret" else f.default
                    lines.append(f"{f.key} = {_toml_value(value)}")
                known = {f.key for f in section.fields}
                extra = {k: v for k, v in self._data.get(section.id, {}).items() if k not in known and not isinstance(v, dict)}
                if extra:
                    lines.append("# ---- 这个版本的 AICut 不认识的设置，原样保留 ----")
                    lines.extend(f"{k} = {_toml_value(v)}" for k, v in extra.items())
                lines.append("")
            for sid, vals in self._data.items():
                if sid in _SECTIONS or not isinstance(vals, dict):
                    continue
                lines.append(f"# ---- {sid}：这个版本的 AICut 不认识的设置，原样保留 ----")
                lines.append(f"[{sid}]")
                lines.extend(f"{k} = {_toml_value(v)}" for k, v in vals.items() if not isinstance(v, dict))
                lines.append("")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8")
        os.replace(tmp, self.path)

    def plan_label(self, sid: str) -> str:
        """"方案 1 · rits/zai-org/glm-5-3" for the chooser of the 大模型方案."""
        data = self._data.get(sid, {})
        name = str(data.get("name") or f"方案 {PROFILES.index(sid) + 1}")
        model = str(data.get("chat_model") or _field_default(sid, "chat_model") or "")
        return f"{name} · {model}" if model else name

    def schema(self) -> dict[str, Any]:
        """Schema with current values for the settings dialog; secrets are never returned."""
        sections = []
        for s in SCHEMA:
            fields = []
            for f in s.fields:
                item: dict[str, Any] = {"key": f.key, "label": f.label, "type": f.type,
                                        "help": f.help, "placeholder": f.placeholder}
                if f.choices:
                    item["choices"] = [{"value": v, "label": label} for v, label in f.choices]
                if s.id == "llm" and f.key == "profile":
                    item["choices"] = [{"value": sid, "label": self.plan_label(sid)} for sid in PROFILES]
                if f.type == "secret":
                    item["has_value"] = self.has_value(s.id, f.key)
                else:
                    raw = self._data.get(s.id, {}).get(f.key)
                    item["value"] = f.default if raw is None else raw
                fields.append(item)
            sections.append({"id": s.id, "title": s.title, "help": s.help, "fields": fields})
        return {"path": str(self.path), "sections": sections}


def work_dir(cfg: Config) -> Path:
    custom = cfg.get("tools", "work_dir")
    base = Path(custom) if custom else Path(
        os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "work"
    base.mkdir(parents=True, exist_ok=True)
    return base
