"""Async side of the Muse automation: one run at a time (file lock shared with the Kiro skill's
profile), progress from the generator's log lines, cancellation, login, reference images in the
right aspect ratio."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

from ..config import Config
from ..tasks import TaskContext

log = logging.getLogger("aicut.muse")

ORIENTATIONS = {"landscape": (16, 9, "横屏16:9", 1280, 720), "portrait": (9, 16, "竖屏9:16", 720, 1280)}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


class MuseError(RuntimeError):
    pass


def profile_dir(cfg: Config) -> Path:
    p = str(cfg.get("muse", "profile_dir") or "").strip()
    return Path(os.path.expandvars(p)) if p else Path.home() / ".muse_ai_profile"


def output_root(cfg: Config) -> Path:
    p = str(cfg.get("muse", "output_dir") or "").strip()
    return Path(os.path.expandvars(p)) if p else Path.home() / "Videos" / "AICut短剧"


def timeout(cfg: Config) -> int:
    return int(cfg.get("muse", "timeout") or 900)


def max_clips(cfg: Config) -> int:
    return max(1, int(cfg.get("muse", "max_clips") or 12))


def short_hash(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


# ---------------------------------------------------------------------------
# one browser at a time

class _Lock:
    """Exclusive, non-blocking lock next to the browser profile (the profile cannot be used by two
    browsers; the Kiro skill uses the same profile)."""

    def __init__(self, cfg: Config):
        self.path = profile_dir(cfg).parent / (profile_dir(cfg).name + ".aicut.lock")
        self.fh = None

    def __enter__(self):
        import msvcrt

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+b")
        try:
            self.fh.seek(0)
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.fh.close()
            self.fh = None
            raise MuseError("Muse 正在被另一个 AICut 任务使用，请等它结束再试")
        return self

    def __exit__(self, *exc):
        import msvcrt

        if self.fh:
            try:
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
            finally:
                self.fh.close()


def _friendly(e: BaseException) -> str:
    text = str(e)
    if re.search(r"ProcessSingleton|user data directory is already in use|Target page, context or browser has been closed"
                 r"|exitCode=21", text, re.I):
        return ("Muse 的浏览器资料正被别的浏览器占用：请关掉用 launch_muse.bat 打开的 Chrome 窗口，"
                "或者等 Kiro 里的 Muse 任务结束")
    if "Executable doesn't exist" in text:
        return "没有安装 Playwright 的 Chromium：在 sidecar 目录运行 uv run playwright install chromium"
    return text[:600]


async def _in_thread(fn: Callable[[], Any]) -> Any:
    """Runs a blocking Playwright job; on cancel sets web.CANCEL and waits for the browser to close."""
    from . import web

    web.CANCEL.clear()
    fut = asyncio.ensure_future(asyncio.to_thread(fn))
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        web.CANCEL.set()
        try:
            await asyncio.wait_for(fut, 90)
        except BaseException:  # noqa: BLE001 - the task is being cancelled anyway
            pass
        raise


def _setup(cfg: Config, on_log: Callable[[str], None] | None) -> None:
    from ..commentary.media import _ffprobe
    from . import web

    web.PROFILE_DIR = profile_dir(cfg)
    web.FFPROBE = _ffprobe(cfg)[0]
    web.ON_LOG = on_log


def _progress_logger(ctx: TaskContext | None, lo: float, hi: float, total: int, label: str,
                     lines: list[str]) -> Callable[[str], None]:
    state = {"i": 1}

    def on_log(msg: str) -> None:
        lines.append(msg)
        del lines[:-200]
        if not ctx:
            return
        m = re.search(r"\[Scene (\d+)/(\d+)\]", msg)
        if m:
            state["i"] = int(m.group(1))
        i = state["i"]
        p = lo + (hi - lo) * (i - 1) / max(total, 1)
        if "sending prompt" in msg:
            ctx.progress(p, f"{label}：发送第 {i}/{total} 段提示词…")
        elif "waiting for Muse to finish" in msg:
            sec = re.search(r"\((\d+)s\)", msg)
            ctx.progress(p, f"{label}：Muse 正在生成第 {i}/{total} 段…（{sec.group(1) if sec else '?'} 秒）")
        elif "already in thread" in msg:
            ctx.progress(p, f"{label}：第 {i}/{total} 段已经发过，取回结果（不重发）…")
        elif "saved:" in msg:
            ctx.progress(lo + (hi - lo) * i / max(total, 1), f"{label}：第 {i}/{total} 段已下载")
        elif "Attached" in msg:
            ctx.progress(p, f"{label}：第 {i}/{total} 段已附上参考图")
    return on_log


async def generate(ctx: TaskContext | None, cfg: Config, scenes: list[dict[str, Any]], work: Path, *,
                   kind: str = "video", dry_run: bool = False, force_resend: list[int] | None = None,
                   lo: float = 0, hi: float = 100, label: str = "Muse") -> dict[str, Any]:
    """scenes: [{prompt, refs?: [paths], name?}] -> web.run_pipeline result
    ({success, clips} | {success: True, dry_run, generations_to_send, plan} | {success: False, error})."""
    from . import web

    items = [web.Scene(prompt=s["prompt"], refs=[Path(r) for r in s.get("refs") or []], name=s.get("name") or "")
             for s in scenes]
    if not items:
        raise MuseError("没有要生成的内容")
    if len(items) > max_clips(cfg):
        raise MuseError(f"一次有 {len(items)} 段，超过了上限 {max_clips(cfg)} 段（AI 设置 > Muse 视频生成 > 一次最多生成几段）")
    lines: list[str] = []
    _setup(cfg, _progress_logger(ctx, lo, hi, len(items), label, lines))
    work.mkdir(parents=True, exist_ok=True)
    if ctx:
        ctx.progress(lo, f"{label}：打开 Muse（后台浏览器）…")

    def job() -> dict[str, Any]:
        with _Lock(cfg):
            return web.run_pipeline(items, work_dir=str(work), timeout_per_clip=timeout(cfg), headless=True,
                                    dry_run=dry_run, force_resend=set(force_resend or []), no_stitch=True,
                                    kind=kind)
    try:
        res = await _in_thread(job)
    except MuseError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001 - shown to the user
        log.warning("muse run failed: %s\n%s", e, "\n".join(lines[-20:]))
        raise MuseError(_friendly(e)) from e
    finally:
        web.ON_LOG = None
    if not res.get("success"):
        err = res.get("error") or "Muse 生成失败"
        if "chat input not found" in err:
            err = "Muse 没有登录（或登录过期）：请先用 AI > Muse 视频生成 > 登录 Muse"
        raise MuseError(_translate(err))
    return res


def _translate(err: str) -> str:
    if "FAILED on Muse side" in err or "is missing ('not found" in err:
        return ("Muse 回复了但视频没生成出来（Muse 那边失败，这次已经消耗了一次额度）。"
                "要重新生成这一段需要再消耗一次，可以在对话框里勾“重新生成第 N 段”。\n\n" + err)
    if "no video after" in err or "no image after" in err:
        return ("Muse 在规定时间内没有生成完。提示词已经发出去了，过一会儿用同样的设置再点一次生成，"
                "会直接取回结果，不会重复消耗额度。\n\n" + err)
    if "already sent" in err and "cannot be found" in err:
        return ("这一段以前发过，但在 Muse 的对话里找不到了。请到 muse.ai 看一下；"
                "确定要重新生成时勾“重新生成第 N 段”（会再消耗一次额度）。\n\n" + err)
    return err


def describe_plan(res: dict[str, Any]) -> tuple[int, list[str]]:
    """Dry-run result -> (generations to send, human-readable lines)."""
    out = []
    for r in res.get("plan", []):
        a = r["action"]
        if a.startswith("SEND"):
            text = "要发送（消耗一次生成）"
        elif a.startswith("skip"):
            text = "已经生成过，直接用"
        elif a.startswith("recover"):
            text = "以前发过，从 Muse 取回（不消耗）"
        elif a.startswith("FAILED"):
            text = "上次 Muse 生成失败，需要重新生成（勾选后消耗一次）"
        else:
            text = "上次发过但找不到了，需要确认后重新生成"
        out.append(f"第 {r['scene']} 段：{text}")
    return int(res.get("generations_to_send", 0)), out


# ---------------------------------------------------------------------------
# login / check

def _open_check(cfg: Config, headless: bool, wait_sec: float) -> bool:
    from playwright.sync_api import sync_playwright

    from . import web

    with _Lock(cfg), sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(user_data_dir=str(profile_dir(cfg)), headless=headless,
                                                    viewport=None if not headless else {"width": 1280, "height": 800},
                                                    no_viewport=not headless,
                                                    args=["--no-first-run", "--no-default-browser-check"])
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(web.MUSE_URL, timeout=60000)
            deadline = time.time() + wait_sec
            while True:
                if web.CANCEL.is_set():
                    raise web.Cancelled()
                try:
                    if page.query_selector(web.TEXTAREA_SELECTOR):
                        return True
                except Exception:  # noqa: BLE001 - page navigating / closed
                    if page.is_closed():
                        return False
                if time.time() >= deadline or page.is_closed():
                    return False
                page.wait_for_timeout(1000)
        finally:
            try:
                ctx.close()
            except Exception:  # noqa: BLE001
                pass


async def check(cfg: Config) -> bool:
    _setup(cfg, None)
    try:
        return await _in_thread(lambda: _open_check(cfg, True, 30))
    except MuseError:
        raise
    except Exception as e:  # noqa: BLE001
        raise MuseError(_friendly(e)) from e


async def login(ctx: TaskContext, cfg: Config, wait_sec: float = 600) -> bool:
    _setup(cfg, None)
    ctx.progress(-1, "已打开 Muse 窗口：请在里面登录（Meta 账号），登录成功后窗口会自动关闭…")
    try:
        return await _in_thread(lambda: _open_check(cfg, False, wait_sec))
    except MuseError:
        raise
    except Exception as e:  # noqa: BLE001
        raise MuseError(_friendly(e)) from e


# ---------------------------------------------------------------------------
# reference images

async def fit_image(cfg: Config, src: Path, dst: Path, orientation: str, fit: str) -> Path:
    """PNG of src in the target aspect ratio: fit='pad' (dark grey bars, for character / product
    references), 'cover' (crop to fill, for photos that are animated), 'keep' (PNG only)."""
    from ..ai.audio import run_ffmpeg

    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
        return dst
    W, H = {"landscape": (1920, 1080), "portrait": (1080, 1920)}[orientation]
    if fit == "pad":
        vf = (f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
              f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=0x2a2a2a,format=rgb24")
    elif fit == "cover":
        vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},format=rgb24"
    else:
        vf = "format=rgb24"
    await run_ffmpeg(cfg, "-y", "-i", str(src), "-frames:v", "1", "-vf", vf, str(dst))
    if not dst.exists():
        raise MuseError(f"处理图片失败：{src}")
    return dst


def aspect_prefix(orientation: str, refs: str = "") -> str:
    """refs: '' | 'character' | 'product' | 'photo' (what the attached images are)."""
    _a, _b, name, w, h = ORIENTATIONS[orientation]
    shot = "宽画幅电影镜头" if orientation == "landscape" else "电影镜头"
    text = f"{name}{shot}（{w}×{h}）。"
    if refs == "character":
        text += f"上传的造型图只用于参考人物外貌和服装，画面比例必须是{name}，不要{'竖屏' if orientation == 'landscape' else '横屏'}。"
    elif refs == "product":
        text += f"上传的图片是产品外观参考，产品的形状、颜色、标志必须和图片完全一致，画面比例必须是{name}。"
    elif refs == "photo":
        text += f"以上传的照片作为画面起点，让照片里的画面自然地动起来，人物外貌和场景保持完全一致，画面比例是{name}。"
    return text


async def clip_info(cfg: Config, path: Path) -> dict[str, Any]:
    """width, height, duration, fps of a generated clip."""
    from ..commentary.media import _ffprobe, _run

    exe, env = _ffprobe(cfg)
    rc, out, _err = await _run(exe, ["-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                                     str(path)], env)
    if rc != 0:
        return {"width": 0, "height": 0, "duration": 0.0, "fps": 0.0, "has_audio": False}
    data = json.loads(out)
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {}) or {}
    fps = 0.0
    try:
        a, b = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "0/1").split("/")
        fps = float(a) / float(b) if float(b) else 0.0
    except ValueError:
        pass
    return {"width": int(v.get("width") or 0), "height": int(v.get("height") or 0),
            "duration": float(data.get("format", {}).get("duration") or 0), "fps": round(fps, 3),
            "has_audio": any(s.get("codec_type") == "audio" for s in data.get("streams", []))}


def aspect_ok(info: dict[str, Any], orientation: str) -> bool:
    if not info.get("width") or not info.get("height"):
        return True
    return (info["width"] >= info["height"]) == (orientation == "landscape")
