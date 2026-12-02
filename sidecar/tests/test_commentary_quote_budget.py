"""The number of quotes (原声插句) and of scenes that play by themselves follows how long the commentary really is.

Episodes 1 to 6 of a series asked for 8 minutes and came out at 14 to 17 (the story has to be told): every one of them had
16 quotes, the number of 8 minutes (2 a minute), and 28 / 19 / 16 good quotes of episodes 2 / 5 / 6 were turned away
"超出原声名额". And every one had one scene that plays by itself (about one in seven minutes of the 8)."""
import re

import pytest

from aicut_agent.commentary import pipeline as P
from aicut_agent.commentary import playscene as PS
from aicut_agent.commentary import tuning
from aicut_agent.config import Config


def narr(i, chars=20, act=1):
    return P.Unit(id=f"u_{i:03d}", kind="narr", act=act, text="字" * chars, anchor="x")


def quote(i, at, priority="normal"):
    return P.Unit(id=f"q_{i:03d}", kind="quote", act=1, text="台词", anchor="y", priority=priority, match_start=at, quote_end=at + 3.0)


SEGMENTS = [{"start": float(t), "end": float(t) + 4.0, "avg_logprob": -0.2, "no_speech_prob": 0.0} for t in range(0, 4000, 5)]


# ---------------------------------------------------------------------------------------------- the budget

def test_the_budget_is_two_a_minute_of_the_real_length():
    assert P.max_quotes_for(8) == 16                   # what every episode had
    assert P.max_quotes_for(14.2) == 28 and P.max_quotes_for(17.2) == 34
    assert P.max_quotes_for(2) == 10                   # a floor for a very short one
    assert P.max_quotes_for(45) == 60 and P.max_quotes_for(120) == P.QUOTES_CEILING
    assert P.max_quotes_for(14.2, 1.0) == 14 and P.max_quotes_for(14.2, 3.0) == 43


def test_the_length_is_estimated_from_the_lines_the_voice_has_to_speak():
    rate = 22.0
    cps = P._cps(rate)
    units = [narr(i) for i in range(150)] + [quote(i, 100.0 * i) for i in range(5)]          # the quotes are not counted
    est = P.estimate_minutes(units, None, rate)
    assert est == pytest.approx(150 * (20 / cps + 0.25) / 60)
    assert 10 < est < 10.5                                                                      # 150 lines of 20 characters
    play = [{"start": 100.0, "end": 140.0}, {"start": 300.0, "end": 320.0}]
    assert P.estimate_minutes(units, play, rate) == pytest.approx(est + 60 / 60)               # a scene that plays by itself: its seconds
    played = P.Unit(id="p", kind="quote", act=1, text="", anchor="", play=True)
    assert P.estimate_minutes(units + [played], None, rate) == pytest.approx(est)
    assert P.estimate_minutes([], None, rate) == 0.0


def test_punctuation_is_not_spoken():
    u = P.Unit(id="u", kind="narr", act=1, text="好，好。好！好？", anchor="")
    assert P.estimate_minutes([u], None, 22.0) == pytest.approx((4 / P._cps(22.0) + 0.25) / 60)


def test_the_gate_lets_through_what_the_budget_allows():
    """40 good quotes, 25 seconds apart, with narration between them."""
    units = []
    for i in range(40):
        units += [narr(i), quote(i, 25.0 * i + 10)]
    for minutes, expect in ((8, 16), (14.2, 28), (17.2, 34), (40, 40)):
        kept, notes = P._gate_quotes(list(units), SEGMENTS, P.max_quotes_for(minutes))
        assert sum(1 for u in kept if u.kind == "quote") == expect
        assert sum(1 for n in notes if "超出原声名额" in n) == 40 - expect


def test_the_other_checks_still_apply_with_a_bigger_budget():
    units = [narr(0), quote(1, 10.0), narr(2), quote(3, 12.0), narr(4), quote(5, 40.0), quote(6, 60.0)]
    units += [P.Unit(id="q_long", kind="quote", act=1, text="x", anchor="", match_start=100.0, quote_end=130.0)]       # 30 s: too long
    kept, notes = P._gate_quotes(units, SEGMENTS, 60)
    ids = [u.id for u in kept if u.kind == "quote"]
    assert "q_003" not in ids                                       # 2 s from the one before: too close in the film
    assert "q_006" not in ids                                       # right after q_005 with no narration between
    assert "q_long" not in ids and ids == ["q_001", "q_005"]


# ---------------------------------------------------------------------------------------------- the scenes that play by themselves

def test_scenes_that_play_by_themselves_follow_the_length_too():
    assert PS.count_for(8, None) == 1 and PS.count_for(14.2, None) == 2 and PS.count_for(21, None) == 3
    assert PS.count_for(30, None) == 4 and PS.count_for(4, None) == 0
    assert PS.count_for(21, 1) == 1 and PS.count_for(8, 0) == 0          # a number set by the user wins


def ledger_event(i, scene, importance):
    return {"id": f"E{i:03d}", "scene": scene, "importance": importance, "start": 60.0 * i, "end": 60.0 * i + 20, "text": "事件"}


