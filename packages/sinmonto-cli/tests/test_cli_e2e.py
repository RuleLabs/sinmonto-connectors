"""End-to-end tests: each test runs the real ``sinmonto`` command in a
subprocess (the installed script when there is one, else
``python -m sinmonto_cli``)."""

from __future__ import annotations

import json
import shutil
import tempfile
import textwrap
import unittest
from pathlib import Path

from _support import EXAMPLES, run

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
    def test_check_lists_rules_in_text(self) -> None:
        done = run("check", IOT)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines(), [
            f"policy: {IOT}",
            "rules, in registration order:",
            "  overheat        priority 10",
            "  normal_reading  priority 0",
            "evaluation order: highest priority first, then registration order",
            "2 rule(s); the engine compiled",
        ])

    def test_check_json(self) -> None:
        done = run("check", IOT, "--format", "json")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), {
            "schema": "sinmonto-cli.check.v1", "policy": IOT,
            "rules": [{"rule_id": "overheat", "priority": 10},
                      {"rule_id": "normal_reading", "priority": 0}],
        })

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
        for text in ("[1, 2]", "not json"):
            with self.subTest(text=text):
                done = run("check", IOT, "--settings", self.file("bad.json", text))
                self.assertEqual(done.returncode, 4)
                self.assertIn("settings", done.stderr)


class EvalJsonTest(_Case):
    def test_decision_json(self) -> None:
        done = run("eval", IOT, input=FIXED_EVENT, )
        self.assertEqual(done.returncode, 0, done.stderr)
        d = json.loads(done.stdout)
        self.assertEqual(d["schema"], "sinmonto-cli.decision.v1")
        self.assertEqual((d["entity_id"], d["signal_id"]),
                         ("sensor-12", "00000000-0000-0000-0000-000000000002"))
        self.assertEqual(d["effects"], [{"effect_type": "ALERT", "rule_id": "overheat",
                                         "payload": {"celsius": 91, "alerts": 1}}])
        self.assertEqual((d["has_errors"], d["context_version"]), (False, 1))
        self.assertEqual(d["context"], {"alerts": 1})
        self.assertEqual(d["trace"]["evaluation_order"], ["overheat", "normal_reading"])
        first = d["trace"]["rules"][0]
        self.assertEqual((first["rule_id"], first["priority"], first["matched"], first["hop"]),
                         ("overheat", 10, True, 0))
        self.assertEqual(first["condition"], {"kind": "field", "description": "celsius gt 80",
                                              "result": True, "actual_value": 91,
                                              "children": []})
        self.assertIn("trace_id", d["trace"])

    def test_input_from_a_file_and_from_stdin(self) -> None:
        from_file = json.loads(run("eval", IOT, READING, "--now", "5").stdout)
        from_stdin = json.loads(run("eval", IOT, "-", "--now", "5",
                                    input=Path(READING).read_text()).stdout)
        for d in (from_file, from_stdin):
            d["trace"].pop("trace_id")
        self.assertEqual(from_file, from_stdin)

    def test_decimal_option(self) -> None:
        policy = str(EXAMPLES / "policies" / "payment_review.py")
        event = '{"entity_id": "o", "fact": {"type": "payment", "payload": {"amount": 1000.10}}}'
        def amount_seen(decision: dict) -> object:
            (rule,) = [r for r in decision["trace"]["rules"] if r["rule_id"] == "amount_limits"]
            return rule["condition"]["actual_value"]

        as_decimal = json.loads(run("eval", policy, "--decimal", input=event).stdout)
        self.assertEqual(as_decimal["effects"][0]["effect_type"], "REVIEW")
        self.assertEqual(amount_seen(as_decimal), "1000.10")  # exact, as text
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
        """)
        done = run("eval", policy, "--format", "text", "--now", "100", input=FIXED_EVENT)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, textwrap.dedent("""\
            decision for sensor-12 (signal 00000000-0000-0000-0000-000000000002), context v1, errors: no
            effects:
              ALERT from overheat: {"tags": ["a", "b"]}
            rules, in evaluation order:
              [match]    overheat (priority 10, hop 0)
                           AND -> True
                             celsius gt 80 -> True (actual: 91)
                             zone eq 'boiler' -> True (actual: 'boiler')
              [no match] cooldown (priority 0, hop 0)
                           celsius lt 20 -> False (actual: 91)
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
        self.assertIn("[error]    broken (priority 0, hop 0)", done.stdout)


