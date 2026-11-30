"""A sample film with every shot type (used by the tests, the style previews and scripts/anim_preview.py)."""

from __future__ import annotations

from typing import Any

SAMPLE: list[tuple[str, dict[str, Any]]] = [
    ("hook", {"kicker": "AI 科普 · 第 1 期", "title": "大模型是怎么思考的", "subtitle": "三分钟看懂它背后的原理", "highlight": "思考"}),
    ("question", {"question": "它真的理解你说的话吗？", "answer": "它在预测下一个词"}),
    ("kinetic", {"lines": ["读过万亿文字", "学会语言规律", "再一字一字生成"], "highlight": 2}),
    ("stat", {"value": 1.8, "prefix": "", "suffix": "万亿", "label": "参数规模", "note": "相当于每个人脑中突触数量的百分之一", "ratio": 0.72}),
    ("flow", {"title": "一次回答的四个步骤", "steps": [{"label": "分词", "desc": "把句子切成词元"}, {"label": "编码", "desc": "变成向量"},
                                                {"label": "注意力", "desc": "找到关键信息"}, {"label": "生成", "desc": "逐字输出"}]}),
    ("hub", {"center": "注意力", "items": ["上下文", "关键词", "语义", "位置", "长距离依赖"]}),
    ("bars", {"title": "不同模型的训练数据量", "unit": "TB", "items": [{"label": "GPT-2", "value": 40}, {"label": "GPT-3", "value": 570},
                                                         {"label": "开源 A", "value": 320}, {"label": "新一代", "value": 1200}], "highlight": 3}),
    ("metrics", {"title": "推理成本一年的变化", "items": [{"value": 90, "suffix": "%", "label": "价格下降"}, {"value": 12, "suffix": "倍", "label": "速度提升"},
                                                {"value": 3.5, "suffix": "秒", "label": "平均响应"}]}),
    ("compare", {"title": "常见误区", "left": {"tag": "误区", "points": ["它会上网搜答案", "它有自己的记忆"]},
                 "right": {"tag": "真相", "points": ["答案来自训练所学", "每次对话独立计算"]}, "verdict": "理解原理，才能用好它"}),
    ("cards", {"title": "用好大模型的三个技巧", "items": [{"icon": "target", "title": "说清目标", "desc": "告诉它要什么结果"},
                                                  {"icon": "book", "title": "给足背景", "desc": "提供资料和例子"},
                                                  {"icon": "check", "title": "让它检查", "desc": "要求复核自己的答案"}]}),
    ("timeline", {"title": "大模型发展简史", "events": [{"time": "2017", "label": "Transformer 提出"}, {"time": "2018", "label": "BERT 与 GPT"},
                                                  {"time": "2020", "label": "GPT-3 千亿参数"}, {"time": "2022", "label": "ChatGPT 爆火"},
                                                  {"time": "2025", "label": "多模态与智能体"}]}),
    ("quote", {"text": "智能不是记住答案，而是学会如何找到答案", "source": "人工智能研究者", "highlight": "学会如何找到答案"}),
    ("product", {"name": "AICut 智能剪辑", "tagline": "一句话生成整部动画视频", "ui": "dashboard", "callouts": ["AI 写分镜", "自动配音", "卡点转场", "一键导出"]}),
    ("cta", {"brand": "AICut", "slogan": "让每个想法都能动起来", "action": "立即体验", "url": "aicut.local"}),
]


def sample_shots(types: list[str] | None = None) -> list[dict[str, Any]]:
    out = []
    for i, (typ, content) in enumerate(s for s in SAMPLE if not types or s[0] in types):
        out.append({"id": f"s{i + 1:02d}", "idx": i, "type": typ, "content": content, "narration": "",
                    "voice": [{"dur": 2.6}, {"dur": 1.8}], "hero": typ in ("stat", "hook")})
    return out
