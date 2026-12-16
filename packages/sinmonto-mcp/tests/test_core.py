"""Unit tests of the decision core, without MCP: verdicts, typing of the
arguments, limits, scopes, the verdict event, approvals, concurrency."""

from __future__ import annotations

import contextlib
import io
import json
import math
import threading
import time
import unittest
from decimal import Decimal
from typing import Any

import _support  # noqa: F401
from _support import TEST_POLICY, Workspace, fake_specs
from sinmonto import (
    Effect,
    FrozenContext,
    InMemoryContextStore,
    StaleContextError,
)

from sinmonto_mcp import (
    ALLOW,
    DENY,
    REQUIRE_APPROVAL,
    TOOL_CALL,
    VERDICT,
    allow,
    allow_rule,
    calls,
    deny,
    deny_rule,
    require_approval,
)
from sinmonto_mcp._audit import REDACTED, AuditLog, verify_chain
from sinmonto_mcp._config import ConfigError, load_config
from sinmonto_mcp._guard import (
    Approval,
    Guard,
    Outcome,
    Pending,
    StartupError,
    ToolCall,
    record_startup_failure,
)
from sinmonto_mcp._proxy import approval_from
from sinmonto_mcp._schema import tool_spec

HEADER = """
from sinmonto import Effect, Field, rule
from sinmonto_mcp import (ALLOW, DENY, REQUIRE_APPROVAL, TOOL_CALL, VERDICT, allow, deny,
                          require_approval, allow_rule, deny_rule, approval_rule, calls)
"""

YES = Approval("elicitation/create", True, "accept", True, "approved by the user")
NO = Approval("elicitation/create", True, "decline", False, "the user declined")
SECRET = "SECRET-VALUE-3c9e"


def call(tool: str, **arguments: Any) -> ToolCall:
    return ToolCall(tool, "fake", tool, arguments)


class GuardTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def guard(self, body: str | None = None, *, tools: list[str] | None = None,
              specs: list[Any] | None = None, context_store: Any = None,
              audit: Any = None, **config: Any) -> Guard:
        policy = self.ws.write_policy(HEADER + body) if body is not None else TEST_POLICY
        cfg = load_config(self.ws.write_config(policy=policy, **config))
        return Guard(cfg, specs if specs is not None else fake_specs(tools),
                     context_store=context_store, audit=audit)

    def state(self, guard: Guard) -> dict[str, Any]:
        ctx = guard.context_store.get_latest(guard.config.entity_id)
        return {} if ctx is None else dict(ctx.values)

    def decide(self, guard: Guard, c: ToolCall, approval: Approval | None = None) -> Outcome:
        result = guard.begin(c, can_ask=approval is not None)
        if isinstance(result, Pending):
            return guard.conclude(result, approval)
        return result


