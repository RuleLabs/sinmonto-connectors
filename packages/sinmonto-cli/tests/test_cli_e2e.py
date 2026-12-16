"""End-to-end tests: each test runs the real ``sinmonto`` command in a
subprocess (the installed script when there is one, else
``python -m sinmonto_cli``)."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import textwrap
import time
import unittest
from decimal import Decimal
from pathlib import Path

from _support import EXAMPLES, command_env, run, sinmonto_command
from sinmonto import codec

IOT = str(EXAMPLES / "policies" / "iot_overheat.py")
READING = str(EXAMPLES / "events" / "reading.json")
FIXED_EVENT = json.dumps({
    "entity_id": "sensor-12",
    "fact": {"type": "reading", "payload": {"celsius": 91, "zone": "boiler"},
             "id": "00000000-0000-0000-0000-000000000001"},
    "signal": {"id": "00000000-0000-0000-0000-000000000002"},
})


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="sinmonto-cli-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def policy(self, source: str) -> str:
        path = self.dir / "policy.py"
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return str(path)

    def file(self, name: str, text: str) -> str:
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return str(path)


class CheckTest(_Case):
    def test_check_describes_the_policy_in_text(self) -> None:
        done = run("check", IOT)
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        fingerprint = [x for x in lines if x.startswith("fingerprint: ")]
        self.assertEqual(len(fingerprint), 1)
        self.assertEqual([x for x in lines if not x.startswith("fingerprint: ")], [
            f"policy: {IOT}",
            "fact schemas:",
            "  reading: celsius (number, required), zone (text, optional); "
            "other fields refused",
            "engine: rule_error_policy continue, max_derived_depth 3",
            "rules, in registration order:",
            "  overheat (priority 10)",
            "    on: reading",
            "    condition: celsius gt 80",
            "    can be: true or false",
            "    emits: ALERT, MAINTENANCE; writes: alerts; derives: no",
            "  normal_reading (priority 0)",
            "    on: reading",
            "    condition: celsius le 80",
            "    can be: true or false",
            "    emits: (nothing); writes: last_normal; derives: no",
            "evaluation order: highest priority first, then registration order",
            "2 rule(s), none can be unknown; the engine compiled",
        ])

    def test_check_json(self) -> None:
        done = run("check", IOT, "--format", "json")
        self.assertEqual(done.returncode, 0, done.stderr)
        record = json.loads(done.stdout)
        self.assertEqual(len(record.pop("fingerprint")), 64)
        self.assertEqual(record, {
            "schema": "sinmonto-cli.check.v2", "policy": IOT,
            "config": {"rule_error_policy": "continue", "max_derived_depth": 3},
            "schemas": [{"fact_type": "reading", "required": {"celsius": ["number"]},
                         "optional": {"zone": ["text"]}, "extra": "forbid"}],
            "rules": [
                {"rule_id": "overheat", "priority": 10, "on": ["reading"], "on_signal": None,
                 "emits": ["ALERT", "MAINTENANCE"], "writes": ["alerts"], "derives": False,
                 "condition": "celsius gt 80", "truths": ["true", "false"]},
                {"rule_id": "normal_reading", "priority": 0, "on": ["reading"],
                 "on_signal": None, "emits": [], "writes": ["last_normal"], "derives": False,
                 "condition": "celsius le 80", "truths": ["true", "false"]},
            ],
        })

    def test_check_lists_the_rules_that_can_be_unknown(self) -> None:
        done = run("check", self.policy("""
            from sinmonto import Field, rule
            def register(engine, settings):
                @rule(name="big", condition=Field("amount") > 1000, engine=engine)
                def big(ctx, fact):
                    return None
        """))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("    can be: true, false or unknown", done.stdout)
        self.assertIn("1 rule(s), 1 can be unknown (big); the engine compiled", done.stdout)

    def test_check_refuses_a_condition_that_its_schema_makes_impossible(self) -> None:
        settings = self.file("settings.json", '{"threshold": "hot"}')
        done = run("check", IOT, "--settings", settings)
        self.assertEqual(done.returncode, 4)
        self.assertIn("InvalidConditionError", done.stderr)

    def test_rules_from_the_decorator_and_from_add_rule_are_listed(self) -> None:
        policy = self.policy("""
            from sinmonto import Rule, rule
            def register(engine, settings):
                @rule(name="by_decorator", priority=3, engine=engine)
                def a(ctx, fact):
                    return None
                engine.add_rule(Rule(rule_id="by_add_rule", priority=7, condition=None,
                                     action=lambda ctx, fact: None))
        """)
        done = run("check", policy, "--format", "json")
        self.assertEqual([(r["rule_id"], r["priority"]) for r in json.loads(done.stdout)["rules"]],
                         [("by_decorator", 3), ("by_add_rule", 7)])

    def test_invalid_policies_exit_4(self) -> None:
        cases = {
            "missing file": str(self.dir / "nope.py"),
            "syntax error": self.policy("def register(:\n"),
        }
        for label, policy in cases.items():
            with self.subTest(label):
                done = run("check", policy)
                self.assertEqual(done.returncode, 4)
                self.assertIn("sinmonto: invalid policy:", done.stderr)
                self.assertEqual(done.stdout, "")
        for source, expected in [
            ("x = 1\n", "must define register(engine, settings)"),
            ("def register(engine, settings):\n    raise ValueError('bad setting')\n",
             "ValueError: bad setting"),
            ("from sinmonto import rule\n"
             "def register(engine, settings):\n"
             "    @rule(name='dup', engine=engine)\n    def a(c, f): return None\n"
             "    @rule(name='dup', engine=engine)\n    def b(c, f): return None\n",
             "DuplicateRuleError"),
        ]:
            with self.subTest(source=source):
                done = run("check", self.policy(source))
                self.assertEqual(done.returncode, 4)
                self.assertIn(expected, done.stderr)

    def test_settings(self) -> None:
        settings = self.file("settings.json", '{"threshold": 95}')
        done = run("eval", IOT, READING, "--settings", settings)
        self.assertEqual(json.loads(done.stdout)["effects"], [])  # 91 <= 95
        for text in ("[1, 2]", "not json", '{"threshold": NaN}', '{"a": 1, "a": 2}'):
            with self.subTest(text=text):
                done = run("check", IOT, "--settings", self.file("bad.json", text))
                self.assertEqual(done.returncode, 4)
                self.assertIn("settings", done.stderr)


class EvalJsonTest(_Case):
    def test_decision_json(self) -> None:
        done = run("eval", IOT, "--now", "100", input=FIXED_EVENT)
        self.assertEqual(done.returncode, 0, done.stderr)
        d = json.loads(done.stdout)
        self.assertEqual(d["schema"], "sinmonto-cli.decision.v2")
        self.assertEqual((d["entity_id"], d["signal_id"]),
                         ("sensor-12", "00000000-0000-0000-0000-000000000002"))
        self.assertEqual(d["effects"], [{
            "effect_type": "ALERT", "rule_id": "overheat",
            "payload": {"t": "dict", "v": [["celsius", 91], ["alerts", 1]]}}])
        self.assertEqual((d["has_errors"], d["has_unknowns"], d["unknown_rules"],
                          d["context_version"]), (False, False, [], 1))
        self.assertEqual(d["contexts"], {"sensor-12": {
            "version": 1, "timestamp": "100",
            "causality": ["00000000-0000-0000-0000-000000000001"],
            "values": {"t": "dict", "v": [["alerts", 1]]}}})
        trace = d["trace"]
        self.assertEqual(trace["evaluation_order"], ["overheat", "normal_reading"])
        self.assertEqual(trace["hops"], [{
            "signal_id": "00000000-0000-0000-0000-000000000002", "entity_id": "sensor-12",
            "depth": 0, "parent_signal_id": None, "status": "evaluated",
            "context_version": 1}])
        first = trace["rules"][0]
        self.assertEqual({k: first[k] for k in ("rule_id", "priority", "outcome", "hop",
                                                "entity_id", "error")},
                         {"rule_id": "overheat", "priority": 10, "outcome": "matched",
                          "hop": 0, "entity_id": "sensor-12", "error": None})
        self.assertEqual(first["condition"], {
            "kind": "field", "description": "celsius gt 80", "truth": "true",
            "actual_value": 91, "detail": None, "children": []})
        # trace_id is deterministic in sinmonto 0.2
        again = json.loads(run("eval", IOT, "--now", "100", input=FIXED_EVENT).stdout)
        self.assertEqual(trace["trace_id"], again["trace"]["trace_id"])

    def test_values_are_exact_and_decodable(self) -> None:
        policy = self.policy("""
            from decimal import Decimal
            from sinmonto import Effect, rule
            def register(engine, settings):
                @rule(name="echo", engine=engine)
                def echo(ctx, fact):
                    return [Effect("SEEN", dict(fact.payload), "echo"),
                            {"seen": {"tags": {"b", "a"}, "n": (1, Decimal("0.10"))}}]
        """)
        value = {"t": "dict", "v": [["amount", {"t": "decimal", "v": "1000.10"}],
                                    ["due", {"t": "date", "v": "2026-12-31"}],
                                    ["nan", {"t": "float", "v": "nan"}],
                                    [7, {"t": "frozenset", "v": [1, 2]}]]}
        event = json.dumps({"entity_id": "e", "fact": {"type": "t", "payload": value}})
        for pretty in (True, False):
            done = run("eval", policy, "--payloads", "format1",
                       *(() if pretty else ("--batch",)), input=event + "\n")
            self.assertEqual(done.returncode, 0, done.stderr)
            d = json.loads(done.stdout)
            payload = d["effects"][0]["payload"]
            self.assertEqual(payload, value)
            decoded = codec.decode(json.dumps(payload, separators=(",", ":")))
            self.assertEqual(decoded["amount"], Decimal("1000.10"))
            self.assertEqual(str(decoded["amount"]), "1000.10")
            values = codec.decode(json.dumps(d["contexts"]["e"]["values"],
                                             separators=(",", ":")))
            self.assertEqual(values, {"seen": {"tags": {"a", "b"}, "n": (1, Decimal("0.10"))}})
        self.assertIn('"payload": {"t":"dict","v":[["amount",', run(
            "eval", policy, "--payloads", "format1", input=event).stdout)

    def test_input_from_a_file_and_from_stdin(self) -> None:
        from_file = run("eval", IOT, READING, "--now", "5").stdout
        from_stdin = run("eval", IOT, "-", "--now", "5", input=Path(READING).read_text()).stdout
        self.assertEqual(from_file, from_stdin)

    def test_decimal_option(self) -> None:
        policy = str(EXAMPLES / "policies" / "payment_review.py")
        event = ('{"entity_id": "o", "fact": {"type": "payment", '
                 '"payload": {"amount": 1000.10, "country": "BJ"}}}')

        def amount_seen(decision: dict) -> object:
            (rule,) = [r for r in decision["trace"]["rules"] if r["rule_id"] == "amount_limits"]
            return rule["condition"]["actual_value"]

        as_decimal = json.loads(run("eval", policy, "--decimal", input=event).stdout)
        self.assertEqual(as_decimal["effects"][0]["effect_type"], "REVIEW")
        self.assertEqual(amount_seen(as_decimal), {"t": "decimal", "v": "1000.10"})
        as_float = json.loads(run("eval", policy, input=event).stdout)
        self.assertEqual(amount_seen(as_float), 1000.1)

    def test_printing_rules_do_not_corrupt_the_output(self) -> None:
        policy = self.policy("""
            from sinmonto import rule
            print("loading")
            def register(engine, settings):
                print("registering")
                @rule(name="noisy", engine=engine)
                def noisy(ctx, fact):
                    print("evaluating")
                    return None
        """)
        done = run("eval", policy, input=FIXED_EVENT)
        self.assertEqual(done.returncode, 0, done.stderr)
        json.loads(done.stdout)
        self.assertEqual(done.stderr.split(), ["loading", "registering", "evaluating"])

    def test_contexts_of_a_cascade(self) -> None:
        policy = self.policy("""
            from sinmonto import Fact, Signal, rule, Field
            import uuid
            from decimal import Decimal
            def register(engine, settings):
                @rule(name="forward", on="order", engine=engine)
                def forward(ctx, fact):
                    f = Fact(uuid.UUID(int=10), "customer-1", "seen", {}, Decimal(1))
                    return [Signal(uuid.UUID(int=11), f, "seen", Decimal(1)), {"n": 1}]
                @rule(name="count", on="seen", engine=engine)
                def count(ctx, fact):
                    return {"orders": ctx.get("orders", 0) + 1}
        """)
        event = '{"entity_id": "order-9", "fact": {"type": "order", "payload": {}}}'
        d = json.loads(run("eval", policy, "--now", "3", input=event).stdout)
        self.assertEqual(list(d["contexts"]), ["order-9", "customer-1"])
        self.assertEqual(d["contexts"]["customer-1"]["values"],
                         {"t": "dict", "v": [["orders", 1]]})
        self.assertEqual([(h["entity_id"], h["depth"], h["parent_signal_id"])
                          for h in d["trace"]["hops"]],
                         [("order-9", 0, None),
                          ("customer-1", 1, d["signal_id"])])
        text = run("eval", policy, "--now", "3", "--format", "text", input=event).stdout
        self.assertIn("  [match]    count (priority 0, hop 1, entity customer-1)", text)
        self.assertIn("signals, in processing order:", text)
        self.assertIn("  customer-1 v1: {'orders': 1}", text)


class TextFormatTest(_Case):
    def test_text_tree(self) -> None:
        policy = self.policy("""
            from sinmonto import Effect, Field, rule
            def register(engine, settings):
                @rule(name="overheat", priority=10, engine=engine,
                      condition=(Field("celsius") > 80) & (Field("zone") == "boiler"))
                def overheat(ctx, fact):
                    return Effect("ALERT", {"tags": {"b", "a"}}, "overheat")
                @rule(name="cooldown", condition=Field("celsius") < 20, engine=engine)
                def cooldown(ctx, fact):
                    return None
                @rule(name="vip", condition=Field("vip") == True, engine=engine)
                def vip(ctx, fact):
                    return None
                @rule(name="note", condition=~Field("note").exists(), engine=engine)
                def note(ctx, fact):
                    return None
        """)
        done = run("eval", policy, "--format", "text", "--now", "100", input=FIXED_EVENT)
        self.assertEqual(done.returncode, 7, done.stderr)
        self.assertEqual(done.stdout, textwrap.dedent("""\
            decision for sensor-12 (signal 00000000-0000-0000-0000-000000000002), context v1, errors: no, unknowns: yes
            effects:
              ALERT from overheat: {'tags': {'a', 'b'}}
            contexts written:
              sensor-12 v1: {}
            rules, in evaluation order:
              [match]    overheat (priority 10, hop 0)
                           AND -> true
                             celsius gt 80 -> true (actual: 91)
                             zone eq 'boiler' -> true (actual: 'boiler')
              [no match] cooldown (priority 0, hop 0)
                           celsius lt 20 -> false (actual: 91)
              [unknown]  vip (priority 0, hop 0)
                           vip eq True -> unknown [field 'vip' is missing]
              [match]    note (priority 0, hop 0)
                           NOT -> true
                             note exists -> false
            """))

    def test_rule_error_is_marked(self) -> None:
        policy = self.policy("""
            from sinmonto import rule
            def register(engine, settings):
                @rule(name="broken", engine=engine)
                def broken(ctx, fact):
                    raise RuntimeError("bug")
        """)
        done = run("eval", policy, "--format", "text", input=FIXED_EVENT)
        self.assertEqual(done.returncode, 5)
        self.assertIn("errors: yes", done.stdout)
        self.assertIn("  [error]    broken (priority 0, hop 0)\n"
                      "               RuntimeError: bug\n", done.stdout)

    def test_names_from_events_cannot_forge_lines(self) -> None:
        event = json.dumps({"entity_id": "a\n[match]    fake (priority 99, hop 0)"})
        done = run("eval", IOT, "--format", "text", input=event)
        self.assertNotIn("\n[match]    fake", done.stdout)
        self.assertIn("decision for a\\n[match]    fake", done.stdout)


class BatchTest(_Case):
    def test_one_decision_per_line_with_shared_state(self) -> None:
        lines = "\n".join(json.dumps({"entity_id": "s", "fact": {"type": "reading",
                                      "payload": {"celsius": c}}}) for c in (90, 91, 50, 92))
        done = run("eval", IOT, "--batch", input=lines + "\n\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        decisions = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([d["context_version"] for d in decisions], [1, 2, 3, 4])
        self.assertEqual([codec.decode(json.dumps(d["contexts"]["s"]["values"],
                                                  separators=(",", ":"))).get("alerts")
                          for d in decisions], [1, 2, 2, 3])
        self.assertEqual([[e["effect_type"] for e in d["effects"]] for d in decisions],
                         [["ALERT"], ["ALERT"], [], ["ALERT", "MAINTENANCE"]])

    def test_invalid_line_gives_an_error_line_and_the_batch_continues(self) -> None:
        good = '{"entity_id": "s", "fact": {"type": "reading", "payload": {"celsius": 1}}}'
        done = run("eval", IOT, "--batch", input=f"{good}\n{{oops\n{good}\n")
        self.assertEqual(done.returncode, 3)
        out = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(out[1]["schema"], "sinmonto-cli.error.v2")
        self.assertEqual((out[1]["line"], out[1]["error"]["code"]), (2, "invalid_input"))
        self.assertEqual([o["schema"] for o in (out[0], out[2])],
                         ["sinmonto-cli.decision.v2"] * 2)

    def test_batch_text(self) -> None:
        done = run("eval", IOT, "--batch", "--format", "text",
                   input='{"entity_id": "s"}\n[1]\n')
        self.assertEqual(done.returncode, 3)
        self.assertIn("decision for s", done.stdout)
        self.assertIn("line 2: invalid input: event: expected a JSON object", done.stdout)

    def test_event_size_limit(self) -> None:
        big = json.dumps({"entity_id": "s", "fact": {"type": "reading",
                                                     "payload": {"zone": "x" * 200,
                                                                 "celsius": 1}}})
        small = '{"entity_id": "s"}'
        done = run("eval", IOT, "--batch", "--max-event-bytes", "100",
                   input=f"{big}\n{small}\r\n{big}")
        self.assertEqual(done.returncode, 3, done.stderr)
        out = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([o.get("error", {}).get("code") for o in out],
                         ["invalid_input", None, "invalid_input"])
        self.assertIn("longer than 100 bytes", out[0]["error"]["message"])
        done = run("eval", IOT, "--max-event-bytes", "100", input=big)
        self.assertEqual(done.returncode, 3)
        self.assertIn("larger than 100 bytes", done.stderr)
        exact = small.ljust(100)
        self.assertEqual(run("eval", IOT, "--max-event-bytes", "100", "--batch",
                             input=exact + "\n").returncode, 0)

    def test_utf8_input(self) -> None:
        event = '{"entity_id": "capteur-é"}'.encode()
        for data in (b"\xef\xbb\xbf" + event, event):
            done = subprocess.run([*sinmonto_command(), "eval", IOT], input=data,
                                  capture_output=True, env=command_env(), timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)["entity_id"], "capteur-é")
        done = subprocess.run([*sinmonto_command(), "eval", IOT, "--batch"],
                              input=b'{"entity_id": "\xff"}\n{"entity_id": "b"}\n',
                              capture_output=True, env=command_env(), timeout=120)
        self.assertEqual(done.returncode, 3)
        first = json.loads(done.stdout.splitlines()[0])
        self.assertIn("not valid UTF-8", first["error"]["message"])


class ExitCodeTest(_Case):
    def test_success_and_fail_on(self) -> None:
        self.assertEqual(run("eval", IOT, READING).returncode, 0)
        self.assertEqual(run("eval", IOT, READING, "--fail-on", "ALERT").returncode, 1)
        self.assertEqual(run("eval", IOT, READING, "--fail-on", "DENY",
                             "--fail-on", "MAINTENANCE").returncode, 0)

    def test_usage_errors(self) -> None:
        for args in (["eval"], ["eval", IOT, "--now", "soon"], ["eval", IOT, "--now", "NaN"],
                     ["eval", IOT, "--namespace", "t"], ["frobnicate"],
                     ["eval", IOT, "--fail-on", ""], ["eval", IOT, "--max-event-bytes", "0"],
                     ["eval", IOT, "--payloads", "xml"],
                     ["eval", IOT, "--payloads", "format1", "--decimal"],
                     ["eval", IOT, "--omit-trace-id"]):
            with self.subTest(args=args):
                done = run(*args, input="{}")
                self.assertEqual(done.returncode, 2, done.stderr)

    def test_invalid_input(self) -> None:
        cases = {
            "": "invalid JSON",
            "{": "invalid JSON",
            '{"entity_id": "a"} {"entity_id": "b"}': "use --batch",
            "{}": "missing field entity_id",
            '{"entity_id": ""}': "non-empty string",
            '{"entity_id": "a", "extra": 1}': 'unknown field(s) "extra"',
            '{"entity_id": "a", "fact": {"type": "t", "payload": []}}': "expected a JSON object",
            '{"entity_id": "a", "fact": {"type": "t", "payload": {}, "id": "x"}}': "not a valid UUID",
            '{"entity_id": "a", "fact": {"type": "t", "payload": {}, "timestamp": true}}':
                "expected a number",
            '{"entity_id": "a", "fact": {"type": "t", "payload": {"x": NaN}}}': "NaN is not allowed",
            '{"entity_id": "a", "entity_id": "b"}': 'duplicate key "entity_id"',
            '{"entity_id": "a", "fact": {"type": "t", "payload": {"x": 1e400}}}':
                "too large for a float",
        }
        for text, message in cases.items():
            with self.subTest(text=text):
                done = run("eval", IOT, input=text)
                self.assertEqual(done.returncode, 3, done.stderr)
                self.assertIn(message, done.stderr)
                self.assertEqual(done.stdout, "")
        done = run("eval", IOT, str(self.dir / "missing.json"))
        self.assertEqual(done.returncode, 3)
        self.assertIn("cannot read", done.stderr)

    def test_schema_violation_is_invalid_input(self) -> None:
        event = '{"entity_id": "s", "fact": {"type": "reading", "payload": {"celsius": "hot"}}}'
        done = run("eval", IOT, input=event)
        self.assertEqual(done.returncode, 3)
        self.assertIn("sinmonto: schema violation: field 'celsius' of fact type 'reading'",
                      done.stderr)
        done = run("eval", IOT, "--batch", input=event + "\n")
        self.assertEqual(json.loads(done.stdout)["error"]["code"], "schema_violation")

    def test_payload_too_deep_is_invalid_input(self) -> None:
        payload: object = 1
        for _ in range(120):
            payload = [payload]
        event = json.dumps({"entity_id": "a", "fact": {"type": "t", "payload": {"x": payload}}})
        done = run("eval", IOT, input=event)
        self.assertEqual(done.returncode, 3)
        self.assertIn("too deep", done.stderr)

    def test_unknowns_exit_7(self) -> None:
        policy = self.policy("""
            from sinmonto import Field, rule
            def register(engine, settings):
                @rule(name="big", condition=Field("amount") > 1000, engine=engine)
                def big(ctx, fact):
                    return None
        """)
        done = run("eval", policy, input='{"entity_id": "o"}')
        self.assertEqual(done.returncode, 7)
        d = json.loads(done.stdout)
        self.assertEqual((d["has_unknowns"], d["unknown_rules"]), (True, ["big"]))
        self.assertEqual(d["trace"]["rules"][0]["condition"]["detail"],
                         "field 'amount' is missing")
        self.assertEqual(run("eval", policy, input='{"entity_id": "o", "fact": {"type": "p", '
                                                    '"payload": {"amount": 5}}}').returncode, 0)

    def test_rule_errors_exit_5(self) -> None:
        source = """
            from sinmonto import EngineConfig, rule
            {config}
            def register(engine, settings):
                @rule(name="broken", engine=engine)
                def broken(ctx, fact):
                    raise RuntimeError("bug")
        """
        done = run("eval", self.policy(source.format(config="")), input=FIXED_EVENT)
        self.assertEqual(done.returncode, 5)
        self.assertTrue(json.loads(done.stdout)["has_errors"])
        loud = self.policy(source.format(
            config='ENGINE_CONFIG = EngineConfig(rule_error_policy="fail_loud")'))
        done = run("eval", loud, input=FIXED_EVENT)
        self.assertEqual(done.returncode, 5)
        self.assertIn("sinmonto: rule error: RuleEvaluationError", done.stderr)
        self.assertEqual(done.stdout, "")

    def test_runtime_errors_exit_6(self) -> None:
        state = str(self.dir / "state.db")
        self.assertEqual(run("eval", IOT, READING, "--state", state, "--now", "10").returncode, 0)
        done = run("eval", IOT, READING, "--state", state, "--now", "5")
        self.assertEqual(done.returncode, 6)
        self.assertIn("ClockError", done.stderr)
        not_a_db = self.file("broken.db", "this is not a database" * 50)
        done = run("eval", IOT, READING, "--state", not_a_db)
        self.assertEqual(done.returncode, 6)
        self.assertIn("BackendError", done.stderr)

    def test_most_severe_outcome_wins_in_a_batch(self) -> None:
        policy = self.policy("""
            from sinmonto import Effect, Field, rule
            def register(engine, settings):
                @rule(name="deny", condition=Field("kind") == "deny", engine=engine)
                def deny(ctx, fact):
                    return Effect("DENY", {}, "deny")
                @rule(name="broken", condition=Field("kind") == "broken", engine=engine)
                def broken(ctx, fact):
                    raise RuntimeError("bug")
        """)

        def line(kind: str | None, ts: str = "10") -> str:
            payload = {} if kind is None else {"kind": kind}
            return json.dumps({"entity_id": "e", "fact": {"type": "t", "payload": payload,
                                                          "timestamp": ts}})
        state = str(self.dir / "state.db")
        cases = [
            ([line("ok")], 0),
            ([line("deny")], 1),
            ([line("deny"), line(None)], 7),
            ([line(None), line("broken")], 5),
            ([line("broken"), "{bad", line("deny")], 3),
        ]
        for lines, expected in cases:
            with self.subTest(expected=expected):
                done = run("eval", policy, "--batch", "--fail-on", "DENY",
                           input="\n".join(lines) + "\n")
                self.assertEqual(done.returncode, expected, done.stdout + done.stderr)
        # a runtime error (clock going back with a saved state) outranks the rest
        run("eval", policy, "--batch", "--state", state, "--now", "20", input=line("ok") + "\n")
        done = run("eval", policy, "--batch", "--state", state, "--now", "10",
                   "--fail-on", "DENY", input="\n".join([line("deny"), "{bad"]) + "\n")
        self.assertEqual(done.returncode, 6)
        codes = [json.loads(x).get("error", {}).get("code") for x in done.stdout.splitlines()]
        self.assertEqual(codes, ["runtime_error", "invalid_input"])


class ReproducibilityAndStateTest(_Case):
    def test_now_gives_byte_identical_output(self) -> None:
        events = Path(EXAMPLES / "events" / "logins.jsonl").read_text()
        policy = str(EXAMPLES / "policies" / "login_attempts.py")
        args = ("eval", policy, "--batch", "--now", "1767225600")
        a = run(*args, input=events)
        b = run(*args, input=events)
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(a.stdout, b.stdout)
        first = json.loads(a.stdout.splitlines()[0])
        self.assertEqual(first["contexts"]["account-7"]["timestamp"], "1767225600")
        self.assertEqual(len({json.loads(x)["trace"]["trace_id"] for x in a.stdout.splitlines()}),
                         4)

    def test_without_now_identifiers_are_random(self) -> None:
        a = json.loads(run("eval", IOT, READING).stdout)
        b = json.loads(run("eval", IOT, READING).stdout)
        self.assertNotEqual(a["signal_id"], b["signal_id"])

    def test_state_is_kept_between_runs_with_sqlite(self) -> None:
        try:
            import sinmonto_sqlite  # noqa: F401
        except ImportError:
            self.skipTest("sinmonto-sqlite is not installed")
        state = str(self.dir / "state.db")
        versions = []
        for _ in range(3):
            done = run("eval", IOT, READING, "--state", state)
            self.assertEqual(done.returncode, 0, done.stderr)
            versions.append(json.loads(done.stdout)["contexts"]["sensor-12"]["values"])
        self.assertEqual([v["v"] for v in versions],
                         [[["alerts", 1]], [["alerts", 2]], [["alerts", 3]]])
        other = json.loads(run("eval", IOT, READING, "--state", state,
                               "--namespace", "tenant-b").stdout)
        self.assertEqual(other["context_version"], 1)

    def test_a_saved_context_dated_in_the_future_raises_the_clock(self) -> None:
        try:
            from sinmonto_sqlite import SQLiteContextStore
        except ImportError:
            self.skipTest("sinmonto-sqlite is not installed")
        from sinmonto import FrozenContext
        state = self.dir / "state.db"
        future = Decimal(int(time.time()) + 100_000)
        with SQLiteContextStore(state) as store:
            store.save(FrozenContext("sensor-12", 4, {"alerts": 4}, (), future))
        done = run("eval", IOT, READING, "--state", str(state))
        self.assertEqual(done.returncode, 0, done.stderr)
        context = json.loads(done.stdout)["contexts"]["sensor-12"]
        self.assertEqual(context["version"], 5)
        self.assertGreaterEqual(Decimal(context["timestamp"]), future)

    def test_state_is_lost_between_runs_without_state(self) -> None:
        for _ in range(2):
            self.assertEqual(json.loads(run("eval", IOT, READING).stdout)["context_version"], 1)

    def test_version(self) -> None:
        done = run("--version")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "sinmonto-cli 0.2.0"))


if __name__ == "__main__":
    unittest.main()
