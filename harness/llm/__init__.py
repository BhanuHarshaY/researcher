"""LLM clients for the proposed agent (DESIGN.md §6).

    client = make_client("agent", resolve_models())
    result = client.complete("screen", system, [{"role": "user", "content": prompt}], schema=ScreeningOutput)
    result.parsed, result.usage

Providers: anthropic (final runs), gemini (development), fake ($0, tests and
smoke runs). ollama is a planned fallback and not built yet. The baseline
agent, the sim user and the judge don't use these clients: they call the
Anthropic SDK directly, unchanged.
"""
from __future__ import annotations

from ..config import AGENT_MAX_TOKENS, SIM_USER_MAX_TOKENS
from .base import (
    FORBIDDEN_REQUEST_FIELDS, LLMClient, LLMError, LLMRefusal, LLMResult, LLMSchemaError, LLMStopped, LLMTruncated,
    RetryableError, RetryPolicy, Usage, request_hash,
)
from .fake import FakeClient

ROLE_MODEL = {"agent": "agent_model", "sim_user": "sim_user_model", "judge": "judge_model"}
ROLE_MAX_TOKENS = {"agent": AGENT_MAX_TOKENS, "sim_user": SIM_USER_MAX_TOKENS, "judge": AGENT_MAX_TOKENS}


def make_client(role: str, models: dict, **kw) -> LLMClient:
    """A client for one role, from resolve_models() output."""
    provider, model = models["provider"], models[ROLE_MODEL[role]]
    kw.setdefault("max_tokens", ROLE_MAX_TOKENS[role])
    if provider == "anthropic":
        from .anthropic_client import AnthropicClient
        return AnthropicClient(model, **kw)
    if provider == "gemini":
        from .gemini_client import GeminiClient
        return GeminiClient(model, thinking_level=models.get("thinking_level"), **kw)
    if provider == "fake":
        return FakeClient(model, **kw)
    raise NotImplementedError(f"the {provider!r} client isn't built yet (DESIGN.md §6 lists it as a fallback)")


__all__ = [
    "FORBIDDEN_REQUEST_FIELDS", "FakeClient", "LLMClient", "LLMError", "LLMRefusal", "LLMResult", "LLMStopped",
    "LLMSchemaError", "LLMTruncated", "RetryableError", "RetryPolicy", "Usage", "make_client",
    "request_hash",
]
