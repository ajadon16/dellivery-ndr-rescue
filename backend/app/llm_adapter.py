from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.config import Settings
from app.security import redact_pii


@dataclass
class LLMResult:
    intent: str | None
    confidence: float
    used_llm: bool
    model: str | None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_inr: float = 0.0
    redacted_prompt_used: str = ""


class LLMAdapter(Protocol):
    def classify_fallback(
        self,
        *,
        text: str,
        reason_code: str,
        language: str,
        known_phone: str | None = None,
        known_address: str | None = None,
    ) -> LLMResult: ...


class NoOpLLMAdapter:
    """Default adapter: zero external calls, zero cost, 100% deterministic mode."""

    def classify_fallback(
        self,
        *,
        text: str,
        reason_code: str,
        language: str,
        known_phone: str | None = None,
        known_address: str | None = None,
    ) -> LLMResult:
        redacted = redact_pii(text, known_address=known_address, known_phone=known_phone)
        return LLMResult(
            intent=None,
            confidence=0.0,
            used_llm=False,
            model=None,
            redacted_prompt_used=redacted,
        )


class ExternalLLMAdapter:
    """
    Optional external LLM provider adapter.
    CRITICAL: Always applies redact_pii() BEFORE constructing any outbound request,
    and NEVER authorizes shipment actions directly — its output is only a hint
    passed into deterministic business rule validation.
    """

    def __init__(self, settings: Settings):
        self.settings = settings

    def classify_fallback(
        self,
        *,
        text: str,
        reason_code: str,
        language: str,
        known_phone: str | None = None,
        known_address: str | None = None,
    ) -> LLMResult:
        redacted = redact_pii(text, known_address=known_address, known_phone=known_phone)
        if not self.settings.llm_configured:
            return LLMResult(intent=None, confidence=0.0, used_llm=False, model=None, redacted_prompt_used=redacted)

        # Provider hook kept minimal & safe: if user sets LLM_PROVIDER + LLM_API_KEY,
        # they can plug in OpenAI/Gemini HTTP call here while preserving mandatory PII masking.
        # Until a live key is configured, we return a safe no-op without fabricating costs.
        return LLMResult(
            intent=None,
            confidence=0.0,
            used_llm=False,
            model=self.settings.llm_model or self.settings.llm_provider,
            redacted_prompt_used=redacted,
        )


def build_llm_adapter(settings: Settings) -> LLMAdapter:
    if settings.llm_configured:
        return ExternalLLMAdapter(settings)
    return NoOpLLMAdapter()
