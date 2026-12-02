"""The settings that trade time for quality: thinking effort per kind of call, concurrency, review rounds, stage timings."""
import asyncio

from aicut_agent import llmcall
from aicut_agent.commentary import pipeline as P
from aicut_agent.commentary import theme as T
from aicut_agent.commentary import tuning
from aicut_agent.commentary import writer as W
from aicut_agent.commentary.timing import Stages
from aicut_agent.config import Config


def cfg_of(tmp_path, **values):
    c = Config(tmp_path / "none.toml")
    real = c.get

    def get(section, key, *a):
        if section == "commentary" and key in values:
            return values[key]
        return real(section, key, *a)
    c.get = get
    return c


# ---------------------------------------------------------------------------------------------- the settings
def test_defaults_are_write_high_events_low_other_low(tmp_path):
    c = Config(tmp_path / "none.toml")
    assert [tuning.think_force(c, k) for k in ("write", "events", "other")] == ["high", "low", "low"]
    assert [c.get("commentary", k) for k in ("gaps_concurrency", "bridge_concurrency", "ocr_concurrency",
                                              "check_concurrency", "tts_concurrency", "review_rounds")] == [6, 2, 6, 4, 4, 3]


def test_a_setting_of_default_follows_the_global_thinking(tmp_path):
    assert tuning.think_force(cfg_of(tmp_path, think_write="default"), "write") is None
    assert tuning.think_force(cfg_of(tmp_path, think_write="nonsense"), "write") is None
    assert tuning.think_force(cfg_of(tmp_path, think_events="MEDIUM"), "events") == "medium"
    assert tuning.think_force(None, "events") == "low"          # no config at hand: the defaults


def test_numbers_are_kept_in_range_and_fall_back(tmp_path):
    assert tuning.number(cfg_of(tmp_path, tts_concurrency=40), "tts_concurrency", 4) == 16
    assert tuning.number(cfg_of(tmp_path, tts_concurrency=0), "tts_concurrency", 4) == 1
    assert tuning.number(cfg_of(tmp_path, tts_concurrency="x"), "tts_concurrency", 4) == 4
    assert tuning.number(None, "tts_concurrency", 4) == 4


def test_both_modes_read_the_settings(tmp_path):
    c = cfg_of(tmp_path, tts_concurrency=3, check_concurrency=5, review_rounds=3)
    for s in (P._settings({}, c), T._settings({}, c)):
        assert (s["tts_concurrency"], s["check_concurrency"], s["review_rounds"]) == (3, 5, 3)


# ---------------------------------------------------------------------------------------------- what is sent
def test_apply_forces_the_effort_unless_the_user_switched_thinking_off(tmp_path, monkeypatch):
    monkeypatch.setattr(llmcall, "effort", lambda _c: "medium")
    assert llmcall.apply(None, {}, None, "low")["reasoning_effort"] == "low"
    assert llmcall.apply(None, {}, None, None)["reasoning_effort"] == "medium"
    monkeypatch.setattr(llmcall, "effort", lambda _c: "none")
    assert llmcall.apply(None, {}, None, "high")["reasoning_effort"] == "none"


class Fake:
    def __init__(self):
        self.sent = []

    async def __call__(self, client, payload, stream=True):
        self.sent.append(payload.get("reasoning_effort"))
        return llmcall.Resp(200, "", {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}]})


def sent(tmp_path, monkeypatch, kind, global_effort="medium", **values):
    monkeypatch.setenv("AICUT_LLM_API_KEY", "k")
    w = W.Writer(cfg_of(tmp_path, **values))
    fake = Fake()
    monkeypatch.setattr(llmcall, "post_chat", fake)
    monkeypatch.setattr(llmcall, "effort", lambda _c: global_effort)
    asyncio.run(w.ask_json("s", "u", think=kind))
    return fake.sent[0]


