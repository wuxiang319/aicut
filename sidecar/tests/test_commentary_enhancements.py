"""Unit tests for the commentary flow enhancements (plot gap critic, visual recall, and polish flow)."""

import pytest
from unittest.mock import AsyncMock

from aicut_agent.commentary.visuals import sample_recall_shots, find_action_bursts, plain
from aicut_agent.commentary.writer import Writer, MUTATION_RE
from aicut_agent.config import Config


def test_sample_recall_shots_with_cuts():
    # Cuts between 10.0 and 30.0 s
    cuts = [5.0, 12.0, 15.0, 24.0, 35.0]
    shots = sample_recall_shots(cuts, 10.0, 30.0, max_shots=4)
    assert len(shots) <= 4
    # Expected pieces: (10.0, 12.0)->2s, (12.0, 15.0)->3s, (15.0, 24.0)->9s, (24.0, 30.0)->6s
    # Short shots (2s, 3s) have highest priority
    starts = [s[0] for s in shots]
    assert 10.0 in starts or 12.0 in starts


def test_sample_recall_shots_without_cuts():
    # No cuts: should sample evenly
    shots = sample_recall_shots([], 10.0, 22.0, max_shots=3)
    assert 1 <= len(shots) <= 3
    assert shots[0][0] >= 10.0
    assert shots[-1][1] <= 22.0


@pytest.mark.anyio
async def test_critic_plot_gaps_parsing():
    cfg = Config()
    writer = Writer(cfg)
    mock_resp = {
        "gaps": [
            {
                "after_id": "u_003",
                "reason": "缺少钥匙来源的交代",
                "time_start": 45.0,
                "time_end": 75.0,
                "clue": "寻找抽屉特写或捡起钥匙动作"
            },
            {
                "after_id": "invalid_time",
                "reason": "时间倒退错误测试",
                "time_start": 80.0,
                "time_end": 60.0,
                "clue": "无效"
            }
        ]
    }
    writer.ask_json = AsyncMock(return_value=mock_resp)

    lines = [
        {"id": "u_001", "sec": 10.0, "scene": "S1", "text": "林夏走进房间发现门锁坏了。"},
        {"id": "u_002", "sec": 25.0, "scene": "S1", "text": "屋内一片狼藉。"},
        {"id": "u_003", "sec": 45.0, "scene": "S1", "text": "他在桌前停下脚步。"},
        {"id": "u_004", "sec": 80.0, "scene": "S1", "text": "他用钥匙打开了保险柜。"}
    ]
    gaps = await writer.critic_plot_gaps(lines, "林夏")
    assert len(gaps) == 1
    assert gaps[0]["after_id"] == "u_003"
    assert gaps[0]["time_start"] == 45.0
    assert gaps[0]["time_end"] == 75.0
    assert "钥匙" in gaps[0]["clue"]


@pytest.mark.anyio
async def test_recall_visual_clue_found():
    cfg = Config()
    writer = Writer(cfg)
    mock_resp = {
        "found": True,
        "shot_index": 2,
        "seen": "他在抽屉内衬里找到了一把铜钥匙",
        "narration": "他在抽屉内衬里，翻出了一把生锈的铜钥匙"
    }
    writer.ask_json = AsyncMock(return_value=mock_resp)

    gap = {"after_id": "u_003", "reason": "缺少钥匙交代", "time_start": 45.0, "time_end": 75.0, "clue": "找钥匙"}
    cands = [
        {"index": 1, "time": 50.0, "image": "data:image/jpeg;base64,aaa"},
        {"index": 2, "time": 62.0, "image": "data:image/jpeg;base64,bbb"}
    ]
    res = await writer.recall_visual_clue(gap, cands, "林夏")
    assert res["found"] is True
    assert res["shot_index"] == 2
    assert "铜钥匙" in res["narration"]


@pytest.mark.anyio
async def test_polish_narration_flow():
    cfg = Config()
    writer = Writer(cfg)
    mock_resp = {
        "rewrites": [
            {"id": "u_002", "text": "顺手摸出暗格里的密信，脸色一沉"},
            {"id": "u_003", "text": "她快步走出房间，将房门反锁"}
        ]
    }
    writer.ask_json = AsyncMock(return_value=mock_resp)

    items = [
        {"id": "u_001", "text": "林夏推开仓库沉重的大门。"},
        {"id": "u_002", "text": "林夏又在暗格里发现了密信。"},
        {"id": "u_003", "text": "林夏快步走出房间把门反锁。"}
    ]
    res = await writer.polish_narration_flow(items, "林夏")
    assert len(res) == 2
    assert res["u_002"] == "顺手摸出暗格里的密信，脸色一沉"
    assert res["u_003"] == "她快步走出房间，将房门反锁"


def test_find_action_bursts():
    # Dense short shots mimicking a crash / fight scene
    cuts = [100.0, 102.2, 104.1, 105.8, 107.5, 120.0]
    segments = [{"start": 95.0, "end": 99.5, "text": "hello"}, {"start": 108.0, "end": 112.0, "text": "bye"}]
    bursts = find_action_bursts(cuts, segments, 90.0, 130.0)
    assert len(bursts) >= 1
    # Should catch the burst cluster around 100~108
    assert bursts[0][0] <= 100.0
    assert bursts[0][1] >= 107.5


@pytest.mark.anyio
async def test_verify_state_mutations():
    cfg = Config()
    writer = Writer(cfg)
    mock_resp = {
        "match": False,
        "actual": "黑色轿车突然疾驰而来撞飞探员",
        "rewrite": "疾驰而来的汽车猛然撞飞探员，达奇趁乱押着她撤离"
    }
    writer.ask_json = AsyncMock(return_value=mock_resp)

    lines = [
        {"id": "u_106", "text": "追截的探员刹那间中弹倒地，达奇押着惊魂未定的她撤离。", "claimed_action": "中弹"}
    ]
    cands_by_line = {
        "u_106": [{"index": 1, "time": 2115.0, "image": "data:image/jpeg;base64,car"}]
    }
    res = await writer.verify_state_mutations(lines, cands_by_line, "达奇；卢西亚娜")
    assert "u_106" in res
    assert res["u_106"]["actual"] == "黑色轿车突然疾驰而来撞飞探员"
    assert "撞飞" in res["u_106"]["rewrite"]


def test_plain_strips_bracket_and_summary_tags():
    assert plain("【结局】医疗船夜航中遭浮木排猛烈冲撞倾覆，整艘船被激流吞没。") == \
           "医疗船夜航中遭浮木排猛烈冲撞倾覆，整艘船被激流吞没。"
    assert plain("【真相】博伊乌纳是雨林的守护神，只诛杀贪婪的侵略者。") == \
           "博伊乌纳是雨林的守护神，只诛杀贪婪的侵略者。"
    assert plain("【身份】莉娜手臂上的雅瓜里族刺青仅有单边") == \
           "莉娜手臂上的雅瓜里族刺青仅有单边"
    assert plain("【动机】机修工莉娜之所以跟随医疗船深入偏远河流") == \
           "机修工莉娜之所以跟随医疗船深入偏远河流"
    assert plain("[结局] 众人终于在绝境中成功获救离开雨林") == \
           "众人终于在绝境中成功获救离开雨林"
    assert plain("真相：这一切其实不过是贪婪矿工设下的圈套") == \
           "这一切其实不过是贪婪矿工设下的圈套"
    assert plain("此时画面中出现了【真相】大批武装人员赶到现场") == \
           "大批武装人员赶到现场"
