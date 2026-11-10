import asyncio

from aicut_agent.commentary import review_guard
from aicut_agent.commentary.visuals import plain, strip_tags
from aicut_agent.commentary.writer import Writer
from aicut_agent.config import Config


def test_subject_rewrite_may_drop_the_word_that_named_the_wrong_subject():
    old = "米格尔俯身细查，死者的全身骨骼均被寸寸折断。"
    new = "米格尔俯身细查，鳄鱼的全身骨骼均被寸寸折断。"
    assert not review_guard.rewrite_ok(old, new)                   # strict: the action word "死" is gone
    assert review_guard.rewrite_ok(old, new, strict=False)         # subject: it is exactly that word that has to change


def test_subject_rewrite_still_may_not_lose_the_sentence():
    old = "米格尔上前细查，发现死者的全身骨骼均被寸寸折断。"
    assert not review_guard.rewrite_ok(old, "那是鳄鱼。", strict=False)


def test_strip_tags_leaves_the_sentence_alone():
    # applied to every line of the narration: only the tags of the event chain go
    assert strip_tags("【结局】艾莉在泥潭里没了踪影。") == "艾莉在泥潭里没了踪影。"
    assert strip_tags("真相：这一切不过是贪婪矿工设下的圈套") == "这一切不过是贪婪矿工设下的圈套"
    assert strip_tags("见到布伦南，莉娜转身就跑。") == "见到布伦南，莉娜转身就跑。"
    assert strip_tags("能看到的只有黑暗，她摸索着前行。") == "能看到的只有黑暗，她摸索着前行。"
    assert strip_tags("结局很残酷，没人活下来。") == "结局很残酷，没人活下来。"
    # the description clean-up still drops the picture talk
    assert plain("只见一道黑影扑向船头。") == "一道黑影扑向船头。"


def test_align_subject_returns_only_the_lines_to_change():
    w = Writer(Config())

    async def fake(system, user, **kw):
        assert "死鳄鱼" in user and "u_092 |" in user
        return {"rewrites": [{"id": "u_092", "text": "拖出水面的竟是一具残破不堪的鳄鱼尸体。"}]}
    w.ask_json = fake
    got = asyncio.run(w.align_subject(
        [{"before": "发现死者的全身骨骼折断", "after": "发现这只死鳄鱼的骨骼折断", "seen": "甲板上一条死鳄鱼"}],
        [{"id": "u_092", "text": "拖出水面的竟是一具残破不堪的死者遗体。"}, {"id": "u_094", "text": "内脏全被挤压震碎。"}]))
    assert got == {"u_092": "拖出水面的竟是一具残破不堪的鳄鱼尸体。"}
    assert asyncio.run(w.align_subject([], [{"id": "u_1", "text": "x"}])) == {}
