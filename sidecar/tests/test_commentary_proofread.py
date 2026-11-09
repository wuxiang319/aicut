import asyncio
from dataclasses import dataclass, field
from typing import Any

from aicut_agent.commentary import proofread


@dataclass
class U:
    id: str
    text: str
    kind: str = "narr"
    role: str = ""
    match_start: float = 0.0
    review: dict[str, Any] = field(default_factory=dict)


@dataclass
class Sc:
    id: str
    start: float
    end: float
    segs: list[int] = field(default_factory=list)


class FakeWriter:
    def __init__(self, issues):
        self.issues = issues
        self.prompts = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"issues": self.issues}


def _units(n=10):
    return [U(f"u_{i:03d}", f"艾莉和莉娜在泥潭边第{i}次商量对策并继续赶路", match_start=100.0 + i) for i in range(n)]


def _run(writer, units):
    return asyncio.run(proofread.run(writer, units, [Sc("S001", 0, 400)], [], {}, "故事线", "人物表"))


def test_accept_needs_evidence_and_a_sane_line():
    old = "艾莉彻底没入泥潭窒息溺亡"
    assert proofread.accept(old, "莉娜整个人沉进泥潭里藏身", "76:53 [画面 V159] 只露出脑袋") == "莉娜整个人沉进泥潭里藏身"
    assert proofread.accept(old, "莉娜整个人沉进泥潭里藏身", "") == ""          # no evidence
    assert proofread.accept(old, "莉娜整个人沉进泥潭里藏身", "她后来还活着") == ""   # no time / id in it
    assert proofread.accept(old, old, "76:53") == ""                              # unchanged
    assert proofread.accept(old, "死了", "76:53") == ""                           # far too short
    assert proofread.accept(old, "莉娜陷在泥里，可以看到她仰着头", "76:53") == ""   # talks about the picture


def test_wrong_line_is_rewritten_and_kept_for_the_marker():
    us = _units()
    w = FakeWriter([{"id": "u_003", "kind": "死亡", "problem": "她没有死", "evidence": "76:53 [画面 V159] 仍露出脑袋",
                     "text": "莉娜被泥浆淹到下巴，拼命仰头喘气"}])
    stats = _run(w, us)
    assert stats["found"] == 1 and stats["fixed"] == 1 and stats["rejected"] == 0
    assert us[3].text == "莉娜被泥浆淹到下巴，拼命仰头喘气"
    assert us[3].review["proofread"]["before"].startswith("艾莉和莉娜在泥潭边第3次")
    assert stats["fixes"][0]["id"] == "u_003"
    assert "[画面" in w.prompts[0] or "素材" in w.prompts[0]


def test_unsupported_rewrites_are_dropped_and_the_share_is_capped():
    us = _units(20)
    issues = [{"id": f"u_{i:03d}", "problem": "x", "evidence": "01:00 V001", "text": f"莉娜在第{i}段泥潭里藏身屏住呼吸"}
              for i in range(20)]
    issues.append({"id": "u_999", "evidence": "01:00", "text": "不存在的这一句不能改"})
    issues.append({"id": "u_001", "evidence": "", "text": "没有依据的改写不能用呀"})
    stats = _run(FakeWriter(issues), us)
    assert stats["fixed"] == 6                       # 30% of 20 lines
    assert stats["rejected"] >= 2
    assert sum(1 for u in us if "proofread" in u.review) == 6


def test_short_narration_is_left_alone():
    us = _units(5)
    stats = _run(FakeWriter([{"id": "u_001", "evidence": "01:00", "text": "莉娜在泥潭里藏身屏住呼吸"}]), us)
    assert stats["fixed"] == 0 and "proofread" not in us[1].review