class VerdictTest(GuardTestCase):
    VERDICT_RULES = """
def register(engine, settings):
    @allow_rule(on=calls("unlisted"), engine=engine)
    def a(ctx, fact):
        return "ok" if fact.payload["arguments"].get("a") else None
    @approval_rule(on=calls("unlisted"), engine=engine)
    def r(ctx, fact):
        return "ask" if fact.payload["arguments"].get("r") else None
    @deny_rule(on=calls("unlisted"), engine=engine)
    def d(ctx, fact):
        return "no" if fact.payload["arguments"].get("d") else None
"""

    def test_deny_wins_over_approval_wins_over_allow(self) -> None:
        guard = self.guard(self.VERDICT_RULES)
        for flags in ("", "a", "r", "d", "ar", "ad", "rd", "ard"):
            expected = (DENY if "d" in flags else REQUIRE_APPROVAL if "r" in flags
                        else ALLOW if "a" in flags else DENY)
            with self.subTest(flags=flags):
                res = guard.evaluate(call("unlisted", **{f: True for f in flags})).resolution
                self.assertEqual((res.verdict, res.source),
                                 (expected, "rule" if flags else "default"))
                self.assertTrue(all(r.effect_type == expected for r in res.reasons))

    def test_every_reason_of_the_winning_verdict_is_kept_in_order(self) -> None:
        guard = self.guard("""
def register(engine, settings):
    @deny_rule(on=calls("unlisted"), priority=5, engine=engine)
    def d2(ctx, fact):
        return "two"
    @allow_rule(on=calls("unlisted"), priority=9, engine=engine)
    def a(ctx, fact):
        return "ok"
    @deny_rule(on=calls("unlisted"), priority=7, engine=engine)
    def d1(ctx, fact):
        return "one"
""")
        res = guard.evaluate(call("unlisted")).resolution
        self.assertEqual([(r.rule_id, r.reason) for r in res.reasons],
                         [("d1", "one"), ("d2", "two")])

    def test_no_verdict_effect_uses_the_default_and_keeps_other_effects(self) -> None:
        body = """
def register(engine, settings):
    @rule(name="n", on=calls("unlisted"), emits=("NOTIFY",), writes=(), derives=False,
          engine=engine)
    def n(ctx, fact):
        return Effect("NOTIFY", {"x": 1}, "n")
"""
        for name, verdict in (("deny", DENY), ("allow", ALLOW),
                              ("require_approval", REQUIRE_APPROVAL)):
            with self.subTest(default=name):
                res = self.guard(body, default_verdict=name).evaluate(call("unlisted")).resolution
                self.assertEqual((res.verdict, res.source), (verdict, "default"))
                self.assertEqual(res.other_effects, (Effect("NOTIFY", {"x": 1}, "n"),))

    def test_a_failing_rule_denies_even_with_allow(self) -> None:
        guard = self.guard(redact=False)
        outcome = self.decide(guard, call("crash"))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "error"))
        self.assertEqual(outcome.record["failures"],
                         [{"rule_id": "crashing_rule", "error": "RuntimeError: bug in the policy"}])
        # the client sees the type, never the message of a policy exception
        self.assertIn("crashing_rule: RuntimeError", outcome.message)
        self.assertNotIn("bug in the policy", outcome.message)

    def test_an_undecidable_rule_denies(self) -> None:
        guard = self.guard("""
def register(engine, settings):
    @deny_rule(on=calls("pay"), condition=Field("arg.note") == "forbidden", engine=engine)
    def no_forbidden_note(ctx, fact):
        return "forbidden note"
    @allow_rule(on=calls("pay"), engine=engine)
    def ok(ctx, fact):
        return "ok"
""")
        outcome = self.decide(guard, call("pay", amount=5))  # note is optional: absent
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "unknown"))
        self.assertEqual(outcome.record["unknowns"], [{
            "rule_id": "no_forbidden_note", "condition": "arg.note eq 'forbidden'",
            "why": "field 'arg.note' is missing"}])
        self.assertIn("could not decide", outcome.message)
        self.assertIn("field 'arg.note' is missing", outcome.message)
        self.assertEqual(self.decide(guard, call("pay", amount=5, note="fine")).verdict, ALLOW)
        self.assertEqual(guard.unknown_rules(), ["no_forbidden_note"])

    def test_an_undecidable_rule_that_can_only_allow_is_not_triggered(self) -> None:
        body = """
def register(engine, settings):
    @allow_rule(on=calls("pay"), condition=Field("arg.note") == "trusted", engine=engine)
    def trusted(ctx, fact):
        return "trusted note"
"""
        res = self.guard(body).evaluate(call("pay", amount=5)).resolution
        self.assertEqual((res.verdict, res.source), (DENY, "default"))
        res = self.guard(body, default_verdict="allow").evaluate(call("pay", amount=5)).resolution
        self.assertEqual((res.verdict, res.source), (ALLOW, "default"))
        res = self.guard(body).evaluate(call("pay", amount=5, note="trusted")).resolution
        self.assertEqual((res.verdict, res.source), (ALLOW, "rule"))
        self.assertEqual(self.guard(body).unknown_rules(), [])

    def test_a_rule_that_could_do_more_than_allow_is_not_ignored(self) -> None:
        for declaration in ('writes=("x",)', "derives=True"):
            body = f"""
def register(engine, settings):
    @allow_rule(on=calls("pay"), condition=Field("arg.note") == "trusted", {declaration},
                engine=engine)
    def trusted(ctx, fact):
        return "trusted note"
"""
            with self.subTest(declaration):
                res = self.guard(body, default_verdict="allow").evaluate(
                    call("pay", amount=5)).resolution
                self.assertEqual((res.verdict, res.source), (DENY, "unknown"))
        undeclared = """
def register(engine, settings):
    @rule(name="trusted", on=calls("pay"), condition=Field("arg.note") == "trusted",
          engine=engine)
    def trusted(ctx, fact):
        return allow("trusted")
"""
        res = self.guard(undeclared, default_verdict="allow").evaluate(
            call("pay", amount=5)).resolution
        self.assertEqual((res.verdict, res.source), (DENY, "unknown"))


