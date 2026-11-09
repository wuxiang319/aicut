"""YouTube footage for 调研视频, vetted shot by shot before anything is used.

    search (yt-dlp ytsearch, several queries per segment) -> metadata pre-filter (commentary / review /
    podcast / vlog titles pushed down) -> the model picks a small set of likely raw-footage videos
    -> a 360p preview of each -> shot detection -> numbered contact sheets -> the vision model labels
    every shot (host on camera, subtitles, ticker, watermark, slide, picture-in-picture, screen,
    title / black, blurry; a description; which segments it fits)
    -> only clean shots are used; bottom-only subtitles may be cropped away (crop_subs)
    -> the chosen sections are downloaded at <=1080p (video only), cropped / scaled / trimmed
    -> the final clips are checked again (3 frames each) and replaced when they fail.

Preview downloads and shot labels are cached per video id (work dir / resvideo-cache), so later videos on
the same topic reuse them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from pathlib import Path
from urllib.parse import quote_plus
from typing import Any

from ..ai.audio import find_ffmpeg
from ..commentary import tuning
from ..config import Config, work_dir
from ..tasks import TaskContext
from . import prompts as P

log = logging.getLogger("aicut.resvideo")

BAD = {"host", "subtitles", "ticker", "watermark", "slide", "pip", "screen", "title", "blurry"}
NEVER_OK = {"title", "blurry"}  # rejected even when the overlay check is off
NEG = re.compile(r"(reaction|reacts?\b|podcast|interview|explained|explainer|analysis|review|vlog|livestream|"
                 r"live stream|\blive\b|commentary|reacting|tier list|ranking|top \d+|my |i tried|news update|"
                 r"解说|分析|评测|点评|直播|访谈|播客|讲解|吐槽|盘点|科普|观察|评论|揭秘|真相|带你|聊聊)", re.I)
POS = re.compile(r"(footage|b-?roll|\braw\b|4k|official|drone|aerial|cinematic|stock|archive|archival|newsreel|"
                 r"compilation|no commentary|原声|纯享|无解说|实拍|航拍|官方|高清|现场|影像)", re.I)
MAX_PREVIEW_VIDEO = 3600  # longer videos are not previewed (mostly talks, streams, full programmes);
# a match day or a full game from an official channel is 30-50 minutes
HINTED_BONUS = 3.0  # score of a video from a channel the author named
CHANNEL_RE = re.compile(r"https?://(?:www\.|m\.)?youtube\.com/(@[\w.\-%]+|channel/UC[\w\-]{20,}|c/[\w.\-%]+|user/[\w.\-%]+)",
                        re.I)


def channels_in(*texts: str) -> list[str]:
    """YouTube channel URLs the author wrote in the topic / directions (https://www.youtube.com/@lolesports)."""
    out: list[str] = []
    for t in texts:
        for m in CHANNEL_RE.finditer(t or ""):
            url = "https://www.youtube.com/" + m.group(1)
            if url not in out:
                out.append(url)
    return out
MAX_SHOTS = 60  # shots labelled per video
SHEET = 12  # shots per contact sheet (4 x 3)


class FootageError(RuntimeError):
    pass


def score_meta(item: dict[str, Any]) -> float:
    t = f"{item.get('title', '')} {item.get('channel', '')}"
    s = 0.0
    s -= 2.5 * len(NEG.findall(t))
    s += 1.0 * len(POS.findall(t))
    d = item.get("duration") or 0
    if d < 15 or d > 3 * 3600:
        s -= 5
    elif d > 1800:
        s -= 1
    return s


CORNERS = {"tl", "tr", "bl", "br"}
WM_CUT = 0.22  # assumed size of a corner logo (fraction of the frame) when the model gives none


def crop_box(shot: dict[str, Any], crop_subs: bool, crop_wm: bool, strict: bool = True) -> list[float] | None | bool:
    """The part of the frame to keep, [x0, y0, x1, y1] in 0..1; None = the whole frame; False = unusable.

    Strict: any host / subtitles / ticker / watermark / slide / ... rejects the shot, except subtitles
    only at the bottom (crop_subs: keep what is above them) and, with crop_wm, a small logo in one corner.
    Not strict: broadcast graphics are part of the footage (a match with its scoreboard, player cameras and
    logos); only black / title cards and unusably blurry shots are rejected."""
    issues = set(shot.get("issues") or [])
    if not strict:
        return False if issues & NEVER_OK else None
    hard = issues & BAD
    corner = str(shot.get("wm_corner") or "").lower()
    if hard - {"watermark"} or ("watermark" in hard and not (crop_wm and corner in CORNERS)):
        return False
    x0, y0, x1, y1 = 0.0, 0.0, 1.0, 1.0
    if "subtitles_bottom" in issues:
        top = shot.get("sub_top")
        if not (crop_subs and isinstance(top, (int, float)) and 0.68 <= float(top) < 0.99):
            return False
        y1 = float(top) - 0.015
    if "watermark" in hard:
        # zoom towards the opposite corner just enough that the logo falls outside on one side
        size = shot.get("wm_size")
        try:
            lw, lh = (float(size[0]), float(size[1])) if isinstance(size, (list, tuple)) and len(size) == 2 \
                else (WM_CUT, WM_CUT)
        except (TypeError, ValueError):
            lw, lh = WM_CUT, WM_CUT
        cut = min(0.3, max(0.08, min(lw, lh)) + 0.04)
        if "l" in corner:
            x0 = cut
        else:
            x1 = 1 - cut
        if "t" in corner:
            y0 = cut
        else:
            y1 = min(y1, 1 - cut)
    if (x1 - x0) * (y1 - y0) < 0.45:
        return False
    return None if (x0, y0, x1, y1) == (0.0, 0.0, 1.0, 1.0) else [round(v, 3) for v in (x0, y0, x1, y1)]


def usable(shot: dict[str, Any], crop_subs: bool, crop_wm: bool = False, strict: bool = True) -> bool:
    return crop_box(shot, crop_subs, crop_wm, strict) is not False


class Footage:
    def __init__(self, ctx: TaskContext, cfg: Config, writer, out: Path, *, crop_subs: bool = True,
                 crop_wm: bool = False, strict: bool = True):
        from .. import ytdub

        self.ctx, self.cfg, self.writer, self.out = ctx, cfg, writer, out
        self.crop_subs, self.crop_wm, self.strict = crop_subs, crop_wm, strict
        self.cache = work_dir(cfg) / "resvideo-cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.ytdlp = ytdub.find_ytdlp()
        self.ffmpeg, self.env = find_ffmpeg(self.cfg)
        self.js = ["--js-runtimes", "node"] if shutil.which("node") else []
        self._cookies: list[str] | None = None
        self._login_tried = False
        self.dl = asyncio.Semaphore(tuning.number(cfg, "rv_download_concurrency", 4, section="resvideo"))
        self.vision = asyncio.Semaphore(tuning.number(cfg, "rv_vision_concurrency", 6, section="resvideo"))
        self.meta: dict[str, dict[str, Any]] = {}  # id -> search entry
        self.shots: dict[str, dict[str, Any]] = {}  # shot id -> shot
        self.notes: list[str] = []
        self.vision_calls = 0

    # ---------------------------------------------------------------- yt-dlp
    async def cookies(self) -> list[str]:
        from .. import ytdub

        if self._cookies is None:
            self._cookies = []
            try:
                path = await ytdub.youtube_cookie_file()
                if path:
                    self._cookies = ["--cookies", str(path)]
            except Exception as e:  # noqa: BLE001 - downloads often work without a login
                log.warning("youtube cookies: %s", e)
        return self._cookies

    async def run(self, args: list[str], timeout: float = 900) -> tuple[int, str]:
        from .. import ytdub

        for attempt in range(2):
            base = ["--no-warnings", "--ffmpeg-location", str(Path(self.ffmpeg).parent), *self.js, *(await self.cookies())]
            lines: list[str] = []
            try:
                code, _tail = await asyncio.wait_for(ytdub._stream(self.ytdlp, base + args, self.env, lines.append),
                                                     timeout)
            except asyncio.TimeoutError:
                return 1, "yt-dlp 超时"
            text = "\n".join(lines)
            if code != 0 and attempt == 0 and not self._login_tried and re.search(r"Sign in to confirm|not a bot",
                                                                                  text, re.I):
                self._login_tried = True  # YouTube wants a signed-in session: ask once, then retry
                path = await ytdub.youtube_login(lambda m: self.ctx.progress(-1, m))
                self._cookies = ["--cookies", str(path)]
                continue
            return code, text
        return 1, "yt-dlp 失败"

    async def search(self, query: str, n: int = 8, channel: str | None = None) -> list[dict[str, Any]]:
        """YouTube search, or (channel = a channel URL the author named) a search inside that channel."""
        if channel:
            args = [f"{channel.rstrip('/')}/search?query={quote_plus(query)}", "--playlist-end", str(n),
                    "--flat-playlist", "-J"]
        else:
            args = [f"ytsearch{n}:{query}", "--flat-playlist", "-J"]
        code, text = await self.run(args, timeout=120)
        a = text.find("{")
        if code != 0 or a < 0:
            log.warning("search %s failed: %s", query, text[-300:])
            return []
        try:
            data = json.loads(text[a:])
        except ValueError:
            return []
        out = []
        for e in data.get("entries") or []:
            vid = e.get("id")
            if not vid or e.get("live_status") in ("is_live", "is_upcoming") or not e.get("duration"):
                continue
            item = {"id": vid, "title": e.get("title") or "", "channel": e.get("channel") or e.get("uploader") or "",
                    "duration": float(e.get("duration") or 0), "views": e.get("view_count") or 0,
                    "url": f"https://www.youtube.com/watch?v={vid}"}
            item["score"] = score_meta(item)
            if channel:  # the author pointed at this channel: its videos come first
                item["hinted"] = True
                item["score"] += HINTED_BONUS
            old = self.meta.setdefault(vid, item)
            if channel and not old.get("hinted"):
                old["hinted"] = True
                old["score"] = item["score"]
            out.append(old)
        return out

    # ---------------------------------------------------------------- analysis
    async def preview(self, vid: str) -> Path:
        dst = self.cache / f"{vid}.preview.mp4"
        if dst.exists() and dst.stat().st_size > 20000:
            return dst
        dur = self.meta.get(vid, {}).get("duration") or 0
        if dur > MAX_PREVIEW_VIDEO:
            raise FootageError(f"视频太长（{dur / 60:.0f} 分钟），跳过")
        # the whole low-res video in one go: --download-sections would stream it through ffmpeg (slow)
        text = ""
        # YouTube sometimes offers only some formats to a client for a while ("Requested format is not
        # available"): try the small formats first, then ones that are muxed, then whatever is smallest
        for fmt in ("bv*[height<=360][ext=mp4]/bv*[height<=360]/wv*[ext=mp4]/wv*",
                    "b[height<=480]/bv*[height<=480]+ba/b",
                    "worst[ext=mp4]/worst"):
            args = ["-f", fmt, "--no-playlist", "-o", str(self.cache / f"{vid}.preview.%(ext)s"),
                    "--remux-video", "mp4", "-N", "4"]
            async with self.dl:
                code, text = await self.run(args + [f"https://www.youtube.com/watch?v={vid}"])
            if code == 0 or any(self.cache.glob(f"{vid}.preview.*")):
                break
            if "Requested format is not available" not in text:
                break
        if not dst.exists():
            alt = sorted(self.cache.glob(f"{vid}.preview.*"))
            if alt:
                alt[0].replace(dst)
        if not dst.exists() or dst.stat().st_size < 20000:
            raise FootageError(f"预览下载失败：{text.strip()[-200:]}")
        return dst

    async def _shot_spans(self, path: Path) -> list[tuple[float, float]]:
        from ..commentary.media import probe, shot_cuts

        dur = float((await probe(self.cfg, path)).get("duration") or 0)
        if dur < 3:
            return []
        cuts = [c for c in await shot_cuts(self.cfg, path, 0.3) if 0.3 < c < dur - 0.3]
        bounds = [0.0] + cuts + [dur]
        spans: list[tuple[float, float]] = []
        for a, b in zip(bounds, bounds[1:]):
            if spans and b - a < 1.2:  # flash / very short: merge into the previous shot
                spans[-1] = (spans[-1][0], b)
                continue
            while b - a > 14:  # long takes: look at them in pieces (a host can appear half way)
                spans.append((a, a + 8))
                a += 8
            spans.append((a, b))
        head, tail = (2.0, 8.0) if dur > 60 else (0.0, 0.0)  # intros, end screens
        spans = [(a, b) for a, b in spans if a >= head and b <= dur - tail and b - a >= 1.2]
        if len(spans) > MAX_SHOTS:
            step = len(spans) / MAX_SHOTS
            spans = [spans[int(i * step)] for i in range(MAX_SHOTS)]
        return spans

    async def _sheet(self, path: Path, spans: list[tuple[float, float]], folder: Path, first: int) -> Path | None:
        folder.mkdir(parents=True, exist_ok=True)
        for f in folder.glob("*.jpg"):
            f.unlink()
        font = "C\\:/Windows/Fonts/arialbd.ttf"
        for i, (a, b) in enumerate(spans):
            label = first + i
            # the number sits on a bar above the frame, so it never hides a corner watermark
            vf = (f"scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2,"
                  f"pad=320:212:0:32:color=0x202020,"
                  f"drawtext=fontfile='{font}':text='{label}':x=8:y=3:fontsize=26:fontcolor=yellow")
            proc = await asyncio.create_subprocess_exec(
                self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{(a + b) / 2:.2f}", "-i", str(path),
                "-frames:v", "1", "-vf", vf, "-q:v", "4", str(folder / f"{i:02d}.jpg"), env=self.env,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            await proc.wait()
        if not any(folder.glob("*.jpg")):
            return None
        sheet = folder.parent / f"{folder.name}.jpg"
        proc = await asyncio.create_subprocess_exec(
            self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-framerate", "1", "-i", str(folder / "%02d.jpg"),
            "-vf", "tile=4x3:padding=4:margin=4:color=gray", "-frames:v", "1", "-q:v", "4", str(sheet),
            env=self.env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await proc.wait()
        return sheet if sheet.exists() else None

    async def analyze(self, vid: str, vno: int, needs: dict[int, str]) -> list[dict[str, Any]]:
        """Labels every shot of one video; shot ids are 'v{vno}s{k}'. Cached per video + segment needs."""
        import base64
        import hashlib

        key = hashlib.sha1(json.dumps(needs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:10]
        cached = self.cache / f"{vid}.shots.{key}.json"
        meta = self.meta.get(vid, {"title": vid, "channel": "", "url": f"https://www.youtube.com/watch?v={vid}"})
        if cached.exists():
            shots = json.loads(cached.read_text(encoding="utf-8"))
        else:
            path = await self.preview(vid)
            spans = await self._shot_spans(path)
            shots = []
            need_text = "\n".join(f"  第 {n} 段：{t}" for n, t in sorted(needs.items()))
            for c in range(0, len(spans), SHEET):
                chunk = spans[c:c + SHEET]
                sheet = await self._sheet(path, chunk, self.cache / f"{vid}.sheet{c // SHEET:02d}", c + 1)
                if not sheet:
                    continue
                url = "data:image/jpeg;base64," + base64.b64encode(sheet.read_bytes()).decode()
                prompt = P.SHEET.format(title=meta.get("title", ""), channel=meta.get("channel", ""), n=len(chunk),
                                        needs=need_text)
                async with self.vision:
                    self.vision_calls += 1
                    try:
                        data = await self.writer.ask_json(P.SHEET_SYSTEM, [{"type": "text", "text": prompt},
                                                                          {"type": "image_url", "image_url": {"url": url}}],
                                                          vision=True, max_tokens=6000)
                    except Exception as e:  # noqa: BLE001 - one sheet failing only loses its shots
                        log.warning("sheet %s/%d failed: %s", vid, c, e)
                        continue
                got = {int(s.get("n", 0)): s for s in (data.get("shots") if isinstance(data, dict) else []) or []
                       if str(s.get("n", "")).isdigit()}
                for i, (a, b) in enumerate(chunk):
                    s = got.get(c + i + 1)
                    if not s:
                        continue
                    fits = [int(x) for x in s.get("fits") or [] if str(x).isdigit()]
                    shots.append({"start": round(a, 2), "end": round(b, 2),
                                  "issues": [str(x) for x in s.get("issues") or []],
                                  "sub_top": s.get("sub_top"), "wm_corner": s.get("wm_corner"), "wm_size": s.get("wm_size"), "desc": str(s.get("desc") or "")[:60], "fits": fits})
            cached.write_text(json.dumps(shots, ensure_ascii=False, indent=1), encoding="utf-8")
        out = []
        for k, s in enumerate(shots, 1):
            s = dict(s, id=f"v{vno}s{k}", vid=vid, url=meta.get("url"), title=meta.get("title", ""))
            s["crop"] = crop_box(s, self.crop_subs, self.crop_wm, self.strict)
            s["ok"] = s["crop"] is not False
            self.shots[s["id"]] = s
            out.append(s)
        return out

    # ---------------------------------------------------------------- final clips
    async def fetch(self, piece: dict[str, Any], dst: Path) -> Path:
        """A section of a video at <=1080p, cropped / scaled to 1920x1080, trimmed to piece['dur']."""
        raw = self.out / "raw" / f"{piece['vid']}_{piece['start']:.1f}-{piece['end']:.1f}.mp4"
        raw.parent.mkdir(parents=True, exist_ok=True)
        if not raw.exists() or raw.stat().st_size < 20000:
            args = ["-f", "bv*[height<=1080][ext=mp4]/bv*[height<=1080]/bv*", "--no-playlist",
                    "--download-sections", f"*{piece['start']:.2f}-{piece['end']:.2f}", "--force-keyframes-at-cuts",
                    "-o", str(raw.with_suffix(".%(ext)s")), "--remux-video", "mp4", piece["url"]]
            async with self.dl:
                code, text = await self.run(args)
            if not raw.exists():
                alt = sorted(raw.parent.glob(raw.stem + ".*"))
                if alt:
                    alt[0].replace(raw)
            if not raw.exists():
                raise FootageError(f"素材下载失败：{text.strip()[-200:]}")
        return await self.normalize(raw, dst, dur=piece["dur"], crop=piece.get("crop"), speed=piece.get("speed", 1.0),
                                    bars=await self.black_bars(raw))

    async def black_bars(self, path: Path) -> str | None:
        """'w:h:x:y' of the picture inside baked-in letterbox / pillarbox bars (ffmpeg cropdetect), or None."""
        proc = await asyncio.create_subprocess_exec(
            self.ffmpeg, "-hide_banner", "-t", "6", "-i", str(path), "-vf", "cropdetect=limit=24:round=2:reset=0",
            "-f", "null", "-", env=self.env, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        found = re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", err.decode("utf-8", "replace"))
        size = re.search(r"Stream.*Video.*?(\d{3,5})x(\d{3,5})", err.decode("utf-8", "replace"))
        if not found or not size:
            return None
        w, h, x, y = (int(v) for v in found[-1])
        iw, ih = int(size.group(1)), int(size.group(2))
        if w >= iw * 0.97 and h >= ih * 0.97 or w < iw * 0.5 or h < ih * 0.5:
            return None
        return f"{w}:{h}:{x}:{y}"

    async def normalize(self, src: Path, dst: Path, *, dur: float, crop: list[float] | None = None,
                        speed: float = 1.0, offset: float = 0.0, loop: bool = False, bars: str | None = None) -> Path:
        vf = [f"crop={bars}"] if bars else []  # baked-in black bars first, then the subtitle / logo box
        if crop:  # the largest 16:9 area inside the box (above bottom subtitles / away from a corner logo)
            x0, y0, x1, y1 = crop
            w = f"min(iw*{x1 - x0:.3f}\\,ih*{y1 - y0:.3f}*16/9)"
            h = f"{w}*9/16"
            vf.append(f"crop={w}:{h}:iw*{x0:.3f}+(iw*{x1 - x0:.3f}-{w})/2:ih*{y0:.3f}+(ih*{y1 - y0:.3f}-{h})/2")
        vf += ["scale=1920:1080:force_original_aspect_ratio=increase", "crop=1920:1080", "setsar=1"]
        if abs(speed - 1.0) > 0.01:
            vf.append(f"setpts={speed:.3f}*PTS")
        vf.append("fps=30")
        dst.parent.mkdir(parents=True, exist_ok=True)
        args = ["-hide_banner", "-loglevel", "error", "-y"]
        if offset > 0:
            args += ["-ss", f"{offset:.2f}"]
        if loop:  # a stock clip shorter than the gap it fills plays again rather than leaving black
            args += ["-stream_loop", "-1"]
        args += ["-i", str(src), "-vf", ",".join(vf), "-t", f"{dur:.3f}", "-an", "-c:v", "libx264", "-preset", "fast",
                 "-crf", "19", "-pix_fmt", "yuv420p", str(dst)]
        proc = await asyncio.create_subprocess_exec(self.ffmpeg, *args, env=self.env, stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        if proc.returncode != 0 or not dst.exists():
            raise FootageError(f"处理素材失败：{err.decode('utf-8', 'replace')[-200:]}")
        return dst

    async def verify(self, clips: list[tuple[int, Path, str]]) -> dict[int, list[str]]:
        """{clip number: issues} for clips that still show a host, subtitles, a watermark, ... or that clearly
        contradict their narration (another brand, another country)."""
        from ..commentary.media import probe, strip_jpeg

        bad: dict[int, list[str]] = {}
        for c in range(0, len(clips), 6):
            batch = clips[c:c + 6]
            lines = "\n".join(f"素材 {k}：{text[:80]}" for k, (_n, _p, text) in enumerate(batch, 1))
            parts: list[dict[str, Any]] = [{"type": "text", "text": P.VERIFY.format(narration=lines)}]
            nums = []
            for k, (n, path, _text) in enumerate(batch, 1):
                d = float((await probe(self.cfg, path)).get("duration") or 1)
                img = await strip_jpeg(self.cfg, path, [0.2, d / 2, max(0.3, d - 0.3)], width=256)
                if img:
                    parts.append({"type": "image_url", "image_url": {"url": img}})
                    nums.append(n)
            if not nums:
                continue
            async with self.vision:
                self.vision_calls += 1
                try:
                    data = await self.writer.ask_json(P.VERIFY_SYSTEM, parts, vision=True, max_tokens=3000)
                except Exception as e:  # noqa: BLE001
                    log.warning("verify failed: %s", e)
                    continue
            for item in (data.get("clips") if isinstance(data, dict) else []) or []:
                try:
                    k = int(item.get("n"))
                except (TypeError, ValueError):
                    continue
                known = (BAD | {"subtitles", "mismatch"}) if self.strict else (NEVER_OK | {"mismatch"})
                issues = set(str(x) for x in item.get("issues") or []) & known
                if 1 <= k <= len(nums) and issues:
                    bad[nums[k - 1]] = sorted(issues)
        return bad
