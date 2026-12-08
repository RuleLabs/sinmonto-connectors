"""Output: decisions as JSON objects, or as an ASCII text tree.

Values that JSON cannot hold are converted (not a lossless round trip):
``Decimal`` -> exact string, ``UUID`` -> string, ``bytes`` -> base64 string,
tuple -> array, sets -> array sorted by the elements' JSON text, non-finite
float -> ``"NaN"``, ``"Infinity"`` or ``"-Infinity"``, any other object ->
its ``repr``, non-string mapping keys -> strings.
"""

from __future__ import annotations

import base64
import json
import math
from collections.abc import Mapping
from decimal import Decimal
from typing import Any, Iterable
from uuid import UUID

from sinmonto import ConditionTrace, Decision, FrozenContext

DECISION_SCHEMA = "sinmonto-cli.decision.v1"
ERROR_SCHEMA = "sinmonto-cli.error.v1"
CHECK_SCHEMA = "sinmonto-cli.check.v1"


def json_value(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        if math.isfinite(v):
            return v
        return "NaN" if v != v else ("Infinity" if v > 0 else "-Infinity")
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, UUID):
        return str(v)
    if isinstance(v, bytes):
        return base64.b64encode(v).decode("ascii")
    if isinstance(v, Mapping):
        return {k if isinstance(k, str) else str(json_value(k)): json_value(x)
                for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [json_value(x) for x in v]
    if isinstance(v, (set, frozenset)):
        return sorted((json_value(x) for x in v), key=_json_text)
    return repr(v)


def _json_text(v: Any) -> str:
    return json.dumps(v, sort_keys=True, ensure_ascii=True)


def dumps(record: Any, *, pretty: bool) -> str:
    return json.dumps(record, ensure_ascii=True, indent=2 if pretty else None,
                      separators=None if pretty else (",", ":"))


def condition_dict(node: ConditionTrace) -> dict[str, Any]:
    return {
        "kind": node.kind,
        "description": node.description,
        "result": node.result,
        "actual_value": json_value(node.actual_value),
        "children": [condition_dict(c) for c in node.children],
    }


def decision_record(decision: Decision, *, priorities: Mapping[str, int],
                    context: FrozenContext | None, omit_trace_id: bool) -> dict[str, Any]:
    trace = decision.trace
    trace_out: dict[str, Any] = {}
    if not omit_trace_id:
        trace_out["trace_id"] = str(trace.trace_id)
    trace_out["evaluation_order"] = list(trace.evaluation_order)
    trace_out["rules"] = [
        {
            "rule_id": rt.rule_id,
            "priority": priorities.get(rt.rule_id),
            "matched": rt.matched,
            "hop": rt.hop,
            "trigger_signal_id": str(rt.trigger_signal_id) if rt.trigger_signal_id else None,
            "condition": condition_dict(rt.condition_tree),
        }
        for rt in trace.rule_traces
    ]
    return {
        "schema": DECISION_SCHEMA,
        "signal_id": str(decision.signal_id),
        "entity_id": decision.entity_id,
        "effects": [
            {"effect_type": e.effect_type, "rule_id": e.rule_id,
             "payload": json_value(e.payload)}
            for e in decision.effects
        ],
        "has_errors": decision.has_errors,
        "context_version": decision.context_version,
        "context": json_value(context.values) if context is not None else None,
        "evaluated_at": str(context.timestamp) if context is not None else None,
        "trace": trace_out,
    }


def error_record(line: int, code: str, message: str) -> dict[str, Any]:
    return {"schema": ERROR_SCHEMA, "line": line, "error": {"code": code, "message": message}}


# -- text ------------------------------------------------------------------

def display(v: Any) -> str:
    """A deterministic, readable form of a value (sets are sorted)."""
    if isinstance(v, Mapping):
        return "{" + ", ".join(f"{display(k)}: {display(x)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(display(x) for x in v) + "]"
    if isinstance(v, tuple):
        inner = ", ".join(display(x) for x in v)
        return f"({inner},)" if len(v) == 1 else f"({inner})"
    if isinstance(v, (set, frozenset)):
        if not v:
            return "set()"
        return "{" + ", ".join(sorted(display(x) for x in v)) + "}"
    return repr(v)


def _condition_lines(node: ConditionTrace, indent: int) -> Iterable[str]:
    pad = " " * indent
    line = f"{pad}{node.description} -> {node.result}"
    if node.kind == "field" and node.actual_value is not None:
        line += f" (actual: {display(node.actual_value)})"
    yield line
    for child in node.children:
        yield from _condition_lines(child, indent + 2)


def decision_text(decision: Decision, *, priorities: Mapping[str, int]) -> str:
    errors = "yes" if decision.has_errors else "no"
    lines = [
        f"decision for {decision.entity_id} (signal {decision.signal_id}), "
        f"context v{decision.context_version}, errors: {errors}",
        "effects:",
    ]
    if not decision.effects:
        lines.append("  (none)")
    for e in decision.effects:
        payload = json.dumps(json_value(e.payload), ensure_ascii=True)
        lines.append(f"  {e.effect_type} from {e.rule_id}: {payload}")
    lines.append("rules, in evaluation order:")
    if not decision.trace.rule_traces:
        lines.append("  (no candidate rule)")
    for rt in decision.trace.rule_traces:
        if rt.condition_tree.kind == "error":
            marker = "[error]   "
        else:
            marker = "[match]   " if rt.matched else "[no match]"
        priority = priorities.get(rt.rule_id)
        where = f"priority {priority}, hop {rt.hop}" if priority is not None else f"hop {rt.hop}"
        lines.append(f"  {marker} {rt.rule_id} ({where})")
        lines.extend(_condition_lines(rt.condition_tree, 15))
    return "\n".join(lines)


def check_text(policy: str, rules: list[tuple[str, int]]) -> str:
    width = max((len(r) for r, _ in rules), default=0)
    lines = [f"policy: {policy}", "rules, in registration order:"]
    if not rules:
        lines.append("  (none)")
    for rule_id, priority in rules:
        lines.append(f"  {rule_id.ljust(width)}  priority {priority}")
    lines.append("evaluation order: highest priority first, then registration order")
    lines.append(f"{len(rules)} rule(s); the engine compiled")
    return "\n".join(lines)