class ArgumentTypingTest(GuardTestCase):
    """The arguments follow the input schema the upstream published, before
    any rule runs: a comparison never meets a value of another type."""

    def test_amount_as_text_null_or_missing_is_refused_not_compared(self) -> None:
        guard = self.guard()
        for arguments, fragment in (
            ({"amount": "5000"}, "argument 'amount' of tool 'pay': expected number"),
            ({"amount": None}, "argument 'amount' of tool 'pay': expected number"),
            ({"amount": True}, "argument 'amount' of tool 'pay': expected number"),
            ({}, "argument 'amount' of tool 'pay' is required"),
        ):
            with self.subTest(arguments=arguments):
                outcome = self.decide(guard, call("pay", **arguments))
                self.assertEqual((outcome.verdict, outcome.source), (DENY, "schema"))
                self.assertIn(fragment, outcome.message)
                self.assertEqual(outcome.record["decision"], None)  # no rule ran

    def test_nan_is_refused_and_infinities_are_ordered(self) -> None:
        guard = self.guard()
        outcome = self.decide(guard, call("pay", amount=math.nan))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "schema"))
        self.assertIn("expected number; got NaN", outcome.message)
        self.assertEqual(self.decide(guard, call("pay", amount=math.inf)).record["reasons"][0]
                         ["rule_id"], "big_payment")
        self.assertEqual(self.decide(guard, call("pay", amount=1000)).verdict, ALLOW)
        self.assertEqual(self.decide(guard, call("pay", amount=1000.5)).verdict, DENY)

    def test_undeclared_argument_is_refused(self) -> None:
        outcome = self.decide(self.guard(), call("write_file", path="/work/a", content="x",
                                                 mode="755"))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "schema"))
        self.assertIn("argument 'mode' is not declared in the input schema of tool "
                      "'write_file'", outcome.message)

    def test_enum_values_are_checked(self) -> None:
        guard = self.guard()
        outcome = self.decide(guard, call("pay", amount=5, currency="GBP"))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "schema"))
        self.assertIn('must be one of "EUR", "USD"', outcome.message)
        self.assertEqual(self.decide(guard, call("pay", amount=5, currency="EUR")).verdict, ALLOW)

    def test_a_tool_that_allows_any_argument_gets_them(self) -> None:
        guard = self.guard(default_verdict="allow")
        outcome = self.decide(guard, call("unlisted", anything=[1, {"x": None}], other="y"))
        self.assertEqual((outcome.verdict, outcome.source), (ALLOW, "default"))

    def test_integer_follows_json_schema(self) -> None:
        spec = tool_spec("count", "fake", "count", {
            "type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]})
        guard = self.guard("def register(engine, settings):\n    pass\n", specs=[spec],
                           default_verdict="allow")
        for n, verdict in ((3, ALLOW), (3.0, ALLOW), (-0.0, ALLOW), (3.5, DENY),
                           (math.inf, DENY), (True, DENY), ("3", DENY)):
            with self.subTest(n=n):
                self.assertEqual(guard.evaluate(ToolCall("count", "fake", "count", {"n": n}))
                                 .resolution.verdict, verdict)

    def test_extra_arguments_typed_by_additional_properties(self) -> None:
        spec = tool_spec("tag", "fake", "tag", {
            "type": "object", "additionalProperties": {"type": "string"}})
        guard = self.guard("def register(engine, settings):\n    pass\n", specs=[spec],
                           default_verdict="allow")
        ok = guard.evaluate(ToolCall("tag", "fake", "tag", {"a": "x", "b": "y"})).resolution
        self.assertEqual(ok.verdict, ALLOW)
        bad = guard.evaluate(ToolCall("tag", "fake", "tag", {"a": "x", "b": 3})).resolution
        self.assertEqual((bad.verdict, bad.source), (DENY, "schema"))
        self.assertIn("argument 'b' of tool 'tag': expected text", bad.detail)


class LimitsTest(GuardTestCase):
    def test_each_limit_refuses_and_the_arguments_are_not_recorded(self) -> None:
        guard = self.guard(limits={"max_argument_nodes": 150, "max_argument_bytes": 300},
                           settings={"max_denials": 100}, default_verdict="allow")
        deep: Any = 1
        for _ in range(99):
            deep = [deep]
        cases = {
            "nodes": ({"xs": [0] * 160}, "more than 150 JSON values"),
            "bytes": ({"s": "x" * 400}, "more than 300 (limit max_argument_bytes)"),
            "depth": ({"x": deep}, "more than 99 levels deep"),
            "integer": ({"n": 2**2001}, "more than 2000 bits"),
        }
        for label, (arguments, fragment) in cases.items():
            with self.subTest(label):
                outcome = self.decide(guard, call("unlisted", **arguments))
                self.assertEqual((outcome.verdict, outcome.source), (DENY, "limit"))
                self.assertIn(fragment, outcome.message)
                self.assertIsNone(outcome.record["arguments"])
                self.assertIn(fragment, outcome.record["arguments_omitted"])
        self.assertEqual(self.decide(guard, call("unlisted", xs=list(range(40)))).verdict, ALLOW)

    def test_a_refused_unknown_tool_with_huge_arguments_is_recorded_without_them(self) -> None:
        guard = self.guard(limits={"max_argument_bytes": 100})
        outcome = guard.refuse(ToolCall("nope", "", "nope", {"blob": "x" * 10_000}), "guard",
                               "this tool is not exposed")
        self.assertEqual(outcome.verdict, DENY)
        self.assertIsNone(outcome.record["arguments"])
        self.assertLess(self.ws.audit.stat().st_size, 5_000)
        self.assertEqual(self.state(guard)["denials"], 1)  # the policy saw the refusal


class ScopeTest(GuardTestCase):
    """A rule that could never run, or that reads a field some of its facts
    lack, is refused at startup."""

    def body(self, decorator: str) -> str:
        return ("def register(engine, settings):\n"
                f"    @{decorator}\n"
                "    def r(ctx, fact):\n"
                "        return 'x'\n")

    def test_refused_scopes(self) -> None:
        cases = {
            "deny_rule(on=TOOL_CALL, engine=engine)": "matches no fact",
            "deny_rule(on=calls('writ_file'), engine=engine)":
                "tool 'writ_file', which no upstream server exposes (did you mean 'write_file'",
            "deny_rule(on='custom.type', engine=engine)": "which the guard never produces",
            "deny_rule(on_signal='custom', engine=engine)": "matches no signal",
            "deny_rule(on=calls('pay'), on_signal=VERDICT, engine=engine)": "can never run",
            "deny_rule(on=VERDICT, on_signal=TOOL_CALL, engine=engine)": "can never run",
            "deny_rule(condition=Field('tool') == 'x', engine=engine)":
                "reads the field 'tool', which verdict events do not have",
            "deny_rule(on_signal=TOOL_CALL, condition=Field('arg.path') == '/etc', engine=engine)":
                "reads the field 'arg.path', which the calls to tool",
            "deny_rule(on_signal=VERDICT, condition=Field('arg.path') == '/etc', engine=engine)":
                "which verdict events do not have",
            "deny_rule(on=calls('write_file'), condition=Field('arg.pth') == '/etc', "
            "engine=engine)": "did you mean 'arg.path'",
            "deny_rule(on=calls('pay'), condition=Field('arg.amount') == 'x', engine=engine)":
                "can never be true",
        }
        for decorator, fragment in cases.items():
            with self.subTest(decorator):
                with self.assertRaises(StartupError) as caught:
                    self.guard(self.body(decorator))
                self.assertIn(fragment, str(caught.exception))

    def test_accepted_scopes(self) -> None:
        for decorator in (
            "deny_rule(on_signal=TOOL_CALL, condition=Field('tool') == 'pay', engine=engine)",
            "deny_rule(on=calls('read_file', 'write_file'), condition="
            "Field('arg.path') == '/etc/passwd', engine=engine)",
            "deny_rule(on=VERDICT, condition=Field('verdict') == DENY, engine=engine)",
            "deny_rule(on=[*calls('pay'), VERDICT], engine=engine)",
            "deny_rule(on_signal=[TOOL_CALL, VERDICT], engine=engine)",
            "deny_rule(engine=engine)",
        ):
            with self.subTest(decorator):
                self.guard(self.body(decorator))


class VerdictEventTest(GuardTestCase):
    def test_a_failing_verdict_event_turns_allow_into_deny(self) -> None:
        guard = self.guard("""
def register(engine, settings):
    @allow_rule(on=calls("unlisted"), engine=engine)
    def ok(ctx, fact):
        return "ok"
    @rule(name="broken_state", on=VERDICT, condition=Field("verdict") == ALLOW, engine=engine)
    def broken(ctx, fact):
        raise RuntimeError("state bug")
""")
        outcome = self.decide(guard, call("unlisted"))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "error"))
        self.assertEqual(outcome.record["policy_verdict"], ALLOW)
        self.assertIn("the verdict event failed", outcome.message)
        self.assertEqual(outcome.record["verdict_event"]["failures"],
                         [{"rule_id": "broken_state", "error": "RuntimeError: <redacted>"}])

    def test_an_undecidable_state_rule_refuses_unless_it_cannot_change_the_state(self) -> None:
        template = """
def register(engine, settings):
    @rule(name="track", on=VERDICT, condition=Field("call_id") > "", emits=(),
          {declaration}, engine=engine)
    def track(ctx, fact):
        return None
"""
        # a refusal without evaluation has no call fact: call_id is null, and
        # null has no order: the condition is UNKNOWN
        guard = self.guard(template.format(declaration='writes=("seen",), derives=False'))
        outcome = guard.refuse(ToolCall("nope", "", "nope", {}), "guard", "not exposed")
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "unknown"))
        self.assertIn("could not record the outcome", outcome.message)
        guard = self.guard(template.format(declaration="writes=(), derives=False"))
        outcome = guard.refuse(ToolCall("nope", "", "nope", {}), "guard", "not exposed")
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "guard"))

    def test_every_refusal_reaches_the_policy(self) -> None:
        guard = self.guard(limits={"max_argument_nodes": 5})
        self.decide(guard, call("write_file", path="/etc/x", content=""))   # rule
        self.decide(guard, call("pay", amount="1"))                          # schema
        guard.refuse(ToolCall("nope", "", "nope", {}), "guard", "not exposed")  # guard
        self.assertEqual(self.state(guard)["denials"], 3)
        self.assertTrue(self.state(guard)["suspended"])
        outcome = self.decide(guard, call("read_file", path="/work/a"))
        self.assertEqual((outcome.verdict, outcome.record["reasons"][0]["rule_id"]),
                         (DENY, "suspended"))
        self.decide(guard, call("unlisted", xs=list(range(10))))             # limit
        self.assertEqual(self.state(guard)["denials"], 5)


