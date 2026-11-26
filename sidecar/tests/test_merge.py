"""合并剧集解说: what is cut from each episode, the ffmpeg graph, and a real join of small videos."""

import asyncio
import json
import subprocess

import pytest

from aicut_agent.ai.audio import find_ffmpeg
from aicut_agent.commentary import merge
from aicut_agent.config import Config


def unit(i, kind="narr", role="", chapter="", sec=1.0, start=None, src=""):
    return {"id": f"u{i}", "kind": kind, "role": role, "chapter": chapter, "src_in": 0.0 if start is None else start,
            "src_out": sec if start is None else start + sec, "text": f"line {i}", "source": src}


def units_of(*durations_roles):
    out, t = [], 0.0
    for i, (sec, role, kind, chapter) in enumerate(durations_roles):
        out.append(unit(i, kind=kind, role=role, chapter=chapter, sec=sec, start=t))
        t += sec
    return out


# recap 2s + bridge 1s | story 4s + 3s | cliff-hanger 2s
EP = units_of((2, "recap", "narr", "前情承接"), (1, "recap", "narr", "前情承接"), (4, "", "narr", ""), (3, "", "quote", ""),
              (2, "", "narr", ""))


def test_first_episode_keeps_its_opening_and_the_last_keeps_its_ending():
    first = merge.plan_episode(EP, 25, 12.0, is_first=True, is_last=False)
    assert first["ok"] and first["keep"] == [(0.0, 12.0)] and first["removed"] == []
    middle = merge.plan_episode(EP, 25, 12.0, is_first=False, is_last=False)
    assert middle["keep"] == [(3.0, 12.0)]
    assert middle["removed"] == [{"what": "前情承接", "start": 0.0, "end": 3.0, "lines": 2}]
    last = merge.plan_episode(EP, 25, 12.0, is_first=False, is_last=True)
    assert last["keep"] == [(3.0, 12.0)]


def test_hook_block_with_a_quote_inside_is_cut_as_one_piece():
    ep = units_of((2, "hook", "narr", "钩子"), (2, "", "quote", ""), (2, "hook", "narr", "钩子"), (1, "", "narr", "钩子"),
                  (5, "", "narr", ""))
    plan = merge.plan_episode(ep, 25, 12.0, is_first=False, is_last=True)
    assert plan["keep"] == [(7.0, 12.0)] and plan["removed"][0]["what"] == "开场钩子"
    assert merge.plan_episode(ep, 25, 12.0, is_first=True, is_last=True)["keep"] == [(0.0, 12.0)]
    assert merge.plan_episode(ep, 25, 12.0, is_first=False, is_last=True, drop_intro=False)["keep"] == [(0.0, 12.0)]


def test_finale_lines_and_tail_sentences_are_cut_except_in_the_last_episode():
    ep = units_of((5, "", "narr", ""), (2, "", "narr", ""), (3, "outro", "narr", "终章"), (2, "outro", "narr", "终章"))
    mid = merge.plan_episode(ep, 25, 12.0, is_first=True, is_last=False)
    assert mid["keep"] == [(0.0, 7.0)] and mid["removed"][0]["what"] == "全剧终收尾"
    assert merge.plan_episode(ep, 25, 12.0, is_first=True, is_last=True)["keep"] == [(0.0, 12.0)]
    assert merge.plan_episode(ep, 25, 12.0, is_first=True, is_last=False, drop_finale=False)["keep"] == [(0.0, 12.0)]
    tail = merge.plan_episode(EP, 25, 12.0, is_first=True, is_last=False, drop_tail=1)
    assert tail["keep"] == [(0.0, 10.0)] and tail["removed"][0]["what"] == "结尾悬念句"
    both = merge.plan_episode(EP, 25, 12.0, is_first=False, is_last=False, drop_tail=1)  # recap and tail sentence
    assert both["keep"] == [(3.0, 10.0)] and [x["what"] for x in both["removed"]] == ["前情承接", "结尾悬念句"]
    two = merge.plan_episode(EP, 25, 12.0, is_first=True, is_last=False, drop_tail=2)  # the quote in between goes too
    assert two["keep"] == [(0.0, 3.0)]


