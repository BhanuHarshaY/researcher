"""Gemini client (development tier 1 only; never for final runs).

The API key is GEMINI_API_KEY, from the environment or the repo's .env.
Structured output: response_mime_type application/json plus
response_json_schema, built by to_gemini_schema() from the Pydantic model's
JSON Schema. The reply is then validated against the full model.

Sent: system_instruction, contents, max_output_tokens, the schema, and the
development-only thinking_level (default low). Never sent: temperature,
top_p, top_k, seed or any effort setting.
"""
from __future__ import annotations

from ..config import AGENT_MAX_TOKENS, read_secret
from .base import (
    LLMClient, LLMError, LLMRefusal, LLMTruncated, RetryableError, Usage, check_no_forbidden_fields,
    validate_output,
)
from .schema import to_gemini_schema

RETRYABLE_CODES = {429, 503}


class GeminiClient(LLMClient):
    provider = "gemini"

    def __init__(self, model: str, max_tokens: int = AGENT_MAX_TOKENS, thinking_level: str | None = "low",
                 client=None, **kw):
        super().__init__(model, max_tokens, **kw)
        self.thinking_level = thinking_level
        if client is None:
            from google import genai
            key = read_secret("GEMINI_API_KEY")
            if not key:
                raise LLMError("GEMINI_API_KEY is not set (add it to .env)")
            client = genai.Client(api_key=key)
        self.client = client

    def config(self, system: str, schema=None):
        from google.genai import types
        cfg = {"system_instruction": system, "max_output_tokens": self.max_tokens}
        if schema is not None:
            cfg["response_mime_type"] = "application/json"
            cfg["response_json_schema"] = to_gemini_schema(schema.model_json_schema())
        if self.thinking_level is not None:
            cfg["thinking_config"] = types.ThinkingConfig(
                thinking_level=types.ThinkingLevel[self.thinking_level.upper()])
        config = types.GenerateContentConfig(**cfg)
        check_no_forbidden_fields(config.model_dump(exclude_none=True))
        return config

    @staticmethod
    def contents(messages: list[dict]):
        from google.genai import types
        return [types.Content(role="model" if m["role"] == "assistant" else "user",
                              parts=[types.Part(text=m["content"])]) for m in messages]

    def _call(self, node, system, messages, schema):
        from google.genai import errors
        try:
            response = self.client.models.generate_content(
                model=self.model, contents=self.contents(messages), config=self.config(system, schema))
        except errors.APIError as e:
            if e.code in RETRYABLE_CODES:
                raise RetryableError(f"gemini {e.code}: {e.message}") from e
            raise
        cand = (response.candidates or [None])[0]
        finish = str(getattr(cand, "finish_reason", None) or "").split(".")[-1] or None
        if finish in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII") or response.prompt_feedback \
                and getattr(response.prompt_feedback, "block_reason", None):
            raise LLMRefusal(f"{node}: blocked ({finish})")
        if finish == "MAX_TOKENS":
            raise LLMTruncated(f"{node}: hit max_output_tokens ({self.max_tokens})")
        text = response.text or ""
        parsed = validate_output(text, schema)
        return text, parsed, usage_from(response.usage_metadata, self.model), finish


def usage_from(meta, model: str) -> Usage:
    """Gemini counts cached tokens inside the prompt count and bills thinking as output."""
    prompt = getattr(meta, "prompt_token_count", 0) or 0
    cached = getattr(meta, "cached_content_token_count", 0) or 0
    out = getattr(meta, "candidates_token_count", 0) or 0
    thoughts = getattr(meta, "thoughts_token_count", 0) or 0
    return Usage(provider="gemini", model=model, input_tokens=prompt - cached,
                 cache_read_input_tokens=cached, output_tokens=out + thoughts, thinking_tokens=thoughts)
