"""Dev tool for the animation engine: builds the sample film (every shot type) in one style and orientation,
runs HyperFrames check and takes snapshots (or renders an MP4).

    sidecar\\.venv\\Scripts\\python.exe scripts\\anim_preview.py --style tech --orient landscape [--render] [--types hook,stat]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sidecar" / "src"))

from aicut_agent import hfmotion  # noqa: E402
from aicut_agent.animvideo import compose, samples, styles  # noqa: E402

SIZES = {"landscape": (1920, 1080), "portrait": (1080, 1920), "square": (1080, 1080)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--style", default="tech")
    ap.add_argument("--orient", default="landscape")
    ap.add_argument("--types", default="")
    ap.add_argument("--energy", default="normal")
    ap.add_argument("--mode", default="film")
    ap.add_argument("--render", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out", default=str(Path.home() / "AppData/Local/Temp/aicut-anim-preview"))
    a = ap.parse_args()
    W, H = SIZES[a.orient]
    st = styles.get(a.style)
    shots = samples.sample_shots([t for t in a.types.split(",") if t] or None)
    total = compose.plan_timing(shots, beats=[], strength=[], beat_sync=False, energy=a.energy, pace="normal",
                                transition="auto", style=st["id"], film=a.mode == "film")
    cuts = [s["start"] for s in shots]
    html = compose.build_html(shots, style=st, W=W, H=H, mode="film", film_total=total, energy=a.energy,
                              fx={"camera": True, "particles": True, "light": True, "depth": True}, subs=True,
                              orientation=a.orient, hud_left="AICUT", cuts=cuts, strict=True)
    folder = Path(a.out) / f"{a.style}-{a.orient}"
    hfmotion.write_project(folder, html)
    print("project", folder, "total", total)
    exe = hfmotion.npx()
    times = [round(s["start"] + min(s["T"] - 0.2, max(s["cues"]) + 1.0), 2) for s in shots]
    print(json.dumps([(s["type"], s["start"], s["T"], s["cues"]) for s in shots], ensure_ascii=False))
    if a.check:
        cmd = hfmotion._command(exe, ["--yes", f"hyperframes@{hfmotion.HF_VERSION}", "check", "--json"])
        r = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace")
        (folder / "check.json").write_text(r.stdout, encoding="utf-8")
        print("check exit", r.returncode, r.stdout[-3000:])
    if a.render:
        cmd = hfmotion._command(exe, ["--yes", f"hyperframes@{hfmotion.HF_VERSION}", "render", "--quality", "draft",
                                      "--fps", "30", "--output", "render.mp4"])
        r = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace")
        print("render exit", r.returncode, r.stdout[-800:], r.stderr[-800:])
    else:
        cmd = hfmotion._command(exe, ["--yes", f"hyperframes@{hfmotion.HF_VERSION}", "snapshot", "--no-end", "--at",
                                      ",".join(str(t) for t in times), "-o", "snaps"])
        r = subprocess.run(cmd, cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace")
        print("snapshot exit", r.returncode, r.stdout[-1500:], r.stderr[-1500:])


if __name__ == "__main__":
    main()