class ApprovalTest(GuardTestCase):
    def test_answers(self) -> None:
        guard = self.guard()
        c = call("run_command", command="ls")
        self.assertEqual(self.decide(guard, c, YES).verdict, ALLOW)
        self.assertEqual(self.decide(guard, c, NO).verdict, DENY)
        outcome = guard.begin(c, can_ask=False)
        self.assertIsInstance(outcome, Outcome)
        self.assertEqual(outcome.verdict, DENY)
        self.assertIn("a human approval is required", outcome.message)
        self.assertIn("does not support MCP elicitation", outcome.message)
        self.assertEqual(outcome.record["approval"]["action"], "unsupported")

    def test_the_verdict_event_says_a_human_decided(self) -> None:
        guard = self.guard()
        outcome = self.decide(guard, call("run_command", command="ls"), YES)
        self.assertEqual((outcome.record["source"], outcome.record["policy_source"]),
                         ("approval", "rule"))
        self.assertEqual(outcome.record["verdict_event"]["trace"]["entity_id"], "default")

    def test_the_call_is_decided_again_if_the_state_changed_during_the_wait(self) -> None:
        guard = self.guard(settings={"workdir": "/work", "max_denials": 2})
        pending = guard.begin(call("run_command", command="ls"), can_ask=True)
        self.assertIsInstance(pending, Pending)
        for _ in range(2):  # meanwhile, two denials suspend the session
            self.decide(guard, call("write_file", path="/etc/x", content=""))
        outcome = guard.conclude(pending, YES)
        self.assertEqual(outcome.verdict, DENY)
        self.assertEqual(outcome.record["reasons"][0]["rule_id"], "suspended")
        self.assertTrue(outcome.record["approval"]["rechecked"])
        # why the approval was asked stays in the record
        self.assertEqual([r["rule_id"] for r in outcome.record["approval"]["requested_by"]],
                         ["commands_need_approval"])

    def test_without_a_state_change_the_answer_applies_directly(self) -> None:
        guard = self.guard()
        pending = guard.begin(call("run_command", command="ls"), can_ask=True)
        outcome = guard.conclude(pending, YES)
        self.assertEqual(outcome.verdict, ALLOW)
        self.assertFalse(outcome.record["approval"]["rechecked"])

    def test_a_refusal_by_the_human_always_wins(self) -> None:
        # the policy requires approval only until one call was allowed
        guard = self.guard("""
def register(engine, settings):
    @approval_rule(on=calls("unlisted"), engine=engine)
    def first_time(ctx, fact):
        return "first call" if not ctx.get("allowed") else None
    @allow_rule(on=calls("unlisted", "read_file"), engine=engine)
    def ok(ctx, fact):
        return "ok"
    @rule(name="count", on=VERDICT, condition=Field("verdict") == ALLOW, emits=(),
          writes=("allowed",), derives=False, engine=engine)
    def count(ctx, fact):
        return {"allowed": ctx.get("allowed", 0) + 1}
""", default_verdict="allow")
        pending = guard.begin(call("unlisted"), can_ask=True)
        self.decide(guard, call("read_file", path="/x"))  # the state changes
        outcome = guard.conclude(pending, NO)
        self.assertTrue(outcome.record["approval"]["rechecked"])
        self.assertEqual(outcome.record["policy_verdict"], ALLOW)  # no approval needed now
        self.assertEqual(outcome.verdict, DENY)                   # but the human said no

    def test_default_verdict_require_approval(self) -> None:
        guard = self.guard("def register(engine, settings):\n    pass\n",
                           default_verdict="require_approval")
        self.assertEqual(self.decide(guard, call("unlisted"), YES).verdict, ALLOW)
        outcome = guard.begin(call("unlisted"))
        self.assertEqual(outcome.verdict, DENY)
        self.assertIn("a human approval is required", outcome.message)


