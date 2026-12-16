"""Unit tests: events, output encoding, policy loading, clock and store."""

from __future__ import annotations

import contextlib
import decimal
import io
import json
import shutil
import sys
import tempfile
import textwrap
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import _support  # noqa: F401
from sinmonto import FrozenContext, InMemoryContextStore, codec

from sinmonto_cli._cli import EXIT_USAGE, main
from sinmonto_cli._clock import CliClock
from sinmonto_cli._events import InputError, build_signal, parse_json
from sinmonto_cli._output import Format1, display, dumps, safe
from sinmonto_cli._policy import PolicyError, build_engine, load_policy
from sinmonto_cli._store import RecordingContextStore


class EventTest(unittest.TestCase):
    def signal(self, event: object, **kwargs: object):
        text = json.dumps(event)
        options = {"text": text, "now": Decimal(7), "index": 1, "deterministic": False}
        options.update(kwargs)
        return build_signal(parse_json(text), **options)

    def test_full_event(self) -> None:
        s = self.signal({
            "entity_id": "e", "fact": {"type": "t", "payload": {"a": [1, {"b": None}]},
                                        "id": "00000000-0000-0000-0000-000000000001",
                                        "timestamp": "12.50",
                                        "causality": ["00000000-0000-0000-0000-000000000003"]},
            "signal": {"type": "s", "id": "00000000-0000-0000-0000-000000000002",
                       "timestamp": 13},
        })
        self.assertEqual((s.entity_id, s.signal_type, s.timestamp), ("e", "s", Decimal(13)))
        self.assertEqual(s.signal_id, UUID(int=2))
        self.assertEqual((s.fact.fact_id, s.fact.fact_type, str(s.fact.timestamp)),
                         (UUID(int=1), "t", "12.50"))
        self.assertEqual(s.fact.causality, (UUID(int=3),))
        self.assertEqual(s.fact.payload, {"a": [1, {"b": None}]})

    def test_defaults(self) -> None:
        s = self.signal({"entity_id": "e", "fact": {"type": "reading", "payload": {}}})
        self.assertEqual((s.signal_type, s.timestamp, s.fact.timestamp),
                         ("reading", Decimal(7), Decimal(7)))
        timer = self.signal({"entity_id": "e"})
        self.assertEqual((timer.fact, timer.signal_type, timer.entity_id), (None, "timer", "e"))

    def test_timestamps_are_read_exactly(self) -> None:
        for text, expected in (('"1.10"', "1.10"), ("3", "3"), ("2.5", "2.5"),
                               ("0.10000000000000000001", "0.10000000000000000001"),
                               ("1e2", "1E+2")):
            line = '{"entity_id": "e", "signal": {"timestamp": %s}}' % text
            s = build_signal(parse_json(line), text=line, now=Decimal(0), index=1,
                             deterministic=False)
            self.assertEqual(str(s.timestamp), expected)
        for value in (True, None, "abc", "Infinity", "NaN", [1]):
            with self.subTest(value=value):
                with self.assertRaises(InputError):
                    self.signal({"entity_id": "e", "signal": {"timestamp": value}})

    def test_deterministic_identifiers(self) -> None:
        event = {"entity_id": "e", "fact": {"type": "t", "payload": {"x": 1}}}
        a = self.signal(event, deterministic=True)
        b = self.signal(event, deterministic=True)
        c = self.signal(event, deterministic=True, index=2)
        d = self.signal(event, deterministic=True, decimal=True)
        self.assertEqual((a.signal_id, a.fact.fact_id), (b.signal_id, b.fact.fact_id))
        self.assertNotEqual(a.signal_id, c.signal_id)
        self.assertNotEqual(a.signal_id, d.signal_id)  # same text, other reading
        self.assertNotEqual(a.signal_id, a.fact.fact_id)
        self.assertEqual(a.signal_id.version, 5)
        r1, r2 = self.signal(event), self.signal(event)
        self.assertNotEqual(r1.signal_id, r2.signal_id)

    def test_errors_name_the_field(self) -> None:
        cases = [
            ([], "event: expected a JSON object"),
            ({"entity_id": 3}, "event.entity_id"),
            ({"entity_id": "e", "fact": {"payload": {}}}, "event.fact: missing field type"),
            ({"entity_id": "e", "fact": {"type": "t", "payload": {}, "causality": "x"}},
             "event.fact.causality"),
            ({"entity_id": "e", "fact": {"type": "t", "payload": {}, "causality": ["x"]}},
             "event.fact.causality[0]"),
            ({"entity_id": "e", "signal": {"kind": "x"}},
             'event.signal: unknown field(s) "kind"'),
            ({"entity_id": "e", "signal": {"type": ""}}, "event.signal.type"),
            ({"entity_id": "e", "signal": []}, "event.signal: expected a JSON object"),
        ]
        for event, message in cases:
            with self.subTest(event=event):
                with self.assertRaises(InputError) as caught:
                    self.signal(event)
                self.assertIn(message, str(caught.exception))

    def test_strict_json(self) -> None:
        for text, message in (('{"a": NaN}', "NaN is not allowed"),
                              ('{"a": -Infinity}', "-Infinity is not allowed"),
                              ('{"a": 1, "a": 2}', 'duplicate key "a"'),
                              ('{"a": {"b": 1, "b": 1}}', 'duplicate key "b"')):
            with self.subTest(text=text):
                with self.assertRaises(InputError) as caught:
                    parse_json(text)
                self.assertIn(message, str(caught.exception))
        self.assertEqual(parse_json('{"a": 1.50, "b": 2}'), {"a": Decimal("1.50"), "b": 2})

    def test_json_payload_numbers(self) -> None:
        def payload(text: str, **kwargs: object) -> object:
            line = '{"entity_id": "e", "fact": {"type": "t", "payload": %s}}' % text
            return build_signal(parse_json(line), text=line, now=Decimal(0), index=1,
                                deterministic=False, **kwargs).fact.payload

        as_float = payload('{"a": 1.5, "b": [2, {"c": 0.1}]}')
        self.assertEqual(as_float, {"a": 1.5, "b": [2, {"c": 0.1}]})
        self.assertIs(type(as_float["b"][1]["c"]), float)
        self.assertEqual(payload('{"a": 1.50}', decimal=True)["a"], Decimal("1.50"))
        self.assertEqual(str(payload('{"a": 1.50}', decimal=True)["a"]), "1.50")
        self.assertIs(type(payload('{"a": 2}')["a"]), int)
        with self.assertRaises(InputError) as caught:
            payload('{"a": {"long key": [1e400]}}')
        self.assertIn('event.fact.payload.a["long key"][0]: the number 1E+400 is too large',
                      str(caught.exception))
        self.assertEqual(payload('{"a": 1e400}', decimal=True)["a"], Decimal("1E+400"))

    def test_format1_payloads(self) -> None:
        value = {"amount": Decimal("1000.10"), "due": date(2026, 12, 31),
                 "tags": {"b", "a"}, 3: (1, 2.5), "id": UUID(int=9), "raw": b"\x00",
                 "x": float("nan")}
        line = json.dumps({"entity_id": "e", "fact": {"type": "t",
                                                      "payload": json.loads(codec.encode(value))}},
                          indent=1)
        fact = build_signal(parse_json(line), text=line, now=Decimal(0), index=1,
                            deterministic=False, payloads="format1").fact
        self.assertEqual(codec.encode(fact.payload), codec.encode(value))
        for payload, message in (
                ('{"a": 1}', "malformed tag"),
                ("[1]", "expected the format-1 encoding of a mapping"),
                ('{"t": "set", "v": [2, 1]}', "canonical"),
                ('{"t": "dict", "v": [["a", 1e400]]}', "not a format-1 number")):
            with self.subTest(payload=payload):
                line = '{"entity_id": "e", "fact": {"type": "t", "payload": %s}}' % payload
                with self.assertRaises(InputError) as caught:
                    build_signal(parse_json(line), text=line, now=Decimal(0), index=1,
                                 deterministic=False, payloads="format1")
                self.assertIn(message, str(caught.exception))


