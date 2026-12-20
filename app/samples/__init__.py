"""Bundled sample essays (used by demo mode and the 'try a sample' button)."""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

SAMPLES = {
    "retrieval-practice": {
        "title": "Retrieval practice vs re-reading (education essay, 5 references)",
        "file": "retrieval-practice.txt",
        "assignment": "Write a 600-word argumentative essay on an evidence-based study strategy. Cite at least 4 sources.",
        "personas": {
            "strong": "Student who wrote and understands the essay",
            "weak": "Student who can't explain the essay's reasoning",
        },
    },
}


def sample_text(sample_id: str) -> str:
    return (HERE / SAMPLES[sample_id]["file"]).read_text(encoding="utf-8")


def persona_answer(sample_id: str, persona: str, question_id: int, attempt: int) -> str | None:
    """The recorded answer a demo persona gives to question_id (attempt 0 = first, 1 = follow-up)."""
    path = HERE.parent / "demo" / f"{sample_id}.json"
    if not path.exists():
        return None
    answers = json.loads(path.read_text(encoding="utf-8"))["answers"].get(persona, {})
    seq = answers.get(str(question_id), [])
    return seq[attempt] if attempt < len(seq) else None
