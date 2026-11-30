"""What the earlier episodes of a series have already made clear.

Every episode is written by its own run. The storyline of an episode finds the rules, identities, truths and motives a viewer must
understand; without a memory of the earlier episodes every episode explains them again (a character "who is" in every
episode, the same rule re-told), and in the merged season that is the same thing said three times. The reader's check
(clarity.py) has the opposite problem: it takes a person the earlier episodes introduced for someone the narration never
explained.

The facts are kept in a file next to the episodes (aicut-facts.json), like the names of the characters (cast.py), so a
single episode made on its own, or a batch that starts in the middle of the season, gets them too. The first time, and
whenever an earlier episode is missing from it, the registry is built from the storylines that earlier episodes left in their
work folders. An episode sees the facts of the episodes before it, never its own, and re-making an episode replaces its facts.
"""

from __future__ import annotations

import json
import logging
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .cast import _natural, _number

log = logging.getLogger("aicut.commentary.facts")

FILE = "aicut-facts.json"
KINDS = ("rule", "identity", "truth", "motive")    # what carries on from episode to episode (a "结局" or a time-line layer does not)
KIND_NAMES = {"rule": "规则", "identity": "身份", "truth": "真相", "motive": "动机"}
MAX_FACTS = 60          # what an episode is told about the earlier ones
MAX_CHARS = 70
SAME = 0.7              # similarity from which two facts are the same


def facts_of(storyline: dict[str, Any]) -> list[dict[str, str]]:
    """The facts of one episode's storyline: its rules the film is sure of, its key points that carry on and rest on the text."""
    out: list[dict[str, str]] = []
    for r in storyline.get("rules") or []:
        if isinstance(r, dict) and r.get("sure", True) and str(r.get("text") or "").strip():
            out.append({"kind": "rule", "text": str(r["text"]).strip()[:MAX_CHARS]})
    for p in storyline.get("key_points") or []:
        if isinstance(p, dict) and p.get("kind") in KINDS and not p.get("inferred") and str(p.get("text") or "").strip():
            out.append({"kind": str(p["kind"]), "text": str(p["text"]).strip()[:MAX_CHARS]})
    return out


def _similar(a: str, b: str) -> bool:
    return a == b or SequenceMatcher(None, a, b).ratio() >= SAME


def known_texts(series_known: str) -> list[str]:
    """The plain facts of a text made by FactsRegistry.as_text (for the checks that compare a new fact with the known ones)."""
    out = []
    for line in str(series_known or "").splitlines():
        t = re.sub(r"^\s*[-•]\s*", "", line)
        t = re.sub(r"^[【\[][^】\]]{1,6}[】\]]\s*", "", t)
        t = re.sub(r"[（(]第?\d+集[)）]\s*$", "", t).strip()
        if t:
            out.append(t)
    return out


class FactsRegistry:
    def __init__(self, path: Path):
        self.path = path
        self.facts: list[dict[str, Any]] = []     # {"src": episode file stem, "ep": number or None, "kind", "text"}

    # -- storage --------------------------------------------------------------------------------------------------
    def load(self) -> bool:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        self.facts = [f for f in data.get("facts", []) if isinstance(f, dict) and f.get("text") and f.get("src")]
        return True

    def save(self) -> None:
        try:
            self.path.write_text(json.dumps({"facts": self.facts}, ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError as e:
            log.warning("facts registry not saved: %s", e)

    # -- building -------------------------------------------------------------------------------------------------
    def add_episode(self, src: Path, storyline: dict[str, Any]) -> int:
        """The facts of this episode replace the ones it had. -> how many facts the episode has."""
        self.facts = [f for f in self.facts if f["src"] != src.stem]
        num = _number(src.name)
        mine = facts_of(storyline)
        self.facts.extend({"src": src.stem, "ep": num, "kind": f["kind"], "text": f["text"]} for f in mine)
        return len(mine)

    def sync(self, src: Path) -> int:
        """Loads the file, then adds what the earlier episodes' storylines have that it does not (an episode made before this
        existed, a file that was deleted). -> how many episodes were added."""
        self.load()
        have = {f["src"] for f in self.facts}
        mine = _number(src.name)
        added = 0
        for d in sorted(src.parent.glob("*.aicut解说"), key=lambda p: _natural(p.name)):
            stem = d.name[:-len(".aicut解说")]
            num = _number(d.name)
            if stem == src.stem or stem in have or not (d / "storyline.json").is_file():
                continue
            if mine is not None and num is not None and num >= mine:
                continue
            try:
                data = json.loads((d / "storyline.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            sl = data.get("value") if isinstance(data, dict) and "_key" in data else data
            if isinstance(sl, dict):
                self.facts.extend({"src": stem, "ep": num, "kind": f["kind"], "text": f["text"]} for f in facts_of(sl))
                added += 1
        if added:
            self.save()
        return added

    # -- use ------------------------------------------------------------------------------------------------------
    def known(self, src: Path) -> list[dict[str, Any]]:
        """The facts the episodes before `src` made clear: never its own, none of a later episode; the same fact once; at most
        MAX_FACTS (the latest ones when there are more)."""
        mine = _number(src.name)
        seen = [f for f in self.facts if f["src"] != src.stem and (mine is None or f.get("ep") is None or f["ep"] < mine)]
        seen.sort(key=lambda f: (f.get("ep") is None, f.get("ep") or 0))
        out: list[dict[str, Any]] = []
        for f in seen:
            if not any(_similar(f["text"], o["text"]) for o in out):
                out.append(f)
        return out[-MAX_FACTS:]

    def as_text(self, src: Path) -> str:
        return "\n".join(f"- 【{KIND_NAMES.get(f['kind'], f['kind'])}】{f['text']}" + (f"（第{f['ep']}集）" if f.get("ep") is not None else "")
                         for f in self.known(src))
