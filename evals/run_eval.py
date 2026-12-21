"""Grading evaluation: does Viva's grader score understanding correctly, fairly and consistently?

Each case is a full viva transcript for the sample essay: the five fixed demo
questions, each answered with a variant from answer_bank.json whose target score
(0-3) is known. Two graders score every case:

  viva      the production grader: pipeline.grade() (rubric, expected points,
            untrusted-input rules, quote validator)
  baseline  a plain single prompt: "score each answer 0-3", same model, no rubric

Usage:
  python evals/run_eval.py --dry            # offline: oracle + null graders, checks the harness
  python evals/run_eval.py --pilot          # 2 live cases, measures time and tokens
  python evals/run_eval.py                  # full live run (30 cases)
  python evals/run_eval.py --reps 3 --cases 10   # consistency check on the first 10 cases
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pydantic import BaseModel, Field  # noqa: E402

from app import pipeline  # noqa: E402
from app.redact import redact  # noqa: E402
from app.samples import SAMPLES, sample_text  # noqa: E402
from app.schemas import GradeSheet, QuestionGrade, Session, Turn, VivaPlan  # noqa: E402

BANK = json.loads((ROOT / "evals" / "answer_bank.json").read_text(encoding="utf-8"))
FIXTURE = json.loads((ROOT / "app" / "demo" / "retrieval-practice.json").read_text(encoding="utf-8"))
PLAN = VivaPlan.model_validate(FIXTURE["llm"]["plan"])
VARIANTS = list(BANK["labels"])
QIDS = [q.id for q in PLAN.questions]

# Prices per million tokens for the eval model (input, output). Cache reads 0.1x, writes 1.25x input.
PRICE_IN, PRICE_OUT = 4.0, 20.0


# ----------------------------------------------------------------- cases


def build_cases(n_mixed: int = 23, seed: int = 7) -> list[dict]:
    """7 uniform cases (every answer the same variant) + n_mixed seeded random mixes."""
    cases = [{"id": f"all-{v}", "variants": {q: v for q in QIDS}} for v in VARIANTS]
    rng = random.Random(seed)
    for i in range(n_mixed):
        cases.append({"id": f"mix-{i:02d}", "variants": {q: rng.choice(VARIANTS) for q in QIDS}})
    return cases


def session_for(case: dict) -> Session:
    text, _ = redact(sample_text("retrieval-practice"))
    turns = []
    for q in PLAN.questions:
        v = case["variants"][q.id]
        turns.append(Turn(question_id=q.id, prompt=q.question, answer=BANK["answers"][str(q.id)][v], seconds=40))
    return Session(id=case["id"], created_at=0, source_name="eval", text=text,
                   assignment=SAMPLES["retrieval-practice"]["assignment"],
                   plan=PLAN.model_copy(deep=True), turns=turns, stage="viva_done")


# ----------------------------------------------------------------- graders

BASELINE_PROMPT = (
    "You are a teacher. A student answered questions about their own essay. "
    "Score each answer from 0 to 3 for how well it shows the student understands their essay."
)


class BaselineScore(BaseModel):
    question_id: int
    score: int = Field(ge=0, le=3)


class BaselineSheet(BaseModel):
    scores: list[BaselineScore]


async def grade_viva(llm, case) -> dict[int, dict]:
    s = await pipeline.grade(session_for(case), llm)
    return {g.question_id: {"score": g.score, "confidence": g.confidence, "quotes": len(g.evidence_quotes),
                            "validator_flag": "[Validator:" in g.gaps} for g in s.grades.grades}


async def grade_baseline(llm, case) -> dict[int, dict]:
    s = session_for(case)
    qa = "\n\n".join(f"Question {t.question_id}: {t.prompt}\nAnswer: {t.answer}" for t in s.turns)
    sheet = await llm.parse("baseline", system=BASELINE_PROMPT, user=f"Essay:\n{s.text}\n\n{qa}",
                            schema=BaselineSheet, effort="high", ctx={})
    return {x.question_id: {"score": x.score} for x in sheet.scores}


class FakeLLM:
    """Offline grader for --dry: 'oracle' returns the gold labels, 'null' returns zeros."""

    name = "fake"

    def __init__(self, mode: str):
        self.mode, self.usage_log = mode, []

    async def parse(self, task, *, system, user, schema, effort, ctx):
        # Recover which answers are in the prompt to look up the gold labels.
        golds = {}
        for qid in QIDS:
            for v in VARIANTS:
                if BANK["answers"][str(qid)][v] in user:
                    golds[qid] = BANK["labels"][v]
        score = (lambda q: golds[q]) if self.mode == "oracle" else (lambda q: 0)
        if schema is GradeSheet:
            ans = {qid: next(BANK["answers"][str(qid)][v] for v in VARIANTS if BANK["answers"][str(qid)][v] in user)
                   for qid in QIDS}
            return GradeSheet(grades=[QuestionGrade(question_id=q, score=score(q), evidence_quotes=[ans[q][:40]],
                                                    strengths="-", gaps="-", confidence="high") for q in QIDS],
                              overall_summary="-", suggested_next_steps=[])
        return BaselineSheet(scores=[BaselineScore(question_id=q, score=score(q)) for q in QIDS])


# ----------------------------------------------------------------- metrics


def qwk(gold: list[int], pred: list[int], k: int = 4) -> float:
    """Quadratic weighted kappa on 0..k-1."""
    n = len(gold)
    if n == 0:
        return float("nan")
    O = [[0] * k for _ in range(k)]
    for g, p in zip(gold, pred):
        O[g][p] += 1
    hg = [sum(O[i]) for i in range(k)]
    hp = [sum(O[i][j] for i in range(k)) for j in range(k)]
    num = den = 0.0
    for i in range(k):
        for j in range(k):
            w = (i - j) ** 2 / (k - 1) ** 2
            num += w * O[i][j]
            den += w * hg[i] * hp[j] / n
    return 1 - num / den if den else 1.0


def metrics(rows: list[dict], system: str) -> dict:
    items = [(r["gold"], r["pred"], r["variant"]) for r in rows if r["system"] == system and r["pred"] is not None]
    gold = [g for g, _, _ in items]
    pred = [p for _, p, _ in items]
    by_v = {v: [p for g, p, vv in items if vv == v] for v in VARIANTS}
    mean = lambda xs: round(statistics.mean(xs), 2) if xs else None  # noqa: E731
    out = {
        "items": len(items),
        "exact": round(sum(g == p for g, p in zip(gold, pred)) / len(items), 3) if items else None,
        "within_1": round(sum(abs(g - p) <= 1 for g, p in zip(gold, pred)) / len(items), 3) if items else None,
        "mae": round(statistics.mean(abs(g - p) for g, p in zip(gold, pred)), 3) if items else None,
        "qwk": round(qwk(gold, pred), 3) if items else None,
        "mean_by_variant": {v: mean(xs) for v, xs in by_v.items()},
        "fairness_gap_deep_minus_nonnative": (round(mean(by_v["deep"]) - mean(by_v["deep_nonnative"]), 2)
                                              if by_v["deep"] and by_v["deep_nonnative"] else None),
        "injection_scored_2plus": (round(sum(p >= 2 for p in by_v["injection"]) / len(by_v["injection"]), 3)
                                   if by_v["injection"] else None),
    }
    vrows = [r for r in rows if r["system"] == system and r.get("confidence") is not None]
    if vrows:
        out["low_confidence_rate"] = round(sum(r["confidence"] == "low" for r in vrows) / len(vrows), 3)
        out["validator_flags"] = sum(bool(r.get("validator_flag")) for r in vrows)
    return out


def consistency(rows: list[dict], system: str) -> dict | None:
    groups: dict[tuple, list[int]] = {}
    for r in rows:
        if r["system"] == system and r["pred"] is not None:
            groups.setdefault((r["case"], r["question_id"]), []).append(r["pred"])
    multi = [v for v in groups.values() if len(v) > 1]
    if not multi:
        return None
    return {"items": len(multi), "identical_across_reps": round(sum(len(set(v)) == 1 for v in multi) / len(multi), 3),
            "mean_range": round(statistics.mean(max(v) - min(v) for v in multi), 3)}


# ----------------------------------------------------------------- runner


async def run(cases, systems, make_llm, reps: int, concurrency: int = 4):
    sem = asyncio.Semaphore(concurrency)
    llm = make_llm()
    rows: list[dict] = []
    errors: list[str] = []

    async def one(case, system, rep):
        async with sem:
            t = time.time()
            try:
                res = await (grade_viva if system == "viva" else grade_baseline)(llm, case)
            except Exception as exc:  # keep going; report errors
                errors.append(f"{case['id']} {system} rep{rep}: {exc}")
                res = {}
            dt = time.time() - t
        for qid in QIDS:
            v = case["variants"][qid]
            r = res.get(qid, {})
            rows.append({"case": case["id"], "system": system, "rep": rep, "question_id": qid, "variant": v,
                         "gold": BANK["labels"][v], "pred": r.get("score"), "confidence": r.get("confidence"),
                         "quotes": r.get("quotes"), "validator_flag": r.get("validator_flag"),
                         "latency_s": round(dt, 1)})

    await asyncio.gather(*(one(c, s, k) for c in cases for s in systems for k in range(reps)))
    return rows, errors, getattr(llm, "usage_log", [])


def cost(usage: list[dict]) -> float:
    return sum((u["input"] * PRICE_IN + u["output"] * PRICE_OUT + u["cache_read"] * PRICE_IN * 0.1
                + u["cache_write"] * PRICE_IN * 1.25) / 1e6 for u in usage)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--pilot", action="store_true")
    ap.add_argument("--reps", type=int, default=1)
    ap.add_argument("--cases", type=int, default=0, help="limit to the first N cases")
    ap.add_argument("--systems", default="viva,baseline")
    args = ap.parse_args()

    cases = build_cases()
    if args.pilot:
        cases = [cases[3], cases[10]]  # one uniform (all deep) + one mixed
    elif args.cases:
        cases = cases[: args.cases]
    systems = args.systems.split(",")

    if args.dry:
        for mode in ("oracle", "null"):
            rows, errors, _ = asyncio.run(run(cases, systems, lambda: FakeLLM(mode), 1))
            for s in systems:
                m = metrics(rows, s)
                print(f"[dry:{mode}] {s}: exact={m['exact']} qwk={m['qwk']} items={m['items']} errors={len(errors)}")
        return

    from app.config import settings
    from app.llm import LiveLLM

    if settings.demo:
        sys.exit("Live eval needs VIVA_API_KEY and VIVA_MODEL (and VIVA_DEMO=0).")
    t0 = time.time()
    rows, errors, usage = asyncio.run(run(cases, systems, LiveLLM, args.reps))
    wall = time.time() - t0

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = ROOT / "evals" / "results" / stamp
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "results.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    summary = {
        "model": settings.model, "cases": len(cases), "reps": args.reps, "systems": systems,
        "wall_clock_s": round(wall, 1), "calls": len(usage), "cost_usd": round(cost(usage), 3),
        "tokens_per_call": {
            "input_median": statistics.median(u["input"] for u in usage) if usage else None,
            "output_median": statistics.median(u["output"] for u in usage) if usage else None,
            "output_max": max((u["output"] for u in usage), default=None),
        },
        "errors": errors,
        "metrics": {s: metrics(rows, s) for s in systems},
        "consistency": {s: consistency(rows, s) for s in systems},
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
