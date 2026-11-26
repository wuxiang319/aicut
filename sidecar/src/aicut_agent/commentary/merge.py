"""合并剧集解说：finished per-episode commentary videos -> one complete-season video.

Plain concatenation would repeat things in the middle of the story, so each episode is trimmed first,
using the unit list that the generator saved (``report.json``: every narration line / quote with its
role and length, in timeline order):

- 前情承接 (the previous episode's ending replayed at the start of episodes 2..N) and the opening
  hook (a flash-forward teaser, when an episode was made without a previous episode): cut from every
  episode but the first - in one continuous video they repeat what the viewer just saw / jump ahead;
- the 终章 / 全剧终 lines of every episode but the last (only an episode made as a finale has them);
- optionally the last N narration lines of every episode but the last (the cliff-hanger sentences
  that tease the next episode).
The source episode's own "previously on" / opening song / "next time" never need cutting: the
generator already left them out (credits cutoff, auto-excluded repeats).

Cutting needs the report to match the video (same number of frames); if it does not (the timeline was
edited and exported again, or the video did not come from AICut) the episode is joined whole.
Everything is done with ffmpeg on the finished MP4s - the open project is not touched.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any

from ..ai.audio import find_ffmpeg
from ..config import Config
from ..tasks import TaskContext
from .media import _ffprobe, _run
from .series import episode_number, natural_key

log = logging.getLogger("aicut.merge")

START_ROLES = {"recap", "hook"}
START_CHAPTERS = {"前情承接", "钩子"}
LEAD_WINDOW = 12            # the opening block is looked for among the first units only
MIN_KEEP = 0.3              # kept pieces shorter than this are dropped
MATCH_TOLERANCE = 1.5       # seconds between the report's total and the video's duration
LABEL_HEIGHT = 0.042        # episode label: font size as a share of the picture height
LABEL_MARGIN = 0.025        # and its distance from the top / right edge, as a share of width / height
FONT_FILES = ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
              "/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/STHeiti Medium.ttc",
              "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
              "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc")


def _stem(video: Path) -> str:
    s = video.stem
    return s[:-3] if s.endswith("-解说") else s


def find_report(video: Path) -> Path | None:
    """report.json of the run that made this video: next to it (old runs put the video into the work
    folder) or in <source name>.aicut解说 beside it."""
    for cand in (video.parent / "report.json", video.parent / f"{_stem(video)}.aicut解说" / "report.json"):
        if cand.is_file():
            return cand
    for d in video.parent.glob("*.aicut解说"):  # old naming: "VIVANT-解说02.mp4" next to "02.aicut解说"
        digits = re.findall(r"\d+", video.stem)
        if digits and d.name.startswith(digits[-1].zfill(2)) and (d / "report.json").is_file():
            return d / "report.json"
    return None


def collect_videos(items: list[str]) -> list[Path]:
    """Files as given; folders: the finished '*-解说.mp4' inside. Episode order, no duplicates."""
    seen: dict[str, Path] = {}
    for item in items or []:
        p = Path(str(item).strip().strip('"'))
        if p.is_dir():
            found = [x for x in p.iterdir() if x.is_file() and x.suffix.lower() == ".mp4" and "解说" in x.stem
                     and "全集" not in x.stem]
        elif p.is_file():
            found = [p]
        else:
            raise FileNotFoundError(f"找不到：{item}")
        for x in found:
            seen.setdefault(str(x.resolve()).lower(), x)
    vids = list(seen.values())
    vids.sort(key=lambda x: (episode_number(_stem(x)) is None, episode_number(_stem(x)) or 0, natural_key(x)))
    return vids


def _is_start_block(u: dict[str, Any]) -> bool:
    return (u.get("role") or "") in START_ROLES or (u.get("chapter") or "") in START_CHAPTERS


def plan_episode(units: list[dict[str, Any]], fps: float, duration: float, *, is_first: bool, is_last: bool,
                 drop_intro: bool = True, drop_finale: bool = True, drop_tail: int = 0) -> dict[str, Any]:
    """Which parts of an episode video to keep. Returns
    {"ok": bool, "keep": [(a, b)], "removed": [{"what", "start", "end", "lines"}], "note": str}."""
    fr = lambda sec: int(round(sec * fps))  # noqa: E731 - same rounding as the timeline builder
    lengths = [max(1, fr(float(u["src_out"])) - fr(float(u["src_in"]))) for u in units]
    total = sum(lengths) / fps
    if not units or abs(total - duration) > max(MATCH_TOLERANCE, duration * 0.01):
        return {"ok": False, "keep": [(0.0, duration)], "removed": [],
                "note": (f"生成记录和成片对不上（记录 {total:.1f} 秒，成片 {duration:.1f} 秒，可能改过时间线后又导出过），"
                         "这一集整集直接拼上") if units else "没有找到这一集的生成记录，整集直接拼上"}
    starts, acc = [], 0
    for n in lengths:
        starts.append(acc / fps)
        acc += n
    ends = [s + n / fps for s, n in zip(starts, lengths)]
    gone: dict[int, str] = {}

    if drop_intro and not is_first:
        lead = [i for i, u in enumerate(units[:LEAD_WINDOW]) if _is_start_block(u)]
        if lead:
            for i in range(0, max(lead) + 1):  # quotes between the hook lines belong to the block
                gone[i] = "前情承接" if any((units[j].get("role") or units[j].get("chapter")) in ("recap", "前情承接")
                                            for j in lead) else "开场钩子"
    if not is_last:
        if drop_finale:
            for i, u in enumerate(units):
                if (u.get("role") or "") == "outro":
                    gone[i] = "全剧终收尾"
        if drop_tail > 0:
            left, i = drop_tail, len(units) - 1
            while i >= 0 and left > 0:
                if i in gone:
                    i -= 1
                    continue
                if units[i].get("kind") == "narr":
                    left -= 1
                gone[i] = "结尾悬念句"
                i -= 1

    keep: list[list[float]] = []
    for i in range(len(units)):
        if i in gone:
            continue
        if keep and abs(keep[-1][1] - starts[i]) < 1e-6:
            keep[-1][1] = ends[i]
        else:
            keep.append([starts[i], ends[i]])
    keep = [(a, b) for a, b in keep if b - a >= MIN_KEEP]
    if not keep:
        return {"ok": False, "keep": [(0.0, duration)], "removed": [], "note": "按设置会把这一集删光，整集直接拼上"}
    removed: list[dict[str, Any]] = []
    for i in sorted(gone):
        if removed and removed[-1]["what"] == gone[i] and abs(removed[-1]["end"] - starts[i]) < 1e-6:
            removed[-1]["end"] = ends[i]
            removed[-1]["lines"] += units[i].get("kind") == "narr"
        else:
            removed.append({"what": gone[i], "start": starts[i], "end": ends[i], "lines": int(units[i].get("kind") == "narr")})
    return {"ok": True, "keep": keep, "removed": removed, "note": ""}


def find_font(cfg: Config | None = None) -> str | None:
    """A CJK font for the episode label: config [merge] font, else the first of the usual system fonts."""
    if cfg is not None:
        try:
            custom = str(cfg.get("merge", "font") or "").strip()
        except (KeyError, StopIteration):
            custom = ""
        if custom and Path(custom).is_file():
            return custom.replace("\\", "/")
    return next((f for f in FONT_FILES if Path(f).is_file()), None)


def _filter_text(text: str) -> str:
    """Text safe inside a drawtext option: the characters that filter graphs and drawtext treat specially are dropped."""
    return re.sub(r"[\\'\":%;,\[\]=\r\n]+", " ", text).strip()


def label_filter(text: str, font: str, size: tuple[int, int]) -> str:
    """drawtext for the episode label in the top right corner: white, black outline over a light dark box so it reads on
    bright and dark pictures alike. The size follows the picture height."""
    w, h = size
    fs = max(18, int(round(h * LABEL_HEIGHT)))
    margin_x, margin_y = int(round(w * LABEL_MARGIN)), int(round(h * LABEL_MARGIN * 1.4))
    fontfile = font.replace("\\", "/").replace(":", "\\:")
    return (f"drawtext=fontfile='{fontfile}':text='{_filter_text(text)}':fontsize={fs}:fontcolor=white:"
            f"borderw={max(2, fs // 14)}:bordercolor=black@0.9:box=1:boxcolor=black@0.35:boxborderw={max(6, fs // 4)}:"
            f"x=w-text_w-{margin_x}:y={margin_y}")


async def has_filter(exe: str, env: dict[str, str], name: str) -> bool:
    rc, out, _ = await _run(exe, ["-hide_banner", "-filters"], env)
    return rc == 0 and bool(re.search(rf"\s{re.escape(name)}\s", out))


def episode_filter(keep: list[tuple[float, float]], *, size: tuple[int, int], fps: str, fade_in: float,
                   fade_out: float, label: str = "", font: str | None = None) -> tuple[str, float]:
    """filter_complex for one episode: kept pieces joined, fitted to the common size / frame rate, with
    optional fades at the ends and (label + font) the episode label in the top right corner, which fades with the
    picture. Returns (graph, duration after the cut)."""
    w, h = size
    parts: list[str] = []
    for k, (a, b) in enumerate(keep):
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{k}]")
        parts.append(f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{k}]")
    if len(keep) == 1:
        v, a = "[v0]", "[a0]"
    else:
        parts.append("".join(f"[v{k}][a{k}]" for k in range(len(keep))) + f"concat=n={len(keep)}:v=1:a=1[vc][ac]")
        v, a = "[vc]", "[ac]"
    total = sum(b - a_ for a_, b in keep)
    vf = [f"fps={fps}", f"scale={w}:{h}:force_original_aspect_ratio=decrease", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
          "setsar=1"]
    if label and font:
        vf.append(label_filter(label, font, size))
    vf.append("format=yuv420p")
    af = ["aresample=48000", "aformat=channel_layouts=stereo"]
    if fade_in > 0:
        vf.append(f"fade=t=in:st=0:d={fade_in:.2f}")
        af.append(f"afade=t=in:st=0:d={fade_in:.2f}")
    if fade_out > 0:
        st = max(0.0, total - fade_out)
        vf.append(f"fade=t=out:st={st:.3f}:d={fade_out:.2f}")
        af.append(f"afade=t=out:st={st:.3f}:d={fade_out:.2f}")
    parts.append(f"{v}{','.join(vf)}[vout]")
    parts.append(f"{a}{','.join(af)}[aout]")
    return ";".join(parts), total


def chapters_meta(chapters: list[tuple[float, float, str]]) -> str:
    lines = [";FFMETADATA1"]
    for start, end, title in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}", f"END={int(end * 1000)}",
                  "title=" + title.replace("\\", "\\\\").replace("=", "\\=").replace(";", "\\;").replace("#", "\\#")]
    return "\n".join(lines) + "\n"


def clock(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def concat_list(files: list[Path]) -> str:
    return "".join("file '" + str(f).replace("\\", "/").replace("'", "'\\''") + "'\n" for f in files)


async def probe_video(cfg: Config, path: Path) -> dict[str, Any]:
    exe, env = _ffprobe(cfg)
    rc, out, err = await _run(exe, ["-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)], env)
    if rc != 0:
        raise RuntimeError(f"无法读取 {path.name}：{err.strip()[-200:]}")
    data = json.loads(out)
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        raise RuntimeError(f"{path.name} 里没有画面")
    num, _, den = str(v.get("avg_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    if fps <= 0:
        num, _, den = str(v.get("r_frame_rate") or "25/1").partition("/")
        fps = float(num) / float(den or 1)
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or 0)
    return {"duration": duration, "width": int(v["width"]),
            "height": int(v["height"]), "fps": fps, "fps_text": f"{num}/{den or 1}", "has_audio": a is not None,
            "video_bitrate": _video_bitrate(v, a, fmt, duration)}


def _video_bitrate(v: dict[str, Any], a: dict[str, Any] | None, fmt: dict[str, Any], duration: float) -> int:
    """Bits per second of the picture: the stream's own figure, else what is left of the file's after the sound."""
    try:
        own = int(v.get("bit_rate") or 0)
    except (TypeError, ValueError):
        own = 0
    if own > 0:
        return own
    try:
        total = int(fmt.get("bit_rate") or 0) or (int(float(fmt.get("size") or 0) * 8 / duration) if duration else 0)
        sound = int((a or {}).get("bit_rate") or 192_000)
    except (TypeError, ValueError):
        return 0
    return max(0, total - sound)


# The joined season must not come out bigger than the episodes it is made of: every episode is encoded again, and an
# encoder given only a quality (NVENC at -cq 21) spends 2~3 times the bits of the x264 the episode came from (12 episodes
# of 2 Mbps became 5 Mbps and 4.6 GB instead of 2 GB, with no better a picture: the noise is what costs the bits).
RATE_FACTOR = {"h264_nvenc": 1.25, "libx264": 1.1}     # NVENC needs more bits than x264 for the same picture
RATE_MIN, RATE_MAX = 1_200_000, 12_000_000             # bits per second: no episode is starved, none is spoiled with a huge budget
RATE_PEAK = 1.5                                        # the ceiling over the average


def rate_budget(source_bps: int, codec: str) -> int | None:
    """The average video bit rate an episode of this bit rate is encoded at; None when it is not known."""
    if source_bps <= 0:
        return None
    return int(min(RATE_MAX, max(RATE_MIN, source_bps * RATE_FACTOR.get(codec, 1.1))))


async def has_nvenc(exe: str, env: dict[str, str]) -> bool:
    """Whether this ffmpeg + GPU can use NVENC (tried on a tiny clip)."""
    rc, _, _ = await _run(exe, ["-hide_banner", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=320x240:d=0.2",
                                "-c:v", "h264_nvenc", "-f", "null", "-"], env)
    return rc == 0


def encoder_args(nvenc: bool, source_bps: int = 0) -> list[str]:
    """The video encoder for one episode. With the bit rate of the episode as it is, the quality setting is capped to a
    budget (average and ceiling); without it, the old quality-only setting."""
    codec = "h264_nvenc" if nvenc else "libx264"
    avg = rate_budget(source_bps, codec)
    if nvenc:
        if avg is None:
            return ["-c:v", codec, "-preset", "fast", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
        peak = int(avg * RATE_PEAK)
        return ["-c:v", codec, "-preset", "fast", "-rc", "vbr", "-cq", "23", "-b:v", str(avg), "-maxrate", str(peak),
                "-bufsize", str(peak * 2)]
    if avg is None:
        return ["-c:v", codec, "-preset", "veryfast", "-crf", "19"]
    peak = int(avg * RATE_PEAK)
    return ["-c:v", codec, "-preset", "veryfast", "-crf", "19", "-maxrate", str(peak), "-bufsize", str(peak * 2)]


async def pick_encoder(exe: str, env: dict[str, str], source_bps: int = 0) -> list[str]:
    """NVENC when this ffmpeg + GPU can use it, else x264; held to the bit rate of the episode when that is given."""
    return encoder_args(await has_nvenc(exe, env), source_bps)


async def run_ffmpeg(ctx: TaskContext, exe: str, env: dict[str, str], args: list[str], expect: float,
                     lo: float, hi: float, label: str) -> None:
    proc = await asyncio.create_subprocess_exec(exe, "-hide_banner", "-y", "-nostats", "-progress", "pipe:1", *args,
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
    err_task = asyncio.create_task(proc.stderr.read())  # type: ignore[union-attr]
    try:
        assert proc.stdout is not None
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    sec = int(line.split("=", 1)[1]) / 1_000_000
                except ValueError:
                    continue
                if expect > 0:
                    ctx.progress(lo + (hi - lo) * min(1.0, sec / expect), label)
        rc = await proc.wait()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    err = (await err_task).decode("utf-8", "replace")
    if rc != 0:
        raise RuntimeError(f"ffmpeg 失败（{label}）：{err.strip()[-500:]}")


async def merge_series(ctx: TaskContext, cfg: Config, sc: Any, *, videos: list[str], title: str = "",
                       output: str = "", drop_intro: bool = True, drop_finale: bool = True, drop_tail: int = 0,
                       fade_sec: float = 0.4, chapters: bool = True, episode_label: bool = True) -> dict[str, Any]:
    t0 = time.time()
    vids = collect_videos(videos)
    if len(vids) < 2:
        raise RuntimeError("至少要选 2 集解说视频（文件，或装着 '<文件名>-解说.mp4' 的文件夹）")
    drop_tail = max(0, min(5, int(drop_tail or 0)))
    fade = max(0.0, min(3.0, float(fade_sec or 0)))
    exe, env = find_ffmpeg(cfg)
    n = len(vids)
    ctx.progress(1, "读取每一集的信息…")
    infos = [await probe_video(cfg, v) for v in vids]
    if not all(i["has_audio"] for i in infos):
        raise RuntimeError("有的视频没有声音，不是解说成片")
    base = infos[0]
    size = (base["width"] // 2 * 2, base["height"] // 2 * 2)
    name = re.sub(r'[\\/:*?"<>|\r\n]+', "_", title.strip()) or "全集解说"
    out = Path(output.strip().strip('"')) if output.strip() else vids[0].parent / f"{name}-全集解说.mp4"
    if out.suffix.lower() != ".mp4":
        out = out.with_suffix(".mp4")
    if any(out.resolve() == v.resolve() for v in vids):
        raise RuntimeError("输出文件不能和某一集同名")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.parent / f".合并临时-{int(t0)}"
    tmp.mkdir(parents=True, exist_ok=True)
    nvenc = await has_nvenc(exe, env)
    font = None
    label_note = ""
    if episode_label:      # the episode number in the top right corner of every episode
        font = find_font(cfg)
        if not font:
            label_note = "没有找到可用的中文字体，右上角的集数没有加（可在配置 [merge] font 里指定字体文件）"
        elif not await has_filter(exe, env, "drawtext"):
            font, label_note = None, "这个 ffmpeg 不支持 drawtext，右上角的集数没有加"
    log.info("merge: %d episodes -> %s (%s)", n, out, "nvenc" if nvenc else "x264")
    rows: list[dict[str, Any]] = []
    parts: list[Path] = []
    try:
        for k, (video, info) in enumerate(zip(vids, infos)):
            num = episode_number(_stem(video))
            label = f"第{num}集" if num is not None else _stem(video)
            lo, hi = 2 + 88 * k / n, 2 + 88 * (k + 1) / n
            report = find_report(video)
            units = []
            if report:
                try:
                    units = json.loads(report.read_text(encoding="utf-8")).get("units") or []
                except (OSError, ValueError):
                    units = []
            plan = plan_episode(units, info["fps"], info["duration"], is_first=k == 0, is_last=k == n - 1,
                                drop_intro=drop_intro, drop_finale=drop_finale, drop_tail=drop_tail)
            graph, dur = episode_filter(plan["keep"], size=size, fps=base["fps_text"],
                                        fade_in=fade if k > 0 else 0.0, fade_out=fade if k < n - 1 else 0.0,
                                        label=f"第{num if num is not None else k + 1}集", font=font)
            part = tmp / f"ep{k + 1:03d}.mp4"
            await run_ffmpeg(ctx, exe, env, ["-i", str(video), "-filter_complex", graph, "-map", "[vout]", "-map", "[aout]",
                                             *encoder_args(nvenc, info["video_bitrate"]), "-c:a", "aac", "-b:a", "192k",
                                             "-ar", "48000", "-ac", "2", "-movflags", "+faststart", str(part)],
                             dur, lo, hi, f"第 {k + 1}/{n} 集（{label}）：剪掉重复部分并转码…")
            done = await probe_video(cfg, part)
            real = done["duration"]
            parts.append(part)
            rows.append({"episode": str(video), "label": label, "original_sec": round(info["duration"], 1),
                         "kept_sec": round(real, 1), "removed": plan["removed"], "note": plan["note"],
                         "cut": bool(plan["ok"] and plan["removed"]), "label_shown": bool(font),
                         "source_kbps": round(info["video_bitrate"] / 1000), "kbps": round(done["video_bitrate"] / 1000)})
        ctx.progress(92, "拼接所有集并写入章节…")
        pos, chap = 0.0, []
        for r in rows:
            chap.append((pos, pos + r["kept_sec"], r["label"]))
            r["start_sec"] = round(pos, 1)
            pos += r["kept_sec"]
        (tmp / "list.txt").write_text(concat_list(parts), encoding="utf-8")
        args = ["-f", "concat", "-safe", "0", "-i", str(tmp / "list.txt")]
        if chapters:
            (tmp / "chapters.txt").write_text(chapters_meta(chap), encoding="utf-8")
            args += ["-i", str(tmp / "chapters.txt"), "-map_metadata", "1", "-map_chapters", "1"]
        final_tmp = tmp / "all.mp4"
        await run_ffmpeg(ctx, exe, env, [*args, "-map", "0:v", "-map", "0:a", "-c", "copy", "-movflags", "+faststart",
                                         str(final_tmp)], pos, 92, 99, "拼接…")
        out.unlink(missing_ok=True)
        shutil.move(str(final_tmp), str(out))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    stamps = out.with_name(out.stem + "-分集时间.txt")
    if chapters:
        stamps.write_text("\n".join(f"{clock(s)} {t}" for s, _e, t in chap) + "\n", encoding="utf-8")
    size_mb = out.stat().st_size / 1024 / 1024
    lines = []
    for r in rows:
        cut = "；".join(f"剪掉{x['what']} {x['end'] - x['start']:.0f} 秒" + (f"（{x['lines']} 句）" if x["lines"] else "")
                      for x in r["removed"])
        lines.append(f"  {r['label']}  {clock(r['start_sec'])}  {r['kept_sec'] / 60:.1f} 分钟"
                     + (f"  {cut}" if cut else "") + (f"  注意：{r['note']}" if r["note"] else ""))
    elapsed = time.time() - t0
    src_mb = sum(v.stat().st_size for v in vids) / 1024 / 1024
    summary = (f"合并完成：{n} 集，共 {pos / 60:.1f} 分钟，{size_mb:.0f} MB（各集原片合计 {src_mb:.0f} MB，"
               f"视频码率按各集原片的码率控制，不会比它们大很多），用时 {elapsed // 60:.0f} 分 {elapsed % 60:.0f} 秒。\n"
               + "\n".join(lines) + f"\n成片：{out}\n"
               + (f"分集时间（可当 YouTube 章节）：{stamps}\n" if chapters else "")
               + (f"注意：{label_note}\n" if label_note else ""))
    return {"summary": summary, "video": str(out), "folder": str(out.parent), "episodes": rows,
            "duration_sec": round(pos, 1), "chapters": [{"start": round(s, 1), "title": t} for s, _e, t in chap]}
