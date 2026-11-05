"""调研视频: viewpoint + research directions -> a narrated video on real YouTube footage.

    research (Tavily) -> script in segments, each with a concrete visual and YouTube queries
    [script_only: return the editable script] -> voice-over per segment -> footage (footage.py: search,
    pick, preview, shot labels, only clean shots, bottom subtitles cropped) -> one model call assigns
    shots to segments -> unmatched segments: a targeted second search, then Pexels / Pixabay, then the
    best unused clean shot -> sections downloaded at 1080p and re-checked -> timeline: footage, voice,
    subtitles, title, music -> project + MP4 + footage report (which video, which seconds, what was
    rejected and why).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from ..client import ShotcutClient
from ..config import Config
from ..tasks import TaskContext
from . import prompts as P
from .footage import MAX_PREVIEW_VIDEO, Footage, FootageError, channels_in

log = logging.getLogger("aicut.resvideo")

FPS = 30
W, H = 1920, 1080
CPS = 4.5  # Chinese characters per second of narration at the usual rate


def _stamp() -> str:
    return dt.datetime.now().strftime("%Y%m%d-%H%M")


def _safe(name: str, n: int = 40) -> str:
    return (re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", name).strip().strip(".")[:n] or "调研视频").strip()


# ---------------------------------------------------------------- script text

def script_to_text(s: dict[str, Any]) -> str:
    lines = [f"标题：{s.get('title', '')}", f"配乐情绪：{s.get('mood', '')}", ""]
    for k, seg in enumerate(s["segments"], 1):
        lines += [f"=== 第 {k} 段", f"画面：{seg.get('visual', '')}", "搜索：" + " | ".join(seg.get("queries") or []),
                  seg.get("text", ""), ""]
    if s.get("checks"):
        lines += ["=== 待核实"] + [f"- {x}" for x in s["checks"]] + [""]
    if s.get("sources"):
        lines += ["=== 资料来源"] + [f"- {x.get('title', '')} {x.get('url', '')}".strip() for x in s["sources"]]
    return "\n".join(lines).rstrip() + "\n"


def text_to_script(text: str) -> dict[str, Any]:
    s: dict[str, Any] = {"title": "", "mood": "", "segments": [], "checks": [], "sources": []}
    cur: dict[str, Any] | None = None
    block = "head"
    for raw in text.splitlines():
        line = raw.strip()
        m = re.match(r"^===\s*(.*)$", line)
        if m:
            label = m.group(1)
            block = "checks" if label.startswith("待核实") else "sources" if label.startswith("资料来源") else "seg"
            cur = None
            if block == "seg":
                cur = {"text": "", "visual": "", "queries": []}
                s["segments"].append(cur)
            continue
        if not line:
            continue
        if block == "head":
            kv = re.match(r"^(标题|配乐情绪)[：:]\s*(.*)$", line)
            if kv:
                s["title" if kv.group(1) == "标题" else "mood"] = kv.group(2).strip()
        elif block == "checks":
            s["checks"].append(line.lstrip("-• "))
        elif block == "sources":
            u = re.search(r"https?://\S+", line)
            s["sources"].append({"title": line.lstrip("-• ").replace(u.group(0) if u else "", "").strip(),
                                 "url": u.group(0) if u else ""})
        elif cur is not None:
            kv = re.match(r"^(画面|搜索)[：:]\s*(.*)$", line)
            if kv and kv.group(1) == "画面":
                cur["visual"] = kv.group(2).strip()
            elif kv:
                cur["queries"] = [q.strip() for q in re.split(r"\s*[|｜;；]\s*", kv.group(2)) if q.strip()]
            else:
                cur["text"] = (cur["text"] + line).strip()
    s["segments"] = [x for x in s["segments"] if x["text"]]
    for x in s["segments"]:
        if not x["queries"]:
            x["queries"] = [x["visual"] + " footage"] if x["visual"] else [x["text"][:20]]
    return s


# ---------------------------------------------------------------- research + script

def _now() -> tuple[str, str]:
    n = dt.datetime.now()
    return n.strftime("%Y-%m-%d %H:%M:%S"), f"{n.year} 年 {n.month} 月"


def _feedback_block(feedback: str, previous: str) -> str:
    """The author's comment on the previous version (the regenerate box) and that version's text."""
    if not feedback.strip() and not previous.strip():
        return ""
    out = ""
    if feedback.strip():
        out += f"作者对上一版的意见（必须照办）：{feedback.strip()}\n"
    if previous.strip():
        out += ("上一版文案如下，作者不满意，这一次要换一个切入角度和结构，用新查到的资料重写，不要照抄：\n"
                + previous.strip()[:6000] + "\n")
    return out


async def _research(ctx: TaskContext, cfg: Config, writer, topic: str, directions: str, mode: str,
                    feedback: str = "", previous: str = "") -> tuple[str, list[dict[str, str]]]:
    from ..pptmaker.tools import tavily

    if mode == "off" or not cfg.get("ppt", "tavily_key"):
        return "", []
    now, ym = _now()
    ctx.progress(3, "联网调研：确定要查的问题…")
    data = await writer.ask_json("你是调研助手。", P.RESEARCH_Q.format(
        now=now, ym=ym, topic=topic, directions=directions or "（无）",
        feedback=(f"作者对上一版的意见，也要查证：{feedback.strip()}\n" if feedback.strip() else "")),
        max_tokens=3000, temperature=0.8 if (feedback or previous) else 0.6)
    queries: list[str] = []
    news: set[str] = set()
    for item in (data.get("queries") if isinstance(data, dict) else []) or []:
        q, fresh = (item.get("q"), bool(item.get("news"))) if isinstance(item, dict) else (item, False)
        if isinstance(q, str) and q.strip() and q.strip() not in queries:
            queries.append(q.strip())
            if fresh:
                news.add(q.strip())
    # safety net: the author's own words with the month, as a news search
    for base in (topic, directions):
        base = re.sub(r"\s+", " ", base).strip()[:60]
        if base and f"{base} {ym}" not in queries:
            queries.append(f"{base} {ym}")
            news.add(f"{base} {ym}")
    queries = queries[:10]
    if not queries:
        return "", []
    ctx.progress(5, f"联网调研：搜索 {len(queries)} 个问题（{len(news)} 个只搜最近 30 天的新闻）…")
    found = await tavily(cfg, queries, news=news, days=30)
    sources: list[dict[str, str]] = []
    blocks = []
    for item in found:
        tag = "［新闻］" if item["news"] else ""
        lines = [f"## {tag}{item['query']}"] + ([f"摘要：{item['answer']}"] if item["answer"] else [])
        results = sorted(item["results"], key=lambda r: r.get("date") or "", reverse=True)[:5]
        for r in results:
            if r["url"].split("?")[0] not in {s["url"].split("?")[0] for s in sources}:
                sources.append({"title": r["title"], "url": r["url"]})
            when = f"［{r['date']}］" if r.get("date") else ""
            lines.append(f"- {when}{r['title']}（{r['url']}）：{r['content']}")
        blocks.append("\n".join(lines))
    log.info("research: %d queries (%d news), %d results", len(queries), len(news), sum(len(i["results"]) for i in found))
    return "\n\n".join(blocks), sources


async def make_script(ctx: TaskContext, cfg: Config, writer, *, topic: str, directions: str, extra: str,
                      minutes: float, style: str, research: str, feedback: str = "",
                      previous: str = "") -> dict[str, Any]:
    research_text, sources = await _research(ctx, cfg, writer, topic, directions, research, feedback, previous)
    ctx.progress(8, "AI 写解说文案并切段…")
    chars = int(minutes * 60 * CPS)
    prompt = P.SCRIPT.format(now=_now()[0], feedback=_feedback_block(feedback, previous), topic=topic,
                             directions=directions or "（作者没有另外给出，按观点自己组织）",
                             extra=f"其他要求：{extra}\n" if extra else "", style=P.STYLES.get(style, style),
                             minutes=minutes, chars=chars, segments=max(6, round(minutes * 60 / 10)),
                             research=research_text[:40000] or "（没有联网调研，只用模型自己确定的常识，具体数字写进 checks）")
    data = await writer.ask_json(P.SCRIPT_SYSTEM, prompt, max_tokens=16000,
                                 temperature=0.9 if (feedback or previous) else 0.6)
    segs = []
    for x in (data.get("segments") if isinstance(data, dict) else []) or []:
        text = str(x.get("text") or "").strip()
        if text:
            segs.append({"text": text, "visual": str(x.get("visual") or "").strip(),
                         "queries": [str(q).strip() for q in x.get("queries") or [] if str(q).strip()][:4]})
    if not segs:
        raise RuntimeError("AI 没有写出文案")
    got = sum(len(x["text"]) for x in segs)
    if got > chars * 1.25:  # models tend to overshoot the length: one shortening pass
        ctx.progress(10, f"文案 {got} 字，超出目标约 {chars} 字，压缩…")
        try:
            short = await writer.ask_json(P.SCRIPT_SYSTEM, (
                f"下面这份分段文案一共 {got} 字，目标是约 {chars} 字（{minutes} 分钟）。请压缩到约 {chars} 字："
                "可以删掉次要的段落、合并相近的段落、精简句子，保留开头的钩子、核心观点和结尾；"
                "每段的 visual 和 queries 跟着它的解说保留。输出同样格式的 JSON（只要 segments）。\n\n"
                + json.dumps({"segments": segs}, ensure_ascii=False)), max_tokens=12000)
            new = [{"text": str(x.get("text") or "").strip(), "visual": str(x.get("visual") or "").strip(),
                    "queries": [str(q).strip() for q in x.get("queries") or [] if str(q).strip()][:4]}
                   for x in (short.get("segments") if isinstance(short, dict) else []) or []]
            new = [x for x in new if x["text"]]
            if new and sum(len(x["text"]) for x in new) < got:
                segs = new
        except Exception as e:  # noqa: BLE001 - a longer video is still a video
            log.warning("shorten script: %s", e)
    return {"title": str(data.get("title") or "")[:20], "mood": str(data.get("mood") or ""), "segments": segs,
            "checks": [str(c) for c in data.get("checks") or []], "sources": sources}


async def research_script(ctx: TaskContext, cfg: Config, sc=None, *, topic: str, directions: str = "",
                          extra: str = "", minutes: float = 5, style: str = "documentary",
                          research: str = "auto", feedback: str = "", previous: str = "") -> dict[str, Any]:
    from ..commentary.writer import Writer

    if not topic.strip():
        raise ValueError("请写出视频的观点或主题")
    writer = Writer(cfg)
    s = await make_script(ctx, cfg, writer, topic=topic, directions=directions, extra=extra, minutes=minutes,
                          style=style, research=research, feedback=feedback, previous=previous)
    chars = sum(len(x["text"]) for x in s["segments"])
    return {"script_text": script_to_text(s), "segments": len(s["segments"]), "title": s["title"],
            "summary": f"文案《{s['title']}》：{len(s['segments'])} 段，约 {chars} 字（约 {chars / CPS / 60:.1f} 分钟）。"}


# ---------------------------------------------------------------- footage planning

def _pieces_for(seg_need: float, shots: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float]:
    """Cuts the chosen shots to fill seg_need seconds -> (pieces, seconds still missing)."""
    usable = []
    for s in shots:
        a, b = s["start"] + 0.15, s["end"] - 0.15
        if b - a >= 1.5:
            usable.append((s, a, b))
    total = sum(b - a for _s, a, b in usable)
    if not usable:
        return [], seg_need
    speed = 1.0
    if total < seg_need:
        speed = min(1.3, seg_need / total)  # a little slow motion before giving up on a segment
    need_src = seg_need / speed
    pieces, left = [], need_src
    for i, (s, a, b) in enumerate(usable):
        share = left / (len(usable) - i)
        length = min(b - a, max(share, min(b - a, 2.0)))
        if left <= 0.05:
            break
        length = min(length, left)
        mid = (a + b) / 2
        st = max(a, min(mid - length / 2, b - length))
        pieces.append({"shot": s["id"], "vid": s["vid"], "url": s["url"], "start": round(st, 2),
                       "end": round(st + length, 2), "dur": round(length * speed, 3), "speed": round(speed, 3),
                       "crop": s.get("crop") or None,
                       "desc": s.get("desc", ""), "title": s.get("title", "")})
        left -= length
    return pieces, max(0.0, left * speed)


async def _pick_videos(writer, segs: list[dict[str, Any]], cands: list[dict[str, Any]], max_videos: int,
                       need: list[int] | None = None, subject: str = "") -> dict[int, list[str]]:
    seg_text = "\n".join(f"第 {k} 段：{s['visual'] or s['text'][:40]}" for k, s in enumerate(segs, 1)
                         if need is None or k in need)
    cand_text = "\n".join(f"{c['id']}：{c['title'][:90]} · {c['channel'][:30]} · {int(c['duration'] // 60)} 分 "
                          f"{int(c['duration'] % 60)} 秒{' · 作者点名的频道' if c.get('hinted') else ''}" for c in cands)
    data = await writer.ask_json(P.PICK_SYSTEM, P.PICK.format(max_videos=max_videos, segments=seg_text,
                                                              candidates=cand_text,
                                                              subject=subject.strip()[:800] or "（未给出）"),
                                 max_tokens=6000)
    ids = {c["id"] for c in cands}
    out: dict[int, list[str]] = {}
    for k, v in ((data.get("picks") if isinstance(data, dict) else {}) or {}).items():
        try:
            n = int(re.sub(r"\D", "", str(k)))
        except ValueError:
            continue
        out[n] = [x for x in (v or []) if x in ids][:2]
    return out


async def _assign(writer, segs: list[dict[str, Any]], needs: list[float], shots: list[dict[str, Any]],
                  only: list[int] | None = None) -> dict[int, tuple[list[str], int]]:
    seg_text = "\n".join(f"第 {k} 段（需要 {needs[k - 1]:.1f} 秒）：{s['text']}（画面：{s['visual']}）"
                         for k, s in enumerate(segs, 1) if only is None or k in only)
    shot_text = "\n".join(f"{s['id']}：{s['end'] - s['start']:.1f} 秒 · {s['desc']} · 适合 {s['fits'] or '-'}"
                          for s in shots)
    data = await writer.ask_json(P.ASSIGN_SYSTEM, P.ASSIGN.format(segments=seg_text, shots=shot_text), max_tokens=8000)
    known = {s["id"] for s in shots}
    out: dict[int, tuple[list[str], int]] = {}
    used: set[str] = set()
    for a in (data.get("assign") if isinstance(data, dict) else []) or []:
        try:
            n = int(a.get("seg"))
            conf = int(a.get("confidence") or 0)
        except (TypeError, ValueError):
            continue
        picked = [x for x in a.get("shots") or [] if x in known and x not in used][:3]
        used.update(picked)
        out[n] = (picked, conf)
    return out


STOCK_MIN = 6  # below this a stock picture is more likely wrong than useful: the segment keeps the previous picture


async def _thumbs(items: list[dict[str, Any]]) -> list[str | None]:
    import base64

    import httpx

    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
        async def one(it: dict[str, Any]) -> str | None:
            try:
                r = await client.get(str(it.get("thumb") or ""))
                r.raise_for_status()
                return "data:image/jpeg;base64," + base64.b64encode(r.content).decode()
            except Exception:  # noqa: BLE001
                return None
        return list(await asyncio.gather(*(one(i) for i in items)))


async def _stock_fill(ctx: TaskContext, cfg: Config, fx: Footage, seg: dict[str, Any], dur: float,
                      dst: Path) -> tuple[Path | None, str]:
    """A picture for 'dur' seconds from Pexels / Pixabay that fits the narration: queries written for stock
    libraries, candidates' thumbnails scored by the vision model against the narration, the best one (>= STOCK_MIN,
    no conflicting brand / flag / text) downloaded."""
    from .. import stock

    used: set[str] = fx.__dict__.setdefault("used_stock", set())
    writer = fx.writer
    plan = seg.get("_stock")
    if not plan:
        try:
            plan = await writer.ask_json(P.STOCK_SYSTEM, P.STOCK_PLAN.format(text=seg["text"][:160],
                                                                            visual=seg.get("visual", "")[:160]),
                                         max_tokens=800)
        except Exception as e:  # noqa: BLE001
            log.warning("stock plan: %s", e)
            plan = {}
        seg["_stock"] = plan = {"queries": [str(q) for q in (plan.get("queries") or [])][:3] if isinstance(plan, dict) else [],
                                "avoid": str(plan.get("avoid") or "") if isinstance(plan, dict) else ""}
        if not plan["queries"]:
            q = next((q for q in seg.get("queries") or [] if q.isascii()), "") or seg.get("visual") or seg["text"][:20]
            plan["queries"] = [re.sub(r"\b(footage|b-?roll|4k|official|raw|archive)\b", "", q, flags=re.I).strip() or q]
    items: dict[str, dict[str, Any]] = {}
    for q in plan["queries"]:
        try:
            res = await stock.search(cfg, q, "video", orientation="landscape", min_sec=min(dur, 6), count=5)
        except Exception as e:  # noqa: BLE001
            log.warning("stock search %s: %s", q, e)
            continue
        for it in res.get("items") or []:
            if it["id"] not in used and it.get("thumb"):
                items.setdefault(it["id"], it)
    cands = list(items.values())[:9]
    if not cands:
        return None, "素材库没有找到"
    thumbs = await _thumbs(cands)
    cands = [c for c, th in zip(cands, thumbs) if th]
    thumbs = [th for th in thumbs if th]
    parts: list[dict[str, Any]] = [{"type": "text", "text": P.STOCK_SCORE.format(
        subject=(getattr(fx, "subject", "") or "（未给出）")[:600],
        text=seg["text"][:160], visual=seg.get("visual", "")[:160], avoid=plan["avoid"] or "（无）")}]
    for k, th in enumerate(thumbs, 1):
        parts += [{"type": "text", "text": f"候选 {k}："}, {"type": "image_url", "image_url": {"url": th}}]
    async with fx.vision:
        fx.vision_calls += 1
        try:
            data = await writer.ask_json(P.STOCK_SYSTEM, parts, vision=True, max_tokens=2000)
        except Exception as e:  # noqa: BLE001
            log.warning("stock score: %s", e)
            return None, f"素材库候选没能评分：{str(e)[:80]}"
    ranked = []
    for s in (data.get("scores") if isinstance(data, dict) else []) or []:
        try:
            n, score = int(s.get("n")), float(s.get("score"))
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(cands) and not s.get("conflict"):
            ranked.append((score, cands[n - 1]))
    ranked.sort(key=lambda x: -x[0])
    for score, it in ranked:
        if score < STOCK_MIN:
            break
        try:
            got = await stock.download(cfg, it["id"], "hd")
            await fx.normalize(Path(got["path"]), dst, dur=dur, loop=True)
        except Exception as e:  # noqa: BLE001
            log.warning("stock %s: %s", it.get("id"), e)
            continue
        if await fx.verify([(1, dst, seg["text"])]):  # still contradicts the narration once seen at full size
            continue
        used.add(it["id"])
        return dst, f"{got.get('credit') or it.get('title', '')} · 匹配度 {score:g}/10"
    best = f"（最高 {ranked[0][0]:g} 分）" if ranked else ""
    return None, f"素材库里没有足够搭的画面{best}，这一段沿用上一段的画面，建议手动换"


# ---------------------------------------------------------------- the task

async def research_video(ctx: TaskContext, cfg: Config, sc: ShotcutClient, *, topic: str = "", directions: str = "",
                         extra: str = "", minutes: float = 5, style: str = "documentary", research: str = "auto",
                         script_text: str | None = None, voice: str = "news_male", voice_name: str | None = None,
                         engine: str | None = None, rate: float | None = None, bgm: dict[str, Any] | None = None,
                         subtitles: bool = True, subtitle_template: str = "", vetting: str = "strict_crop",
                         strict_vetting: bool = False,
                         title: str = "", output_dir: str | None = None, force: bool = False,
                         export: bool = True) -> dict[str, Any]:
    from ..ai import tts
    from ..ai.audio import wav_duration
    from ..commentary.writer import Writer
    from ..shortvideo import NARRATION_LUFS, VOICES, _music, _subtitle_style, _voice, timings
    from ..subtitles import segments_to_cues, to_srt

    t0 = time.time()
    writer = Writer(cfg)
    notes: list[str] = []
    bgm = bgm or {"mode": "auto"}

    # 1. script ---------------------------------------------------------------------------
    if script_text and script_text.strip():
        script = text_to_script(script_text)
    else:
        if not topic.strip():
            raise ValueError("请写出视频的观点或主题")
        script = await make_script(ctx, cfg, writer, topic=topic, directions=directions, extra=extra, minutes=minutes,
                                   style=style, research=research)
    segs = script["segments"]
    if not segs:
        raise RuntimeError("文案是空的")
    title = title or script.get("title") or segs[0]["text"][:12]
    root = Path(output_dir) if output_dir else Path.home() / "Videos" / "AICut调研视频"
    out = root / f"{_safe(title)}_{_stamp()}"
    (out / "clips").mkdir(parents=True, exist_ok=True)
    (out / "文案.txt").write_text(script_to_text(script), encoding="utf-8")

    # 2. voice-over -------------------------------------------------------------------------
    engine = engine or cfg.get("tts", "engine")
    rate = float(cfg.get("tts", "rate") or 0) if rate is None else float(rate)
    candidates = await _voice(cfg, engine, voice, voice_name)
    voice_used = ""
    durs: list[float] = []
    for k, seg in enumerate(segs, 1):
        ctx.progress(12 + 8 * k / len(segs), f"配音 {k}/{len(segs)}…")
        wav = out / "voice" / f"seg{k:02d}.wav"
        wav.parent.mkdir(exist_ok=True)
        err: Exception | None = None
        for name in ([voice_used] if voice_used else candidates):
            try:
                await tts.synthesize_to_wav(cfg, engine, seg["text"], name, rate, wav)
                voice_used, err = name, None
                break
            except Exception as e:  # noqa: BLE001
                err = e
        if err:
            raise RuntimeError(f"配音失败：{str(err)[:200]}")
        seg["wav"] = str(wav)
        durs.append(max(1.2, wav_duration(wav)))
    spans, total = timings(durs)
    starts = [0.0] + [spans[k][0] for k in range(1, len(spans))]
    needs = [round((starts[k + 1] if k + 1 < len(starts) else total) - starts[k], 3) for k in range(len(starts))]

    # 3. footage: search -> pick -> label shots -------------------------------------------------
    # strict_vetting (off by default): drop shots with a host on camera, subtitles, tickers, logos, slides or
    # picture-in-picture. Off, broadcast graphics stay in the footage, which matters for sports / esports
    # matches: their scoreboard, player cameras and logos made every real match shot "unclean", and the
    # gaps were then filled with unrelated stock footage.
    fx = Footage(ctx, cfg, writer, out, crop_subs=vetting != "strict", crop_wm=vetting == "crop_corner",
                 strict=bool(strict_vetting))
    # what the author asked for: the picker, the stock fallback and the re-search must know the subject, because
    # "some other team / some gamer" is a wrong picture when the video is about one team
    subject = "\n".join(x.strip() for x in (topic, directions, extra) if x and x.strip())
    fx.subject = subject
    channels = channels_in(topic, directions, extra)  # e.g. https://www.youtube.com/@lolesports
    ctx.progress(21, "在 YouTube 上搜素材…" + (f"（含作者点名的 {len(channels)} 个频道）" if channels else ""))
    queries = list(dict.fromkeys(q for s in segs for q in s["queries"][:3]))
    sem = asyncio.Semaphore(4)

    async def one(q: str) -> list[dict[str, Any]]:
        async with sem:
            return await fx.search(q, 8)

    async def in_channel(q: str, ch: str) -> list[dict[str, Any]]:
        async with sem:
            return await fx.search(q, 8, channel=ch)

    # inside the named channels: the first (most specific) query of every segment first, at most 14
    channel_qs = list(dict.fromkeys([*(s["queries"][0] for s in segs if s["queries"]), *queries]))[:14]
    found = await asyncio.gather(*(one(q) for q in queries),
                                 *(in_channel(q, ch) for ch in channels for q in channel_qs))
    cands = sorted({c["id"]: c for lst in found for c in lst}.values(), key=lambda c: -c["score"])
    # videos longer than the preview limit cannot be examined: do not let them take a pick
    cands = [c for c in cands if c["score"] > -4 and c["duration"] <= MAX_PREVIEW_VIDEO][:80]
    if not cands:
        raise FootageError("YouTube 上没有搜到可用的视频（检查网络，或者 AI > YouTube 视频中文配音 里先登录 YouTube）")
    max_videos = max(6, min(16, round(len(segs) * 0.5)))
    ctx.progress(28, f"AI 从 {len(cands)} 个候选里挑可能有纯素材的视频…")
    picks = await _pick_videos(writer, segs, cands, max_videos, subject=subject)
    order: list[str] = []
    for n in sorted(picks):
        for v in picks[n]:
            if v not in order:
                order.append(v)
    order = order[:max_videos]
    vno = {v: i for i, v in enumerate(order, 1)}
    seg_needs = {k: s["visual"] or s["text"][:40] for k, s in enumerate(segs, 1)}
    report: dict[str, Any] = {"videos": [], "segments": []}
    done = 0
    second = False

    async def analyze(v: str) -> None:
        nonlocal done
        wanted = {n: seg_needs[n] for n, vs in picks.items() if v in vs and n in seg_needs} or seg_needs
        try:
            shots = await fx.analyze(v, vno[v], wanted)
            ok = sum(1 for s in shots if s["ok"])
            report["videos"].append({"id": v, "title": fx.meta.get(v, {}).get("title"), "url": fx.meta.get(v, {}).get("url"),
                                     "shots": len(shots), "clean": ok,
                                     "rejected": {k: sum(1 for s in shots if k in s["issues"]) for k in
                                                  ("host", "subtitles", "subtitles_bottom", "ticker", "watermark",
                                                   "slide", "pip", "screen", "title", "blurry")}})
        except Exception as e:  # noqa: BLE001 - one video failing only loses its shots
            log.warning("analyze %s: %s", v, e)
            report["videos"].append({"id": v, "error": str(e)[:200]})
        done += 1
        ctx.progress(min(62.0, 30 + 32 * done / max(1, len(order))) if not second else 66 + 2 * done / max(1, len(order)),
                     f"逐个镜头检查素材：{done}/{len(order)} 个视频…")
    await asyncio.gather(*(analyze(v) for v in order))
    clean = [s for s in fx.shots.values() if s["ok"]]

    # 4. assign shots to segments, second pass for the gaps ------------------------------------
    ctx.progress(63, f"AI 按解说配镜头（{len(clean)} 个干净镜头）…")
    assign = await _assign(writer, segs, needs, clean) if clean else {}
    weak = [k for k in range(1, len(segs) + 1) if k not in assign or not assign[k][0] or assign[k][1] < 5]
    if weak:
        ctx.progress(66, f"{len(weak)} 段没有配到合适的画面，换搜索词再找…")
        tried = list(dict.fromkeys(q for s in segs for q in s["queries"]))
        extra_q: list[str] = []
        try:
            gaps = await writer.ask_json(P.GAP_SYSTEM, P.GAP.format(
                segments="\n".join(f"第 {k} 段：{segs[k - 1]['text'][:80]}（想要：{segs[k - 1]['visual'][:80]}）" for k in weak),
                subject=subject.strip()[:800] or "（未给出）",
                tried="\n".join(tried[:40])), max_tokens=3000)
            for g in (gaps.get("gaps") if isinstance(gaps, dict) else []) or []:
                extra_q += [str(q).strip() for q in g.get("queries") or [] if str(q).strip()][:3]
        except Exception as e:  # noqa: BLE001 - fall back to the original wording
            log.warning("gap queries: %s", e)
        if not extra_q:
            extra_q = [q for k in weak for q in segs[k - 1]["queries"][:2] + [segs[k - 1]["visual"]] if q]
        extra_q = list(dict.fromkeys(extra_q))[:24]
        more = await asyncio.gather(*(one(q) for q in extra_q),
                                    *(in_channel(q, ch) for ch in channels for q in extra_q[:8]))
        fresh = [c for c in sorted({c["id"]: c for lst in more for c in lst}.values(), key=lambda c: -c["score"])
                 if c["id"] not in vno and c["score"] > -4 and c["duration"] <= MAX_PREVIEW_VIDEO][:40]
        if fresh:
            picks2 = await _pick_videos(writer, segs, fresh, max(3, min(8, 2 * len(weak))), need=weak,
                                        subject=subject)
            new = list(dict.fromkeys(v for vs in picks2.values() for v in vs))[:8]
            for v in new:
                vno[v] = len(vno) + 1
            order += new
            for n, vs in picks2.items():
                picks.setdefault(n, []).extend(vs)
            second = True
            await asyncio.gather(*(analyze(v) for v in new))
            used = {x for k, (ids, _c) in assign.items() if k not in weak for x in ids}
            clean = [s for s in fx.shots.values() if s["ok"] and s["id"] not in used]
            if clean:
                assign.update(await _assign(writer, segs, needs, clean, only=weak))

    # 5. cut, download, verify -------------------------------------------------------------------
    used_shots: set[str] = {x for ids, _c in assign.values() for x in ids}
    credits: list[str] = []
    seg_clips: list[list[Path]] = [[] for _ in segs]
    seg_info: list[dict[str, Any]] = [{} for _ in segs]
    fetched = 0

    def spare_for(k: int) -> list[dict[str, Any]]:
        return sorted((s for s in fx.shots.values() if s["ok"] and s["id"] not in used_shots),
                      key=lambda s: (k not in s["fits"], -(s["end"] - s["start"])))

    async def build(k: int) -> None:
        nonlocal fetched
        seg, need = segs[k - 1], needs[k - 1]
        ids, conf = assign.get(k, ([], 0))
        pieces, missing = _pieces_for(need, [fx.shots[i] for i in ids]) if ids else ([], need)
        files: list[Path] = []
        info: dict[str, Any] = {"seg": k, "text": seg["text"], "visual": seg["visual"], "confidence": conf,
                                "pieces": [], "fallback": ""}
        for j, p in enumerate(pieces, 1):
            dst = out / "clips" / f"seg{k:02d}_{j}.mp4"
            try:
                files.append(await fx.fetch(p, dst))
                info["pieces"].append(p)
            except FootageError as e:
                log.warning("fetch seg %d piece %d: %s", k, j, e)
                missing += p["dur"]
        if missing > 0.3:
            dst = out / "clips" / f"seg{k:02d}_stock.mp4"
            path, credit = await _stock_fill(ctx, cfg, fx, seg, missing, dst)
            if path:
                files.append(path)
                credits.append(f"第 {k} 段：{credit}")
                info["fallback"] = f"素材库：{credit}"
            else:
                info["fallback"] = credit
        seg_clips[k - 1] = files
        seg_info[k - 1] = info
        fetched += 1
        ctx.progress(68 + 12 * fetched / len(segs), f"下载并处理素材：{fetched}/{len(segs)} 段…")

    sem_b = asyncio.Semaphore(3)

    async def build_limited(k: int) -> None:
        async with sem_b:
            await build(k)
    await asyncio.gather(*(build_limited(k) for k in range(1, len(segs) + 1)))

    ctx.progress(81, "复查成片素材（露脸 / 字幕 / 水印）…")
    flat = [(n, p, segs[k]["text"]) for n, (k, p) in
            enumerate(((k, p) for k, files in enumerate(seg_clips) for p in files), 1)]
    owner = {n: (k, j) for n, (k, j) in enumerate(((k, j) for k, files in enumerate(seg_clips) for j in range(len(files))),
                                                      1)}
    bad = await fx.verify(flat)
    for n, issues in bad.items():
        k, j = owner[n]
        if set(issues) == {"mismatch"} and not any(k + 1 in s["fits"] for s in spare_for(k + 1)[:3]):
            continue  # "not quite the right picture" alone is only worth fixing with a shot made for this segment
        old = seg_clips[k][j]
        piece_dur = float((await _probe_dur(cfg, old)) or 3)
        replaced = False
        for s in spare_for(k + 1)[:3]:
            pieces, _m = _pieces_for(piece_dur, [s])
            if not pieces:
                continue
            used_shots.add(s["id"])
            try:
                new = await fx.fetch(pieces[0], old.with_name(old.stem + "_r.mp4"))
            except FootageError:
                continue
            again = await fx.verify([(1, new, segs[k]["text"])])
            if not again:
                seg_clips[k][j] = new
                seg_info[k]["pieces"].append(dict(pieces[0], replaced=f"复查发现 {','.join(issues)}，已替换"))
                replaced = True
                break
        if not replaced:
            dst = old.with_name(old.stem + "_stock.mp4")
            path, credit = await _stock_fill(ctx, cfg, fx, segs[k], piece_dur, dst)
            if path:
                seg_clips[k][j] = path
                credits.append(f"第 {k + 1} 段：{credit}")
                seg_info[k]["fallback"] = f"复查不通过（{','.join(issues)}），换成素材库：{credit}"
            else:
                notes.append(f"第 {k + 1} 段有一个镜头复查发现 {','.join(issues)}，没有找到替换素材，请在时间线上手动换掉")
    empty = [k + 1 for k, files in enumerate(seg_clips) if not files]
    if len(empty) == len(segs):
        raise FootageError("所有段落都没有找到干净的素材")

    # 6. timeline -------------------------------------------------------------------------
    ctx.progress(84, "在 AICut 里搭建时间线…")
    from ..commentary.media import loudness

    await sc.call("project.new", force=force, profile={"width": W, "height": H, "fps": FPS})
    vclips: list[dict[str, Any]] = []
    last_good: list[Path] = []
    for k, files in enumerate(seg_clips):
        # nothing at all for this segment: hold the previous picture (the next one when it is the first segment)
        files = files or last_good or next((f for f in seg_clips if f), [])
        pos = starts[k]
        seg_end = starts[k] + needs[k]
        lens = [(f, float(await _probe_dur(cfg, f) or 0)) for f in files]
        lens = [(f, d) for f, d in lens if d > 0.1]
        i = 0
        while lens and pos < seg_end - 0.05 and i < 4 * len(lens):  # clips a little short: cycle them, never black
            f, d = lens[i % len(lens)]
            d = min(d, seg_end - pos)
            vclips.append({"path": str(f), "in_sec": 0.0, "out_sec": round(d, 3), "position_sec": round(pos, 3)})
            pos += d
            i += 1
        if files:
            last_good = files
    first = await sc.call("timeline.insert", path=vclips[0]["path"], in_sec=0, out_sec=vclips[0]["out_sec"])
    v_track = first["track"]
    if len(vclips) > 1:
        await sc.call("timeline.place_clips", track=v_track, clips=vclips[1:], label="调研视频：画面")
    await sc.call("timeline.track", track=v_track, name="画面")
    a_track = (await sc.call("timeline.add_track", type="audio"))["track"]
    aclips = []
    for (a, _b), seg, d in zip(spans, segs, durs):
        lufs = await loudness(cfg, Path(seg["wav"]))
        gain = max(-12.0, min(12.0, NARRATION_LUFS - lufs)) if lufs is not None else 0.0
        aclips.append({"path": seg["wav"], "in_sec": 0, "out_sec": round(d, 3), "position_sec": a,
                       "gain_db": round(gain, 1)})
    await sc.call("timeline.place_clips", track=a_track, clips=aclips, label="调研视频：配音")
    await sc.call("timeline.track", track=a_track, name="配音")
    if title:
        await sc.call("timeline.add_text", text=title, position_sec=0.2, duration_sec=min(3.5, total / 4),
                      font="Microsoft YaHei", color="#ffffffff", outline_color="#cc000000", outline=4,
                      halign="center", valign="middle", geometry="12%/38%:76%x16%")
    if subtitles:
        cues = segments_to_cues([{"start": a, "end": b, "text": s["text"]} for (a, b), s in zip(spans, segs)], 20)
        srt = out / "字幕.srt"
        srt.write_text(to_srt(cues), encoding="utf-8", newline="\n")
        imported = await sc.call("subtitles.import", path=str(srt), name="解说字幕", language="chi")
        style_ = await _subtitle_style(cfg, subtitle_template, "landscape", notes)
        style_["geometry"] = "10%/82%:80%x10%"
        await sc.call("subtitles.burn_in", name=imported["name"], **style_)
    mood = script.get("mood") or "史诗"
    music, music_note = await _music(ctx, cfg, bgm, mood, "", total, notes, credits)
    if music:
        from ..commentary import mix as mix_lib
        from ..commentary.media import probe
        from ..shortvideo import BGM_UNDER_VOICE

        levelled = await mix_lib.level_bgm(cfg, music, out)
        gain = NARRATION_LUFS - BGM_UNDER_VOICE - (-23.0)
        mdur = (await probe(cfg, levelled))["duration"] or total
        m_track = (await sc.call("timeline.add_track", type="audio"))["track"]
        mclips, pos = [], 0.0
        while pos < total - 0.05:
            seg_len = min(mdur, total - pos)
            mclips.append({"path": str(levelled), "in_sec": 0, "out_sec": round(seg_len, 3),
                           "position_sec": round(pos, 3), "gain_db": gain})
            pos += seg_len
        await sc.call("timeline.place_clips", track=m_track, clips=mclips, label="调研视频：配乐")
        await sc.call("timeline.track", track=m_track, name="配乐")
        st = await sc.call("timeline.state", blanks=False, verbose=False)
        placed = st["tracks"][m_track]["clips"]
        if placed:
            await sc.call("timeline.fade", uuid=placed[0]["uuid"], in_sec=0.8)
            await sc.call("timeline.fade", uuid=placed[-1]["uuid"], out_sec=min(3.0, total / 4))
    st = await sc.call("timeline.state", blanks=False, verbose=False)
    vs = st["tracks"][v_track]["clips"]
    if vs:
        await sc.call("timeline.fade", uuid=vs[0]["uuid"], in_sec=0.6)
        await sc.call("timeline.fade", uuid=vs[-1]["uuid"], out_sec=min(1.2, total / 4))
    safe = _safe(title, 40)
    project = out / f"{safe}.mlt"
    await sc.call("project.save", path=str(project))
    await sc.call("player.seek", position=0)

    # 7. report -----------------------------------------------------------------------------
    report["segments"] = seg_info
    report["vision_calls"] = fx.vision_calls
    report["llm_calls"] = writer.calls
    (out / "素材报告.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    src_lines = ["# 素材来源（YouTube 视频和使用的时间段）", ""]
    for info in seg_info:
        for p in info.get("pieces") or []:
            src_lines.append(f"第 {info['seg']} 段：{p['title']} {p['url']}&t={int(p['start'])}s "
                             f"（{p['start']:.1f}-{p['end']:.1f} 秒）{'· 裁掉了字幕 / 角标' if p.get('crop') else ''}")
        if info.get("fallback"):
            src_lines.append(f"第 {info['seg']} 段：{info['fallback']}")
    if credits:
        src_lines += ["", "# 其他素材 / 配乐署名"] + credits
    if script.get("sources"):
        src_lines += ["", "# 调研资料"] + [f"- {s.get('title', '')} {s.get('url', '')}" for s in script["sources"]]
    (out / "素材来源.txt").write_text("\n".join(src_lines) + "\n", encoding="utf-8")

    video: str | None = None
    export_line = "时间线上可以换镜头、改字幕；满意后 AI > 快速导出 MP4。"
    if export:
        from ..pipelines import export_result

        video, export_line = await export_result(ctx, sc, out / f"{safe}.mp4", 90, 99.5)
    yt_pieces = sum(len(i.get("pieces") or []) for i in seg_info)
    stock_n = sum(1 for i in seg_info if str(i.get("fallback", "")).startswith(("素材库", "复查")))
    rejected = sum(v.get("shots", 0) - v.get("clean", 0) for v in report["videos"])
    vlabel = f"{VOICES.get(voice, (voice,))[0]}（{voice_used}）"
    summary = (f"调研视频完成：《{title}》{total / 60:.1f} 分钟，{len(segs)} 段解说。\n"
               f"素材：看了 {len(order)} 个 YouTube 视频的 {len(fx.shots)} 个镜头，弃用 {rejected} 个（露脸 / 字幕 / 水印 / 幻灯片等），"
               f"用了 {yt_pieces} 段 YouTube 镜头" + (f"，{stock_n} 段用素材库补" if stock_n else "") + "。\n"
               f"配音：{vlabel}；配乐：{music_note}（{mood}）。\n"
               + "".join(f"注意：{x}\n" for x in notes)
               + (f"注意：第 {', '.join(map(str, empty))} 段没有找到素材，沿用了上一段的画面\n" if empty else "")
               + f"素材来源和每段用的时间点：{out / '素材来源.txt'}\n工程：{project}\n用时 {(time.time() - t0) / 60:.0f} 分钟。\n"
               + export_line)
    return {"summary": summary, "project": str(project), "video": video, "folder": str(out), "duration_sec": total,
            "segments": len(segs), "title": title, "report": str(out / "素材报告.json"),
            "llm_calls": writer.calls, "vision_calls": fx.vision_calls}


async def _probe_dur(cfg: Config, path: Path) -> float | None:
    from ..commentary.media import probe

    try:
        return float((await probe(cfg, path)).get("duration") or 0)
    except Exception:  # noqa: BLE001
        return None
