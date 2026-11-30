"""End-to-end AI operations on the open AICut project.

Each pipeline is ``async def name(ctx, cfg, sc, **params) -> dict`` and returns a
dict with at least a human-readable ``summary`` (shown in Shotcut's message box).
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .ai import asr, tts
from .ai.audio import concat_wavs, find_ffmpeg
from .ai.llm import OpenAICompat
from .client import ShotcutClient
from . import logs
from .config import Config, work_dir
from .subtitles import ISO639_2, segments_to_cues, split_sentences, to_srt
from .tasks import TaskContext

log = logging.getLogger("aicut.pipelines")


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


async def _media_dir(cfg: Config, sc: ShotcutClient, kind: str) -> Path:
    """Generated media goes next to the project (so it travels with it) when saved."""
    info = await sc.call("project.info")
    project = info.get("file") or ""
    base = Path(project).parent / "aicut-media" if project else work_dir(cfg)
    out = base / f"{kind}-{_stamp()}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def subtitle_style(cfg: Config) -> dict[str, Any]:
    style = {k: cfg.get("subtitle_style", k)
             for k in ("font", "color", "outline_color", "outline", "bg_color", "geometry")}
    size = int(cfg.get("subtitle_style", "size") or 0)
    if size > 0:
        style["size"] = size
    style["outline"] = int(style["outline"])
    return style


async def wait_export(ctx: TaskContext, sc: ShotcutClient, job: int, lo: float, hi: float,
                      label: str) -> dict[str, Any]:
    try:
        while True:
            st = await sc.call("export.status", job=job)
            if st["state"] == "done":
                return st
            if st["state"] in ("failed", "cancelled"):
                raise RuntimeError(f"{label}失败：{st.get('log', st['state'])[-600:]}")
            ctx.progress(lo + (hi - lo) * st["percent"] / 100.0, f"{label}… {st['percent']}%")
            await asyncio.sleep(0.5)
    except asyncio.CancelledError:
        try:
            await sc.call("export.cancel", job=job)
        finally:
            raise


async def _require_timeline(sc: ShotcutClient) -> dict[str, Any]:
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    if not state["tracks"] or not state.get("duration", {}).get("frames"):
        raise RuntimeError("时间线是空的：请先放入视频或音频")
    return state


# ---------------------------------------------------------------------------

async def auto_subtitle(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *,
                        engine: str | None = None, language: str | None = None,
                        track_name: str | None = None, burn_in: bool = True,
                        tracks: list[int] | None = None) -> dict[str, Any]:
    """Timeline audio -> speech recognition -> new subtitle track (+ shown on video)."""
    await _require_timeline(sc)
    t0 = time.time()
    work = work_dir(cfg) / f"subtitle-{_stamp()}"
    work.mkdir(parents=True, exist_ok=True)
    wav = work / "audio.wav"
    params: dict[str, Any] = {"path": str(wav), "kind": "audio", "ar": 16000, "ac": 1}
    if tracks:
        params["tracks"] = tracks
    ctx.progress(0, "导出时间线音频…")
    job = await sc.call("export.start", params)
    await wait_export(ctx, sc, job["job"], 0, 10, "导出时间线音频")

    def on_progress(p: float, msg: str) -> None:
        ctx.progress(-1 if p < 0 else 10 + 0.85 * p, msg)

    result = await asr.transcribe(cfg, wav, engine, language, on_progress)
    cues = segments_to_cues(result["segments"], float(cfg.get("asr", "max_line_chars") or 18))
    if not cues:
        raise RuntimeError("没有识别到语音（时间线音频是静音，或语言设置不对）")
    srt = work / "subtitles.srt"
    srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")

    ctx.progress(96, "导入字幕轨…")
    lang = language or cfg.get("asr", "language")
    if lang == "auto":
        lang = result.get("language") or "und"
    imported = await sc.call("subtitles.import", path=str(srt), name=track_name or "AI 字幕",
                             language=ISO639_2.get(lang, "und"))
    if burn_in:
        await sc.call("subtitles.burn_in", name=imported["name"], **subtitle_style(cfg))
    preview = "\n".join(f"{c['start']:6.1f}s  {c['text']}" for c in cues[:5])
    return {
        "summary": (f"识别完成：{len(cues)} 条字幕，已导入字幕轨“{imported['name']}”"
                    f"{'并显示在画面上' if burn_in else ''}。\n"
                    f"引擎：{result.get('device', engine)}，用时 {time.time() - t0:.0f} 秒。\n\n{preview}"),
        "track": imported["name"], "items": len(cues), "srt": str(srt),
        "language": lang, "engine": result.get("device"),
        "cues": [{"start": round(c["start"], 2), "end": round(c["end"], 2), "text": c["text"]}
                 for c in cues[:200]],
    }


async def _free_audio_track(sc: ShotcutClient, start: float, end: float) -> int:
    state = await sc.call("timeline.state", blanks=False, verbose=False)
    for t in state["tracks"]:
        if t["type"] != "audio":
            continue
        if all(c["end"]["sec"] <= start or c["start"]["sec"] >= end for c in t["clips"]):
            return t["index"]
    added = await sc.call("timeline.add_track", type="audio")
    return added["track"]


async def voiceover(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, text: str,
                    engine: str | None = None, voice: str | None = None, rate: float | None = None,
                    style: str | None = None, position_sec: float | None = None, subtitles: bool = True,
                    burn_in: bool = True, track_name: str | None = None) -> dict[str, Any]:
    """Script -> TTS per sentence -> one WAV on a free audio track (+ matching subtitles)."""
    await _require_timeline(sc)
    sentences = split_sentences(text)
    if not sentences:
        raise RuntimeError("文案是空的")
    engine = engine or cfg.get("tts", "engine")
    voice = voice or tts.default_voice(cfg, engine)
    rate = float(cfg.get("tts", "rate") or 0) if rate is None else float(rate)
    if position_sec is None:
        position_sec = (await sc.call("project.info"))["position"]["sec"]

    out_dir = await _media_dir(cfg, sc, "voiceover")
    parts: list[Path] = []
    for i, sentence in enumerate(sentences):
        ctx.progress(i * 80.0 / len(sentences), f"合成第 {i + 1}/{len(sentences)} 句（{engine} / {voice}）…")
        parts.append(await tts.synthesize_to_wav(cfg, engine, sentence, voice, rate,
                                                 out_dir / f"s{i:03d}.wav", style))
    wav = out_dir / "voiceover.wav"
    spans = concat_wavs(parts, wav, int(cfg.get("tts", "sentence_gap_ms") or 0))
    for p in parts:
        p.unlink(missing_ok=True)
    duration = spans[-1][1]

    ctx.progress(85, "放到音频轨…")
    track = await _free_audio_track(sc, position_sec, position_sec + duration)
    clip = await sc.call("timeline.insert", path=str(wav), track=track,
                         position_sec=position_sec, mode="overwrite")
    result: dict[str, Any] = {"audio": str(wav), "track": track, "clip_uuid": clip.get("uuid"),
                              "start_sec": round(position_sec, 2), "duration_sec": round(duration, 2),
                              "sentences": len(sentences), "engine": engine, "voice": voice}
    if subtitles:
        cues = segments_to_cues([{"start": s, "end": e, "text": t} for (s, e), t in zip(spans, sentences)],
                                float(cfg.get("asr", "max_line_chars") or 18))
        srt = out_dir / "voiceover.srt"
        srt.write_text(to_srt(cues, offset=position_sec), encoding="utf-8", newline="\n")
        lang = "chi" if voice.lower().startswith("zh") else "und"
        imported = await sc.call("subtitles.import", path=str(srt), name=track_name or "配音字幕", language=lang)
        if burn_in:
            await sc.call("subtitles.burn_in", name=imported["name"], **subtitle_style(cfg))
        result.update(subtitle_track=imported["name"], subtitle_items=len(cues), srt=str(srt))
    result["summary"] = (f"配音完成：{len(sentences)} 句，{duration:.1f} 秒，放在音频轨 {track}，"
                         f"从 {position_sec:.1f} 秒开始（{engine} / {voice}）。"
                         + (f"\n字幕轨“{result['subtitle_track']}”：{result['subtitle_items']} 条。"
                            if subtitles else ""))
    return result


async def export_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, path: str,
                       **options: Any) -> dict[str, Any]:
    """options: vcodec ("auto" or none = the GPU when there is one, else x264; or a codec of ffmpeg's: exactly that one),
    crf (x264 / x265 only), width, height."""
    await _require_timeline(sc)
    t0 = time.time()
    options = {k: v for k, v in options.items() if v is not None}
    vcodec = str(options.pop("vcodec", "auto") or "auto")
    if vcodec == "auto":
        cpu = {"crf": options.pop("crf")} if "crf" in options else None
        options.pop("crf", None)
        job = await start_export(sc, Path(path), cfg, cpu=cpu, **options)
        how = "GPU（NVENC）" if job in _gpu_jobs else "CPU（x264）"
        st, how = await _wait_with_cpu_retry(ctx, sc, job, 0, 100, "导出视频", how)
    else:
        job = (await sc.call("export.start", {"path": path, "kind": "video", "vcodec": vcodec, **options}))["job"]
        st = await wait_export(ctx, sc, job, 0, 100, "导出视频")
        how = vcodec
    size = st.get("size_bytes", 0) / 1024 / 1024
    return {"summary": f"导出完成：{st['path']}（{size:.1f} MB，用时 {time.time() - t0:.0f} 秒，{how}）",
            "path": st["path"], "size_mb": round(size, 1)}


# The timeline is rendered by Shotcut's melt, and its default is the CPU: x264, preset medium, crf 20, which on a laptop runs at
# about 1.5 times the speed of the film (a 22 minute commentary took a quarter of an hour). With an NVIDIA GPU the encoding
# goes to NVENC (the same settings Shotcut's own "hardware encoder" export uses: rate control vbr, constant quality), which
# renders the same film at 12 times the speed on the same machine; decoding the pictures stays on the CPU.
GPU_EXPORT: dict[str, Any] = {"vcodec": "h264_nvenc", "options": {"rc": "vbr", "cq": 24, "preset": "p5"}}
GPU_PROBE_SEC = 10.0      # an encoder that cannot be opened makes the job fail within this long
_gpu_jobs: dict[int, dict[str, Any]] = {}   # export job -> the parameters to render it again on the CPU


def gpu_export_wanted(cfg: Config | None = None) -> bool:
    """The GPU is tried first whenever there is an NVIDIA GPU (its driver is installed), unless the setting 一键解说 > 用 GPU
    导出成片 is switched off. Whether Shotcut's encoder library can use it is found out by trying: see start_export."""
    if cfg is not None:
        try:
            v = cfg.get("commentary", "export_gpu")
        except (AttributeError, KeyError, StopIteration):
            v = None
        if v is not None and not bool(v):
            return False
    return shutil.which("nvidia-smi") is not None


async def _gpu_export_running(sc: ShotcutClient, job: int) -> bool:
    """False when the job fails at its start (the encoder could not be opened); True once it is rendering."""
    t0 = time.time()
    while time.time() - t0 < GPU_PROBE_SEC:
        st = await sc.call("export.status", job=job)
        if st["state"] == "failed":
            return False
        if st["state"] == "done" or st.get("percent", 0) > 0:
            return True
        await asyncio.sleep(0.5)
    return True


async def start_export(sc: ShotcutClient, video: Path, cfg: Config | None = None, *, cpu: dict[str, Any] | None = None,
                       **common: Any) -> int:
    """Starts rendering the timeline to an MP4 and returns at once with the job. Shotcut renders a copy of the timeline,
    so the project may be replaced while the job runs. On the GPU when there is one (see GPU_EXPORT), else, or when the GPU
    encoder cannot be opened, on the CPU. common: parameters of both (width, height); cpu: only of the CPU (crf)."""
    cpu_params = {"path": str(video), "kind": "video", **common, **(cpu or {})}
    if gpu_export_wanted(cfg):
        try:
            job = await sc.call("export.start", {"path": str(video), "kind": "video", **common, **GPU_EXPORT})
            jid = int(job["job"])
            if await _gpu_export_running(sc, jid):
                _gpu_jobs[jid] = cpu_params
                log.info("export of %s: GPU (%s)", video.name, GPU_EXPORT["vcodec"])
                return jid
            log.warning("the GPU export of %s did not start, rendering on the CPU", video.name)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - the CPU renders it
            log.warning("the GPU export of %s could not be started (%s), rendering on the CPU", video.name, e)
    job = await sc.call("export.start", cpu_params)
    return int(job["job"])


async def retry_on_cpu(sc: ShotcutClient, job: int) -> int | None:
    """A job that was rendered on the GPU and failed is rendered again on the CPU: its new job, None for any other job."""
    params = _gpu_jobs.pop(job, None)
    if params is None:
        return None
    log.warning("the GPU export %s failed, rendering %s again on the CPU", job, Path(params["path"]).name)
    return int((await sc.call("export.start", params))["job"])


async def _wait_with_cpu_retry(ctx: TaskContext, sc: ShotcutClient, job: int, lo: float, hi: float, label: str,
                               how: str) -> tuple[dict[str, Any], str]:
    """wait_export, and when a GPU render fails, the same render on the CPU. -> (state, "GPU（NVENC）" | "CPU（x264）")"""
    try:
        st = await wait_export(ctx, sc, job, lo, hi, label)
        _gpu_jobs.pop(job, None)
        return st, how
    except RuntimeError:
        again = await retry_on_cpu(sc, job)
        if again is None:
            raise
        st = await wait_export(ctx, sc, again, lo, hi, label + "（GPU 失败，改用 CPU）")
        return st, "CPU（x264，GPU 失败后重做）"


def export_failed_line(video: Path, e: Exception | str) -> str:
    log.warning("export of %s failed: %s", video, e)
    return f"导出成片失败：{str(e)[:300]}（工程已保存，可以用 AI > 快速导出 MP4 再试）"


def export_done_line(st: dict[str, Any], seconds: float, how: str = "") -> str:
    size = st.get("size_bytes", 0) / 1024 / 1024
    return f"成片已导出：{st['path']}（{size:.1f} MB，导出用时 {seconds:.0f} 秒{'，' + how if how else ''}）"


async def export_result(ctx: TaskContext, sc: ShotcutClient, video: Path, lo: float, hi: float,
                        cfg: Config | None = None) -> tuple[str | None, str]:
    """Last step of the one-click generators: render the new timeline to an MP4.
    Returns (path or None, one line for the summary). A failed export does not fail the task:
    the project is already saved and can be exported again by hand."""
    t0 = time.time()
    try:
        job = await start_export(sc, video, cfg)
        how = "GPU（NVENC）" if job in _gpu_jobs else "CPU（x264）"
        st, how = await _wait_with_cpu_retry(ctx, sc, job, lo, hi, "导出成片 MP4", how)
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - reported in the summary
        return None, export_failed_line(video, e)
    return st["path"], export_done_line(st, time.time() - t0, how)


async def _check(name: str, coro) -> str:
    try:
        detail = await asyncio.wait_for(coro, 40)
        return f"[正常] {name}：{detail}"
    except asyncio.TimeoutError:
        return f"[失败] {name}：超时"
    except Exception as e:
        msg = str(e)
        tag = "未配置" if msg.startswith("未配置") or "未找到" in msg else "失败"
        return f"[{tag}] {name}：{msg[:300]}"


def _probe_image() -> dict[str, Any]:
    """A 64x64 red PNG (no imaging library needed) for the 看图模型 check."""
    import base64
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)

    raw = b"".join(b"\x00" + b"\xdc\x14\x14" * 64 for _ in range(64))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


