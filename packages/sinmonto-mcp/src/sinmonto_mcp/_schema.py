"""Typing of tool calls: fact schemas built from the input schemas that the
upstream servers publish, and the size limits of the arguments."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sinmonto import FactSchema, FactSchemaError

from ._verdicts import VERDICT, call_type

#: JSON Schema type -> sinmonto sort (core-spec.md, fact schemas).
_JSON_SORTS = {
    "string": "text", "number": "number", "integer": "integer", "boolean": "bool",
    "null": "null", "array": "sequence", "object": "mapping",
}

#: Fields of every tool-call fact, whatever the tool.
CALL_FIELDS: Mapping[str, tuple[str, ...]] = {
    "tool": ("text",), "upstream": ("text",), "upstream_tool": ("text",),
    "arguments": ("mapping",), "session": ("text",), "client": ("text", "null"),
}

#: Schema of the verdict event (fact type ``mcp.verdict``).
VERDICT_SCHEMA = FactSchema(VERDICT, required={
    "verdict": ("text",), "source": ("text",), "called_tool": ("text",),
    "called_upstream": ("text",), "call_id": ("text", "null"),
})

#: Bounds of sinmonto values (core-spec.md): levels of nested containers in a
#: fact payload, and bits of an integer.
MAX_DEPTH = 100
MAX_INT_BITS = 2000


def _json_sort(value: Any) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "text"
    if value is None:
        return "null"
    if isinstance(value, list):
        return "sequence"
    if isinstance(value, Mapping):
        return "mapping"
    return "any"


def _union(sorts: list[str]) -> tuple[str, ...]:
    if "any" in sorts:
        return ("any",)
    if "number" in sorts:
        sorts = [s for s in sorts if s != "integer"]
    return tuple(dict.fromkeys(sorts))


def sorts_of(schema: Any) -> tuple[str, ...]:
    """The sorts a JSON Schema allows for a value; ("any",) when it does not
    say (no ``type``, ``$ref``, ``allOf``...): the upstream server keeps
    checking what the guard does not type."""
    if not isinstance(schema, Mapping):
        return ("any",)
    declared = schema.get("type")
    if isinstance(declared, str):
        declared = [declared]
    if isinstance(declared, list) and declared and all(isinstance(t, str) for t in declared):
        if any(t not in _JSON_SORTS for t in declared):
            return ("any",)
        return _union([_JSON_SORTS[t] for t in declared])
    if declared is not None:
        return ("any",)
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        return _union([_json_sort(v) for v in enum])
    if "const" in schema:
        return _union([_json_sort(schema["const"])])
    branches = schema.get("anyOf", schema.get("oneOf"))
    if isinstance(branches, list) and branches:
        return _union([s for branch in branches for s in sorts_of(branch)])
    return ("any",)


def json_equal(a: Any, b: Any) -> bool:
    """Equality of JSON values as JSON Schema defines it: a boolean is not a
    number, 1 equals 1.0, NaN equals nothing."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, str) or isinstance(b, str) or a is None or b is None:
        return type(a) is type(b) and a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, Mapping) and isinstance(b, Mapping):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    return False


def _value_has_sorts(value: Any, sorts: tuple[str, ...]) -> bool:
    if "any" in sorts:
        return True
    kind = _json_sort(value)
    for sort in sorts:
        if sort == "integer":
            if kind == "number" and isinstance(value, int) or (
                    isinstance(value, float) and math.isfinite(value) and value.is_integer()):
                return True
        elif sort == "number":
            if kind == "number" and not (isinstance(value, float) and math.isnan(value)):
                return True
        elif sort == kind:
            return True
    return False


@dataclass(frozen=True)
class ToolSpec:
    """One exposed tool: where it lives, the schema the guard advertises and
    enforces, and the fact schema the policy is compiled against."""

    name: str                       # name exposed to the client
    upstream: str                   # name of the upstream server
    upstream_name: str              # name of the tool on the upstream server
    input_schema: Mapping[str, Any]  # as advertised by the guard
    fact_schema: FactSchema
    enums: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    extra_sorts: tuple[str, ...] | None = None  # sorts of undeclared arguments, if allowed

    @property
    def fact_type(self) -> str:
        return self.fact_schema.fact_type

    def argument_problem(self, arguments: Mapping[str, Any]) -> str | None:
        """What the fact schema cannot check: ``enum`` and ``const`` values,
        and the sorts of undeclared arguments when the tool allows them."""
        for key, value in arguments.items():
            allowed = self.enums.get(key)
            if allowed is not None and not any(json_equal(value, v) for v in allowed):
                shown = ", ".join(json.dumps(v, ensure_ascii=False) for v in allowed[:10])
                more = ", ..." if len(allowed) > 10 else ""
                return (f"argument {key!r} of tool {self.name!r} must be one of "
                        f"{shown}{more}")
            if (self.extra_sorts is not None
                    and self.fact_schema.field_spec(f"arg.{key}") is None
                    and not _value_has_sorts(value, self.extra_sorts)):
                return (f"argument {key!r} of tool {self.name!r}: expected "
                        f"{' or '.join(self.extra_sorts)}")
        return None