class ConcurrencyTest(GuardTestCase):
    def test_concurrent_calls_are_decided_one_after_the_other(self) -> None:
        guard = self.guard("""
def register(engine, settings):
    budget = settings["budget"]
    @deny_rule(on=calls("pay"), engine=engine)
    def over_budget(ctx, fact):
        return "budget spent" if ctx.get("allowed", 0) >= budget else None
    @allow_rule(on=calls("pay"), engine=engine)
    def within_budget(ctx, fact):
        return "within budget" if ctx.get("allowed", 0) < budget else None
    @rule(name="count", on=VERDICT, condition=Field("verdict") == ALLOW, emits=(),
          writes=("allowed",), derives=False, engine=engine)
    def count(ctx, fact):
        return {"allowed": ctx.get("allowed", 0) + 1}
""", settings={"budget": 7}, fsync="never")
        outcomes: list[Outcome] = []
        lock = threading.Lock()
        start = threading.Barrier(40)

        def worker() -> None:
            start.wait()
            outcome = guard.begin(call("pay", amount=1))
            with lock:
                outcomes.append(outcome)

        threads = [threading.Thread(target=worker) for _ in range(40)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        verdicts = [o.verdict for o in outcomes]
        self.assertEqual((verdicts.count(ALLOW), verdicts.count(DENY)), (7, 33))
        self.assertEqual(self.state(guard)["allowed"], 7)
        report = verify_chain(self.ws.audit)
        self.assertEqual((report.lines, report.problems), (40, ()))


class RedactionTest(GuardTestCase):
    BODY = """
def register(engine, settings):
    @deny_rule(on=calls("pay"), condition=Field("arg.note") == "x", engine=engine)
    def looks_at_the_note(ctx, fact):
        return "no"
    @allow_rule(on=calls("pay"), engine=engine)
    def quotes_the_note(ctx, fact):
        raise RuntimeError("boom " + fact.payload["arg.note"])
"""

    def test_no_argument_value_reaches_a_redacted_audit_log(self) -> None:
        guard = self.guard(self.BODY)
        outcome = self.decide(guard, call("pay", amount=5, note=SECRET))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "error"))
        self.assertEqual(outcome.record["arguments"], {"amount": REDACTED, "note": REDACTED})
        self.assertEqual(outcome.record["failures"],
                         [{"rule_id": "quotes_the_note", "error": "RuntimeError: <redacted>"}])
        self.assertNotIn(SECRET, self.ws.audit.read_text())
        self.assertNotIn(SECRET, outcome.message)

    def test_without_redaction_everything_is_recorded(self) -> None:
        guard = self.guard(self.BODY, redact=False)
        outcome = self.decide(guard, call("pay", amount=5, note=SECRET))
        self.assertEqual(outcome.record["arguments"], {"amount": 5, "note": SECRET})
        self.assertIn(f"RuntimeError: boom {SECRET}", self.ws.audit.read_text())
        traces = outcome.record["decision"]["trace"]["rule_traces"]
        values = [t["condition_tree"]["actual_value"] for t in traces if t["condition_tree"]]
        self.assertIn(SECRET, values)


