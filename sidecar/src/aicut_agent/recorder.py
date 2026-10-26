"""录音 / 录屏: control side (used by the AI service) and the helpers shared with the worker.

A recording runs in its own detached process (``record_worker.py``), not in the AI service and not in
AICut, so it survives a crash or restart of either. The service talks to it through files in the
session folder:

    config.json   written by start(): what to record
    status.json   written by the worker twice a second: state, elapsed, levels, warnings, outputs
    cmd.txt       pause / resume / stop, one per line (the worker deletes the file after reading it)

Sources
    microphone       WASAPI input (PyAudioWPatch)
    system sound     WASAPI loopback of the default output device (what the speakers play: the other
                     people in an online meeting). Needs no virtual sound card.
    screen           ffmpeg gdigrab -> h264 (NVENC, else x264) in a Matroska file (survives a crash)

At the end the worker builds the deliverable (m4a / mp3 / wav, or mp4) with pauses cut out, and one
16 kHz mono WAV per source for the transcription (same timeline as the deliverable).
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any

from .config import Config

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DETACHED_PROCESS = 0x00000008
NEW_PROCESS_GROUP = 0x00000200
MAX_HOURS = 5.0  # WAV parts are limited to 4 GB (about 5.8 h of 48 kHz stereo)
LOW_DISK_BYTES = 1_500_000_000


class RecorderError(RuntimeError):
    pass


# --- paths -------------------------------------------------------------------------------------

def state_root() -> Path:
    env = os.environ.get("AICUT_RECORD_STATE")
    if env:
        return Path(env)
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "recordings"


def recordings_root(cfg: Config) -> Path:
    custom = cfg.get("recorder", "output_dir")
    return Path(custom) if custom else Path.home() / "Videos" / "AICut录制"


def slug(name: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name or "").strip()
    return re.sub(r"\s+", "_", s)[:40].strip("._")


# --- pure helpers (unit tested) ----------------------------------------------------------------

def peak_db(peak: int) -> float:
    """int16 peak (0..32768) -> dBFS, -90 for silence."""
    if peak <= 0:
        return -90.0
    import math

    return max(-90.0, 20 * math.log10(min(peak, 32768) / 32768.0))


def clock(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def silence_to_pad(expected: int, written: int, chunk: int, tolerance: int) -> int:
    """Frames of silence to write before a chunk of ``chunk`` frames so that the file keeps pace
    with the wall clock (a loopback stream delivers nothing while no sound is playing)."""
    gap = expected - written - chunk
    return gap if gap > tolerance else 0


def clean_pauses(pauses: list[tuple[float, float]], total: float) -> list[tuple[float, float]]:
    """Sorted, clipped to [0, total], without empty or overlapping intervals."""
    out: list[tuple[float, float]] = []
    for a, b in sorted((max(0.0, a), min(total, b)) for a, b in pauses):
        if b - a < 0.05:
            continue
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def cut_expr(pauses: list[tuple[float, float]]) -> str:
    """ffmpeg select expression that is true for the parts to KEEP."""
    return "not(" + "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in pauses) + ")"


def kept_duration(total: float, pauses: list[tuple[float, float]]) -> float:
    return max(0.0, total - sum(b - a for a, b in pauses))


def audio_graph(tracks: list[list[dict[str, Any]]], total: float, pauses: list[tuple[float, float]],
                first_input: int, rate: int, layout: str, tag: str = "a") -> tuple[str, str]:
    """ffmpeg filter graph that turns the raw parts of several sources into ONE audio stream on the
    session timeline (parts placed at their offsets, padded to ``total``), pauses cut out.

    tracks: per source a list of {"index": ffmpeg input number relative to first_input, "offset": sec}.
    Every source and the final sum last the whole recording, so amix's 1/N scaling is constant and
    ``volume=N`` undoes it (old ffmpeg builds have no ``normalize=0``)."""
    chains: list[str] = []
    labels: list[str] = []
    n_layout = "mono" if layout == "mono" else "stereo"
    for t, parts in enumerate(tracks):
        part_labels = []
        for p in parts:
            i = first_input + p["index"]
            off = float(p["offset"])
            ms = max(0, int(round(off * 1000)))
            f = f"[{i}:a]aresample={rate},aformat=sample_fmts=s16:channel_layouts={n_layout}"
            if off < 0:  # the part started before the timeline zero
                f += f",atrim=start={-off:.3f},asetpts=PTS-STARTPTS"
            elif ms:
                f += ",adelay=" + "|".join([str(ms)] * (1 if n_layout == "mono" else 2))
            lab = f"{tag}p{t}_{p['index']}"
            chains.append(f + f"[{lab}]")
            part_labels.append(f"[{lab}]")
        src = f"{tag}s{t}"
        if len(part_labels) == 1:
            chains.append(f"{part_labels[0]}apad=whole_dur={total:.3f},atrim=0:{total:.3f}[{src}]")
        else:
            chains.append("".join(part_labels) + f"amix=inputs={len(part_labels)}:duration=longest:dropout_transition=0,"
                          f"volume={len(part_labels)},apad=whole_dur={total:.3f},atrim=0:{total:.3f}[{src}]")
        labels.append(f"[{src}]")
    out = f"[{tag}mix]"
    if len(labels) == 1:
        chains.append(f"{labels[0]}anull{out}")
    else:
        chains.append("".join(labels) + f"amix=inputs={len(labels)}:duration=longest:dropout_transition=0,"
                      f"volume={len(labels)}{out}")
    if pauses:
        final = f"[{tag}out]"
        chains.append(f"{out}aselect='{cut_expr(pauses)}',asetpts=N/SR/TB{final}")
        out = final
    return ";".join(chains), out


# --- devices -----------------------------------------------------------------------------------

def list_audio_devices() -> dict[str, Any]:
    try:
        import pyaudiowpatch as pa
    except ImportError as e:  # pragma: no cover
        raise RecorderError("没有安装 PyAudioWPatch（sidecar 依赖），请运行 uv sync") from e
    p = pa.PyAudio()
    try:
        wasapi = p.get_host_api_info_by_type(pa.paWASAPI)
        mics, loops = [], []
        for i in range(p.get_device_count()):
            d = p.get_device_info_by_index(i)
            if d["hostApi"] == wasapi["index"] and d["maxInputChannels"] > 0 and not d.get("isLoopbackDevice"):
                mics.append({"name": d["name"], "index": i, "rate": int(d["defaultSampleRate"]),
                             "channels": d["maxInputChannels"], "default": i == wasapi["defaultInputDevice"]})
        try:
            default_loop = p.get_default_wasapi_loopback()["name"]
        except Exception:  # noqa: BLE001 - no output device
            default_loop = ""
        for d in p.get_loopback_device_info_generator():
            loops.append({"name": d["name"], "index": d["index"], "rate": int(d["defaultSampleRate"]),
                          "channels": d["maxInputChannels"], "default": d["name"] == default_loop})
        return {"mics": mics, "loopbacks": loops}
    finally:
        p.terminate()


def list_monitors() -> list[dict[str, Any]]:
    """Monitors with their rectangle in physical pixels (what gdigrab captures)."""
    user32 = ctypes.windll.user32
    with_dpi = getattr(user32, "SetProcessDPIAware", None)
    if with_dpi:
        with_dpi()

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]

    found: list[dict[str, Any]] = []
    proc_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT),
                                wintypes.LPARAM)

    def cb(hmon, _hdc, _rect, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            found.append({"x": r.left, "y": r.top, "width": r.right - r.left, "height": r.bottom - r.top,
                          "primary": bool(info.dwFlags & 1), "device": info.szDevice})
        return True

    user32.EnumDisplayMonitors(None, None, proc_t(cb), 0)
    found.sort(key=lambda m: (not m["primary"], m["x"], m["y"]))
    for i, m in enumerate(found):
        m["index"] = i
        m["name"] = f"显示器 {i + 1}{'（主屏）' if m['primary'] else ''}  {m['width']}×{m['height']}"
    return found


# --- session control ---------------------------------------------------------------------------

def _read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        return code.value == 259  # STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _active() -> dict[str, Any]:
    return _read_json(state_root() / "active.json")


def status() -> dict[str, Any]:
    act = _active()
    if not act:
        return {"state": "idle", "last": _read_json(state_root() / "last.json")}
    session = Path(act["session"])
    st = _read_json(session / "status.json") or {"state": "starting"}
    st["session"] = str(session)
    try:
        fresh = time.time() - (session / "status.json").stat().st_mtime < 5
    except OSError:
        fresh = time.time() - float(act.get("started") or 0) < 30  # the worker is still starting
    # The venv's python.exe is a launcher that starts the real interpreter: trust the pid the worker
    # reports about itself; a worker that keeps writing its status is alive whatever the pids say.
    alive = fresh or pid_alive(int(st.get("pid") or act.get("pid") or 0))
    if st.get("state") not in ("done", "error") and not alive:
        st["state"] = "error"
        st["error"] = st.get("error") or "录制进程意外结束（原始文件还在文件夹的 raw 里）"
    if st.get("state") in ("done", "error"):
        (state_root() / "active.json").unlink(missing_ok=True)
        (state_root() / "last.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    return st


def start(cfg: Config, *, mode: str = "audio", mic: str | None = "default", system: bool = True, monitor: int = 0,
          fps: int | None = None, max_width: int | None = None, title: str = "", output_dir: str | None = None,
          audio_format: str | None = None) -> dict[str, Any]:
    if mode not in ("audio", "screen"):
        raise RecorderError("mode 只能是 audio（录音）或 screen（录屏）")
    if not mic and not system:
        raise RecorderError("麦克风和系统声音至少要选一个")
    cur = status()
    if cur["state"] not in ("idle", "done", "error"):
        raise RecorderError("已经有一个录制在进行：先停止它")
    from .ai.audio import find_ffmpeg

    ffmpeg, env = find_ffmpeg(cfg)
    root = Path(output_dir) if output_dir else recordings_root(cfg)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = root / (stamp + (f"-{slug(title)}" if slug(title) else ""))
    (folder / "raw").mkdir(parents=True, exist_ok=True)
    mon = None
    if mode == "screen":
        mons = list_monitors()
        if not mons:
            raise RecorderError("找不到显示器")
        mon = mons[monitor] if 0 <= monitor < len(mons) else mons[0]
    conf = {"mode": mode, "title": title or (("录屏" if mode == "screen" else "录音") + "-" + stamp), "mic": mic,
            "system": bool(system), "monitor": mon, "fps": int(fps or cfg.get("recorder", "fps") or 15),
            "max_width": int(cfg.get("recorder", "max_width") or 0) if max_width is None else int(max_width),
            "audio_format": audio_format or cfg.get("recorder", "audio_format") or "m4a",
            "ffmpeg": ffmpeg, "path": env.get("PATH", ""), "max_hours": MAX_HOURS}
    (folder / "config.json").write_text(json.dumps(conf, ensure_ascii=False, indent=1), encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "aicut_agent.record_worker", str(folder)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=DETACHED_PROCESS | NEW_PROCESS_GROUP, close_fds=True)
    state_root().mkdir(parents=True, exist_ok=True)
    (state_root() / "active.json").write_text(json.dumps({"session": str(folder), "pid": proc.pid,
                                                           "started": time.time()}), encoding="utf-8")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        st = status()
        if st["state"] in ("recording", "error", "done"):
            if st["state"] == "error":
                raise RecorderError(st.get("error") or "录制没有启动")
            return st
        time.sleep(0.3)
    raise RecorderError("录制进程 30 秒内没有启动（日志：" + str(folder / "worker.log") + "）")


def command(cmd: str) -> dict[str, Any]:
    if cmd not in ("pause", "resume", "stop"):
        raise RecorderError(f"未知命令 {cmd}")
    st = status()
    if st["state"] in ("idle", "done", "error"):
        raise RecorderError("现在没有在录制")
    tmp = Path(st["session"]) / f"cmd-{time.time_ns()}.tmp"
    tmp.write_text(cmd, encoding="utf-8")
    os.replace(tmp, tmp.with_suffix(".txt"))  # the worker only reads complete files
    return st
