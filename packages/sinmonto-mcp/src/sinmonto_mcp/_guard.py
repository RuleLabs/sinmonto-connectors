"""The decision core of the guard: policy loading, evaluation, verdict,
session state and audit. No MCP here, so it can be tested on its own."""

from __future__ import annotations

import contextlib
import copy
import difflib
import hashlib
import importlib.util
import sys
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from uuid import UUID, uuid4

from sinmonto import (
    ContextStore,
    Decision,
    DecisionEngine,
    Fact,
    FactSchemaError,
    InMemoryContextStore,
    Signal,
    Truth,
)

from ._audit import AuditLog, plain, redact_arguments, trace_as_dict
from ._clock import GuardClock
from ._config import GuardConfig
from ._schema import VERDICT_SCHEMA, ToolSpec, argument_limits, schema_message
from ._verdicts import (
    ALLOW,
    DENY,
    REQUIRE_APPROVAL,
    TOOL_CALL,
    VERDICT,
    Resolution,
    can_only_allow,
    describe,
    describe_unknowns,
    effect_as_dict,
    failure_type,
    resolve,
    state_problem,
    tool_of,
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
    #: why the arguments are not recorded in the audit log: they exceed a
    #: limit (the line would be as large as they are)
    omitted: str | None = None


@dataclass(frozen=True)
class Pending:
    """A call that waits for a human approval, and the version of the session
    state it was decided on."""

    evaluation: Evaluation
    state_version: Any


@dataclass(frozen=True)
class Outcome:
    """Final verdict for a call: ``ALLOW`` (forward it) or ``DENY``."""

    verdict: str
    source: str
    message: str
    record: Mapping[str, Any] = field(default_factory=dict)


#: Declarations a policy file may make for sinmonto-cli, which the guard
#: refuses instead of ignoring them.
_GUARD_OWNED = {
    "FACT_SCHEMAS": "the guard builds the fact schemas from the input schemas of "
                    "the servers' tools; remove it",
    "ENGINE_CONFIG": "the guard uses the default engine configuration (a failing "
                     "rule is traced and its call refused); remove it",
}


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
    # sinmonto-cli reads these declarations; here they would be ignored.
    for name, reason in _GUARD_OWNED.items():
        if hasattr(module, name):
            raise StartupError(f"policy file {path} defines {name}: {reason}")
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
    """The audit log with the configured retention and durability."""
    return AuditLog(config.audit_path, clock=clock, max_records=config.audit_max_records,
                    max_age=config.audit_max_age, fsync=config.audit_fsync)


def _short(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


class Guard:
    """Evaluates tool calls with the user's policy and records the outcome.

    The decisions of the session are linearizable: ``begin`` holds the
    session lock from the evaluation of a call to the verdict event that
    records its outcome, so every call sees the state left by the calls
    decided before it. A call that waits for a human approval releases the
    lock during the wait; ``conclude`` takes it again and, if the session
    state changed meanwhile, evaluates the call again before applying the
    answer: the moment of the answer is the call's place in the order.
    """

    def __init__(self, config: GuardConfig, tools: Iterable[ToolSpec], *,
                 context_store: ContextStore | None = None,
                 audit: AuditLog | None = None) -> None:
        self.config = config
        self.tools: dict[str, ToolSpec] = {}
        for spec in tools:
            if spec.name in self.tools:
                raise StartupError(f"tool {spec.name!r} is exposed twice")
            self.tools[spec.name] = spec
        self.context_store = context_store or _context_store(config)
        try:
            previous = self.context_store.get_latest(config.entity_id)
        except Exception as exc:
            raise StartupError(f"cannot read the state store: {_short(exc)}") from exc
        self.clock = GuardClock(previous.timestamp if previous is not None else None)
        self.audit = audit or audit_log(config, self.clock)
        self._session = threading.Lock()
        schemas = [spec.fact_schema for spec in self.tools.values()] + [VERDICT_SCHEMA]
        self.engine = DecisionEngine(clock=self.clock, context_store=self.context_store,
                                     schemas=schemas)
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
        self._check_scopes()

    def _check_scopes(self) -> None:
        """Refuse a policy where a rule can never run, or reads a field that
        some facts it sees do not have.

        The guard produces two kinds of facts: a call to the tool ``t``
        (fact type ``calls("t")``, signal ``TOOL_CALL``) and the verdict
        event (fact and signal type ``VERDICT``). A rule scoped to a tool
        nobody exposes, or to a type the guard never produces, would never
        run: for a rule that denies, that silently weakens the policy. A rule
        that reads a field missing from some facts it sees would be UNKNOWN on
        them, and the guard would refuse those calls: the scope must say which
        calls the rule is for. (The core checks the rules scoped with ``on=``
        against the fact schemas when the policy is compiled.)
        """
        call_schemas = {spec.fact_type: spec.fact_schema for spec in self.tools.values()}
        produced = {TOOL_CALL: sorted(call_schemas), VERDICT: [VERDICT]}
        schemas = {**call_schemas, VERDICT: VERDICT_SCHEMA}
        for rule_id, r in self.engine.rules.items():
            on = getattr(r, "on", None)
            on_signal = getattr(r, "on_signal", None)
            for fact_type in sorted(on or ()):
                if fact_type == TOOL_CALL:
                    raise StartupError(
                        f"rule {rule_id!r}: on={TOOL_CALL!r} matches no fact; use "
                        f"on=calls(...) for some tools, or on_signal=TOOL_CALL for every "
                        f"tool call")
                tool = tool_of(fact_type)
                if tool is not None and tool not in self.tools:
                    close = difflib.get_close_matches(tool, list(self.tools), n=3)
                    hint = f" (did you mean {', '.join(map(repr, close))}?)" if close else ""
                    raise StartupError(
                        f"rule {rule_id!r} is scoped to tool {tool!r}, which no upstream "
                        f"server exposes{hint}")
                if tool is None and fact_type != VERDICT:
                    raise StartupError(
                        f"rule {rule_id!r} is scoped to fact type {fact_type!r}, which the "
                        f"guard never produces: use on=calls(...) or on=VERDICT")
            for signal_type in sorted(on_signal or ()):
                if signal_type not in produced:
                    raise StartupError(
                        f"rule {rule_id!r}: on_signal={signal_type!r} matches no signal; "
                        f"the guard sends {TOOL_CALL!r} (tool calls) and {VERDICT!r} "
                        f"(verdict events)")
            visible = [fact_type for signal_type, fact_types in produced.items()
                       if on_signal is None or signal_type in on_signal
                       for fact_type in fact_types if on is None or fact_type in on]
            if not visible:
                raise StartupError(
                    f"rule {rule_id!r} can never run: tool calls come with the signal "
                    f"{TOOL_CALL!r} and verdict events with {VERDICT!r}, and its on= and "
                    f"on_signal= select none of them")
            if on is not None:
                continue  # checked by the core when the policy was compiled
            for name in sorted({leaf.field_name for leaf in _leaves(getattr(r, "condition", None))}):
                for fact_type in visible:
                    schema = schemas[fact_type]
                    if schema.field_spec(name) is None and schema.extra == "forbid":
                        what = (f"the calls to tool {tool_of(fact_type)!r}"
                                if fact_type != VERDICT else "verdict events")
                        raise StartupError(
                            f"rule {rule_id!r} reads the field {name!r}, which {what} do not "
                            f"have, so the rule would be UNKNOWN on them and the guard would "
                            f"refuse those calls: scope it with on=calls(...), "
                            f"on_signal=TOOL_CALL or on=VERDICT")

    def unknown_rules(self) -> list[str]:
        """The rules whose condition can be UNKNOWN on the facts they see
        (the core's analysis) and that could do more than allow: when one of
        them cannot decide, the guard refuses the call."""
        return [rule_id for rule_id, truths in self.engine.analysis().items()
                if Truth.UNKNOWN in truths and not can_only_allow(self.engine.rules, rule_id)]

    # -- the session ------------------------------------------------------------

    def begin(self, call: ToolCall, can_ask: bool = False) -> Outcome | Pending:
        """Decide a call. Returns its ``Outcome``, or a ``Pending`` call when
        the policy requires a human approval and ``can_ask`` is true."""
        with self._session:
            evaluation = self.evaluate(call)
            if evaluation.resolution.verdict != REQUIRE_APPROVAL:
                return self._finish(evaluation, None)
            if not can_ask:
                return self._finish(evaluation, Approval(
                    None, False, "unsupported", False,
                    "this client does not support MCP elicitation"))
            return Pending(evaluation, self._state_version())

    def conclude(self, pending: Pending, approval: Approval) -> Outcome:
        """Apply the answer to an approval request."""
        with self._session:
            evaluation, rechecked = pending.evaluation, False
            if self._state_version() != pending.state_version:
                evaluation, rechecked = self.evaluate(evaluation.call), True
            return self._finish(evaluation, approval, rechecked,
                                pending.evaluation.resolution.reasons)

    def refuse(self, call: ToolCall, source: str, detail: str) -> Outcome:
        """Refuse a call without evaluating it (tool not exposed, approval
        request unknown or not matching). The verdict event is still sent:
        the policy sees every refusal of the session."""
        with self._session:
            return self._finish(Evaluation(call, Resolution(DENY, source, detail=detail),
                                           omitted=self._limits(call)), None)

    def _limits(self, call: ToolCall) -> str | None:
        return argument_limits(call.arguments, self.config.max_argument_bytes,
                               self.config.max_argument_nodes)

    def _state_version(self) -> Any:
        try:
            ctx = self.context_store.get_latest(self.config.entity_id)
        except Exception:
            return object()  # unknown: never equal, the call is evaluated again
        return 0 if ctx is None else ctx.version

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
        # argument is also exposed as "arg.<name>", typed by the tool's input
        # schema, so that a condition such as Field("arg.path") is checked
        # when the policy is compiled and appears in the trace.
        for key, value in call.arguments.items():
            payload[f"arg.{key}"] = value
        return payload

    def evaluate(self, call: ToolCall) -> Evaluation:
        """Evaluate a call with the policy. Never raises: any failure is a
        ``DENY`` resolution that says why."""
        problem = self._limits(call)
        spec = self.tools.get(call.tool)
        if spec is None:
            return Evaluation(call, Resolution(
                DENY, "guard", detail="this tool is not exposed by any configured upstream "
                                      "server"), omitted=problem)
        if problem is not None:
            return Evaluation(call, Resolution(DENY, "limit", detail=problem), omitted=problem)
        problem = spec.argument_problem(call.arguments)
        if problem is not None:
            return Evaluation(call, Resolution(DENY, "schema", detail=problem))
        try:
            now = self.clock.now()
            fact = Fact(fact_id=uuid4(), entity_id=self.config.entity_id,
                        fact_type=spec.fact_type, _payload=self._payload(call), timestamp=now)
            signal = Signal(signal_id=uuid4(), fact=fact, signal_type=TOOL_CALL,
                            timestamp=now)
        except (TypeError, ValueError) as exc:
            # argument_limits checks the bounds of sinmonto values first, so
            # this is not expected; the message is not kept, it can quote
            # the arguments
            return Evaluation(call, Resolution(
                DENY, "limit", detail=f"the arguments are outside the sinmonto value "
                                      f"universe ({type(exc).__name__})"))
        try:
            decision = self.engine.evaluate(signal)
        except FactSchemaError as exc:
            return Evaluation(call, Resolution(DENY, "schema",
                                               detail=schema_message(exc, call.tool)),
                              call_fact_id=fact.fact_id)
        except Exception as exc:
            return Evaluation(call, Resolution(DENY, "error",
                                               failures=(("(engine)", _short(exc)),)),
                              call_fact_id=fact.fact_id)
        return Evaluation(call, resolve(decision, self.config.default_verdict,
                                        self.engine.rules),
                          call_fact_id=fact.fact_id, decision=decision)

    def _verdict_event(self, evaluation: Evaluation, verdict: str, source: str
                       ) -> tuple[Decision | None, Resolution | None]:
        """Submit the final verdict to the policy (signal ``mcp.verdict``), so
        that rules can keep per-session state (denials, suspension...). A
        rule that fails, or that cannot be decided while it could change the
        state, makes the call refused: the state would be wrong."""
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
            return None, Resolution(DENY, "error", failures=(("(verdict event)", _short(exc)),))
        failures, unknowns = state_problem(decision, self.engine.rules)
        if failures:
            return decision, Resolution(DENY, "error", failures=failures)
        if unknowns:
            return decision, Resolution(DENY, "unknown", unknowns=unknowns)
        return decision, None

    # -- outcome -----------------------------------------------------------------

    def _finish(self, evaluation: Evaluation, approval: Approval | None,
                rechecked: bool = False, requested_by: tuple[Any, ...] | None = None
                ) -> Outcome:
        """Decide the final verdict, update the state, write the audit line.
        ``requested_by``: the reasons the approval was asked for, when the
        call was decided again before the answer was applied."""
        res = evaluation.resolution
        verdict, source = res.verdict, res.source
        if verdict == REQUIRE_APPROVAL or (verdict == ALLOW and approval is not None):
            # a human answer always counts, even if the state changed so that
            # the policy would now allow the call without asking
            verdict = ALLOW if approval is not None and approval.approved else DENY
            source = "approval"
        vdecision, vproblem = self._verdict_event(evaluation, verdict, source)
        if vproblem is not None:
            verdict, source = DENY, vproblem.source
        message = self._message(evaluation, verdict, source, approval, vproblem)
        try:
            record = self._record(evaluation, verdict, source, approval, rechecked,
                                  requested_by if requested_by is not None else res.reasons,
                                  vdecision, vproblem)
        except Exception as exc:
            # the state already holds the verdict event: the line must exist
            record = self._base_record(evaluation.call, "the record could not be built")
            record.update(verdict=verdict, policy_verdict=res.verdict,
                          policy_source=res.source, source=source,
                          record_error=type(exc).__name__)
        return self._written(record, verdict, source, message, evaluation.call.tool)

    def record_approval_requested(self, evaluation: Evaluation, mechanism: str) -> None:
        """Audit line for an approval asked through ``input_required`` (the
        final decision line follows when the client answers)."""
        record = self._base_record(evaluation.call, evaluation.omitted)
        record.update(event="approval_requested", mechanism=mechanism,
                      reasons=[_reason(r) for r in evaluation.resolution.reasons])
        self.audit.write(record)

    def record_startup_failure(self, error: str) -> None:
        record_startup_failure(self.audit, error)

    def _written(self, record: dict[str, Any], verdict: str, source: str,
                 message: str, tool: str) -> Outcome:
        try:
            written = self.audit.write(record)
        except Exception as exc:
            sys.stderr.write(f"sinmonto-mcp: cannot write the audit log: "
                             f"{type(exc).__name__}: {exc}\n")
            return Outcome(DENY, "error",
                           f"sinmonto-mcp denied the call to tool '{tool}': "
                           "the audit log cannot be written, so the guard fails closed.",
                           record)
        return Outcome(verdict, source, message, written)

    def _base_record(self, call: ToolCall, omitted: str | None = None) -> dict[str, Any]:
        record: dict[str, Any] = {
            "event": "decision",
            "session": self.config.entity_id,
            "client": call.client,
            "tool": call.tool,
            "upstream": call.upstream,
            "upstream_tool": call.upstream_tool,
        }
        if omitted is not None:
            record["arguments"] = None
            record["arguments_omitted"] = omitted
        elif self.config.redact_arguments:
            record["arguments"] = redact_arguments(call.arguments)
        else:
            record["arguments"] = plain(dict(call.arguments))
        return record

    def _failures(self, failures: Iterable[tuple[str, str]]) -> list[dict[str, str]]:
        redact = self.config.redact_arguments
        return [{"rule_id": rule_id,
                 "error": f"{failure_type(text)}: <redacted>" if redact else text}
                for rule_id, text in failures]

    def _record(self, evaluation: Evaluation, verdict: str, source: str,
                approval: Approval | None, rechecked: bool, requested_by: tuple[Any, ...],
                vdecision: Decision | None, vproblem: Resolution | None) -> dict[str, Any]:
        redact = self.config.redact_arguments
        res = evaluation.resolution
        decision = evaluation.decision
        record = self._base_record(evaluation.call, evaluation.omitted)
        record.update(
            verdict=verdict,
            policy_verdict=res.verdict,
            policy_source=res.source,
            source=source,
            reasons=[_reason(r) for r in res.reasons],
            effects=[effect_as_dict(e) for e in decision.effects] if decision else [],
            failures=self._failures(res.failures),
            unknowns=[{"rule_id": r, "condition": leaf, "why": why}
                      for r, leaf, why in res.unknowns],
            detail=res.detail,
            approval=None if approval is None else {
                "mechanism": approval.mechanism, "asked": approval.asked,
                "action": approval.action, "approved": approval.approved,
                "detail": approval.detail, "rechecked": rechecked,
                "requested_by": [_reason(r) for r in requested_by],
            },
            decision=None if decision is None else {
                "signal_id": decision.signal_id,
                "context_version": decision.context_version,
                "has_errors": decision.has_errors,
                "has_unknowns": decision.has_unknowns,
                "trace": trace_as_dict(decision.trace, redact),
            },
            verdict_event=None if vdecision is None and vproblem is None else {
                "signal_id": None if vdecision is None else vdecision.signal_id,
                "context_version": None if vdecision is None else vdecision.context_version,
                "has_errors": None if vdecision is None else vdecision.has_errors,
                "has_unknowns": None if vdecision is None else vdecision.has_unknowns,
                "effects": [] if vdecision is None
                else [effect_as_dict(e) for e in vdecision.effects],
                "failures": self._failures(vproblem.failures) if vproblem else [],
                "unknowns": [] if vproblem is None else [
                    {"rule_id": r, "condition": leaf, "why": why}
                    for r, leaf, why in vproblem.unknowns],
                "trace": None if vdecision is None else trace_as_dict(vdecision.trace, redact),
            },
        )
        return record

    def _message(self, evaluation: Evaluation, verdict: str, source: str,
                 approval: Approval | None, vproblem: Resolution | None) -> str:
        """What the client reads when the call is refused: the first cause,
        then a failure of the verdict event if there is one."""
        if verdict == ALLOW:
            return ""
        res = evaluation.resolution
        head = f"sinmonto-mcp denied the call to tool '{evaluation.call.tool}'"
        asked = res.verdict == REQUIRE_APPROVAL or (approval is not None and res.verdict == ALLOW)
        if res.source in ("error", "unknown") or res.detail is not None:
            lines = _refusal(head, res, event=False)
        elif asked and not (approval is not None and approval.approved):
            lines = [f"{head}: a human approval is required."]
            lines += describe(res.reasons)
            lines.append(f"Not approved: {approval.detail if approval else 'no approval'}.")
        elif res.verdict == DENY:
            lines = ([f"{head}: no policy rule decided, and the default verdict is DENY."]
                     if res.source == "default" else [f"{head}:"] + describe(res.reasons))
        elif vproblem is not None:
            return "\n".join(_refusal(head, vproblem, event=True))
        else:  # not reached: an ALLOW without a verdict event problem is not refused
            lines = [f"{head}."]
        if vproblem is not None:
            lines += _refusal("The outcome could not be recorded either", vproblem, event=True)
        return "\n".join(lines)


def _refusal(head: str, res: Resolution, event: bool) -> list[str]:
    """Lines for a refusal by error, unknown or a detail (limit, schema...)."""
    if res.source == "error":
        failed = "; ".join(f"{r}: {failure_type(t)}" for r, t in res.failures)
        where = "the verdict event" if event else "the policy evaluation"
        return [f"{head}: {where} failed, so the guard fails closed ({failed}; "
                "details in the audit log)."]
    if res.source == "unknown":
        what = "record the outcome" if event else "decide"
        return ([f"{head}: the policy could not {what}, so the guard fails closed:"]
                + describe_unknowns(res.unknowns))
    return [f"{head}: {res.detail}."]


def _leaves(condition: Any) -> list[Any]:
    """The field conditions of a condition tree (public attributes of the
    core's FieldCondition and CompositeCondition)."""
    found, stack = [], [condition]
    while stack:
        node = stack.pop()
        if node is None:
            continue
        if isinstance(getattr(node, "field_name", None), str):
            found.append(node)
        else:
            stack.extend(getattr(node, "children", ()) or ())
    return found


def _reason(r: Any) -> dict[str, Any]:
    return {"effect_type": r.effect_type, "rule_id": r.rule_id, "reason": r.reason,
            "condition": r.condition}


def record_startup_failure(audit: AuditLog, error: str) -> None:
    """Write a ``startup_failed`` line, so that a guard that refused to start
    is traced. Errors while writing are reported on stderr only."""
    try:
        audit.write({"event": "startup_failed", "error": error})
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"sinmonto-mcp: cannot write the audit log: {exc}\n")
