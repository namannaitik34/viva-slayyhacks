"""Viva web app: FastAPI routes + single-page UI."""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from . import guard, pipeline
from .citations import CitationVerifier
from .config import settings
from .llm import LLM, LLMError, get_llm
from .parsing import ParseError, extract_text, normalize
from .redact import redact
from .samples import SAMPLES, persona_answer, sample_text
from .schemas import Session
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
HERE = Path(__file__).resolve().parent


class State:
    llm: LLM
    verifier: CitationVerifier
    store: Store


state = State()


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.llm = get_llm()
    state.verifier = CitationVerifier()
    state.store = Store(settings.db_path)
    yield
    await state.verifier.aclose()


app = FastAPI(title="Viva", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")


# --- simple per-IP sliding-window limit on endpoints that call the LLM -------
_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(request: Request) -> None:
    ip = request.headers.get("x-forwarded-for", request.client.host if request.client else "?").split(",")[0]
    now = time.time()
    q = _hits[ip]
    while q and now - q[0] > 3600:
        q.popleft()
    if len(q) >= settings.rate_limit_per_hour:
        raise HTTPException(429, "Too many requests from your network. Please try again later.")
    q.append(now)


def load(sid: str) -> Session:
    s = state.store.get(sid)
    if s is None:
        raise HTTPException(404, "Session not found.")
    return s


def view(s: Session) -> dict:
    """What the browser sees. Hidden rubric points (look_for) are never sent."""
    turn = pipeline.current_turn(s)
    demo_answer = None
    if turn and s.demo and s.sample_id and s.persona:
        attempt = sum(1 for t in s.turns if t.question_id == turn.question_id) - 1
        demo_answer = persona_answer(s.sample_id, s.persona, turn.question_id, attempt)
    questions = [{"id": q.id, "kind": q.kind} for q in s.plan.questions] if s.plan else []
    return {
        "id": s.id,
        "stage": s.stage,
        "demo": s.demo,
        "source_name": s.source_name,
        "persona": s.persona,
        "word_count": len(s.text.split()),
        "redactions": s.redactions,
        "guard": [g.model_dump() for g in s.guard],
        "extraction": s.extraction.model_dump() if s.extraction else None,
        "citations": [c.model_dump(exclude={"abstract"}) | {"has_abstract": bool(c.abstract)} for c in s.citations],
        "claims": [c.model_dump() for c in s.claims],
        "questions": questions,
        "turns": [t.model_dump() for t in s.turns],
        "current": turn.model_dump() if turn else None,
        "demo_answer": demo_answer,
        "grades": s.grades.model_dump() if s.grades else None,
        "anchors": {q.id: q.anchor_quote for q in s.plan.questions} if s.plan else {},
        "report": pipeline.build_report(s),
    }


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return templates.TemplateResponse(
        request, "index.html", {"demo": settings.demo, "samples": SAMPLES, "model": settings.model}
    )


@app.get("/healthz")
async def healthz():
    return {"ok": True, "demo": settings.demo, "llm": state.llm.name}


@app.get("/api/samples")
async def samples():
    return {k: {"title": v["title"], "personas": v["personas"]} for k, v in SAMPLES.items()}


@app.post("/api/sessions")
async def create_session(
    file: Optional[UploadFile] = File(None),
    text: Optional[str] = Form(None),
    sample_id: Optional[str] = Form(None),
    persona: Optional[str] = Form(None),
    assignment: Optional[str] = Form(None),
    student_name: Optional[str] = Form(None),
):
    if sample_id:
        if sample_id not in SAMPLES:
            raise HTTPException(400, "Unknown sample.")
        raw, name = sample_text(sample_id), SAMPLES[sample_id]["title"]
        assignment = assignment or SAMPLES[sample_id]["assignment"]
        if persona and persona not in SAMPLES[sample_id]["personas"]:
            raise HTTPException(400, "Unknown persona.")
    elif file is not None and file.filename:
        if settings.demo:
            raise HTTPException(400, "Demo mode only analyses the sample essay (no API key configured).")
        data = await file.read(settings.max_upload_bytes + 1)
        if len(data) > settings.max_upload_bytes:
            raise HTTPException(413, "File too large (max 5 MB).")
        try:
            raw = extract_text(file.filename, data)
        except ParseError as exc:
            raise HTTPException(400, str(exc)) from exc
        name = Path(file.filename).name[:120]
    elif text and text.strip():
        if settings.demo:
            raise HTTPException(400, "Demo mode only analyses the sample essay (no API key configured).")
        raw, name = normalize(text), "Pasted text"
        if len(raw) < 200:
            raise HTTPException(400, "Please paste at least a few paragraphs.")
    else:
        raise HTTPException(400, "Upload a file, paste text, or choose a sample.")

    if len(raw) > settings.max_chars:
        raise HTTPException(413, f"Document too long (max {settings.max_chars:,} characters).")

    redacted, counts = redact(raw, student_name)
    findings = guard.scan(redacted)  # scan after redaction so excerpts carry no PII
    clean = guard.strip_hidden(redacted)
    s = Session(
        id=uuid.uuid4().hex,
        created_at=time.time(),
        source_name=name,
        assignment=(assignment or "").strip()[:2000] or None,
        text=clean,
        redactions=counts,
        guard=findings,
        sample_id=sample_id,
        persona=(persona or "strong") if (sample_id and settings.demo) else None,
        demo=settings.demo,
    )
    state.store.save(s)
    return view(s)


@app.get("/api/sessions/{sid}")
async def get_session(sid: str):
    return view(load(sid))


async def _run(coro):
    try:
        return await coro
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/sessions/{sid}/audit", dependencies=[Depends(rate_limit)])
async def run_audit(sid: str):
    s = load(sid)
    s = await _run(pipeline.audit(s, state.llm, state.verifier))
    state.store.save(s)
    return view(s)


@app.post("/api/sessions/{sid}/viva/start", dependencies=[Depends(rate_limit)])
async def viva_start(sid: str):
    s = load(sid)
    if s.plan is None:
        s = await _run(pipeline.start_viva(s, state.llm))
        state.store.save(s)
    return view(s)


class AnswerIn(BaseModel):
    answer: str = Field(max_length=4000)
    seconds: Optional[float] = Field(default=None, ge=0, le=36000)
    pasted: bool = False


@app.post("/api/sessions/{sid}/viva/answer", dependencies=[Depends(rate_limit)])
async def viva_answer(sid: str, body: AnswerIn):
    s = load(sid)
    if pipeline.current_turn(s) is None:
        raise HTTPException(409, "There is no open question.")
    s = await _run(pipeline.submit_answer(s, state.llm, body.answer, body.seconds, body.pasted))
    state.store.save(s)
    return view(s)


@app.post("/api/sessions/{sid}/report", dependencies=[Depends(rate_limit)])
async def report(sid: str):
    s = load(sid)
    if s.stage not in ("viva_done", "reported"):
        raise HTTPException(409, "Finish the viva first.")
    if s.grades is None:
        s = await _run(pipeline.grade(s, state.llm))
        state.store.save(s)
    return view(s)
