"""Timing and the HyperFrames document.

Timing: every shot lasts as long as its narration needs (or its reveals, without narration); cuts move onto the
music's beats when beat sync is on; reveals ("cues") inside a shot are spread over its narration and snap to
beats too; transitions are split at the cut (out half / in half) so shots rendered one by one join seamlessly.
The same numbers give the sound effects."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from . import shots as shot_lib

HERE = Path(__file__).parent
ENGINE_PARTS = ["e1_core.js", "e2_bg.js", "e3_fx.js", "e4_shots_a.js", "e4_shots_b.js", "e4_shots_c.js", "e5_run.js"]
GSAP = "https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"
FPS = 30

LEAD, GAP, TAIL, END_HOLD = 0.32, 0.14, 0.5, 0.9
PACE = {"slow": 1.18, "normal": 1.0, "fast": 0.84}
TRANS_D = {"calm": 0.7, "normal": 0.56, "intense": 0.44}
SLAMS = {"calm": 0, "normal": 1, "intense": 3}
THROUGH = ["bars", "iris", "flash", "zoom", "slide", "glitch", "cut"]
OVERLAP_TO_THROUGH = {"whip": "slide", "dissolve": "zoom", "wipe": "bars"}
STYLE_TRANS = {
    "tech": ["zoom", "bars", "slide", "iris", "flash"], "neon": ["flash", "glitch", "zoom", "slide"],
    "circuit": ["glitch", "bars", "zoom", "slide"], "blueprint": ["slide", "bars", "iris", "zoom"],
    "swiss": ["bars", "slide", "cut", "iris"], "flat": ["iris", "bars", "zoom", "slide"],
    "aurora": ["zoom", "flash", "iris", "slide"], "minimal": ["slide", "zoom", "cut", "bars"],
    "chalk": ["slide", "zoom", "cut", "iris"], "terminal": ["glitch", "cut", "flash", "glitch"],
    "memphis": ["iris", "bars", "slide", "zoom"], "ink": ["zoom", "flash", "slide", "zoom"],
}
FILM_OVERLAP = {"slide": "whip", "zoom": "dissolve"}  # in whole-film renders some cuts become real overlaps
SFX_FILES = {"impact": ["impact-bass-1", "impact-bass-2"], "sparkle": ["sparkle"], "pop": ["pop"],
             "glitch": ["glitch-1", "glitch-3"], "chime": ["chime"], "whoosh_short": ["whoosh-short"],
             "whoosh": ["whoosh"], "whoosh_cinematic": ["whoosh-cinematic"], "ping": ["ping"], "click": ["click"],
             "typing": ["typing"], "riser": ["riser"]}
SFX_DIR = HERE / "sfx"


def frames(t: float) -> float:
    return round(round(t * FPS) / FPS, 4)


def subtitle_top(orientation: str) -> float:
    return {"portrait": 0.80, "square": 0.85}.get(orientation, 0.87)


def _snap(t: float, beats: list[float], lo: float, hi: float, strong: set[int] | None = None) -> float:
    """The beat in [t+lo, t+hi] closest to t (strong beats preferred a little); t when there is none."""
    best, cost = t, None
    for i, b in enumerate(beats):
        if b < t + lo:
            continue
        if b > t + hi:
            break
        c = abs(b - t) - (0.12 if strong and i in strong else 0.0)
        if cost is None or c < cost:
            best, cost = b, c
    return best


def plan_timing(shots: list[dict[str, Any]], *, beats: list[float], strength: list[float], beat_sync: bool,
                energy: str, pace: str, transition: str, style: str, film: bool) -> float:
    """Fills every shot with start, T, cues, tin, tout, slam and voice_at. Returns the total length."""
    k = PACE.get(pace, 1.0)
    use_beats = beats if beat_sync and beats else []
    strong: set[int] = set()
    if use_beats and strength:
        med = sorted(strength)[len(strength) // 2]
        strong = {i for i, s in enumerate(strength) if s >= med * 1.15}
    t = 0.0
    n = len(shots)
    for i, s in enumerate(shots):
        cues_n = shot_lib.cue_count(s["type"], s["content"])
        vd = [float(v["dur"]) for v in s.get("voice") or []]
        vtot = sum(vd) + GAP * max(0, len(vd) - 1)
        base = shot_lib.TYPES[s["type"]]["min"] * k
        need = max(base, LEAD + vtot + TAIL) if vd else base + 0.32 * cues_n * k
        s["start"] = frames(t)
        end = t + need
        if use_beats and i < n - 1:
            voice_end = t + LEAD + vtot
            end = max(_snap(end, use_beats, -0.12, 0.7, strong), voice_end + 0.18)
        end = frames(end)
        s["T"] = round(end - s["start"], 4)
        # narration: one sentence after another from LEAD
        at, pos = [], s["start"] + LEAD
        for d in vd:
            at.append(round(pos, 3))
            pos += d + GAP
        s["voice_at"] = at
        t = end
    shots[-1]["T"] = round(shots[-1]["T"] + END_HOLD, 4)
    total = frames(shots[-1]["start"] + shots[-1]["T"])

    # transitions
    cyc = STYLE_TRANS.get(style, THROUGH[:5])
    d = TRANS_D.get(energy, 0.56)
    kinds: list[str] = []
    for i in range(1, n):
        if transition in ("", "auto"):
            kd = cyc[(i - 1) % len(cyc)]
            if energy == "intense" and shots[i].get("hero"):
                kd = "flash"
            if film and kd in FILM_OVERLAP and i % 2 == 0:
                kd = FILM_OVERLAP[kd]
        else:
            kd = transition
        if not film and kd in OVERLAP_TO_THROUGH:
            kd = OVERLAP_TO_THROUGH[kd]
        kinds.append(kd)
    for i, s in enumerate(shots):
        s["tin"] = {"kind": "open", "d": 0.7} if i == 0 else {"kind": kinds[i - 1], "d": d}
        s["tout"] = {"kind": kinds[i], "d": d} if i < n - 1 else None
        # clip window (whole film): overlaps need the outgoing shot to stay and the incoming one to start early
        pre = d / 2 if i > 0 and kinds[i - 1] in OVERLAP_TO_THROUGH else 0.0
        post = d / 2 if i < n - 1 and kinds[i] in OVERLAP_TO_THROUGH else 0.0
        s["clip"] = (frames(s["start"] - pre), frames(s["T"] + pre + post))

    # slams: the strongest moments only (aesthetic rule: at most a few whole-frame hits per film)
    order = [i for i, s in enumerate(shots) if s.get("hero")] + \
            [i for i, s in enumerate(shots) if s["type"] in ("stat", "cta")] + ([0] if energy == "intense" else [])
    picked: list[int] = []
    cap = SLAMS.get(energy, 1)
    if cap:
        cap += int(total / 240)   # a long film can take one more whole-frame hit every four minutes
    for i in order:
        if i not in picked and len(picked) < cap:
            picked.append(i)
    for i, s in enumerate(shots):
        s["slam"] = i in picked

    # reveals inside each shot
    for s in shots:
        s["cues"] = _cues(s, use_beats)
    return total


def _cues(s: dict[str, Any], beats: list[float]) -> list[float]:
    n = shot_lib.cue_count(s["type"], s["content"])
    T = s["T"]
    vd = [float(v["dur"]) for v in s.get("voice") or []]
    vtot = sum(vd) + GAP * max(0, len(vd) - 1)
    a = 0.3 if s["tin"]["kind"] != "open" else 0.45
    if vd:
        b = LEAD + vtot * (0.85 if s["type"] in ("kinetic", "flow", "timeline", "cards", "bars", "metrics") else 0.6)
    else:
        b = T * 0.62
    b = max(a, min(b, T - 1.0))
    if n == 1:
        raw = [a]
    else:
        raw = [a + (b - a) * j / (n - 1) for j in range(n)]
    if s["type"] == "flow":  # the light run comes after the last step, with room to land
        raw[-1] = max(raw[-1], raw[-2] + 0.7)
    out, prev = [], -1.0
    local = [x - s["start"] for x in beats if s["start"] <= x <= s["start"] + T]
    for x in raw:
        if local:
            x = _snap(x, local, -0.16, 0.16)
        x = max(x, prev + 0.28)
        out.append(round(min(x, max(a, T - 0.75)), 3))
        prev = out[-1]
    return out


def sfx_events(shots: list[dict[str, Any]], energy: str, total: float) -> list[dict[str, Any]]:
    """[{name, at, gain_db, in_sec?}] for the sound-effects track (absolute times)."""
    ev: list[dict[str, Any]] = []
    loud = {"calm": -5.0, "normal": 0.0, "intense": 2.0}.get(energy, 0.0)
    rot: dict[str, int] = {}

    def add(kind: str, at: float, gain: float = 0.0, **kw: Any) -> None:
        files = SFX_FILES.get(kind)
        if not files or at < 0 or at > total - 0.1:
            return
        k = rot.get(kind, 0)
        rot[kind] = k + 1
        ev.append({"name": files[k % len(files)], "at": round(at, 3), "gain_db": round(gain + loud, 1), **kw})

    for i, s in enumerate(shots):
        tin = s["tin"]["kind"]
        if i > 0:
            if tin == "glitch":
                add("glitch", s["start"] - 0.12, -4)
            elif tin == "flash":
                add("impact", s["start"] - 0.05, -3)
            elif tin != "cut":
                add("whoosh" if tin in ("slide", "whip", "zoom") else "whoosh_short", s["start"] - 0.22, -4)
        kinds = shot_lib.TYPES[s["type"]]["sfx"]
        cues = s["cues"]
        limit = 1 if energy == "calm" else len(cues)
        for j, c in enumerate(cues[:limit]):
            kd = kinds[min(j, len(kinds) - 1)]
            if s["type"] == "stat" and j == 1:
                add("ping", s["start"] + cues[0] + 1.35, -2)
                continue
            if s["type"] == "flow" and j == len(cues) - 1:
                kd = "sparkle"
            if kd == "typing" and s["type"] == "quote":
                add(kd, s["start"] + c, -8)
                continue
            add(kd, s["start"] + c, -6 if kd in ("pop", "click", "whoosh_short") else -3)
        if s.get("slam"):
            add("impact", s["start"] + (cues[0] if cues else 0.3), -1)
        if s["type"] == "cta" and i > 0 and energy != "calm":
            peak = s["start"] + (cues[0] if cues else 0.3) + 0.6
            lead = min(3.5, peak - 0.5)
            if lead > 1.5:
                add("riser", peak - lead, -10, in_sec=round(10.03 - lead, 3))
    ev.sort(key=lambda e: e["at"])
    out, last = [], -9.0
    for e in ev:  # never two hits within 0.2 s
        if e["at"] - last < 0.2 and e["name"] not in ("riser",):
            continue
        out.append(e)
        last = e["at"]
    return out


# ---------------------------------------------------------------------------------------------
# the document

def engine_js() -> str:
    body = "\n".join((HERE / p).read_text(encoding="utf-8") for p in ENGINE_PARTS)
    return '(function () {\n  "use strict";\n' + body + "\n})();\n"


def _face(name: str, weight: str, *local: str) -> str:
    src = ", ".join(f'local("{x}")' for x in local)
    return f'@font-face {{ font-family: "{name}"; src: {src}; font-weight: {weight}; }}'


FONT_FACES = "\n".join([
    _face("AE Sans", "100 549", "Noto Sans SC", "Noto Sans SC Regular", "NotoSansSC-Regular", "Microsoft YaHei",
          "MicrosoftYaHei", "PingFang SC"),
    _face("AE Sans", "550 1000", "Noto Sans SC Bold", "NotoSansSC-Bold", "Noto Sans SC Medium", "Microsoft YaHei Bold",
          "MicrosoftYaHei-Bold", "PingFang SC Semibold"),
    _face("AE Heavy", "100 1000", "Noto Sans SC Black", "NotoSansSC-Black", "Noto Sans SC Bold", "Microsoft YaHei Bold",
          "MicrosoftYaHei-Bold", "SimHei"),
    _face("AE Serif", "100 549", "Noto Serif SC", "Noto Serif SC Regular", "NotoSerifSC-Regular", "SimSun"),
    _face("AE Serif", "550 1000", "Noto Serif SC Black", "Noto Serif SC Bold", "NotoSerifSC-Bold", "SimSun"),
    _face("AE Brush", "100 1000", "KaiTi", "STKaiti", "Kaiti SC"),
    _face("AE Num", "100 549", "Bahnschrift", "Segoe UI"),
    _face("AE Num", "550 1000", "Bahnschrift Bold", "Bahnschrift SemiBold", "Segoe UI Bold"),
    _face("AE Mono", "100 549", "Cascadia Mono", "IBM Plex Mono", "Consolas"),
    _face("AE Mono", "550 1000", "Cascadia Mono SemiBold", "Cascadia Mono Bold", "IBM Plex Mono SmBld", "Consolas Bold"),
    _face("AE Quote", "100 1000", "Georgia Bold", "Georgia", "Times New Roman Bold"),
])


def base_css(style: dict[str, Any], W: int, H: int) -> str:
    P, Fo = style["palette"], style["fonts"]
    glow = "glow" in style.get("flags", [])
    return FONT_FACES + f"""
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
html, body {{ width: {W}px; height: {H}px; overflow: hidden; background: {P['bg']}; }}
#root {{ position: relative; width: {W}px; height: {H}px; overflow: hidden; color: {P['ink']};
  --disp: {Fo['disp']}; --body: {Fo['body']}; --num: {Fo['num']};
  --bg: {P['bg']}; --bg2: {P['bg2']}; --ink: {P['ink']}; --muted: {P['muted']}; --a: {P['a']}; --b: {P['b']}; --c: {P['c']};
  --card: {P['card']}; --line: {P['line']}; font-family: {Fo['body']}; }}
