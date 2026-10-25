"""Offline tests: AI 助手 conversations are saved and can be reopened."""

from aicut_agent import agent
from aicut_agent.config import Config


def test_save_list_resume_delete(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_CHATS_DIR", str(tmp_path / "chats"))
    cfg = Config(tmp_path / "config.toml")
    mgr = agent.ChatManager(cfg)
    s = mgr.new()
    s.title = "给海边视频加字幕"
    s.project = r"D:\v\sea.mlt"
    s.messages = [{"role": "user", "content": "给海边视频加字幕"},
                  {"role": "assistant", "content": "好的"},
                  {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:..."}}]}]
    s.emit("user", text="给海边视频加字幕")
    s.emit("delta", text="好")                         # not kept
    s.emit("tool_result", name="snapshot", ok=True, text="x" * 2000, images=[])
    s.emit("assistant", text="好的")
    s.save()

    hist = mgr.history()
    assert len(hist) == 1 and hist[0]["title"] == "给海边视频加字幕" and hist[0]["messages"] == 1
    assert hist[0]["project"].endswith("sea.mlt")

    again = agent.ChatManager(cfg).resume(s.id)
    assert again.id == s.id and again.messages[2]["content"] == "[截帧已省略]"
    types = [e["type"] for e in again.events]
    assert types == ["user", "tool_result", "assistant"] and all(e.get("replay") for e in again.events)
    assert len(again.events[1]["text"]) == 300
    # saving the reopened one does not duplicate the old events
    again.emit("user", text="再加个标题")
    again.save()
    assert [e["type"] for e in agent.ChatManager(cfg).resume(s.id).events] == ["user", "tool_result", "assistant", "user"]

    assert agent.ChatManager.delete(s.id) and agent.ChatManager.history() == []


def test_ids_are_unique_and_sortable(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_CHATS_DIR", str(tmp_path / "chats"))
    cfg = Config(tmp_path / "config.toml")
    ids = {agent.ChatSession(cfg).id for _ in range(20)}
    assert len(ids) == 20 and all(len(i.split("-")[0]) == 8 for i in ids)
