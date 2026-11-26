"""Viewer comprehension test: can someone who has not seen the film follow the story from the narration alone?

The other checks of the commentary flow look at form (every must-tell event is mentioned, the anchors resolve, the
picture matches the line). None of them asks whether the narration, read as a whole, makes the story clear. This one
does, by simulating the viewer:

1. A question set is made from the *film's* material (transcript, picture descriptions, event chain), never from the
   narration, so the questions do not depend on how the narration happens to be worded. They are cached next to the
   work files: a later, better narration of the same film is graded on the same questions and the scores compare.
2. An examinee that only gets the narration text answers them. It must cite the narration lines that support each
   answer, and say "未提及" when the text does not say.
3. A grader compares each answer with the reference answer (and checks that the cited lines really support it).
4. A separate pass reads the narration as a first-time viewer and marks where it gets lost.

Output (report["comprehension"]) is a score, the failed questions with the lines cited, wrong-but-confident answers
("misunderstood": worse than not knowing) and the confusion points. It only reports; it changes nothing.

Command line (re-grades a finished run from its work folder, no video needed):
    python -m aicut_agent.commentary.comprehension <work folder> [--srt other.srt] [--runs 3] [--controls]
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import re
import statistics
from pathlib import Path
from typing import Any

log = logging.getLogger("aicut.commentary.comprehension")

VERSION = 3
CATEGORIES = {
    "identity": "身份与关系",
    "outcome": "谁的结局/下场",
    "motive": "动机",
    "mechanism": "世界规则/机制",
    "twist": "反转与真相的依据",
    "sequence": "事件先后与因果",
    "structure": "叙事结构（谁在讲、哪段是回忆/录音/现在）",
    "probe": "人工追加",
}
DEFAULT_QUESTIONS = 20
OVERMAKE = 1.6       # questions made per question kept: the ones a blind guess answers are dropped
LISTEN_CHUNK = 45    # narration lines per piece for the listener
NOTES_CHARS = 2200   # the listener's memory
MAX_CONFUSION = 12
OK_AT = 1.5          # mean score (0..2) from which a question counts as understood
PARTIAL_AT = 0.5


# --- narration text ---------------------------------------------------------------------------------------------

_CUE_TIME = re.compile(r"^\d{2}:\d{2}:\d{2}[,.]\d{3}\s*-->")


def narration_from_srt(text: str) -> list[str]:
    """Cue texts of an SRT file, in order (one entry per cue)."""
    out: list[str] = []
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").strip()):
        rows = [r.strip() for r in block.split("\n") if r.strip()]
        if rows and rows[0].isdigit():
            rows = rows[1:]
        if rows and _CUE_TIME.match(rows[0]):
            rows = rows[1:]
        line = " ".join(rows).strip()
        if line:
            out.append(line)
    return out


def events_from_ledger_text(text: str) -> list[str]:
    """Event sentences of a story ledger text (story.txt): used as the 'ceiling' control narration."""
    out = []
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|", 3)]
        if len(parts) == 4 and parts[3]:
            out.append(parts[3])
    return out


def numbered(lines: list[str]) -> str:
    return "\n".join(f"[{k + 1}] {t}" for k, t in enumerate(lines)) if lines else "（没有解说文字）"


# --- scoring (pure) ---------------------------------------------------------------------------------------------

def run_score(questions: list[dict[str, Any]], graded: dict[str, dict[str, Any]]) -> float:
    """Weighted share of the points: 2 points per question times its weight. 0..1."""
    total = sum(max(1, int(q.get("weight") or 1)) for q in questions)
    if not total:
        return 0.0
    got = sum(max(1, int(q.get("weight") or 1)) * float((graded.get(q["id"]) or {}).get("score", 0)) / 2
              for q in questions)
    return got / total


def aggregate(questions: list[dict[str, Any]], runs: list[dict[str, dict[str, Any]]],
              answers: list[dict[str, dict[str, Any]]]) -> dict[str, Any]:
    """Combines one or more graded runs into the report: score, per category, failures and misunderstandings."""
    scores = [run_score(questions, r) for r in runs]
    by_cat: dict[str, dict[str, Any]] = {}
    failed: list[dict[str, Any]] = []
    misunderstood: list[str] = []
    unsupported: list[str] = []   # answered with more than the narration says (inference passed off as fact)
    ok = partial = bad = 0
    for q in questions:
        per = [r.get(q["id"]) or {} for r in runs]
        mean = statistics.fmean(float(p.get("score", 0)) for p in per)
        wrong = sum(1 for p in per if p.get("misunderstood")) * 2 > len(per)
        if sum(1 for p in per if p.get("unsupported")) * 2 > len(per):
            unsupported.append(q["id"])
        c = by_cat.setdefault(q.get("category", "probe"), {"n": 0, "points": 0.0, "weight": 0})
        w = max(1, int(q.get("weight") or 1))
        c["n"] += 1
        c["points"] += w * mean / 2
        c["weight"] += w
        if mean >= OK_AT:
            ok += 1
            continue
        if mean >= PARTIAL_AT:
            partial += 1
        else:
            bad += 1
        if wrong:
            misunderstood.append(q["id"])
        first = next((a.get(q["id"]) for a in answers if a.get(q["id"])), {}) or {}
        why = next((p.get("why") for p in per if p.get("why")), "")
        failed.append({"id": q["id"], "category": q.get("category", ""), "weight": w, "question": q["question"],
                       "reference": q["answer"], "answer": first.get("answer", ""),
                       "evidence_lines": first.get("evidence", []), "score": round(mean, 2),
                       "misunderstood": wrong, "why": why})
    return {
        "score": round(statistics.fmean(scores), 3) if scores else 0.0,
        "score_range": [round(min(scores), 3), round(max(scores), 3)] if scores else [0.0, 0.0],
        "runs": len(runs),
        "questions": len(questions),
        "understood": ok, "partial": partial, "not_understood": bad,
        "misunderstood": misunderstood, "unsupported": unsupported,
        "by_category": {k: {"n": v["n"], "score": round(v["points"] / v["weight"], 3) if v["weight"] else 0.0}
                        for k, v in by_cat.items()},
        "failed": sorted(failed, key=lambda f: (-f["weight"], f["id"])),
    }


def audit(questions: list[dict[str, Any]], answers: dict[str, dict[str, Any]],
          graded: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Every question with the answer given and the grade, passed or not: the grader is a model too, and a person can
    only trust the score after reading a sample of these."""
    out = []
    for q in questions:
        a, g = answers.get(q["id"]) or {}, graded.get(q["id"]) or {}
        out.append({"id": q["id"], "answer": a.get("answer", ""), "confidence": a.get("confidence", ""),
                    "evidence_lines": a.get("evidence", []), "score": g.get("score", 0),
                    "misunderstood": bool(g.get("misunderstood")), "unsupported": bool(g.get("unsupported")),
                    "why": g.get("why", "")})
    return out


