from aicut_agent.animvideo import aishot, compose, plan, samples, shots, styles


def _timed(**kw):
    s = samples.sample_shots()
    args = dict(beats=[], strength=[], beat_sync=False, energy="normal", pace="normal", transition="auto",
                style="tech", film=False)
    args.update(kw)
    total = compose.plan_timing(s, **args)
    return s, total


def test_timing_is_contiguous_and_cues_fit():
    s, total = _timed()
    for a, b in zip(s, s[1:]):
        assert abs(a["start"] + a["T"] - b["start"]) < 1e-3
    assert abs(s[-1]["start"] + s[-1]["T"] - total) < 0.05
    for x in s:
        assert x["cues"] == sorted(x["cues"])
        assert all(0 <= c <= x["T"] - 0.7 for c in x["cues"])
        assert len(x["cues"]) == shots.cue_count(x["type"], x["content"])
        assert abs(x["start"] * compose.FPS - round(x["start"] * compose.FPS)) < 0.01


def test_cuts_snap_to_beats_after_the_voice():
    beats = [i * 0.5 for i in range(400)]
    s, _ = _timed(beats=beats, strength=[1.0] * 400, beat_sync=True)
    for x, nxt in zip(s, s[1:]):
        assert min(abs(nxt["start"] - b) for b in beats) < 0.04
        voice_end = x["voice_at"][-1] + x["voice"][-1]["dur"]
        assert nxt["start"] >= voice_end


def test_transitions_split_or_overlap():
    s, _ = _timed()
    assert s[0]["tin"]["kind"] == "open" and s[-1]["tout"] is None
    assert all(x["tin"]["kind"] not in compose.OVERLAP_TO_THROUGH for x in s)  # per-shot renders: no overlaps
    f, _ = _timed(film=True)
    assert any(x["tin"]["kind"] in compose.OVERLAP_TO_THROUGH for x in f)
    for x in f:
        assert x["clip"][0] <= x["start"] and x["clip"][1] >= x["T"]


def test_slams_are_limited():
    for energy, n in compose.SLAMS.items():
        s, _ = _timed(energy=energy)
        assert sum(1 for x in s if x["slam"]) <= n


def test_sfx_events_inside_the_film():
    s, total = _timed()
    ev = compose.sfx_events(s, "normal", total)
    assert ev and all(0 <= e["at"] < total for e in ev)
    assert all((compose.SFX_DIR / f"{e['name']}.mp3").exists() for e in ev)


def test_build_html_contract():
    s, total = _timed(film=True)
    html = compose.build_html(s, style=styles.get("neon"), W=1080, H=1920, mode="film", film_total=total, energy="normal",
                              fx={}, subs=True, orientation="portrait", hud_left="T", cuts=[x["start"] for x in s])
    assert 'data-composition-id="main"' in html and f'data-duration="{total:.4f}"' in html
    assert html.count('class="clip shot"') == len(s)
    assert "AE.run();" in html and "@font-face" in html
    one = compose.build_html([s[3]], style=styles.get("tech"), W=1920, H=1080, mode="shot", film_total=total,
                             energy="normal", fx={}, subs=False, orientation="landscape", hud_left="", cuts=[])
    assert 'data-start="0.0000"' in one


def test_normalize_and_fallback():
    assert shots.normalize("stat", {"value": "1,200", "suffix": "亿"})["value"] == 1200
    assert shots.normalize("flow", {"steps": ["a"]}) is None
    typ, c = shots.fallback("大模型读过万亿文字，学会了语言的规律，然后一个字一个字地生成答案。")
    assert typ == "kinetic" and 2 <= len(c["lines"]) <= 4


def test_plan_normalize_and_text_round_trip():
    data = {"title": "飞机为什么能飞", "mood": "科技", "shots": [
        {"type": "hook", "content": {"title": "飞机为什么能飞"}, "narration": "你想过吗？", "hero": True},
        {"type": "nonsense", "content": {}, "narration": "空气托住了机翼，压差产生升力。"},
        {"type": "stat", "content": {"value": "x"}, "narration": "很重。"}]}
    p = plan.normalize(data, kind="promo", sentences=[], narration=True, product={"name": "AICut"})
    assert [x["type"] for x in p["shots"]][-1] == "cta"
    assert p["shots"][1]["type"] in ("kinetic", "hook")
    back = plan.from_text(plan.to_text(p), p)
    assert [x["type"] for x in back["shots"]] == [x["type"] for x in p["shots"]]
    assert back["shots"][0]["hero"] and back["shots"][0]["narration"] == "你想过吗？"