def test_a_report_that_does_not_match_the_video_means_the_episode_is_joined_whole():
    plan = merge.plan_episode(EP, 25, 20.0, is_first=False, is_last=True)
    assert not plan["ok"] and plan["keep"] == [(0.0, 20.0)] and "对不上" in plan["note"]
    none = merge.plan_episode([], 25, 20.0, is_first=False, is_last=True)
    assert not none["ok"] and "没有找到" in none["note"]
    everything = units_of((2, "recap", "narr", "前情承接"), (2, "recap", "narr", "前情承接"))
    assert "删光" in merge.plan_episode(everything, 25, 4.0, is_first=False, is_last=True)["note"]


def test_episode_filter_graph():
    graph, dur = merge.episode_filter([(3.0, 9.0), (10.0, 12.0)], size=(1280, 720), fps="25/1", fade_in=0.4, fade_out=0.4)
    assert dur == 8.0
    assert "trim=start=3.000:end=9.000" in graph and "concat=n=2:v=1:a=1[vc][ac]" in graph
    assert "fade=t=in:st=0:d=0.40" in graph and "fade=t=out:st=7.600:d=0.40" in graph and "afade=t=out:st=7.600" in graph
    assert "scale=1280:720" in graph and "[vout]" in graph and "[aout]" in graph
    single, _ = merge.episode_filter([(0.0, 5.0)], size=(640, 360), fps="25/1", fade_in=0, fade_out=0)
    assert "concat" not in single and "fade" not in single


def test_chapters_concat_list_and_clock():
    meta = merge.chapters_meta([(0, 12.5, "第1集"), (12.5, 30, "第2集")])
    assert meta.startswith(";FFMETADATA1") and "START=12500" in meta and "title=第2集" in meta
    assert merge.concat_list([merge.Path(r"C:\a b\it's.mp4")]) == "file 'C:/a b/it'\\''s.mp4'\n"
    assert merge.clock(3725) == "01:02:05"


def test_collect_videos_orders_episodes_and_ignores_other_files(tmp_path):
    for n in ("10-解说.mp4", "2-解说.mp4", "1-解说.mp4", "1.mp4", "剧-全集解说.mp4", "x.txt"):
        (tmp_path / n).write_bytes(b"x")
    assert [p.name for p in merge.collect_videos([str(tmp_path)])] == ["1-解说.mp4", "2-解说.mp4", "10-解说.mp4"]
    with pytest.raises(FileNotFoundError):
        merge.collect_videos([str(tmp_path / "nope.mp4")])


def test_find_report_next_to_the_video_or_in_the_work_folder(tmp_path):
    work = tmp_path / "03.aicut解说"
    work.mkdir()
    (work / "report.json").write_text("{}", encoding="utf-8")
    assert merge.find_report(tmp_path / "03-解说.mp4") == work / "report.json"
    (work / "VIVANT-解说03.mp4").write_bytes(b"x")  # older runs kept the video inside the work folder
    assert merge.find_report(work / "VIVANT-解说03.mp4") == work / "report.json"
    assert merge.find_report(tmp_path / "09-解说.mp4") is None


class Ctx:
    def __init__(self):
        self.seen = []

    def progress(self, v, m=None):
        self.seen.append((round(v, 1), m))


def _ffmpeg(cfg):
    try:
        exe, env = find_ffmpeg(cfg)
        subprocess.run([exe, "-version"], capture_output=True, env=env, check=True)
        return exe, env
    except Exception:  # noqa: BLE001
        return None


def test_real_join_cuts_recap_and_writes_chapters(tmp_path):
    cfg = Config(tmp_path / "config.toml")
    tools = _ffmpeg(cfg)
    if not tools:
        pytest.skip("ffmpeg not available")
    exe, env = tools
    for n in (1, 2, 3):
        video = tmp_path / f"{n:02d}-解说.mp4"
        subprocess.run([exe, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x180:r=25:d=12",
                        "-f", "lavfi", "-i", "sine=f=330:d=12", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                        "-shortest", str(video)], env=env, check=True)
        work = tmp_path / f"{n:02d}.aicut解说"
        work.mkdir()
        (work / "report.json").write_text(json.dumps({"units": EP}), encoding="utf-8")
    out = tmp_path / "全集.mp4"
    res = asyncio.run(merge.merge_series(Ctx(), cfg, None, videos=[str(tmp_path)], title="全集", output=str(out),
                                         fade_sec=0.3))
    assert out.exists() and res["video"] == str(out) and not (tmp_path / ".合并临时").exists()
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".合并临时")]
    # episode 1 whole (12 s), episodes 2 and 3 without their 3 s recap (9 s each)
    info = asyncio.run(merge.probe_video(cfg, out))
    assert abs(info["duration"] - 30.0) < 0.6 and info["has_audio"]
    assert [round(r["kept_sec"]) for r in res["episodes"]] == [12, 9, 9]
    assert [c["title"] for c in res["chapters"]] == ["第1集", "第2集", "第3集"]
    assert "剪掉前情承接 3 秒" in res["summary"]
    stamps = (tmp_path / "全集-分集时间.txt").read_text(encoding="utf-8").splitlines()
    assert stamps[0].startswith("00:00:00 第1集") and stamps[1].startswith("00:00:12 第2集")
    probe = subprocess.run([exe.replace("ffmpeg", "ffprobe"), "-v", "error", "-show_chapters", "-of", "json", str(out)],
                           capture_output=True, text=True, env=env)
    assert len(json.loads(probe.stdout)["chapters"]) == 3