def summary_line(res: dict[str, Any]) -> str:
    if not res or not res.get("questions"):
        return ""
    wrong = len(res.get("misunderstood") or [])
    conf = len(res.get("confusion") or [])
    lis = res.get("listener") or {}
    return (f"观众理解测试：{res['questions']} 题，通读文字得分 {res['score'] * 100:.0f}%（看懂 {res['understood']}、部分 "
            f"{res['partial']}、没看懂 {res['not_understood']}）"
            + (f"；听一遍只记笔记得分 {lis['score'] * 100:.0f}%" if lis else "")
            + f"；答错 {wrong} 题；{conf} 处容易让观众困惑。\n")


# --- model calls ------------------------------------------------------------------------------------------------

def _clean_questions(raw: Any, limit: int) -> list[dict[str, Any]]:
    items = raw.get("questions") if isinstance(raw, dict) else raw
    out: list[dict[str, Any]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        q, a = str(it.get("question") or "").strip(), str(it.get("answer") or "").strip()
        points = [str(x).strip() for x in (it.get("points") or []) if str(x).strip()][:4]
        if not q or not (a or points):
            continue
        cat = str(it.get("category") or "").strip()
        try:
            weight = max(1, min(3, int(it.get("weight") or 2)))
        except (TypeError, ValueError):
            weight = 2
        out.append({"id": f"Q{len(out) + 1:02d}", "category": cat if cat in CATEGORIES else "sequence",
                    "question": q, "answer": a or "；".join(points), "points": points or [a],
                    "evidence": str(it.get("evidence") or ""), "weight": weight})
        if len(out) >= limit:
            break
    return out


async def make_questions(writer, material: str, ledger_text: str, cast: str, n: int = DEFAULT_QUESTIONS
                         ) -> list[dict[str, Any]]:
    cats = "、".join(f"{k}（{v}）" for k, v in CATEGORIES.items() if k != "probe")
    user = f"""下面是一部影片的原片资料：按场景整理的台词转写（台词是语音识别的，人名写法可能不统一，以人物表为准），
“[画面 V012 · 18 秒]”开头的行是没有台词的段落里画面上发生的事；后面还附有整理好的事件链。
{('人物表（题目里用这里的中文名称呼人物）：' + cast) if cast else ''}

任务：出 {n} 道“理解测验题”。一个没看过原片、只听过这部片解说的观众，答得出这些题，才算真正看懂了剧情。
要求：
1. 题型类别（category）：{cats}。每类至少 2 题（片中没有该类内容的除外）。重点放在主线和真相上：
   谁是谁、为什么这样做、规则怎么起作用、真相是什么、结局如何。不要考细节（衣服颜色、车型、台词原话）。
2. 难度：要出能区分“看懂了”和“只是听过一遍”的题。每题的答案要依赖片中某个具体的事实或一步推理，
   不能靠常识和题干猜出来；题干里不要透露答案的线索（不要写“他想借此对谁做什么”这种半句答案）。
   至少一半的题要把两个以上的事实连起来（谁因为什么做了什么，结果如何；某个证据为什么推翻了某个说法）。
3. 叙事结构（structure）：如果片子是多人讲述、闪回、录音、现在线与回忆线交错，至少出 3 题问
   “某段讲述/录音是谁在讲、讲的是谁的事、发生在什么时候（现在还是过去）”，以及某个人在片中的下场分别是什么。
4. 每道题要能单独看懂：用人物表里的名字称呼人物；不要出“片中有没有提到……”这类题。
5. 只出原片资料里有明确答案的题，不要靠推测出题（资料里没有说死的事，不要当成标准答案）。
   answer ≤ 60 字；points 把答案拆成 1~3 个独立的要点（每个 ≤ 25 字，都是资料里明确的事实），阅卷时逐点核对，全部答到才是满分。
   evidence 写依据的事件编号或时间。
6. weight 1~3：主线、真相、结局的题 3，推进剧情的题 2，次要的题 1。

原片资料：
{material}

事件链：
{ledger_text}

输出 JSON：{{"questions": [{{"id": "Q01", "category": "identity", "question": "…", "answer": "…",
"points": ["要点一", "要点二"], "evidence": "E012 / 21:15", "weight": 3}}]}}"""
    raw = await writer.ask_json("你是影视剧情理解测验的出题人。只输出 JSON。", user, temperature=0.3, think="@other")
    return _clean_questions(raw, n)


async def answer_questions(writer, lines: list[str], questions: list[dict[str, Any]], *, guess: bool = False,
                           notes: str | None = None) -> dict[str, dict[str, Any]]:
    """The examinee: only the narration text. guess=True is the blank control (answer from the question alone).
    notes: the listener's notes instead of the narration (see listen())."""
    qs = "\n".join(f"{q['id']}. {q['question']}" for q in questions)
    if notes is not None:
        rule = ("1. 你只有这份笔记，没有原文，也不能回头听。笔记里没写、需要你推测或用常识补全的，answer 写“未提及”，不要猜；"
                "不要用你对这部片的任何记忆。\n2. evidence 写空列表。\n3. confidence：笔记里写得明确写 sure，有推测成分写 guess，没写写 unknown。")
        user = f"""你刚听完一部你没看过的影片的解说，下面是你边听边记的笔记。请只凭笔记回答问题。

笔记：
{notes}

问题：
{qs}

{rule}
输出 JSON：{{"answers": [{{"id": "Q01", "answer": "…", "evidence": [], "confidence": "sure"}}]}}"""
        raw = await writer.ask_json("你是影视解说的观众。只输出 JSON。", user, temperature=0.0)
        return _parse_answers(raw)
    if guess:
        rule = ("没有解说文字。请只根据问题本身和你的常识，给出你认为最可能的答案（猜也要答）。"
                "evidence 写空列表，confidence 写 guess。")
        who = "你要回答一些关于某部影片剧情的问题。"
    else:
        rule = ("1. 只能依据解说文字作答。文字里没有明确交代、需要你推测或用常识补全的，answer 写“未提及”，不要猜；"
                "不要用你对这部片的任何记忆。\n"
                "2. evidence 写支撑答案的解说编号（1~4 个整数）。\n"
                "3. confidence：解说里说得明确写 sure，有一定推测成分写 guess，没说写 unknown。")
        who = "你是一位认真的观众，只凭下面这份解说文字理解一部你没看过的影片，然后回答问题。"
    user = f"""{who}

解说文字（每行前面是编号）：
{numbered(lines)}

问题：
{qs}

{rule}
输出 JSON：{{"answers": [{{"id": "Q01", "answer": "…", "evidence": [12, 13], "confidence": "sure"}}]}}"""
    raw = await writer.ask_json("你是影视解说的观众。只输出 JSON。", user, temperature=0.0)
    return _parse_answers(raw)


def _parse_answers(raw: Any) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for a in (raw.get("answers") if isinstance(raw, dict) else raw) or []:
        if isinstance(a, dict) and a.get("id"):
            ev = [int(x) for x in (a.get("evidence") or []) if str(x).lstrip("-").isdigit()]
            out[str(a["id"])] = {"answer": str(a.get("answer") or "").strip(), "evidence": ev,
                                 "confidence": str(a.get("confidence") or "")}
    return out


async def listen(writer, lines: list[str], chunk: int = LISTEN_CHUNK, notes_chars: int = NOTES_CHARS) -> str:
    """A listener with a limited memory: the narration comes in pieces, the listener may only keep a short note
    between pieces and cannot go back. A text-reading model has the whole narration in front of it and forgives
    what a viewer hears once at speech pace and forgets; this is the stricter reading of 'did the viewer follow'."""
    notes = ""
    for i in range(0, len(lines), chunk):
        part = lines[i:i + chunk]
        body = "\n".join(f"[{i + k + 1}] {t}" for k, t in enumerate(part))
        user = f"""你正在第一次听一段影片解说，没看过片，不能回头重听。你的记忆有限：只能靠一份不超过 {notes_chars} 字的笔记，
记住到目前为止你弄明白的东西。

你现有的笔记：
{notes or '（空）'}

刚听到的一段解说：
{body}

请在现有笔记的基础上更新（不是重写）：前面记下的人物、身份关系和关键事件要保留，除非后面的内容推翻了它；
新增这一段里的人物、关键事件和因果，以及正在讲谁的故事（现在/回忆/某人的录音）。
没听懂的地方单独写一条“不明白：……”，不要自己编。笔记超长时，先丢掉次要的细节，不要丢人物和主线。
输出 JSON：{{"notes": "…"}}"""
        raw = await writer.ask_json("你是影视解说的观众。只输出 JSON。", user, temperature=0.0)
        got = str(raw.get("notes") or "").strip() if isinstance(raw, dict) else ""
        notes = got[:notes_chars * 2] or notes
    return notes


async def grade_answers(writer, lines: list[str], questions: list[dict[str, Any]],
                        answers: dict[str, dict[str, Any]], *, check_evidence: bool = True
                        ) -> dict[str, dict[str, Any]]:
    rows = []
    for q in questions:
        a = answers.get(q["id"]) or {}
        pts = "\n".join(f"      ({k + 1}) {p}" for k, p in enumerate(q.get("points") or [q["answer"]]))
        row = (f"{q['id']}｜问题：{q['question']}\n   要点：\n{pts}\n   考生答案：{a.get('answer') or '（没答）'}")
        if check_evidence:
            cited = "；".join(f"[{k}] {lines[k - 1]}" for k in (a.get("evidence") or []) if 1 <= k <= len(lines)) or "（无）"
            row += f"\n   考生引用的解说：{cited}"
        rows.append(row)
    support = ("unsupported：考生答案里有关键断言，在他引用的解说文字里找不到明确依据（是靠“五人”“一整排”这类笼统说法推测、"
               "或靠常识补出来的，解说里并没有明确说）时为 true；" if check_evidence else "")
    user = f"""你是阅卷人。逐题、逐要点核对“考生答案”是否明确答到了每个要点。
- hits：按要点顺序给 true/false。措辞不同、人名写法不同都没关系；但只答了个大概、含糊带过、答成了别的事、答“未提及”，都算 false。
- misunderstood：考生给出了与要点矛盾的具体说法（不是“未提及”）时为 true。
- {support}其余情况为 false。
- why：一句话说明哪些要点没答到或为什么不算数（全对写空串）。

{chr(10).join(rows)}

输出 JSON：{{"results": [{{"id": "Q01", "hits": [true, false], "misunderstood": false, "unsupported": false, "why": ""}}]}}"""
    raw = await writer.ask_json("你是严格而公平的阅卷人。只输出 JSON。", user, temperature=0.0, think="@other")
    by_id = {q["id"]: q for q in questions}
    out: dict[str, dict[str, Any]] = {}
    for r in (raw.get("results") if isinstance(raw, dict) else raw) or []:
        if isinstance(r, dict) and r.get("id") in by_id:
            out[str(r["id"])] = grade_of(by_id[r["id"]], r)
    return out


def grade_of(q: dict[str, Any], r: dict[str, Any]) -> dict[str, Any]:
    """Score of one question from the grader's per-point hits (the arithmetic is not left to the model):
    every point = 2, some = 1, none = 0; an answer the cited lines do not support is capped at 1."""
    n = len(q.get("points") or [q["answer"]])
    if isinstance(r.get("hits"), list):
        hit = sum(1 for h in r["hits"][:n] if h is True)
        score = 2 if hit >= n else 1 if hit > 0 else 0
    else:  # a grader that gave a score only
        try:
            score = max(0, min(2, int(r.get("score", 0))))
        except (TypeError, ValueError):
            score = 0
    unsupported = bool(r.get("unsupported"))
    if unsupported:
        score = min(score, 1)
    return {"score": score, "misunderstood": bool(r.get("misunderstood")), "unsupported": unsupported,
            "why": str(r.get("why") or "")}


async def find_confusion(writer, lines: list[str], known: str = "", limit: int | None = None) -> list[dict[str, Any]]:
    """known: what this viewer already knows from outside the text (the earlier episodes of a series); what it covers is not
    a confusion. limit: how many points at most (default MAX_CONFUSION)."""
    if not lines:
        return []
    cap = limit or MAX_CONFUSION
    known_part = (f"\n这位观众已经知道的（来自前面看过的内容，不算看不懂）：{known}\n" if known else "")
    user = f"""你是第一次听这段影片解说的观众，没看过片。请从头到尾通读，标出让你开始困惑的地方（最多 {cap} 处，最严重的在前）。
困惑的类型（kind）：
- unknown_person：某个人物突然出现，没交代他是谁、和别人什么关系
- pronoun：代词或称呼（“他”“那个青年”“对方”）指不清是谁
- jump：时间线、地点或讲述层次（现在/回忆/某人的录音）突然切换，没有任何提示
- undefined：用到了没解释的设定、术语或事物
- causal_gap：前后因果跳了一步，看不出为什么
- motive_gap：人物突然做了某个决定或改变了态度，看不出他为什么这么做、图什么
- contradiction：前后说法矛盾
只标真正会让观众迷路的地方；纯画面描写、氛围句不算。{known_part}

解说文字：
{numbered(lines)}

输出 JSON：{{"points": [{{"line": 12, "kind": "unknown_person", "what": "一句话说明哪里看不懂"}}]}}"""
    raw = await writer.ask_json("你是影视解说的观众。只输出 JSON。", user, temperature=0.0)
    out = []
    for p in (raw.get("points") if isinstance(raw, dict) else raw) or []:
        if isinstance(p, dict) and str(p.get("line", "")).isdigit():
            k = int(p["line"])
            out.append({"line": k, "text": lines[k - 1] if 1 <= k <= len(lines) else "",
                        "kind": str(p.get("kind") or ""), "what": str(p.get("what") or "")})
    return out[:cap]


# --- the whole test ---------------------------------------------------------------------------------------------

def questions_key(material: str, n: int) -> str:
    """Only the film's material and the number of questions: the event chain and the cast text are rewritten by the
    model on every run, and a key that followed them would give every run its own questions (scores could not compare)."""
    return hashlib.sha1("\n".join((str(VERSION), material, str(n))).encode("utf-8")).hexdigest()[:16]


async def drop_leaky(writer, questions: list[dict[str, Any]], keep: int) -> list[dict[str, Any]]:
    """Questions a blind guess already answers (common sense, a leading question) say nothing about the narration.
    They are dropped; the rest keep their blind score in 'blank' and are renumbered. Never returns fewer than half
    of 'keep' (the least guessable ones stay if the model made mostly easy questions)."""
    guess = await answer_questions(writer, [], questions, guess=True)
    graded = await grade_answers(writer, [], questions, guess, check_evidence=False)
    for q in questions:
        q["blank"] = int((graded.get(q["id"]) or {}).get("score", 0))
    kept = [q for q in questions if q["blank"] < 2]
    if len(kept) < max(2, keep // 2):
        kept = sorted(questions, key=lambda q: q["blank"])[:max(2, keep // 2)]
    kept = sorted(kept, key=lambda q: (q["blank"], -int(q.get("weight") or 1)))[:keep]
    kept.sort(key=lambda q: q["id"])
    return [{**q, "id": f"Q{k + 1:02d}"} for k, q in enumerate(kept)]


async def questions_for(writer, material: str, ledger_text: str, cast: str, n: int = DEFAULT_QUESTIONS,
                        cache_path: Path | None = None, probes: list[dict[str, Any]] | None = None
                        ) -> list[dict[str, Any]]:
    """The question set of a film: made once from the film's material and cached, so every later narration of the
    film is graded on the same questions. Probes are questions the user wrote (same shape: question, answer)."""
    key = questions_key(material, n)
    qs: list[dict[str, Any]] | None = None
    if cache_path is not None and cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if data.get("key") == key:
                qs = data["questions"]
        except (OSError, ValueError, KeyError):
            qs = None
    if qs is None:
        made = await make_questions(writer, material, ledger_text, cast, int(n * OVERMAKE + 0.5))
        qs = await drop_leaky(writer, made, n) if made else []
        if qs and cache_path is not None:
            cache_path.write_text(json.dumps({"key": key, "questions": qs, "made": len(made)}, ensure_ascii=False,
                                             indent=1), encoding="utf-8")
    out = list(qs)
    for p in probes or []:
        if isinstance(p, dict) and p.get("question") and p.get("answer"):
            out.append({"id": f"P{sum(1 for x in out if x['id'].startswith('P')) + 1:02d}", "category": "probe",
                        "question": str(p["question"]), "answer": str(p["answer"]),
                        "points": [str(x) for x in (p.get("points") or [p["answer"]])],
                        "evidence": str(p.get("evidence") or ""), "weight": int(p.get("weight") or 3)})
    return out


async def evaluate(writer, lines: list[str], questions: list[dict[str, Any]], *, runs: int = 1,
                   confusion: bool = True, listener: bool = False) -> dict[str, Any]:
    """Grades one narration (list of lines) on a question set.
    'score' = a model that has the whole text in front of it (can the story be understood from this text at all).
    listener=True adds res['listener']: a model that hears it once and keeps short notes. EXPERIMENTAL, off by default:
    its notes drift towards the last pieces (on the first film it scored 13% where the text reading scored 79%, and
    the notes had dropped the early plot), so the number says more about the note-taking than about the narration."""
    answered: list[dict[str, dict[str, Any]]] = []
    graded: list[dict[str, dict[str, Any]]] = []
    for _ in range(max(1, runs)):
        a = await answer_questions(writer, lines, questions)
        answered.append(a)
        graded.append(await grade_answers(writer, lines, questions, a))
    res = aggregate(questions, graded, answered)
    res.update({"version": VERSION, "narration_lines": len(lines), "narration_chars": sum(len(x) for x in lines),
                "model": getattr(writer, "model", ""), "audit": audit(questions, answered[0], graded[0])})
    if listener and lines:
        notes = await listen(writer, lines)
        l_ans = await answer_questions(writer, lines, questions, notes=notes)
        l_gr = await grade_answers(writer, lines, questions, l_ans, check_evidence=False)
        agg = aggregate(questions, [l_gr], [l_ans])
        res["listener"] = {k: agg[k] for k in ("score", "understood", "partial", "not_understood", "misunderstood",
                                                "by_category", "failed")}
        res["listener"]["notes"] = notes
        res["listener"]["audit"] = audit(questions, l_ans, l_gr)
    res["confusion"] = await find_confusion(writer, lines) if confusion else []
    return res


async def evaluate_controls(writer, questions: list[dict[str, Any]], ceiling_lines: list[str]) -> dict[str, Any]:
    """Checks the test itself. blank: the examinee gets no narration and has to guess (a high score means the questions
    can be answered from common sense or memory of the film). ceiling: it gets the film's own material, which holds
    the answers (a low score means the questions or the grader are broken)."""
    out: dict[str, Any] = {}
    a = await answer_questions(writer, [], questions, guess=True)
    g = await grade_answers(writer, [], questions, a)
    out["blank"] = round(run_score(questions, g), 3)
    if ceiling_lines:
        res = await evaluate(writer, ceiling_lines, questions, runs=1, confusion=False, listener=False)
        out["ceiling"] = res["score"]
    return out


async def check_pipeline_run(writer, lines: list[str], material: str, ledger_text: str, cast: str,
                             work: Path, probes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """What the commentary pipeline calls at the end of a run (never raises: the film is already made)."""
    try:
        extra = probes
        pfile = work / "comprehension_probes.json"
        if extra is None and pfile.exists():
            extra = json.loads(pfile.read_text(encoding="utf-8"))
        qs = await questions_for(writer, material, ledger_text, cast, DEFAULT_QUESTIONS,
                                 work / "comprehension_questions.json", extra)
        if not qs:
            return {"error": "没有生成出测验题"}
        return await evaluate(writer, lines, qs)
    except Exception as e:  # noqa: BLE001 - a report field, not a reason to fail the run
        log.warning("comprehension check failed: %s", e)
        return {"error": str(e)[:300]}


# --- command line -----------------------------------------------------------------------------------------------

def _cast_text(work: Path) -> str:
    try:
        d = json.loads((work / "dossier.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return "；".join(f"{c.get('name')}（{c.get('orig', '')}）{c.get('note', '')}"
                    for c in d.get("characters", []) if isinstance(c, dict) and c.get("name"))


def _print(res: dict[str, Any]) -> None:
    print(f"得分 {res['score'] * 100:.0f}%  范围 {res['score_range']}  题数 {res['questions']}  "
          f"看懂 {res['understood']} / 部分 {res['partial']} / 没看懂 {res['not_understood']}  "
          f"答错 {len(res['misunderstood'])}")
    for k, v in res["by_category"].items():
        print(f"  {CATEGORIES.get(k, k)}: {v['score'] * 100:.0f}%（{v['n']} 题）")
    lis = res.get("listener")
    if lis:
        print(f"听一遍只记笔记：得分 {lis['score'] * 100:.0f}%  看懂 {lis['understood']} / 部分 {lis['partial']} / "
              f"没看懂 {lis['not_understood']}  答错 {len(lis['misunderstood'])}")
        for f in lis["failed"]:
            print(f"  - {f['id']} [{CATEGORIES.get(f['category'], f['category'])}] w{f['weight']} {f['score']}分 {f['question']}")
    for f in res["failed"]:
        flag = "【答错】" if f["misunderstood"] else ""
        print(f"- {f['id']} [{CATEGORIES.get(f['category'], f['category'])}] w{f['weight']} {f['score']}分 {flag}{f['question']}")
        print(f"    参考：{f['reference']}\n    考生：{f['answer']}\n    扣分：{f['why']}")
    if res.get("confusion"):
        print("困惑点：")
        for c in res["confusion"]:
            print(f"  [{c['line']}] {c['kind']}: {c['what']}  <{c['text']}>")


async def _main(a: argparse.Namespace) -> int:
    from ..config import Config
    from .writer import Writer

    work = Path(a.work)
    scenes = (work / "scenes.txt").read_text(encoding="utf-8")
    ledger = (work / "story.txt").read_text(encoding="utf-8") if (work / "story.txt").exists() else ""
    srt = Path(a.srt) if a.srt else work / "commentary.srt"
    lines = narration_from_srt(srt.read_text(encoding="utf-8"))
    writer = Writer(Config())
    probes = json.loads(Path(a.probes).read_text(encoding="utf-8")) if a.probes else None
    pfile = work / "comprehension_probes.json"
    if probes is None and pfile.exists():
        probes = json.loads(pfile.read_text(encoding="utf-8"))
    qs = await questions_for(writer, scenes, ledger, _cast_text(work), a.questions,
                             work / "comprehension_questions.json", probes)
    print(f"{len(qs)} 道题，解说 {len(lines)} 行（{srt.name}），模型 {writer.model}")
    res = await evaluate(writer, lines, qs, runs=a.runs, listener=a.listener)
    if a.controls:
        # the ceiling is the film's own material (where the questions come from): a low score there is the test's fault
        res["controls"] = await evaluate_controls(writer, qs, [x for x in scenes.splitlines() if x.strip()])
    _print(res)
    if a.controls:
        print("对照：", res["controls"])
    out = Path(a.out) if a.out else work / f"comprehension_{srt.stem}.json"
    out.write_text(json.dumps({**res, "question_set": qs}, ensure_ascii=False, indent=1), encoding="utf-8")
    print("结果已保存：", out)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Viewer comprehension test of a finished commentary")
    ap.add_argument("work", help="the <film>.aicut解说 folder")
    ap.add_argument("--srt", default="", help="narration to grade (default: commentary.srt in the folder)")
    ap.add_argument("--runs", type=int, default=1, help="answer + grade this many times (repeatability)")
    ap.add_argument("--questions", type=int, default=DEFAULT_QUESTIONS)
    ap.add_argument("--probes", default="", help="JSON list of {question, answer, weight?} written by hand")
    ap.add_argument("--controls", action="store_true", help="also run the blank and ceiling controls")
    ap.add_argument("--listener", action="store_true", help="experimental: also grade a note-taking one-pass listener")
    ap.add_argument("--out", default="")
    return asyncio.run(_main(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
