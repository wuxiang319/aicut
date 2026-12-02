"""The two defects of the E07 commentary (docs: aicut/issues/2026-12-02-e07-climax-skip-and-narration-repeats.md), run on the files
of that run. Skipped on a machine that does not have them."""
import asyncio
import glob
import json
import os

import pytest

from aicut_agent.commentary import coverage as C
from aicut_agent.commentary import repeats as R
from aicut_agent.commentary.pipeline import Unit

FOLDER = next((d for d in glob.glob(r"C:\WuXiang\Dev\OpenMontage\downloads\Trinity (2026)\*S01E07*") if os.path.isdir(d)), None)
pytestmark = pytest.mark.skipif(FOLDER is None or not os.path.exists(os.path.join(FOLDER, "report.json")),
                                reason="the E07 working folder is not on this machine")


def load(name):
    with open(os.path.join(FOLDER, name), encoding="utf-8") as f:
        return json.load(f)


def units():
    fields = set(Unit.__dataclass_fields__)
    return [Unit(**{k: v for k, v in u.items() if k in fields}) for u in load("report.json")["units"]]


def test_the_torpedo_stretch_of_e07_is_found_not_shown():
    report, us = load("report.json"), units()
    ledger, visuals = load("story.json")["value"], load("visual_gaps_named.json")
    items = C.must_show(visuals, ledger, 0.0, 2011.6, [tuple(x) for x in report.get("excluded") or []], us)
    left = {x["id"]: x for x in C.unseen(items, C.windows(us))}
    assert "V033" in left and left["V033"]["events"] == ["E118"]
    assert left["V033"]["from"] > 1716.0 and left["V033"]["to"] >= 1721.0       # what the film showed of V033 ended at 1716.4
    assert len(left) <= C.MAX_ADDED


def test_the_repeats_of_e07_that_are_the_same_words_go_and_the_rest_is_left_to_the_model():
    us = units()
    left, res = asyncio.run(R.sweep(None, us, ask=False))
    gone = {x["id"]: x["like"] for x in res["dropped"]}
    assert gone["u_047"] == "q_049"          # "六枚鱼雷正在逼近" said by the narrator and by the film
    assert gone["u_093"] == "u_091"          # the souvenir of the Michigan, one event told twice
    assert not any(x["role"] in ("hook", "outro") for x in res["dropped"])
    narr = sum(1 for u in us if u.kind == "narr")
    assert len(res["dropped"]) <= 0.08 * narr
    asked = R.to_ask([p for p in R.pairs(us) if not p["hard"]])
    assert 0 < len(asked) <= R.MAX_ASKED
