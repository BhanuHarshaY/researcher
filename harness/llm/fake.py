"""Fake LLM client (tier 0): deterministic, $0, no network, no API key.

Where an output comes from, in order:
1. `recorded`: a reply recorded earlier, keyed by (node, request_hash);
2. `fixtures[node]`: a dict, a model instance, a str, a list of these (used
   in turn, the last one repeating), or a callable(request) returning one;
3. for a schema with no fixture, a canned instance built from the schema
   (first enum value, minimum numbers, empty optional lists, and so on);
   a schema it can't fill (patterns, validators) needs a fixture instead;
4. without a schema, a fixed text built from the node name and request hash.

Every output goes through the same schema validation as a real provider, so a
bad fixture fails the way a bad model reply would. `fail_first` makes the
first N attempts raise RetryableError, to exercise the retry path.
"""
from __future__ import annotations

import json
import types
import typing
from typing import Any, Callable, Literal, get_args, get_origin

from pydantic import BaseModel
from pydantic_core import PydanticUndefined

from .base import LLMClient, LLMSchemaError, RetryableError, Usage, request_hash, validate_output


class FakeFixtureMissing(LLMSchemaError):
    pass


def _tokens(text: str) -> int:
    return max(1, len(text) // 4)


class FakeClient(LLMClient):
    provider = "fake"

    def __init__(self, model: str = "fake", max_tokens: int = 16000, fixtures: dict | None = None,
                 recorded: dict | None = None, fail_first: int = 0, **kw):
        super().__init__(model, max_tokens, **kw)
        self.fixtures = fixtures or {}
        self.recorded = recorded or {}
        self.fail_first = fail_first
        self.calls: list[dict] = []          # every attempt, for tests
        self._served: dict[str, int] = {}

    def _call(self, node, system, messages, schema):
        req = {"node": node, "system": system, "messages": messages,
               "schema": schema.__name__ if schema else None,
               "request_hash": request_hash(system, messages, schema)}
        self.calls.append(req)
        if len(self.calls) <= self.fail_first:
            raise RetryableError("fake rate limit (429)", retry_after=None)
        text = self._output_text(node, req, schema)
        parsed = validate_output(text, schema)
        prompt = system + "".join(m["content"] for m in messages)
        usage = Usage(provider=self.provider, model=self.model,
                      input_tokens=_tokens(prompt), output_tokens=_tokens(text))
        return text, parsed, usage, "end_turn"

    def _output_text(self, node, req, schema) -> str:
        key = (node, req["request_hash"])
        if key in self.recorded:
            return self.recorded[key]
        if node in self.fixtures:
            return _as_text(self._next_fixture(node, req))
        if schema is not None:
            try:
                return json.dumps(canned(schema))
            except Exception as e:  # noqa: BLE001 - any failure means "give this node a fixture"
                raise FakeFixtureMissing(
                    f"no fixture for node {node!r} and {schema.__name__} can't be filled "
                    f"automatically ({type(e).__name__}: {e})") from e
        return f"[fake {node} reply {req['request_hash'][:8]}]"

    def _next_fixture(self, node, req):
        fx = self.fixtures[node]
        if isinstance(fx, list):
            i = self._served.get(node, 0)
            self._served[node] = i + 1
            fx = fx[min(i, len(fx) - 1)]
        return fx(req) if callable(fx) and not isinstance(fx, type) else fx


def _as_text(value: Any) -> str:
    if isinstance(value, BaseModel):
        return value.model_dump_json()
    if isinstance(value, str):
        return value
    return json.dumps(value)


# ---------- canned instances ----------
def canned(model: type[BaseModel]) -> dict:
    """A minimal instance of `model`, validated before it is returned."""
    data = {name: _canned_value(f.annotation, f, name) for name, f in model.model_fields.items()
            if f.is_required()}
    return model.model_validate(data).model_dump(mode="json")


def _canned_value(tp, field, name: str):
    origin = get_origin(tp)
    if origin is typing.Annotated:
        return _canned_value(get_args(tp)[0], field, name)
    if origin is Literal:
        return get_args(tp)[0]
    if origin in (typing.Union, types.UnionType):
        args = [a for a in get_args(tp) if a is not type(None)]
        if len(args) < len(get_args(tp)):
            return None
        return _canned_value(args[0], field, name)
    if origin in (list, tuple, set):
        return []
    if origin is dict:
        return {}
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        return canned(tp)
    if tp is bool:
        return False
    if tp in (int, float):
        lo = _bound(field, "ge") or _bound(field, "gt")
        return tp(lo or 0) + (1 if _bound(field, "gt") is not None else 0)
    if tp is str:
        return f"fake {name}"
    if field is not None and field.default is not PydanticUndefined:
        return field.default
    raise TypeError(f"can't build a value for {name}: {tp!r}")


def _bound(field, attr):
    for m in getattr(field, "metadata", []) or []:
        if getattr(m, attr, None) is not None:
            return getattr(m, attr)
    return None


Fixture = dict | BaseModel | str | Callable[[dict], Any] | list
