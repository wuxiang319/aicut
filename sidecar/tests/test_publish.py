import asyncio

import pytest

from aicut_agent import publish
from aicut_agent.agent import needs_confirmation


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_PUBLISH_DIR", str(tmp_path / "publish"))
    return tmp_path / "publish"


def test_resolve_aliases():
    assert publish.resolve("抖音").key == "douyin"
    assert publish.resolve("视频号").key == "channels"
    assert publish.resolve("WeChat").key == "channels"
    assert publish.resolve("B站").key == "bilibili"
    assert publish.resolve("bilibili").key == "bilibili"
    assert publish.resolve("小红书").key == "xiaohongshu"
    assert publish.resolve("XHS").key == "xiaohongshu"
    with pytest.raises(publish.PublishError):
        publish.resolve("快手")


def test_parse_tags():
    assert publish.parse_tags("人生感悟 治愈，#海边 #治愈") == ["人生感悟", "治愈", "海边"]
    assert publish.parse_tags(["#a", " b ", ""]) == ["a", "b"]
    assert publish.parse_tags(None) == []
    assert len(publish.parse_tags(" ".join(str(i) for i in range(20)))) == 10


def test_short_title_length_and_chars():
    assert publish.short_title("去海边，释怀所有！") == "去海边 释怀所有"
    assert 6 <= len(publish.short_title("短")) <= 16
    assert len(publish.short_title("一" * 40)) == 16
    assert publish.short_title("") == "精彩视频分享"


def test_status_and_state(root):
    st = publish.status("douyin")
    assert st["logged_in"] is False and st["has_profile"] is False
    assert "扫码" in st["text"]
    (publish.profile_dir("douyin") / "Default").mkdir(parents=True)
    publish.write_state("douyin", logged_in=True, account="小明", checked_at="2026-10-25 10:00")
    st = publish.status("douyin")
    assert st["logged_in"] and st["account"] == "小明" and "小明" in st["text"]
    # a saved state without a profile (deleted by hand) is not logged in
    assert publish.status("channels")["logged_in"] is False


def test_logout_removes_profile(root):
    (publish.profile_dir("channels") / "Default").mkdir(parents=True)
    publish.write_state("channels", logged_in=True)
    st = publish.logout("channels")
    assert not publish.profile_dir("channels").exists()
    assert st["logged_in"] is False and st["has_profile"] is False


class _Ctx:
    def __init__(self):
        self.messages = []

    def progress(self, value, message=None):
        self.messages.append((value, message))


def test_publish_video_validates_file(tmp_path):
    with pytest.raises(publish.PublishError, match="找不到"):
        asyncio.run(publish.publish_video(_Ctx(), None, None, file=str(tmp_path / "nope.mp4"), title="x"))
    txt = tmp_path / "a.txt"
    txt.write_text("x")
    with pytest.raises(publish.PublishError, match="不是视频"):
        asyncio.run(publish.publish_video(_Ctx(), None, None, file=str(txt), title="x"))
    with pytest.raises(publish.PublishError, match="不支持"):
        asyncio.run(publish.publish_video(_Ctx(), None, None, file=str(txt), platforms=["快手"]))


def test_publish_video_reports_each_platform(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"0")
    calls = []

    async def fake_one(key, job, progress):
        calls.append((key, job.title, job.tags, job.auto_submit, job.declaration))
        if key == "channels":
            raise publish.PublishError("浏览器窗口被关掉了")
        return {"platform": key, "label": publish.PLATFORMS[key].label, "account": "号", "result": "published",
                "notes": ["抖音：没找到“自主声明”"]}

    monkeypatch.setattr(publish, "publish_one", fake_one)
    r = asyncio.run(publish.publish_video(_Ctx(), None, None, file=str(video), title="标题", tags="a b",
                                          platforms=["抖音", "douyin", "视频号"], auto_submit=False))
    assert [c[0] for c in calls] == ["douyin", "channels"]
    assert calls[0][1:] == ("标题", ["a", "b"], False, "内容为个人观点或见解")
    assert "抖音（号）：已发布" in r["summary"] and "微信视频号：失败：浏览器窗口被关掉了" in r["summary"]

    async def all_fail(key, job, progress):
        raise publish.PublishError("坏了")

    monkeypatch.setattr(publish, "publish_one", all_fail)
    with pytest.raises(publish.PublishError, match="坏了"):
        asyncio.run(publish.publish_video(_Ctx(), None, None, file=str(video), title="t"))


def test_publish_needs_confirmation():
    q = needs_confirmation("publish_video", {"platforms": ["douyin"], "file": "D:/a.mp4", "title": "海"})
    assert "公开发布到抖音" in q and "D:/a.mp4" in q and "海" in q
    q = needs_confirmation("publish_video", {"export_first": True})
    assert "抖音、微信视频号" in q and "先导出" in q and "AI 自动写" in q and "内容为个人观点或见解" in q
    assert needs_confirmation("publish_status", {}) is None


class _Frame:
    def __init__(self, text):
        self.text = text

    async def evaluate(self, _js):
        return self.text


class _Page:
    def __init__(self, text):
        self.frames = [_Frame(text)]


TIP = "点击发布后，如作品还在上传中，请勿关闭页面，等待上传发布完成。"


@pytest.mark.parametrize("text,state", [
    ("海边.mp4\n上传过程中请不要删除/移动文件\n39%\n已上传：5.3MB/13.4MB\n当前速度：9.6KB/s\n剩余时间：14分16秒\n取消上传\n" + TIP,
     "uploading"),
    ("海边.mp4\n重新上传\n" + TIP, "done"),
    ("海边.mp4\n上传失败，重新上传\n" + TIP, "failed"),  # "重新上传" also shows after a failure
    (TIP, "unknown"),  # the fixed hint under 发布 is not an upload in progress
])
def test_douyin_upload_state(text, state):
    got, detail = asyncio.run(publish.douyin_upload_state(_Page(text)))
    assert got == state
    if state == "uploading":
        assert "39%" in detail and "14分16秒" in detail

