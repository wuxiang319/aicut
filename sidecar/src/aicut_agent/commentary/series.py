"""剧集解说：several episodes in one background task, one after the other.

Every episode is a separate, complete ``make_commentary`` run (its own transcription, LLM calls and
project) that ends with the exported MP4. The episodes are chained only by data, not by a shared
LLM conversation:
- episode N gets episode N-1's video as ``prev_source`` (the 前情承接 opening, and the opening song /
  "previously on" are found by comparing the sound);
- the characters found so far are passed on (``series_cast``), so the Chinese names stay the same.
A failed episode is reported and the batch goes on with the next one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from .. import usage as usage_lib
from ..client import ShotcutClient
from ..config import Config
from ..tasks import TaskContext
from ..pipelines import retry_on_cpu
from .names import is_label_name
from .pipeline import make_commentary, output_video

log = logging.getLogger("aicut.series")

VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".ts", ".webm", ".m4v", ".flv", ".wmv", ".rmvb"}
_EPISODE = (re.compile(r"[Ss]\d{1,2}\s*[Ee][Pp]?\s*(\d{1,4})"),
            re.compile(r"第\s*(\d{1,4})\s*[集话話回期]"),
            re.compile(r"(?<![A-Za-z])[Ee][Pp]?\s*(\d{1,4})(?!\d)"))
# a bare number: not a resolution / bitrate (1080p, 4k, x264) and not a year
MAX_CAST = 24


def natural_key(p: Path) -> list[Any]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]


def episode_number(name: str) -> int | None:
    stem = Path(name).stem
    for rx in _EPISODE:
        m = rx.search(stem)
        if m:
            return int(m.group(1))
    bare = [int(x) for x in re.findall(r"(?<![\dxXhH])(\d{1,4})(?![\dpPkKiI])", stem)
            if not (1900 <= int(x) <= 2099)]
    return bare[-1] if bare else None


def _is_episode(p: Path) -> bool:
    return p.suffix.lower() in VIDEO_EXT and not p.stem.endswith("-解说") and ".aicut" not in p.name


def collect_episodes(items: list[str]) -> list[Path]:
    """Files and folders (the video files directly inside) -> episodes in natural order, no duplicates.
    Our own output (<name>-解说.mp4) is never taken as an episode."""
    seen: dict[str, Path] = {}
    for item in items or []:
        p = Path(str(item).strip().strip('"'))
        if p.is_dir():
            found = [x for x in p.iterdir() if x.is_file() and _is_episode(x)]
        elif p.is_file():
            found = [p]
        else:
            raise FileNotFoundError(f"找不到：{item}")
        for x in found:
            seen.setdefault(str(x.resolve()).lower(), x)
    eps = list(seen.values())
    eps.sort(key=lambda x: (episode_number(x.name) is None, episode_number(x.name) or 0, natural_key(x)))
    return eps


def merge_cast(cast: dict[str, dict[str, str]], dossier_path: Path) -> None:
    """Adds the characters of a finished episode (its dossier.json) to the running list."""
    try:
        dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for c in dossier.get("characters") or []:
        if isinstance(c, dict) and str(c.get("name") or "").strip():
            name = str(c["name"]).strip()
            if is_label_name(name) and not c.get("orig"):   # "刺青男子" is a description, not a person
                continue
            cast.setdefault(name, {"orig": str(c.get("orig") or ""), "note": str(c.get("note") or "")})


def cast_text(cast: dict[str, dict[str, str]]) -> str:
    items = list(cast.items())[:MAX_CAST]
    return "；".join(f"{n}" + (f"（{v['orig']}）" if v.get("orig") else "") + (f" {v['note']}" if v.get("note") else "")
                    for n, v in items)


class _EpisodeContext:
    """Maps one episode's 0-100 progress into its share of the whole batch."""

    def __init__(self, ctx: TaskContext, k: int, n: int, label: str):
        self.ctx, self.k, self.n, self.label = ctx, k, n, label

    def progress(self, value: float, message: str | None = None) -> None:
        overall = -1 if value < 0 else (self.k + max(0.0, min(100.0, value)) / 100) / self.n * 100
        self.ctx.progress(overall, f"第 {self.k + 1}/{self.n} 集（{self.label}）：{message or ''}")


async def _poll_exports(ctx, sc, pending: list[dict[str, Any]], wait: bool) -> None:
    """The MP4s of finished episodes are rendered in the background while the next episode is made. pending: [{row, job}];
    a finished job completes its row (a failed one marks it), wait=True waits for all of them."""
    while pending:
        for p in list(pending):
            row = p["row"]
            try:
                st = await sc.call("export.status", job=p["job"])
            except Exception as e:  # noqa: BLE001 - the episode itself is made
                row.update(state="no_video", video=None, exporting=False, error=f"查询导出进度失败：{str(e)[:200]}")
                pending.remove(p)
                continue
            if st["state"] == "done":
                row.update(state="done", video=st["path"], exporting=False)
                pending.remove(p)
            elif st["state"] == "failed" and (again := await retry_on_cpu(sc, p["job"])) is not None:
                p["job"] = again                # the GPU render failed: the same episode on the CPU
                row["export_percent"] = 0
            elif st["state"] in ("failed", "cancelled"):
                row.update(state="no_video", video=None, exporting=False,
                           error=f"导出成片失败：{str(st.get('log') or st['state'])[-300:]}")
                pending.remove(p)
            else:
                row["export_percent"] = st.get("percent", 0)
        if not wait or not pending:
            return
        ctx.progress(99, "等待成片导出完成：" + "；".join(f"{p['row']['label']} {p['row'].get('export_percent', 0)}%"
                                                  for p in pending))
        await asyncio.sleep(2)


