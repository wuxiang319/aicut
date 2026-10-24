"""Re-run the quote check on the quote candidates recorded in a commentary report.json.

    python tests/try_quotes.py <video>
"""
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

from aicut_agent.commentary import checks
from aicut_agent.commentary.checks import verify_quotes
from aicut_agent.commentary.scenes import build_tokens
from aicut_agent.config import Config

_finish_end = checks.finish_end


def _traced(words, end, limit):
    """--words: print what Whisper heard for every clip (debugging cut_off verdicts)"""
    r = _finish_end(words, end, limit)
    print(f"  end={end:.2f} limit={limit:.2f} -> {r}  " + " ".join(f"{s:.2f}-{e:.2f}:{t}" for s, e, t in words))
    return r


if "--words" in sys.argv:
    sys.argv.remove("--words")
    checks.finish_end = _traced


async def main():
    src = Path(sys.argv[1])
    cfg = Config()
    work = src.parent / f"{src.stem}.aicut解说"
    tr = json.loads(next(work.glob("transcript-*.json")).read_text(encoding="utf-8"))
    tokens = build_tokens(tr["segments"])
    report = json.loads((work / "report.json").read_text(encoding="utf-8"))

    def original(a, b):
        return "".join(t.text for t in tokens if a <= (t.start + t.end) / 2 <= b)

    quotes = [SimpleNamespace(id=d["id"], match_start=d["start"] + 0.1, quote_end=d["nominal_end"] - 0.3,
                              anchor=original(d["start"], d["nominal_end"] - 0.3))
              for d in report.get("quote_check", [])]
    drop, notes, details = await verify_quotes(cfg, src, quotes, original, tr.get("language"), 1e9,
                                               cfg.get("commentary", "whisper_model") or cfg.get("asr", "local_model"))
    for d in details:
        print(json.dumps(d, ensure_ascii=False))
    print("drop", sorted(drop))
    print("\n".join(notes))


asyncio.run(main())
