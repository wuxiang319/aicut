"""Offline tests: beat-aligned cut planning, shot lengths with transitions, EXIF parsing."""

import struct
from datetime import datetime

from aicut_agent import beats, photos
from aicut_agent.photovideo import caption_spans, motion_for, snap_cuts


def grid(bpm=120.0, dur=60.0):
    step = 60.0 / bpm
    return [round(i * step, 3) for i in range(int(dur / step))]


def test_plan_cuts_on_beats():
    b = grid(120)  # a beat every 0.5 s
    strength = [1.0 if i % 4 == 0 else 0.4 for i in range(len(b))]  # downbeats every 2 s
    cuts = beats.plan_cuts(b, strength, 0.0, 6, 3.0)
    assert len(cuts) == 5
    assert all(c in b for c in cuts)
    gaps = [y - x for x, y in zip([0.0] + cuts, cuts)]
    assert all(1.8 <= g <= 4.8 for g in gaps), gaps
    assert abs(cuts[-1] - 15.0) <= 1.5


def test_plan_cuts_prefers_strong_beats():
    b = grid(120)
    strength = [1.0 if i % 4 == 0 else 0.1 for i in range(len(b))]
    cuts = beats.plan_cuts(b, strength, 0.0, 5, 2.0)
    assert sum(1 for c in cuts if round(c / 0.5) % 4 == 0) >= 3, cuts


def test_plan_cuts_without_beats_uses_grid():
    assert beats.plan_cuts([], [], 0.0, 4, 2.5) == [2.5, 5.0, 7.5]
    assert beats.plan_cuts(grid(), [], 0.0, 1, 3.0) == []


def test_shot_lengths_centre_transitions_on_cuts():
    cuts, d, end = [3.0, 6.0, 9.0], 0.8, 12.0
    lengths = beats.shot_lengths(cuts, 0.0, end, d)
    # replay Shotcut's ripple transitions: each clip moves left by d onto the previous one
    start, centres = 0.0, []
    for i, L in enumerate(lengths):
        if i > 0:
            start -= d
            centres.append(start + d / 2)
        start += L
    assert [round(c, 3) for c in centres] == cuts
    assert round(start, 3) == end
    assert all(L > d for L in lengths)


def test_snap_cuts_and_spans():
    cuts = snap_cuts([3.1, 6.2, 8.9], grid(120), 1.0)
    assert cuts == [3.0, 6.0, 9.0]
    spans = caption_spans(cuts, 12.0, 0.8)
    assert spans[0][0] == 0.15 and spans[0][1] < 3.0 and spans[1][0] > 3.0 and spans[-1][1] < 12.0


def test_motion_cycle():
    seq = [motion_for(i, "auto") for i in range(8)]
    assert all(a != b for a, b in zip(seq, seq[1:]))
    assert motion_for(3, "none") is None and motion_for(3, "pan_left") == "pan_left"


def _jpeg_with_exif(tmp_path, orientation, taken="2024:05:01 10:20:30", big_endian=False):
    e = ">" if big_endian else "<"
    # IFD0: Orientation, ExifIFD pointer; Exif IFD: DateTimeOriginal
    ifd0_off = 8
    ifd0 = struct.pack(e + "H", 2)
    exif_off = ifd0_off + 2 + 2 * 12 + 4
    ifd0 += struct.pack(e + "HHIHH", 0x0112, 3, 1, orientation, 0)
    ifd0 += struct.pack(e + "HHII", 0x8769, 4, 1, exif_off)
    ifd0 += struct.pack(e + "I", 0)
    date = taken.encode() + b"\0"
    date_off = exif_off + 2 + 12 + 4
    exif = struct.pack(e + "H", 1) + struct.pack(e + "HHII", 0x9003, 2, len(date), date_off) + struct.pack(e + "I", 0)
    tiff = (b"MM" if big_endian else b"II") + struct.pack(e + "HI", 42, ifd0_off) + ifd0 + exif + date
    app1 = b"Exif\0\0" + tiff
    data = b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xd9"
    p = tmp_path / f"o{orientation}{'b' if big_endian else 'l'}.jpg"
    p.write_bytes(data)
    return p


def test_read_exif(tmp_path):
    for be in (False, True):
        p = _jpeg_with_exif(tmp_path, 6, big_endian=be)
        ex = photos.read_exif(p)
        assert ex["orientation"] == 6 and ex["taken"] == datetime(2024, 5, 1, 10, 20, 30)
        assert photos.orient_filter(p) == "transpose=1"
    plain = tmp_path / "plain.jpg"
    plain.write_bytes(b"\xff\xd8\xff\xd9")
    assert photos.read_exif(plain) == {"orientation": 1, "taken": None}


def test_collect_and_sort(tmp_path):
    a = _jpeg_with_exif(tmp_path, 1, "2024:05:02 00:00:00")
    b = _jpeg_with_exif(tmp_path, 3, "2024:05:01 00:00:00")
    (tmp_path / "notes.txt").write_text("x")
    got = photos.collect([str(tmp_path)])
    assert set(got) == {a, b}
    assert photos.sort_by_time([a, b]) == [b, a]
