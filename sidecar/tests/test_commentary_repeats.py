"""The same thing told twice in the deep commentary / episode commentary (E07 of Trinity, 2026-12-02): story mode had no
global repeat check, only the theme commentary had one."""
import asyncio

from aicut_agent.commentary import repeats as R
from aicut_agent.commentary import themeplan as TP
from aicut_agent.commentary.pipeline import Unit
from aicut_agent.commentary.writer import Writer


def narr(uid, text, role="", events=None):
    return Unit(id=uid, kind="narr", act=1, text=text, anchor="", role=role, review={"events": list(events or [])})


def quote(uid, text):
    return Unit(id=uid, kind="quote", act=1, text=text, anchor="")


class Judge:
    """The model: says "same" for the pairs (first text, second text) it is given."""
    def __init__(self, same=(), fail=False):
        self.same, self.fail, self.asked = set(same), fail, []

    async def judge_repeats(self, rows):
        self.asked.append(rows)
        if self.fail:
            raise RuntimeError("down")
        return {r["id"]: (r["first"].split("：", 1)[1], r["second"].split("：", 1)[1]) in self.same for r in rows}


def ids(units):
    return [u.id for u in units]


# the pairs of E07 that were heard twice, with what the wording of each pair is worth
def test_the_measured_similarity_of_the_e07_pairs():
    s = TP.similarity
    assert s("火控连连告警，六枚鱼雷正在逼近", "鱼雷！六枚鱼雷正在逼近") >= R.HARD                    # narration + quote: literal
    assert R.CANDIDATE <= s("他用密歇根号的金属，做了件纪念品", "汤姆送上用密歇根号金属做的纪念品") < R.HARD   # 0.51: needs the event
    assert R.CANDIDATE <= s("汤姆掏出物件逼问，要弄清他的真实计划", "汤姆在舱内逼问这名被反铐的年轻艇员，追问他到底有什么计划。") < R.HARD
    assert s("反潜导弹直扑堪萨斯号！", "艇员发现反潜导弹来袭") < R.HARD


def test_narration_that_translates_the_quote_next_to_it_is_removed_and_the_quote_stays():
    us = [narr("u_046", "德克尔盯着火控屏幕。"), narr("u_047", "火控连连告警，六枚鱼雷正在逼近"), quote("q_049", "鱼雷！六枚鱼雷正在逼近")]
    left, res = asyncio.run(R.sweep(Judge(), us))
    assert ids(left) == ["u_046", "q_049"]
    assert res["dropped"][0]["id"] == "u_047" and res["dropped"][0]["like"] == "q_049" and res["dropped"][0]["by"] == "wording"
    # the quote is the film's own voice: it goes last whichever comes first
    left, _ = asyncio.run(R.sweep(Judge(), [quote("q_1", "鱼雷！六枚鱼雷正在逼近"), narr("u_2", "火控连连告警，六枚鱼雷正在逼近")]))
    assert ids(left) == ["q_1"]


def test_two_lines_that_tell_the_same_event_in_much_the_same_words_are_one_line():
    a = narr("u_091", "他用密歇根号的金属，做了件纪念品", events=["E049", "E050"])
    b = narr("u_093", "汤姆送上用密歇根号金属做的纪念品", events=["E050"])
    left, res = asyncio.run(R.sweep(Judge(), [a, narr("u_092", "德克尔没有接。"), b]))
    assert ids(left) == ["u_091", "u_092"] and res["dropped"][0]["id"] == "u_093"
    # the same wording about another event is not a repeat (the model decides)
    c = narr("u_093", "汤姆送上用密歇根号金属做的纪念品", events=["E077"])
    left, res = asyncio.run(R.sweep(Judge(), [narr("u_091", "他用密歇根号的金属，做了件纪念品", events=["E049"]), c]))
    assert ids(left) == ["u_091", "u_093"] and res["asked"] == 1


def test_the_line_that_tells_less_goes_and_its_events_stay_told():
    big = narr("u_1", "他用密歇根号的金属，做了件纪念品", events=["E049", "E050"])
    small = narr("u_2", "汤姆送上用密歇根号金属做的纪念品", events=["E050"])
    assert R.which_goes(small, big) is small and R.which_goes(big, small) is small      # fewer events goes, whichever is first
    a = narr("u_1", "他用密歇根号的金属，做了件纪念品", events=["E050"])
    b = narr("u_2", "汤姆送上用密歇根号金属做的纪念品", events=["E051"])
    assert R.which_goes(a, b) is b                                                      # neither has more: the later one
    left, res = asyncio.run(R.sweep(Judge(), [narr("u_5", "他用密歇根号的金属，做了件纪念品", events=["E050", "E051"]),
                                              narr("u_6", "汤姆送上用密歇根号金属做的纪念品", events=["E050", "E052"])]))
    assert ids(left) == ["u_5"] and left[0].review["events"] == ["E050", "E051", "E052"]


def test_an_explanation_line_goes_before_the_line_of_the_story_it_repeats():
    ex = narr("u_cl_01", "汤姆掏出物件逼问，要弄清他的真实计划", role="explain")
    main = narr("u_038", "汤姆在舱内逼问这名被反铐的年轻艇员，追问他到底有什么计划。")
    judge = Judge(same={(ex.text, main.text)})
    left, res = asyncio.run(R.sweep(judge, [ex, main]))
    assert ids(left) == ["u_038"] and res["dropped"][0]["by"] == "model"


