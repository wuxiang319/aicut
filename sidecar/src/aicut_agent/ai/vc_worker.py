"""Seed-VC worker for ai/voiceconv.py. Runs in the separate voicevc environment (torch + seed-vc), NOT in the sidecar:

    python -X utf8 vc_worker.py --ref my_voice.wav --ref-sec 8 --steps 10 --max-shift 4

The model is loaded once; then one JSON request per stdin line is answered, one at a time. A request is a batch of lines
(converting several short lines in one go is about 1.5 times cheaper per second of audio: the reference is read once per go):

    {"id": 3, "items": [{"src": "C:/.../a.wav", "dst": "C:/.../a.vc.wav"}, ...]}
    ->  @@VC DONE 3 {"ok": [true, false], "err": ["", "message"], "sec": 12.3}

(the sidecar looks only at lines that start with "@@VC "; everything else the libraries print is ignored). A converted file
has the sample rate, channel count and exact length of its source and the loudness (RMS) of its source, so the timeline laid
out from the original lines stays valid. The worker exits when stdin is closed or when nothing has been asked for --idle-exit
seconds (a sidecar that died or was cancelled must not leave 2.3 GB of GPU memory taken)."""

from __future__ import annotations

import argparse
import json
import queue
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "muse"))

TAG = "@@VC "
GAP_SEC = 0.3          # silence between the lines of a batch
MIN_SEC = 0.25         # a shorter line is not converted


def emit(*parts) -> None:
    print(TAG + " ".join(str(p) for p in parts), flush=True)