def acts_for(n_scenes=40, lines=40):
    ids = [f"S{i:03d}" for i in range(n_scenes)]
    q = n_scenes // 4
    return ids, [{"act": k + 1, "first_scene": ids[k * q], "last_scene": ids[(k + 1) * q - 1], "lines": lines} for k in range(4)]


def test_what_the_story_needs_is_worked_out_before_the_scenes_are_chosen():
    ids, acts = acts_for()
    ledger = [ledger_event(i, ids[i % 40], 3 if i % 2 == 0 else 2) for i in range(400)]
    base = P._needs_minutes(acts, [], 22.0)
    assert base == pytest.approx(160 * (28 / P._cps(22.0) + 0.25) / 60)
    raised = P._raise_acts(acts, ledger, ids, set())
    assert raised == 4 and all(a["lines"] > 40 for a in acts)             # 200 must-tell events and 200 ordinary ones in 4 acts of 40 lines
    longer = P._needs_minutes(acts, [], 22.0)
    assert longer > base * 1.5
    # the plan is what it was: the same function the planner calls
    again = acts_for()[1]
    assert P._raise_acts(again, ledger, ids, set()) == raised and again == acts
    # scenes that play by themselves take their events out of the lines
    _, third = acts_for()
    P._raise_acts(third, ledger, ids, {e["id"] for e in ledger if e["importance"] >= 3})
    assert P._needs_minutes(third, [], 22.0) < longer


def test_a_story_that_needs_more_than_asked_gets_more_scenes():
    ids, acts = acts_for()
    ledger = [ledger_event(i, ids[i % 40], 3 if i % 2 == 0 else 2) for i in range(400)]
    P._raise_acts(acts, ledger, ids, set())
    long_min = P._needs_minutes(acts, [], 22.0) * P.NEEDS_TO_ACTUAL
    assert long_min > 14                                              # the story needs far more than the 8 asked for
    assert PS.count_for(8, None) == 1 and PS.count_for(max(8, long_min), None) >= 2


# ---------------------------------------------------------------------------------------------- the setting

def test_the_setting_is_read_and_kept_in_range(tmp_path):
    c = Config(tmp_path / "config.toml")
    assert c.get("commentary", "quote_per_min") == 2 and tuning.ratio(c, "quote_per_min", 2.0, 0.5, 6.0) == 2.0
    c.update({"commentary": {"quote_per_min": 3.5}})
    assert tuning.ratio(c, "quote_per_min", 2.0, 0.5, 6.0) == 3.5 and P._settings({}, c)["quote_per_min"] == 3.5
    c.update({"commentary": {"quote_per_min": 40}})
    assert tuning.ratio(c, "quote_per_min", 2.0, 0.5, 6.0) == 6.0
    c.update({"commentary": {"quote_per_min": 0.1}})
    assert tuning.ratio(c, "quote_per_min", 2.0, 0.5, 6.0) == 0.5
    assert tuning.ratio(None, "quote_per_min", 2.0, 0.5, 6.0) == 2.0
    c._data["commentary"]["quote_per_min"] = "abc"
    assert tuning.ratio(c, "quote_per_min", 2.0, 0.5, 6.0) == 2.0


def test_the_pipeline_uses_the_real_length_for_both():
    import inspect
    src = inspect.getsource(P.make_commentary.__wrapped__)
    assert "estimate_minutes(units, play" in src and 'max_quotes_for(max(target_min, est_min), s["quote_per_min"])' in src
    assert 'report["quote_budget"]' in src
    assert "PS.count_for(max(asked_min, long_min), s[\"play_scenes\"])" in src and "_raise_acts(plan0" in src
    assert re.search(r"max_quotes_for\(target_min\)", src) is None                    # the old way is gone


def test_no_name_in_the_run_hides_an_imported_function():
    """`probe = ...` in make_commentary made every other `probe(...)` of the function fail with "cannot access local variable
    'probe'": every episode of the series failed at once. A name that the function assigns must not also be a name it imports
    (or a module-level function it calls)."""
    import ast
    import inspect
    import textwrap

    for fn in (P.make_commentary.__wrapped__,):
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
        node = tree.body[0]
        assigned = {t.id for n in ast.walk(node) for t in (getattr(n, "targets", []) or []) if isinstance(t, ast.Name)}
        assigned |= {n.target.id for n in ast.walk(node) if isinstance(n, (ast.AnnAssign, ast.AugAssign)) and isinstance(n.target, ast.Name)}
        assigned |= {n.target.id for n in ast.walk(node) if isinstance(n, (ast.For, ast.AsyncFor)) and isinstance(n.target, ast.Name)}
        module_names = {k for k, v in vars(P).items() if callable(v) and not k.startswith("_")} | {k for k in vars(P) if k.startswith("_") and callable(vars(P)[k])}
        clash = {n for n in assigned & module_names if n not in {a.arg for a in node.args.args}}
        called_as_global = {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
        assert not (clash & called_as_global), f"assigned in {fn.__name__} and also called as a module-level function: {sorted(clash & called_as_global)}"
