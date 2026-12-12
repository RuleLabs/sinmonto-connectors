"""Typing of tool calls from the input schemas of the upstream servers, and
the size limits of the arguments."""

from __future__ import annotations

import math
import unittest
from decimal import Decimal
from typing import Any
from uuid import uuid4

import _support  # noqa: F401
from sinmonto import Fact

from sinmonto_mcp._schema import (
    CALL_FIELDS,
    MAX_DEPTH,
    MAX_INT_BITS,
    argument_limits,
    json_equal,
    sorts_of,
    tool_spec,
)


def nested(levels: int) -> dict[str, Any]:
    """Arguments that nest `levels` objects and arrays, counting the
    arguments object itself."""
    value: Any = 1
    for _ in range(levels - 1):
        value = [value]
    return {"x": value}


def core_accepts(arguments: dict[str, Any]) -> bool:
    payload = {"arguments": arguments, **{f"arg.{k}": v for k, v in arguments.items()}}
    try:
        Fact(fact_id=uuid4(), entity_id="s", fact_type="t", _payload=payload,
             timestamp=Decimal(1))
    except (TypeError, ValueError):
        return False
    return True


class SortsTest(unittest.TestCase):
    def test_sorts_of_json_schemas(self) -> None:
        cases = [
            ({"type": "string"}, ("text",)),
            ({"type": "integer"}, ("integer",)),
            ({"type": ["integer", "null"]}, ("integer", "null")),
            ({"type": ["integer", "number"]}, ("number",)),
            ({"type": "array", "items": {"type": "string"}}, ("sequence",)),
            ({"type": "object"}, ("mapping",)),
            ({"enum": [1, "a", None]}, ("number", "text", "null")),
            ({"const": True}, ("bool",)),
            ({"anyOf": [{"type": "string"}, {"type": "integer"}]}, ("text", "integer")),
            ({"oneOf": [{"type": "string"}, {}]}, ("any",)),
            ({}, ("any",)),
            ({"type": "foo"}, ("any",)),
            ({"type": 3}, ("any",)),
            ({"$ref": "#/defs/x"}, ("any",)),
            ("not a schema", ("any",)),
        ]
        for schema, expected in cases:
            with self.subTest(schema=schema):
                self.assertEqual(sorts_of(schema), expected)

    def test_json_equality(self) -> None:
        self.assertTrue(json_equal(1, 1.0))
        self.assertFalse(json_equal(True, 1))
        self.assertFalse(json_equal(0, False))
        self.assertFalse(json_equal(math.nan, math.nan))
        self.assertFalse(json_equal("1", 1))
        self.assertFalse(json_equal(None, 0))
        self.assertTrue(json_equal({"a": [1, {"b": None}]}, {"a": [1.0, {"b": None}]}))
        self.assertFalse(json_equal({"a": 1}, {"a": 1, "b": 2}))
        self.assertFalse(json_equal([1], [1, 1]))


class ToolSpecTest(unittest.TestCase):
    def test_properties_become_typed_fields(self) -> None:
        spec = tool_spec("w", "up", "write", {
            "type": "object",
            "properties": {"path": {"type": "string"}, "mode": {"type": "integer"},
                           "kind": {"enum": ["a", "b"]}},
            "required": ["path", "flag"],
        })
        schema = spec.fact_schema
        self.assertEqual((spec.fact_type, schema.extra), ("mcp.tool_call/w", "forbid"))
        self.assertEqual(schema.field_spec("arg.path"), (("text",), True))
        self.assertEqual(schema.field_spec("arg.mode"), (("integer",), False))
        self.assertEqual(schema.field_spec("arg.flag"), (("any",), True))  # required, untyped
        for name, sorts in CALL_FIELDS.items():
            got_sorts, required = schema.field_spec(name)
            self.assertEqual((set(got_sorts), required), (set(sorts), True))
        self.assertEqual(spec.enums, {"kind": ("a", "b")})
        # the guard refuses undeclared arguments, and says so to the client
        self.assertIs(spec.input_schema["additionalProperties"], False)

    def test_undeclared_arguments_only_when_the_schema_allows_them(self) -> None:
        for extra in ({"additionalProperties": True}, {"additionalProperties": {}},
                      {"patternProperties": {"^x": {}}}):
            with self.subTest(extra=extra):
                spec = tool_spec("t", "u", "t", {"type": "object", **extra})
                self.assertEqual(spec.fact_schema.extra, "allow")
                self.assertNotEqual(spec.input_schema.get("additionalProperties"), False)
        spec = tool_spec("t", "u", "t", {"type": "object", "additionalProperties": False})
        self.assertEqual(spec.fact_schema.extra, "forbid")
        spec = tool_spec("t", "u", "t", None)
        self.assertEqual(spec.input_schema, {"type": "object", "additionalProperties": False})

    def test_argument_problems(self) -> None:
        spec = tool_spec("t", "u", "t", {
            "type": "object", "properties": {"k": {"enum": [1, "a"]}, "c": {"const": None}},
            "additionalProperties": {"type": "integer"}})
        self.assertIsNone(spec.argument_problem({"k": 1.0, "c": None, "n": 3}))
        self.assertIn("must be one of 1, \"a\"", spec.argument_problem({"k": True}))
        self.assertIn("must be one of null", spec.argument_problem({"c": 0}))
        self.assertIn("argument 'n' of tool 't': expected integer",
                      spec.argument_problem({"n": 1.5}))


class LimitsTest(unittest.TestCase):
    def test_bounds_are_those_of_sinmonto_values(self) -> None:
        big = 10**9
        for levels in (MAX_DEPTH - 2, MAX_DEPTH - 1, MAX_DEPTH, MAX_DEPTH + 1):
            arguments = nested(levels)
            with self.subTest(levels=levels):
                ok = argument_limits(arguments, big, big) is None
                self.assertEqual(ok, levels <= MAX_DEPTH - 1)
                self.assertEqual(ok, core_accepts(arguments))
        for bits in (MAX_INT_BITS - 1, MAX_INT_BITS, MAX_INT_BITS + 1):
            for sign in (1, -1):
                arguments = {"n": sign * (2**bits - 1)}
                with self.subTest(bits=bits, sign=sign):
                    ok = argument_limits(arguments, big, big) is None
                    self.assertEqual(ok, bits <= MAX_INT_BITS)
                    self.assertEqual(ok, core_accepts(arguments))

    def test_count_and_size(self) -> None:
        self.assertIsNone(argument_limits({"a": [1, 2]}, 100, 4))
        self.assertIn("more than 3 JSON values", argument_limits({"a": [1, 2]}, 100, 3))
        self.assertIsNone(argument_limits({"s": "é"}, 10, 10))  # {"s":"é"} is 10 bytes
        self.assertIn("take 11 bytes", argument_limits({"s": "éa"}, 10, 10))
        self.assertIsNone(argument_limits({"s": "\ud800"}, 100, 10))  # lone surrogate

    def test_no_recursion_on_deep_input(self) -> None:
        value: Any = 1
        for _ in range(100_000):
            value = [value]
        self.assertIn("levels deep", argument_limits({"x": value}, 10**9, 10**9))


if __name__ == "__main__":
    unittest.main()