async def test_services(ctx: TaskContext, cfg: Config, sc: ShotcutClient) -> dict[str, Any]:
    async def shotcut():
        ping = await sc.call("system.ping")
        return f"Shotcut {ping['version']}，pid {ping['pid']}"

    async def ffmpeg():
        exe, env = find_ffmpeg(cfg)
        proc = await asyncio.create_subprocess_exec(exe, "-version", stdout=asyncio.subprocess.PIPE,
                                                    env=env, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out, _ = await proc.communicate()
        return out.decode("utf-8", "replace").splitlines()[0][:60]

    async def whisper():
        py = cfg.get("asr", "local_python")
        if not py or not Path(py).exists():
            raise RuntimeError("未找到 Whisper 的 Python")
        code = ("import torch, ctranslate2, faster_whisper;"
                "print(faster_whisper.__version__, ctranslate2.get_cuda_device_count(),"
                " torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'CPU')")
        proc = await asyncio.create_subprocess_exec(py, "-c", code, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE,
                                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out, err = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(err.decode("utf-8", "replace").strip().splitlines()[-1])
        ver, gpus, name = out.decode().strip().split(" ", 2)
        return (f"faster-whisper {ver}，{name}，模型 {cfg.get('asr', 'local_model')}"
                f"（{cfg.get('asr', 'local_device')}/{cfg.get('asr', 'local_compute_type')}）")

    async def llm():
        # room for a model that thinks a little even when told not to (Muse): 5 tokens came back empty
        async with OpenAICompat(cfg, "llm") as api:
            reply = await api.chat([{"role": "user", "content": "回复“好”"}],
                                   cfg.get("llm", "chat_model"), max_tokens=800, thinking=False)
        from . import llmcall
        return (f"{cfg.plan_label(cfg.active_llm())}（{llmcall.api_style(cfg)}），{api.base}，{cfg.get('llm', 'chat_model')} "
                f"回复：{reply.strip()[:20]}")

    async def vision():
        from . import llmcall
        model = cfg.get("llm", "vision_model") or cfg.get("llm", "chat_model")
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "这张图主要是什么颜色？用一个词回答"}, _probe_image()]}]
        async with OpenAICompat(cfg, "llm") as api:
            reply = await api.chat(messages, model, max_tokens=800, thinking=False)
        who = llmcall.route(cfg, {"model": model, "messages": messages}).model  # after a refusal (自动): the 看图模型
        return f"{who} 回复：{reply.strip()[:20]}"

    async def azure():
        voices = await tts.azure_voices(cfg)
        zh = sum(1 for v in voices if v.get("Locale", "").startswith("zh"))
        return f"{len(voices)} 个音色（中文 {zh} 个），默认 {cfg.get('tts', 'azure_voice')}"

    async def edge():
        import edge_tts
        voices = await edge_tts.list_voices()
        return f"{len(voices)} 个音色"

    lines = []
    checks = [("Shotcut 遥控接口", shotcut()), ("ffmpeg", ffmpeg()), ("本地 Whisper", whisper()),
              ("大模型 API", llm()), ("看图模型", vision()), ("Azure 语音", azure()), ("Edge 在线语音", edge())]
    for i, (name, coro) in enumerate(checks):
        ctx.progress(i * 100 / len(checks), f"检查 {name}…")
        lines.append(await _check(name, coro))
    lines.append(f"\n配置文件：{cfg.path}")
    return {"summary": "\n".join(lines), "checks": lines}