class OutputTest(unittest.TestCase):
    def test_dumps_matches_json_dumps_and_writes_format1_as_is(self) -> None:
        record = {"a": [1, {"b": None, "c": []}, {}], "s": "é\n", "t": True, "n": -3}
        for pretty, kwargs in ((True, {"indent": 2}), (False, {"separators": (",", ":")})):
            self.assertEqual(dumps(record, pretty=pretty), json.dumps(record, **kwargs))
        value = {"d": Decimal("1.20"), "s": {2, 1}}
        record = {"payload": Format1(codec.encode(value))}
        text = dumps(record, pretty=True)
        self.assertIn('"payload": {"t":"dict","v":[["d",{"t":"decimal","v":"1.20"}]', text)
        read = json.loads(text)["payload"]
        self.assertEqual(codec.decode(json.dumps(read, separators=(",", ":"))), value)

    def test_display_is_deterministic_and_exact(self) -> None:
        self.assertEqual(display({"z": {"b", "a"}, "t": (1,), "e": set(), "f": frozenset({1}),
                                  "g": frozenset(), "d": Decimal("1E+3")}),
                         "{'z': {'a', 'b'}, 't': (1,), 'e': set(), 'f': frozenset({1}), "
                         "'g': frozenset(), 'd': Decimal('1E+3')}")
        with decimal.localcontext() as ctx:
            ctx.capitals = 0
            self.assertEqual(display(Decimal("1E+3")), "Decimal('1E+3')")

    def test_safe_escapes_what_could_forge_lines(self) -> None:
        self.assertEqual(safe("sensor-12 é"), "sensor-12 é")
        self.assertEqual(safe("a\nb\x1b[31m\ud800"), "a\\nb\\x1b[31m\\ud800")


class PolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="sinmonto-cli-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def write(self, source: str, name: str = "policy.py") -> Path:
        path = self.dir / name
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return path

    def engine(self, path: Path, settings: dict | None = None):
        return build_engine(path, settings or {}, clock=CliClock(),
                            context_store=InMemoryContextStore())

    def test_rules_from_the_decorator_and_add_rule(self) -> None:
        path = self.write("""
            from sinmonto import Rule, rule
            def register(engine, settings):
                assert settings == {"k": 1}
                settings["k"] = 2  # a private copy
                @rule(name="a", priority=2, engine=engine)
                def a(ctx, fact):
                    return None
                engine.add_rule(Rule("b", 5, None, lambda ctx, fact: None))
        """)
        settings = {"k": 1}
        engine = self.engine(path, settings)
        self.assertEqual([(r.rule_id, r.priority) for r in engine.rules.values()],
                         [("a", 2), ("b", 5)])
        self.assertEqual(settings, {"k": 1})

    def test_declarations(self) -> None:
        path = self.write("""
            from sinmonto import EngineConfig, FactSchema
            FACT_SCHEMAS = [FactSchema("t", required={"x": "number"})]
            ENGINE_CONFIG = EngineConfig(max_derived_depth=1)
            def register(engine, settings):
                pass
        """)
        engine = self.engine(path)
        self.assertEqual(list(engine.schemas), ["t"])
        self.assertEqual(engine.config.max_derived_depth, 1)
        for source in ("FACT_SCHEMAS = 3", "FACT_SCHEMAS = ['t']", "ENGINE_CONFIG = {}"):
            with self.subTest(source=source):
                bad = self.write(source + "\ndef register(engine, settings):\n    pass\n",
                                 "bad.py")
                with self.assertRaises(PolicyError) as caught:
                    self.engine(bad)
                self.assertIn("invalid FACT_SCHEMAS or ENGINE_CONFIG", str(caught.exception))

    def test_policy_prints_go_to_stderr(self) -> None:
        path = self.write("print('import')\ndef register(engine, settings):\n    print('reg')\n")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.engine(path)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(err.getvalue().split(), ["import", "reg"])

    def test_same_behaviour_as_the_sinmonto_mcp_loader(self) -> None:
        try:
            from sinmonto_mcp._guard import StartupError
            from sinmonto_mcp._guard import load_policy as mcp_load_policy
        except ImportError:
            self.skipTest("sinmonto-mcp is not installed")
        cases = {
            "missing": self.dir / "missing.py",
            "syntax": self.write("def register(:\n", "syntax.py"),
            "raises": self.write("raise ImportError('x')\n", "raises.py"),
            "no register": self.write("x = 1\n", "noreg.py"),
            "not callable": self.write("register = 3\n", "notcallable.py"),
            "ok": self.write("def register(engine, settings):\n    pass\n", "ok.py"),
        }
        for label, path in cases.items():
            with self.subTest(label):
                outcomes = []
                for loader, error in ((load_policy, PolicyError), (mcp_load_policy, StartupError)):
                    try:
                        loader(path)
                        outcomes.append("ok")
                    except error as exc:
                        outcomes.append(str(exc))
                self.assertEqual(outcomes[0], outcomes[1])
        # The declarations read by this command are refused by the guard.
        declared = self.write("FACT_SCHEMAS = []\ndef register(engine, settings):\n    pass\n",
                              "declared.py")
        load_policy(declared)
        with self.assertRaises(StartupError):
            mcp_load_policy(declared)


