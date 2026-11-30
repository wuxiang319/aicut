"""人脸识别认人: which named person is on the screen in a dialogue-free stretch.

The vision model that describes the picture cannot tell a face from a face: the heroine is "短发女子" in one window and
"伤者" in the next, and in the next episode nobody remembers her at all. Here the faces are found locally (OpenCV YuNet +
SFace in the local Python, ai/face_worker.py) on a frame every STEP seconds of the whole file, and grouped into clusters
(F01, F02 … one per face). The clusters get names from, in this order:
1. the series face bank (aicut-faces.json next to the episodes): the named faces of the earlier episodes;
2. portraits of the cast (castphotos.py, IMDb), mapped to the Chinese names of the cast;
3. the vision model after the storyline is known: a sheet of a cluster's crops, the lines said while it is on screen and the
   cast with their looks (name_clusters).
The vision model is told per window which clusters are on which frames ("F03=姜在熙（第1、3帧）"); a face without a name yet is
written as "〔F07:黑衣男子〕" in the description and resolved once the clusters are named (names.resolve_marks).

Everything here degrades to the old way: no local Python with OpenCV, no models (and no internet to fetch them), or a failure
of the worker leaves the run without face tags."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Any

from ..config import Config

log = logging.getLogger("aicut.commentary.faces")

WORKER = Path(__file__).resolve().parent.parent / "ai" / "face_worker.py"
MODELS = {
    "detector": ("face_detection_yunet_2023mar.onnx",
                 "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
                 200_000),
    "recognizer": ("face_recognition_sface_2021dec.onnx",
                   "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
                   30_000_000),
}
STEP = 2.0            # seconds between the frames that are scanned
WIDTH = 960           # px width of the scanned frames
BANK_FILE = "aicut-faces.json"
# Measured on a Korean drama (6 minutes of two episodes): the clusters of one person in two episodes are 0.81~0.95 apart,
# two different people up to 0.61; IMDb headshots of people who are not in the episode reach 0.40 (SFace's own "same
# person" threshold, 0.363, would have named strangers).
BANK_SIM = 0.70       # cosine of a cluster with a face of the bank to take its name
REF_SIM = 0.45        # ... with a cast portrait (other light, other make-up, years apart)
MARGIN = 0.06         # the best name must beat the second best (another name) by this much
BANK_MIN = 5          # a named cluster needs this many faces to go into the bank
BANK_LOOKS = 3        # embeddings kept per person (a different look: other hair, other light)
SAME_LOOK = 0.8       # a bank face this close to a stored one is the same look (else kept as another look)
ASK_MAX = 14          # clusters the vision model is asked to name
ASK_MIN = 4           # ... with at least this many faces
PORTRAITS = 4         # portraits attached to one vision request

RULE = ("有的段落附了“人脸识别”：同一个代号（如 F03）就是同一张脸。写了名字的（F03=姜在熙）直接用这个名字；"
        "只有代号、还没认出名字的人，在 text 里写成“〔F07:称呼〕”（称呼看得出身份就写身份，如“〔F07:保镖〕”，否则写外貌，"
        "如“〔F07:黑衣男子〕推开仓库门”），代号原样保留，前后段落同一个代号用同一个称呼。人脸识别没列出的人照常按人物表认。")


def enabled(cfg: Config, param: Any = None) -> bool:
    if param is not None:
        return bool(param)
    try:
        v = cfg.get("commentary", "face_id")
    except (AttributeError, KeyError, StopIteration):
        return True
    return True if v is None else bool(v)


def cos(a: list[float], b: list[float]) -> float:
    """Cosine of two embeddings (both are L2-normalised by the worker; normalised again for safety)."""
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def best_names(clusters: list[dict[str, Any]], refs: list[dict[str, Any]], threshold: float,
               margin: float = MARGIN, min_n: int = 3) -> dict[str, tuple[str, float]]:
    """refs: [{name, emb}] (several per name allowed) -> {cluster id: (name, similarity)} for the clusters whose best name is
    clear: at least `threshold`, and `margin` above the best other name."""
    out: dict[str, tuple[str, float]] = {}
    for c in clusters:
        if int(c.get("n") or 0) < min_n or not c.get("centroid"):
            continue
        per: dict[str, float] = {}
        for r in refs:
            if r.get("name") and r.get("emb"):
                s = cos(c["centroid"], r["emb"])
                per[r["name"]] = max(per.get(r["name"], -1.0), s)
        if not per:
            continue
        ranked = sorted(per.items(), key=lambda kv: -kv[1])
        name, sim = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else -1.0
        if sim >= threshold and sim - second >= margin:
            out[c["id"]] = (name, round(sim, 3))
    return out


def _data_url(path: str | Path | None) -> str | None:
    try:
        return "data:image/jpeg;base64," + base64.b64encode(Path(path).read_bytes()).decode() if path else None
    except OSError:
        return None


class Faces:
    """The face clusters of one source file and the names they have been given."""

    def __init__(self, data: dict[str, Any]):
        self.clusters: list[dict[str, Any]] = [c for c in data.get("clusters") or [] if isinstance(c, dict) and c.get("id")]
        self.by_id = {c["id"]: c for c in self.clusters}
        self.named: dict[str, str] = {}      # cluster id -> name
        self.how: dict[str, str] = {}        # cluster id -> where the name came from (bank / photo / look)
        self.roles: dict[str, str] = {}      # cluster id -> what an unnamed person is (保镖)

    def name(self, found: dict[str, tuple[str, float]], how: str) -> int:
        n = 0
        for cid, (name, _sim) in found.items():
            if cid in self.by_id and cid not in self.named:
                self.named[cid], self.how[cid] = name, how
                n += 1
        return n

    def unnamed(self) -> list[dict[str, Any]]:
        return [c for c in self.clusters if c["id"] not in self.named]

    def present(self, a: float, b: float, pad: float = 1.0) -> list[tuple[str, list[float]]]:
        """[(cluster id, [times the face is seen])] between a and b, the most seen first."""
        out = []
        for c in self.clusters:
            ts = [float(m[0]) for m in c.get("members") or [] if a - pad <= float(m[0]) <= b + pad]
            if ts:
                out.append((c["id"], ts))
        out.sort(key=lambda x: -len(x[1]))
        return out

    def note(self, a: float, b: float, times: list[float] | None = None) -> str:
        """"人脸识别：F03=姜在熙（第1、3帧）；F07（未认出，第2帧）" for a window, "" when no known face is in it. times: the
        absolute times of the frames the vision model sees (for the frame numbers)."""
        rows = []
        for cid, ts in self.present(a, b):
            frames = []
            if times:
                for t in ts:
                    k = min(range(len(times)), key=lambda i: abs(times[i] - t))
                    if abs(times[k] - t) <= max(1.2, STEP * 0.6) and k + 1 not in frames:
                        frames.append(k + 1)
            where = ("第" + "、".join(str(f) for f in sorted(frames)) + "帧") if frames else ""
            if cid in self.named:
                rows.append(f"{cid}={self.named[cid]}" + (f"（{where}）" if where else ""))
            else:
                rows.append(f"{cid}（未认出" + (f"，{where}" if where else "") + "）")
        return ("人脸识别：" + "；".join(rows[:6])) if rows else ""

    def portrait(self, cid: str) -> str | None:
        c = self.by_id.get(cid) or {}
        crops = c.get("crops") or []
        return _data_url(crops[0]) if crops else None

    def portraits_for(self, spans: list[tuple[float, float]], limit: int = PORTRAITS) -> list[tuple[str, str]]:
        """[(name, data url)] of the named people seen in these windows (the most seen first)."""
        count: dict[str, int] = {}
        for a, b in spans:
            for cid, ts in self.present(a, b):
                if cid in self.named:
                    count[cid] = count.get(cid, 0) + len(ts)
        out, seen = [], set()
        for cid in sorted(count, key=lambda k: -count[k]):
            name = self.named[cid]
            if name in seen:
                continue
            url = self.portrait(cid)
            if url:
                out.append((name, url))
                seen.add(name)
            if len(out) >= limit:
                break
        return out

    def stats(self) -> dict[str, Any]:
        return {"clusters": len(self.clusters), "faces": sum(int(c.get("n") or 0) for c in self.clusters),
                "named": {cid: f"{name}（{self.how.get(cid, '')}）" for cid, name in self.named.items()},
                "roles": dict(self.roles)}


# --- the series face bank ----------------------------------------------------------------------------------------------
class FaceBank:
    """Named faces of a series: {"people": [{"name", "embs": [[128]], "n"}]} in aicut-faces.json next to the episodes."""

    def __init__(self, path: Path):
        self.path = path
        self.people: list[dict[str, Any]] = []

    def load(self) -> "FaceBank":
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.people = [p for p in data.get("people") or [] if isinstance(p, dict) and p.get("name") and p.get("embs")]
        except (OSError, ValueError):
            self.people = []
        return self

    def save(self) -> None:
        try:
            self.path.write_text(json.dumps({"people": self.people}, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            log.warning("face bank not saved: %s", e)

    def refs(self) -> list[dict[str, Any]]:
        return [{"name": p["name"], "emb": e} for p in self.people for e in p["embs"]]

    def add(self, name: str, emb: list[float], n: int) -> None:
        p = next((x for x in self.people if x["name"] == name), None)
        if p is None:
            self.people.append({"name": name, "embs": [emb], "n": n})
            return
        p["n"] = int(p.get("n") or 0) + n
        sims = [cos(emb, e) for e in p["embs"]]
        k = max(range(len(sims)), key=lambda i: sims[i])
        if sims[k] >= SAME_LOOK:     # the same look: the stored face moves a little towards this one
            mixed = [0.7 * a + 0.3 * b for a, b in zip(p["embs"][k], emb)]
            norm = math.sqrt(sum(v * v for v in mixed)) or 1.0
            p["embs"][k] = [round(v / norm, 5) for v in mixed]
        elif len(p["embs"]) < BANK_LOOKS:
            p["embs"].append(emb)

    def learn(self, faces: Faces) -> int:
        """The named clusters of an episode go into the bank (the names of the vision model only when it was sure)."""
        n = 0
        for cid, name in faces.named.items():
            c = faces.by_id.get(cid)
            if c and int(c.get("n") or 0) >= BANK_MIN and c.get("centroid"):
                self.add(name, c["centroid"], int(c["n"]))
                n += 1
        return n

    def rename(self, old: str, new: str) -> None:
        for p in self.people:
            if p["name"] == old:
                p["name"] = new


# --- running the worker ------------------------------------------------------------------------------------------------
def models_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "aicut" / "models"
    base.mkdir(parents=True, exist_ok=True)
    return base


async def ensure_models() -> dict[str, str]:
    """The two ONNX models (about 40 MB), downloaded once into %LOCALAPPDATA%\\aicut\\models."""
    import httpx

    out = {}
    for key, (name, url, min_size) in MODELS.items():
        p = models_dir() / name
        if not p.exists() or p.stat().st_size < min_size:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=20), follow_redirects=True) as client:
                r = await client.get(url)
                r.raise_for_status()
                if len(r.content) < min_size:
                    raise RuntimeError(f"人脸模型下载不完整：{name}")
                tmp = p.with_suffix(".part")
                tmp.write_bytes(r.content)
                tmp.replace(p)
        out[key] = str(p)
    return out


async def run_worker(cfg: Config, command: str, timeout: float = 1800, **request: Any) -> dict[str, Any]:
    python = cfg.get("asr", "local_python")
    if not python or not Path(python).exists():
        raise RuntimeError("人脸识别需要本地 Python（装有 opencv-python 和 numpy，AI 设置 > 语音识别 > Whisper 的 Python）")
    tmp = Path(tempfile.gettempdir())
    out = tmp / f"aicut-faces-{uuid.uuid4().hex}.json"
    req = tmp / f"aicut-faces-req-{uuid.uuid4().hex}.json"
    req.write_text(json.dumps({"command": command, "output": str(out), **request}, ensure_ascii=False), encoding="utf-8")
    proc = await asyncio.create_subprocess_exec(
        python, "-X", "utf8", str(WORKER), str(req), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill()
        raise
    finally:
        req.unlink(missing_ok=True)
    if not out.exists():
        raise RuntimeError(f"人脸识别失败：{err.decode('utf-8', 'replace')[-400:]}")
    result = json.loads(out.read_text(encoding="utf-8"))
    out.unlink(missing_ok=True)
    if not result.get("ok"):
        msg = str(result.get("error", ""))
        if "No module named 'cv2'" in msg:
            msg = "本地 Python 没有安装 OpenCV（pip install opencv-python）"
        raise RuntimeError(f"人脸识别失败：{msg}")
    return result


async def scan(cfg: Config, src: Path, work: Path, progress=None) -> dict[str, Any]:
    """Frames of the whole file every STEP seconds -> face clusters (crops in <work>/faces). Not cached here (the caller)."""
    from ..ai.audio import find_ffmpeg
    from .media import _run

    models = await ensure_models()
    crops = work / "faces"
    shutil.rmtree(crops, ignore_errors=True)
    with tempfile.TemporaryDirectory(prefix="aicut-faces-") as tmp:
        exe, env = find_ffmpeg(cfg)
        if progress:
            progress("人脸识别：抽帧…")
        rc, _, err = await _run(exe, ["-hide_banner", "-loglevel", "error", "-threads", "0", "-i", str(src), "-an", "-sn",
                                      "-vf", f"fps=1/{STEP:g},scale={WIDTH}:-2", "-q:v", "3",
                                      str(Path(tmp) / "%06d.jpg")], env)
        if rc != 0:
            raise RuntimeError(f"人脸识别抽帧失败：{err.strip()[-300:]}")
        for f in Path(tmp).glob("*.jpg"):     # file name = time in ms (the fps filter's frame k is at k * STEP)
            f.rename(f.with_name(f"{int(round((int(f.stem) - 1) * STEP * 1000))}.jpg"))
        if progress:
            progress("人脸识别：找人脸、按长相分组…")
        res = await run_worker(cfg, "scan", frames=tmp, crops=str(crops), **models)
    return {"clusters": res.get("clusters") or [], "frames": res.get("frames"), "faces": res.get("faces"), "step": STEP}


async def embed_images(cfg: Config, images: list[dict[str, str]]) -> list[dict[str, Any]]:
    """[{key, path}] portraits -> [{key, emb}]."""
    if not images:
        return []
    models = await ensure_models()
    res = await run_worker(cfg, "embed", timeout=600, images=images, **models)
    return res.get("refs") or []


# --- naming by the vision model ----------------------------------------------------------------------------------------
async def name_clusters(writer: Any, faces: Faces, cast_rows: str, names: list[str],
                        segments: list[dict[str, Any]], batch: int = 6) -> dict[str, Any]:
    """The big clusters that have no name yet are shown to the vision model (four crops each) with the lines said while the
    face is on screen and the cast with their looks: it names the ones it is sure of, and says what the others are (保镖)."""
    todo = [c for c in faces.unnamed() if int(c.get("n") or 0) >= ASK_MIN and c.get("sheet")][:ASK_MAX]
    stats: dict[str, Any] = {"asked": len(todo), "named": 0, "roles": 0}
    if not todo or not cast_rows.strip():
        return stats
    known = "；".join(f"{cid}={n}" for cid, n in faces.named.items())

    def lines_of(c: dict[str, Any]) -> str:
        ts = [float(m[0]) for m in c.get("members") or []]
        got = []
        for s in segments:
            if any(float(s["start"]) - 1.0 <= t <= float(s["end"]) + 1.0 for t in ts):
                txt = s["text"].strip()
                if txt and txt not in got:
                    got.append(txt)
        return " / ".join(got[:6])[:220]

    def clock(c: dict[str, Any]) -> str:
        ts = [float(m[0]) for m in c.get("members") or []]
        pick = [ts[0], ts[len(ts) // 2], ts[-1]] if ts else []
        return "、".join(f"{t // 60:.0f}:{t % 60:02.0f}" for t in pick)

    async def ask(group: list[dict[str, Any]]) -> None:
        content: list[dict[str, Any]] = [{"type": "text", "text": (
            "下面是从一部影片里按长相自动分出来的几组人脸，每组一张图（同一个人的 4 张截图），附上这张脸出现的时间、"
            "这张脸在画面上时说过的台词。请对照人物表认人：\n"
            "- 能确定是人物表里的谁（长相、性别、年龄、辨认特征对得上，台词也对得上），name 写他的名字，sure 写 true；\n"
            "- 拿不准就 name 留空，不要猜；没有名字的配角写 role（看得出的身份：保镖、警察、医生、秘书、记者、路人……）；\n"
            "- 两组可以是同一个人（换了发型或光线）。\n"
            f"人物表：\n{cast_rows}\n" + (f"已经认出的：{known}\n" if known else "")
            + '只输出 JSON：{"faces": [{"id": "F07", "name": "", "role": "保镖", "sure": false}]}')}]
        for c in group:
            url = _data_url(c["sheet"])
            if not url:
                continue
            content.append({"type": "text", "text": f"{c['id']}（{c['n']} 次，出现在 {clock(c)}）｜台词：{lines_of(c) or '（无）'}"})
            content.append({"type": "image_url", "image_url": {"url": url}})
        try:
            data = await writer.ask_json("你是细心的影视审片员，负责认人。只输出 JSON。", content, vision=True, temperature=0.2)
        except Exception as e:  # noqa: BLE001 - the clusters stay unnamed
            stats["error"] = str(e)[:200]
            return
        for r in (data.get("faces") if isinstance(data, dict) else data) or []:
            if not isinstance(r, dict):
                continue
            cid = str(r.get("id") or "")
            if cid not in faces.by_id or cid in faces.named:
                continue
            name = str(r.get("name") or "").strip()
            if name and r.get("sure") and name in names:
                faces.named[cid], faces.how[cid] = name, "look"
                stats["named"] += 1
            elif str(r.get("role") or "").strip():
                faces.roles[cid] = str(r["role"]).strip()[:8]
                stats["roles"] += 1

    await asyncio.gather(*(ask(todo[i:i + batch]) for i in range(0, len(todo), batch)))
    return stats