.shot {{ position: absolute; left: 0; top: 0; width: {W}px; height: {H}px; overflow: hidden; }}
.scene, .shake, .cam {{ position: absolute; left: 0; top: 0; width: {W}px; height: {H}px; }}
.scene {{ overflow: hidden; }}
.ch {{ display: inline-block; white-space: pre; }}
.mk {{ display: inline-block; overflow: hidden; vertical-align: top; padding-bottom: 0.08em; }}
.hl {{ color: {P['a']}; {('text-shadow: 0 0 0.25em ' + P['a'] + ';') if glow else ''} }}
.mk.hl .ch {{ color: {P['a']}; }}
svg.ico {{ display: block; }}
"""


def film_payload(shots: list[dict[str, Any]], *, style: dict[str, Any], W: int, H: int, mode: str, total: float,
                 t0: float, film_total: float, energy: str, fx: dict[str, Any], subs: bool, orientation: str,
                 hud_left: str, cuts: list[float]) -> dict[str, Any]:
    return {
        "W": W, "H": H, "mode": mode, "total": round(total, 4), "t0": round(t0, 4), "filmTotal": round(film_total, 4),
        "style": {k: style[k] for k in ("id", "palette", "fonts", "bg", "text", "card", "flags", "dark")},
        "energy": energy, "fx": fx, "subs": subs, "subTop": subtitle_top(orientation), "seed": 7,
        "count": len(cuts), "cuts": cuts, "hudLeft": hud_left,
        "shots": [{"id": s["id"], "idx": s["idx"], "type": s["type"], "content": s["content"], "T": s["T"],
                   "start": round(s["_local_start"], 4), "cues": s["cues"], "tin": s["tin"], "tout": s["tout"],
                   "slam": s.get("slam", False)} for s in shots],
    }


def build_html(shots: list[dict[str, Any]], *, style: dict[str, Any], W: int, H: int, mode: str, film_total: float,
               energy: str, fx: dict[str, Any], subs: bool, orientation: str, hud_left: str, cuts: list[float],
               customs: dict[str, tuple[str, str]] | None = None, strict: bool = False) -> str:
    """mode 'film': every shot in one document at its film time; mode 'shot': the given shot(s) from local 0
    (one shot per render, the background continues from the shot's film time)."""
    customs = customs or {}
    if mode == "film":
        t0, total = 0.0, film_total
        for s in shots:
            s["_local_start"] = s["start"]
    else:
        t0 = shots[0]["start"]
        total = round(sum(s["T"] for s in shots), 4)
        for s in shots:
            s["_local_start"] = s["start"] - t0
    clips = []
    for k, s in enumerate(shots):
        if mode == "film":
            cs, cd = s["clip"]
        else:
            cs, cd = s["_local_start"], s["T"]
        clips.append(f'    <div id="{s["id"]}" class="clip shot" data-start="{cs:.4f}" data-duration="{cd:.4f}" '
                     f'data-track-index="{1 + k % 2}" style="z-index:{10 + k}"><div class="scene"><div class="shake">'
                     f'<div class="cam"></div></div></div></div>')
    film = film_payload(shots, style=style, W=W, H=H, mode=mode, total=total, t0=t0, film_total=film_total,
                        energy=energy, fx=fx, subs=subs, orientation=orientation, hud_left=hud_left, cuts=cuts)
    film["strict"] = strict
    css_extra = "\n".join(css for _sid, (css, _js) in customs.items() if css)
    js_extra = "\n".join(js for _sid, (_css, js) in customs.items())
    data = json.dumps(film, ensure_ascii=False).replace("</", "<\\/")
    return f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={W}, height={H}" />
    <title>AICut animation</title>
    <script src="{GSAP}"></script>
    <style>
{base_css(style, W, H)}
{css_extra}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{total:.4f}" data-width="{W}" data-height="{H}">
    <div id="bg"></div>
{chr(10).join(clips)}
    <div id="ov"></div>
    </div>
    <script>window.FILM = {data};</script>
    <script>
{engine_js()}
    </script>
    <script>
{js_extra}
    </script>
    <script>AE.run();</script>
  </body>
</html>
"""


def ceil_frames(t: float) -> float:
    return math.ceil(t * FPS - 1e-6) / FPS
