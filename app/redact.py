"""Strip personal data before anything is stored or sent to the LLM."""

from __future__ import annotations

import re

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
# Phone numbers: international or 10+ digit sequences with optional separators.
_PHONE = re.compile(r"(?<![\w/.])\+?\d[\d\s().-]{8,}\d(?![\w/])")
# Student / roll numbers like "Roll No: 21BCS1234", "Student ID 2023-00123".
_STUDENT_ID = re.compile(
    r"(?i)\b(?:roll\s*(?:no\.?|number)|student\s*(?:id|no\.?|number)|enrol(?:l)?ment\s*(?:no\.?|number))\s*[:#-]?\s*[A-Z0-9-]{4,}"
)
# DOIs and years look like digit runs; protect them from the phone regex.
_DOI = re.compile(r"\b10\.\d{4,9}/\S+")


def redact(text: str, student_name: str | None = None) -> tuple[str, dict[str, int]]:
    counts = {"email": 0, "phone": 0, "student_id": 0, "name": 0}

    protected: list[str] = []

    def _protect(m: re.Match) -> str:
        protected.append(m.group(0))
        return f"\x00DOI{len(protected) - 1}\x00"

    text = _DOI.sub(_protect, text)

    def _sub(pattern: re.Pattern, label: str, key: str, s: str) -> str:
        def repl(_m: re.Match) -> str:
            counts[key] += 1
            return label

        return pattern.sub(repl, s)

    text = _sub(_EMAIL, "[EMAIL]", "email", text)
    text = _sub(_STUDENT_ID, "[STUDENT_ID]", "student_id", text)

    def _phone(m: re.Match) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        # 10-13 digits = a phone number; shorter runs are page ranges, years, counts.
        if 10 <= len(digits) <= 13 and not re.search(r"\(\s*(?:19|20)\d{2}\b", m.group(0)):
            counts["phone"] += 1
            return "[PHONE]"
        return m.group(0)

    text = _PHONE.sub(_phone, text)

    if student_name and student_name.strip():
        parts = [p for p in re.split(r"\s+", student_name.strip()) if len(p) > 1]
        names = [student_name.strip()] + parts
        for n in sorted(set(names), key=len, reverse=True):
            pat = re.compile(rf"\b{re.escape(n)}\b", re.IGNORECASE)
            text = _sub(pat, "[STUDENT]", "name", text)

    text = re.sub(r"\x00DOI(\d+)\x00", lambda m: protected[int(m.group(1))], text)
    return text, {k: v for k, v in counts.items() if v}
