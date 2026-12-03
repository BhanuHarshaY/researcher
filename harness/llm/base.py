"""LLM client interface (DESIGN.md §6).

One call: a system prompt, text messages and an optional Pydantic schema in;
a validated object (or text) plus token usage out. No tool calling.

No client ever sends sampling parameters (temperature, top_p, top_k, seed) or
an effort parameter (OD7: every call runs at the API default). Gemini may get
a development-only thinking_level; anthropic never does.
"""
from __future__ import annotations

import hashlib
import json
import random
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

# Request fields no provider may receive (checked on every request a client builds).
FORBIDDEN_REQUEST_FIELDS = frozenset({
    "temperature", "top_p", "top_k", "seed", "effort", "thinking", "presence_penalty",
    "frequency_penalty",
})
CONTENT_FIELDS = frozenset({"system", "messages", "contents", "system_instruction", "schema",
                            "response_json_schema", "response_schema"})


class LLMError(Exception):
    """A model call failed in a way the caller should handle."""


class LLMSchemaError(LLMError):
    """The model's output didn't validate against the schema. When it comes
    from complete(), `result` carries the call's usage (the tokens were spent)."""

    def __init__(self, message: str, raw_text: str = "", result: "LLMResult | None" = None):
        super().__init__(message)
        self.raw_text = raw_text
        self.result = result


class LLMStopped(LLMError):
    """The model stopped without a usable reply. `result` still carries the
    usage and the raw response, so callers can record the call."""

    def __init__(self, message: str, result: "LLMResult | None" = None):
        super().__init__(message)
        self.result = result


class LLMRefusal(LLMStopped):
    """The model declined (Claude stop_reason 'refusal', Gemini safety block)."""


class LLMTruncated(LLMStopped):
    """The output hit max_tokens before it was complete."""


class RetryableError(LLMError):
    """A rate-limit or overload error; retried with backoff."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class Usage:
    provider: str
    model: str
    input_tokens: int = 0                  # uncached input
    output_tokens: int = 0                 # billed output (Gemini: candidates + thoughts)
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    thinking_tokens: int | None = None     # informational; already inside output_tokens

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Reply:
    """One attempt's reply, as a client's _call returns it."""
    text: str                       # text blocks joined with ""
    usage: Usage
    stop_reason: str | None         # the provider's own value
    stop: str = "ok"                # normalized: ok | refusal | max_tokens
    blocks: list[str] = field(default_factory=list)   # the text blocks, unjoined
    raw: Any = None                 # the provider's response object (not serialized)


@dataclass
class LLMResult:
    node: str
    text: str
    parsed: BaseModel | None
    usage: Usage
    stop_reason: str | None = None
    attempts: int = 1
    request_hash: str = ""
    blocks: list[str] = field(default_factory=list)
    raw: Any = field(default=None, repr=False, compare=False)
    extra: dict = field(default_factory=dict)


def request_hash(system: str, messages: list[dict], schema: type[BaseModel] | None) -> str:
    """Stable id of a request (the fake client's replay key)."""
    body = {"system": system, "messages": messages,
            "schema": schema.model_json_schema() if schema is not None else None}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def check_no_forbidden_fields(request: dict) -> None:
    """Fail loudly if a request would carry a sampling or effort parameter, at
    the top level or inside a nested config (e.g. output_config.effort)."""
    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in FORBIDDEN_REQUEST_FIELDS and v is not None:
                    raise AssertionError(f"request must not send {path}{k}")
                if k not in CONTENT_FIELDS:      # prompts and schemas are data, not settings
                    walk(v, f"{path}{k}.")
    walk(request, "")


def validate_output(text: str, schema: type[BaseModel] | None) -> BaseModel | None:
    if schema is None:
        return None
    try:
        return schema.model_validate_json(text)
    except ValidationError as e:
        raise LLMSchemaError(f"output doesn't match {schema.__name__}: {e.error_count()} error(s): "
                             f"{e.errors()[0]['msg']}", raw_text=text) from e


@dataclass
class RetryPolicy:
    max_attempts: int = 6
    base_delay_s: float = 2.0
    max_delay_s: float = 60.0
    jitter: float = 0.25          # up to +25%


def with_retries(call: Callable[[], Any], policy: RetryPolicy, sleep: Callable[[float], None] = time.sleep,
                 on_retry: Callable[[dict], None] | None = None, rng: random.Random | None = None):
    """Run `call`, retrying RetryableError with exponential backoff (or the
    server's retry-after, if longer). Returns (result, attempts)."""
    rng = rng or random.Random()
    for attempt in range(1, policy.max_attempts + 1):
        try:
            return call(), attempt
        except RetryableError as e:
            if attempt == policy.max_attempts:
                if e.__cause__ is not None:      # out of retries: surface the provider's own error
                    raise e.__cause__
                raise
            delay = min(policy.base_delay_s * 2 ** (attempt - 1), policy.max_delay_s)
            delay *= 1 + rng.uniform(0, policy.jitter)
            if e.retry_after is not None:
                delay = max(delay, min(e.retry_after, policy.max_delay_s))
            if on_retry is not None:
                on_retry({"attempt": attempt, "delay_s": round(delay, 2), "error": str(e)})
            sleep(delay)
    raise AssertionError("unreachable")


class LLMClient(ABC):
    provider: str = ""

    def __init__(self, model: str, max_tokens: int, retry: RetryPolicy | None = None,
                 sleep: Callable[[float], None] = time.sleep, on_retry: Callable[[dict], None] | None = None):
        self.model = model
        self.max_tokens = max_tokens
        self.retry = retry or RetryPolicy()
        self.sleep = sleep
        self.on_retry = on_retry

    def complete(self, node: str, system: str, messages: list[dict],
                 schema: type[BaseModel] | None = None) -> LLMResult:
        """messages: [{"role": "user" | "assistant", "content": str}, ...], ending with a user turn.
        With a schema, `parsed` is a validated instance; otherwise `text` holds the reply."""
        check_messages(messages)
        reply, attempts = with_retries(
            lambda: self._call(node, system, messages, schema), self.retry, self.sleep, self.on_retry)
        result = LLMResult(node=node, text=reply.text, parsed=None, usage=reply.usage,
                           stop_reason=reply.stop_reason, attempts=attempts,
                           request_hash=request_hash(system, messages, schema),
                           blocks=reply.blocks or [reply.text], raw=reply.raw)
        if reply.stop == "refusal":
            raise LLMRefusal(f"{node}: the model declined ({reply.stop_reason})", result)
        if reply.stop == "max_tokens":
            raise LLMTruncated(f"{node}: hit the output limit ({self.max_tokens} tokens)", result)
        try:
            result.parsed = validate_output(reply.text, schema)
        except LLMSchemaError as e:
            e.result = result
            raise
        return result

    @abstractmethod
    def _call(self, node: str, system: str, messages: list[dict], schema) -> Reply:
        """One attempt; raises RetryableError to retry."""


def check_messages(messages: list[dict]) -> None:
    if not messages or messages[-1].get("role") != "user":
        raise ValueError("messages must end with a user turn")
    for m in messages:
        if m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
            raise ValueError("each message is {'role': 'user' | 'assistant', 'content': str}")