class GuardLifeTest(GuardTestCase):
    def test_stale_context_denies_without_retry(self) -> None:
        class StaleStore(InMemoryContextStore):
            saves = 0

            def save_all(self, contexts: Any) -> None:
                StaleStore.saves += 1
                frozen = contexts[0]
                raise StaleContextError(frozen.entity_id, frozen.version, frozen.version)

        guard = self.guard(context_store=StaleStore(), redact=False)
        # every evaluation saves a new version of the context
        outcome = self.decide(guard, call("read_file", path="/x"))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "error"))
        self.assertEqual(outcome.record["failures"][0]["rule_id"], "(engine)")
        self.assertIn("StaleContextError", outcome.record["failures"][0]["error"])
        self.assertIn("the policy evaluation failed", outcome.message)
        self.assertIn("(engine): StaleContextError", outcome.message)
        self.assertIn("The outcome could not be recorded either: the verdict event failed",
                      outcome.message)
        self.assertEqual(StaleStore.saves, 2)  # the call, then the verdict event: no retry

    def test_policy_errors_at_startup(self) -> None:
        for source in ("x = 1\n", "raise ImportError('nope')\n",
                       "def register(engine, settings):\n    engine.compile()\n",
                       "def register(engine, settings):\n    raise ValueError('bad')\n"):
            with self.subTest(source=source):
                with self.assertRaises(StartupError):
                    self.guard(source)

    def test_declarations_for_sinmonto_cli_are_refused(self) -> None:
        for name, value in (("FACT_SCHEMAS", "[]"), ("ENGINE_CONFIG", "None")):
            with self.subTest(name=name):
                source = f"{name} = {value}\ndef register(engine, settings):\n    pass\n"
                with self.assertRaises(StartupError) as caught:
                    self.guard(source)
                self.assertIn(f"defines {name}", str(caught.exception))

    def test_two_upstreams_cannot_expose_the_same_name(self) -> None:
        with self.assertRaises(StartupError):
            self.guard(specs=fake_specs(["read_file"]) + fake_specs(["read_file"]))

    def test_settings_are_a_private_copy(self) -> None:
        guard = self.guard("def register(engine, settings):\n    settings['workdir'] = 'x'\n")
        self.assertEqual(guard.config.policy_settings["workdir"], "/work")

    def test_clock_floor_after_a_restart(self) -> None:
        store = InMemoryContextStore()
        future = Decimal(int(time.time()) + 100_000)
        store.save(FrozenContext("default", 7, {"allowed": 1}, (), future))
        guard = self.guard(context_store=store)
        outcome = self.decide(guard, call("read_file", path="/x"))
        self.assertEqual(outcome.verdict, ALLOW)
        self.assertEqual(self.state(guard)["allowed"], 2)
        self.assertGreaterEqual(Decimal(outcome.record["timestamp"]), future)

    def test_policy_prints_do_not_reach_stdout(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.guard("print('hello at import')\n"
                       "def register(engine, settings):\n    print('hello in register')\n")
        self.assertEqual(out.getvalue(), "")  # stdout is the MCP channel
        self.assertEqual(err.getvalue(), "hello at import\nhello in register\n")

    def test_audit_failure_fails_closed(self) -> None:
        class Broken(AuditLog):
            def write(self, record: Any) -> dict[str, Any]:
                raise OSError("disk full")

        guard = self.guard(audit=Broken(self.ws.audit))
        with contextlib.redirect_stderr(io.StringIO()):
            outcome = self.decide(guard, call("read_file", path="/x"))
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "error"))
        self.assertIn("the audit log cannot be written", outcome.message)

    def test_startup_failure_is_recorded(self) -> None:
        record_startup_failure(AuditLog(self.ws.audit), "policy broken")
        line = json.loads(self.ws.audit.read_text())
        self.assertEqual((line["event"], line["error"]), ("startup_failed", "policy broken"))


