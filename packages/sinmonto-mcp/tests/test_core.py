"""Unit tests of the decision core, without MCP."""

from __future__ import annotations

import time
import unittest
from decimal import Decimal
from typing import Any
from uuid import uuid4

import _support  # noqa: F401
from _support import TEST_POLICY, Workspace
from sinmonto import (
    ConditionTrace,
    Decision,
    DecisionTrace,
    Effect,
    FrozenContext,
    InMemoryContextStore,
    RuleTrace,
    StaleContextError,
)

from sinmonto_mcp import ALLOW, DENY, REQUIRE_APPROVAL, allow, deny, require_approval
from sinmonto_mcp._audit import REDACTED, trace_as_dict
from sinmonto_mcp._clock import GuardClock
from sinmonto_mcp._config import ConfigError, load_config
from sinmonto_mcp._guard import Approval, Guard, StartupError, ToolCall
from sinmonto_mcp._proxy import approval_from
from sinmonto_mcp._verdicts import resolve


def _decision(effects: list[Effect], has_errors: bool = False,
              traces: tuple[RuleTrace, ...] = ()) -> Decision:
    sid = uuid4()
    trace = DecisionTrace(uuid4(), sid, "s", traces, 1, tuple(t.rule_id for t in traces))
    return Decision(sid, "s", tuple(effects), trace, 1, has_errors)


class VerdictResolutionTest(unittest.TestCase):
    def test_priority_deny_over_approval_over_allow(self) -> None:
        a, r, d = allow("a", "ok"), require_approval("r", "ask"), deny("d", "no")
        cases = [
            ([a], ALLOW), ([r], REQUIRE_APPROVAL), ([d], DENY), ([a, r], REQUIRE_APPROVAL),
            ([r, a], REQUIRE_APPROVAL), ([a, d], DENY), ([d, a], DENY), ([r, d], DENY),
            ([a, r, d], DENY), ([d, r, a], DENY),
        ]
        for effects, expected in cases:
            with self.subTest([e.effect_type for e in effects]):
                res = resolve(_decision(effects), DENY)
                self.assertEqual((res.verdict, res.source), (expected, "rule"))
                self.assertTrue(all(x.effect_type == expected for x in res.reasons))

    def test_all_reasons_of_the_winning_verdict_are_kept(self) -> None:
        res = resolve(_decision([deny("d1", "one"), allow("a"), deny("d2", "two")]), DENY)
        self.assertEqual([(x.rule_id, x.reason) for x in res.reasons],
                         [("d1", "one"), ("d2", "two")])

    def test_no_verdict_effect_uses_the_default(self) -> None:
        other = Effect("NOTIFY", {"x": 1}, "n")
        for default in (DENY, ALLOW, REQUIRE_APPROVAL):
            res = resolve(_decision([other]), default)
            self.assertEqual((res.verdict, res.source), (default, "default"))
            self.assertEqual(res.other_effects, (other,))

    def test_errors_deny_even_with_allow(self) -> None:
        err = RuleTrace("bad", False, ConditionTrace("error", "RuntimeError: x", False),
                        Decimal(0))
        res = resolve(_decision([allow("a")], has_errors=True, traces=(err,)), ALLOW)
        self.assertEqual((res.verdict, res.source), (DENY, "error"))
        self.assertIn("bad: RuntimeError: x", res.error)

    def test_condition_description_comes_from_the_trace(self) -> None:
        trace = RuleTrace("d", True, ConditionTrace("field", "tool eq 'x'", True, "x"),
                          Decimal(0))
        res = resolve(_decision([deny("d", "no")], traces=(trace,)), DENY)
        self.assertEqual(res.reasons[0].condition, "tool eq 'x'")

    def test_helpers_validate_their_arguments(self) -> None:
        self.assertEqual(deny("r", "why"), Effect(DENY, {"reason": "why"}, "r"))
        for bad in (("", "x"), (None, "x"), ("r", 3)):
            with self.assertRaises(TypeError):
                deny(*bad)  # type: ignore[arg-type]


