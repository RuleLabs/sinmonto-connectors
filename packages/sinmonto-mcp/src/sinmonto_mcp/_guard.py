"""The decision core of the guard: policy loading, evaluation, verdict,
state and audit. No MCP here, so it can be tested on its own."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import importlib.util
import sys
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import UUID, uuid4

from sinmonto import (
    ContextStore,
    Decision,
    DecisionEngine,
    Fact,
    InMemoryContextStore,
    Signal,
)

from ._audit import AuditLog, redact_arguments, trace_as_dict, utc_iso, _plain
from ._clock import GuardClock
from ._config import GuardConfig
from ._verdicts import (
    ALLOW,
    DENY,
    REQUIRE_APPROVAL,
    TOOL_CALL,
    VERDICT,
    Resolution,
    describe,
    effect_as_dict,
    resolve,
)


class StartupError(Exception):
    """The guard cannot start: invalid policy, state store or upstream."""


@dataclass(frozen=True)
class ToolCall:
    """One ``tools/call`` received from the client."""

    tool: str                      # name exposed to the client
    upstream: str                  # name of the upstream server
    upstream_tool: str             # name of the tool on the upstream server
    arguments: Mapping[str, Any]
    client: str | None = None      # name the MCP client declared, if any


@dataclass(frozen=True)
class Approval:
    """The outcome of a human approval request."""

    mechanism: str | None   # "elicitation/create", "input_required" or None
    asked: bool
    action: str             # accept, decline, cancel, timeout, unsupported, error...
    approved: bool
    detail: str


@dataclass
class Evaluation:
    call: ToolCall
    resolution: Resolution
    call_fact_id: UUID | None = None
    decision: Decision | None = None


@dataclass(frozen=True)
class Outcome:
    """Final verdict for a call: ``ALLOW`` (forward it) or ``DENY``."""

    verdict: str
    source: str
    message: str
    record: Mapping[str, Any] = field(default_factory=dict)


def load_policy(path: Path) -> Callable[..., Any]:
    """Import a policy file and return its ``register(engine, settings)``."""
    if not path.is_file():
        raise StartupError(f"policy file not found: {path}")
    name = "sinmonto_mcp_policy_" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise StartupError(f"cannot load policy file {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        # stdout is the MCP channel: anything a policy prints goes to stderr.
        with contextlib.redirect_stdout(sys.stderr):
            spec.loader.exec_module(module)
    except Exception as exc:
        del sys.modules[name]
        raise StartupError(f"policy file {path} raised {type(exc).__name__}: {exc}") from exc
    register = getattr(module, "register", None)
    if not callable(register):
        raise StartupError(f"policy file {path} must define register(engine, settings)")
    return register


def _context_store(config: GuardConfig) -> ContextStore:
    if config.state_backend == "memory":
        return InMemoryContextStore()
    try:
        from sinmonto_sqlite import SQLiteContextStore
    except ImportError as exc:
        raise StartupError(
            "state backend 'sqlite' needs sinmonto-sqlite: "
            "pip install 'sinmonto-mcp[sqlite]'"
        ) from exc
    try:
        return SQLiteContextStore(config.state_path, namespace=config.state_namespace)
    except Exception as exc:
        raise StartupError(f"cannot open the state store: {exc}") from exc


def audit_log(config: GuardConfig, clock: Any) -> AuditLog:
    """The audit log with the configured retention, aged by ``clock``."""
    return AuditLog(config.audit_path, clock=clock, max_records=config.audit_max_records,
                    max_age=config.audit_max_age)


def _short(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


class Guard:
    """Evaluates tool calls with the user's policy and records the outcome.

    Thread-safe: the engine serializes its evaluations, the audit log and the
    clock have their own locks.
    """

    def __init__(self, config: GuardConfig, *, context_store: ContextStore | None = None,
                 audit: AuditLog | None = None) -> None:
        self.config = config
        self.context_store = context_store or _context_store(config)
        try:
            previous = self.context_store.get_latest(config.entity_id)
        except Exception as exc:
            raise StartupError(f"cannot read the state store: {_short(exc)}") from exc
        self.clock = GuardClock(previous.timestamp if previous is not None else None)
        self.audit = audit or audit_log(config, self.clock)
        self.engine = DecisionEngine(clock=self.clock, context_store=self.context_store)
        register = load_policy(config.policy_path)
        try:
            with contextlib.redirect_stdout(sys.stderr):
                register(self.engine, copy.deepcopy(dict(config.policy_settings)))
                self.engine.compile()
        except Exception as exc:
            raise StartupError(
                f"policy {config.policy_path} failed during register()/compile(): "
                f"{_short(exc)}"
            ) from exc

    # -- evaluation ------------------------------------------------------------

    def _payload(self, call: ToolCall) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "tool": call.tool,
            "upstream": call.upstream,
            "upstream_tool": call.upstream_tool,
            "arguments": dict(call.arguments),
            "session": self.config.entity_id,
            "client": call.client,
        }
        # Field() reads the first level of the payload only: each top-level
        # argument is also exposed as "arg.<name>", so that a condition such
        # as Field("arg.path") appears in the trace.
        for key, value in call.arguments.items():
            payload[f"arg.{key}"] = value
        return payload

    def evaluate(self, call: ToolCall) -> Evaluation:
        """Evaluate a call with the policy. Never raises: any failure is a
        ``DENY`` resolution with source ``"error"``."""
        try:
            now = self.clock.now()
            fact = Fact(fact_id=uuid4(), entity_id=self.config.entity_id,
                        fact_type=TOOL_CALL, _payload=self._payload(call), timestamp=now)
            signal = Signal(signal_id=uuid4(), fact=fact, signal_type=TOOL_CALL,
                            timestamp=now)
        except Exception as exc:
            return Evaluation(call, Resolution(DENY, "error", (), (),
                                               error=f"cannot build the fact: {_short(exc)}"))
        try:
            decision = self.engine.evaluate(signal)
        except Exception as exc:
            return Evaluation(call, Resolution(DENY, "error", (), (),
                                               error=f"evaluation failed: {_short(exc)}"),
                              call_fact_id=fact.fact_id)
        return Evaluation(call, resolve(decision, self.config.default_verdict),
                          call_fact_id=fact.fact_id, decision=decision)

    def _verdict_event(self, evaluation: Evaluation, verdict: str, source: str
                       ) -> tuple[Decision | None, str | None]:
        """Submit the final verdict to the policy (signal ``mcp.verdict``), so
        that rules can keep per-session state (denials, suspension...)."""
        call = evaluation.call
        try:
            now = self.clock.now()
            fact = Fact(
                fact_id=uuid4(), entity_id=self.config.entity_id, fact_type=VERDICT,
                _payload={
                    "verdict": verdict, "source": source,
                    "called_tool": call.tool, "called_upstream": call.upstream,
                    "call_id": str(evaluation.call_fact_id) if evaluation.call_fact_id else None,
                },
                timestamp=now,
                causality=(evaluation.call_fact_id,) if evaluation.call_fact_id else (),
            )
            decision = self.engine.evaluate(
                Signal(signal_id=uuid4(), fact=fact, signal_type=VERDICT, timestamp=now))
        except Exception as exc:
            return None, f"verdict event failed: {_short(exc)}"
        if decision.has_errors:
            return decision, "verdict event has rule errors (see trace)"
        return decision, None

    # -- outcome -----------------------------------------------------------------

    def finish(self, evaluation: Evaluation, approval: Approval | None = None) -> Outcome:
        """Decide the final verdict, update the state, write the audit line."""
        res = evaluation.resolution
        verdict, source = res.verdict, res.source
        if verdict == REQUIRE_APPROVAL:
            verdict = ALLOW if approval is not None and approval.approved else DENY
        vdecision, verror = self._verdict_event(evaluation, verdict, source)
        error = res.error
        if verror is not None:
            verdict, source = DENY, "error"
            error = f"{error}; {verror}" if error else verror
        record = self._record(evaluation, verdict, source, error, approval, vdecision)
        message = self._message(evaluation, verdict, source, error, approval)
        return self._written(record, verdict, source, message)

    def deny_without_evaluation(self, call: ToolCall, source: str, detail: str) -> Outcome:
        """Refuse a call that never reached the policy (unknown tool, unknown
        or expired approval request)."""
        record = self._base_record(call)
        record.update(verdict=DENY, policy_verdict=None, source=source, reasons=[],
                      effects=[], error=detail, approval=None, decision=None,
                      verdict_event=None)
        message = f"sinmonto-mcp denied the call to tool '{call.tool}': {detail}."
        return self._written(record, DENY, source, message)

    def record_approval_requested(self, evaluation: Evaluation, mechanism: str) -> None:
        """Audit line for an approval asked through ``input_required`` (the
        final decision line follows when the client answers)."""
        record = self._base_record(evaluation.call)
        record.update(event="approval_requested", mechanism=mechanism,
                      reasons=[_reason(r) for r in evaluation.resolution.reasons])
        self.audit.write(record)

    def record_startup_failure(self, error: str) -> None:
        record_startup_failure(self.audit, error, self.clock.now())

    def _written(self, record: dict[str, Any], verdict: str, source: str,
                 message: str) -> Outcome:
        try:
            self.audit.write(record)
        except OSError as exc:
            sys.stderr.write(f"sinmonto-mcp: cannot write the audit log: {exc}\n")
            return Outcome(DENY, "error",
                           f"sinmonto-mcp denied the call to tool '{record.get('tool')}': "
                           "the audit log cannot be written, so the guard fails closed.",
                           record)
        return Outcome(verdict, source, message, record)

    def _base_record(self, call: ToolCall) -> dict[str, Any]:
        now = self.clock.now()
        arguments = dict(call.arguments)
        return {
            "event": "decision",
            "time": utc_iso(now),
            "timestamp": str(now),
            "session": self.config.entity_id,
            "client": call.client,
            "tool": call.tool,
            "upstream": call.upstream,
            "upstream_tool": call.upstream_tool,
            "arguments": redact_arguments(arguments) if self.config.redact_arguments
            else _plain(arguments),
        }

    def _record(self, evaluation: Evaluation, verdict: str, source: str, error: str | None,
                approval: Approval | None, vdecision: Decision | None) -> dict[str, Any]:
        redact = self.config.redact_arguments
        res = evaluation.resolution
        decision = evaluation.decision
        record = self._base_record(evaluation.call)
        record.update(
            verdict=verdict,
            policy_verdict=res.verdict,
            source=source,
            reasons=[_reason(r) for r in res.reasons],
            effects=[effect_as_dict(e) for e in decision.effects] if decision else [],
            error=error,
            approval=None if approval is None else {
                "mechanism": approval.mechanism, "asked": approval.asked,
                "action": approval.action, "approved": approval.approved,
                "detail": approval.detail,
            },
            decision=None if decision is None else {
                "signal_id": decision.signal_id,
                "context_version": decision.context_version,
                "has_errors": decision.has_errors,
                "trace": trace_as_dict(decision.trace, redact),
            },
            verdict_event=None if vdecision is None else {
                "signal_id": vdecision.signal_id,
                "context_version": vdecision.context_version,
                "has_errors": vdecision.has_errors,
                "effects": [effect_as_dict(e) for e in vdecision.effects],
                "trace": trace_as_dict(vdecision.trace, redact),
            },
        )
        return record

    def _message(self, evaluation: Evaluation, verdict: str, source: str, error: str | None,
                 approval: Approval | None) -> str:
        if verdict == ALLOW:
            return ""
        tool = evaluation.call.tool
        res = evaluation.resolution
        head = f"sinmonto-mcp denied the call to tool '{tool}'"
        if source == "error":
            return (f"{head}: the policy evaluation failed, so the guard fails closed "
                    f"({error}).")
        if res.verdict == REQUIRE_APPROVAL:
            lines = [f"{head}: a human approval is required."]
            lines += describe(res.reasons)
            lines.append(f"Not approved: {approval.detail if approval else 'no approval'}.")
            return "\n".join(lines)
        if source == "default":
            return f"{head}: no policy rule decided, and the default verdict is DENY."
        return "\n".join([f"{head}:"] + describe(res.reasons))


def _reason(r: Any) -> dict[str, Any]:
    return {"effect_type": r.effect_type, "rule_id": r.rule_id, "reason": r.reason,
            "condition": r.condition}


def record_startup_failure(audit: AuditLog, error: str, now: Decimal) -> None:
    """Write a ``startup_failed`` line, so that a guard that refused to start
    is traced. Errors while writing are reported on stderr only."""
    try:
        audit.write({"event": "startup_failed", "time": utc_iso(now),
                     "timestamp": str(now), "error": error})
    except OSError as exc:
        sys.stderr.write(f"sinmonto-mcp: cannot write the audit log: {exc}\n")
