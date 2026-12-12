"""Verdict effects, rule helpers and the resolution of a decision into a
verdict. Pure functions, no MCP."""

from __future__ import annotations

import functools
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Callable

from sinmonto import ConditionTrace, Decision, Effect, Truth, rule

ALLOW = "ALLOW"
DENY = "DENY"
REQUIRE_APPROVAL = "REQUIRE_APPROVAL"

#: Verdict effect types, strongest first: DENY > REQUIRE_APPROVAL > ALLOW.
VERDICTS: tuple[str, ...] = (DENY, REQUIRE_APPROVAL, ALLOW)

#: Signal type of every tool call; the fact type of a call to the tool ``t``
#: is ``calls("t")``, that is ``"mcp.tool_call/t"``.
TOOL_CALL = "mcp.tool_call"
#: Fact type and signal type of the event that reports a final verdict.
VERDICT = "mcp.verdict"


def call_type(tool: str) -> str:
    """The fact type of a call to the exposed tool ``tool``."""
    if type(tool) is not str or not tool:
        raise TypeError(f"a tool name must be a non-empty str; got {tool!r}")
    return f"{TOOL_CALL}/{tool}"


def calls(*tools: str | Iterable[str]) -> frozenset[str]:
    """The fact types of the calls to the named tools, for ``on=``.

    ``@rule(on=calls("write_file", "edit_file"), ...)`` makes a rule a
    candidate for the calls to these tools only. Names are the tool names the
    client sees (with the upstream's ``prefix``); the guard refuses to start
    if one of them is not exposed. Each argument is a name or an iterable of
    names: ``calls(settings["tools"])`` works too.
    """
    names: list[str] = []
    for item in tools:
        if type(item) is str:
            names.append(item)
        elif isinstance(item, Iterable) and not isinstance(item, (bytes, Mapping)):
            names.extend(item)
        else:
            raise TypeError(f"calls() expects tool names; got {type(item).__name__}")
    if not names:
        raise TypeError("calls() needs at least one tool name")
    return frozenset(call_type(name) for name in names)


def exposed_tools(engine: Any) -> frozenset[str]:
    """The names of the tools the guard exposes (with their prefix), read
    from the fact schemas of the engine it gives to ``register``.

    For a policy written for several possible servers: a rule scoped to a
    tool nobody exposes stops the guard at startup, so intersect a catalog
    of names with what is exposed,
    ``on=calls(sorted(READ_ONLY & exposed_tools(engine)))``, and skip the
    rule when the intersection is empty.
    """
    return frozenset(t for t in map(tool_of, engine.schemas) if t is not None)


def tool_of(fact_type: str) -> str | None:
    """The tool name of a tool-call fact type, or None for any other type."""
    prefix = TOOL_CALL + "/"
    return fact_type[len(prefix):] if fact_type.startswith(prefix) else None


# -- effects and rules -----------------------------------------------------------

def _effect(effect_type: str, rule_id: str, reason: str) -> Effect:
    if not isinstance(rule_id, str) or not rule_id:
        raise TypeError("rule_id must be a non-empty str")
    if not isinstance(reason, str):
        raise TypeError("reason must be a str")
    return Effect(effect_type, {"reason": reason}, rule_id)


def allow(rule_id: str, reason: str = "") -> Effect:
    """An ``ALLOW`` effect: forward the call, unless another rule denies it or
    requires an approval."""
    return _effect(ALLOW, rule_id, reason)


def deny(rule_id: str, reason: str = "") -> Effect:
    """A ``DENY`` effect: the call is refused. Wins over every other verdict.
    The reason is shown to the client."""
    return _effect(DENY, rule_id, reason)


def require_approval(rule_id: str, reason: str = "") -> Effect:
    """A ``REQUIRE_APPROVAL`` effect: a human must approve the call, through
    MCP elicitation; without client support, the call is refused."""
    return _effect(REQUIRE_APPROVAL, rule_id, reason)


