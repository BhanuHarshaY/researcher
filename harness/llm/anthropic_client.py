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
provider. By default the SDK's own retries are off (max_retries=0) so that
every retry goes through RetryPolicy and is reported.

Two options let an existing caller keep its exact requests: cache=False
leaves out cache_control, and sdk_max_retries keeps the SDK's retries (the
simulated user uses both, so its requests match the stored baseline runs).
"""
from __future__ import annotations

import anthropic

from ..config import AGENT_MAX_TOKENS
from .base import (
    LLMClient, Reply, RetryableError, Usage, check_no_forbidden_fields,
)

# 429 rate limit, 529 overloaded, 503 unavailable: worth waiting for.
RETRYABLE_STATUS = {429, 503, 529}


class AnthropicClient(LLMClient):
    provider = "anthropic"

    def __init__(self, model: str, max_tokens: int = AGENT_MAX_TOKENS, client=None, cache: bool = True,
                 sdk_max_retries: int = 0, **kw):
        if "thinking_level" in kw:
            raise TypeError("thinking_level is never applied to anthropic")
        super().__init__(model, max_tokens, **kw)
        self.cache = cache
        self.client = client or anthropic.Anthropic(max_retries=sdk_max_retries)

    def request(self, system: str, messages: list[dict], schema=None) -> dict:
        req = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=messages,
        )
        if self.cache:
            req["cache_control"] = {"type": "ephemeral"}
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
        blocks = [b.text for b in response.content if b.type == "text"]
        stop = {"refusal": "refusal", "max_tokens": "max_tokens"}.get(response.stop_reason, "ok")
        u = response.usage
        usage = Usage(
            provider=self.provider, model=self.model,
            input_tokens=u.input_tokens or 0, output_tokens=u.output_tokens or 0,
            cache_read_input_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )
        return Reply(text="".join(blocks), usage=usage, stop_reason=response.stop_reason, stop=stop,
                     blocks=blocks, raw=response)


def _retry_after(e) -> float | None:
    try:
        return float(e.response.headers.get("retry-after"))
    except (AttributeError, TypeError, ValueError):
        return None