def test_verbatim_sentences_are_kept_in_order():
    sents = plan.split_script("第一句。第二句！第三句？第四句。")
    data = {"shots": [{"type": "hook", "content": {"title": "标题"}, "sentences": [1, 2]},
                      {"type": "hook", "content": {"title": "标题二"}, "sentences": [4]}]}
    p = plan.normalize(data, kind="explainer", sentences=sents, narration=True, product={})
    assert "".join(x["narration"] for x in p["shots"]) == "".join(sents)


def test_ai_fragment_rules():
    css, js = aishot.extract('<style>#S .a{color:red}</style><script>AE.custom("S", function (S) { S.tl.to({}, {}, 0); });</script>')
    assert aishot.static_problems(css, js) == []
    c2, j2 = aishot.scope(css, js, "s03")
    assert "#s03 .a" in c2 and 'AE.custom("s03"' in j2
    bad = aishot.static_problems(".a{}", "AE.custom('S', function(S){ setTimeout(()=>{}, 1); Math.random(); })")
    assert len(bad) >= 3


def test_loudness_failure_is_not_zero_lufs(monkeypatch):
    """An ffmpeg that does not know framelog=quiet prints a summary of zeros and exits 1: that is None, not 0 LUFS."""
    import asyncio
    from pathlib import Path

    from aicut_agent.commentary import media

    calls = []

    async def fake_run(exe, args, env):
        calls.append(args[args.index("-af") + 1])
        if "framelog=quiet" in args[args.index("-af") + 1]:
            return 1, "", "Error\n[Parsed_ebur128_0] Summary:\n  Integrated loudness:\n    I:           0.0 LUFS\n"
        return 0, "", "t: 1 M: -20 I: -30.1 LUFS\n[Parsed_ebur128_0] Summary:\n  Integrated loudness:\n    I:         -26.4 LUFS\n"

    monkeypatch.setattr(media, "_run", fake_run)
    monkeypatch.setattr(media, "find_ffmpeg", lambda cfg: ("ffmpeg", {}))
    assert asyncio.run(media.loudness(None, Path("x.wav"))) == -26.4   # the plain filter answers
    assert calls == ["ebur128=framelog=quiet", "ebur128"]

    async def always_fail(exe, args, env):
        return 1, "", "Summary:\n    I:           0.0 LUFS\n"

    monkeypatch.setattr(media, "_run", always_fail)
    assert asyncio.run(media.loudness(None, Path("x.wav"))) is None


def test_anim_thinking_defaults_to_high():
    from aicut_agent.commentary import tuning

    class Cfg:
        def __init__(self, v):
            self.v = v

        def get(self, section, key):
            assert (section, key) == ("anim", "think")
            return self.v

    assert tuning.think_force(Cfg(None), "anim") == "high"
    assert tuning.think_force(Cfg("low"), "anim") == "low"
    assert tuning.think_force(Cfg("default"), "anim") is None   # follows AI 设置 > 大模型


def test_anim_setting_is_in_the_schema():
    from aicut_agent.config import SCHEMA

    sec = next(s for s in SCHEMA if s.id == "anim")
    think = next(f for f in sec.fields if f.key == "think")
    assert think.default == "high" and "high" in dict(think.choices)


def test_attachments_folder_and_files(tmp_path):
    import asyncio

    from aicut_agent.animvideo import pipeline as pl

    (tmp_path / "sub").mkdir()
    (tmp_path / "a.md").write_text("天空是蓝色的，因为瑞利散射。", encoding="utf-8")
    (tmp_path / "sub" / "b.txt").write_text("日落时光程更长，蓝光被散射掉。", encoding="utf-8")
    (tmp_path / "x.bin").write_bytes(b"\x00\x01")
    extra = tmp_path / "c.md"
    extra.write_text("补充：波长越短散射越强。", encoding="utf-8")

    class Ctx:
        def progress(self, *a):
            pass

    notes: list[str] = []
    # a folder, plus one more file given on its own (the plain reader is used when ppt-master is not installed)
    text = asyncio.run(pl._material(Ctx(), None, [str(tmp_path / "sub"), str(extra)], tmp_path, notes))
    assert "日落时光程更长" in text and "波长越短" in text
    whole = asyncio.run(pl._material(Ctx(), None, [str(tmp_path)], tmp_path, notes))
    assert all(s in whole for s in ("瑞利散射", "日落时光程更长", "波长越短"))
    assert any("读取" in n and "跳过" in n for n in notes)   # x.bin is not a supported type


def test_split_source_follows_headings_and_weights_short_lines():
    from aicut_agent.animvideo import longplan

    outline = "\n".join(f"# 第{c}章 主题{c}\n" + "\n".join(f"- 要点{c}.{k}" for k in range(1, 41)) for c in range(1, 4))
    parts = longplan.split_source(outline)
    assert len(parts) >= 3                                   # 40 short bullets weigh MIN_LINE each: a chapter is not one part
    assert all(len(p) < 2500 for p in parts)
    assert "".join(parts).replace("\n", "").count("要点") == 120   # nothing lost, nothing repeated
    assert longplan.chunk_title(parts[0], 0) == "第1章 主题1"
    prose = "。".join(f"这是第{i}句话，讲一个很长的道理" for i in range(400)) + "。"
    pieces = longplan.split_source(prose)
    assert len(pieces) > 3 and all(p.endswith("。") for p in pieces)   # cut at sentence ends


