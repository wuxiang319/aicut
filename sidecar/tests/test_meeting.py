import json

import pytest

from aicut_agent import meeting as m


def seg(start, end, text, source="mic"):
    return {"start": start, "end": end, "text": text, "source": source,
            "speaker": "我" if source == "mic" else "对方"}


def test_clock():
    assert m.clock(61) == "00:01:01"


def test_tidy_small_form_punctuation():
    assert m.tidy(" 大家好﹐今天开会﹖好﹗ ") == "大家好，今天开会？好！"


PROMPT = "以下是普通话的会议录音，中间夹杂少量英文单词和术语，英文保持原文，使用简体中文。"


def test_strip_prompt_echo():
    # silence -> Whisper repeats the prompt
    assert m.strip_prompt_echo("英文单词和术语，英文单词和术语", PROMPT) == ""
    assert m.strip_prompt_echo("以下是普通话的会议录音，中间夹杂少量英文单词和术语", PROMPT) == ""
    # real speech is kept, also when it mentions a prompt word
    assert m.strip_prompt_echo("我们先看一下预算", PROMPT) == "我们先看一下预算"
    assert m.strip_prompt_echo("英文单词和术语，预算要压缩百分之十", PROMPT) == "预算要压缩百分之十"
    assert m.strip_prompt_echo("hello world", "") == "hello world"


def test_is_junk():
    assert m.is_junk("")
    assert m.is_junk("...")
    assert not m.is_junk("我们先看一下第一个议题")


def test_dedupe_echo_drops_mic_copy_of_system():
    segs = [seg(0, 3, "今天我们讨论一下预算的问题", "system"),
            seg(0.2, 3.1, "今天我们讨论一下预算的问题", "mic"),
            seg(10, 12, "好的我来负责", "mic")]
    out = m.dedupe_echo(segs)
    assert [s["text"] for s in out] == ["今天我们讨论一下预算的问题", "好的我来负责"]
    assert out[1]["source"] == "mic"


def test_dedupe_echo_keeps_far_apart():
    segs = [seg(0, 3, "预算", "system"), seg(30, 33, "预算", "mic")]
    assert len(m.dedupe_echo(segs)) == 2


def test_merge_lines_joins_same_speaker_and_sorts():
    segs = [seg(5, 6, "第二句"), seg(0, 1, "第一句"), seg(1.5, 2.5, "接着说", "system"),
            seg(0.5, 1.0, "也是我"), seg(100, 101, "hello"), seg(101.2, 102, "world")]
    lines = m.merge_lines(segs)
    assert lines[0]["speaker"] == "我" and lines[0]["text"] == "第一句也是我"
    assert lines[1]["speaker"] == "对方"
    assert [l["text"] for l in lines if l["text"].startswith("hello")] == ["hello world"]
    assert [l["start"] for l in lines] == sorted(l["start"] for l in lines)


def test_merge_lines_skips_junk():
    assert m.merge_lines([seg(0, 1, "..."), seg(2, 3, " ")]) == []


def test_format_transcript_and_srt():
    lines = [{"start": 0, "end": 2, "speaker": "我", "text": "你好"},
             {"start": 3725.5, "end": 3726, "speaker": "对方", "text": "再见"}]
    t = m.format_transcript(lines)
    assert t.splitlines() == ["[00:00:00] 我：你好", "[01:02:05] 对方：再见"]
    assert "[00:00:00]" in m.format_transcript(lines, with_speaker=False)
    s = m.to_srt(lines)
    assert s.startswith("1\n00:00:00,000 --> 00:00:02,000\n我：你好\n")
    assert "2\n01:02:05,500 --> 01:02:06,000\n" in s


def test_chunk_lines():
    lines = [{"start": i, "end": i + 1, "speaker": "我", "text": "字" * 100} for i in range(20)]
    chunks = m.chunk_lines(lines, max_chars=1000)
    assert sum(len(c) for c in chunks) == 20 and len(chunks) > 1
    assert all(sum(len(l["text"]) + 14 for l in c) <= 1000 for c in chunks)
    assert m.chunk_lines([]) == []


def test_strip_fence():
    assert m.strip_fence("```markdown\n# 标题\n内容\n```") == "# 标题\n内容"
    assert m.strip_fence("# 标题") == "# 标题"


def test_templates():
    assert set(m.TEMPLATES) == {"minutes", "summary", "todo", "interview", "lecture"}
    for name, prompt in m.TEMPLATES.values():
        assert name and prompt


def test_resolve_source_file_and_session(tmp_path):
    with pytest.raises(m.MeetingError):
        m.resolve_source(str(tmp_path / "nope.mp4"))
    media = tmp_path / "talk.mp4"
    media.write_bytes(b"x")
    r = m.resolve_source(str(media))
    assert r["kind"] == "file" and r["folder"].name == "talk-转写"

    rec = tmp_path / "rec"
    rec.mkdir()
    (rec / "mic_16k.wav").write_bytes(b"x")
    (rec / "system_16k.wav").write_bytes(b"x")
    (rec / "meeting.mp4").write_bytes(b"x")
    (rec / "meta.json").write_text(json.dumps({
        "title": "周会", "duration": 12.5, "media": str(rec / "meeting.mp4"), "media_name": "meeting.mp4",
        "tracks": {"mic": "mic_16k.wav", "system": "system_16k.wav", "gone": "missing.wav"}}), encoding="utf-8")
    for src in (rec, rec / "meeting.mp4"):
        s = m.resolve_source(str(src))
        assert s["kind"] == "session" and s["title"] == "周会"
        assert set(s["tracks"]) == {"mic", "system"}

    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(m.MeetingError):
        m.resolve_source(str(empty))