class BatchTest(_Case):
    def test_one_decision_per_line_with_shared_state(self) -> None:
        lines = "\n".join(json.dumps({"entity_id": "s", "fact": {"type": "r",
                                      "payload": {"celsius": c}}}) for c in (90, 91, 50, 92))
        done = run("eval", IOT, "--batch", input=lines + "\n\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        decisions = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual([d["context_version"] for d in decisions], [1, 2, 3, 4])
        self.assertEqual([d["context"].get("alerts") for d in decisions], [1, 2, 2, 3])
        self.assertEqual([[e["effect_type"] for e in d["effects"]] for d in decisions],
                         [["ALERT"], ["ALERT"], [], ["ALERT", "MAINTENANCE"]])

    def test_invalid_line_gives_an_error_line_and_the_batch_continues(self) -> None:
        good = '{"entity_id": "s", "fact": {"type": "r", "payload": {"celsius": 1}}}'
        done = run("eval", IOT, "--batch", input=f"{good}\n{{oops\n{good}\n")
        self.assertEqual(done.returncode, 3)
        out = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(out[1]["schema"], "sinmonto-cli.error.v1")
        self.assertEqual((out[1]["line"], out[1]["error"]["code"]), (2, "invalid_input"))
        self.assertEqual([o["schema"] for o in (out[0], out[2])],
                         ["sinmonto-cli.decision.v1"] * 2)

    def test_batch_text(self) -> None:
        done = run("eval", IOT, "--batch", "--format", "text",
                   input='{"entity_id": "s"}\n[1]\n')
        self.assertEqual(done.returncode, 3)
        self.assertIn("decision for s", done.stdout)
        self.assertIn("line 2: invalid input: event: expected a JSON object", done.stdout)


class ExitCodeTest(_Case):
    def test_success_and_fail_on(self) -> None:
        self.assertEqual(run("eval", IOT, READING).returncode, 0)
        self.assertEqual(run("eval", IOT, READING, "--fail-on", "ALERT").returncode, 1)
        self.assertEqual(run("eval", IOT, READING, "--fail-on", "DENY",
                             "--fail-on", "MAINTENANCE").returncode, 0)

    def test_usage_errors(self) -> None:
        for args in (["eval"], ["eval", IOT, "--now", "soon"], ["eval", IOT, "--now", "NaN"],
                     ["eval", IOT, "--namespace", "t"], ["frobnicate"]):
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
            '{"entity_id": "a", "extra": 1}': "unknown field(s) extra",
            '{"entity_id": "a", "fact": {"type": "t", "payload": []}}': "expected a JSON object",
            '{"entity_id": "a", "fact": {"type": "t", "payload": {}, "id": "x"}}': "not a valid UUID",
            '{"entity_id": "a", "fact": {"type": "t", "payload": {}, "timestamp": true}}':
                "expected a number",
            '{"entity_id": "a", "fact": {"type": "t", "payload": {"x": NaN}}}': "NaN is not allowed",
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

    def test_payload_too_deep_is_invalid_input(self) -> None:
        payload: object = 1
        for _ in range(120):
            payload = [payload]
        event = json.dumps({"entity_id": "a", "fact": {"type": "t", "payload": {"x": payload}}})
        done = run("eval", IOT, input=event)
        self.assertEqual(done.returncode, 3)
        self.assertIn("too deep", done.stderr)

    def test_rule_errors_exit_5(self) -> None:
        policy = self.policy("""
            from sinmonto import rule
            def register(engine, settings):
                @rule(name="broken", engine=engine)
                def broken(ctx, fact):
                    raise RuntimeError("bug")
        """)
        done = run("eval", policy, input=FIXED_EVENT)
        self.assertEqual(done.returncode, 5)
        self.assertTrue(json.loads(done.stdout)["has_errors"])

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

        def line(kind: str, ts: str = "10") -> str:
            return json.dumps({"entity_id": "e", "fact": {"type": "t", "payload": {"kind": kind},
                                                          "timestamp": ts}})
        state = str(self.dir / "state.db")
        cases = [
            ([line("ok")], 0),
            ([line("deny")], 1),
            ([line("deny"), line("broken")], 5),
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
    def test_now_gives_byte_identical_output_except_trace_id(self) -> None:
        events = Path(EXAMPLES / "events" / "logins.jsonl").read_text()
        policy = str(EXAMPLES / "policies" / "login_attempts.py")
        args = ("eval", policy, "--batch", "--now", "1767225600")
        a = run(*args, "--omit-trace-id", input=events)
        b = run(*args, "--omit-trace-id", input=events)
        self.assertEqual(a.returncode, 0, a.stderr)
        self.assertEqual(a.stdout, b.stdout)
        self.assertNotIn("trace_id", a.stdout)
        c = [json.loads(x) for x in run(*args, input=events).stdout.splitlines()]
        d = [json.loads(x) for x in run(*args, input=events).stdout.splitlines()]
        self.assertNotEqual([x["trace"]["trace_id"] for x in c],
                            [x["trace"]["trace_id"] for x in d])
        for x in c + d:
            x["trace"].pop("trace_id")
        self.assertEqual(c, d)
        self.assertEqual(c[0]["evaluated_at"], "1767225600")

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
            versions.append(json.loads(done.stdout)["context"]["alerts"])
        self.assertEqual(versions, [1, 2, 3])
        other = json.loads(run("eval", IOT, READING, "--state", state,
                               "--namespace", "tenant-b").stdout)
        self.assertEqual(other["context"]["alerts"], 1)

    def test_state_is_lost_between_runs_without_state(self) -> None:
        for _ in range(2):
            self.assertEqual(json.loads(run("eval", IOT, READING).stdout)["context_version"], 1)

    def test_version(self) -> None:
        done = run("--version")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "sinmonto-cli 0.1.0"))


if __name__ == "__main__":
    unittest.main()
