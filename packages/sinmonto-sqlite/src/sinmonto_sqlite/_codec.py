"""Typed JSON encoding of stored values. Never pickle.

Reading a database only runs ``json.loads`` and the constructors of the
known types below: opening a file never executes code from it.

Encoding (format version 1):

- ``None``, ``bool``, ``int``, ``str`` and finite ``float``: native JSON;
- every other value is a JSON object ``{"t": <tag>, "v": <value>}``. Since
  mappings are tagged too, a JSON object is always a tag, never user data;
- ``list``: JSON array.

Tags: ``float`` (non-finite), ``decimal``, ``uuid``, ``bytes`` (base64),
``tuple``, ``dict`` (list of ``[key, value]`` pairs: order kept, non-string
keys allowed), ``set``, ``frozenset`` (elements sorted by their encoding, so
the output is deterministic).
"""

from __future__ import annotations

import base64
import binascii
import json
import math
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sinmonto import FrozenContext

from ._errors import UnsupportedValueError

# The type under which the Core exposes a frozen ``set``, obtained through
# the public API (core-spec.md section 6: a frozen set reads back as a
# frozenset and becomes a set again when thawed). No private name is
# imported. The fidelity tests fail if a future Core changes this.
_CORE_FROZEN_SET = type(
    FrozenContext(
        entity_id="", version=0, values={"s": set()}, causality=(),
        timestamp=Decimal(0),
    ).values["s"]
)

#: Types that the SQLite stores accept, inside payloads, context values and
#: causality tuples. Exact types: subclasses (``IntEnum``, ``namedtuple``,
#: ``str`` subclasses...) are refused, because they would not come back with
#: their type. Mappings and lists are accepted whatever their class, because
#: the sinmonto Core has already converted them to its own frozen mapping and
#: list types before a store sees them.
SUPPORTED_TYPES: tuple[str, ...] = (
    "None",
    "bool",
    "int",
    "float",
    "str",
    "bytes",
    "decimal.Decimal",
    "uuid.UUID",
    "list",
    "tuple",
    "dict (any mapping)",
    "set",
    "frozenset",
)

_SUPPORTED_TEXT = ", ".join(SUPPORTED_TYPES)

# Above this size, str(int) may hit sys.get_int_max_str_digits(): such an
# integer could be written but not read back, so it is refused instead.
_BIG_INT_BITS = 2000


class CodecError(ValueError):
    """Stored text that is not valid format-1 data (corrupted row)."""


def encode(value: Any, root: str) -> str:
    """Encode ``value`` as format-1 JSON text; ``root`` names it in errors."""
    return json.dumps(
        _enc(value, root),
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _unsupported(path: str, value: Any, why: str | None = None) -> UnsupportedValueError:
    detail = why or f"{type(value).__module__}.{type(value).__qualname__} is not supported"
    return UnsupportedValueError(
        f"{path}: {detail}; supported types: {_SUPPORTED_TEXT}"
    )


def _key_label(key: Any) -> str:
    # The path shows string and integer keys (structure), not other keys,
    # which could be data.
    if type(key) is str or type(key) is int:
        return f"[{key!r}]"
    return "[<key>]"


def _enc(v: Any, path: str) -> Any:
    t = type(v)
    if v is None or t is bool or t is str:
        return v
    if t is int:
        if v.bit_length() > _BIG_INT_BITS:
            try:
                str(v)
            except ValueError:
                raise _unsupported(
                    path, v, "integer too large to be read back "
                    "(sys.get_int_max_str_digits())"
                ) from None
        return v
    if t is float:
        if math.isfinite(v):
            return v
        if v != v:
            return {"t": "float", "v": "nan"}
        return {"t": "float", "v": "inf" if v > 0 else "-inf"}
    if t is Decimal:
        return {"t": "decimal", "v": str(v)}
    if t is UUID:
        return {"t": "uuid", "v": str(v)}
    if t is bytes:
        return {"t": "bytes", "v": base64.b64encode(v).decode("ascii")}
    if isinstance(v, Mapping):
        pairs = []
        for key, item in v.items():
            label = path + _key_label(key)
            pairs.append([_enc(key, label + "<key>"), _enc(item, label)])
        return {"t": "dict", "v": pairs}
    if isinstance(v, list):
        return [_enc(item, f"{path}[{i}]") for i, item in enumerate(v)]
    if t is tuple:
        return {"t": "tuple", "v": [_enc(item, f"{path}[{i}]") for i, item in enumerate(v)]}
    if t is frozenset or t is set or t is _CORE_FROZEN_SET:
        # A real frozenset stays a frozenset; a set (frozen by the Core or
        # not) comes back as a set, which the Core freezes again.
        tag = "frozenset" if t is frozenset else "set"
        items = [_enc(item, path + "{...}") for item in v]
        items.sort(key=_sort_key)
        return {"t": tag, "v": items}
    raise _unsupported(path, v)


def _sort_key(encoded: Any) -> str:
    return json.dumps(encoded, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def decode(text: str) -> Any:
    """Decode format-1 JSON text. Raises ``CodecError`` on invalid data."""
    try:
        data = json.loads(text, parse_constant=_reject_constant)
        return _dec(data)
    except CodecError:
        raise
    except (ValueError, TypeError, KeyError, IndexError, RecursionError,
            InvalidOperation, binascii.Error) as exc:
        raise CodecError(f"invalid stored value: {exc}") from exc


def _reject_constant(name: str) -> Any:
    raise CodecError(f"invalid stored value: unexpected JSON constant {name}")


def _dec(o: Any) -> Any:
    t = type(o)
    if o is None or t is bool or t is int or t is float or t is str:
        return o
    if t is list:
        return [_dec(x) for x in o]
    if t is dict:
        if set(o) != {"t", "v"}:
            raise CodecError("invalid stored value: malformed tag")
        tag, v = o["t"], o["v"]
        if tag == "dict":
            result = {}
            for pair in v:
                if type(pair) is not list or len(pair) != 2:
                    raise CodecError("invalid stored value: malformed mapping")
                result[_dec(pair[0])] = _dec(pair[1])
            return result
        if tag == "tuple":
            return tuple(_dec(x) for x in _as_list(v))
        if tag == "set":
            return {_dec(x) for x in _as_list(v)}
        if tag == "frozenset":
            return frozenset(_dec(x) for x in _as_list(v))
        if tag == "decimal":
            return Decimal(_as_str(v))
        if tag == "uuid":
            return UUID(_as_str(v))
        if tag == "bytes":
            return base64.b64decode(_as_str(v), validate=True)
        if tag == "float":
            special = {"nan": math.nan, "inf": math.inf, "-inf": -math.inf}
            if v not in special:
                raise CodecError("invalid stored value: malformed float")
            return special[v]
        raise CodecError(f"invalid stored value: unknown tag {tag!r}")
    raise CodecError("invalid stored value")


def _as_list(v: Any) -> list:
    if type(v) is not list:
        raise CodecError("invalid stored value: expected a list")
    return v


def _as_str(v: Any) -> str:
    if type(v) is not str:
        raise CodecError("invalid stored value: expected a string")
    return v
