"""Output: decisions and policy checks as JSON records, or as text.

JSON. Every value of the sinmonto universe in a record (effect payloads,
contexts, values read by conditions) is written in sinmonto's canonical
format 1 (``sinmonto.codec``, specified in the core's
``docs/codec-format.md``): exact, one encoding per value. It appears in the
record as JSON, in its canonical text, on one line even in an indented
record; in Python, ``codec.decode(json.dumps(v, separators=(",", ":")))``
reads it back. Identifiers are strings; timestamps are exact decimal strings.

Text. A readable tree for people: values are written like Python literals
(mapping order kept, sets sorted), and the characters of names and messages
that are not printable are escaped, so that an event cannot forge lines.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from decimal import Context, Decimal
from typing import Any, Iterable, Sequence

from sinmonto import ConditionTrace, Decision, DecisionEngine, FrozenContext, Truth, codec

DECISION_SCHEMA = "sinmonto-cli.decision.v2"
ERROR_SCHEMA = "sinmonto-cli.error.v2"
CHECK_SCHEMA = "sinmonto-cli.check.v2"

_TRUTHS = (Truth.TRUE, Truth.FALSE, Truth.UNKNOWN)

# Text of a Decimal that does not depend on the decimal context of the thread.
decimal_text = Context(capitals=1).to_sci_string

_scalar = json.JSONEncoder(ensure_ascii=True, allow_nan=False).encode


class Format1(str):
    """The canonical format-1 text of a value, written as is in a record."""


def format1(value: Any) -> Format1:
    return Format1(codec.encode(value))


def dumps(record: Any, *, pretty: bool) -> str:
    """JSON text of a record: indented by two spaces, or on one line. A
    ``Format1`` value is written as is (it is canonical JSON)."""
    out: list[str] = []
    _write(record, out, "\n" if pretty else None)
    return "".join(out)


def _write(o: Any, out: list[str], newline: str | None) -> None:
    t = type(o)
    if t is Format1:
        out.append(o)
    elif t is dict or t is list:
        items = o.items() if t is dict else o
        if not o:
            out.append("{}" if t is dict else "[]")
            return
        out.append("{" if t is dict else "[")
        inner = None if newline is None else newline + "  "
        for i, item in enumerate(items):
            if i:
                out.append(",")
            if inner is not None:
                out.append(inner)
            if t is dict:
                out.append(_scalar(item[0]))
                out.append(":" if inner is None else ": ")
                item = item[1]
            _write(item, out, inner)
        if newline is not None:
            out.append(newline)
        out.append("}" if t is dict else "]")
    else:
        out.append(_scalar(o))


# -- JSON records ---------------------------------------------------------

def condition_record(node: ConditionTrace) -> dict[str, Any]:
    return {
        "kind": node.kind,
        "description": node.description,
        "truth": node.truth.value,
        "actual_value": format1(node.actual_value),
        "detail": node.detail,
        "children": [condition_record(c) for c in node.children],
    }


def context_record(context: FrozenContext) -> dict[str, Any]:
    return {
        "version": context.version,
        "timestamp": decimal_text(context.timestamp),
        "causality": [str(u) for u in context.causality],
        "values": format1(context.values),
    }


def decision_record(decision: Decision, *, rules: Mapping[str, Any],
                    contexts: Sequence[FrozenContext]) -> dict[str, Any]:
    """The record of a decision; ``contexts`` are the contexts it wrote."""
    trace = decision.trace
    return {
        "schema": DECISION_SCHEMA,
        "signal_id": str(decision.signal_id),
        "entity_id": decision.entity_id,
        "effects": [
            {"effect_type": e.effect_type, "rule_id": e.rule_id, "payload": format1(e.payload)}
            for e in decision.effects
        ],
        "has_errors": decision.has_errors,
        "has_unknowns": decision.has_unknowns,
        "unknown_rules": [rt.rule_id for rt in decision.unknown_rules],
        "context_version": decision.context_version,
        "contexts": {c.entity_id: context_record(c) for c in contexts},
        "trace": {
            "trace_id": str(trace.trace_id),
            "evaluation_order": list(trace.evaluation_order),
            "hops": [
                {
                    "signal_id": str(h.signal_id),
                    "entity_id": h.entity_id,
                    "depth": h.depth,
                    "parent_signal_id": str(h.parent_signal_id)
                    if h.parent_signal_id is not None else None,
                    "status": h.status,
                    "context_version": h.context_version,
                }
                for h in trace.hops
            ],
            "rules": [
                {
                    "rule_id": rt.rule_id,
                    "priority": rules[rt.rule_id].priority,
                    "outcome": rt.outcome,
                    "hop": rt.hop,
                    "entity_id": rt.entity_id,
                    "trigger_signal_id": str(rt.trigger_signal_id),
                    "error": rt.error,
                    "condition": condition_record(rt.condition_tree)
                    if rt.condition_tree is not None else None,
                }
                for rt in trace.rule_traces
            ],
        },
    }


def error_record(line: int, code: str, message: str) -> dict[str, Any]:
    return {"schema": ERROR_SCHEMA, "line": line, "error": {"code": code, "message": message}}


def _names(value: Any) -> list[str] | None:
    return None if value is None else sorted(value)


def _condition_text(rule: Any) -> str | None:
    condition = getattr(rule, "condition", None)
    return None if condition is None else condition.description


def check_record(policy: str, engine: DecisionEngine) -> dict[str, Any]:
    analysis = engine.analysis()
    return {
        "schema": CHECK_SCHEMA,
        "policy": policy,
        "fingerprint": engine.fingerprint,
        "config": dataclasses.asdict(engine.config),
        "schemas": [
            {
                "fact_type": s.fact_type,
                "required": {name: list(sorts) for name, sorts in (s.required or {}).items()},
                "optional": {name: list(sorts) for name, sorts in (s.optional or {}).items()},
                "extra": s.extra,
            }
            for s in engine.schemas.values()
        ],
        "rules": [
            {
                "rule_id": rule_id,
                "priority": rule.priority,
                "on": _names(getattr(rule, "on", None)),
                "on_signal": _names(getattr(rule, "on_signal", None)),
                "emits": _names(getattr(rule, "emits", None)),
                "writes": _names(getattr(rule, "writes", None)),
                "derives": getattr(rule, "derives", None),
                "condition": _condition_text(rule),
                "truths": [t.value for t in _TRUTHS if t in analysis[rule_id]],
            }
            for rule_id, rule in engine.rules.items()
        ],
    }


# -- text ------------------------------------------------------------------

def safe(text: str) -> str:
    """``text`` with its non-printable characters escaped (``\\n``,
    ``\\x1b``, ``\\ud800``...), so that it stays on its line."""
    if text.isprintable():
        return text
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def display(v: Any) -> str:
    """A deterministic, readable form of a value: Python literal syntax,
    mapping order kept, set elements sorted by their text."""
    t = type(v)
    if isinstance(v, Mapping):
        return "{" + ", ".join(f"{display(k)}: {display(x)}" for k, x in v.items()) + "}"
    if isinstance(v, list):
        return "[" + ", ".join(display(x) for x in v) + "]"
    if t is tuple:
        inner = ", ".join(display(x) for x in v)
        return f"({inner},)" if len(v) == 1 else f"({inner})"
    if isinstance(v, (set, frozenset)):
        body = ", ".join(sorted(display(x) for x in v))
        if t is frozenset:
            return f"frozenset({{{body}}})" if v else "frozenset()"
        return "{" + body + "}" if v else "set()"
    if t is Decimal:
        return f"Decimal('{decimal_text(v)}')"
    return repr(v)


_MARKERS = {"matched": "[match]   ", "not_matched": "[no match]",
            "unknown": "[unknown] ", "error": "[error]   "}


def _shows_value(node: ConditionTrace) -> bool:
    """Whether the value read is shown: a field node always read the field,
    except when it is missing (UNKNOWN with no value, or a false exists)."""
    if node.kind != "field":
        return False
    if node.actual_value is not None:
        return True
    if node.truth is Truth.UNKNOWN:
        return False
    return not (node.truth is Truth.FALSE and node.description.endswith(" exists"))


def _condition_lines(node: ConditionTrace, indent: int) -> Iterable[str]:
    line = f"{' ' * indent}{safe(node.description)} -> {node.truth.value}"
    if _shows_value(node):
        line += f" (actual: {display(node.actual_value)})"
    if node.detail is not None:
        line += f" [{safe(node.detail)}]"
    yield line
    for child in node.children:
        yield from _condition_lines(child, indent + 2)


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def decision_text(decision: Decision, *, rules: Mapping[str, Any],
                  contexts: Sequence[FrozenContext]) -> str:
    lines = [
        f"decision for {safe(decision.entity_id)} (signal {decision.signal_id}), "
        f"context v{decision.context_version}, errors: {_yes(decision.has_errors)}, "
        f"unknowns: {_yes(decision.has_unknowns)}",
        "effects:",
    ]
    if not decision.effects:
        lines.append("  (none)")
    for e in decision.effects:
        lines.append(f"  {safe(e.effect_type)} from {safe(e.rule_id)}: {display(e.payload)}")
    lines.append("contexts written:")
    for c in contexts:
        lines.append(f"  {safe(c.entity_id)} v{c.version}: {display(c.values)}")
    lines.append("rules, in evaluation order:")
    if not decision.trace.rule_traces:
        lines.append("  (no candidate rule)")
    for rt in decision.trace.rule_traces:
        where = f"priority {rules[rt.rule_id].priority}, hop {rt.hop}"
        if rt.entity_id != decision.entity_id:
            where += f", entity {safe(rt.entity_id)}"
        lines.append(f"  {_MARKERS[rt.outcome]} {safe(rt.rule_id)} ({where})")
        if rt.condition_tree is None:
            lines.append(f"{' ' * 15}{safe(rt.error or '')}")
        else:
            lines.extend(_condition_lines(rt.condition_tree, 15))
    if len(decision.trace.hops) > 1:
        lines.append("signals, in processing order:")
        for h in decision.trace.hops:
            origin = f", from {h.parent_signal_id}" if h.parent_signal_id is not None else ""
            written = f", context v{h.context_version}" if h.context_version is not None else ""
            lines.append(f"  {h.signal_id} (entity {safe(h.entity_id)}, depth {h.depth}"
                         f"{origin}): {h.status}{written}")
    return "\n".join(lines)


def _alternatives(values: list[str]) -> str:
    return values[0] if len(values) == 1 else f"{', '.join(values[:-1])} or {values[-1]}"


def _schema_text(schema: Any) -> str:
    fields = [f"{safe(name)} ({' or '.join(sorts)}, required)"
              for name, sorts in (schema.required or {}).items()]
    fields += [f"{safe(name)} ({' or '.join(sorts)}, optional)"
               for name, sorts in (schema.optional or {}).items()]
    others = "other fields refused" if schema.extra == "forbid" else "other fields allowed"
    return f"  {safe(schema.fact_type)}: {', '.join(fields) or 'no field'}; {others}"


def check_text(policy: str, engine: DecisionEngine) -> str:
    record = check_record(policy, engine)
    lines = [f"policy: {safe(policy)}"]
    if record["schemas"]:
        lines.append("fact schemas:")
        lines.extend(_schema_text(s) for s in engine.schemas.values())
    else:
        lines.append("fact schemas: none")
    config = ", ".join(f"{name} {value}" for name, value in record["config"].items())
    lines.append(f"engine: {config}")
    lines.append("rules, in registration order:")
    if not record["rules"]:
        lines.append("  (none)")
    unknown = []
    for r in record["rules"]:
        lines.append(f"  {safe(r['rule_id'])} (priority {r['priority']})")
        for key in ("on", "on_signal"):
            if r[key] is not None:
                lines.append(f"    {key}: {', '.join(map(safe, r[key])) or '(nothing)'}")
        condition = r["condition"] or "(no condition: always true)"
        lines.append(f"    condition: {safe(condition)}")
        lines.append(f"    can be: {_alternatives(r['truths'])}")
        declared = [f"{key}: {', '.join(map(safe, r[key])) or '(nothing)'}"
                    for key in ("emits", "writes") if r[key] is not None]
        if r["derives"] is not None:
            declared.append(f"derives: {_yes(r['derives'])}")
        if declared:
            lines.append(f"    {'; '.join(declared)}")
        if "unknown" in r["truths"]:
            unknown.append(safe(r["rule_id"]))
    lines.append("evaluation order: highest priority first, then registration order")
    lines.append(f"fingerprint: {record['fingerprint']}")
    can_be = f"{len(unknown)} can be unknown ({', '.join(unknown)})" if unknown \
        else "none can be unknown"
    lines.append(f"{len(record['rules'])} rule(s), {can_be}; the engine compiled")
    return "\n".join(lines)
