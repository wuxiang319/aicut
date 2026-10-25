"""Audio analysis worker, run with the local Whisper Python (needs numpy only).

    python audio_worker.py request.json

The request names a command and an "output" JSON path; the result is written there.
Inputs are mono 16-bit WAV files (the caller decodes with ffmpeg).

beats  {wav}                  -> {tempo, duration, beats: [sec], strength: [0..1 per beat],
                                  energy: [0..1 per beat]}
        spectral-flux onset envelope -> tempo by autocorrelation -> dynamic-programming beat
        tracking (Ellis 2007, the method librosa uses).
match  {a, b, hop?, min_len?, threshold?}
                              -> {segments: [{a_start, a_end, b_start, b_end, score}]}
        parts of WAV a (e.g. the opening minutes of an episode) whose sound also plays in WAV b
        (e.g. the previous episode), from chroma + band-energy cross-similarity along diagonals.
"""

import json
import sys
import wave

import numpy as np


def load(path):
    with wave.open(path, "rb") as w:
        sr, n, ch, width = w.getframerate(), w.getnframes(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(n)
    if width != 2:
        raise ValueError("expected 16-bit PCM")
    y = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if ch > 1:
        y = y.reshape(-1, ch).mean(axis=1)
    return y, sr


def stft_mag(y, n_fft, hop):
    if len(y) < n_fft:
        y = np.pad(y, (0, n_fft - len(y)))
    frames = 1 + (len(y) - n_fft) // hop
    idx = np.arange(n_fft)[None, :] + hop * np.arange(frames)[:, None]
    win = np.hanning(n_fft).astype(np.float32)
    return np.abs(np.fft.rfft(y[idx] * win, axis=1)).astype(np.float32)  # frames x bins


def band_matrix(sr, n_fft, n_bands, fmin, fmax):
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    edges = np.geomspace(fmin, fmax, n_bands + 2)
    m = np.zeros((len(freqs), n_bands), dtype=np.float32)
    for b in range(n_bands):
        lo, mid, hi = edges[b], edges[b + 1], edges[b + 2]
        up = (freqs - lo) / (mid - lo)
        down = (hi - freqs) / (hi - mid)
        m[:, b] = np.maximum(0, np.minimum(up, down))
    return m


def beats(req):
    y, sr = load(req["wav"])
    n_fft, hop = 2048, 256
    fps = sr / hop
    mag = stft_mag(y, n_fft, hop)
    energy_bands = mag @ band_matrix(sr, n_fft, 48, 40.0, min(8000.0, sr / 2 - 1))
    bands = np.log1p(100.0 * energy_bands)
    flux = np.maximum(0.0, np.diff(bands, axis=0)).mean(axis=1)
    onset = np.concatenate([[0.0], flux])
    # linear-energy flux: keeps loud (accented) hits clearly above soft ones, for beat strength
    lin = np.concatenate([[0.0], np.maximum(0.0, np.diff(energy_bands, axis=0)).sum(axis=1)])
    # remove the slow trend so loud passages do not dominate
    k = max(1, int(fps * 0.5))
    trend = np.convolve(onset, np.ones(2 * k + 1) / (2 * k + 1), mode="same")
    onset = np.maximum(0.0, onset - trend)
    if onset.max() <= 0:
        return {"tempo": 0.0, "duration": round(len(y) / sr, 3), "beats": [], "strength": [], "energy": []}
    onset /= onset.std() + 1e-9

    # tempo: autocorrelation, weighted towards ~120 BPM (log-normal prior, as in librosa)
    ac = np.correlate(onset, onset, mode="full")[len(onset) - 1:]
    lags = np.arange(len(ac))
    with np.errstate(divide="ignore"):
        bpm = 60.0 * fps / np.maximum(lags, 1)
    prior = np.exp(-0.5 * (np.log2(np.maximum(bpm, 1e-6) / 120.0) / 1.0) ** 2)
    valid = (bpm >= 55) & (bpm <= 200)
    score = np.where(valid, ac * prior, -np.inf)
    period = int(np.argmax(score))
    # parabolic refinement of the period
    if 1 <= period < len(ac) - 1:
        a, b, c = ac[period - 1], ac[period], ac[period + 1]
        denom = a - 2 * b + c
        frac = 0.5 * (a - c) / denom if denom != 0 else 0.0
    else:
        frac = 0.0
    p = period + float(np.clip(frac, -0.5, 0.5))
    tempo = 60.0 * fps / p

    # dynamic programming beat tracking
    width = max(1, int(round(p / 16)))
    g = np.exp(-0.5 * (np.arange(-2 * width, 2 * width + 1) / width) ** 2)
    local = np.convolve(onset, g, mode="same")
    n = len(local)
    total = local.copy()
    back = -np.ones(n, dtype=int)
    lo, hi = int(round(p / 2)), int(round(2 * p))
    offsets = np.arange(lo, hi + 1)
    penalty = -100.0 * np.log(offsets / p) ** 2
    for t in range(lo, n):
        prev = t - offsets
        ok = prev >= 0
        if not ok.any():
            continue
        cand = total[prev[ok]] + penalty[ok]
        j = int(np.argmax(cand))
        if cand[j] > 0:
            total[t] = local[t] + cand[j]
            back[t] = prev[ok][j]
    # start from the best score among the last beat period
    tail = max(0, n - int(p) - 1)
    t = tail + int(np.argmax(total[tail:]))
    frames = []
    while t >= 0:
        frames.append(t)
        t = back[t]
    frames = np.array(frames[::-1])
    # trim weak beats at the very start and end (silence, fades)
    if len(frames):
        thr = 0.5 * np.median(local[frames])
        keep = np.where(local[frames] >= thr)[0]
        if len(keep):
            frames = frames[keep[0]:keep[-1] + 1]
    # snap each beat to the onset peak within +-40 ms, then frame index -> time. The flux of
    # frame t peaks when an attack has entered the Hann window, about 0.8 * n_fft after the
    # window start (measured on click tracks, see tests/test_audio_worker.py).
    r = max(1, int(0.04 * fps))
    snapped = []
    for f in frames:
        lo_, hi_ = max(0, f - r), min(n, f + r + 1)
        snapped.append(lo_ + int(np.argmax(onset[lo_:hi_])))
    frames = np.array(snapped, dtype=int)
    times = (frames * hop + 0.8 * n_fft) / sr

    frame_rms = np.sqrt((mag ** 2).mean(axis=1))
    strength = np.array([lin[max(0, f - 2):f + 3].max() for f in frames]) if len(frames) else np.array([])
    energy = np.array([frame_rms[max(0, f - 16):f + 17].mean() for f in frames]) if len(frames) else np.array([])

    def norm(v):
        m = float(v.max()) if len(v) else 0.0
        return [round(float(x) / m, 3) if m > 0 else 0.0 for x in v]

    return {"tempo": round(float(tempo), 2), "duration": round(len(y) / sr, 3),
            "beats": [round(float(x), 3) for x in times], "strength": norm(strength), "energy": norm(energy)}


def features(path, hop_sec):
    y, sr = load(path)
    n_fft = 4096 if sr > 16000 else 2048
    hop = int(sr * hop_sec)
    mag = stft_mag(y, n_fft, hop)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    use = (freqs >= 80) & (freqs <= 4000)
    pitch = np.round(12 * np.log2(freqs[use] / 440.0)).astype(int) % 12
    chroma = np.zeros((mag.shape[0], 12), dtype=np.float32)
    power = mag[:, use] ** 2
    for pc in range(12):
        chroma[:, pc] = power[:, pitch == pc].sum(axis=1)
    chroma = np.log1p(chroma / (chroma.mean() + 1e-9))
    bands = np.log1p(mag @ band_matrix(sr, n_fft, 24, 60.0, min(6000.0, sr / 2 - 1)))
    bands = (bands - bands.mean(axis=0)) / (bands.std(axis=0) + 1e-6)
    f = np.hstack([chroma / (np.linalg.norm(chroma, axis=1, keepdims=True) + 1e-9),
                   0.6 * bands / (np.linalg.norm(bands, axis=1, keepdims=True) + 1e-9)])
    f /= np.linalg.norm(f, axis=1, keepdims=True) + 1e-9
    # near-silent frames carry no identity (any two quiet stretches would "match")
    frames = mag.shape[0]
    seg = y[:frames * hop].reshape(frames, hop) if len(y) >= frames * hop else np.pad(y, (0, frames * hop - len(y))).reshape(frames, hop)
    rms_db = 20 * np.log10(np.sqrt((seg ** 2).mean(axis=1)) + 1e-9)
    f[rms_db < -55.0] = 0.0
    return f, len(y) / sr


def match(req):
    hop_sec = float(req.get("hop", 0.5))
    min_len = float(req.get("min_len", 8.0))
    thr = float(req.get("threshold", 0.8))
    a, a_dur = features(req["a"], hop_sec)
    b, b_dur = features(req["b"], hop_sec)
    sim = a @ b.T
    need = max(2, int(min_len / hop_sec))
    n_a, n_b = sim.shape
    segments = []
    for d in range(-n_a + 1, n_b):
        diag = np.diagonal(sim, offset=d)
        if len(diag) < need:
            continue
        good = diag >= thr
        i = 0
        while i < len(good):
            if not good[i]:
                i += 1
                continue
            j, gap, last = i, 0, i
            while j < len(good) and gap <= 3:  # tolerate short dips (a line over the music)
                if good[j]:
                    last, gap = j, 0
                else:
                    gap += 1
                j += 1
            if last - i + 1 >= need:
                a0 = i if d >= 0 else i - d
                b0 = i + d if d >= 0 else i
                segments.append({"a_start": round(a0 * hop_sec, 2), "a_end": round((a0 + last - i + 1) * hop_sec, 2),
                                 "b_start": round(b0 * hop_sec, 2), "b_end": round((b0 + last - i + 1) * hop_sec, 2),
                                 "score": round(float(diag[i:last + 1].mean()), 3)})
            i = last + 1
    segments.sort(key=lambda s: (s["a_end"] - s["a_start"]) * s["score"], reverse=True)
    kept = []
    for s in segments:
        if all(s["a_end"] <= k["a_start"] or s["a_start"] >= k["a_end"] for k in kept):
            kept.append(s)
    kept.sort(key=lambda s: s["a_start"])
    return {"segments": kept[:40], "a_duration": round(a_dur, 2), "b_duration": round(b_dur, 2)}


def main():
    req = json.loads(open(sys.argv[1], encoding="utf-8").read())
    try:
        result = {"beats": beats, "match": match}[req["command"]](req)
        result["ok"] = True
    except Exception as e:  # noqa: BLE001 - reported to the caller
        import traceback
        result = {"ok": False, "error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}
    with open(req["output"], "w", encoding="utf-8") as fh:
        json.dump(result, fh)


if __name__ == "__main__":
    main()
