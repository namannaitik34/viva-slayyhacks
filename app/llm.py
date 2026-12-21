"""LLM access behind a tiny interface, so the pipeline can run on a scripted
(demo / test) backend with exactly the same code path."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Protocol, TypeVar

import anthropic
from pydantic import BaseModel

from .config import settings

log = logging.getLogger("viva.llm")

T = TypeVar("T", bound=BaseModel)

DEMO_DIR = Path(__file__).resolve().parent / "demo"


class LLMError(RuntimeError):
    """Raised when the model can't produce a usable structured answer."""


class LLM(Protocol):
    name: str

    async def parse(
        self, task: str, *, system: str, user: str, schema: type[T], effort: str, ctx: dict[str, Any]
    ) -> T: ...


class LiveLLM:
    """Real backend: the provider's official SDK with structured outputs."""

    name = "live"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or settings.model
        # Key and base URL are passed explicitly so stray environment variables are never used.
        self.client = anthropic.AsyncAnthropic(
            api_key=settings.api_key, base_url=settings.api_base_url, max_retries=2, timeout=180
        )
        self.usage_log: list[dict] = []  # token usage per call, read by the eval harness

    async def parse(self, task, *, system, user, schema, effort, ctx):
        try:
            resp = await self.client.beta.messages.parse(
                model=self.model,
                max_tokens=16000,
                # The system prompt is stable per task, so it is cached across sessions.
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user}],
                output_format=schema,
                output_config={"effort": effort},
                # If a safety classifier declines, the API re-runs on a fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.RateLimitError as exc:
            raise LLMError("The AI service is busy. Please try again in a minute.") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Couldn't reach the AI service.") from exc
        except anthropic.APIStatusError as exc:
            log.warning("LLM API error on %s: %s", task, exc)
            raise LLMError(f"AI service error ({exc.status_code}).") from exc

        if resp.stop_reason == "refusal":
            raise LLMError("The AI declined to process this content.")
        if resp.stop_reason == "max_tokens":
            raise LLMError("The AI response was cut off; try a shorter document.")
        self.usage_log.append({"task": task, "input": resp.usage.input_tokens, "output": resp.usage.output_tokens,
                               "cache_read": getattr(resp.usage, "cache_read_input_tokens", 0) or 0,
                               "cache_write": getattr(resp.usage, "cache_creation_input_tokens", 0) or 0})
        parsed = resp.parsed_output
        if parsed is None:
            raise LLMError("The AI returned an unreadable answer.")
        log.info(
            "task=%s model=%s in=%s out=%s cache_read=%s",
            task, resp.model, resp.usage.input_tokens, resp.usage.output_tokens,
            getattr(resp.usage, "cache_read_input_tokens", None),
        )
        return parsed


class ScriptedLLM:
    """Demo backend. Replays scripted outputs stored in app/demo/<sample>.json.

    Only works for the bundled samples; the UI labels everything it produces as
    demo output. `scripts/record_demo.py` regenerates these files from real
    model runs once an API key is available.
    """

    name = "scripted"

    def __init__(self, demo_dir: Path = DEMO_DIR) -> None:
        self.demo_dir = demo_dir
        self._cache: dict[str, dict] = {}

    def _fixture(self, sample_id: str | None) -> dict:
        if not sample_id:
            raise LLMError(
                "Demo mode only supports the built-in sample essays. Add an API key to analyse your own files."
            )
        if sample_id not in self._cache:
            path = self.demo_dir / f"{sample_id}.json"
            if not path.exists():
                raise LLMError(f"No demo script for sample '{sample_id}'.")
            self._cache[sample_id] = json.loads(path.read_text(encoding="utf-8"))
        return self._cache[sample_id]

    async def parse(self, task, *, system, user, schema, effort, ctx):
        fx = self._fixture(ctx.get("sample_id"))
        scripts = fx["llm"]
        if task == "support":
            data = scripts["support"].get(f'{ctx["claim_id"]}:{ctx["reference_index"]}')
            if data is None:
                data = {"verdict": "cannot_assess", "confidence": "low", "rationale": "No scripted judgment."}
        elif task == "followup":
            by_persona = scripts["followup"].get(ctx.get("persona") or "strong", {})
            data = by_persona.get(str(ctx["question_id"]), {"action": "next", "reason": "scripted"})
            if ctx.get("already_followed_up"):
                data = {"action": "next", "reason": "Follow-up already asked."}
        elif task == "grade":
            data = scripts["grade"][ctx.get("persona", "strong")]
        else:
            data = scripts[task]
        return schema.model_validate(data)


def get_llm() -> LLM:
    return ScriptedLLM() if settings.demo else LiveLLM()
