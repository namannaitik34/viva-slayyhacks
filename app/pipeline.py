"""Orchestration: audit -> viva -> grading -> report. Pure functions over a Session."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from rapidfuzz import fuzz

from . import prompts
from .citations import CitationVerifier
from .config import settings
from .llm import LLM
from .schemas import (
    ClaimCheck,
    QuestionGrade,
    Extraction,
    FollowUpDecision,
    GradeSheet,
    Session,
    SupportJudgment,
    Turn,
    VivaPlan,
)


def _doc(session: Session) -> str:
    assignment = f"<assignment>\n{session.assignment}\n</assignment>\n\n" if session.assignment else ""
    return f"{assignment}<document>\n{session.text}\n</document>"


def _ctx(session: Session, **extra: Any) -> dict[str, Any]:
    return {"sample_id": session.sample_id, "persona": session.persona, **extra}


# ---------------------------------------------------------------------------
# 1. Audit: extraction + citation verification + claim support
# ---------------------------------------------------------------------------


async def audit(session: Session, llm: LLM, verifier: CitationVerifier) -> Session:
    extraction = await llm.parse(
        "extract", system=prompts.EXTRACT, user=_doc(session), schema=Extraction, effort="low", ctx=_ctx(session)
    )
    extraction.references = extraction.references[: settings.max_references]
    session.extraction = extraction
    session.citations = await verifier.verify_all(extraction.references)

    by_index = {c.reference.index: c for c in session.citations}
    jobs = []
    for claim in extraction.claims:
        for ri in claim.reference_indexes:
            check = by_index.get(ri)
            if check and check.status == "verified" and check.abstract:
                jobs.append((claim, ri, check))

    async def judge(claim, ri, check):
        user = (
            f"<claim>\n{claim.text}\n</claim>\n\n"
            f"<cited_work title=\"{check.matched_title}\" year=\"{check.matched_year}\">\n{check.abstract}\n</cited_work>"
        )
        j = await llm.parse(
            "support", system=prompts.SUPPORT, user=user, schema=SupportJudgment, effort="low",
            ctx=_ctx(session, claim_id=claim.id, reference_index=ri),
        )
        return claim.id, ri, j

    results = await asyncio.gather(*(judge(*j) for j in jobs))
    claim_checks = {c.id: ClaimCheck(claim=c) for c in extraction.claims}
    for cid, ri, j in results:
        claim_checks[cid].judgments.append({"reference_index": ri, **j.model_dump()})
    session.claims = list(claim_checks.values())
    session.stage = "audited"
    return session


# ---------------------------------------------------------------------------
# 2. Viva
# ---------------------------------------------------------------------------


async def start_viva(session: Session, llm: LLM) -> Session:
    plan = await llm.parse(
        "plan", system=prompts.PLAN, user=_doc(session) + f"\n\nWrite {settings.num_questions} questions.",
        schema=VivaPlan, effort="medium", ctx=_ctx(session),
    )
    plan.questions = plan.questions[: settings.num_questions]
    for i, q in enumerate(plan.questions, start=1):
        q.id = i
    session.plan = plan
    session.turns = [Turn(question_id=plan.questions[0].id, prompt=plan.questions[0].question)]
    session.stage = "viva"
    return session


def current_turn(session: Session) -> Turn | None:
    if session.turns and session.turns[-1].answer is None:
        return session.turns[-1]
    return None


async def submit_answer(
    session: Session, llm: LLM, answer: str, seconds: float | None, pasted: bool
) -> Session:
    turn = current_turn(session)
    if turn is None or session.plan is None:
        raise ValueError("No open question.")
    turn.answer = answer.strip()[:4000]
    turn.seconds = seconds
    turn.pasted = pasted

    q = next(q for q in session.plan.questions if q.id == turn.question_id)
    already = any(t.is_follow_up for t in session.turns if t.question_id == q.id)

    decision = FollowUpDecision(action="next", reason="")
    if not already and len(turn.answer) > 0:
        transcript = "\n".join(
            f"Q: {t.prompt}\nA: {t.answer}" for t in session.turns if t.question_id == q.id
        )
        decision = await llm.parse(
            "followup", system=prompts.FOLLOWUP,
            user=(
                f"<anchor>\n{q.anchor_quote}\n</anchor>\n<good_answer_covers>\n- " + "\n- ".join(q.look_for)
                + f"\n</good_answer_covers>\n<exchange>\n{transcript}\n</exchange>"
            ),
            schema=FollowUpDecision, effort="low", ctx=_ctx(session, question_id=q.id, already_followed_up=already),
        )

    if decision.action == "follow_up" and decision.follow_up and not already:
        session.turns.append(Turn(question_id=q.id, prompt=decision.follow_up, is_follow_up=True))
        return session

    ids = [x.id for x in session.plan.questions]
    nxt = ids.index(q.id) + 1
    if nxt < len(ids):
        nq = session.plan.questions[nxt]
        session.turns.append(Turn(question_id=nq.id, prompt=nq.question))
    else:
        session.stage = "viva_done"
    return session


# ---------------------------------------------------------------------------
# 3. Grading + validation
# ---------------------------------------------------------------------------


def _quote_in(quote: str, haystack: str) -> bool:
    q = re.sub(r"\s+", " ", quote.strip().strip('"“”').lower())
    h = re.sub(r"\s+", " ", haystack.lower())
    if not q:
        return False
    return q in h or fuzz.partial_ratio(q, h) >= 90


async def grade(session: Session, llm: LLM) -> Session:
    assert session.plan is not None
    blocks = []
    for q in session.plan.questions:
        exch = "\n".join(
            f"{'Follow-up' if t.is_follow_up else 'Question'}: {t.prompt}\nStudent: {t.answer or '(no answer)'}"
            for t in session.turns if t.question_id == q.id
        )
        blocks.append(
            f"<item question_id=\"{q.id}\" kind=\"{q.kind}\">\n<anchor>{q.anchor_quote}</anchor>\n"
            f"<expected>\n- " + "\n- ".join(q.look_for) + f"\n</expected>\n<exchange>\n{exch}\n</exchange>\n</item>"
        )
    user = _doc(session) + "\n\n<viva>\n" + "\n".join(blocks) + "\n</viva>"
    sheet = await llm.parse("grade", system=prompts.GRADE, user=user, schema=GradeSheet, effort="high",
                            ctx=_ctx(session))
    planned = [q.id for q in session.plan.questions]
    missing = set(planned) - {g.question_id for g in sheet.grades}
    if missing:
        # The model occasionally grades only some items: ask once more and fill the gaps.
        retry = await llm.parse(
            "grade", system=prompts.GRADE,
            user=user + f"\n\nGrade every item. Question ids: {', '.join(map(str, planned))}.",
            schema=GradeSheet, effort="high", ctx=_ctx(session),
        )
        sheet.grades += [g for g in retry.grades if g.question_id in missing]
    session.grades = validate_grades(session, sheet)
    session.stage = "reported"
    return session


def validate_grades(session: Session, sheet: GradeSheet) -> GradeSheet:
    """Enforce the evidence rule: a positive score needs quotes that really occur
    in the student's answers; otherwise confidence drops to low (needs human review)."""
    answers = {qid: " ".join(t.answer or "" for t in session.turns if t.question_id == qid) for qid in
               {t.question_id for t in session.turns}}
    order = [q.id for q in (session.plan.questions if session.plan else [])]
    planned = set(order)
    kept = []
    seen: set[int] = set()
    for g in sheet.grades:
        if g.question_id not in planned or g.question_id in seen:
            continue
        seen.add(g.question_id)
        text = answers.get(g.question_id, "")
        if not text.strip():
            g.score, g.evidence_quotes, g.confidence = 0, [], "high"
        else:
            real = [qt for qt in g.evidence_quotes if _quote_in(qt, text)]
            if g.score > 0 and not real:
                g.confidence = "low"
                g.gaps = (g.gaps + " [Validator: no verifiable quote supported this score - needs human review.]").strip()
            g.evidence_quotes = real
        kept.append(g)
    # Never drop a question silently: anything still ungraded is flagged for the teacher.
    for qid in order:
        if qid not in seen:
            kept.append(QuestionGrade(
                question_id=qid, score=0, evidence_quotes=[], strengths="",
                gaps="Not assessed by the AI. A teacher needs to review this answer.", confidence="low"))
    kept.sort(key=lambda g: order.index(g.question_id))
    sheet.grades = kept
    return sheet


