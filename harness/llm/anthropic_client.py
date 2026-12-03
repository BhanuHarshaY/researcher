"""Anthropic client: the same request settings as the baseline agent.

Sent: model, max_tokens (AGENT_MAX_TOKENS, as in the baseline), system,
messages, and top-level auto prompt caching (cost only, as in the baseline).
With a schema, output_config.format carries the SDK's transform_schema() of the
Pydantic model (it keeps $defs and moves unsupported constraints into
descriptions), and the reply is validated against the full model. This is
what messages.parse() does, but parse() can't take cache_control, which the
baseline sends; messages.create() is used for both cases.

Never sent: temperature, top_p, top_k (the API rejects sampling parameters),
thinking or effort (OD7: API defaults; adaptive thinking and effort high on
Sonnet 5.5), tool_choice, fallbacks. There is no thinking_level for this
provider. The SDK's own retries are off (max_retries=0) so that every retry
goes through RetryPolicy and is reported.
"""
from __future__ import annotations

import anthropic

from ..config import AGENT_MAX_TOKENS
from .base import (
    LLMClient, LLMRefusal, LLMTruncated, RetryableError, Usage, check_no_forbidden_fields,
    validate_output,
)

# 429 rate limit, 529 overloaded, 503 unavailable: worth waiting for.
RETRYABLE_STATUS = {429, 503, 529}


class AnthropicClient(LLMClient):
    provider = "anthropic"

    def __init__(self, model: str, max_tokens: int = AGENT_MAX_TOKENS, client=None, **kw):
        if "thinking_level" in kw:
            raise TypeError("thinking_level is never applied to anthropic")
        super().__init__(model, max_tokens, **kw)
        self.client = client or anthropic.Anthropic(max_retries=0)

    def request(self, system: str, messages: list[dict], schema=None) -> dict:
        req = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
            cache_control={"type": "ephemeral"},
        )
        if schema is not None:
            req["output_config"] = {"format": {"type": "json_schema",
                                               "schema": anthropic.transform_schema(schema)}}
        check_no_forbidden_fields(req)
        return req

    def _call(self, node, system, messages, schema):
        req = self.request(system, messages, schema)
        try:
            response = self.client.messages.create(**req)
        except anthropic.APIStatusError as e:
            if e.status_code in RETRYABLE_STATUS:
                raise RetryableError(f"anthropic {e.status_code}: {e.message}",
                                     retry_after=_retry_after(e)) from e
            raise
        text = "".join(b.text for b in response.content if b.type == "text")
        if response.stop_reason == "refusal":
            raise LLMRefusal(f"{node}: refused ({getattr(response.stop_details, 'category', None)})")
        if response.stop_reason == "max_tokens":
            raise LLMTruncated(f"{node}: hit max_tokens ({self.max_tokens})")
        parsed = validate_output(text, schema)
        u = response.usage
        usage = Usage(
            provider=self.provider, model=self.model,
            input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
            cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )
        return text, parsed, usage, response.stop_reason


def _retry_after(e) -> float | None:
    try:
        return float(e.response.headers.get("retry-after"))
    except (AttributeError, TypeError, ValueError):
        return None