def pick_window(wave, sr: int, seconds: float):
    """The `seconds` of the reference with the most speech in them (the cost of a conversion grows much faster than the
    length of the reference: a 25 s reference was 3 times slower than 10 s, and 10 s is plenty for the timbre)."""
    import numpy as np

    n = int(seconds * sr)
    if len(wave) <= n:
        return wave
    hop = int(0.05 * sr)
    usable = (len(wave) // hop) * hop
    frames = np.sqrt((wave[:usable].astype("float64").reshape(-1, hop) ** 2).mean(axis=1) + 1e-12)
    voiced = (frames > 0.2 * np.percentile(frames, 90)).astype("float32")
    win = max(1, int(seconds / 0.05))
    best, best_at = -1.0, 0
    for at in range(0, max(1, len(voiced) - win + 1), 5):   # every 0.25 s
        score = float(voiced[at:at + win].sum())
        if score > best + 1e-6:
            best, best_at = score, at
    start = best_at * hop
    return wave[start:start + n]


def load_reference(path: str, sr: int, seconds: float):
    """Mono float32 at sr, leading / trailing silence taken off, the best `seconds` of it."""
    import librosa
    import numpy as np
    import soundfile as sf

    try:
        data, file_sr = sf.read(path, dtype="float32", always_2d=True)
        wave = data.mean(axis=1)
    except Exception:  # noqa: BLE001 - mp3 / m4a ...: let librosa (audioread / ffmpeg) try
        wave, file_sr = librosa.load(path, sr=None, mono=True)
    if file_sr != sr:
        wave = librosa.resample(wave, orig_sr=file_sr, target_sr=sr)
    trimmed, _ = librosa.effects.trim(wave, top_db=35)
    if len(trimmed) > sr:
        wave = trimmed
    wave = pick_window(wave, sr, seconds)
    print(f"[vc_worker] reference: {len(wave) / sr:.1f} s of {path}", flush=True)
    if len(wave) < 3 * sr:
        print(f"[vc_worker] WARNING: the reference is only {len(wave) / sr:.1f} s long (8~25 s is best)", flush=True)
    return np.ascontiguousarray(wave, dtype="float32")


def read_line(vu, src: str):
    """-> (mono at the work rate, source rate, channels, samples at the source rate)."""
    import librosa
    import soundfile as sf

    data, sr = sf.read(src, dtype="float32", always_2d=True)
    mono = data.mean(axis=1)
    if len(mono) < int(MIN_SEC * sr):
        raise ValueError("audio shorter than 0.25 s")
    wave = librosa.resample(mono, orig_sr=sr, target_sr=vu.WORK_SR) if sr != vu.WORK_SR else mono
    return wave, sr, data.shape[1], mono


def write_line(vu, out, dst: str, sr: int, channels: int, mono) -> None:
    import librosa
    import numpy as np
    import soundfile as sf

    n = len(mono)
    if sr != vu.WORK_SR:
        out = librosa.resample(out, orig_sr=vu.WORK_SR, target_sr=sr)
    out = out[:n] if len(out) >= n else np.pad(out, (0, n - len(out)))
    # same loudness as the original line (the timeline and the BGM mix were measured on those)
    r_in, r_out = vu.rms(mono), vu.rms(out)
    if r_out > 1e-6 and r_in > 1e-6:
        out = out * (r_in / r_out)
    peak = float(np.max(np.abs(out))) if len(out) else 0.0
    if peak > 0.98:
        out = out * (0.98 / peak)
    if channels > 1:
        out = np.repeat(out[:, None], channels, axis=1)
    Path(dst).parent.mkdir(parents=True, exist_ok=True)
    part = dst + ".part.wav"
    sf.write(part, out, sr, subtype="PCM_16")
    Path(part).replace(dst)


def convert_batch(vc, vu, ref_wave, items: list[dict], steps: int, max_shift: float) -> tuple[list[bool], list[str], float]:
    import numpy as np

    n = len(items)
    ok, err = [False] * n, [""] * n
    loaded: dict[int, tuple] = {}
    for i, it in enumerate(items):
        try:
            loaded[i] = read_line(vu, it["src"])
        except Exception as e:  # noqa: BLE001
            err[i] = repr(e)[:200]
    t = time.time()
    order = sorted(loaded)
    if order:
        gap = np.zeros(int(GAP_SEC * vu.WORK_SR), dtype="float32")
        big = np.concatenate([np.concatenate([loaded[i][0], gap]) for i in order])
        try:
            out = vc.convert(big, "ref", ref_wave, steps=steps, max_shift=max_shift)
            at = 0
            for i in order:
                wave, sr, channels, mono = loaded[i]
                write_line(vu, out[at:at + len(wave)], items[i]["dst"], sr, channels, mono)
                ok[i] = True
                at += len(wave) + len(gap)
        except Exception as e:  # noqa: BLE001 - one by one: a bad line must not cost the others their voice
            print(f"[vc_worker] batch failed ({e!r}); converting the lines one by one", flush=True)
            for i in order:
                if ok[i]:
                    continue
                wave, sr, channels, mono = loaded[i]
                try:
                    write_line(vu, vc.convert(wave, "ref", ref_wave, steps=steps, max_shift=max_shift),
                               items[i]["dst"], sr, channels, mono)
                    ok[i] = True
                except Exception as e2:  # noqa: BLE001
                    err[i] = repr(e2)[:200]
    return ok, err, time.time() - t


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True)
    ap.add_argument("--ref-sec", type=float, default=8.0)
    ap.add_argument("--steps", type=int, default=10)
    ap.add_argument("--max-shift", type=float, default=4.0)
    ap.add_argument("--idle-exit", type=float, default=1500.0)
    args = ap.parse_args()

    import voice_unify as vu

    try:
        vc = vu.SeedVC(mode="f0", fp16=False)   # fp32: fp16 is slower on GPUs without tensor cores
        ref_wave = load_reference(args.ref, vu.WORK_SR, args.ref_sec)
    except Exception as e:  # noqa: BLE001
        emit("FATAL", repr(e)[:300])
        return 2

    lines: "queue.Queue[str | None]" = queue.Queue()

    def read_stdin() -> None:
        for raw in sys.stdin:
            lines.put(raw)
        lines.put(None)

    threading.Thread(target=read_stdin, daemon=True).start()
    emit("READY")
    while True:
        try:
            raw = lines.get(timeout=args.idle_exit)
        except queue.Empty:
            emit("IDLE-EXIT")
            return 0
        if raw is None:
            return 0
        req = None
        try:
            req = json.loads(raw)
            ok, err, sec = convert_batch(vc, vu, ref_wave, req["items"], args.steps, args.max_shift)
            emit("DONE", req["id"], json.dumps({"ok": ok, "err": err, "sec": round(sec, 2)}))
        except Exception as e:  # noqa: BLE001 - these lines keep their original voice
            rid = req.get("id", 0) if isinstance(req, dict) else 0
            n = len(req.get("items", [])) if isinstance(req, dict) else 0
            emit("DONE", rid, json.dumps({"ok": [False] * n, "err": [repr(e)[:200]] * n, "sec": 0}))


if __name__ == "__main__":
    sys.exit(main())
