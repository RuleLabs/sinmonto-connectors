"""Input events: JSON objects describing a fact and a signal.

An event is only data: it is parsed as strict JSON and checked field by
field; nothing in it is evaluated or imported.

    {
      "entity_id": "sensor-12",
      "fact": {"type": "reading", "payload": {...},
               "id": "<uuid>", "timestamp": "1767225600.5", "causality": []},
      "signal": {"type": "reading_received", "id": "<uuid>", "timestamp": "..."}
    }

The payload is a JSON object (``--payloads json``, the default) or the
format-1 encoding of a mapping (``--payloads format1``), which can hold every
value of the sinmonto universe (decimals, dates, UUIDs, bytes, tuples,
sets...).
"""

from __future__ import annotations

import json
import math
import uuid
from decimal import Context, Decimal, InvalidOperation
from typing import Any

from sinmonto import Fact, Signal, codec

EVENT_KEYS = frozenset({"entity_id", "fact", "signal"})
FACT_KEYS = frozenset({"type", "payload", "id", "timestamp", "causality"})
SIGNAL_KEYS = frozenset({"type", "id", "timestamp"})

#: How fact payloads are written in the events.
PAYLOAD_FORMATS = ("json", "format1")

#: Namespace of the identifiers derived with ``--now`` (UUID version 5).
ID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL,
                          "https://github.com/RuleLabs/sinmonto-connectors/sinmonto-cli")

# Text of a Decimal that does not depend on the decimal context of the thread.
_decimal_text = Context(capitals=1).to_sci_string

