"""Voice unify: keep each character's acted performance, make the timbre consistent.

For every clip:
  1. extract the soundtrack, split it with Demucs into vocals + background
  2. for each speaker segment, convert the vocals to that character's
     reference voice with Seed-VC (output length == input length, so lip
     sync is untouched; the f0 model keeps the source pitch contour, i.e.
     the emotion, and only shifts its average to the reference)
  3. loudness-match, mix back over the untouched background, remux into a
     copy of the clip (video stream copied, never re-encoded)
Originals are never modified.

Must run with the dedicated env:
    C:\\Users\\919955672\\miniconda3\\envs\\voicevc\\python.exe voice_unify.py --config voice_map.json

Config (paths relative to the config file):
{
  "clips_dir": "../assets/video",
  "out_dir":   "../assets/video_vc",
  "final":     "../renders/final_vc.mp4",          # optional, stitched result
  "voices": {                                       # reference voice per character
    "wei":  {"clip": "scene_01.mp4"},               # whole clip vocals
    "arch": {"clip": "scene_03.mp4", "start": 5.75, "end": 10.0},
    "pm":   {"wav": "refs/pm.wav"}                  # or a ready wav
  },
  "clips": {
    "scene_01.mp4": "wei",                          # single speaker
    "scene_03.mp4": [{"start": 0, "end": 5.75, "speaker": "pm"},
                     {"start": 5.75, "end": 10, "speaker": "arch"}],
    "scene_07.mp4": "keep"                          # leave audio as is
  },
  "settings": {"mode": "f0", "diffusion_steps": 30, "cfg_rate": 0.7,
               "max_f0_shift": 4.0}   # cap on average-pitch move, semitones;
                                      # per-segment override: {"max_f0_shift": 0}
}

Helpers:
    --transcribe        print dialogue timing of every clip (to fill segments)
    --only scene_03.mp4 process just these clips
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    except Exception:
        pass

SEED_VC_DIR = Path(os.environ.get("SEED_VC_DIR", str(Path.home() / ".voicevc" / "seed-vc")))
WORK_SR = 44100
XFADE = 0.04  # seconds of crossfade between speaker segments
SEMITONE_LN = 0.0577623  # ln(2) / 12


def log(msg: str) -> None:
    print(f"[VoiceUnify] {msg}", flush=True)


def run(cmd: list[str]) -> None:
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if p.returncode != 0:
        raise RuntimeError(f"{cmd[0]} failed: {p.stderr.decode('utf-8', 'ignore')[-1500:]}")


def resolve(base: Path, p: str) -> Path:
    q = Path(p)
    return (q if q.is_absolute() else base / q).resolve()


# --------------------------------------------------------------------------
# audio io
# --------------------------------------------------------------------------


def read_wav(p: Path):
    import soundfile as sf

    data, sr = sf.read(str(p), dtype="float32", always_2d=True)
    if sr != WORK_SR:
        import librosa

        data = librosa.resample(data.T, orig_sr=sr, target_sr=WORK_SR).T
    return data  # (n, ch)


def write_wav(p: Path, data) -> None:
    import soundfile as sf

    p.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(p), data, WORK_SR, subtype="PCM_16" if p.suffix == ".wav" else None)


def extract_audio(clip: Path, out_wav: Path) -> None:
    run(["ffmpeg", "-y", "-v", "error", "-i", str(clip), "-vn", "-ac", "2", "-ar", str(WORK_SR), str(out_wav)])


def separate(mix_wav: Path, out_dir: Path) -> tuple[Path, Path]:
    """Demucs htdemucs two-stem split. Cached per input."""
    vocals = out_dir / "vocals.wav"
    bg = out_dir / "no_vocals.wav"
    if vocals.exists() and bg.exists() and vocals.stat().st_mtime >= mix_wav.stat().st_mtime:
        return vocals, bg
    tmp = out_dir / "_demucs"
    run(
        [
            sys.executable, "-m", "demucs", "--two-stems", "vocals", "-n", "htdemucs",
            "-d", "cuda" if _cuda() else "cpu", "-o", str(tmp), str(mix_wav),
        ]
    )
    stem_dir = tmp / "htdemucs" / mix_wav.stem
    shutil.move(str(stem_dir / "vocals.wav"), vocals)
    shutil.move(str(stem_dir / "no_vocals.wav"), bg)
    shutil.rmtree(tmp, ignore_errors=True)
    return vocals, bg


def _cuda() -> bool:
    try:
        import torch

        return torch.cuda.is_available()
    except Exception:
        return False


def rms(x) -> float:
    import numpy as np

    return float(np.sqrt(np.mean(np.square(x)) + 1e-12))


# --------------------------------------------------------------------------
# seed-vc
# --------------------------------------------------------------------------


class SeedVC:
    # fp16 defaults to False: on GPUs without tensor cores (e.g. the T1200 laptop GPU: 0.4 TFLOPs in fp16 against
    # 2.0 in fp32) half precision is about 2.8 times SLOWER; the memory used is the same.
    def __init__(self, mode: str = "f0", fp16: bool = False):
        if not SEED_VC_DIR.exists():
            raise FileNotFoundError(f"seed-vc not found at {SEED_VC_DIR}")
        self.mode = mode
        sys.path.insert(0, str(SEED_VC_DIR))
        self._cwd = os.getcwd()
        os.chdir(SEED_VC_DIR)  # seed-vc uses relative paths (configs/, checkpoints/)
        import inference as inf  # noqa: E402

        self.inf = inf
        args = argparse.Namespace(f0_condition=(mode == "f0"), checkpoint=None, config=None, fp16=fp16)
        log(f"Loading Seed-VC ({'f0 44k' if mode == 'f0' else 'speech 22k'}) ...")
        (self.model, self.semantic_fn, self.f0_fn, self.vocoder_fn, self.campplus,
         self.mel_fn, self.mel_args) = inf.load_models(args)
        self.sr = self.mel_args["sampling_rate"]
        self.hop = 512 if mode == "f0" else 256
        self.device = inf.device
        self.fp16 = fp16
        self._ref_cache: dict[str, tuple] = {}

    def speaker_embedding(self, wave_sr):
        """CAM++ embedding of a mono wave at self.sr (for similarity checks)."""
        import torch
        import torchaudio

        w = torch.tensor(wave_sr).unsqueeze(0).float().to(self.device)
        w16 = torchaudio.functional.resample(w, self.sr, 16000)
        feat = torchaudio.compliance.kaldi.fbank(w16, num_mel_bins=80, dither=0, sample_frequency=16000)
        feat = feat - feat.mean(dim=0, keepdim=True)
        with torch.no_grad():
            e = self.campplus(feat.unsqueeze(0))[0]
        return torch.nn.functional.normalize(e, dim=0).cpu().numpy()

    def _prepare_ref(self, key: str, ref_wave):
        import torch
        import torchaudio

        if key in self._ref_cache:
            return self._ref_cache[key]
        ref = torch.tensor(ref_wave[: self.sr * 25]).unsqueeze(0).float().to(self.device)
        ref16 = torchaudio.functional.resample(ref, self.sr, 16000)
        S_ori = self.semantic_fn(ref16)
        mel2 = self.mel_fn(ref.float())
        feat2 = torchaudio.compliance.kaldi.fbank(ref16, num_mel_bins=80, dither=0, sample_frequency=16000)
        feat2 = feat2 - feat2.mean(dim=0, keepdim=True)
        style2 = self.campplus(feat2.unsqueeze(0))
        F0_ori = None
        if self.mode == "f0":
            F0_ori = torch.from_numpy(self.f0_fn(ref16[0], thred=0.03)).to(self.device)[None]
        lens2 = torch.LongTensor([mel2.size(2)]).to(self.device)
        prompt_cond, *_ = self.model.length_regulator(S_ori, ylens=lens2, n_quantizers=3, f0=F0_ori)
        out = (prompt_cond, mel2, style2, F0_ori)
        self._ref_cache[key] = out
        return out

    def convert(self, src_wave, ref_key: str, ref_wave, steps: int = 30, cfg: float = 0.7, max_shift: float = 4.0):
        """src_wave/ref_wave: mono float arrays at self.sr. Returns array of same length."""
        import numpy as np
        import torch
        import torchaudio

        inf = self.inf
        with torch.no_grad():
            prompt_cond, mel2, style2, F0_ori = self._prepare_ref(ref_key, ref_wave)
            src = torch.tensor(src_wave).unsqueeze(0).float().to(self.device)
            src16 = torchaudio.functional.resample(src, self.sr, 16000)
            S_alt = self.semantic_fn(src16)
            mel = self.mel_fn(src.float())
            lens = torch.LongTensor([mel.size(2)]).to(self.device)
            f0 = None
            if self.mode == "f0":
                F0_alt = torch.from_numpy(self.f0_fn(src16[0], thred=0.03)).to(self.device)[None]
                voiced_ref = F0_ori[F0_ori > 1]
                voiced_alt = F0_alt[F0_alt > 1]
                log_alt = torch.log(F0_alt + 1e-5)
                shifted = log_alt.clone()
                if voiced_ref.numel() and voiced_alt.numel():
                    shift = torch.median(torch.log(voiced_ref + 1e-5)) - torch.median(torch.log(voiced_alt + 1e-5))
                    # pitch level is part of the acting (a calm sneer sits lower than a
                    # shout); only move it part-way toward the reference
                    cap = float(max_shift) * SEMITONE_LN
                    shift = torch.clamp(shift, -cap, cap)
                    self.last_shift_semitones = float(shift) / SEMITONE_LN
                    shifted[F0_alt > 1] = log_alt[F0_alt > 1] + shift
                f0 = torch.exp(shifted)
                f0[F0_alt <= 1] = F0_alt[F0_alt <= 1]
            cond, *_ = self.model.length_regulator(S_alt, ylens=lens, n_quantizers=3, f0=f0)

            max_ctx = self.sr // self.hop * 30
            max_src = max_ctx - mel2.size(2)
            ov_f = 16
            ov_w = ov_f * self.hop
            done, chunks, prev = 0, [], None
            while done < cond.size(1):
                cc = cond[:, done: done + max_src]
                last = done + max_src >= cond.size(1)
                cat = torch.cat([prompt_cond, cc], dim=1)
                with torch.autocast(device_type=self.device.type, dtype=torch.float16 if self.fp16 else torch.float32):
                    vc = self.model.cfm.inference(
                        cat, torch.LongTensor([cat.size(1)]).to(self.device), mel2, style2, None, steps,
                        inference_cfg_rate=cfg,
                    )
                    vc = vc[:, :, mel2.size(-1):]
                w = self.vocoder_fn(vc.float()).squeeze()[None, :]
                if done == 0:
                    if last:
                        chunks.append(w[0].cpu().numpy())
                        break
                    chunks.append(w[0, :-ov_w].cpu().numpy())
                    prev = w[0, -ov_w:]
                    done += vc.size(2) - ov_f
                elif last:
                    chunks.append(inf.crossfade(prev.cpu().numpy(), w[0].cpu().numpy(), ov_w))
                    break
                else:
                    chunks.append(inf.crossfade(prev.cpu().numpy(), w[0, :-ov_w].cpu().numpy(), ov_w))
                    prev = w[0, -ov_w:]
                    done += vc.size(2) - ov_f
            out = np.concatenate(chunks).astype("float32")
        # exact length match
        n = len(src_wave)
        return out[:n] if len(out) >= n else np.pad(out, (0, n - len(out)))

    def close(self):
        os.chdir(self._cwd)


# --------------------------------------------------------------------------
# pipeline
# --------------------------------------------------------------------------


def to_mono(x):
    return x.mean(axis=1) if x.ndim == 2 else x


def resample(x, sr_from: int, sr_to: int):
    if sr_from == sr_to:
        return x
    import librosa

    return librosa.resample(x, orig_sr=sr_from, target_sr=sr_to)


def segments_for(spec, duration: float) -> list[dict]:
    if spec in (None, "keep"):
        return []
    if isinstance(spec, str):
        return [{"start": 0.0, "end": duration, "speaker": spec}]
    segs = sorted(spec, key=lambda s: s["start"])
    return [dict(s, start=float(s["start"]), end=min(float(s["end"]), duration)) for s in segs]


def probe_duration(p: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
        stdout=subprocess.PIPE, check=True,
    ).stdout.decode().strip()
    return float(out)


def build_references(cfg: dict, base: Path, clips_dir: Path, work: Path) -> dict[str, dict]:
    """Return {speaker: {"wave44": mono@44.1k, "src": (clip, start, end) or None}}."""
    refs = {}
    for name, spec in cfg["voices"].items():
        if "wav" in spec:
            w = to_mono(read_wav(resolve(base, spec["wav"])))
            refs[name] = {"wave44": w, "src": None}
            continue
        clip = clips_dir / spec["clip"]
        cw = work / clip.stem
        cw.mkdir(parents=True, exist_ok=True)
        mix = cw / "mix.wav"
        if not mix.exists():
            extract_audio(clip, mix)
        vocals, _ = separate(mix, cw)
        v = to_mono(read_wav(vocals))
        s = float(spec.get("start", 0.0))
        e = float(spec.get("end", len(v) / WORK_SR))
        refs[name] = {"wave44": v[int(s * WORK_SR): int(e * WORK_SR)], "src": (spec["clip"], s, e)}
        write_wav(work / f"ref_{name}.wav", refs[name]["wave44"])
        log(f"Reference '{name}': {spec['clip']} {s:.2f}-{e:.2f}s")
    return refs


def process_clip(vc: SeedVC, clip: Path, spec, refs: dict, out_clip: Path, work: Path, settings: dict) -> dict:
    import numpy as np

    dur = probe_duration(clip)
    cw = work / clip.stem
    cw.mkdir(parents=True, exist_ok=True)
    mix = cw / "mix.wav"
    if not mix.exists():
        extract_audio(clip, mix)
    segs = segments_for(spec, dur)
    if not segs:
        out_clip.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(clip, out_clip)
        return {"clip": clip.name, "kept": True}

    vocals_p, bg_p = separate(mix, cw)
    vocals = read_wav(vocals_p)  # (n, 2)
    bg = read_wav(bg_p)
    n = min(len(vocals), len(bg))
    vocals, bg = vocals[:n], bg[:n]
    vmono = to_mono(vocals)
    new_v = np.zeros(n, dtype="float32")
    weight = np.zeros(n, dtype="float32")
    report = {"clip": clip.name, "segments": []}
    xf = int(XFADE * WORK_SR)

    for k, s in enumerate(segs):
        spk = s["speaker"]
        if spk not in refs:
            raise ValueError(f"{clip.name}: speaker '{spk}' has no reference voice")
        a = max(0, int(s["start"] * WORK_SR) - (xf if k > 0 else 0))
        b = min(n, int(s["end"] * WORK_SR) + (xf if k < len(segs) - 1 else 0))
        src = vmono[a:b]
        ref = refs[spk]
        same_as_ref = ref["src"] is not None and ref["src"][0] == clip.name and \
            abs(ref["src"][1] - s["start"]) < 0.05 and abs(ref["src"][2] - s["end"]) < 0.05
        t0 = time.time()
        if same_as_ref or rms(src) < 1e-4:
            out = src.copy()
            how = "reference itself, kept" if same_as_ref else "silent, kept"
        else:
            src_m = resample(src, WORK_SR, vc.sr)
            ref_m = resample(ref["wave44"], WORK_SR, vc.sr)
            max_shift = s.get("max_f0_shift", settings.get("max_f0_shift", 4.0))
            conv = vc.convert(src_m, spk, ref_m, settings.get("diffusion_steps", 30), settings.get("cfg_rate", 0.7),
                              max_shift)
            out = resample(conv, vc.sr, WORK_SR)
            out = out[: len(src)] if len(out) >= len(src) else np.pad(out, (0, len(src) - len(out)))
            out *= rms(src) / max(rms(out), 1e-6)  # loudness match per segment
            how = f"converted, pitch {getattr(vc, 'last_shift_semitones', 0.0):+.1f} st"
        # triangular-edge window for crossfades between segments
        w = np.ones(len(out), dtype="float32")
        if k > 0 and xf:
            w[: 2 * xf] = np.linspace(0, 1, 2 * xf)
        if k < len(segs) - 1 and xf:
            w[-2 * xf:] = np.minimum(w[-2 * xf:], np.linspace(1, 0, 2 * xf))
        new_v[a:b] += out * w
        weight[a:b] += w
        seg_rep = {"speaker": spk, "start": s["start"], "end": s["end"], "how": how, "secs": round(time.time() - t0, 1)}
        # timbre similarity to the reference, before/after (CAM++ cosine)
        try:
            e_ref = vc.speaker_embedding(resample(ref["wave44"], WORK_SR, vc.sr))
            e_src = vc.speaker_embedding(resample(src, WORK_SR, vc.sr))
            e_out = vc.speaker_embedding(resample(out.astype("float32"), WORK_SR, vc.sr))
            seg_rep["sim_before"] = round(float(np.dot(e_ref, e_src)), 3)
            seg_rep["sim_after"] = round(float(np.dot(e_ref, e_out)), 3)
        except Exception as e:  # metrics are best-effort
            seg_rep["sim_error"] = str(e)
        report["segments"].append(seg_rep)
        log(f"  {clip.name} {s['start']:.2f}-{s['end']:.2f}s {spk}: {how}"
            + (f" (similarity to ref {seg_rep.get('sim_before')} -> {seg_rep.get('sim_after')})" if "sim_after" in seg_rep else ""))

    covered = weight > 0
    new_v[covered] /= np.maximum(weight[covered], 1e-6)
    new_v[~covered] = vmono[~covered]  # untouched gaps keep original vocals
    mixed = bg + new_v[:, None]
    peak = float(np.max(np.abs(mixed)))
    if peak > 0.99:
        mixed *= 0.99 / peak
    new_mix = cw / "mix_vc.wav"
    write_wav(new_mix, mixed.astype("float32"))
    write_wav(cw / "vocals_vc.wav", new_v)

    out_clip.parent.mkdir(parents=True, exist_ok=True)
    run(["ffmpeg", "-y", "-v", "error", "-i", str(clip), "-i", str(new_mix), "-map", "0:v:0", "-map", "1:a:0",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out_clip)])
    return report


def stitch(clips: list[Path], final: Path) -> None:
    final.parent.mkdir(parents=True, exist_ok=True)
    lst = final.parent / "concat_vc.txt"
    lst.write_text("".join(f"file '{c.resolve().as_posix()}'\n" for c in clips), encoding="utf-8")
    try:
        run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(final)])
    finally:
        lst.unlink(missing_ok=True)


def transcribe(clips_dir: Path, names: list[str]) -> None:
    from faster_whisper import WhisperModel

    m = WhisperModel("small", device="cuda" if _cuda() else "cpu", compute_type="int8")
    for name in names:
        segs, _ = m.transcribe(str(clips_dir / name), language="zh", vad_filter=True)
        print(f"--- {name}")
        for s in segs:
            print(f"  {s.start:6.2f} - {s.end:6.2f}  {s.text.strip()}")


def main():
    ap = argparse.ArgumentParser(description="Unify character voices across clips (Demucs + Seed-VC)")
    ap.add_argument("--config", required=True)
    ap.add_argument("--only", nargs="+", default=None, help="process only these clip file names")
    ap.add_argument("--transcribe", action="store_true", help="print dialogue timing and exit")
    args = ap.parse_args()

    cfg_path = Path(args.config).resolve()
    base = cfg_path.parent
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    clips_dir = resolve(base, cfg["clips_dir"])
    out_dir = resolve(base, cfg["out_dir"])
    work = out_dir / "_work"
    names = list(cfg["clips"].keys())
    for nm in names:
        if not (clips_dir / nm).exists():
            sys.exit(f"Clip not found: {clips_dir / nm}")

    if args.transcribe:
        transcribe(clips_dir, args.only or names)
        return

    settings = cfg.get("settings", {})
    todo = args.only or names
    vc = None
    reports = []
    try:
        refs = build_references(cfg, base, clips_dir, work)
        vc = SeedVC(mode=settings.get("mode", "f0"), fp16=settings.get("fp16", False))
        for nm in todo:
            log(f"Processing {nm} ...")
            reports.append(process_clip(vc, clips_dir / nm, cfg["clips"][nm], refs, out_dir / nm, work, settings))
    finally:
        if vc:
            vc.close()

    rp = out_dir / "voice_report.json"
    old = {r["clip"]: r for r in json.loads(rp.read_text(encoding="utf-8"))} if rp.exists() else {}
    old.update({r["clip"]: r for r in reports})
    reports = [old[n] for n in names if n in old]
    rp.write_text(json.dumps(reports, indent=2, ensure_ascii=False), encoding="utf-8")
    result = {"success": True, "out_dir": str(out_dir), "report": str(out_dir / "voice_report.json")}
    if cfg.get("final") and all((out_dir / nm).exists() for nm in names):
        final = resolve(base, cfg["final"])
        stitch([out_dir / nm for nm in names], final)
        result["final"] = str(final)
        result["final_duration"] = probe_duration(final)
        log(f"Final: {final} ({result['final_duration']:.2f}s)")
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
