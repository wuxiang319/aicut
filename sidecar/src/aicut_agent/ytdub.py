"""YouTube 视频中文配音: a YouTube video (usually an English recap / commentary) -> the same video with a
Chinese narration (Azure 云健 by default), Chinese subtitles and background music, saved as a local MP4.

Follows the youtube-video-chinese-dub SOP:
  1. yt-dlp download (<=1080p) into its own folder  ~/Videos/AICut中文配音/<title>/
  2. Whisper (local GPU) word timestamps -> sentence anchors of the original narration (never the YouTube captions)
  3. per sentence a character budget  budget = max(10, int((gap - 0.2) * cps)),  gap = next start - start;
     the LLM rewrites each sentence as vivid, complete Chinese narration within the budget; a "golden hook"
     intro when the original narration starts late (> 8 s)
  4. TTS at one constant rate (+22 %, no atempo), single-track assembly without overlap:
     start = max(anchor, previous end + 0.18); lines that run late are shortened and re-voiced
  5. BGM from the library (or online), levelled, under the voice
  6. pre-render gate (order, overlap, <= 2 subtitle lines, no dangling endings, budget, drift)
  7. ffmpeg render: original sound only before the first narration (highlight / action), muted after it
     (no English leaks), voice + BGM, burned-in subtitles, optional delogo
  8. final QA: streams, duration, loudness windows, sample frames

Every step writes its file into the folder, so a re-run continues where it stopped.
"""

from __future__ import annotations

import array
import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import wave
from pathlib import Path
from typing import Any

from .ai.audio import find_ffmpeg
from .config import Config
from .tasks import TaskContext

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DEFAULT_VOICE = "zh-CN-YunjianNeural"
DEFAULT_RATE = 22.0  # percent; the SOP's 1.22x narration speed
CPS_AT_DEFAULT = 5.0  # the SOP's characters per second at +22 %
CPS_MEASURED = 4.2  # what 云健 at +22 % really reads once the clips' silence is trimmed (measured 3.7 untrimmed)
BREATH = 0.18  # silence between two lines
INTRO_MIN_START = 8.0  # original narration starting later than this gets a Chinese hook intro
INTRO_CPS = 3.4
VOICE_LUFS = -14.0  # web platforms' target; gives the SOP's -20..-26 dB mean volume in voiced windows
BGM_UNDER_VOICE = 15.0
MAX_DRIFT = 6.0
HANGING = ("，", "、", "：", "；", "与", "而", "和", "但", "在", "正", "将", "向", "让", "当", "给", "的", "被", "把")
PUNCT = "，。！？；、：,.!?;:“”\"'‘’（）()《》…—- \u3000"


class DubError(RuntimeError):
    pass


# --- pure helpers (unit tested) ----------------------------------------------------------------

def slugify(title: str, fallback: str = "video") -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", title or "").strip()
    s = re.sub(r"\s+", "_", s)[:60].strip("._")
    return s or fallback


def chars(text: str) -> int:
    """Length without punctuation and spaces (what the budget counts)."""
    return len([c for c in text if c not in PUNCT])


def cps_for_rate(rate: float) -> float:
    return CPS_AT_DEFAULT * (1 + rate / 100.0) / (1 + DEFAULT_RATE / 100.0)


def sentences_from_segments(segments: list[dict[str, Any]], min_words: int = 4, max_sec: float = 14.0) -> list[dict[str, Any]]:
    """Whisper segments (with 'words' [{w, s, e}]) -> sentence anchors cut at . ! ? (a sentence needs
    >= min_words words; very long ones are also cut at a comma after max_sec)."""
    words: list[tuple[float, float, str]] = []
    for seg in segments:
        if seg.get("words"):
            words += [(float(w["s"]), float(w["e"]), str(w["w"]).strip()) for w in seg["words"] if str(w["w"]).strip()]
        elif (seg.get("text") or "").strip():  # no word timings: the segment is one "word"
            words.append((float(seg["start"]), float(seg["end"]), seg["text"].strip()))
    out: list[dict[str, Any]] = []
    cur: list[tuple[float, float, str]] = []

    def flush() -> None:
        if cur:
            out.append({"start": round(cur[0][0], 2), "end": round(cur[-1][1], 2),
                        "en_text": " ".join(w[2] for w in cur)})
            cur.clear()

    for w in words:
        cur.append(w)
        token = w[2]
        if re.search(r"[.!?。！？][\"')\]]*$", token) and len(cur) >= min_words:
            flush()
        elif re.search(r"[,;:，；]$", token) and cur[-1][1] - cur[0][0] > max_sec and len(cur) >= min_words:
            flush()
    flush()
    return out


def merge_short(anchors: list[dict[str, Any]], min_gap: float = 2.2, max_gap: float = 9.0) -> list[dict[str, Any]]:
    """Joins a sentence whose slot (start -> next start) is shorter than min_gap with the next one,
    as long as the joined slot stays under max_gap: one-second slots cannot hold a Chinese line."""
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(anchors):
        cur = dict(anchors[i])
        j = i + 1
        while j < len(anchors):
            gap = float(anchors[j]["start"]) - float(cur["start"])
            nxt_gap = (float(anchors[j + 1]["start"]) if j + 1 < len(anchors) else float(anchors[j]["end"])) - float(cur["start"])
            if gap >= min_gap or nxt_gap > max_gap:
                break
            cur["end"] = anchors[j]["end"]
            cur["en_text"] = f"{cur['en_text']} {anchors[j]['en_text']}"
            j += 1
        out.append(cur)
        i = j
    return out


def make_units(anchors: list[dict[str, Any]], cps: float, video_end: float | None = None) -> list[dict[str, Any]]:
    units = []
    for i, a in enumerate(anchors):
        start, end = float(a["start"]), float(a["end"])
        if i + 1 < len(anchors):
            nxt = float(anchors[i + 1]["start"])
        else:
            nxt = min(end + 4.0, video_end) if video_end else end + 4.0
            nxt = max(nxt, end)
        gap = round(max(0.5, nxt - start), 2)
        # the SOP's formula; its floor of 10 characters cannot be spoken in a 1-2 s slot, so short
        # slots get a lower floor
        budget = int((gap - 0.2) * cps)
        units.append({"id": i, "start": round(start, 2), "end": round(end, 2), "gap": gap,
                      "budget": max(10 if gap >= 2.4 else 5, budget), "en_text": a["en_text"]})
    return units