def test_each_kind_of_call_gets_its_own_effort(tmp_path, monkeypatch):
    assert sent(tmp_path, monkeypatch, W.THINK_WRITE) == "high"
    assert sent(tmp_path, monkeypatch, W.THINK_EVENTS) == "low"
    assert sent(tmp_path, monkeypatch, W.THINK_OTHER) == "low"
    # whatever the global setting is
    assert sent(tmp_path, monkeypatch, W.THINK_WRITE, global_effort="low") == "high"
    assert sent(tmp_path, monkeypatch, W.THINK_OTHER, global_effort="high") == "low"


def test_default_follows_the_global_setting_and_calls_without_a_kind_follow_it_too(tmp_path, monkeypatch):
    assert sent(tmp_path, monkeypatch, W.THINK_WRITE, think_write="default") == "medium"
    assert sent(tmp_path, monkeypatch, None, global_effort="low") == "low"


def test_the_checks_are_no_longer_hard_wired_to_high():
    for name in ("extract_events", "bridge_gap", "polish_narration_flow", "verify_state_mutations"):
        src = __import__("inspect").getsource(getattr(W.Writer, name))
        assert 'think=THINK)' not in src and "think=THINK_" in src


# ---------------------------------------------------------------------------------------------- concurrency
class Slow:
    def __init__(self):
        self.now = self.most = 0

    async def rewrite_lines(self, items, instruction):
        return {}

    async def verify_facts(self, items, window, cast, material):
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(0.02)
        self.now -= 1
        return {}


class Ctx:
    def progress(self, *_a, **_k):
        pass


TEXTS = ["清晨的出租屋里，石焕被闹钟吵醒。", "养父递来一碗热腾腾的面，叮嘱他低调。", "面试官翻着简历，问他为何空窗三年。",
         "巷口停着一辆黑色轿车，没有人下来。", "艺琳在学校门口等了很久，哥哥却没出现。", "仓库深处传来金属碰撞的闷响。",
         "老研究员摊开泛黄的照片，沉默许久。", "海面上的巨舰缓缓亮起了所有的灯。"]


def test_the_beats_are_fact_checked_side_by_side():
    rows = [{"id": f"E{k:03d}", "start": 100.0 * k, "end": 100.0 * k + 30, "span": 60.0, "importance": 2, "time": "00:00",
             "end_time": "00:30", "event": "x", "era": "present"} for k in range(1, 9)]
    beats = [{"id": f"B{k}", "role": "story", "events": [f"E{k:03d}"]} for k in range(1, 9)]
    lines = [{"id": f"L{k:03d}", "text": TEXTS[k - 1], "type": "fact", "beat": f"B{k}", "events": [f"E{k:03d}"],
              "at": 100.0 * k, "role": ""} for k in range(1, 9)]
    prep = T.Prep(tr={}, segments=[{"start": 0.0, "end": 5.0, "text": "x"}],
                  speech=[{"start": 0.0, "end": 5.0, "text": "x"}],
                  scenes=[], cuts=[], cutoff=5000.0, band=None, visuals=[], vis_by={}, ledger=[], key={})
    w = Slow()
    s = {"rate": 22.0, "target_sec": 6000.0, "check_concurrency": 4}
    asyncio.run(T._tidy(Ctx(), s, lines, rows, {"characters": []}, w, {}, prep, beats))
    assert w.most == 4
    w = Slow()
    asyncio.run(T._tidy(Ctx(), dict(s, check_concurrency=1), lines, rows, {"characters": []}, w, {}, prep, beats))
    assert w.most == 1


# ---------------------------------------------------------------------------------------------- timings
def test_stage_timings(monkeypatch):
    clock = iter([0.0, 10.0, 70.0, 75.0, 75.2])
    import aicut_agent.commentary.timing as TM
    monkeypatch.setattr(TM.time, "time", lambda: next(clock))
    st = Stages()                  # 0.0
    st.mark("转写")                # 10.0: 准备 10 s
    st.mark("事件链")              # 70.0: 转写 60 s
    st.mark("")                    # 75.0: 事件链 5 s
    done = st.done()               # 75.2: nothing
    assert done == {"准备": 10, "转写": 60, "事件链": 5}
    assert "转写 1分00秒" in Stages.text(done) and "准备" in Stages.text(done)