# Canonical writing of format 1 (codec-format.md, section 3), used to read a
# format-1 payload whatever its whitespace and number spelling in the event.
_canonical = json.JSONEncoder(ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode


class InputError(ValueError):
    """An event is not valid JSON or does not follow the event format."""


def _reject_constant(name: str) -> Any:
    raise InputError(f"invalid JSON: {name} is not allowed")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InputError(f"invalid JSON: duplicate key {json.dumps(key)} in an object")
        result[key] = value
    return result


def parse_json(text: str) -> Any:
    """Parse strict JSON: no ``NaN`` or ``Infinity``, no duplicate key in an
    object. A number with a fraction or an exponent is read exactly, as a
    ``Decimal``; an integer as an ``int``."""
    try:
        return json.loads(text, parse_float=Decimal, parse_constant=_reject_constant,
                          object_pairs_hook=_unique_keys)
    except InputError:
        raise
    except (ValueError, RecursionError) as exc:
        hint = " (several events? use --batch, one per line)" if "Extra data" in str(exc) else ""
        raise InputError(f"invalid JSON: {exc}{hint}") from None


def _member(path: str, key: str) -> str:
    return f"{path}.{key}" if key.isidentifier() else f"{path}[{json.dumps(key)}]"


def _numbers_to_floats(holder: dict[str, Any], key: str, path: str, problem: str) -> None:
    """Replace, in place, every ``Decimal`` of the parsed JSON value
    ``holder[key]`` by the nearest float; a number too large for a float is
    refused (``problem`` says why). Iterative: any depth ``json.loads``
    accepted is walked; ``Fact`` refuses more than 100 levels afterwards."""
    stack: list[tuple[Any, Any, str]] = [(holder, key, path)]
    while stack:
        container, k, where = stack.pop()
        value = container[k]
        t = type(value)
        if t is Decimal:
            number = float(value)
            if not math.isfinite(number):
                raise InputError(f"{where}: the number {_decimal_text(value)} {problem}")
            container[k] = number
        elif t is dict:
            stack.extend(reversed([(value, name, _member(where, name)) for name in value]))
        elif t is list:
            stack.extend(reversed([(value, i, f"{where}[{i}]") for i in range(len(value))]))


def _payload(raw: dict[str, Any], *, payloads: str, decimal: bool) -> Any:
    where = "event.fact.payload"
    if payloads == "format1":
        _numbers_to_floats(raw, "payload", where,
                           "is too large for a float: not a format-1 number "
                           "(write a decimal as {\"t\":\"decimal\",\"v\":\"...\"})")
        try:
            value = codec.decode(_canonical(raw["payload"]))
        except codec.CodecError as exc:
            raise InputError(f"{where}: {exc}") from None
        if type(value) is not dict:
            raise InputError(f"{where}: expected the format-1 encoding of a mapping, "
                             '{"t":"dict","v":[[key,value],...]}')
        return value
    if type(raw["payload"]) is not dict:
        raise InputError(f"{where}: expected a JSON object")
    if not decimal:
        _numbers_to_floats(raw, "payload", where,
                           "is too large for a float; use --decimal to read numbers exactly")
    return raw["payload"]


def _object(value: Any, where: str, allowed: frozenset[str]) -> dict:
    if type(value) is not dict:
        raise InputError(f"{where}: expected a JSON object")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise InputError(f"{where}: unknown field(s) {', '.join(map(json.dumps, unknown))}; "
                         f"allowed: {', '.join(sorted(allowed))}")
    return value


def _text(value: Any, where: str) -> str:
    if type(value) is not str or not value:
        raise InputError(f"{where}: expected a non-empty string")
    return value


def _uuid(value: Any, where: str) -> uuid.UUID:
    if type(value) is not str:
        raise InputError(f"{where}: expected a UUID string")
    try:
        return uuid.UUID(value)
    except ValueError:
        raise InputError(f"{where}: not a valid UUID") from None


def _timestamp(value: Any, where: str) -> Decimal:
    """A JSON number (read exactly) or a numeric string, as a finite Decimal."""
    if type(value) is int or type(value) is Decimal:
        result = Decimal(value)
    elif type(value) is str:
        try:
            result = Decimal(value)
        except (InvalidOperation, ValueError):
            raise InputError(f"{where}: not a number") from None
    else:
        raise InputError(f"{where}: expected a number or a numeric string")
    if not result.is_finite():
        raise InputError(f"{where}: must be finite")
    return result


def build_signal(event: Any, *, text: str, now: Decimal, index: int, deterministic: bool,
                 payloads: str = "json", decimal: bool = False) -> Signal:
    """Check an event (parsed by ``parse_json`` from ``text``) and build the
    ``Signal`` (with its ``Fact``) it describes.

    Missing timestamps take ``now``. Missing identifiers are random, or, when
    ``deterministic`` (``--now``), derived from the event number, the payload
    format and the text of the event, so that the same input gives the same
    identifiers.
    """
    event = _object(event, "event", EVENT_KEYS)
    if "entity_id" not in event:
        raise InputError("event: missing field entity_id")
    entity_id = _text(event["entity_id"], "event.entity_id")
    mode = "format1" if payloads == "format1" else ("json-decimal" if decimal else "json")
    source = text.strip()

    def new_id(role: str) -> uuid.UUID:
        if deterministic:
            return uuid.uuid5(ID_NAMESPACE, f"{index}\n{role}\n{mode}\n{source}")
        return uuid.uuid4()

    fact = None
    if event.get("fact") is not None:
        raw = _object(event["fact"], "event.fact", FACT_KEYS)
        for key in ("type", "payload"):
            if key not in raw:
                raise InputError(f"event.fact: missing field {key}")
        fact_type = _text(raw["type"], "event.fact.type")
        payload = _payload(raw, payloads=payloads, decimal=decimal)
        causality = raw.get("causality", [])
        if type(causality) is not list:
            raise InputError("event.fact.causality: expected a list of UUID strings")
        links = tuple(_uuid(c, f"event.fact.causality[{i}]") for i, c in enumerate(causality))
        fact_id = _uuid(raw["id"], "event.fact.id") if "id" in raw else new_id("fact")
        timestamp = (_timestamp(raw["timestamp"], "event.fact.timestamp")
                     if "timestamp" in raw else now)
        try:
            fact = Fact(fact_id, entity_id, fact_type, payload, timestamp, links)
        except (ValueError, TypeError) as exc:  # e.g. a payload nested too deeply
            raise InputError(f"event.fact.payload: {exc}") from None

    signal = event.get("signal")
    raw_signal = {} if signal is None else _object(signal, "event.signal", SIGNAL_KEYS)
    default_type = fact.fact_type if fact is not None else "timer"
    signal_type = (_text(raw_signal["type"], "event.signal.type") if "type" in raw_signal
                   else default_type)
    return Signal(
        signal_id=_uuid(raw_signal["id"], "event.signal.id") if "id" in raw_signal
        else new_id("signal"),
        fact=fact,
        signal_type=signal_type,
        timestamp=_timestamp(raw_signal["timestamp"], "event.signal.timestamp")
        if "timestamp" in raw_signal else now,
        entity_id=entity_id,
    )
