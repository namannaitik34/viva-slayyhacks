"""Pydantic models: LLM structured outputs and the session state persisted in SQLite."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# LLM structured outputs
# ---------------------------------------------------------------------------


class Reference(BaseModel):
    index: int = Field(description="1-based position in the reference list")
    raw: str = Field(description="The reference exactly as written in the document")
    title: Optional[str] = None
    authors: list[str] = Field(default_factory=list, description="Family names, in order")
    year: Optional[int] = None
    venue: Optional[str] = None
    doi: Optional[str] = None


class Claim(BaseModel):
    id: int
    text: str = Field(description="The claim, quoted verbatim from the document")
    reference_indexes: list[int] = Field(
        default_factory=list, description="Reference list indexes cited for this claim"
    )


class Extraction(BaseModel):
    title: Optional[str] = None
    thesis: str = Field(description="One-sentence statement of the document's central argument")
    claims: list[Claim] = Field(description="Up to 12 key factual claims that cite sources")
    references: list[Reference]


class SupportJudgment(BaseModel):
    verdict: Literal["supports", "partially_supports", "does_not_support", "cannot_assess"]
    confidence: Literal["low", "medium", "high"]
    rationale: str = Field(description="One or two sentences, quoting the abstract where possible")


class PlannedQuestion(BaseModel):
    id: int
    kind: Literal["explain", "justify", "apply", "defend", "source"]
    question: str
    anchor_quote: str = Field(description="Verbatim passage from the document the question is about")
    look_for: list[str] = Field(
        description="2-4 concrete things a student who truly understands would mention (hidden from student)"
    )


class VivaPlan(BaseModel):
    questions: list[PlannedQuestion]


class FollowUpDecision(BaseModel):
    action: Literal["follow_up", "next"]
    follow_up: Optional[str] = Field(
        default=None, description="A single probing follow-up question, when action is follow_up"
    )
    reason: str


class QuestionGrade(BaseModel):
    question_id: int
    score: int = Field(ge=0, le=3, description="0 none, 1 surface, 2 solid, 3 deep understanding")
    evidence_quotes: list[str] = Field(
        description="Verbatim excerpts from the student's answer that justify the score"
    )
    strengths: str
    gaps: str
    confidence: Literal["low", "medium", "high"]


class GradeSheet(BaseModel):
    grades: list[QuestionGrade]
    overall_summary: str = Field(description="3-4 sentences for the teacher, neutral and non-accusatory")
    suggested_next_steps: list[str] = Field(description="Supportive next steps for the student")


# ---------------------------------------------------------------------------
# Deterministic results + session state
# ---------------------------------------------------------------------------

CitationStatus = Literal["verified", "metadata_mismatch", "not_found", "unverifiable"]


class CitationCheck(BaseModel):
    reference: Reference
    status: CitationStatus
    matched_title: Optional[str] = None
    matched_year: Optional[int] = None
    matched_doi: Optional[str] = None
    source: Optional[Literal["doi", "crossref", "openalex"]] = None
    title_similarity: Optional[float] = None
    notes: list[str] = Field(default_factory=list)
    abstract: Optional[str] = None


class ClaimCheck(BaseModel):
    claim: Claim
    judgments: list[dict] = Field(default_factory=list)  # [{reference_index, verdict, confidence, rationale}]


class GuardFinding(BaseModel):
    kind: Literal["instruction_to_ai", "hidden_characters", "grade_manipulation"]
    excerpt: str


class Turn(BaseModel):
    question_id: int
    prompt: str
    is_follow_up: bool = False
    answer: Optional[str] = None
    seconds: Optional[float] = None
    pasted: bool = False


class Session(BaseModel):
    id: str
    created_at: float
    source_name: str
    assignment: Optional[str] = None
    text: str  # redacted text: the only version ever stored or sent to the LLM
    redactions: dict[str, int] = Field(default_factory=dict)
    guard: list[GuardFinding] = Field(default_factory=list)
    sample_id: Optional[str] = None
    persona: Optional[str] = None  # demo only: which recorded student is replayed
    demo: bool = False
    extraction: Optional[Extraction] = None
    citations: list[CitationCheck] = Field(default_factory=list)
    claims: list[ClaimCheck] = Field(default_factory=list)
    plan: Optional[VivaPlan] = None
    turns: list[Turn] = Field(default_factory=list)
    grades: Optional[GradeSheet] = None
    stage: Literal["created", "audited", "viva", "viva_done", "reported"] = "created"