def test_long_plan_joins_parts_in_order(monkeypatch):
    import asyncio

    from aicut_agent.animvideo import longplan, styles
    from aicut_agent.commentary import writer as writer_mod

    seen = []

    class FakeWriter:
        def __init__(self, cfg):
            self.calls = 0

        async def ask_json(self, system, user, **kw):
            self.calls += 1
            if "起标题" in user:
                return {"title": "长片标题", "subtitle": "副标题", "mood": "科技"}
            i = int(user.split("现在写第 ")[1].split(" ")[0])
            seen.append(i)
            if i == 2:
                raise RuntimeError("model down")
            first = {"type": "hook", "content": {"title": f"章{i}"}} if i > 1 else {"type": "question", "content": {"question": "为什么？"}}
            return {"section": f"第{i}段", "shots": [first, {"type": "kinetic", "content": {"lines": ["甲甲", "乙乙", "丙丙"]},
                                                        "narration": f"第{i}段的解说。", "hero": i == 1}]}

    monkeypatch.setattr(writer_mod, "Writer", FakeWriter)
    cfg = type("C", (), {"get": lambda self, a, b: "m"})()
    material = "\n".join(f"# 第{c}章\n" + "\n".join(f"- 要点{c}.{k}" for k in range(1, 31)) for c in range(1, 4))
    kw = dict(kind="promo", topic="做个宣传", material=material, script_mode="ai", duration=0.0, pace="normal", energy="normal",
              narration=True, style=styles.get("tech"), orientation="landscape", product={"name": "AICut"}, prefs=[], extra="")
    plan = asyncio.run(longplan.make_plan_long(cfg, jobs=3, **kw))
    n = plan["parts"]
    assert n >= 3 and sorted(set(seen)) == list(range(1, n + 1)) and seen.count(2) == 2   # the failed part was asked twice
    assert plan["title"] == "长片标题" and plan["shots"][0]["type"] == "question"
    assert plan["shots"][-1]["type"] == "cta"                       # promo: the closing card is added once, at the very end
    assert [s["id"] for s in plan["shots"]] == [f"s{i + 1:02d}" for i in range(len(plan["shots"]))]
    hooks = [s for s in plan["shots"] if s["type"] == "hook"]
    assert len(hooks) == n - 1                              # a chapter card opens every part after the first
    assert any("第 2 段" in n for n in plan["notes"])               # the failed part is made from its own sentences


def test_unlimited_is_zero_or_very_long():
    from aicut_agent.animvideo import pipeline as pl

    assert pl._unlimited({"duration": 0}) and pl._unlimited({"duration": 900}) and pl._unlimited({"duration": -1})
    assert not pl._unlimited({"duration": 60}) and not pl._unlimited({}) and not pl._unlimited({"duration": 180})
    assert pl._plan_args({"duration": 0}, {}, "")["duration"] == 0.0


def test_every_numbered_point_gets_a_shot(monkeypatch):
    """The model tells half of the points; the second ask tells some more; the rest is made of the lines themselves."""
    import asyncio

    from aicut_agent.animvideo import longplan, styles
    from aicut_agent.commentary import writer as writer_mod

    asks = []

    class FakeWriter:
        def __init__(self, cfg):
            self.calls = 0

        async def ask_json(self, system, user, **kw):
            if "起标题" in user:
                return {"title": "T", "subtitle": "", "mood": "科技"}
            shot = lambda k: {"type": "kinetic", "content": {"lines": ["甲甲", "乙乙"]}, "narration": f"讲要点{k}。", "points": [k]}  # noqa: E731
            if "漏掉了下面这些要点" in user:
                asks.append("second")
                return {"section": "", "shots": [shot(k) for k in (7, 8)]}
            asks.append("first")
            return {"section": "章", "shots": [shot(k) for k in range(1, 7)]}

    monkeypatch.setattr(writer_mod, "Writer", FakeWriter)
    cfg = type("C", (), {"get": lambda self, a, b: "m"})()
    material = "# 第一章\n" + "\n".join(f"- 要点{k}的内容是这样的" for k in range(1, 11))
    kw = dict(kind="explainer", topic="", material=material, script_mode="ai", duration=0.0, pace="normal", energy="normal",
              narration=True, style=styles.get("tech"), orientation="landscape", product={}, prefs=[], extra="")
    plan = asyncio.run(longplan.make_plan_long(cfg, jobs=1, **kw))
    assert plan["parts"] == 1 and asks == ["first", "second"]
    told = sorted(k for s in plan["shots"] for k in s.get("points", []))
    assert told == list(range(1, 11))                           # 1-6 first ask, 7-8 second ask, 9-10 from the lines
    order = [min(s["points"]) for s in plan["shots"] if s.get("points")]
    assert order == sorted(order)                               # and they stand in the order of the outline
    assert any("2 个要点" in n for n in plan["notes"])
    narr = [s["narration"] for s in plan["shots"] if s.get("points") and min(s["points"]) >= 9]
    assert all("要点" in x for x in narr)


