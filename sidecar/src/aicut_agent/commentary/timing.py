"""How long every stage of a commentary run took, for the report (so the slow ones can be seen and tuned)."""

from __future__ import annotations

import time

from .. import usage as usage_lib


class Stages:
    """mark("name") ends the stage that is running and starts `name`; done() ends the last one."""

    def __init__(self, first: str = "准备") -> None:
        self.t = time.time()
        self.name = first
        self.spent: dict[str, float] = {}

    def mark(self, name: str) -> None:
        now = time.time()
        self.spent[self.name] = self.spent.get(self.name, 0.0) + (now - self.t)
        self.t, self.name = now, name
        usage_lib.set_stage(name)      # the large-model requests from now on are counted under this stage

    def done(self) -> dict[str, int]:
        self.mark("")
        return {k: round(v) for k, v in self.spent.items() if v >= 0.5}

    @staticmethod
    def text(spent: dict[str, int]) -> str:
        return "；".join(f"{k} {v // 60}分{v % 60:02d}秒" for k, v in spent.items() if v >= 5)