# ---------------------------------------------------------------------------
# 4. Report
# ---------------------------------------------------------------------------

LEVELS = [(0.75, "Strong understanding"), (0.5, "Developing understanding"), (0.25, "Limited understanding"),
          (0.0, "Little evidence of understanding")]


def build_report(session: Session) -> dict[str, Any]:
    cit = session.citations
    counts = {s: sum(1 for c in cit if c.status == s) for s in ("verified", "metadata_mismatch", "not_found", "unverifiable")}
    support = [j for c in session.claims for j in c.judgments]
    support_counts = {v: sum(1 for j in support if j["verdict"] == v)
                      for v in ("supports", "partially_supports", "does_not_support", "cannot_assess")}

    report: dict[str, Any] = {
        "citations": {"total": len(cit), **counts},
        "claim_support": {"checked": len(support), **support_counts},
        "guard": [g.model_dump() for g in session.guard],
        "redactions": session.redactions,
        "demo": session.demo,
    }

    if session.grades and session.plan:
        grades = session.grades.grades
        max_pts = 3 * len(session.plan.questions)
        pts = sum(g.score for g in grades)
        ratio = pts / max_pts if max_pts else 0
        level = next(label for th, label in LEVELS if ratio >= th)
        low_conf = [g.question_id for g in grades if g.confidence == "low"]
        answered = [t for t in session.turns if t.answer is not None]
        report["understanding"] = {
            "points": pts, "max_points": max_pts, "ratio": round(ratio, 2), "level": level,
            "needs_review": bool(low_conf) or ratio < 0.5, "low_confidence_questions": low_conf,
        }
        report["process"] = {
            "answers": len(answered),
            "follow_ups": sum(1 for t in session.turns if t.is_follow_up),
            "pasted_answers": sum(1 for t in answered if t.pasted),
            "median_seconds": _median([t.seconds for t in answered if t.seconds is not None]),
        }
    return report


def _median(xs: list[float]) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    n = len(xs)
    return round(xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2, 1)