def test_the_model_decides_the_rewordings_and_a_no_keeps_both():
    a = narr("r_001", "反潜导弹直扑堪萨斯号！", role="recap")
    b = narr("r_002", "艇员发现反潜导弹来袭", role="recap")
    left, res = asyncio.run(R.sweep(Judge(same={(a.text, b.text)}), [a, b]))
    assert ids(left) == ["r_001"] and res["asked"] == 1
    left, res = asyncio.run(R.sweep(Judge(same=()), [a, b]))
    assert ids(left) == ["r_001", "r_002"] and not res["dropped"]
    # the quote is shown to the model as the film's own voice
    judge = Judge()
    asyncio.run(R.sweep(judge, [narr("u_1", "再潜下去这东西就要挑起世界大战"), quote("q_2", "一停下，这东西就引发三战")]))
    assert judge.asked[0][0]["second"].startswith("原声：") and judge.asked[0][0]["first"].startswith("解说：")


def test_when_the_model_is_not_there_only_the_literal_repeats_go():
    us = [narr("u_1", "反潜导弹直扑堪萨斯号！"), narr("u_2", "艇员发现反潜导弹来袭"),
          narr("u_3", "火控连连告警，六枚鱼雷正在逼近"), quote("q_4", "鱼雷！六枚鱼雷正在逼近")]
    left, res = asyncio.run(R.sweep(Judge(fail=True), us))
    assert ids(left) == ["u_1", "u_2", "q_4"] and "error" in res
    left, res = asyncio.run(R.sweep(Judge(), us, ask=False))
    assert ids(left) == ["u_1", "u_2", "q_4"] and res["asked"] == 0


def test_the_cold_open_the_closing_words_and_scenes_that_play_by_themselves_are_left_alone():
    hook = narr("u_1", "鱼雷！六枚鱼雷正在逼近", role="hook")
    body = narr("u_2", "火控连连告警，六枚鱼雷正在逼近")
    outro = narr("u_3", "火控连连告警，六枚鱼雷正在逼近", role="outro")
    play = Unit(id="p_1", kind="quote", act=1, text="", anchor="", play=True)
    left, res = asyncio.run(R.sweep(Judge(), [hook, body, outro, play]))
    assert ids(left) == ["u_1", "u_2", "u_3", "p_1"] and not res["dropped"]


def test_a_short_quote_inside_a_long_line_is_not_a_repeat_by_wording():
    us = [narr("u_1", "他喊着快跑，艇员四散而去。"), quote("q_2", "快跑！")]
    left, res = asyncio.run(R.sweep(Judge(), us, ask=False))
    assert ids(left) == ["u_1", "q_2"] and not res["dropped"]
    left, res = asyncio.run(R.sweep(Judge(same={(us[0].text, "快跑！")}), us))      # the model may still say so
    assert ids(left) == ["q_2"] and res["dropped"][0]["by"] == "model"


def test_two_quotes_are_never_a_pair_and_far_apart_lines_are_not_compared():
    left, _ = asyncio.run(R.sweep(Judge(), [quote("q_1", "六枚鱼雷正在逼近"), quote("q_2", "六枚鱼雷正在逼近")]))
    assert ids(left) == ["q_1", "q_2"]
    filler = [narr(f"u_{k}", f"完全不相干的第{k}句话讲别的事情") for k in range(R.WINDOW + 1)]
    us = [narr("a", "火控连连告警，六枚鱼雷正在逼近"), *filler, narr("b", "火控连连告警，六枚鱼雷正在逼近")]
    left, _ = asyncio.run(R.sweep(Judge(), us))
    assert "b" in ids(left)


def test_only_the_most_alike_pairs_are_put_to_the_model():
    open_pairs = [{"a": narr(f"a{k}", "甲"), "b": narr(f"b{k}", "乙"), "sim": 0.15 + k / 1000, "shared": k % 10 == 0, "dist": 1,
                   "hard": False} for k in range(100)]
    asked = R.to_ask(open_pairs)
    assert len(asked) == R.MAX_ASKED
    assert {f["a"].id for f in asked if f["shared"]} == {f"a{k}" for k in range(0, 100, 10)}   # those with a common event first
    assert max(f["sim"] for f in asked) == open_pairs[-1]["sim"]      # the rest of the places go to the most alike


def test_judge_repeats_reads_the_verdicts_of_the_model():
    w = object.__new__(Writer)

    async def ask_json(system, user, **kw):
        assert "p1 | 前：解说：甲 | 后：原声：乙" in user
        return {"pairs": [{"id": "p1", "same": True}, {"id": "p2", "same": False}, {"id": "p3", "same": "true"}, {"nope": 1}]}
    w.ask_json = ask_json
    got = asyncio.run(w.judge_repeats([{"id": "p1", "first": "解说：甲", "second": "原声：乙"},
                                       {"id": "p2", "first": "x", "second": "y"}]))
    assert got == {"p1": True, "p2": False, "p3": True}
    assert asyncio.run(w.judge_repeats([])) == {}
