"""Regenerate app/demo/<sample>.json from REAL model runs.

Runs the live pipeline (extraction, support checks, question planning, follow-up
decisions, grading) on a bundled sample, answering with each recorded persona's
answers, then writes the model's actual outputs as the demo script.

Usage (needs VIVA_API_KEY and VIVA_MODEL in the environment or .env, and network access):
    python scripts/record_demo.py retrieval-practice

Note: the persona answers in the fixture were written for the scripted questions.
After re-recording, review the file: if the real questions differ a lot, update the
persona answers so they still match, then re-run.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import pipeline  # noqa: E402
from app.citations import CitationVerifier  # noqa: E402
from app.llm import LiveLLM  # noqa: E402
from app.redact import redact  # noqa: E402
from app.samples import SAMPLES, sample_text  # noqa: E402
from app.schemas import Session  # noqa: E402


class Recorder(LiveLLM):
    def __init__(self):
        super().__init__()
        self.log: dict = {"support": {}, "followup": {}, "grade": {}}

    async def parse(self, task, *, system, user, schema, effort, ctx):
        out = await super().parse(task, system=system, user=user, schema=schema, effort=effort, ctx=ctx)
        data = out.model_dump()
        if task == "support":
            self.log["support"][f'{ctx["claim_id"]}:{ctx["reference_index"]}'] = data
        elif task == "followup":
            if data["action"] == "follow_up":
                self.log["followup"].setdefault(ctx["persona"], {})[str(ctx["question_id"])] = data
        elif task == "grade":
            self.log["grade"][ctx["persona"]] = data
        else:
            self.log[task] = data
        return out


async def main(sample_id: str) -> None:
    path = ROOT / "app" / "demo" / f"{sample_id}.json"
    fixture = json.loads(path.read_text(encoding="utf-8"))
    llm, verifier = Recorder(), CitationVerifier()
    text, _ = redact(sample_text(sample_id))
    base = Session(id="rec", created_at=time.time(), source_name=sample_id, text=text, sample_id=sample_id,
                   assignment=SAMPLES[sample_id]["assignment"])
    base = await pipeline.audit(base, llm, verifier)
    base = await pipeline.start_viva(base, llm)

    for persona, answers in fixture["answers"].items():
        s = base.model_copy(deep=True)
        s.persona = persona
        while (turn := pipeline.current_turn(s)) is not None:
            attempt = sum(1 for t in s.turns if t.question_id == turn.question_id) - 1
            seq = answers.get(str(turn.question_id), [])
            ans = seq[attempt] if attempt < len(seq) else "I'm not sure."
            s = await pipeline.submit_answer(s, llm, ans, 30.0, False)
        await pipeline.grade(s, llm)

    fixture["llm"] = llm.log
    fixture["_note"] = f"Recorded from real {llm.model} runs on {time.strftime('%Y-%m-%d')}."
    path.write_text(json.dumps(fixture, indent=2, ensure_ascii=False), encoding="utf-8")
    await verifier.aclose()
    print(f"Wrote {path}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "retrieval-practice"))