def tool_spec(name: str, upstream: str, upstream_name: str, input_schema: Any) -> ToolSpec:
    """Build the spec of an exposed tool from the input schema of its upstream.

    Each top-level property ``p`` becomes the field ``arg.p`` with the sorts of
    its ``type``; ``required`` properties are required fields. An argument the
    schema does not declare is refused, unless the schema explicitly allows it
    (``additionalProperties`` true or a schema, or ``patternProperties``):
    the schema the guard advertises says ``additionalProperties: false`` when
    the upstream's schema said nothing.
    """
    schema: Mapping[str, Any] = input_schema if isinstance(input_schema, Mapping) else {}
    properties = schema.get("properties")
    properties = properties if isinstance(properties, Mapping) else {}
    listed = schema.get("required")
    required_names = [r for r in listed if isinstance(r, str)] if isinstance(listed, list) else []
    additional = schema.get("additionalProperties")
    extra_allowed = (additional is True or isinstance(additional, Mapping)
                     or isinstance(schema.get("patternProperties"), Mapping))
    required: dict[str, tuple[str, ...]] = dict(CALL_FIELDS)
    optional: dict[str, tuple[str, ...]] = {}
    enums: dict[str, tuple[Any, ...]] = {}
    for prop, sub in properties.items():
        if type(prop) is not str:
            continue
        target = required if prop in required_names else optional
        target[f"arg.{prop}"] = sorts_of(sub)
        if isinstance(sub, Mapping):
            if isinstance(sub.get("enum"), list) and sub["enum"]:
                enums[prop] = tuple(sub["enum"])
            elif "const" in sub:
                enums[prop] = (sub["const"],)
    for prop in required_names:
        required.setdefault(f"arg.{prop}", ("any",))
    advertised = dict(schema) if schema else {"type": "object"}
    if not extra_allowed and "additionalProperties" not in advertised:
        advertised["additionalProperties"] = False
    extra_sorts = None
    if extra_allowed:
        extra_sorts = sorts_of(additional) if isinstance(additional, Mapping) else ("any",)
    return ToolSpec(
        name=name, upstream=upstream, upstream_name=upstream_name,
        input_schema=advertised,
        fact_schema=FactSchema(call_type(name), required=required, optional=optional,
                               extra="allow" if extra_allowed else "forbid"),
        enums=enums, extra_sorts=extra_sorts,
    )


def schema_message(exc: FactSchemaError, tool: str) -> str:
    """A FactSchemaError of a tool call, in the words of the tool's arguments."""
    name = exc.field
    if name is not None and name.startswith("arg."):
        argument = name[4:]
        if exc.problem == "field is not declared in the schema":
            return (f"argument {argument!r} is not declared in the input schema of tool "
                    f"{tool!r} (the guard refuses undeclared arguments)")
        if exc.problem == "required field is missing":
            return f"argument {argument!r} of tool {tool!r} is required"
        return f"argument {argument!r} of tool {tool!r}: {exc.problem}"
    return f"tool {tool!r}: {exc}"


def argument_limits(arguments: Mapping[str, Any], max_bytes: int, max_nodes: int
                    ) -> str | None:
    """Why the arguments exceed a limit, or None.

    Counts every JSON value (containers and scalars) without recursion and
    stops at the first limit exceeded: the number of values, the nesting of
    objects and arrays, and the size of integers, with the bounds of
    sinmonto values; then measures the compact UTF-8 JSON encoding.
    """
    nodes = 0
    # (value, level): the fact payload is level 1 and its "arguments" object
    # level 2; sinmonto values nest at most MAX_DEPTH levels of containers.
    stack: list[tuple[Any, int]] = [(arguments, 2)]
    while stack:
        value, level = stack.pop()
        nodes += 1
        if nodes > max_nodes:
            return f"the arguments hold more than {max_nodes} JSON values (limit max_argument_nodes)"
        if isinstance(value, Mapping) or isinstance(value, (list, tuple)):
            if level > MAX_DEPTH:
                return (f"the arguments nest objects and arrays more than {MAX_DEPTH - 1} "
                        "levels deep, counting the arguments object (bound of sinmonto values)")
            children = value.values() if isinstance(value, Mapping) else value
            stack.extend((v, level + 1) for v in children)
        elif type(value) is int and value.bit_length() > MAX_INT_BITS:
            return (f"an integer of the arguments has more than {MAX_INT_BITS} bits "
                    "(bound of sinmonto values)")
    try:
        size = len(json.dumps(arguments, ensure_ascii=False, separators=(",", ":"),
                              default=repr).encode("utf-8", "surrogatepass"))
    except (ValueError, TypeError, RecursionError) as exc:
        return f"the arguments cannot be measured as JSON ({type(exc).__name__})"
    if size > max_bytes:
        return (f"the arguments take {size} bytes in JSON, more than {max_bytes} "
                "(limit max_argument_bytes)")
    return None
