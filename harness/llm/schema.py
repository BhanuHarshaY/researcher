"""Convert our JSON Schemas into the subset Gemini's structured output accepts.

The contracts stay as they are: this works on a copy, and the reply is still
validated against the full Pydantic model afterwards, so every constraint
dropped here is checked in code instead.

What changes:
- $ref is replaced by the definition it points to, and $defs is removed
  (recursive schemas are rejected; our contracts have none);
- additionalProperties is kept: false closes an object (Gemini accepted it in a
  real request with the dev agent model on 2 Dec 2026), true stays open (e.g.
  dict[str, Any]), and a schema value (a dictionary-typed field such as
  SynthesisInput.evidence) is normalized like any other schema;
- patternProperties (what Pydantic writes for a dict whose keys have a
  pattern, such as dict[PaperId, ...]) becomes that additionalProperties
  value schema; the key pattern is checked by the Pydantic model;
- oneOf becomes anyOf; const becomes a one-value enum;
- keywords Gemini doesn't document (pattern, default, title, discriminator,
  minLength, maxLength, examples, $schema, ...) are removed;
- format is kept only for date-time, date and time.
"""
from __future__ import annotations

import copy
from typing import Any

KEEP_KEYS = {
    "type", "description", "properties", "required", "items", "prefixItems", "enum",
    "anyOf", "minimum", "maximum", "minItems", "maxItems", "format", "additionalProperties",
}
SUPPORTED_FORMATS = {"date-time", "date", "time"}


class SchemaNormalizeError(ValueError):
    pass


def to_gemini_schema(schema: dict) -> dict:
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {}) or {}
    return _walk(schema, defs, ())


def _resolve(ref: str, defs: dict, stack: tuple) -> tuple[dict, tuple]:
    prefix = "#/$defs/"
    if not ref.startswith(prefix):
        raise SchemaNormalizeError(f"unsupported $ref {ref!r}")
    name = ref[len(prefix):]
    if name in stack:
        raise SchemaNormalizeError(f"recursive schema through {name!r}: Gemini can't take it inlined")
    if name not in defs:
        raise SchemaNormalizeError(f"$ref to missing definition {name!r}")
    return defs[name], stack + (name,)


def _walk(node: Any, defs: dict, stack: tuple) -> Any:
    if isinstance(node, list):
        return [_walk(v, defs, stack) for v in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        target, stack = _resolve(node["$ref"], defs, stack)
        merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
        return _walk(merged, defs, stack)
    node = dict(node)
    if "oneOf" in node:
        node["anyOf"] = node.pop("oneOf")
    if "const" in node:
        node["enum"] = [node.pop("const")]
    pattern_values = list((node.pop("patternProperties", None) or {}).values())
    if pattern_values and not isinstance(node.get("additionalProperties"), dict):
        node["additionalProperties"] = (pattern_values[0] if len(pattern_values) == 1
                                        else {"anyOf": pattern_values})
    out: dict = {}
    for key, value in node.items():
        if key not in KEEP_KEYS:
            continue
        if key == "format" and value not in SUPPORTED_FORMATS:
            continue
        if key == "properties":
            out[key] = {name: _walk(sub, defs, stack) for name, sub in value.items()}
        elif key in ("items", "anyOf", "prefixItems"):
            out[key] = _walk(value, defs, stack)
        elif key == "additionalProperties":           # false, true, or a dict's value schema
            out[key] = _walk(value, defs, stack) if isinstance(value, dict) else value
        else:
            out[key] = value
    if "anyOf" in out and len(out["anyOf"]) == 1:   # a lone branch after stripping: inline it
        only = out.pop("anyOf")[0]
        out = {**only, **out}
    return out


def walk_keys(node: Any):
    """Every key used anywhere in a schema (for tests)."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            if k == "properties":
                for sub in v.values():
                    yield from walk_keys(sub)
            else:
                yield from walk_keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk_keys(v)
