"""主题解说 keeps the names (names.py): the clean-up rewrites and the fact check may not swap a name for an appearance label."""

import asyncio

from aicut_agent.commentary import theme as T
from aicut_agent.commentary import themewriter
from test_commentary_theme_overview import BRIEF, STORY, Ctx, S, beat, prep, rows_for

CHARS = [{"name": "阿明", "orig": "Ming", "note": "健身教练"}, {"name": "小雅", "orig": "Ya", "note": "邻居"}]


class W:
    def __init__(self, rewrites, facts):
        self.rewrites, self.facts = rewrites, facts

    async def rewrite_lines(self, items, instruction):
        return {it["id"]: self.rewrites[it["id"]] for it in items if it["id"] in self.rewrites}

    async def verify_facts(self, items, window, cast, material):
        return {it["id"]: self.facts[it["id"]] for it in items if it["id"] in self.facts}


def _lines():
    long = ("阿明每天清晨五点起床，绕着小区跑完十公里，再回到空荡荡的公寓里独自做早饭，"
            "吃完就去健身房上第一节课")   # longer than a line may be: rewritten
    assert T.TP.cn_len(long) > T.MAX_LINE_CHARS
    return [{"id": "L001", "text": long, "type": "fact", "beat": "B2", "events": ["E004"], "at": 400.0, "role": ""},
            {"id": "L002", "text": "小雅敲开阿明的门，递来一盒饺子。", "type": "fact", "beat": "B2", "events": ["E004"],
             "at": 410.0, "role": ""},
            {"id": "L003", "text": "阿明第一次笑了，收下了那盒饺子。", "type": "fact", "beat": "B2", "events": ["E005"],
             "at": 420.0, "role": ""}]


def test_clean_up_and_fact_check_keep_the_names():
    rows = rows_for(12)
    beats = [beat("B2", "story", ["E004", "E005"], 6)]
    w = W(rewrites={"L001": "短发男子每天清晨五点起床跑完十公里"},                       # name -> label: refused
          facts={"L002": {"problem": "画面里是女子", "fix": "长发女子敲开阿明的门，递来一盒饺子。"},   # refused
                 "L003": {"problem": "是第二次", "fix": "阿明又一次笑了，收下了那盒饺子。"}})      # a real fix: taken
    report: dict = {}
    out = asyncio.run(T._tidy(Ctx(), S, _lines(), rows, {"characters": CHARS}, w, report, prep(STORY, BRIEF), beats))
    texts = [ln["text"] for ln in out]
    assert texts[0].startswith("阿明每天清晨") and texts[1].startswith("小雅敲开")
    assert texts[2] == "阿明又一次笑了，收下了那盒饺子。"
    assert report["tidy"]["name_guard"] == 2


def test_the_theme_writer_is_told_how_to_call_people():
    assert "没有名字的人按身份称呼" in themewriter.voice_guide("light", True)
