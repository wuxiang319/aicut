"""Unit tests for the viewer comprehension test (commentary/comprehension.py). The model is faked."""
import asyncio
import json

from aicut_agent.commentary import comprehension as C

SRT = """1
00:00:00,000 --> 00:00:02,000
五人自杀，而女主根本不存在

2
00:00:02,100 --> 00:00:04,000
警方翻遍废弃墓地
连户籍都没找到

3
00:00:04,100 --> 00:00:05,000
本片终，感谢观赏
"""

QS = [
    {"id": "Q01", "category": "identity", "question": "谁是谁", "answer": "甲是乙的前任", "weight": 3},
    {"id": "Q02", "category": "mechanism", "question": "规则", "answer": "去过树下的人被诅咒", "weight": 2},
    {"id": "Q03", "category": "outcome", "question": "结局", "answer": "甲自缢", "weight": 1},
]


class FakeWriter:
    """Answers from a script: the examinee gets Q01 right, Q02 unknown, Q03 wrong."""
    model = "fake"

    def __init__(self, graded=None):
        self.calls = []
        self.graded = graded

    async def ask_json(self, system, user, **kw):
        self.calls.append((system, user, kw))
        if "出题人" in system:
            return {"questions": [
                {"category": "identity", "question": "谁是谁", "answer": "甲是乙的前任", "weight": 3, "evidence": "E1"},
                {"category": "bogus", "question": "规则", "answer": "去过树下的人被诅咒", "weight": 9},
                {"question": "", "answer": "没有题干"},
                {"category": "outcome", "question": "结局", "answer": "甲自缢"},
            ]}
        if "阅卷人" in system:
            return self.graded or {"results": [
                {"id": "Q01", "score": 2, "misunderstood": False, "why": ""},
                {"id": "Q02", "score": 0, "misunderstood": False, "why": "未提及"},
                {"id": "Q03", "score": 0, "misunderstood": True, "why": "与参考矛盾"},
            ]}
        if "你现有的笔记" in user:
            return {"notes": "笔记：甲是乙的前任。不明白：丙是谁"}
        if "观众" in system and "answers" in user:
            return {"answers": [
                {"id": "Q01", "answer": "甲是乙的前任", "evidence": [1, "2", "x"], "confidence": "sure"},
                {"id": "Q02", "answer": "未提及", "evidence": [], "confidence": "unknown"},
                {"id": "Q03", "answer": "甲逃走了", "evidence": [3], "confidence": "guess"},
            ]}
        return {"points": [{"line": 2, "kind": "pronoun", "what": "他是谁"}, {"line": "bad"}, {"line": 99, "kind": "jump"}]}


def run(coro):
    return asyncio.run(coro)


def test_narration_from_srt_joins_cue_rows():
    assert C.narration_from_srt(SRT) == ["五人自杀，而女主根本不存在", "警方翻遍废弃墓地 连户籍都没找到",
                                         "本片终，感谢观赏"]


def test_events_from_ledger_text_skips_comments():
    text = "# 头\nE001 | 00:36 | 1 | 第一件事。\nE002 | 01:40 | 3 | 第二件事。\n乱七八糟\n"
    assert C.events_from_ledger_text(text) == ["第一件事。", "第二件事。"]


def test_make_questions_cleans_the_model_output():
    qs = run(C.make_questions(FakeWriter(), "资料", "事件", "人物", 20))
    assert [q["id"] for q in qs] == ["Q01", "Q02", "Q03"]          # the empty question is dropped, ids renumbered
    assert qs[1]["category"] == "sequence"                           # unknown category falls back
    assert qs[1]["weight"] == 3 and qs[2]["weight"] == 2             # clamped / defaulted


def test_questions_are_cached_by_material_not_by_cast(tmp_path):
    w = FakeWriter()
    path = tmp_path / "q.json"
    a = run(C.questions_for(w, "资料", "事件链甲", "人物甲", 20, path))
    n = len(w.calls)
    b = run(C.questions_for(w, "资料", "事件链乙（每次都重写）", "人物乙", 20, path))
    assert a == b and len(w.calls) == n                              # second call came from the cache
    run(C.questions_for(w, "另一部片的资料", "", "", 20, path))
    assert len(w.calls) > n                                          # other material: new questions


def test_questions_a_blind_guess_answers_are_dropped():
    # the blind examinee scores 2 on Q01 only: Q01 says nothing about the narration
    w = FakeWriter({"results": [{"id": "Q01", "score": 2}, {"id": "Q02", "score": 0}, {"id": "Q03", "score": 1}]})
    kept = run(C.drop_leaky(w, [dict(q) for q in QS], 4))
    assert [q["question"] for q in kept] == ["规则", "结局"]          # least guessable first, then renumbered
    assert [q["id"] for q in kept] == ["Q01", "Q02"] and kept[0]["blank"] == 0 and kept[1]["blank"] == 1


def test_leak_filter_keeps_something_when_everything_is_guessable():
    w = FakeWriter({"results": [{"id": q["id"], "score": 2} for q in QS]})
    kept = run(C.drop_leaky(w, [dict(q) for q in QS], 4))
    assert len(kept) == 2                                            # never an empty test


