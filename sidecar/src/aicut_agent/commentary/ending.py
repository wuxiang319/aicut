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
CREDITS = "credits"
BACK_MAX = 300.0    # how far before the last spoken line the credits may already have started


async def story_end(cfg, writer, src: Path, last_speech: float, duration: float,
                    cuts: list[float] | None = None) -> dict[str, Any]:
    """-> {"cutoff": seconds where the story stops, "tail": seconds of picture-only story after the last spoken line,
    "frames": number of frames looked at}. Without a vision model answer the cutoff stays 2 s after the last line."""
    from .media import strip_jpeg

    base = min(duration, last_speech + 2.0)
    out = {"cutoff": base, "tail": 0.0, "frames": 0}
    if duration - base < MIN_TAIL:
        return await _back_to_story(cfg, writer, src, base, cuts, out)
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
    # Once the credits have begun (two credit frames in a row) nothing after that is story: credit cards laid over a
    # montage of the film's own footage were labelled "story" by the model and moved the end of a film 150 s into its
    # credits. If the credits are already running at the first frame, the last spoken line is in them (a song): the
    # story ended before it, and _back_to_story looks for where.
    first_credits = next((k for k, lab in enumerate(labels)
                          if lab == CREDITS and (k + 1 >= len(labels) or labels[k + 1] == CREDITS)), len(labels))
    # a story frame counts when a neighbour is a story frame too (one wrong label must not move the end by minutes)
    ok = [k for k, lab in enumerate(labels)
          if k < first_credits and lab == STORY
          and (k == 0 or labels[k - 1] == STORY or (k + 1 < n and labels[k + 1] == STORY))]
    out["credits_from_frame"] = first_credits
    if not ok:   # nothing of the story after the last line: the credits may have started before it
        out["labels"] = "".join({"story": "S", "credits": "C", "black": "B", "preview": "P"}.get(lab, "?") for lab in labels)
        return await _back_to_story(cfg, writer, src, base, cuts, out)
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


async def _label(cfg, writer, src: Path, times: list[float]) -> list[str]:
    from .media import strip_jpeg

    img = await strip_jpeg(cfg, src, times, 224)
    got = await writer.label_tail_frames(img, times) if img else []
    return (got + ["?"] * len(times))[:len(times)]


async def _back_to_story(cfg, writer, src: Path, base: float, cuts: list[float] | None, out: dict[str, Any]) -> dict[str, Any]:
    """The last spoken line is not always in the story: a song over the end credits, or a line the recogniser invented
    there, moves it into the credits, and a cutoff 2 s after it then plays the credits as the film's last scene. The frames
    before the last line are looked at, newest first, until a story frame is found; the cutoff moves back to the end of
    it. A last line that is on a story frame leaves everything as it was."""
    pairs: list[tuple[float, str]] = []   # newest first
    t = base - 3.0
    stop = max(0.0, base - BACK_MAX)
    try:
        while t > stop:
            desc = [x for x in (t - STEP * j for j in range(PER_STRIP)) if x > 0.0]
            if not desc:
                break
            labs = await _label(cfg, writer, src, desc[::-1])
            pairs += list(zip(desc, labs[::-1]))
            t = desc[-1] - STEP
            for i, (ti, lab) in enumerate(pairs):
                if lab != STORY:
                    continue
                older = pairs[i + 1][1] if i + 1 < len(pairs) else "?"
                newer = pairs[i - 1][1] if i > 0 else "?"
                if i == 0 or older == STORY or newer == STORY:
                    if i == 0:      # the last line is on the story: nothing to move
                        return out
                    nxt = pairs[i - 1][0]
                    bounds = [c for c in (cuts or []) if ti < c <= nxt]
                    end = bounds[-1] if bounds else ti + STEP / 2
                    out["cutoff"] = round(min(out["cutoff"], max(0.0, end)), 2)
                    out["moved_back"] = round(base - out["cutoff"], 1)
                    out["frames"] += len(pairs)
                    return out
    except Exception as e:  # noqa: BLE001 - the cutoff stays where it was
        log.warning("looking for the credits before the last line failed: %s", e)
    return out