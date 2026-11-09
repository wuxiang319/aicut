"""The picture review does not write the story away; a crowded stretch (the climax) gets more lines."""
import asyncio

from aicut_agent.commentary import review_guard as G
from aicut_agent.commentary import story as S
from aicut_agent.commentary.pipeline import Unit
from aicut_agent.commentary.writer import Writer


def test_a_rewrite_that_loses_the_scene_is_refused():
    # the real rewrites that cost the last minutes of 复活男 their plot
    assert not G.rewrite_ok("巨大的火球穿透巨轮甲板，整艘海上母舰陷入无边火海。", "女孩静静侧躺着。")
    assert not G.rewrite_ok("新闻报道跨国企业巨轮失事沉没，搜救与伤亡统计极度困难。", "屋内一片死寂。")
    assert not G.rewrite_ok("石焕抓住破绽戴铐暴起，迅猛撂倒身旁的黑衣守卫。", "石焕低头沉默，艺琳在一旁站立。")   # not short, but no action left
    assert not G.rewrite_ok("窗户猛然碎裂，惊恐的同伴抬头发现悬挂上吊的人体。", "大厦外静悄悄一片。")
    # a rewrite that only fits the wording to the picture is fine
    assert G.rewrite_ok("他将特警狠狠撞向玻璃，救下艺琳与Black冷冷对峙。", "借势将特警狠撞向玻璃，救下妹妹后与强敌冷冷对峙。")
    assert G.rewrite_ok("三十一岁的都石焕终于通过求职考核。", "三十一岁的石焕终于通过考核。")
    assert G.rewrite_ok("他走进房间。", "他推门走进房间。")                       # no action word to lose


def unit(uid, events, role=""):
    u = Unit(id=uid, kind="narr", act=1, text="x", anchor="", role=role)
    u.review = {"events": events}
    return u


def test_the_lines_that_tell_a_must_tell_event_are_the_plot_lines():
    ledger = [{"id": "E1", "importance": 3}, {"id": "E2", "importance": 2}, {"id": "E3", "importance": 3}]
    units = [unit("a", ["E1"]), unit("b", ["E2"]), unit("c", ["E2", "E3"]), unit("d", []), unit("e", ["E1"], role="explain")]
    assert G.plot_unit_ids(units, ledger) == {"a", "c"}                      # an explain line is about the story, not a scene


def ev(i, t, imp=3, text="x"):
    return {"id": f"E{i:03d}", "start": float(t), "importance": imp, "text": text, "event": text, "scenes": ["S1"],
            "time": "00:00"}


def test_a_crowded_stretch_gets_two_lines_per_event_and_a_long_event_one_more():
    crowd = [ev(i, 100 + 20 * i) for i in range(1, 10)]                       # nine must-tell events in three minutes
    alone = [ev(20, 3000), ev(21, 5000, text="多" * 80)]
    q = S.quotas(crowd + alone + [ev(30, 100, imp=2)])
    assert all(q[e["id"]] == 2 for e in crowd)
    assert q["E020"] == 1 and q["E021"] == 2                                  # long: described in several steps
    assert "E030" not in q                                                    # only the must-tell events have a quota


class Capture(Writer):
    def __init__(self):
        self.prompts = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"lines": []}


def test_the_act_writer_is_told_how_many_lines_a_must_tell_event_needs():
    events = [dict(ev(i, 100 + 20 * i), event=f"事件{i}") for i in range(1, 10)]
    w = Capture()
    act = {"act": 3, "title": "高潮", "lines": 30, "first_scene": "S1", "last_scene": "S1"}
    s = {"kind": "film", "mode": "story", "hook_style": "auto"}
    asyncio.run(w.act_lines(act, "S1 [00:00-00:10]\n  00:01 台词", {"characters": [], "events": events, "theme": ""}, s,
                            False, False, [], act_scenes={"S1"}))
    p = w.prompts[0]
    assert "［至少 2 句］" in p and "高潮" in p and "不能用一句话带过一整场戏" in p
