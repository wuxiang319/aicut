"""Offline tests for the effect presets and transition types (no Shotcut needed)."""

import re

import pytest

from aicut_agent import effects

# MLT keyframe string: "pos=value; pos=value" with pos a frame (0, -1) or a time (:0.6, :-0.6)
_KEY = re.compile(r"^(-?\d+|:-?\d+(\.\d+)?)[~|]?=")


@pytest.mark.parametrize("name", sorted(effects.PRESETS))
@pytest.mark.parametrize("intensity", [0.0, 0.6, 1.0])
def test_presets_build(name, intensity):
    specs = effects.build(name, intensity)
    assert specs, name
    for spec in specs:
        assert isinstance(spec["id"], str) and spec["id"]
        for key, value in spec["properties"].items():
            assert isinstance(key, str)
            assert isinstance(value, (int, float, str))
            if isinstance(value, str) and "=" in value:
                for part in value.split(";"):
                    assert _KEY.match(part.strip()), (name, key, value)


def test_intensity_scales_and_clamps():
    weak = effects.build("glitch", 0.0)[0]["properties"]
    strong = effects.build("glitch", 1.0)[0]["properties"]
    assert float(strong["0"]) > float(weak["0"])
    assert effects.build("glitch", 5.0) == effects.build("glitch", 1.0)


def test_motion_keyframes():
    rect = effects.build("ken_burns_in", 0.6)[0]["properties"]["transition.rect"]
    assert rect.startswith("0=0%/0%:100%x100%") and "-1=" in rect
    slide = effects.build("slide_in_left", 0.6, 0.8)[0]["properties"]["transition.rect"]
    assert slide == "0=-100%/0%:100%x100%; :0.8=0%/0%:100%x100%"
    out = effects.build("slide_out_right", 0.6, 0.5)[0]["properties"]["transition.rect"]
    assert out.startswith(":-0.5=0%/0%:100%x100%")
    # pans stay inside the zoomed frame: x/y between -2z and 0
    for name in ("pan_left", "pan_right", "pan_up", "pan_down"):
        rect = effects.build(name, 1.0)[0]["properties"]["transition.rect"]
        for x, y in re.findall(r"=(-?[\d.]+)%/(-?[\d.]+)%", rect):
            assert -20.01 <= float(x) <= 0.01 and -20.01 <= float(y) <= 0.01, (name, rect)


def test_transitions():
    assert effects.transition_resource("dissolve") == ""
    assert effects.transition_resource("clock_top") == "%luma22.pgm"
    lumas = {v[1] for k, v in effects.TRANSITIONS.items() if k != "dissolve"}
    assert lumas == {f"%luma{i:02d}.pgm" for i in range(1, 23)}
    assert effects.transition_resource("random") in lumas
    with pytest.raises(KeyError):
        effects.transition_resource("nope")


def test_catalog_lists_everything():
    cat = effects.catalog()
    names = {e["effect"] for group in ("looks", "motions", "accents") for e in cat[group]}
    assert names == set(effects.PRESETS)
    assert any(t["type"] == "random" for t in cat["transitions"])
