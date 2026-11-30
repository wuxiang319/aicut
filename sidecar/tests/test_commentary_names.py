"""Names instead of appearance labels (names.py) and the guards that keep them: the cases come from a real 12-episode run
(《我的有罪之人》) where the read-through replaced names with the labels of the picture descriptions."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from aicut_agent.commentary import names, proofread
from aicut_agent.commentary.scenes import scene_text

CAST = ["姜在熙", "尹伊俊", "郑多运", "李慧贞", "罗万硕", "尹娜贞"]


# --- drops_name ---------------------------------------------------------------------------------------------------------
def test_real_rewrites_that_swapped_a_name_for_a_label_are_caught():
    cases = [
        ("姜在熙染血倒在急救现场里", "救护车旁短发伤者坐在车里被问起同乘者的情况"),
        ("郑多运辩称无法接电话的情形有很多种", "米色外套的女子开口解释，接不到电话理由很多"),
        ("李慧贞接电话得知云端行车记录器视频已找回", "黑衣男子接电话得知云端备份视频已经找回"),
        ("姜在熙苦苦哀求不愿放手却还是被推开了。", "草地上女子连声劝阻直呼尹熙宰的名字"),
        ("外舅舅打电话让罗万硕先搅乱局面善后再说", "蓝西装中年男子在走廊笑着说先把局面砸碎再说"),
    ]
    for old, new in cases:
        assert names.drops_name(old, new, CAST), (old, new)


def test_a_rewrite_that_names_someone_else_or_keeps_the_name_is_allowed():
    assert not names.drops_name("姜在熙接起电话", "李慧贞接起电话", CAST)          # the line had the wrong person
    assert not names.drops_name("姜在熙接起电话", "姜在熙接起电话，脸色一变", CAST)
    assert not names.drops_name("姜在熙接起电话", "她接起电话，脸色一变", CAST)    # a pronoun is not a label
    assert not names.drops_name("黑衣男子推开门", "保镖推开门", CAST)             # no name to lose


def test_label_count_matters_not_just_presence():
    assert not names.drops_name("姜在熙和黑衣男子对峙", "姜在熙和黑衣男子对峙升级", CAST)
    assert names.drops_name("姜在熙和黑衣男子对峙", "短发女子和黑衣男子对峙", CAST)


def test_label_names_are_not_people():
    for n in ("刺青男子", "黑衣人", "戴帽男子", "长发女子", "神秘人"):
        assert names.is_label_name(n), n
    for n in ("姜在熙", "姜母", "高中士", "外舅舅", "金鹤柱"):
        assert not names.is_label_name(n), n


def test_cast_names_from_lists_and_texts():
    reg = "姜在熙（강재희）第七特殊任务团下士；郑多运（정다운）泰刚项目小组秘书，戴眼镜西装男；刺青男子（）前清扫王"
    got = names.cast_names(reg)
    assert got[:2] == ["姜在熙", "郑多运"] and "刺青男子" not in got
    # a piece of a note between two "；" is not a name
    assert "戴眼镜西装男" not in names.cast_names("郑多运：秘书；戴眼镜西装男；跟尹伊俊合作")
    lst = names.cast_names([{"name": "姜在熙"}, {"name": "黑衣人"}, {"name": "尹伊俊"}], "姜在熙：女主")
    assert lst == ["姜在熙", "尹伊俊"]


# --- face codes ---------------------------------------------------------------------------------------------------------
def test_marks_resolve_to_names_roles_or_labels():
    t = "〔F03:短发女子〕推开门，〔F07:黑衣男子〕举刀扑来，〔F09:西装男子〕愣住"
    got = names.resolve_marks(t, {"F03": "姜在熙", "F07": "打手"})
    assert got == "姜在熙推开门，打手举刀扑来，西装男子愣住"
    assert names.strip_marks(t) == "短发女子推开门，黑衣男子举刀扑来，西装男子愣住"
    assert names.marked_codes(t) == ["F03", "F07", "F09"]


def test_a_code_cut_by_a_length_limit_is_removed():
    assert names.strip_marks("姜在熙追出门，〔F07:黑衣") == "姜在熙追出门，"
    assert names.resolve_marks("姜在熙追出门，〔F0", {}) == "姜在熙追出门，"


@dataclass
class Sc:
    id: str
    start: float
    end: float
    segs: list[int] = field(default_factory=list)


def test_scene_text_shows_the_label_not_the_code():
    vis = {"S001": [{"id": "V001", "start": 5.0, "end": 12.0, "text": "〔F07:黑衣男子〕推开仓库门", "important": True}]}
    out = scene_text([Sc("S001", 0, 20)], [], visuals=vis)
    assert "黑衣男子推开仓库门" in out and "F07" not in out


# --- relabel (C) --------------------------------------------------------------------------------------------------------
class FakeWriter:
    def __init__(self, items):
        self.items = items
        self.prompts: list[str] = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"items": self.items}


def _vis():
    return [
        {"id": "V001", "start": 60.0, "end": 70.0, "text": "短发女子冲进仓库，捡起地上的手机", "important": True},
        {"id": "V002", "start": 80.0, "end": 90.0, "text": "黑衣男子举刀扑向短发女子", "important": True},
        {"id": "V003", "start": 95.0, "end": 99.0, "text": "姜在熙倒在地上喘气", "important": True},
        {"id": "V004", "start": 120.0, "end": 130.0, "text": "长发女子开车离开", "important": False},
    ]


def test_relabel_puts_names_and_identities_in_and_refuses_changed_facts():
    vis = _vis()
    w = FakeWriter([
        {"id": "V001", "text": "姜在熙冲进仓库，捡起地上的手机"},            # a name for a label: taken
        {"id": "V002", "text": "打手举刀扑向姜在熙"},                        # identity + name: taken
        {"id": "V004", "text": "尹伊俊站在窗前"},                            # the action changed: refused
        {"id": "V003", "text": "不该出现的编号"},                            # had no label, was not asked
    ])
    segs = [{"start": 55.0, "end": 58.0, "text": "재희야, 거기 있어?"}]
    st = asyncio.run(names.relabel(w, vis, "姜在熙（강재희）：女主；辨认：短发", CAST, segs))
    assert vis[0]["text"] == "姜在熙冲进仓库，捡起地上的手机"
    assert vis[1]["text"] == "打手举刀扑向姜在熙"
    assert vis[3]["text"] == "长发女子开车离开"
    assert vis[2]["text"] == "姜在熙倒在地上喘气"
    assert st["checked"] == 3 and st["changed"] == 2 and st["refused"] == 1
    assert "V003 |" not in w.prompts[0]          # only the descriptions with a label are sent
    assert "재희야" in w.prompts[0]              # with the dialogue around them
    assert vis[0]["text_before_names"] == "短发女子冲进仓库，捡起地上的手机"


def test_relabel_without_a_cast_does_nothing():
    vis = _vis()
    w = FakeWriter([{"id": "V001", "text": "姜在熙冲进仓库，捡起地上的手机"}])
    st = asyncio.run(names.relabel(w, vis, "", CAST, []))
    assert st["changed"] == 0 and not w.prompts


# --- proofread: recap lines and the name guard (A, B) -------------------------------------------------------------------
@dataclass
class U:
    id: str
    text: str
    kind: str = "narr"
    role: str = ""
    match_start: float = 0.0
    source: str = ""
    review: dict[str, Any] = field(default_factory=dict)


class ProofWriter:
    def __init__(self, issues):
        self.issues = issues
        self.prompts: list[str] = []

    async def ask_json(self, system, user, **kw):
        self.prompts.append(user)
        return {"issues": self.issues}


def test_proofread_leaves_the_recap_of_the_previous_episode_alone():
    us = [U("r_001", "姜在熙染血倒在急救现场里", role="recap", match_start=3461.0, source=r"D:\剧\10.mp4")]
    us += [U(f"u_{i:03d}", f"姜在熙和尹伊俊第{i}次交锋后各自离开", match_start=100.0 + i) for i in range(10)]
    w = ProofWriter([{"id": "r_001", "kind": "无依据", "problem": "素材里坐在病床上",
                      "evidence": "57:40 [画面 V195] 闪回", "text": "姜在熙坐在病床上听医生交代病情"}])
    stats = asyncio.run(proofread.run(w, us, [Sc("S001", 0, 400)], [], {}, "故事线", "人物表", names=CAST))
    assert us[0].text == "姜在熙染血倒在急救现场里"
    assert "r_001" not in w.prompts[0]
    assert stats["skipped_recap"] == 1 and stats["fixed"] == 0


def test_proofread_refuses_a_name_swapped_for_a_label():
    us = [U(f"u_{i:03d}", f"李慧贞第{i}次接电话得知云端视频已找回", match_start=100.0 + i) for i in range(10)]
    w = ProofWriter([{"id": "u_002", "kind": "人物", "problem": "画面里是男子", "evidence": "12:03 [画面 V040] 黑衣男子接电话",
                      "text": "黑衣男子接电话得知云端备份视频已经找回"}])
    stats = asyncio.run(proofread.run(w, us, [Sc("S001", 0, 400)], [], {}, "故事线", "李慧贞（이혜정）：秘书", names=CAST))
    assert us[2].text.startswith("李慧贞") and stats["fixed"] == 0 and stats["rejected"] == 1
    assert "外貌称呼" in w.prompts[0]


def test_accept_guard():
    assert proofread.accept("姜在熙染血倒在急救现场里", "短发伤者坐在车里被问起同乘者", "57:40", CAST) == ""
    assert proofread.accept("姜在熙染血倒在急救现场里", "姜在熙坐在车里被问起同乘者", "57:40", CAST) != ""
    assert proofread.accept("姜在熙染血倒在急救现场里", "短发伤者坐在车里被问起同乘者", "57:40") != ""   # no names given