class ApprovalAnswerTest(unittest.TestCase):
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
        self.assertEqual(config.entity_id, "default")
        self.assertEqual(config.state_backend, "memory")
        self.assertEqual(config.approval_timeout, 120.0)

    def test_invalid_configurations(self) -> None:
        base = "[audit]\npath = 'a'\n[[upstream]]\nname = 'x'\ncommand = 'c'\n"
        cases = {
            "missing policy": base,
            "missing audit": "[policy]\npath = 'p'\n[[upstream]]\nname = 'x'\ncommand = 'c'\n",
            "no upstream": "[policy]\npath = 'p'\n[audit]\npath = 'a'\n",
            "unknown key": "[policy]\npath = 'p'\nfoo = 1\n" + base,
            "bad default": "[policy]\npath = 'p'\ndefault_verdict = 'maybe'\n" + base,
            "bad redact": "[policy]\npath = 'p'\n[audit]\npath = 'a'\nredact_arguments = 'no'\n"
                          "[[upstream]]\nname = 'x'\ncommand = 'c'\n",
            "sqlite without path": "[policy]\npath = 'p'\n[state]\nbackend = 'sqlite'\n" + base,
            "bad backend": "[policy]\npath = 'p'\n[state]\nbackend = 'redis'\n" + base,
            "bad timeout": "[policy]\npath = 'p'\n[approval]\ntimeout_seconds = 0\n" + base,
            "bad name": "[policy]\npath = 'p'\n[audit]\npath = 'a'\n"
                        "[[upstream]]\nname = 'a b'\ncommand = 'c'\n",
            "duplicate name": "[policy]\npath = 'p'\n" + base + "[[upstream]]\nname = 'x'\ncommand = 'c'\n",
            "bad args": "[policy]\npath = 'p'\n[audit]\npath = 'a'\n"
                        "[[upstream]]\nname = 'x'\ncommand = 'c'\nargs = [1]\n",
            "invalid toml": "[policy\n",
        }
        for label, text in cases.items():
            with self.subTest(label):
                self.ws.config.write_text(text)
                with self.assertRaises(ConfigError):
                    load_config(self.ws.config)
        with self.assertRaises(ConfigError):
            load_config(self.ws.dir / "missing.toml")


class _StaleStore(InMemoryContextStore):
    def __init__(self) -> None:
        super().__init__()
        self.saves = 0

    def save(self, frozen: FrozenContext) -> None:
        self.saves += 1
        raise StaleContextError(frozen.entity_id, frozen.version, frozen.version)


class GuardCoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = Workspace()
        self.addCleanup(self.ws.cleanup)

    def guard(self, policy_source: str | None = None, **kwargs: Any) -> Guard:
        policy = self.ws.write_policy(policy_source) if policy_source else TEST_POLICY
        return Guard(load_config(self.ws.write_config(policy=policy)), **kwargs)

    def test_stale_context_denies_without_retry(self) -> None:
        store = _StaleStore()
        guard = self.guard(context_store=store)
        evaluation = guard.evaluate(ToolCall("read_file", "fake", "read_file", {}))
        self.assertEqual((evaluation.resolution.verdict, evaluation.resolution.source),
                         (DENY, "error"))
        self.assertIn("StaleContextError", evaluation.resolution.error)
        self.assertEqual(store.saves, 1)  # no automatic retry

    def test_unbuildable_fact_denies(self) -> None:
        deep: Any = "x"
        for _ in range(120):
            deep = [deep]
        guard = self.guard()
        evaluation = guard.evaluate(ToolCall("read_file", "fake", "read_file", {"a": deep}))
        self.assertEqual(evaluation.resolution.verdict, DENY)
        self.assertIn("cannot build the fact", evaluation.resolution.error)
        outcome = guard.finish(evaluation)
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "error"))

    def test_failing_verdict_event_turns_allow_into_deny(self) -> None:
        guard = self.guard("""
            from sinmonto import Field, rule
            from sinmonto_mcp import allow
            def register(engine, settings):
                @rule(name="ok", condition=Field("tool") == "t", engine=engine)
                def ok(ctx, fact):
                    return allow("ok")
                @rule(name="broken_state", condition=Field("verdict") == "ALLOW", engine=engine)
                def broken(ctx, fact):
                    raise RuntimeError("state bug")
        """)
        evaluation = guard.evaluate(ToolCall("t", "u", "t", {}))
        self.assertEqual(evaluation.resolution.verdict, ALLOW)
        outcome = guard.finish(evaluation)
        self.assertEqual((outcome.verdict, outcome.source), (DENY, "error"))
        self.assertIn("verdict event has rule errors", outcome.message)

    def test_payload_and_flattened_arguments(self) -> None:
        guard = self.guard("""
            from sinmonto import Field, rule
            from sinmonto_mcp import deny
            def register(engine, settings):
                @rule(name="no_etc", condition=Field("arg.path") == "/etc/passwd", engine=engine)
                def no_etc(ctx, fact):
                    p = fact.payload
                    assert p["tool"] == "w" and p["upstream"] == "u"
                    assert p["upstream_tool"] == "write" and p["client"] == "cli"
                    assert p["session"] == "default" and p["arguments"]["path"] == "/etc/passwd"
                    return deny("no_etc", "protected file")
        """)
        evaluation = guard.evaluate(ToolCall("w", "u", "write", {"path": "/etc/passwd"}, "cli"))
        self.assertEqual(evaluation.resolution.verdict, DENY)
        self.assertEqual(evaluation.resolution.reasons[0].condition,
                         "arg.path eq '/etc/passwd'")

    def test_approval_outcomes(self) -> None:
        guard = self.guard()
        call = ToolCall("run_command", "fake", "run_command", {"command": "ls"})
        yes = Approval("elicitation/create", True, "accept", True, "approved by the user")
        no = Approval("elicitation/create", True, "decline", False, "the user declined")
        self.assertEqual(guard.finish(guard.evaluate(call), yes).verdict, ALLOW)
        self.assertEqual(guard.finish(guard.evaluate(call), no).verdict, DENY)
        self.assertEqual(guard.finish(guard.evaluate(call), None).verdict, DENY)

    def test_default_verdict_require_approval(self) -> None:
        policy = self.ws.write_policy("def register(engine, settings):\n    pass\n")
        guard = Guard(load_config(self.ws.write_config(policy=policy,
                                                       default_verdict="require_approval")))
        call = ToolCall("anything", "u", "anything", {})
        evaluation = guard.evaluate(call)
        self.assertEqual((evaluation.resolution.verdict, evaluation.resolution.source),
                         (REQUIRE_APPROVAL, "default"))
        yes = Approval("elicitation/create", True, "accept", True, "approved by the user")
        self.assertEqual(guard.finish(evaluation, yes).verdict, ALLOW)
        outcome = guard.finish(guard.evaluate(call), None)
        self.assertEqual(outcome.verdict, DENY)
        self.assertIn("a human approval is required", outcome.message)

    def test_policy_errors_at_startup(self) -> None:
        for source in ("x = 1\n", "raise ImportError('nope')\n",
                       "def register(engine, settings):\n    engine.compile()\n"):
            with self.subTest(source=source):
                with self.assertRaises(StartupError):
                    self.guard(source)

    def test_settings_are_a_private_copy(self) -> None:
        guard = self.guard("""
            def register(engine, settings):
                settings["workdir"] = "changed"
        """)
        self.assertEqual(guard.config.policy_settings["workdir"], "/work")

    def test_clock_floor_avoids_clock_error_after_restart(self) -> None:
        store = InMemoryContextStore()
        future = Decimal(int(time.time()) + 100_000)
        store.save(FrozenContext("default", 7, {"allowed": 1}, (), future))
        guard = self.guard(context_store=store)
        evaluation = guard.evaluate(ToolCall("read_file", "fake", "read_file", {}))
        self.assertEqual((evaluation.resolution.verdict, evaluation.resolution.error),
                         (ALLOW, None))
        self.assertEqual(guard.finish(evaluation).verdict, ALLOW)
        self.assertEqual(store.get_latest("default").values["allowed"], 2)

    def test_policy_prints_do_not_reach_stdout(self) -> None:
        import contextlib
        import io

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.guard("print('hello at import')\n"
                       "def register(engine, settings):\n    print('hello in register')\n")
        self.assertEqual(out.getvalue(), "")


class ClockAndAuditTest(unittest.TestCase):
    def test_clock_never_goes_back(self) -> None:
        floor = Decimal(int(time.time()) + 1000)
        clock = GuardClock(floor)
        self.assertEqual(clock.now(), floor)
        values = [GuardClock().now() for _ in range(3)]
        self.assertEqual(values, sorted(values))
        self.assertTrue(all(isinstance(v, Decimal) and v.is_finite() for v in values))

    def test_trace_redaction_only_touches_argument_fields(self) -> None:
        tree = ConditionTrace("and", "(...)", True, None, (
            ConditionTrace("field", "arg.path eq '/x'", True, "/secret"),
            ConditionTrace("field", "arguments ne None", True, {"k": "secret"}),
            ConditionTrace("field", "tool eq 'w'", True, "w"),
        ))
        trace = DecisionTrace(uuid4(), uuid4(), "s",
                              (RuleTrace("r", True, tree, Decimal(0)),), 1, ("r",))
        data = trace_as_dict(trace, redact=True)
        children = data["rule_traces"][0]["condition_tree"]["children"]
        self.assertEqual([c["actual_value"] for c in children], [REDACTED, REDACTED, "w"])
        plain = trace_as_dict(trace, redact=False)["rule_traces"][0]["condition_tree"]
        self.assertEqual(plain["children"][0]["actual_value"], "/secret")


if __name__ == "__main__":
    unittest.main()
