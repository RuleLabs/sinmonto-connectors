"""Type-aware deep comparison: ``==`` alone does not see that a tuple came
back as a list, that ``Decimal("1.20")`` came back as ``Decimal("1.2")`` or
that ``True`` came back as ``1``."""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from sinmonto import Fact, FrozenContext


def _kind(v: Any) -> str:
    t = type(v)
    if isinstance(v, Mapping):
        return "dict"
    if isinstance(v, list):
        return "list"
    if t is tuple:
        return "tuple"
    if t is frozenset:
        return "frozenset"
    if isinstance(v, (set, frozenset)):
        # a set, or the Core's frozen form of a set
        return "set"
    return f"{t.__module__}.{t.__qualname__}"


def typed_diff(a: Any, b: Any, path: str = "value") -> str | None:
    """Return a description of the first difference, or None if equal."""
    if isinstance(a, Fact) and isinstance(b, Fact):
        for name in ("fact_id", "entity_id", "fact_type", "timestamp", "causality"):
            d = typed_diff(getattr(a, name), getattr(b, name), f"{path}.{name}")
            if d:
                return d
        return typed_diff(a.payload, b.payload, f"{path}.payload")
    if isinstance(a, FrozenContext) and isinstance(b, FrozenContext):
        for name in ("entity_id", "version", "timestamp", "causality", "values"):
            d = typed_diff(getattr(a, name), getattr(b, name), f"{path}.{name}")
            if d:
                return d
        return None
    ka, kb = _kind(a), _kind(b)
    if ka != kb:
        return f"{path}: type {ka} != {kb}"
    if ka == "dict":
        ia, ib = list(a.items()), list(b.items())
        if len(ia) != len(ib):
            return f"{path}: {len(ia)} keys != {len(ib)} keys"
        for (k1, v1), (k2, v2) in zip(ia, ib):
            d = typed_diff(k1, k2, f"{path}<key>")
            if d:
                return f"{d} (key order or value)"
            d = typed_diff(v1, v2, f"{path}[{k1!r}]")
            if d:
                return d
        return None
    if ka in ("list", "tuple"):
        if len(a) != len(b):
            return f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = typed_diff(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    if ka in ("set", "frozenset"):
        # Elements of supported types compare by == and hash; check that each
        # element of a has an element of b of the same type and value.
        if len(a) != len(b):
            return f"{path}: size {len(a)} != {len(b)}"
        rest = list(b)
        for x in a:
            for j, y in enumerate(rest):
                if typed_diff(x, y) is None:
                    del rest[j]
                    break
            else:
                return f"{path}: element {x!r} missing"
        return None
    if isinstance(a, Decimal):
        return None if str(a) == str(b) else f"{path}: {a!r} != {b!r}"
    if isinstance(a, float):
        if math.isnan(a) and math.isnan(b):
            return None
        if a == b and math.copysign(1, a) == math.copysign(1, b):
            return None
        return f"{path}: {a!r} != {b!r}"
    return None if a == b else f"{path}: {a!r} != {b!r}"


def assert_typed_equal(testcase: Any, a: Any, b: Any) -> None:
    diff = typed_diff(a, b)
    if diff is not None:
        testcase.fail(f"values differ: {diff}")