def _verdict_rule(effect_type: str, rule_id_or_func: Any, options: dict[str, Any]) -> Any:
    if "emits" in options:
        raise TypeError("emits is set by the decorator")
    options.setdefault("writes", ())
    options.setdefault("derives", False)
    name = options.pop("name", None)

    def build(fn: Callable[..., Any], rule_id: str) -> Any:
        @functools.wraps(fn)
        def action(ctx: Any, fact: Any) -> Any:
            result = fn(ctx, fact)
            if isinstance(result, str):
                return _effect(effect_type, rule_id, result)
            return result

        return rule(name=rule_id, emits=(effect_type,), **options)(action)

    if callable(rule_id_or_func):
        return build(rule_id_or_func, name or rule_id_or_func.__name__)

    def decorator(fn: Callable[..., Any]) -> Any:
        given = rule_id_or_func if isinstance(rule_id_or_func, str) else None
        return build(fn, name or given or fn.__name__)

    return decorator


_DECORATOR_DOC = """A sinmonto rule whose verdict is {verdict}.

Same arguments as ``sinmonto.rule``. The decorator declares ``emits={verdict}``
and, unless given, ``writes=()`` and ``derives=False``. The function returns
the reason (a str) to emit {verdict}, or None to emit nothing.
"""


def allow_rule(rule_id_or_func: Any = None, **options: Any) -> Any:
    return _verdict_rule(ALLOW, rule_id_or_func, options)


def deny_rule(rule_id_or_func: Any = None, **options: Any) -> Any:
    return _verdict_rule(DENY, rule_id_or_func, options)


def approval_rule(rule_id_or_func: Any = None, **options: Any) -> Any:
    return _verdict_rule(REQUIRE_APPROVAL, rule_id_or_func, options)


allow_rule.__doc__ = _DECORATOR_DOC.format(verdict="ALLOW") + (
    "\nWith this declaration, a rule whose condition is UNKNOWN does not make\n"
    "the guard refuse the call: it could only have allowed it.\n")
deny_rule.__doc__ = _DECORATOR_DOC.format(verdict="DENY")
approval_rule.__doc__ = _DECORATOR_DOC.format(verdict="REQUIRE_APPROVAL")


# -- resolution ------------------------------------------------------------------

@dataclass(frozen=True)
class Reason:
    effect_type: str
    rule_id: str
    reason: str
    condition: str | None  # description of the rule's condition, from the trace


@dataclass(frozen=True)
class Resolution:
    """What the policy decided for one call, before any human approval.

    ``source`` says where the verdict comes from: ``"rule"`` (a verdict effect
    decided), ``"default"`` (no verdict effect: the configured default
    applies), or a refusal: ``"error"`` (a rule failed), ``"unknown"`` (a rule
    could not be decided), ``"schema"`` (the arguments do not follow the
    tool's input schema), ``"limit"`` (the arguments are too large),
    ``"guard"`` (the tool is not exposed) or ``"approval"`` (the approval
    request is unknown, expired or does not match the call).

    ``failures`` lists the rules that raised, as (rule_id, "Type: message");
    ``unknowns`` lists the rules that could not be decided, as (rule_id,
    leaf description, why); ``detail`` explains the other refusals.
    """

    verdict: str
    source: str
    reasons: tuple[Reason, ...] = ()
    other_effects: tuple[Effect, ...] = ()
    failures: tuple[tuple[str, str], ...] = ()
    unknowns: tuple[tuple[str, str, str], ...] = ()
    detail: str | None = None


def _condition_of(decision: Decision, rule_id: str) -> str | None:
    """The description of the condition that matched, None for a rule
    without condition."""
    for trace in decision.trace.rule_traces:
        if trace.rule_id == rule_id and trace.outcome == "matched":
            tree = trace.condition_tree
            return None if tree is None or tree.kind == "none" else tree.description
    return None


def unknown_leaves(tree: ConditionTrace | None) -> list[ConditionTrace]:
    """The field nodes of a condition tree that are UNKNOWN."""
    if tree is None:
        return []
    if tree.kind == "field":
        return [tree] if tree.truth is Truth.UNKNOWN else []
    return [leaf for child in tree.children for leaf in unknown_leaves(child)]


def _unknowns(traces: Iterable[Any]) -> tuple[tuple[str, str, str], ...]:
    out = []
    for t in traces:
        leaves = unknown_leaves(t.condition_tree)
        if not leaves:
            out.append((t.rule_id, t.condition_tree.description if t.condition_tree else "",
                        "the condition is UNKNOWN"))
        for leaf in leaves:
            out.append((t.rule_id, leaf.description, leaf.detail or "UNKNOWN"))
    return tuple(out)


