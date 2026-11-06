"""Where the story of an episode / film ends.

The transcript only knows where the last spoken line is. Episodes (and films) often end on a stretch without a
word: a closing scene told by music and picture, a cliffhanger, a montage, then the end credits. Cutting the story
off two seconds after the last line threw all of that away, so the commentary of every episode ended before the
ending. The end credits (and a next-episode preview) are what must stay out, so the tail after the last spoken line
is looked at, frame by frame, to find where they begin."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

log = logging.getLogger("aicut.commentary.ending")

MIN_TAIL = 15.0     # a shorter tail after the last line is not worth looking at
STEP = 6.0          # seconds between the frames that are looked at
PER_STRIP = 8       # frames per vision request
MAX_FRAMES = 64     # frames per film (about 6 minutes of tail at STEP; a longer tail is looked at more coarsely)
STORY = "story"


async def story_end(cfg, writer, src: Path, last_speech: float, duration: float,
                    cuts: list[float] | None = None) -> dict[str, Any]:
    """-> {"cutoff": seconds where the story stops, "tail": seconds of picture-only story after the last spoken line,
    "frames": number of frames looked at}. Without a vision model answer the cutoff stays 2 s after the last line."""
    from .media import strip_jpeg

    base = min(duration, last_speech + 2.0)
    out = {"cutoff": base, "tail": 0.0, "frames": 0}
    if duration - base < MIN_TAIL:
        return out
    n = max(4, min(MAX_FRAMES, int((duration - base) // STEP)))
    step = (duration - base) / n
    times = [base + step * (i + 0.5) for i in range(n)]
    labels: list[str] = []
    for i in range(0, n, PER_STRIP):
        chunk = times[i:i + PER_STRIP]
        img = await strip_jpeg(cfg, src, chunk, 224)
        got = await writer.label_tail_frames(img, chunk) if img else []
        labels += (got + ["?"] * len(chunk))[:len(chunk)]
    out["frames"] = len(labels)
    # a story frame counts when a neighbour is a story frame too (one wrong label must not move the end by minutes)
    ok = [k for k, lab in enumerate(labels)
          if lab == STORY and (k == 0 or labels[k - 1] == STORY or (k + 1 < n and labels[k + 1] == STORY))]
    if not ok:
        return out
    last = ok[-1]
    end = times[last] + step / 2
    nxt = times[last + 1] if last + 1 < n else duration
    bounds = [c for c in (cuts or []) if times[last] < c <= nxt]
    if bounds:  # the cut where the credits start
        end = bounds[-1]
    out["cutoff"] = round(min(duration, max(base, end)), 2)
    out["tail"] = round(out["cutoff"] - last_speech, 1)
    out["labels"] = "".join({"story": "S", "credits": "C", "black": "B", "preview": "P"}.get(lab, "?") for lab in labels)
    return out