class HelpersTest(unittest.TestCase):
    def test_effect_helpers(self) -> None:
        self.assertEqual(deny("r", "why"), Effect(DENY, {"reason": "why"}, "r"))
        self.assertEqual(allow("r"), Effect(ALLOW, {"reason": ""}, "r"))
        self.assertEqual(require_approval("r", "x").effect_type, REQUIRE_APPROVAL)
        for bad in (("", "x"), (None, "x"), ("r", 3)):
            with self.assertRaises(TypeError):
                deny(*bad)  # type: ignore[arg-type]

    def test_verdict_decorators_declare_what_the_rule_can_do(self) -> None:
        @deny_rule(on=calls("t"))
        def no(ctx: Any, fact: Any) -> str:
            return "because"

        self.assertEqual((no.rule_id, no.emits, no.writes, no.derives),
                         ("no", frozenset({DENY}), frozenset(), False))
        self.assertEqual(no.action(None, None), deny("no", "because"))

        @allow_rule("custom_id", writes=("x",))
        def yes(ctx: Any, fact: Any) -> None:
            return None

        self.assertEqual((yes.rule_id, yes.writes), ("custom_id", frozenset({"x"})))
        self.assertIsNone(yes.action(None, None))
        self.assertEqual(allow_rule(name="named")(lambda c, f: None).rule_id, "named")
        with self.assertRaises(TypeError):
            deny_rule(emits=("X",))

    def test_calls(self) -> None:
        self.assertEqual(calls("a", "b"), frozenset({f"{TOOL_CALL}/a", f"{TOOL_CALL}/b"}))
        self.assertEqual(calls(["a"], "b"), calls("a", "b"))
        self.assertNotIn(VERDICT, calls("a"))
        for bad in ((), (1,), ("",), ({"a": 1},), (b"a",)):
            with self.subTest(bad=bad):
                with self.assertRaises(TypeError):
                    calls(*bad)

    def test_only_accept_with_true_approves(self) -> None:
        class R:
            def __init__(self, action: str, content: Any = None) -> None:
                self.action, self.content = action, content

        cases = [
            (R("accept", {"approve": True}), True, "accept"),
            (R("accept", {"approve": "true"}), False, "accept"),
            (R("accept", {"approve": 1}), False, "accept"),
            (R("accept", {}), False, "accept"),
            (R("accept", None), False, "accept"),
            (R("decline"), False, "decline"),
            (R("cancel"), False, "cancel"),
            (R("other"), False, "invalid"),
            (None, False, "invalid"),
        ]
        for answer, approved, action in cases:
            with self.subTest(answer=getattr(answer, "__dict__", answer)):
                result = approval_from(answer, "elicitation/create")
                self.assertEqual((result.approved, result.action), (approved, action))


class ConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def test_defaults_and_relative_paths(self) -> None:
        self.ws.config.write_text(
            "[policy]\npath = 'p.py'\n[audit]\npath = 'logs/a.jsonl'\n"
            "[[upstream]]\nname = 'x'\ncommand = 'cmd'\n")
        config = load_config(self.ws.config)
        self.assertEqual(config.policy_path, self.ws.dir.resolve() / "p.py")
        self.assertEqual(config.audit_path, self.ws.dir.resolve() / "logs" / "a.jsonl")
        self.assertEqual(config.default_verdict, DENY)
        self.assertTrue(config.redact_arguments)
        self.assertTrue(config.audit_fsync)
        self.assertEqual((config.max_argument_bytes, config.max_argument_nodes),
                         (1_048_576, 10_000))
        self.assertEqual(config.entity_id, "default")
        self.assertEqual(config.state_backend, "memory")
        self.assertEqual(config.approval_timeout, 120.0)

    def test_values(self) -> None:
        self.ws.config.write_text(
            "[policy]\npath = 'p.py'\n[audit]\npath = 'a'\nfsync = 'never'\n"
            "[limits]\nmax_argument_bytes = 10\nmax_argument_nodes = 20\n"
            "[[upstream]]\nname = 'x'\ncommand = 'cmd'\n")
        config = load_config(self.ws.config)
        self.assertFalse(config.audit_fsync)
        self.assertEqual((config.max_argument_bytes, config.max_argument_nodes), (10, 20))

    def test_invalid_configurations(self) -> None:
        up = "[[upstream]]\nname = 'x'\ncommand = 'c'\n"
        base = "[audit]\npath = 'a'\n" + up
        policy = "[policy]\npath = 'p'\n"
        cases = {
            "missing policy": base,
            "missing audit": policy + up,
            "no upstream": policy + "[audit]\npath = 'a'\n",
            "unknown key": "[policy]\npath = 'p'\nfoo = 1\n" + base,
            "unknown table": policy + "[extra]\nx = 1\n" + base,
            "bad default": "[policy]\npath = 'p'\ndefault_verdict = 'maybe'\n" + base,
            "bad redact": policy + "[audit]\npath = 'a'\nredact_arguments = 'no'\n" + up,
            "bad fsync": policy + "[audit]\npath = 'a'\nfsync = 'sometimes'\n" + up,
            "zero bytes": policy + "[limits]\nmax_argument_bytes = 0\n" + base,
            "text nodes": policy + "[limits]\nmax_argument_nodes = 'many'\n" + base,
            "float nodes": policy + "[limits]\nmax_argument_nodes = 1.5\n" + base,
            "unknown limit": policy + "[limits]\nmax_depth = 3\n" + base,
            "sqlite without path": policy + "[state]\nbackend = 'sqlite'\n" + base,
            "bad backend": policy + "[state]\nbackend = 'redis'\n" + base,
            "zero timeout": policy + "[approval]\ntimeout_seconds = 0\n" + base,
            "nan timeout": policy + "[approval]\ntimeout_seconds = nan\n" + base,
            "infinite timeout": policy + "[approval]\ntimeout_seconds = inf\n" + base,
            "bad name": policy + "[audit]\npath = 'a'\n[[upstream]]\nname = 'a b'\ncommand = 'c'\n",
            "duplicate name": policy + base + up,
            "bad args": policy + "[audit]\npath = 'a'\n"
                                 "[[upstream]]\nname = 'x'\ncommand = 'c'\nargs = [1]\n",
            "empty entity": policy + "[session]\nentity_id = ''\n" + base,
            "invalid toml": "[policy\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.ws.config.write_text(text)
                with self.assertRaises(ConfigError):
                    load_config(self.ws.config)
        with self.assertRaises(ConfigError):
            load_config(self.ws.dir / "missing.toml")


if __name__ == "__main__":
    unittest.main()
