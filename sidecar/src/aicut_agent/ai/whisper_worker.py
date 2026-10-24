"""Standalone faster-whisper worker.

Runs under the *user's* Python (the one with faster-whisper + CUDA), not the
sidecar venv, so it must only use the standard library and faster-whisper.

    python whisper_worker.py request.json

request.json: {"audio", "model", "device", "compute_type", "language", "initial_prompt",
               "beam_size", "vad_filter"}
stdout: one JSON object per line:
    {"event": "info", ...} / {"event": "progress", "value": 0..1}
    {"event": "result", "language": "zh", "duration": 12.3, "segments": [{start, end, text}]}
    {"event": "error", "message": "..."}
"""

import json
import sys
import time


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def load_model(req):
    # On Windows torch ships the cuBLAS/cuDNN DLLs that CTranslate2 needs;
    # importing it first puts them on the DLL search path.
    try:
        import torch  # noqa: F401
    except Exception:
        pass
    from faster_whisper import WhisperModel

    device = req.get("device", "cuda")
    compute_type = req.get("compute_type", "int8_float16")
    model_name = req.get("model", "medium")
    attempts = [(device, compute_type)]
    if device == "cuda":
        attempts.append(("cpu", "int8"))
    last = None
    for dev, ct in attempts:
        for local_only in (True, False):
            try:
                model = WhisperModel(model_name, device=dev, compute_type=ct,
                                     local_files_only=local_only)
                return model, dev, ct
            except Exception as e:  # missing download, CUDA problem, bad compute type...
                last = e
    raise RuntimeError(f"cannot load Whisper model '{model_name}': {last}")


def main():
    req = json.loads(open(sys.argv[1], encoding="utf-8").read())
    t0 = time.time()
    model, device, compute_type = load_model(req)
    emit({"event": "info", "device": device, "compute_type": compute_type,
          "load_sec": round(time.time() - t0, 1)})
    language = req.get("language") or None
    if language == "auto":
        language = None
    words_wanted = bool(req.get("word_timestamps", False))
    segments, info = model.transcribe(
        req["audio"],
        language=language,
        beam_size=int(req.get("beam_size", 5)),
        vad_filter=bool(req.get("vad_filter", True)),
        initial_prompt=req.get("initial_prompt") or None,
        condition_on_previous_text=False,
        word_timestamps=words_wanted,
    )
    duration = float(info.duration or 0) or 1.0
    out = []
    for seg in segments:
        text = seg.text.strip()
        if text:
            item = {"start": round(seg.start, 3), "end": round(seg.end, 3), "text": text,
                    "avg_logprob": round(seg.avg_logprob, 3), "no_speech_prob": round(seg.no_speech_prob, 3)}
            if words_wanted and seg.words:
                item["words"] = [{"w": w.word, "s": round(w.start, 3), "e": round(w.end, 3),
                                  "p": round(w.probability, 3)} for w in seg.words]
            out.append(item)
        emit({"event": "progress", "value": min(1.0, seg.end / duration)})
    result = {"event": "result", "language": info.language, "duration": info.duration,
              "device": device, "segments": out, "elapsed_sec": round(time.time() - t0, 1)}
    if req.get("output"):
        # Full-length films produce MBs of JSON: hand it over through a file, not stdout.
        with open(req["output"], "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False)
        emit({"event": "result_file", "path": req["output"]})
    else:
        emit(result)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        emit({"event": "error", "message": f"{type(e).__name__}: {e}"})
        sys.exit(1)