def intro_slots(first_start: float) -> list[dict[str, Any]]:
    """Hook intro lines between 1.0 s and first_start - 1.5 s (empty when the narration starts early)."""
    if first_start <= INTRO_MIN_START:
        return []
    span = first_start - 1.5 - 1.0
    n = max(1, min(7, int(span // 6)))
    each = span / n
    return [{"id": f"intro{k}", "start": round(1.0 + k * each, 2), "gap": round(each, 2),
             "budget": max(8, int((each - 0.8) * INTRO_CPS))} for k in range(n)]


def clean_zh(text: str) -> str:
    """One narration line: no line breaks, no quotes around it, no dangling ending, ends with 。！？."""
    t = re.sub(r"\s+", "", str(text or "")).strip("\"'“”‘’")
    t = re.sub(r"^[\d]+[.、:：)\]]\s*", "", t)
    while t and (t[-1] in "，、：；,;:" or t.endswith(HANGING)):
        t = t[:-1]
    if t and t[-1] not in "。！？!?…":
        t += "。"
    return t


def wrap2(text: str, single: int = 28) -> str:
    """At most two subtitle lines, split at punctuation near the middle."""
    t = text.replace("\n", "").strip()
    if len(t) <= single:
        return t
    mid = len(t) // 2
    best = -1
    for d in range(0, 9):
        for pos in (mid + d, mid - d):
            if 0 < pos < len(t) - 1 and t[pos] in "，。！？；、：":
                best = pos + 1
                break
        if best > 0:
            break
    if best < 0:
        best = mid
    return t[:best] + "\n" + t[best:]


def assemble(targets: list[float], durations: list[float], breath: float = BREATH) -> list[tuple[float, float]]:
    """Single track, never overlapping: start = max(target, previous end + breath)."""
    spans: list[tuple[float, float]] = []
    last_end = -breath
    for t, d in zip(targets, durations):
        s = round(max(t, last_end + breath), 3)
        e = round(s + d, 3)
        spans.append((s, e))
        last_end = e
    return spans


def overrunning(targets: list[float], durations: list[float], spans: list[tuple[float, float]],
                max_lag: float = 1.0) -> list[int]:
    """Indexes of lines whose speech runs into the next line's slot when that pushes a later line more
    than max_lag behind its anchor (those are the ones to shorten)."""
    bad: set[int] = set()
    for j in range(1, len(spans)):
        if spans[j][0] - targets[j] > max_lag:
            # walk back to the lines that overran their own slot
            i = j - 1
            while i >= 0:
                slot = targets[i + 1] - targets[i] - BREATH  # its own window, from its anchor
                if durations[i] > slot + 0.05:
                    bad.add(i)
                if spans[i][0] - targets[i] <= 0.05:
                    break
                i -= 1
    return sorted(bad)


def gate(units: list[dict[str, Any]], lines: list[str], spans: list[tuple[float, float]],
         subs: list[str], max_drift: float = MAX_DRIFT) -> dict[str, Any]:
    """The pre-render check. units/lines/spans/subs are the main (non-intro) narration."""
    errors: list[str] = []
    warnings: list[str] = []
    for i in range(1, len(spans)):
        if spans[i][0] < spans[i - 1][0]:
            errors.append(f"第 {i} 句时间倒序")
        if spans[i][0] < spans[i - 1][1] - 0.001:
            errors.append(f"第 {i - 1}、{i} 句配音重叠 {spans[i - 1][1] - spans[i][0]:.2f} 秒")
    for i, s in enumerate(subs):
        if s.count("\n") > 1:
            errors.append(f"第 {i} 句字幕超过 2 行")
        flat = s.replace("\n", "")
        if flat.endswith(HANGING):
            errors.append(f"第 {i} 句以“{flat[-1]}”结尾，句子不完整")
    drifts = []
    for i, (u, txt, sp) in enumerate(zip(units, lines, spans)):
        if chars(txt) > u["budget"] + 5:
            warnings.append(f"第 {i} 句 {chars(txt)} 字，超过预算 {u['budget']} 字")
        d = sp[0] - u["start"]
        drifts.append(d)
        if d < -1.5:
            errors.append(f"第 {i} 句比原片早 {-d:.1f} 秒")
        elif d > max_drift:
            warnings.append(f"第 {i} 句比原片晚 {d:.1f} 秒")
    return {"errors": errors, "warnings": warnings,
            "drift": {"max": round(max(drifts), 2) if drifts else 0, "avg": round(sum(drifts) / len(drifts), 2) if drifts else 0,
                      "late_over_2s": sum(1 for d in drifts if d > 2.0)}}


def srt_time(sec: float) -> str:
    ms = int(round(max(0.0, sec) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def to_srt(items: list[tuple[float, float, str]]) -> str:
    return "".join(f"{k}\n{srt_time(a)} --> {srt_time(b)}\n{t}\n\n" for k, (a, b, t) in enumerate(items, 1))


def audio_filter(dur: float, first_start: float, keep_intro: bool, has_bgm: bool, vox_db: float,
                 bgm_db: float) -> tuple[str, str]:
    """ffmpeg filter graph for the mix -> (graph, output label). Inputs: 0 video, 1 voice, 2 bgm."""
    parts = [f"[1:a]aresample=48000,volume={vox_db:.2f}dB,apad=whole_dur={dur:.3f}[vox]"]
    ins = ["[vox]"]
    if has_bgm:
        fade_out = max(0.0, dur - 6.0)
        parts.append(f"[2:a]aresample=48000,aloop=loop=-1:size=2000000000,atrim=0:{dur:.3f},"
                     f"afade=t=in:st=0:d=3,afade=t=out:st={fade_out:.2f}:d=6,volume={bgm_db:.2f}dB[bgm]")
        ins.append("[bgm]")
    if keep_intro and first_start > INTRO_MIN_START:
        parts.append(f"[0:a]aresample=48000,atrim=0:{first_start:.2f},asetpts=PTS-STARTPTS,"
                     f"afade=t=out:st={max(0.0, first_start - 0.8):.2f}:d=0.8,volume=0.65,apad=whole_dur={dur:.3f}[orig]")
        ins.append("[orig]")
    if len(ins) == 1:
        return ";".join(parts), "[vox]"
    # every input lasts the whole video, so amix's 1/N scaling never changes (older ffmpeg builds have no
    # normalize=0 and re-scale when an input ends); volume=N undoes it
    parts.append("".join(ins) + f"amix=inputs={len(ins)}:duration=first:dropout_transition=0,volume={len(ins)}[aout]")
    return ";".join(parts), "[aout]"


SUB_STYLE = ("Fontname=Microsoft YaHei,FontSize=19,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
             "BorderStyle=1,Outline=2.2,Shadow=1.0,MarginV=10,MarginL=60,MarginR=60,Alignment=2")


def video_filter(delogo: str = "", height: int = 0) -> str:
    chain = []
    if delogo:
        if not re.fullmatch(r"x=\d+:y=\d+:w=\d+:h=\d+", delogo.strip()):
            raise DubError("去水印参数格式应为 x=数字:y=数字:w=数字:h=数字")
        chain.append(f"delogo={delogo.strip()}")
    if height > 1080:
        chain.append("scale=-2:1080")
    chain.append(f"subtitles=subtitles.srt:force_style='{SUB_STYLE}'")
    return "[0:v]" + ",".join(chain) + "[vout]"


def ytdlp_percent(line: str) -> float | None:
    m = re.search(r"\[download\]\s+(\d+(?:\.\d+)?)%", line)
    return float(m.group(1)) if m else None


# --- tools -------------------------------------------------------------------------------------

def output_root() -> Path:
    env = os.environ.get("AICUT_DUB_DIR")
    return Path(env) if env else Path.home() / "Videos" / "AICut中文配音"


def find_ytdlp() -> str:
    env = os.environ.get("AICUT_YTDLP")
    if env and Path(env).exists():
        return env
    found = shutil.which("yt-dlp")
    if found:
        return found
    for cand in (Path.home() / "miniconda3" / "Scripts" / "yt-dlp.exe", Path.home() / "anaconda3" / "Scripts" / "yt-dlp.exe",
                 Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links" / "yt-dlp.exe"):
        if cand.exists():
            return str(cand)
    raise DubError("没找到 yt-dlp：请安装（pip install yt-dlp 或 winget install yt-dlp），或用环境变量 AICUT_YTDLP 指定路径")


def firefox_profile_exists() -> bool:
    return (Path(os.environ.get("APPDATA", "")) / "Mozilla" / "Firefox" / "Profiles").exists()


async def _stream(exe: str, args: list[str], env: dict[str, str] | None, on_line, cwd: Path | None = None) -> tuple[int, str]:
    """Runs a tool, feeding each output line (stdout + stderr) to on_line; returns (code, last output)."""
    proc = await asyncio.create_subprocess_exec(exe, *args, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, env=env, cwd=str(cwd) if cwd else None,
                                                creationflags=NO_WINDOW)
    tail: list[str] = []
    try:
        assert proc.stdout is not None
        buf = b""
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            *lines, buf = re.split(rb"[\r\n]", buf)
            for raw in lines:
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    tail = (tail + [line])[-40:]
                    on_line(line)
        await proc.wait()
    except asyncio.CancelledError:
        proc.kill()
        raise
    return proc.returncode or 0, "\n".join(tail)


# --- YouTube login ------------------------------------------------------------------------------
# yt-dlp cannot read the cookies of a running Chrome (the database is locked) nor, since Chrome 127,
# decrypt them (app-bound encryption). So "chrome" means AICut's own Chrome profile: the user signs in
# to YouTube once in a plain Chrome window on that profile (not automated, so Google allows it), and
# AICut exports its cookies for yt-dlp with Playwright.

YT_PROFILE_KEY = "youtube"
YT_LOGIN_URL = "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F"
LOGIN_COOKIES = {"SID", "__Secure-1PSID", "__Secure-3PSID", "SAPISID", "LOGIN_INFO"}


def netscape_cookies(cookies: list[dict[str, Any]]) -> str:
    """Playwright cookies -> a Netscape cookies.txt for yt-dlp (YouTube / Google domains only)."""
    lines = ["# Netscape HTTP Cookie File", "# written by AICut for yt-dlp", ""]
    for c in cookies:
        domain = str(c.get("domain") or "")
        if not any(d in domain for d in ("youtube.com", "google.com", "youtu.be", "googlevideo.com")):
            continue
        expires = int(c.get("expires") or 0)
        lines.append("\t".join([domain, "TRUE" if domain.startswith(".") else "FALSE", str(c.get("path") or "/"),
                                "TRUE" if c.get("secure") else "FALSE", str(max(0, expires)), str(c.get("name")),
                                str(c.get("value"))]))
    return "\n".join(lines) + "\n"


def youtube_profile() -> Path:
    from .publish import profile_dir

    return profile_dir(YT_PROFILE_KEY)


async def youtube_cookie_file() -> Path | None:
    """Exports the AICut Chrome profile's YouTube cookies -> cookies.txt, None when not signed in."""
    from .publish import open_browser

    out = youtube_profile().parent / "cookies.txt"
    if out.exists() and out.stat().st_size > 50:
        return out
    if not (youtube_profile() / "Default").exists():
        return None
    from contextlib import suppress

    async with open_browser(YT_PROFILE_KEY, headless=True) as (ctx, page):
        with suppress(Exception):  # refreshes the session cookies; the export works without it
            await page.goto("https://www.youtube.com/", wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(1500)
        cookies = await ctx.cookies()
    if not any(c.get("name") in LOGIN_COOKIES for c in cookies):
        return None
    out = youtube_profile().parent / "cookies.txt"
    out.write_text(netscape_cookies(cookies), encoding="utf-8")
    return out


async def youtube_login(progress, timeout: float = 600) -> Path:
    """Opens a plain Chrome window on the AICut profile for the user to sign in to YouTube; waits until
    the window is closed, then exports the cookies."""
    from .publish import find_chrome

    chrome = find_chrome()
    if not chrome:
        raise DubError("没找到 Google Chrome（或者用环境变量 AICUT_CHROME 指定 chrome.exe）")
    profile = youtube_profile()
    profile.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        chrome, f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check", "--new-window",
        YT_LOGIN_URL)
    progress("已打开 Chrome：请在里面登录 YouTube（Google 账号），能看到首页后关掉这个 Chrome 窗口，会自动继续…")
    try:
        await asyncio.wait_for(proc.wait(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise DubError(f"等 YouTube 登录超时（{int(timeout // 60)} 分钟）") from None
    except asyncio.CancelledError:
        proc.kill()
        raise
    await asyncio.sleep(1.5)  # let Chrome release the profile
    path = await youtube_cookie_file()
    if not path:
        raise DubError("没检测到 YouTube 登录（在弹出的 Chrome 里登录成功后再关窗口）")
    return path


def _cookie_args(cookies: str) -> list[str]:
    if not cookies or cookies == "none":
        return []
    if cookies.startswith("file:"):
        return ["--cookies", cookies[5:]]
    return ["--cookies-from-browser", cookies]


def _resolve_cookies(cookies: str) -> str:
    if cookies in ("", "auto"):  # AICut's Chrome login when there is one; otherwise none (login on demand)
        return "chrome" if (youtube_profile() / "Default").exists() else "none"
    if cookies in ("edge", "msedge"):  # same lock / encryption problem as Chrome: use AICut's Chrome profile
        return "chrome"
    return cookies


def _cookie_problem(text: str) -> bool:
    t = text.lower()
    return ("cookie" in t and ("could not copy" in t or "decrypt" in t or "could not find" in t or "database" in t)) \
        or "failed to load cookies" in t


async def download(ctx: TaskContext, cfg: Config, url: str, root: Path, cookies: str, lo: float, hi: float) -> tuple[Path, dict[str, Any]]:
    """-> (episode folder with raw_video.mp4, video info)."""
    src = Path(url.strip().strip('"'))
    if src.exists() and src.is_file():  # a video that is already on disk
        folder = root / slugify(src.stem)
        folder.mkdir(parents=True, exist_ok=True)
        raw = folder / "raw_video.mp4"
        if not raw.exists():
            if src.suffix.lower() == ".mp4":
                shutil.copy2(src, raw)
            else:
                exe, env = find_ffmpeg(cfg)
                code, out = await _stream(exe, ["-hide_banner", "-y", "-i", str(src), "-c", "copy", str(raw)], env, lambda _l: None)
                if code != 0:
                    raise DubError(f"转成 MP4 失败：{out[-300:]}")
        info = {"title": src.stem, "id": "", "webpage_url": str(src), "description": "", "uploader": ""}
        (folder / "video_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
        return folder, info
    if not re.match(r"^https?://", url.strip()):
        raise DubError("请填 YouTube 视频网址（https://www.youtube.com/watch?v=...），或本地视频文件路径")
    ytdlp = find_ytdlp()
    ffmpeg, env = find_ffmpeg(cfg)
    js = ["--js-runtimes", "node"] if shutil.which("node") else []
    choice = _resolve_cookies(cookies)
    ctx.progress(lo, "读取视频信息…")
    notes: list[str] = []

    def say(msg: str) -> None:
        ctx.progress(-1, msg)

    async def chrome_cookies(login: bool) -> str | None:
        path = await youtube_cookie_file()
        if not path and login:
            path = await youtube_login(say)
        return f"file:{path}" if path else None

    async def probe_info(ck: str) -> tuple[dict[str, Any] | None, str]:
        lines: list[str] = []
        code, out = await _stream(ytdlp, ["-J", "--no-playlist", "--no-warnings", *js, *_cookie_args(ck), url.strip()],
                                  env, lines.append)
        text = "\n".join(lines)
        if code == 0 and text.find("{") >= 0:
            with_info = json.loads(text[text.find("{"):])
            if with_info:
                return with_info, ""
        return None, out

    info = None
    last_err = ""
    cookies = "none"
    attempts: list[str] = ["chrome"] if choice == "chrome" else [choice]
    tried: set[str] = set()
    while attempts:
        ck = attempts.pop(0)
        if ck in tried:
            continue
        tried.add(ck)
        args_ck = ck
        if ck == "chrome":
            args_ck = await chrome_cookies(login=(choice == "chrome" or "Sign in" in last_err))
            if not args_ck:
                continue
        info, err = await probe_info(args_ck)
        if info:
            cookies = args_ck
            break
        last_err = err
        if _cookie_problem(err):
            notes.append(f"读不到 {ck} 的登录信息（浏览器开着时会锁住）")
            attempts += ["none", "chrome"]
        elif "Sign in" in err or "confirm you" in err:
            attempts += ["chrome"]  # YouTube wants a login: AICut's Chrome profile (asks to sign in once)
        elif ck != "none":
            attempts += ["none"]
    if not info:
        if "Sign in" in last_err:
            hint = "YouTube 要求登录：选“用 Chrome 登录 YouTube”，在弹出的 Chrome 里登录后关掉窗口"
        elif _cookie_problem(last_err):
            hint = "读不到浏览器的登录信息：改选“用 Chrome 登录 YouTube（AICut 专用）”"
        else:
            hint = "检查网址和网络（可能需要代理：设置环境变量 HTTPS_PROXY 后重启 AICut）"
        raise DubError(f"读取视频信息失败（{hint}）：{last_err[-400:]}")
    info = {k: info.get(k) for k in ("id", "title", "uploader", "duration", "description", "webpage_url", "height")}
    folder = root / slugify(info.get("title") or "", info.get("id") or "video")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "video_info.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    raw = folder / "raw_video.mp4"
    if raw.exists() and raw.stat().st_size > 100_000:
        return folder, info

    def on_line(line: str) -> None:
        p = ytdlp_percent(line)
        if p is not None:
            ctx.progress(lo + (hi - lo) * p / 100, f"下载视频… {p:.0f}%")

    code, out = await _stream(ytdlp, ["--newline", "--no-playlist", "--no-warnings", *js, *_cookie_args(cookies),
                                      "-f", "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
                                      "--merge-output-format", "mp4", "--ffmpeg-location", str(Path(ffmpeg).parent),
                                      "-o", "raw_video.%(ext)s", "-P", str(folder), url.strip()], env, on_line)
    if code != 0 or not raw.exists():
        raise DubError(f"下载失败：{out[-500:]}")
    return folder, info


async def _cached_json(path: Path, key: dict[str, Any], make):
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("_key") == key:
                return data["data"]
        except (ValueError, KeyError, AttributeError):
            pass
    data = await make()
    path.write_text(json.dumps({"_key": key, "data": data}, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


async def transcribe(ctx: TaskContext, cfg: Config, folder: Path, language: str, lo: float, hi: float) -> list[dict[str, Any]]:
    from .ai import asr

    raw = folder / "raw_video.mp4"
    wav = folder / "audio_16k.wav"
    if not wav.exists():
        exe, env = find_ffmpeg(cfg)
        ctx.progress(lo, "提取音频…")
        code, out = await _stream(exe, ["-hide_banner", "-loglevel", "error", "-y", "-i", str(raw), "-vn", "-ar", "16000",
                                        "-ac", "1", str(wav)], env, lambda _l: None)
        if code != 0:
            raise DubError(f"提取音频失败：{out[-300:]}")
    st = raw.stat()
    key = {"size": st.st_size, "mtime": int(st.st_mtime), "lang": language, "model": cfg.get("asr", "local_model"),
           "engine": cfg.get("asr", "engine")}

    async def make():
        def progress(p: float, msg: str) -> None:
            ctx.progress(-1 if p < 0 else lo + (hi - lo) * p / 100, "识别原片解说：" + msg)

        lang = None if language == "auto" else language
        if cfg.get("asr", "engine") == "local":
            data = await asr.transcribe_local(cfg, wav, lang, progress, word_timestamps=True)
        else:
            data = await asr.transcribe(cfg, wav, None, lang, progress)
        return sentences_from_segments(data.get("segments") or [])

    anchors = await _cached_json(folder / "groundtruth_sentence_anchors.json", key, make)
    if not anchors:
        raise DubError("原片里没有识别到解说（是不是纯音乐视频？或者识别语言设错了）")
    return anchors


# --- writing -----------------------------------------------------------------------------------

SYSTEM = "你是资深中文影视解说撰稿人，把外语解说改写成地道、生动的中文解说。只输出 JSON。"
RULES = """改写规则（必须遵守）：
1. 每句对应原片同一时间的那句外语解说，只讲这一句说到的事；绝不能把后面的剧情提前写进来。
2. 主谓宾完整、直接生动，有动作、有冲突、有结果，像成熟的电影解说；不要干巴巴的概括，不要“影片讲述了”。
3. 字数不能超过给定的“最多 N 字”（不算标点）；时间长的句子可以写满，保留原解说的细节和因果。
4. 每句是一个完整的句子，用。！？结尾；不能以逗号、顿号或“在、当、和、与、而、把、被、的”这类词结尾。
5. 人名、地名按译名表统一；数字写成中文读法；不要英文、不要表情、不要引号。"""


def _units_text(units: list[dict[str, Any]]) -> str:
    return "\n".join(f"{u['id']} | {u['start']:.1f}s | 最多 {u['budget']} 字 | {u['en_text']}" for u in units)


async def dossier(writer, info: dict[str, Any], units: list[dict[str, Any]]) -> dict[str, Any]:
    from .commentary.bgm import MOOD_WORDS

    text = "\n".join(f"[{u['start']:.0f}s] {u['en_text']}" for u in units)
    if len(text) > 16000:
        text = text[:11000] + "\n……\n" + text[-5000:]
    prompt = (f"下面是一条视频的外语解说（带时间）。视频标题：{info.get('title') or ''}；频道：{info.get('uploader') or ''}；"
              f"简介：{(info.get('description') or '')[:800]}\n\n{text}\n\n"
              "请输出 JSON：{\"title_zh\": 中文片名或标题（不超过 20 字）, \"genre\": 类型, \"summary\": 150 字以内的剧情梗概,"
              " \"glossary\": {外语人名/地名/专有名词: 中文译名}（最多 40 个，用常见译名）,"
              f" \"mood\": 背景音乐情绪，从这些里选一个：{'、'.join(MOOD_WORDS)}}}")
    out = await writer.ask_json(SYSTEM, prompt)
    if not isinstance(out, dict):
        raise DubError("大模型没有返回影片信息")
    out["glossary"] = {str(k): str(v) for k, v in (out.get("glossary") or {}).items()}
    if out.get("mood") not in MOOD_WORDS:
        out["mood"] = "紧张"
    return out


def _context(d: dict[str, Any]) -> str:
    gl = "；".join(f"{k}={v}" for k, v in list(d.get("glossary", {}).items())[:40])
    return (f"影片：{d.get('title_zh') or ''}（{d.get('genre') or ''}）\n梗概：{d.get('summary') or ''}\n"
            f"译名表：{gl or '无'}")


def _parse_lines(out: Any) -> dict[str, str]:
    items = out.get("lines") if isinstance(out, dict) else out
    got: dict[str, str] = {}
    for it in items or []:
        if isinstance(it, dict) and str(it.get("zh") or "").strip():
            got[str(it.get("id"))] = str(it["zh"])
    return got


async def translate(ctx: TaskContext, writer, d: dict[str, Any], units: list[dict[str, Any]], style_note: str,
                    lo: float, hi: float, batch: int = 24) -> list[str]:
    lines: dict[int, str] = {}
    for b in range(0, len(units), batch):
        part = units[b:b + batch]
        ctx.progress(lo + (hi - lo) * b / len(units), f"AI 改写中文解说 {b + 1}-{b + len(part)}/{len(units)}…")
        before = "\n".join(f"{i} | {lines[i]}" for i in range(max(0, b - 3), b) if i in lines)
        after = "\n".join(f"{u['id']} | {u['en_text']}" for u in units[b + batch:b + batch + 3])
        prompt = (f"{_context(d)}\n\n{RULES}\n" + (f"6. 风格要求：{style_note}\n" if style_note else "")
                  + (f"\n前文（已写好，只供衔接）：\n{before}\n" if before else "")
                  + f"\n本批（编号 | 原片时间 | 字数上限 | 外语原文）：\n{_units_text(part)}\n"
                  + (f"\n后文（只供理解，不要写进本批）：\n{after}\n" if after else "")
                  + '\n输出 JSON：{"lines": [{"id": 编号, "zh": "中文解说"}, ...]}，本批每个编号一句，不能漏。')
        got: dict[str, str] = {}
        for _attempt in range(3):
            got.update(_parse_lines(await writer.ask_json(SYSTEM, prompt)))
            missing = [u for u in part if str(u["id"]) not in got]
            if not missing:
                break
            prompt = (f"{_context(d)}\n\n{RULES}\n\n这几句漏了，请补上：\n{_units_text(missing)}\n"
                      '输出 JSON：{"lines": [{"id": 编号, "zh": "中文解说"}]}')
        for u in part:
            if str(u["id"]) not in got:
                raise DubError(f"大模型漏写了第 {u['id']} 句")
            lines[u["id"]] = clean_zh(got[str(u["id"])])
    out = [lines[u["id"]] for u in units]
    # over budget -> one shortening pass
    over = [(i, units[i]["budget"]) for i, t in enumerate(out) if chars(t) > units[i]["budget"] + 2]
    if over:
        ctx.progress(hi, f"有 {len(over)} 句超出字数，AI 精简…")
        fixed = await shorten(writer, d, [(i, units[i]["en_text"], out[i], m) for i, m in over])
        for i, t in fixed.items():
            if chars(t) < chars(out[i]):
                out[i] = t
    return out


async def shorten(writer, d: dict[str, Any], items: list[tuple[int, str, str, int]]) -> dict[int, str]:
    """items: (index, original text, current Chinese, max chars) -> {index: shorter Chinese}."""
    result: dict[int, str] = {}
    for b in range(0, len(items), 30):
        part = items[b:b + 30]
        body = "\n".join(f"{i} | 最多 {m} 字 | {en} | 现在：{zh}" for i, en, zh, m in part)
        prompt = (f"{_context(d)}\n\n下面这些中文解说太长，念不完会拖后面的画面。请在不丢关键动作和结果的前提下精简到字数上限以内"
                  f"（不算标点），仍然是完整、生动的句子，用。！？结尾。\n编号 | 字数上限 | 原文 | 现在的中文：\n{body}\n"
                  '输出 JSON：{"lines": [{"id": 编号, "zh": "精简后的中文"}]}')
        got = _parse_lines(await writer.ask_json(SYSTEM, prompt))
        for i, _en, _zh, _m in part:
            if str(i) in got:
                result[i] = clean_zh(got[str(i)])
    return result


async def write_intro(writer, d: dict[str, Any], units: list[dict[str, Any]], slots: list[dict[str, Any]],
                      first_start: float) -> list[str]:
    head = "\n".join(u["en_text"] for u in units[:12])
    body = "\n".join(f"{k} | 最多 {s['budget']} 字" for k, s in enumerate(slots))
    prompt = (f"{_context(d)}\n\n原片前 {first_start:.0f} 秒没有解说（是画面和环境声）。请写 {len(slots)} 句黄金开场白放在这里："
              "点出类型、主角和亮点、核心危机与悬念，牢牢抓住观众，但不剧透结局，也不要讲后面的具体情节。"
              "每句完整、有张力，用。！？结尾，不超过字数上限。\n"
              f"正片开头的原解说（只供理解）：\n{head}\n\n编号 | 字数上限：\n{body}\n"
              '输出 JSON：{"lines": [{"id": 编号, "zh": "开场白"}]}')
    got = _parse_lines(await writer.ask_json(SYSTEM, prompt))
    return [clean_zh(got[str(k)]) for k in range(len(slots)) if str(k) in got]


# --- voice -------------------------------------------------------------------------------------

def pick_engine(cfg: Config, engine: str | None) -> str:
    if engine and engine != "auto":
        return engine
    return "azure" if cfg.get("tts", "azure_key") and cfg.get("tts", "azure_region") else "edge"


async def voice_lines(ctx: TaskContext, cfg: Config, folder: Path, texts: list[str], engine: str, voice: str,
                      rate: float, lo: float, hi: float) -> list[Path]:
    from .ai import tts

    cache = folder / "tts_cache"
    cache.mkdir(exist_ok=True)
    sem = asyncio.Semaphore(4)
    done = 0
    out: list[Path | None] = [None] * len(texts)

    async def one(i: int, text: str) -> None:
        nonlocal done
        h = hashlib.sha1(f"trim1|{engine}|{voice}|{rate:+.0f}|{text}".encode("utf-8")).hexdigest()[:16]
        dst = cache / f"{h}.wav"
        if not dst.exists() or dst.stat().st_size < 2000:
            async with sem:
                tmp = cache / f"{h}.part.wav"
                await tts.synthesize_to_wav(cfg, engine, text, voice, rate, tmp)
                trim_silence(tmp)
                tmp.replace(dst)
        out[i] = dst
        done += 1
        ctx.progress(lo + (hi - lo) * done / len(texts), f"中文配音 {done}/{len(texts)}（{voice}）…")

    await asyncio.gather(*(one(i, t) for i, t in enumerate(texts)))
    return [p for p in out if p is not None]


def trim_silence(path: Path, threshold: int = 600, pad: float = 0.06) -> float:
    """Cuts the leading / trailing silence of a 16-bit mono WAV in place (keeps pad seconds) -> new length.
    TTS clips start and end with ~0.2-0.5 s of silence, which would push every following line late."""
    with wave.open(str(path), "rb") as w:
        rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        pcm = array.array("h", w.readframes(w.getnframes()))
    if ch != 1 or width != 2 or not pcm:
        return len(pcm) / float(rate or 1)
    loud = [i for i in range(0, len(pcm), 48) if abs(pcm[i]) > threshold]
    if not loud:
        return len(pcm) / float(rate)
    keep = int(pad * rate)
    a, b = max(0, loud[0] - keep), min(len(pcm), loud[-1] + 48 + keep)
    if a > 0 or b < len(pcm):
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(pcm[a:b].tobytes())
    return (b - a) / float(rate)


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def write_master(paths: list[Path], spans: list[tuple[float, float]], dst: Path, tail: float = 2.0) -> None:
    """Pastes the 24 kHz mono lines at their start times into one WAV (one track, no mixing)."""
    rate = 24000
    total = int(((spans[-1][1] if spans else 0) + tail) * rate)
    buf = array.array("h", bytes(total * 2))
    for p, (s, _e) in zip(paths, spans):
        with wave.open(str(p), "rb") as w:
            if w.getframerate() != rate or w.getnchannels() != 1 or w.getsampwidth() != 2:
                raise DubError(f"配音格式不对：{p}")
            pcm = array.array("h", w.readframes(w.getnframes()))
        a = int(s * rate)
        n = min(len(pcm), total - a)
        if n > 0:
            buf[a:a + n] = pcm[:n]
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(buf.tobytes())


# --- render & QA -------------------------------------------------------------------------------

async def render(ctx: TaskContext, cfg: Config, folder: Path, out: Path, *, dur: float, height: int, first_start: float,
                 keep_intro: bool, bgm: Path | None, vox_db: float, bgm_db: float, delogo: str, encoder: str,
                 lo: float, hi: float) -> str:
    exe, env = find_ffmpeg(cfg)
    af, alabel = audio_filter(dur, first_start, keep_intro, bgm is not None, vox_db, bgm_db)
    graph = video_filter(delogo, height) + ";" + af
    inputs = ["-i", "raw_video.mp4", "-i", "master_voiceover.wav"] + (["-i", str(bgm)] if bgm else [])
    encoders = {"nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"],
                "x264": ["-c:v", "libx264", "-preset", "fast", "-crf", "19"]}
    order = ["nvenc", "x264"] if encoder in ("auto", "nvenc") else ["x264"]
    part = out.with_name(out.stem + ".part.mp4")
    last = ""
    for enc in order:
        def on_line(line: str) -> None:
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m and dur > 0:
                sec = int(m.group(1)) / 1_000_000
                ctx.progress(lo + (hi - lo) * min(1.0, sec / dur),
                             f"压制成片（{'NVENC' if enc == 'nvenc' else 'x264'}）… {sec / dur * 100:.0f}%")

        args = ["-hide_banner", "-y", *inputs, "-filter_complex", graph, "-map", "[vout]", "-map", alabel,
                *encoders[enc], "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-t", f"{dur:.3f}", "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(part)]
        code, last = await _stream(exe, args, env, on_line, cwd=folder)
        if code == 0 and part.exists():
            part.replace(out)
            return enc
        part.unlink(missing_ok=True)
    raise DubError(f"压制失败：{last[-600:]}")


async def final_qa(cfg: Config, out: Path, src_dur: float) -> dict[str, Any]:
    from .commentary.media import _run, probe

    exe, env = find_ffmpeg(cfg)
    p = await probe(cfg, out)
    windows = []
    for t in [10.0, p["duration"] * 0.25, p["duration"] * 0.5, p["duration"] * 0.8]:
        if t + 5 > p["duration"]:
            continue
        _, _, err = await _run(exe, ["-hide_banner", "-nostats", "-ss", f"{t:.1f}", "-t", "5", "-i", str(out), "-vn",
                                     "-af", "volumedetect", "-f", "null", "-"], env)
        m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", err)
        windows.append({"at": round(t, 1), "mean_db": float(m.group(1)) if m else None})
    frames = []
    for t in (max(1.0, src_dur * 0.15), src_dur * 0.5):
        jpg = out.with_name(f"qa_{int(t)}s.jpg")
        await _run(exe, ["-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t:.1f}", "-i", str(out), "-frames:v", "1",
                         "-q:v", "3", str(jpg)], env)
        if jpg.exists():
            frames.append(str(jpg))
    problems = []
    if not p["width"]:
        problems.append("成片没有视频流")
    if not p["has_audio"]:
        problems.append("成片没有音频流")
    if abs(p["duration"] - src_dur) > 1.5:
        problems.append(f"成片时长 {p['duration']:.1f} 秒，原片 {src_dur:.1f} 秒")
    silent = [w for w in windows if w["mean_db"] is not None and w["mean_db"] < -45]
    if silent:
        problems.append("有几段几乎没有声音：" + "、".join(f"{w['at']:.0f}s" for w in silent))
    return {"duration": round(p["duration"], 2), "width": p["width"], "height": p["height"], "loudness": windows,
            "frames": frames, "problems": problems}


# --- the pipeline ------------------------------------------------------------------------------

async def youtube_dub(ctx: TaskContext, cfg: Config, sc, *, url: str, cookies: str = "auto", language: str = "en",
                      voice: str = DEFAULT_VOICE, engine: str | None = None, rate: float = DEFAULT_RATE,
                      intro: bool = True, keep_intro_sound: bool = True, bgm: dict[str, Any] | None = None,
                      style_note: str = "", delogo: str = "", encoder: str = "auto", output_dir: str | None = None,
                      open_project: bool = False, force: bool = False) -> dict[str, Any]:
    from .commentary.media import loudness, probe
    from .commentary.writer import Writer

    t0 = time.time()
    notes: list[str] = []
    root = Path(output_dir) if output_dir else output_root()
    root.mkdir(parents=True, exist_ok=True)

    # 1. download
    folder, info = await download(ctx, cfg, url, root, cookies, 0, 15)
    raw = folder / "raw_video.mp4"
    meta = await probe(cfg, raw)
    src_dur = meta["duration"]
    if not meta["has_audio"]:
        raise DubError("原视频没有声音，没法照着原解说配音")

    # 2. ground-truth anchors
    anchors = await transcribe(ctx, cfg, folder, language, 15, 35)
    cps = cps_for_rate(rate) * CPS_MEASURED / CPS_AT_DEFAULT
    units = make_units(merge_short(anchors), cps, src_dur)
    (folder / "semantic_merged_units.json").write_text(json.dumps(units, ensure_ascii=False, indent=1), encoding="utf-8")
    first_start = units[0]["start"]

    # 3. script
    writer = Writer(cfg)
    ukey = {"units": hashlib.sha1(json.dumps(units, ensure_ascii=False).encode()).hexdigest(), "style": style_note,
            "rate": rate, "intro": intro}

    async def make_script():
        ctx.progress(36, "AI 读懂原片：类型、梗概、译名…")
        d = await dossier(writer, info, units)
        lines = await translate(ctx, writer, d, units, style_note, 38, 55)
        slots = intro_slots(first_start) if intro else []
        hook = await write_intro(writer, d, units, slots, first_start) if slots else []
        return {"dossier": d, "lines": lines, "intro": [{"start": s["start"], "budget": s["budget"], "zh": z}
                                                         for s, z in zip(slots, hook)]}

    script = await _cached_json(folder / "script_structured.json", ukey, make_script)
    d, lines, hook = script["dossier"], list(script["lines"]), list(script["intro"])

    # 4. voice + single-track assembly, shorten lines that run late (two rounds)
    engine = pick_engine(cfg, engine)
    n_intro = len(hook)
    targets = [h["start"] for h in hook] + [u["start"] for u in units]
    budgets = [h["budget"] for h in hook] + [u["budget"] for u in units]
    sources = ["（开场白）"] * n_intro + [u["en_text"] for u in units]
    for rnd in range(3):
        texts = [h["zh"] for h in hook] + lines
        paths = await voice_lines(ctx, cfg, folder, texts, engine, voice, rate, 56 + rnd * 4, 66 + rnd * 4)
        durs = [wav_seconds(p) for p in paths]
        spans = assemble(targets, durs)
        bad = overrunning(targets, durs, spans)
        if not bad or rnd == 2:
            break
        ctx.progress(-1, f"有 {len(bad)} 句念得比画面长，AI 精简后重配…")
        items = []
        for i in bad:
            nxt = targets[i + 1] if i + 1 < len(targets) else targets[i] + durs[i]
            slot = max(0.8, nxt - targets[i] - BREATH)
            items.append((i, sources[i], texts[i], max(6, min(budgets[i], int(chars(texts[i]) * slot / durs[i] * 0.9)))))
        try:
            fixed = await shorten(writer, d, items)
        except Exception as e:  # noqa: BLE001 - keep the longer lines, the gate reports the drift
            notes.append(f"精简长句失败：{str(e)[:120]}")
            break
        changed = 0
        for i, t in fixed.items():
            if chars(t) < chars(texts[i]):
                changed += 1
                if i < n_intro:
                    hook[i]["zh"] = t
                else:
                    lines[i - n_intro] = t
        if not changed:
            break
    script["lines"], script["intro"] = lines, hook
    (folder / "script_final.json").write_text(json.dumps(script, ensure_ascii=False, indent=1), encoding="utf-8")
    write_master(paths, spans, folder / "master_voiceover.wav")
    subs = [wrap2(t) for t in texts]
    (folder / "subtitles.srt").write_text(to_srt([(s, e, t) for (s, e), t in zip(spans, subs)]), encoding="utf-8",
                                          newline="\n")
    (folder / "assembled_timeline.json").write_text(json.dumps(
        [{"target": tg, "start": s, "end": e, "text": t} for tg, (s, e), t in zip(targets, spans, texts)],
        ensure_ascii=False, indent=1), encoding="utf-8")

    # 5. gate before rendering
    report = gate(units, lines, spans[n_intro:], subs[n_intro:])
    if n_intro and spans[n_intro - 1][1] > first_start + 0.5:
        report["warnings"].append(f"开场白比原片解说晚结束 {spans[n_intro - 1][1] - first_start:.1f} 秒")
    (folder / "gate_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if report["errors"]:
        raise DubError("压制前检查没通过（没有压制）：\n" + "\n".join(report["errors"][:12])
                       + f"\n修改 {folder / 'script_structured.json'} 里的句子后可以重新运行，会从这一步接着做")

    # 6. music
    from .shortvideo import _music

    music, music_note = await _music(ctx, cfg, bgm or {"mode": "auto"}, d.get("mood") or "紧张", "", src_dur, notes, [])
    levelled = None
    if music:
        from .commentary import mix as mix_lib

        ctx.progress(75, "整平配乐电平…")
        levelled = await mix_lib.level_bgm(cfg, music, folder / "bgm")
    vlufs = await loudness(cfg, folder / "master_voiceover.wav")
    vox_db = max(-10.0, min(15.0, VOICE_LUFS - vlufs)) if vlufs is not None else 0.0
    bgm_db = (VOICE_LUFS - BGM_UNDER_VOICE) - (-23.0)

    # 7. render
    title = d.get("title_zh") or info.get("title") or folder.name
    out = folder / f"{slugify(title, folder.name)}_中文配音.mp4"
    enc = await render(ctx, cfg, folder, out, dur=src_dur, height=meta["height"], first_start=first_start,
                       keep_intro=keep_intro_sound, bgm=levelled, vox_db=vox_db, bgm_db=bgm_db, delogo=delogo,
                       encoder=encoder, lo=77, hi=96)

    # 8. final QA
    ctx.progress(96, "成片质检…")
    qa = await final_qa(cfg, out, src_dur)
    report["final"] = qa
    (folder / "qa_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    project = ""
    if open_project and sc is not None:
        try:
            project = await build_project(cfg, sc, folder, src_dur, first_start, keep_intro_sound, levelled, vox_db,
                                          bgm_db, slugify(title, folder.name), force)
        except Exception as e:  # noqa: BLE001 - the MP4 is done; the project is a bonus
            notes.append(f"在 AICut 里搭工程失败：{str(e)[:200]}")

    late = report["drift"]["late_over_2s"]
    summary = (f"中文配音完成：{out}\n"
               f"原片：{info.get('title') or ''}（{src_dur / 60:.1f} 分钟），{len(units)} 句解说"
               + (f" + {n_intro} 句开场白" if n_intro else "") + f"；配音 {voice}（{engine}，{rate:+.0f}%），配乐：{music_note}。\n"
               f"声画同步：平均晚 {report['drift']['avg']:.2f} 秒，最多晚 {report['drift']['max']:.1f} 秒"
               + (f"，{late} 句晚于 2 秒" if late else "") + "。\n"
               + "".join(f"注意：{x}\n" for x in (report["warnings"][:5] + qa["problems"] + notes))
               + (f"AICut 工程：{project}\n" if project else "")
               + f"过程文件都在 {folder}（改 script_structured.json 里的句子后重跑会从配音接着做）。\n"
               f"用时 {(time.time() - t0) / 60:.1f} 分钟，大模型调用 {writer.calls} 次，压制用 {'NVENC' if enc == 'nvenc' else 'x264'}。")
    return {"summary": summary, "output": str(out), "folder": str(folder), "project": project, "lines": len(units),
            "intro_lines": n_intro, "drift": report["drift"], "warnings": report["warnings"], "qa": qa,
            "voice": voice, "engine": engine, "music": str(music) if music else None, "notes": notes}


async def build_project(cfg: Config, sc, folder: Path, dur: float, first_start: float, keep_intro: bool,
                        bgm: Path | None, vox_db: float, bgm_db: float, name: str, force: bool) -> str:
    """The same mix as an editable AICut project (replaces the open project)."""
    from .pipelines import subtitle_style

    # An explicit video mode: with "automatic" the first clip goes through MAIN.open, and YouTube files
    # are usually variable frame rate, which pops Shotcut's modal "convert this clip?" dialog.
    from .commentary.media import _ffprobe, _run, probe

    meta = await probe(cfg, folder / "raw_video.mp4")
    exe, env = _ffprobe(cfg)
    _, out, _ = await _run(exe, ["-v", "error", "-select_streams", "v:0", "-show_entries", "stream=avg_frame_rate",
                                 "-of", "csv=p=0", str(folder / "raw_video.mp4")], env)
    num, _, den = out.strip().partition("/")
    try:
        fps = round(float(num) / float(den or 1))
    except ValueError:
        fps = 30
    fps = fps if 10 <= fps <= 120 else 30
    await sc.call("project.new", force=force, profile={"width": meta["width"] or 1920, "height": meta["height"] or 1080,
                                                       "fps": fps})
    first = await sc.call("timeline.insert", path=str(folder / "raw_video.mp4"))
    v_track = first["track"]
    await sc.call("timeline.track", track=v_track, name="原片")
    if keep_intro and first_start > INTRO_MIN_START:
        await sc.call("timeline.split", uuid=first["uuid"], position=int(first_start * fps))
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        clips = st["tracks"][v_track]["clips"]
        if len(clips) > 1:
            await sc.call("timeline.gain", uuid=clips[1]["uuid"], gain_db=-70)
    else:
        await sc.call("timeline.track", track=v_track, mute=True)
    a_track = (await sc.call("timeline.add_track", type="audio"))["track"]
    vdur = wav_seconds(folder / "master_voiceover.wav")
    await sc.call("timeline.place_clips", track=a_track, label="中文配音", clips=[
        {"path": str(folder / "master_voiceover.wav"), "in_sec": 0, "out_sec": round(min(vdur, dur), 3), "position_sec": 0,
         "gain_db": round(vox_db, 1)}])
    await sc.call("timeline.track", track=a_track, name="中文配音")
    if bgm:
        from .commentary.media import probe

        mdur = (await probe(cfg, bgm))["duration"] or dur
        m_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        clips, pos = [], 0.0
        while pos < dur - 0.05:
            seg = min(mdur, dur - pos)
            clips.append({"path": str(bgm), "in_sec": 0, "out_sec": round(seg, 3), "position_sec": round(pos, 3),
                          "gain_db": round(bgm_db, 1)})
            pos += seg
        await sc.call("timeline.place_clips", track=m_track, clips=clips, label="配乐")
        await sc.call("timeline.track", track=m_track, name="配乐")
    imported = await sc.call("subtitles.import", path=str(folder / "subtitles.srt"), name="中文字幕", language="chi")
    await sc.call("subtitles.burn_in", name=imported["name"], **subtitle_style(cfg))
    project = folder / f"{name}.mlt"
    await sc.call("project.save", path=str(project))
    return str(project)