# --- the picture of every shot is used whole, and the sound follows where the picture really is -----------------

class _FakeEditor:
    """Records timeline.insert calls like the editor does (out is exclusive, in frames at 30 fps)."""

    def __init__(self, state_clips=None):
        self.inserts, self.state_clips, self.calls = [], state_clips or [], []

    async def call(self, method, **p):
        self.calls.append(method)
        if method == "timeline.insert":
            self.inserts.append(p)
            return {"track": 0, "uuid": f"u{len(self.inserts)}"}
        if method == "edit.batch":
            out = []
            for c in p["calls"]:
                self.inserts.append(c["params"])
                out.append({"uuid": f"u{len(self.inserts)}"})
            return {"results": out}
        if method == "timeline.state":
            return {"tracks": [{"clips": self.state_clips}]}
        raise AssertionError(method)


def _frames(p):
    return round(p["out_sec"] * 30) - round(p["in_sec"] * 30)


def test_a_whole_rendered_shot_keeps_every_frame():
    import asyncio
    from aicut_agent.pptvideo import _place_v1
    real = 229 / 30                                    # s01.mp4 of the 45-minute film: 229 frames
    mk = lambda: [{"path": "s.mp4", "in": 0.0, "out": round(real, 3), "max": real, "trans": None}] * 3  # noqa: E731
    ed = _FakeEditor()
    asyncio.run(_place_v1(ed, mk(), margin_frames=0))
    assert [_frames(p) for p in ed.inserts] == [229, 229, 229]          # was 227: 2 frames lost on every shot
    ed = _FakeEditor()
    asyncio.run(_place_v1(ed, mk()))                                    # PPT pages keep their 2 frames of safety
    assert [_frames(p) for p in ed.inserts] == [227, 227, 227]


def _clip(start, dur):
    return {"start": {"frames": start}, "duration": {"frames": dur}, "end": {"frames": start + dur}}


def test_narration_moves_with_the_picture():
    import asyncio
    from aicut_agent.animvideo import pipeline
    shots = [{"start": 0.0, "voice_at": [0.32, 3.0], "voice": [{"dur": 2.0}, {"dur": 2.0}]},
             {"start": 7.6333, "voice_at": [7.9533], "voice": [{"dur": 3.0}]},
             {"start": 16.6, "voice_at": [16.92], "voice": [{"dur": 2.0}]}]
    # the picture came out 2 frames short per shot: the 2nd shot starts at 229-2 frames, the 3rd at 229+269-4
    ed = _FakeEditor([_clip(0, 227), _clip(227, 267), _clip(494, 100)])
    notes: list[str] = []
    total = asyncio.run(pipeline._sync_to_picture(ed, 0, shots, 18.0, notes))
    assert abs(total - 594 / 30) < 1e-6
    assert abs(shots[1]["start"] - 227 / 30) < 1e-3
    assert abs(shots[1]["voice_at"][0] - (227 / 30 + 0.32)) < 0.02       # still LEAD after its own picture starts
    assert abs(shots[2]["voice_at"][0] - (494 / 30 + 0.32)) < 0.02
    assert shots[0]["voice_at"] == [0.3333, 3.0]                          # the first shot did not move (frame grid)
    assert any("按画面真实位置对齐" in n for n in notes)


def test_sync_keeps_the_plan_when_the_timeline_cannot_be_matched():
    import asyncio
    from aicut_agent.animvideo import pipeline
    shots = [{"start": 0.0, "voice_at": [0.32], "voice": [{"dur": 1.0}]}, {"start": 5.0, "voice_at": [5.32], "voice": []}]
    notes: list[str] = []
    ed = _FakeEditor([_clip(0, 100), _clip(100, 100), _clip(200, 100)])
    assert asyncio.run(pipeline._sync_to_picture(ed, 0, shots, 10.0, notes)) == 10.0
    assert shots[1]["voice_at"] == [5.32] and notes
    one = _FakeEditor([_clip(0, 300)])                                   # whole-film render: one clip, the plan holds
    notes = []
    assert asyncio.run(pipeline._sync_to_picture(one, 0, shots, 10.0, notes)) == 10.0 and not notes