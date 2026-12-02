"""Where the story of an episode / film ends.

The transcript only knows where the last spoken line is. Episodes (and films) often end on a stretch without a
word: a closing scene told by music and picture, a cliffhanger, a montage, then the end credits. Cutting the story
off two seconds after the last line threw all of that away, so the commentary of every episode ended before the
ending. The end credits (and a next-episode preview) are what must stay out, so the tail after the last spoken line
is looked at, frame by frame, to find where they begin.

Three things keep the closing scene from being lost again (Trinity S01E02: the countdown, the shot and the explosion
came after the last spoken line, 1957.8 s, and the story was cut at 1959.8 s; the first frame that was looked at,
1962.8 s, was already a credit card, so "nothing after the last line"):

* the end credits sit on black, and a stretch of black picture is found without any model (black_runs): the story
  cannot run into it, and where it begins (at the shot cut) is the end of the story;
* the first seconds after the last line are looked at every second, not every six;
* whatever the cutoff turned out to be, the seconds after it are looked at once more (_audit): a frame of the story
  there moves the cutoff on."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

log = logging.getLogger("aicut.commentary.ending")

MIN_TAIL = 15.0     # a shorter tail after the last line is not worth looking at coarsely
STEP = 6.0          # seconds between the frames that are looked at (after the first DENSE_SPAN seconds)
DENSE_STEP = 1.0    # seconds between the frames right after the last line: a closing scene is a few seconds long
DENSE_SPAN = 12.0   # ... for this long
PER_STRIP = 8       # frames per vision request
MAX_FRAMES = 64     # frames per film (about 6 minutes of tail at STEP; a longer tail is looked at more coarsely)
STORY = "story"
CREDITS = "credits"
BACK_MAX = 300.0    # how far before the last spoken line the credits may already have started
MIN_BLACK = 3.0     # a black stretch this long after the last line is where the credits begin ...
SURE_BLACK = 10.0   # ... without asking a model when it is this long (shorter ones may be a fade inside the story)
BLACK_NEAR = 30.0   # when the frames cannot be labelled: a black stretch this close to the last line ends the story
SNAP_BEFORE, SNAP_AFTER = 0.6, 0.25   # a shot cut this near the start of the black is the end of the last shot
AUDIT_FRAMES = 8    # frames after the cutoff that are looked at once more, one second apart
AUDIT_ROUNDS = 4    # the cutoff is moved on at most this many times (about half a minute)

_LETTER = {"story": "S", "credits": "C", "black": "B", "preview": "P"}


def _in_black(blacks: list[tuple[float, float]], t: float) -> bool:
    return any(a <= t <= b for a, b in blacks)


def _snap(t: float, cuts: list[float] | None) -> float:
    """The shot cut at (or just before) t: a shot ends where the next one begins; t itself when there is none."""
    near = [c for c in (cuts or []) if t - SNAP_BEFORE <= c <= t + SNAP_AFTER]
    return min(near, key=lambda c: abs(c - t)) if near else t


async def _blacks(cfg, src: Path, last_speech: float) -> list[tuple[float, float]]:
    """Black stretches from shortly before the last spoken line; [] when they cannot be found (the frames decide then)."""
    from .media import black_runs

    try:
        return sorted(await black_runs(cfg, src, max(0.0, last_speech - 5.0)))
    except Exception as e:  # noqa: BLE001 - without it the story end is looked for as before
        log.warning("black stretches could not be found: %s", e)
        return []


async def _label(cfg, writer, src: Path, times: list[float]) -> list[str]:
    from .media import strip_jpeg

    img = await strip_jpeg(cfg, src, times, 224)
    got = await writer.label_tail_frames(img, times) if img else []
    return (got + ["?"] * len(times))[:len(times)]


async def _label_all(cfg, writer, src: Path, times: list[float], blacks: list[tuple[float, float]]) -> list[str]:
    """A label for every time. A frame inside a black stretch is 'black' (nothing is asked about it): credit cards on
    black were labelled 'story' now and then."""
    labels = ["black" if _in_black(blacks, t) else "?" for t in times]
    ask = [i for i, lab in enumerate(labels) if lab == "?"]
    for k in range(0, len(ask), PER_STRIP):
        idx = ask[k:k + PER_STRIP]
        for i, lab in zip(idx, await _label(cfg, writer, src, [times[j] for j in idx])):
            labels[i] = lab
    return labels


def _letters(labels: list[str]) -> str:
    return "".join(_LETTER.get(lab, "?") for lab in labels)


def _story_frames(labels: list[str]) -> list[int]:
    """Indexes of the story frames that count: one wrong label must not move the end by minutes, so a story frame needs
    a story frame next to it."""
    n = len(labels)
    return [k for k, lab in enumerate(labels)
            if lab == STORY and ((k > 0 and labels[k - 1] == STORY) or (k + 1 < n and labels[k + 1] == STORY) or n == 1)]


def _tail_times(first: float, last: float) -> list[float]:
    """Where to look between `first` and `last`: every DENSE_STEP seconds for the first DENSE_SPAN, then every STEP."""
    times: list[float] = []
    t = first
    while t < min(last, first + DENSE_SPAN) and len(times) < MAX_FRAMES:
        times.append(round(t, 3))
        t += DENSE_STEP
    rest = last - (first + DENSE_SPAN)
    if rest > 1.0:
        n = max(1, min(MAX_FRAMES - len(times), int(rest // STEP)))
        step = rest / n
        times += [round(first + DENSE_SPAN + step * (i + 0.5), 3) for i in range(n)]
    return times


async def _black_end(cfg, writer, src: Path, last_speech: float, duration: float,
                     blacks: list[tuple[float, float]]) -> tuple[float, float] | None:
    """The black stretch where the end credits begin: the first one after the last spoken line that is long enough (a
    short one is asked about: a fade to black inside the story is followed by story, credits are not)."""
    for a, b in blacks:
        if a <= last_speech or b - a < MIN_BLACK:
            continue    # one that holds the last line is the credits already (a song over them): _back_to_story's case
        if b - a >= SURE_BLACK or b >= duration - 1.0:
            return a, b
        try:
            got = await _label(cfg, writer, src, [min(duration - 0.1, b + 1.0), min(duration - 0.1, b + 3.0)])
        except Exception:  # noqa: BLE001 - not asked: it counts
            return a, b
        if not all(lab == STORY for lab in got):
            return a, b
    return None


async def story_end(cfg, writer, src: Path, last_speech: float, duration: float,
                    cuts: list[float] | None = None) -> dict[str, Any]:
    """-> {"cutoff": seconds where the story stops, "tail": seconds of picture-only story after the last spoken line,
    "frames": number of frames looked at}. Without a vision model answer the cutoff stays 2 s after the last line (or
    where the black picture of the end credits begins, when that is right behind it)."""
    base = min(duration, last_speech + 2.0)
    out: dict[str, Any] = {"cutoff": base, "tail": 0.0, "frames": 0}
    blacks = await _blacks(cfg, src, last_speech)
    black = await _black_end(cfg, writer, src, last_speech, duration, blacks)
    hard_end = min(duration, black[0]) if black else duration     # the story cannot run into the black credits
    if black:
        out["black_from"] = round(black[0], 2)
    if duration - base < MIN_TAIL and not black:
        out = await _back_to_story(cfg, writer, src, base, cuts, out)
        return await _audit(cfg, writer, src, out, last_speech, duration, cuts, blacks)

    times = _tail_times(min(hard_end, last_speech + 0.5), hard_end)
    if not times:
        times = [min(hard_end, base)]
    try:
        labels = await _label_all(cfg, writer, src, times, blacks)
    except Exception as e:  # noqa: BLE001 - the frames could not be labelled
        log.warning("the frames after the last line could not be labelled: %s", e)
        if black and black[0] - last_speech <= BLACK_NEAR:
            out["cutoff"] = round(max(base, min(duration, _snap(black[0], cuts))), 2)
            out["tail"] = round(out["cutoff"] - last_speech, 1)
        return out
    out["frames"] = len(labels)
    # Once the credits have begun (two credit frames in a row) nothing after that is story: credit cards laid over a
    # montage of the film's own footage were labelled "story" by the model and moved the end of a film 150 s into its
    # credits. If the credits are already running at the first frame, the last spoken line is in them (a song): the
    # story ended before it, and _back_to_story looks for where.
    # (With black picture behind these frames a credit label of the last frame alone does not count: a flash of an
    # explosion right before the cut to the credits was labelled so.)
    first_credits = next((k for k, lab in enumerate(labels)
                          if lab == CREDITS and ((k + 1 >= len(labels) and not black) or
                                                 (k + 1 < len(labels) and labels[k + 1] == CREDITS))), len(labels))
    ok = [k for k in _story_frames(labels) if k < first_credits]
    out["credits_from_frame"] = first_credits
    out["labels"] = _letters(labels)
    if not ok:   # nothing of the story after the last line: the credits may have started before it
        if black and black[0] - last_speech <= BLACK_NEAR and not any(lab in (STORY, CREDITS) for lab in labels):
            # nothing could be told from the frames, the black picture is right behind the last line: the story ends there
            out["cutoff"] = round(max(base, min(duration, _snap(black[0], cuts))), 2)
            out["tail"] = round(out["cutoff"] - last_speech, 1)
            return out
        out = await _back_to_story(cfg, writer, src, base, cuts, out)
        return await _audit(cfg, writer, src, out, last_speech, duration, cuts, blacks)
    last = ok[-1]
    if black and first_credits >= len(labels):   # no run of credit frames before the black picture: the story runs up to it
        nxt = hard_end
        end = hard_end
        last = len(times) - 1
    elif last + 1 < len(times):
        nxt = times[last + 1]
        end = (times[last] + nxt) / 2
    elif black:  # the story runs up to the black picture of the credits
        nxt = hard_end
        end = hard_end
    else:        # the last frame looked at is story: a little further (_audit goes on from there)
        nxt = min(duration, times[last] + STEP)
        end = times[last] + 0.5
    bounds = [c for c in (cuts or []) if times[last] < c <= nxt]
    if bounds:  # the cut where the credits start
        end = bounds[-1]
    elif black and last + 1 >= len(times):
        end = _snap(hard_end, cuts)
    out["cutoff"] = round(min(duration, max(base, end)), 2)
    out["tail"] = round(out["cutoff"] - last_speech, 1)
    return await _audit(cfg, writer, src, out, last_speech, duration, cuts, blacks)


async def _audit(cfg, writer, src: Path, out: dict[str, Any], last_speech: float, duration: float,
                 cuts: list[float] | None, blacks: list[tuple[float, float]]) -> dict[str, Any]:
    """Whatever the cutoff came from, the seconds right after it are looked at once more, one frame a second. A story
    frame there (with another next to it) means the story goes on: the cutoff moves to the cut after it, and the
    seconds after the new one are looked at again. The picture of the closing scene is not given up for a wrong
    guess of the first look."""
    try:
        for rnd in range(AUDIT_ROUNDS):
            c = float(out["cutoff"])
            if duration - c < 0.5:
                break
            times = sorted({round(min(duration - 0.1, c + 0.5 + k * DENSE_STEP), 3) for k in range(AUDIT_FRAMES)})
            labels = await _label_all(cfg, writer, src, times, blacks)
            out["frames"] = int(out.get("frames") or 0) + len(labels)
            ok = _story_frames(labels)
            if not ok:
                break
            last = ok[-1]
            nxt = times[last + 1] if last + 1 < len(times) else times[last] + DENSE_STEP
            bounds = [x for x in (cuts or []) if times[last] < x <= nxt]
            end = bounds[-1] if bounds else (times[last] + nxt) / 2
            new = round(min(duration, max(c, end)), 2)
            if new <= c + 0.01:
                break
            out["cutoff"] = new
            out["extended"] = round(float(out.get("extended") or 0.0) + (new - c), 1)
            out["tail"] = round(new - last_speech, 1)
            out["audit_rounds"] = rnd + 1
    except Exception as e:  # noqa: BLE001 - the cutoff stays where it was
        log.warning("looking at the seconds after the cutoff failed: %s", e)
    return out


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