async def _cancel_exports(sc, pending: list[dict[str, Any]]) -> None:
    for p in pending:
        try:
            await sc.call("export.cancel", job=p["job"])
        except Exception:  # noqa: BLE001 - the task is being cancelled anyway
            pass


async def make_series(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, episodes: list[str],
                      prev_source: str = "", finale_last: bool = True, skip_done: bool = True,
                      title: str = "", force: bool = False, **common: Any) -> dict[str, Any]:
    t0 = time.time()
    eps = collect_episodes(episodes)
    if not eps:
        raise RuntimeError("没有找到剧集视频文件")
    for key in ("source", "kind", "finale", "export", "prev_source"):
        common.pop(key, None)
    user_cast = str(common.pop("series_cast", "") or "")
    cast: dict[str, dict[str, str]] = {}
    results: list[dict[str, Any]] = []
    prev = prev_source.strip()
    if prev and not Path(prev).is_file():
        raise RuntimeError(f"找不到第一集的上一集：{prev}")
    n = len(eps)
    pending: list[dict[str, Any]] = []   # episodes whose MP4 is still being rendered
    try:
        await _make_all(ctx, cfg, sc, eps, n, common, cast, results, pending, prev, user_cast, skip_done, finale_last, title, force)
        await _poll_exports(ctx, sc, pending, wait=True)
    except asyncio.CancelledError:
        await _cancel_exports(sc, pending)
        raise
    return _summary(eps, n, results, t0)


async def _make_all(ctx, cfg, sc, eps, n, common, cast, results, pending, prev, user_cast, skip_done, finale_last, title,
                    force) -> None:
    for k, src in enumerate(eps):
        await _poll_exports(ctx, sc, pending, wait=False)
        num = episode_number(src.name)
        label = f"第{num}集" if num is not None else src.stem
        out = output_video(src)
        work = src.parent / f"{src.stem}.aicut解说"
        row: dict[str, Any] = {"episode": str(src), "label": label}
        if skip_done and out.exists() and out.stat().st_size > 0:
            row.update(state="skipped", video=str(out))
            merge_cast(cast, work / "dossier.json")
            log.info("series: %s already has %s, skipped", src.name, out.name)
        else:
            sub = _EpisodeContext(ctx, k, n, label)
            sub.progress(0, "开始…")
            params = {**common, "source": str(src), "kind": "recap", "export": True, "export_async": True,
                      "finale": bool(finale_last and k == n - 1), "prev_source": prev,
                      "force": force if k == 0 else True,
                      "series_cast": "；".join(x for x in (user_cast, cast_text(cast)) if x),
                      "title": f"{title.strip()} {label}" if title.strip() else ""}
            e0 = time.time()
            try:
                res = await make_commentary(sub, cfg, sc, **params)
                row.update(usage=res.get("llm_usage"))
                row.update(state="done" if res.get("video") else "no_video", video=res.get("video"),
                           project=res.get("project"), minutes=round((res.get("duration_sec") or 0) / 60, 1),
                           elapsed_min=round((time.time() - e0) / 60, 1))
                if res.get("export_job") is not None:   # rendering in the background while the next episode is made
                    row.update(state="done", video=res.get("export_path"), exporting=True)
                    pending.append({"row": row, "job": res["export_job"]})
                elif not res.get("video"):
                    row["error"] = "工程已生成，但导出成片失败"
            except Exception as e:  # noqa: BLE001 - one bad episode must not stop the series
                row.update(state="failed", error=str(e)[:300] or type(e).__name__)
                log.warning("series: %s failed: %s", src.name, e)
            merge_cast(cast, work / "dossier.json")
        results.append(row)
        prev = str(src)  # the next episode recaps this one, also when this one failed


def _summary(eps, n, results, t0) -> dict[str, Any]:
    done = [r for r in results if r["state"] == "done"]
    skipped = [r for r in results if r["state"] == "skipped"]
    bad = [r for r in results if r["state"] in ("failed", "no_video")]
    mark = {"done": "完成", "skipped": "已有成片，跳过", "failed": "失败", "no_video": "导出失败"}
    lines = []
    for r in results:
        line = f"  {r['label']}：{mark[r['state']]}"
        if r.get("video"):
            line += f" → {r['video']}"
        if r.get("minutes"):
            line += f"（{r['minutes']} 分钟，用时 {r.get('elapsed_min', 0)} 分钟" + (
                f"，{usage_lib.money(r['usage']['cost_usd'])}" if (r.get("usage") or {}).get("cost_usd") is not None else "") + "）"
        if r.get("error"):
            line += f"：{r['error']}"
        lines.append(line)
    elapsed = time.time() - t0
    summary = (f"剧集解说：共 {n} 集，完成 {len(done)} 集" + (f"，跳过 {len(skipped)} 集" if skipped else "")
               + (f"，失败 {len(bad)} 集" if bad else "") + f"，用时 {elapsed // 3600:.0f} 小时 {elapsed % 3600 / 60:.0f} 分钟。\n"
               + "\n".join(lines) + "\n" + usage_lib.summary_line(usage_lib.combine([r.get("usage") for r in results]))
               + f"成片都在原片旁边（<文件名>-解说.mp4）：{eps[0].parent}\n"
               + ("失败的集可以再运行一次（勾着“跳过已有成片的集”就只做没做完的）。\n" if bad else "")
               + "时间线上现在是最后一集的工程；每集的工程在各自的 <文件名>.aicut解说 文件夹里。")
    last_video = next((r["video"] for r in reversed(results) if r.get("video")), None)
    return {"summary": summary, "episodes": results, "videos": [r["video"] for r in results if r.get("video")],
            "video": last_video, "folder": str(eps[0].parent), "done": len(done), "skipped": len(skipped),
            "failed": len(bad)}
