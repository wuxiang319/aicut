"""Offline unit tests: config file round trip, subtitle splitting, SRT, SSML, WAV concat."""

from __future__ import annotations

import tomllib
import wave
from pathlib import Path

from aicut_agent.ai.audio import concat_wavs, split_wav, wav_duration
from aicut_agent.ai.tts import azure_ssml
from aicut_agent.config import Config
from aicut_agent.subtitles import segments_to_cues, split_lines, split_sentences, to_srt, width


def test_config_roundtrip(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AZURE_SPEECH_KEY", "env-key")
    cfg = Config(tmp_path / "config.toml")
    assert (tmp_path / "config.toml").exists()
    assert cfg.get("asr", "local_model") == "medium"
    assert cfg.get("tts", "azure_key") == "env-key"  # env fallback when file value empty
    cfg.update({"tts": {"azure_region": "eastasia", "azure_key": "file-key", "rate": "10"},
                "subtitle_style": {"font": "思源黑体 \"Bold\""}})
    data = tomllib.loads((tmp_path / "config.toml").read_text(encoding="utf-8"))
    assert data["tts"]["azure_region"] == "eastasia"
    assert data["tts"]["rate"] == 10
    assert data["subtitle_style"]["font"] == '思源黑体 "Bold"'
    again = Config(tmp_path / "config.toml")
    assert again.get("tts", "azure_key") == "file-key"
    schema = again.schema()
    tts = next(s for s in schema["sections"] if s["id"] == "tts")
    key = next(f for f in tts["fields"] if f["key"] == "azure_key")
    assert key["has_value"] is True and "value" not in key  # secrets never leave the sidecar


def test_split_lines_chinese():
    lines = split_lines("大家好，欢迎来到今天的节目。我们今天要聊一聊人工智能在视频剪辑中的应用，以及它的未来。", 18)
    assert all(width(line) <= 18 for line in lines), lines
    assert "".join(lines).replace(" ", "").startswith("大家好，欢迎")


def test_split_lines_long_without_punctuation():
    text = "这是一段没有任何标点符号的很长很长的语音识别结果用来测试硬切分功能是否正常工作"
    lines = split_lines(text, 10)
    assert len(lines) >= 4 and all(width(line) <= 10 for line in lines)


def test_segments_to_cues_timing_and_cleanup():
    cues = segments_to_cues([{"start": 1.0, "end": 7.0, "text": "第一句话很短，第二句话稍微长一点点。"}], 10)
    assert len(cues) == 2
    assert cues[0]["start"] == 1.0 and abs(cues[-1]["end"] - 7.0) < 1e-6
    assert not cues[0]["text"].endswith("，") and not cues[1]["text"].endswith("。")
    srt = to_srt(cues, offset=2)
    assert "00:00:03,000 -->" in srt and srt.startswith("1\n")


def test_split_sentences():
    assert split_sentences("你好。今天天气怎么样？很好！\n下一段") == ["你好。", "今天天气怎么样？", "很好！", "下一段"]


def test_ssml_escapes_and_rate():
    ssml = azure_ssml("A&B <测试>", "zh-CN-XiaoxiaoNeural", 10, "cheerful")
    assert "A&amp;B &lt;测试&gt;" in ssml and 'rate="+10%"' in ssml and 'xml:lang="zh-CN"' in ssml
    assert 'style="cheerful"' in ssml


def _tone(path: Path, seconds: float, rate: int = 24000) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x01\x00" * int(seconds * rate))
    return path


def test_concat_and_split(tmp_path: Path):
    a, b = _tone(tmp_path / "a.wav", 1.0), _tone(tmp_path / "b.wav", 0.5)
    spans = concat_wavs([a, b], tmp_path / "out.wav", gap_ms=200)
    assert spans == [(0.0, 1.0), (1.2, 1.7)]
    assert abs(wav_duration(tmp_path / "out.wav") - 1.7) < 1e-3
    chunks = split_wav(tmp_path / "out.wav", tmp_path, 0.6)
    assert [round(o, 1) for _, o in chunks] == [0.0, 0.6, 1.2]


def test_normalize_cjk_punctuation():
    from aicut_agent.subtitles import normalize_cjk

    assert normalize_cjk("大家好,欢迎使用AICut,这是测试.") == "大家好，欢迎使用AICut，这是测试。"
    assert normalize_cjk("Hello, world. 3.5 秒") == "Hello, world. 3.5 秒"


def test_azure_base_ignores_portal_endpoint(tmp_path: Path):
    from aicut_agent.ai.tts import _azure_base

    cfg = Config(tmp_path / "config.toml")
    cfg.update({"tts": {"azure_region": "eastus", "azure_endpoint": "https://eastus.api.cognitive.microsoft.com/"}})
    assert _azure_base(cfg) == "https://eastus.tts.speech.microsoft.com"
    cfg.update({"tts": {"azure_region": "chinaeast2", "azure_endpoint": ""}})
    assert _azure_base(cfg) == "https://chinaeast2.tts.speech.azure.cn"
    cfg.update({"tts": {"azure_endpoint": "https://westus2.tts.speech.microsoft.com/"}})
    assert _azure_base(cfg) == "https://westus2.tts.speech.microsoft.com"
