"""Verdict effects and their resolution. Pure functions, no MCP."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from sinmonto import Decision, Effect

ALLOW = "ALLOW"
DENY = "DENY"
REQUIRE_APPROVAL = "REQUIRE_APPROVAL"

#: Verdict effect types, strongest first: DENY > REQUIRE_APPROVAL > ALLOW.
VERDICTS: tuple[str, ...] = (DENY, REQUIRE_APPROVAL, ALLOW)

#: Fact and signal types produced by the guard.
TOOL_CALL = "mcp.tool_call"
VERDICT = "mcp.verdict"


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


@dataclass(frozen=True)
class Reason:
    effect_type: str
    rule_id: str
    reason: str
    condition: str | None  # description of the rule's condition, from the trace


@dataclass(frozen=True)
class Resolution:
    """What the policy decided for one call, before any human approval.

    ``source`` is ``"rule"`` (a verdict effect decided), ``"default"`` (no
    verdict effect: the configured default applies) or ``"error"`` (the
    evaluation failed: always ``DENY``).
    """

    verdict: str
    source: str
    reasons: tuple[Reason, ...]
    other_effects: tuple[Effect, ...]
    error: str | None = None


def _condition_of(decision: Decision, rule_id: str) -> str | None:
    for trace in decision.trace.rule_traces:
        if trace.rule_id == rule_id and trace.matched:
            return trace.condition_tree.description
    return None


def resolve(decision: Decision, default_verdict: str) -> Resolution:
    """Turn the effects of a ``Decision`` into a verdict.

    A decision with errors (a rule raised, a derived signal was dropped) is
    ``DENY``, whatever the other rules returned: the guard fails closed.
    """
    verdict_effects = [e for e in decision.effects if e.effect_type in VERDICTS]
    other = tuple(e for e in decision.effects if e.effect_type not in VERDICTS)
    if decision.has_errors:
        errors = [
            t for t in decision.trace.rule_traces if t.condition_tree.kind == "error"
        ]
        detail = "; ".join(f"{t.rule_id}: {t.condition_tree.description}" for t in errors)
        return Resolution(DENY, "error", (), other,
                          error=f"the policy evaluation has errors ({detail or 'see trace'})")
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


def effect_as_dict(effect: Effect) -> dict[str, Any]:
    return {"effect_type": effect.effect_type, "rule_id": effect.rule_id,
            "payload": effect.payload}