def _failures(decision: Decision) -> tuple[tuple[str, str], ...]:
    failed = [(t.rule_id, t.error or "error") for t in decision.trace.rule_traces
              if t.outcome == "error"]
    dropped = [h for h in decision.trace.hops if h.status == "dropped"]
    if dropped:
        failed.append(("(engine)", f"{len(dropped)} derived signal(s) exceeded "
                                   "max_derived_depth and were dropped"))
    return tuple(failed)


def _declared(rules: Mapping[str, Any], rule_id: str) -> tuple[Any, Any, Any]:
    r = rules.get(rule_id)
    return (getattr(r, "emits", None), getattr(r, "writes", None), getattr(r, "derives", None))


def can_only_allow(rules: Mapping[str, Any], rule_id: str) -> bool:
    """True if the rule declared that it can only emit ALLOW, with no context
    write and no derived signal: had its condition been TRUE, it could only
    have added an authorization; FALSE, it would have changed nothing."""
    emits, writes, derives = _declared(rules, rule_id)
    return (emits is not None and emits <= {ALLOW} and writes == frozenset()
            and derives is False)


def cannot_change_state(rules: Mapping[str, Any], rule_id: str) -> bool:
    """True if the rule declared no context write and no derived signal."""
    _, writes, derives = _declared(rules, rule_id)
    return writes == frozenset() and derives is False


def resolve(decision: Decision, default_verdict: str,
            rules: Mapping[str, Any] | None = None) -> Resolution:
    """Turn a ``Decision`` into a verdict.

    Order: error > unknown > DENY > REQUIRE_APPROVAL > ALLOW > default. A
    decision with errors (a rule raised, a derived signal was dropped) is
    ``DENY``. So is a decision where a rule could not be decided (its
    condition is UNKNOWN), except a rule that declared it can only allow
    (``allow_rule``): it is treated as not triggered. ``rules`` is the
    engine's ``rules`` mapping, where the declarations are read.
    """
    rules = rules if rules is not None else {}
    verdict_effects = [e for e in decision.effects if e.effect_type in VERDICTS]
    other = tuple(e for e in decision.effects if e.effect_type not in VERDICTS)
    if decision.has_errors:
        return Resolution(DENY, "error", (), other, failures=_failures(decision))
    unknown = [t for t in decision.unknown_rules if not can_only_allow(rules, t.rule_id)]
    if unknown:
        return Resolution(DENY, "unknown", (), other, unknowns=_unknowns(unknown))
    for verdict in VERDICTS:
        matching = [e for e in verdict_effects if e.effect_type == verdict]
        if matching:
            reasons = tuple(
                Reason(e.effect_type, e.rule_id, str(e.payload.get("reason", "")),
                       _condition_of(decision, e.rule_id))
                for e in matching
            )
            return Resolution(verdict, "rule", reasons, other)
    return Resolution(default_verdict, "default", (), other)


def state_problem(decision: Decision, rules: Mapping[str, Any]
                  ) -> tuple[tuple[tuple[str, str], ...], tuple[tuple[str, str, str], ...]]:
    """The problems of a verdict event: rules that failed, and rules that
    could not be decided although they could have changed the state."""
    failures = _failures(decision) if decision.has_errors else ()
    unknown = [t for t in decision.unknown_rules if not cannot_change_state(rules, t.rule_id)]
    return failures, _unknowns(unknown)


def describe(reasons: Iterable[Reason]) -> list[str]:
    lines = []
    for r in reasons:
        line = f"- {r.rule_id}"
        if r.reason:
            line += f": {r.reason}"
        if r.condition:
            line += f" (condition: {r.condition})"
        lines.append(line)
    return lines


def describe_unknowns(unknowns: Iterable[tuple[str, str, str]]) -> list[str]:
    return [f"- {rule_id}: {leaf}: {why}" if leaf else f"- {rule_id}: {why}"
            for rule_id, leaf, why in unknowns]


def failure_type(text: str) -> str:
    """"Type: message" -> "Type": the message of an exception raised by policy
    code can hold argument values or policy settings."""
    return text.split(":", 1)[0]


def effect_as_dict(effect: Effect) -> dict[str, Any]:
    return {"effect_type": effect.effect_type, "rule_id": effect.rule_id,
            "payload": effect.payload}