def test_needs_two_episodes(tmp_path):
    (tmp_path / "1-解说.mp4").write_bytes(b"x")
    with pytest.raises(RuntimeError):
        asyncio.run(merge.merge_series(Ctx(), Config(tmp_path / "c.toml"), None, videos=[str(tmp_path)]))


def test_episode_label_is_a_drawtext_in_the_top_right_corner_and_fades_with_the_picture():
    graph, _ = merge.episode_filter([(0.0, 5.0)], size=(1920, 1080), fps="25/1", fade_in=0.4, fade_out=0.4,
                                    label="第3集", font="C:/Windows/Fonts/msyh.ttc")
    assert "drawtext=fontfile='C\\:/Windows/Fonts/msyh.ttc':text='第3集'" in graph
    assert "x=w-text_w-48:y=" in graph and "fontsize=45" in graph
    assert graph.index("drawtext") < graph.index("fade=t=in")        # the label fades in and out with the episode
    plain, _ = merge.episode_filter([(0.0, 5.0)], size=(1920, 1080), fps="25/1", fade_in=0, fade_out=0)
    assert "drawtext" not in plain
    no_font, _ = merge.episode_filter([(0.0, 5.0)], size=(1920, 1080), fps="25/1", fade_in=0, fade_out=0, label="第1集")
    assert "drawtext" not in no_font                                # no font found: no label, no broken graph


def test_label_text_cannot_break_the_filter_graph():
    f = merge.label_filter("第1集: it's 50%;[x],y=z\\", "/f.ttc", (1280, 720))
    text = f.split("text='", 1)[1].split("':fontsize", 1)[0]
    assert not any(ch in text for ch in "'\\:%;,[]=")


def test_the_encoder_is_held_to_the_bit_rate_of_the_episode():
    # 12 episodes of 2 Mbps came out as 5 Mbps with the quality-only NVENC setting: 2.3 times the size of the episodes together
    assert merge.rate_budget(2_000_000, "libx264") == 2_200_000
    assert merge.rate_budget(2_000_000, "h264_nvenc") == 2_500_000            # NVENC needs more bits for the same picture
    assert merge.rate_budget(100_000, "libx264") == merge.RATE_MIN             # a tiny file is not starved
    assert merge.rate_budget(40_000_000, "h264_nvenc") == merge.RATE_MAX       # nor a huge one given the budget of its size
    assert merge.rate_budget(0, "libx264") is None
    nv = merge.encoder_args(True, 2_000_000)
    assert nv[:2] == ["-c:v", "h264_nvenc"] and nv[nv.index("-b:v") + 1] == "2500000"
    assert nv[nv.index("-maxrate") + 1] == "3750000" and nv[nv.index("-bufsize") + 1] == "7500000"
    x = merge.encoder_args(False, 2_000_000)
    assert x[:2] == ["-c:v", "libx264"] and "-crf" in x and x[x.index("-maxrate") + 1] == "3300000"
    assert merge.encoder_args(True)[-2:] == ["-b:v", "0"] and "-maxrate" not in merge.encoder_args(False)    # unknown rate: as before


def test_the_bit_rate_of_a_picture_is_read_from_the_stream_or_worked_out_from_the_file():
    v, a = {"bit_rate": "2049989"}, {"bit_rate": "199190"}
    assert merge._video_bitrate(v, a, {}, 600.0) == 2_049_989
    assert merge._video_bitrate({}, a, {"bit_rate": "2255169"}, 600.0) == 2_055_979          # the file's, less the sound
    assert merge._video_bitrate({}, None, {"size": "75000000"}, 600.0) == 1_000_000 - 192_000     # from the size and length
    assert merge._video_bitrate({}, None, {}, 0.0) == 0