class StateOptionTest(unittest.TestCase):
    def test_state_without_sinmonto_sqlite_is_a_usage_error(self) -> None:
        saved = sys.modules.get("sinmonto_sqlite")
        sys.modules["sinmonto_sqlite"] = None  # type: ignore[assignment]  # import fails
        try:
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = main(["eval", str(_support.EXAMPLES / "policies" / "iot_overheat.py"),
                             str(_support.EXAMPLES / "events" / "reading.json"),
                             "--state", "x.db"])
        finally:
            if saved is None:
                del sys.modules["sinmonto_sqlite"]
            else:
                sys.modules["sinmonto_sqlite"] = saved
        self.assertEqual(code, EXIT_USAGE)
        self.assertIn("pip install 'sinmonto-cli[sqlite]'", err.getvalue())


class ClockAndStoreTest(unittest.TestCase):
    def test_fixed_and_floor(self) -> None:
        fixed = CliClock(Decimal(5))
        fixed.raise_floor(Decimal(100))
        self.assertEqual(fixed.now(), Decimal(5))
        wall = CliClock()
        future = wall.now() + 1000
        wall.raise_floor(future)
        self.assertEqual(wall.now(), future)

    def test_wall_clock_is_exact_whatever_the_decimal_context(self) -> None:
        with decimal.localcontext() as ctx:
            ctx.prec = 3
            now = CliClock().now()
        self.assertGreater(len(now.as_tuple().digits), 10)
        self.assertEqual(now.as_tuple().exponent, -9)

    def test_store_raises_the_floor_and_keeps_the_saved_contexts(self) -> None:
        inner = InMemoryContextStore()
        future = CliClock().now() + 1000
        inner.save(FrozenContext("e", 1, {}, (), future))
        clock = CliClock()
        store = RecordingContextStore(inner, clock)
        self.assertIsNone(store.get_latest("other"))
        self.assertLess(clock.now(), future)
        store.get_latest("e")
        self.assertGreaterEqual(clock.now(), future)
        saved = (FrozenContext("e", 2, {"n": 1}, (), clock.now()),)
        store.save_all(saved)
        self.assertEqual(store.take_saved(), saved)
        self.assertEqual(store.take_saved(), ())
        self.assertEqual(inner.get_latest("e").version, 2)


if __name__ == "__main__":
    unittest.main()
