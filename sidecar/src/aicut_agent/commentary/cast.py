"""One Chinese name per character for a whole series.

Every episode is written by a separate run, and the model transliterates a foreign name freely each time: the
heroine "Lucky" was 卢西亚娜 in one episode, 拉奇 in the next and 乐琪 in the rest. The names found so far used to travel
only inside one batch (an episode that failed, an episode made on its own, or a batch that started in the middle of the
season gave the next one no names at all).

The names are now kept in a file next to the episodes (aicut-cast.json). The first episode that has a character decides
its name; later episodes get the list before they write anything, and the characters their outline finds are matched to
it (by the English name, so 乐琪 and 拉奇 for "Lucky" become one person) and renamed to the registered name. The file is
plain JSON: to change a name for the whole series, edit it there and make the episodes again."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

log = logging.getLogger("aicut.commentary.cast")

FILE = "aicut-cast.json"
MAX_PEOPLE = 40
TITLES = {"agent", "special", "detective", "det", "officer", "mr", "mrs", "ms", "miss", "dr", "captain", "capt", "sheriff",
          "judge", "the", "sir", "lady", "inspector", "sergeant", "sgt", "lt", "lieutenant", "chief", "director"}


def _natural(name: str) -> list[Any]:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _number(name: str) -> int | None:
    stem = Path(name).name.split(".")[0]
    for rx in (re.compile(r"[Ss]\d{1,2}\s*[Ee][Pp]?\s*(\d{1,4})"), re.compile(r"第\s*(\d{1,4})\s*[集话話回期]"),
               re.compile(r"(?<![A-Za-z])[Ee][Pp]?\s*(\d{1,4})(?!\d)")):
        m = rx.search(stem)
        if m:
            return int(m.group(1))
    nums = re.findall(r"(?<![\dxXhH])(\d{1,4})(?![\dpPkKiI])", stem)
    return int(nums[-1]) if nums else None


def _words(part: str) -> frozenset[str]:
    part = re.sub(r"[（(].*?[)）]", " ", part)
    return frozenset(w for w in re.findall(r"[a-z]+", part.lower()) if w not in TITLES and len(w) > 1)


def aliases(orig: str) -> list[frozenset[str]]:
    """The English names of a character: 'Luciana Armstrong / Lucky' -> [{luciana, armstrong}, {lucky}]."""
    out = []
    for part in re.split(r"[/／、,，;；]", str(orig or "")):
        w = _words(part)
        if w:
            out.append(w)
    return out


def given_names(orig: str) -> set[str]:
    """First names: 'Priscilla Whitaker / Priscilla Masterson' -> {priscilla}. (The model invents surnames, and a
    different one in every episode.)"""
    out = set()
    for part in re.split(r"[/／、,，;；]", str(orig or "")):
        words = [w for w in re.findall(r"[a-z]+", re.sub(r"[（(].*?[)）]", " ", part.lower())) if w not in TITLES]
        if words and len(words[0]) >= 4:
            out.add(words[0])
    return out


def same_person(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a.get("name") and a.get("name") == b.get("name"):
        return True
    for x in aliases(a.get("orig", "")):
        for y in aliases(b.get("orig", "")):
            if x <= y or y <= x:
                return True
    return bool(given_names(a.get("orig", "")) & given_names(b.get("orig", "")))


class CastRegistry:
    def __init__(self, path: Path):
        self.path = path
        self.people: list[dict[str, str]] = []

    # -- storage --------------------------------------------------------------------------------------------------
    def load(self) -> bool:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.people = [p for p in data.get("people", []) if isinstance(p, dict) and p.get("name")]
            return True
        except (OSError, ValueError):
            return False

    def save(self) -> None:
        try:
            self.path.write_text(json.dumps({"people": self.people[:MAX_PEOPLE]}, ensure_ascii=False, indent=1),
                                 encoding="utf-8")
        except OSError as e:
            log.warning("cast registry not saved: %s", e)

    def bootstrap(self, src: Path) -> int:
        """Starts the registry from the dossiers of the episodes before this one that are already made (their
        names win in episode order). Returns how many people were taken over."""
        mine = _number(src.name)
        found = []
        for d in src.parent.glob("*.aicut解说"):
            if d.name == f"{src.stem}.aicut解说" or not (d / "dossier.json").is_file():
                continue
            num = _number(d.name)
            if mine is not None and num is not None and num >= mine:
                continue
            found.append((num if num is not None else 10 ** 6, _natural(d.name), d))
        before = len(self.people)
        for _num, _key, d in sorted(found, key=lambda x: (x[0], x[1])):
            try:
                chars = json.loads((d / "dossier.json").read_text(encoding="utf-8")).get("characters") or []
            except (OSError, ValueError):
                continue
            self.add([c for c in chars if isinstance(c, dict)])
        return len(self.people) - before

    def open(self, src: Path) -> None:
        """Loads the registry of this series (next to the episode), or builds it from the earlier dossiers."""
        if not self.load():
            if self.bootstrap(src):
                self.save()

    # -- use ------------------------------------------------------------------------------------------------------
    def find(self, c: dict[str, Any]) -> dict[str, str] | None:
        hits = [p for p in self.people if same_person(p, c)]
        return hits[0] if len(hits) == 1 else None  # two candidates (same surname...): not sure, so not the same

    def add(self, chars: list[dict[str, Any]]) -> int:
        """New people are registered; known ones keep their name (and learn the English name / note they lack)."""
        added = 0
        for c in chars:
            name = str(c.get("name") or "").strip()
            if not name:
                continue
            hits = [p for p in self.people if same_person(p, c)]
            if len(hits) > 1:  # only a surname that two registered people share: not a new person, not a known one
                continue
            known = hits[0] if hits else None
            if known is None:
                if any(p["name"] == name for p in self.people):
                    continue
                self.people.append({"name": name, "orig": str(c.get("orig") or ""), "note": str(c.get("note") or "")[:60]})
                added += 1
            else:
                if not known.get("orig") and c.get("orig"):
                    known["orig"] = str(c["orig"])
                if not known.get("note") and c.get("note"):
                    known["note"] = str(c["note"])[:60]
        return added

    def apply(self, chars: list[dict[str, Any]]) -> list[tuple[str, str]]:
        """Renames the characters of an outline to their registered names. -> [(name the model chose, registered name)]"""
        renamed = []
        for c in chars:
            if not isinstance(c, dict):
                continue
            p = self.find(c)
            if p is not None and c.get("name") and c["name"] != p["name"]:
                renamed.append((c["name"], p["name"]))
                c["name"] = p["name"]
        return renamed

    def as_text(self, limit: int = 24) -> str:
        return "；".join(f"{p['name']}" + (f"（{p['orig']}）" if p.get("orig") else "") + (f" {p['note']}" if p.get("note") else "")
                        for p in self.people[:limit])