def test_listener_notes_replace_the_text_and_are_reported():
    w = FakeWriter()
    lines = [f"第{k}句" for k in range(100)]
    res = run(C.evaluate(w, lines, QS, listener=True))
    assert "不明白" in res["listener"]["notes"]
    assert res["listener"]["score"] == res["score"]                   # the fake grades everything the same way
    # three pieces of 45 lines were listened to
    assert sum(1 for _s, u, _k in w.calls if "你现有的笔记" in u) == 3
    off = run(C.evaluate(FakeWriter(), lines, QS))                    # off by default
    assert "listener" not in off
    assert "听一遍只记笔记得分" in C.summary_line(res)


def test_score_is_computed_from_point_hits_not_by_the_model():
    q = {"id": "Q01", "answer": "x", "points": ["甲", "乙", "丙"]}
    assert C.grade_of(q, {"hits": [True, True, True]})["score"] == 2
    assert C.grade_of(q, {"hits": [True, False, True]})["score"] == 1
    assert C.grade_of(q, {"hits": [False, False, False]})["score"] == 0
    assert C.grade_of(q, {"hits": [True, True]})["score"] == 1                 # a missing point is a miss
    assert C.grade_of(q, {"hits": [True, True, True], "unsupported": True})["score"] == 1   # inference is capped
    assert C.grade_of(q, {"hits": ["yes", True, True]})["score"] == 1          # only a real true counts
    assert C.grade_of({"id": "Q02", "answer": "x"}, {"score": 2})["score"] == 2  # old grader shape, no points


def test_unsupported_answers_are_listed():
    runs = [{"Q01": {"score": 1, "unsupported": True}}]
    res = C.aggregate(QS[:1], runs, [{}])
    assert res["unsupported"] == ["Q01"]


def test_probes_are_added_with_their_own_ids(tmp_path):
    qs = run(C.questions_for(FakeWriter(), "资料", "", "", 20, None,
                             [{"question": "诅咒规则是什么", "answer": "去过树下的人"}, {"question": "只有题"}]))
    probes = [q for q in qs if q["category"] == "probe"]
    assert [p["id"] for p in probes] == ["P01"] and probes[0]["weight"] == 3


def test_answers_keep_only_integer_evidence():
    got = run(C.answer_questions(FakeWriter(), ["a", "b", "c"], QS))
    assert got["Q01"]["evidence"] == [1, 2]
    assert got["Q02"]["answer"] == "未提及"


def test_blank_control_asks_for_a_guess():
    w = FakeWriter()
    run(C.answer_questions(w, [], QS, guess=True))
    assert "猜也要答" in w.calls[0][1] and "没有解说文字" in w.calls[0][1]


def test_run_score_is_weighted():
    graded = {"Q01": {"score": 2}, "Q02": {"score": 0}, "Q03": {"score": 1}}
    # points: 3*2/2 + 0 + 1*1/2 = 3.5 of 6
    assert abs(C.run_score(QS, graded) - 3.5 / 6) < 1e-9
    assert C.run_score([], {}) == 0.0
    assert C.run_score(QS, {}) == 0.0                                 # no grade = no points


def test_evaluate_reports_failures_misunderstandings_and_confusion():
    lines = C.narration_from_srt(SRT)
    res = run(C.evaluate(FakeWriter(), lines, QS))
    assert res["questions"] == 3 and res["understood"] == 1 and res["not_understood"] == 2
    assert res["misunderstood"] == ["Q03"]
    assert res["failed"][0]["id"] == "Q02"                           # heavier question first
    assert res["failed"][1]["answer"] == "甲逃走了" and res["failed"][1]["evidence_lines"] == [3]
    assert res["by_category"]["identity"]["score"] == 1.0
    assert res["by_category"]["mechanism"]["score"] == 0.0
    assert res["confusion"] == [{"line": 2, "text": "警方翻遍废弃墓地 连户籍都没找到", "kind": "pronoun", "what": "他是谁"},
                                {"line": 99, "text": "", "kind": "jump", "what": ""}]
    json.dumps(res, ensure_ascii=False)                              # goes into report.json
    assert "3 题" in C.summary_line(res) and "答错 1 题" in C.summary_line(res)


def test_repeated_runs_average_and_report_the_range():
    runs = [{"Q01": {"score": 2}}, {"Q01": {"score": 0}}]            # same question graded 2 then 0
    res = C.aggregate(QS[:1], runs, [{}, {}])
    assert res["score"] == 0.5 and res["score_range"] == [0.0, 1.0]
    assert res["partial"] == 1                                       # mean 1.0 is partial, not understood


def test_a_failing_check_does_not_raise(tmp_path):
    class Broken(FakeWriter):
        async def ask_json(self, *a, **k):
            raise RuntimeError("接口断了")

    res = run(C.check_pipeline_run(Broken(), ["一句"], "资料", "", "", tmp_path))
    assert "接口断了" in res["error"]


def test_controls_blank_and_ceiling():
    res = run(C.evaluate_controls(FakeWriter(), QS, ["事件一", "事件二"]))
    assert set(res) == {"blank", "ceiling"} and 0.0 <= res["blank"] <= 1.0
