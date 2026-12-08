"""Input events: JSON objects describing a fact and a signal.

An event is only data: it is parsed with ``json.loads`` and checked field by
field; nothing in it is evaluated or imported.

    {
      "entity_id": "sensor-12",
      "fact": {"type": "reading", "payload": {...},
               "id": "<uuid>", "timestamp": "1767225600.5", "causality": []},
      "signal": {"type": "reading_received", "id": "<uuid>", "timestamp": "..."}
    }
"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

from sinmonto import Fact, Signal

EVENT_KEYS = frozenset({"entity_id", "fact", "signal"})
FACT_KEYS = frozenset({"type", "payload", "id", "timestamp", "causality"})
SIGNAL_KEYS = frozenset({"type", "id", "timestamp"})

#: Namespace of the identifiers derived with ``--now`` (UUID version 5).
ID_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://github.com/RuleLabs/sinmonto-connectors/sinmonto-cli")


class InputError(ValueError):
    """An event is not valid JSON or does not follow the event format."""


def _reject_constant(name: str) -> Any:
    raise InputError(f"invalid JSON: {name} is not allowed")


def parse_json(text: str, *, decimal: bool) -> Any:
    """Parse strict JSON (no NaN or Infinity). Non-integer numbers become
    ``float``, or ``Decimal`` with ``decimal=True``."""
    try:
        return json.loads(text, parse_float=Decimal if decimal else float,
                          parse_constant=_reject_constant)
    except InputError:
        raise
    except (ValueError, RecursionError) as exc:
        hint = " (several events? use --batch, one per line)" if "Extra data" in str(exc) else ""
        raise InputError(f"invalid JSON: {exc}{hint}") from None


def _object(value: Any, where: str, allowed: frozenset[str]) -> dict:
    if type(value) is not dict:
        raise InputError(f"{where}: expected a JSON object")
    unknown = sorted(set(value) - allowed)
    if unknown:
        raise InputError(f"{where}: unknown field(s) {', '.join(unknown)}; "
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
    if type(value) is bool or not isinstance(value, (str, int, float, Decimal)):
        raise InputError(f"{where}: expected a number or a numeric string")
    try:
        result = Decimal(repr(value)) if type(value) is float else Decimal(value)
    except (InvalidOperation, ValueError):
        raise InputError(f"{where}: not a number") from None
    if not result.is_finite():
        raise InputError(f"{where}: must be finite")
    return result


def _canonical(event: dict) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":"), default=str,
                      ensure_ascii=True)


def build_signal(event: Any, *, now: Decimal, index: int, deterministic: bool) -> Signal:
    """Check an event and build the ``Signal`` (with its ``Fact``) it describes.

    Missing timestamps take ``now``. Missing identifiers are random, or, when
    ``deterministic`` (``--now``), derived from the event number and its
    canonical JSON, so that the same input gives the same identifiers.
    """
    event = _object(event, "event", EVENT_KEYS)
    if "entity_id" not in event:
        raise InputError("event: missing field entity_id")
    entity_id = _text(event["entity_id"], "event.entity_id")

    def new_id(role: str) -> uuid.UUID:
        if deterministic:
            return uuid.uuid5(ID_NAMESPACE, f"{index}\n{role}\n{_canonical(event)}")
        return uuid.uuid4()

    fact = None
    if event.get("fact") is not None:
        raw = _object(event["fact"], "event.fact", FACT_KEYS)
        for key in ("type", "payload"):
            if key not in raw:
                raise InputError(f"event.fact: missing field {key}")
        fact_type = _text(raw["type"], "event.fact.type")
        if type(raw["payload"]) is not dict:
            raise InputError("event.fact.payload: expected a JSON object")
        causality = raw.get("causality", [])
        if type(causality) is not list:
            raise InputError("event.fact.causality: expected a list of UUID strings")
        try:
            fact = Fact(
                fact_id=_uuid(raw["id"], "event.fact.id") if "id" in raw else new_id("fact"),
                entity_id=entity_id,
                fact_type=fact_type,
                _payload=raw["payload"],
                timestamp=_timestamp(raw["timestamp"], "event.fact.timestamp")
                if "timestamp" in raw else now,
                causality=tuple(_uuid(c, f"event.fact.causality[{i}]")
                                for i, c in enumerate(causality)),
            )
        except InputError:
            raise
        except (ValueError, TypeError) as exc:  # e.g. a payload nested too deeply
            raise InputError(f"event.fact.payload: {exc}") from None

    raw_signal = _object(event.get("signal") or {}, "event.signal", SIGNAL_KEYS)
    default_type = fact.fact_type if fact is not None else "timer"
    signal_type = _text(raw_signal["type"], "event.signal.type") if "type" in raw_signal \
        else default_type
    return Signal(
        signal_id=_uuid(raw_signal["id"], "event.signal.id") if "id" in raw_signal
        else new_id("signal"),
        fact=fact,
        signal_type=signal_type,
        timestamp=_timestamp(raw_signal["timestamp"], "event.signal.timestamp")
        if "timestamp" in raw_signal else now,
        entity_id=entity_id,
    )
