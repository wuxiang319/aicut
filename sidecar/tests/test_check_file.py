"""The chat model guesses file paths; the tool answers with the files that really exist nearby."""

import pytest

from aicut_agent.mcp_server import check_file


def test_existing_file_and_empty_pass(tmp_path):
    f = tmp_path / "a.mlt"
    f.write_text("x")
    check_file(str(f), ".mlt", (".mlt",))
    check_file(None, ".mlt", (".mlt",))
    check_file("  ", ".mlt", (".mlt",))


def test_missing_file_lists_neighbours(tmp_path):
    (tmp_path / "项目：真名.mlt").write_text("x")
    (tmp_path / "other.txt").write_text("x")
    sub = tmp_path / "转写"
    sub.mkdir()
    (sub / "字幕.srt").write_text("x")
    with pytest.raises(ValueError) as e:
        check_file(str(tmp_path / "项目: 真名.mlt"), ".mlt", (".mlt",))
    msg = str(e.value)
    assert "项目：真名.mlt" in msg and "other.txt" not in msg and "不要猜" in msg
    with pytest.raises(ValueError) as e:
        check_file(str(tmp_path / "转写" / "nope.srt"), "字幕", (".srt",))
    assert "字幕.srt" in str(e.value)


def test_missing_folder_falls_back_to_the_nearest_existing_one(tmp_path):
    (tmp_path / "keep.mlt").write_text("x")
    with pytest.raises(ValueError) as e:
        check_file(str(tmp_path / "gone" / "deeper" / "x.mlt"), ".mlt", (".mlt",))
    assert "keep.mlt" in str(e.value)