async def commentary(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .commentary.pipeline import make_commentary

    return await make_commentary(ctx, cfg, sc, **params)


async def commentary_theme(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .commentary.theme import make_theme_commentary

    return await make_theme_commentary(ctx, cfg, sc, **params)


async def commentary_series(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .commentary.series import make_series

    return await make_series(ctx, cfg, sc, **params)


async def merge_series(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, **params: Any) -> dict[str, Any]:
    from .commentary.merge import merge_series as run

    return await run(ctx, cfg, sc, **params)


async def photo_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .photovideo import make_photo_video

    return await make_photo_video(ctx, cfg, sc, **params)


async def quality_check(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .qc import check_video

    return await check_video(ctx, cfg, sc, **params)


async def photo_effect(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .photoeffect import make_photo_effect

    return await make_photo_effect(ctx, cfg, sc, **params)


async def commentary_revoice(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .commentary.revoice import revoice

    return await revoice(ctx, cfg, sc, **params)


async def commentary_voice(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .commentary.voicechange import change_voice
    return await change_voice(ctx, cfg, sc, **params)


async def rough_cut(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .roughcut import rough_cut as run

    return await run(ctx, cfg, sc, **params)


async def short_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .shortvideo import make_short_video

    return await make_short_video(ctx, cfg, sc, **params)


async def publish_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .publish import publish_video as run

    return await run(ctx, cfg, sc, **params)


async def publish_login(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .publish import login_task

    return await login_task(ctx, cfg, sc, **params)


async def youtube_dub(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .ytdub import youtube_dub as run

    return await run(ctx, cfg, sc, **params)


async def meeting_notes(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, *, summarize: bool = True,
                        **params: Any) -> dict[str, Any]:
    from .meeting import run

    return await run(ctx, cfg, sc, summarize_it=summarize, **params)


async def ppt_script(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, **params: Any) -> dict[str, Any]:
    from .pptvideo import ppt_script as run

    return await run(ctx, cfg, sc, **params)


async def ppt_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .pptvideo import ppt_video as run

    return await run(ctx, cfg, sc, **params)


async def ppt_make(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, **params: Any) -> dict[str, Any]:
    from .pptmaker.pipeline import ppt_make as run

    return await run(ctx, cfg, sc, **params)


async def research_script(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, **params: Any) -> dict[str, Any]:
    from .resvideo.pipeline import research_script as run

    return await run(ctx, cfg, sc, **params)


async def research_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .resvideo.pipeline import research_video as run

    return await run(ctx, cfg, sc, **params)


async def anim_plan(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, **params: Any) -> dict[str, Any]:
    from .animvideo.pipeline import anim_plan as run

    return await run(ctx, cfg, sc, **params)


async def anim_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, **params: Any) -> dict[str, Any]:
    from .animvideo.pipeline import anim_video as run

    return await run(ctx, cfg, sc, **params)


def _muse(name: str):
    async def run(ctx: TaskContext, cfg: Config, sc: ShotcutClient | None, **params: Any) -> dict[str, Any]:
        from .muse import pipeline as muse_pipeline

        return await getattr(muse_pipeline, name)(ctx, cfg, sc, **params)
    return run


PIPELINES = {
    "ppt_script": ppt_script,
    "ppt_video": ppt_video,
    "ppt_make": ppt_make,
    "anim_plan": anim_plan,
    "anim_video": anim_video,
    "research_script": research_script,
    "research_video": research_video,
    "muse_clip": _muse("muse_clip"),
    "muse_story_plan": _muse("muse_story_plan"),
    "muse_portraits": _muse("muse_portraits"),
    "muse_story_clips": _muse("muse_story_clips"),
    "muse_story_make": _muse("muse_story_make"),
    "muse_login": _muse("muse_login"),
    "muse_check": _muse("muse_check"),
    "meeting_notes": meeting_notes,
    "youtube_dub": youtube_dub,
    "publish": publish_video,
    "publish_login": publish_login,
    "short_video": short_video,
    "rough_cut": rough_cut,
    "commentary_revoice": commentary_revoice,
    "commentary_voice": commentary_voice,
    "qc": quality_check,
    "photo_effect": photo_effect,
    "auto_subtitle": auto_subtitle,
    "voiceover": voiceover,
    "export": export_video,
    "test": test_services,
    "commentary": commentary,
    "commentary_theme": commentary_theme,
    "commentary_series": commentary_series,
    "merge_series": merge_series,
    "photo_video": photo_video,
}


# Tasks that never touch the editor (no remote-control connection).
NO_EDITOR = {"publish_login", "meeting_notes", "merge_series", "ppt_script", "ppt_make", "research_script", "anim_plan",
             "muse_login", "muse_check",
             "muse_story_plan",
             "muse_portraits", "muse_story_clips"}


def runner(cfg: Config, name: str, params: dict[str, Any]):
    """Builds a TaskManager runner that opens its own editor connection."""
    if name not in PIPELINES:
        raise KeyError(f"unknown task '{name}' (available: {', '.join(PIPELINES)})")
    fn = PIPELINES[name]

    async def run(ctx: TaskContext) -> dict[str, Any]:
        cfg.reload()
        t0 = time.time()
        log.info("task %s start %s", name, logs.brief(params))
        if name in NO_EDITOR:
            # started from an open (modal) AICut dialog, which holds remote calls until it closes
            result = await fn(ctx, cfg, None, **params)
        else:
            async with ShotcutClient(timeout=600) as sc:
                result = await fn(ctx, cfg, sc, **params)
        log.info("task %s done in %.1fs: %s", name, time.time() - t0,
                 str((result or {}).get("summary", ""))[:200].replace("\n", " | "))
        return result

    return run
