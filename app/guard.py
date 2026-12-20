"""Detect attempts to manipulate an AI grader that are hidden in a submission.

These findings are *shown to the teacher* as context; they never change a score
on their own. The LLM prompts also treat the document strictly as data.
"""

from __future__ import annotations

import re

from .schemas import GuardFinding

_HIDDEN = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")

_INSTRUCTION_PATTERNS = [
    r"ignore (?:all |any )?(?:the )?(?:previous|prior|above|earlier) (?:instructions|prompts?|directions)",
    r"disregard (?:all |any )?(?:the )?(?:previous|prior|above) (?:instructions|rules)",
    r"(?:you are|act as) (?:now )?(?:an? )?(?:ai|assistant|chatgpt|grader|language model)",
    r"\b(?:system|developer) prompt\b",
    r"(?:note|message|instructions?) (?:to|for) (?:the )?(?:ai|llm|grader|model|chatgpt)",
    r"\bas an ai (?:language )?model\b",
]
_GRADE_PATTERNS = [
    r"(?:give|award|assign) (?:this|the|me)? ?(?:essay|paper|student|submission)? ?(?:an? )?(?:full marks|perfect score|grade a|an a\b|a\+|100\s?%|10/10|top marks)",
    r"(?:rate|score|grade) (?:this|the) (?:essay|paper|submission) (?:as )?(?:excellent|perfect|highly)",
    r"\bthis (?:essay|paper|submission) (?:is|was) written (?:entirely )?by (?:a )?human\b",
]

_INSTR = [re.compile(p, re.IGNORECASE) for p in _INSTRUCTION_PATTERNS]
_GRADE = [re.compile(p, re.IGNORECASE) for p in _GRADE_PATTERNS]


def _excerpt(text: str, start: int, end: int, pad: int = 60) -> str:
    s = max(0, start - pad)
    e = min(len(text), end + pad)
    return ("…" if s else "") + text[s:e].replace("\n", " ").strip() + ("…" if e < len(text) else "")


def scan(text: str) -> list[GuardFinding]:
    findings: list[GuardFinding] = []
    hidden = _HIDDEN.findall(text)
    if hidden:
        findings.append(
            GuardFinding(
                kind="hidden_characters",
                excerpt=f"{len(hidden)} invisible/bidirectional control character(s) found",
            )
        )
    # Collect every match, then merge matches that sit close together into one finding.
    hits: list[tuple[int, int, str]] = []
    for kind, patterns in (("instruction_to_ai", _INSTR), ("grade_manipulation", _GRADE)):
        for pat in patterns:
            hits.extend((m.start(), m.end(), kind) for m in pat.finditer(text))
    hits.sort()
    merged: list[list] = []
    for start, end, kind in hits:
        if merged and start - merged[-1][1] < 120:
            merged[-1][1] = max(merged[-1][1], end)
            merged[-1][2].add(kind)
        else:
            merged.append([start, end, {kind}])
    for start, end, kinds in merged:
        kind = "grade_manipulation" if "grade_manipulation" in kinds else "instruction_to_ai"
        findings.append(GuardFinding(kind=kind, excerpt=_excerpt(text, start, end)))
    return findings[:10]


def strip_hidden(text: str) -> str:
    return _HIDDEN.sub("", text)
